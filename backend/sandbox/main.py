"""独立沙箱服务启动入口。"""

from logging.config import dictConfig

from arq.logs import default_log_config

from backend.sandbox.worker import build_worker

if __name__ == "__main__":
    dictConfig(default_log_config(verbose=False))
    build_worker().run()
