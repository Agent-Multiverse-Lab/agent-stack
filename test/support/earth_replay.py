"""仅监听回环地址的 OpenAI 协议测试替身。所有决策依赖请求历史，禁止读取答案或本地样图。"""

import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4


def _text(message):
    content = message.get("content") or ""
    if isinstance(content, list):
        return "\n".join(block.get("text", "") for block in content if isinstance(block, dict))
    return content


def _request(name, files, arguments):
    args = {"tool_name": name, "files": files, "arguments": arguments}
    return {"tool_calls": [{
        "id": "call_" + uuid4().hex, "type": "function",
        "function": {"name": "call_image_mcp", "arguments": json.dumps(args)},
    }]}


def decide(messages: list[dict], fault: str | None = None) -> dict:
    prompts = [(i, _text(m)) for i, m in enumerate(messages) if m["role"] == "user" and "EO125-" in _text(m)]
    start, query = prompts[-1]
    if "EO125-FINAL" in query:
        batches = [json.loads(_text(m)) for m in messages[:start]
                   if m["role"] == "assistant" and _text(m).strip().startswith('{"days":')]
        days = {row["date"]: row for batch in batches for row in batch["days"]}
        peak = max(days.values(), key=lambda row: row["mean"])
        marker = re.search(r"EO125-CODE=([a-f0-9]+)", prompts[0][1])[1]
        audit = re.search(r"EO125-AUDIT=(2022-08-\d\d)", query)[1]
        return {"content": json.dumps({"code": marker, "count": len(days), "peak": peak["date"],
                                       "mean": peak["mean"], "audit_fraction": days[audit]["fraction"]})}

    first, last = map(int, re.search(r"EO125-RANGE=(\d+)-(\d+)", query).groups())
    ndvi, stats = re.search(r"EO125-TOOLS=([\w.-]+),([\w.-]+)", query).groups()
    observations = [json.loads(_text(m)) for m in messages[start + 1:] if m["role"] == "tool"]
    days = []
    for number in range(first, last + 1):
        date = f"2022-08-{number:02}"
        prefix = "/workspace/Geneva-Lake_sur_refl_"
        if not observations:
            return _request(ndvi, {"nir": prefix + f"b02_{date}.tif", "red": prefix + f"b01_{date}.tif"},
                            {"profile": "earth_bench_v2"})
        result = observations.pop(0)
        if not observations:
            threshold = 0.31 if number == 2 and fault == "threshold" else 0.3
            return _request(stats, {"image": result["images"][0]}, {"threshold": threshold})
        stats_result = observations.pop(0)["result"]
        days.append({"date": date, "mean": result["result"]["mean"], "fraction": stats_result["fraction_above"]})
        if number == 2 and fault == "answer":
            days[-1]["fraction"] += 0.01
    return {"content": json.dumps({"days": days})}


class _LocalModel(BaseHTTPRequestHandler):
    fault = None

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        size = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(size))
        print(json.dumps({"bytes": size, "messages": len(body["messages"])}), flush=True)
        try:
            result = decide(body["messages"], self.fault)
        except (IndexError, KeyError, ValueError, TypeError, AttributeError) as error:
            result = {"content": "Replay could not read the task history: " + type(error).__name__}
        reason = "tool_calls" if "tool_calls" in result else "stop"
        response = {"id": "chatcmpl-" + uuid4().hex, "model": body["model"], "created": 1}
        stream = body.get("stream")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.end_headers()
        if stream:
            for index, call in enumerate(result.get("tool_calls", [])):
                call["index"] = index
            for delta, finish in [({"role": "assistant", **result}, None), ({}, reason)]:
                choice = {"index": 0, "delta": delta, "finish_reason": finish}
                chunk = dict(response, object="chat.completion.chunk", choices=[choice])
                self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
        else:
            choice = {"index": 0, "message": {"role": "assistant", **result}, "finish_reason": reason}
            self.wfile.write(json.dumps(dict(response, object="chat.completion", choices=[choice])).encode())

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fault", choices=("threshold", "answer"), help="仅在第 2 日注入参数或答案偏差")
    _LocalModel.fault = parser.parse_args().fault
    ThreadingHTTPServer(("127.0.0.1", 9599), _LocalModel).serve_forever()
