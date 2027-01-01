"""API 回放不执行容器命令。让真实的沙箱服务通过临时 Unix 套接字确认没有遗留容器。"""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import UnixStreamServer
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlsplit


class _EmptyEngine(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path.endswith("/containers/json"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"[]")
        elif "/containers/agent-stack-run-" in path and path.endswith("/json"):
            self.send_error(404)
        else:
            self.send_error(501)


@contextmanager
def empty_docker_engine():
    with TemporaryDirectory() as root:
        socket_path = str(Path(root) / "docker.sock")
        with UnixStreamServer(socket_path, _EmptyEngine) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            thread.start()
            try:
                yield socket_path
            finally:
                server.shutdown()
                thread.join()
