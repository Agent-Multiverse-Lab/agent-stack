"""项目使用的 ARQ Worker。"""

from arq.worker import Worker


class ArqWorker(Worker):
    async def start_jobs(self, job_ids: list[bytes]) -> None:
        """跳过本进程仍在执行的任务，其余任务由 ARQ 检查并抢占。"""
        pending_job_ids = []
        for job_id in job_ids:
            task = self.tasks.get(job_id.decode())
            if task is None or task.done():
                pending_job_ids.append(job_id)

        await super().start_jobs(pending_job_ids)
