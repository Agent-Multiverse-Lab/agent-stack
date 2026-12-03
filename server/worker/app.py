import asyncio
import sys

from arq.connections import RedisSettings
from arq.worker import Worker, func

from server.service.knowledge_workspace_service import process_knowledge_task
from server.worker.jobs.agent_run import process_agent_run
from server.worker.lease import WORKER_MAX_TRIES
from server.worker.lifespan import worker_shutdown, worker_startup
from src.configs import config

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

ARQ_QUEUE_NAME = "agenjt-stack-worker-queue"
WORKER_MAX_TRIES = 3 # 最大执行尝试次数，包括首次执行和重试。
ARQ_JOB_TIMEOUT_SECONDS = getattr(config, "arq_job_timeout_seconds", 3600)
ARQ_KEEP_RESULT_SECONDS = getattr(config, "arq_keep_result_seconds", 60)

class ArqWorker(Worker):
    async def start_jobs(self, job_ids: list[bytes]) -> None:
        """跳过本进程仍在执行的任务，其余任务由 ARQ 检查并抢占。"""
        pending_job_ids = []
        for job_id in job_ids:
            task = self.tasks.get(job_id.decode())
            if task is None or task.done():
                pending_job_ids.append(job_id)

        await super().start_jobs(pending_job_ids)


class WorkerSettings:
    functions = [process_agent_run, func(process_knowledge_task, max_tries=1)]
    queue_name = ARQ_QUEUE_NAME
    redis_settings = RedisSettings.from_dsn(config.redis_url)
    max_jobs = config.arq_max_jobs
    job_timeout = ARQ_JOB_TIMEOUT_SECONDS
    keep_result = ARQ_KEEP_RESULT_SECONDS
    retry_jobs = True
    max_tries = WORKER_MAX_TRIES
    on_startup = worker_startup
    on_shutdown = worker_shutdown
