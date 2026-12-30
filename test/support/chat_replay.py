"""在随机回环端口提供 OpenAI Chat Completions 的可控文本和工具响应。"""

import json
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4


class _ChatHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        reply = self.server.reply(body)
        # 用户取消正在生成的对话后，Worker 会先关闭模型连接。
        with suppress(BrokenPipeError, ConnectionResetError):
            self._send_reply(body, reply)

    def _send_reply(self, body, reply):
        reason = "tool_calls" if reply.get("tool_calls") else "stop"
        response = {"id": "chatcmpl-" + uuid4().hex, "model": body["model"], "created": 1}
        stream = body.get("stream")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.end_headers()
        if not stream:
            choice = {"index": 0, "message": {"role": "assistant", **reply}, "finish_reason": reason}
            self.wfile.write(json.dumps(dict(response, object="chat.completion", choices=[choice])).encode())
            return

        def emit(delta, finish=None):
            choice = {"index": 0, "delta": delta, "finish_reason": finish}
            chunk = dict(response, object="chat.completion.chunk", choices=[choice])
            self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())

        emit({"role": "assistant"})
        if reason == "tool_calls":
            emit({"tool_calls": [dict(call, index=i) for i, call in enumerate(reply["tool_calls"])]})
        else:
            text = reply["content"]
            emit({"content": text[:2]})
            if text[2:]:
                emit({"content": text[2:]})
        emit({}, reason)
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args):
        pass


class _ReplayServer(ThreadingHTTPServer):
    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}/v1"

    def reply(self, body):
        return {"content": "回放完成"}


@contextmanager
def replay_server():
    with _ReplayServer(("127.0.0.1", 0), _ChatHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()
