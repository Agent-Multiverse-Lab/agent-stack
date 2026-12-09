"""ARQ Worker 进程启动入口。"""

import logging.config

from arq.logs import default_log_config
from arq.worker import get_kwargs

from backend.worker.app import ArqWorker, WorkerSettings


def main() -> None:
    logging.config.dictConfig(default_log_config(verbose=False))
    ArqWorker(**get_kwargs(WorkerSettings)).run()


if __name__ == "__main__":
    main()
