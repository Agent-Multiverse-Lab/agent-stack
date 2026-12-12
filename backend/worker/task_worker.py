"""独立知识任务消费者。每个进程一次处理一个任务，多个进程跳过已锁行。"""

import asyncio

from backend.configs import config
from backend.database import get_session_maker, postgres_manager
from backend.database.repositories.task_repository import LEASE_SECONDS, LeaseLost, TaskLease, claim_next, finish
from backend.knowledge.rag_eval.evaluator import RetrievalEvaluator
from backend.knowledge.rag_eval.types import RetrievalDataset
from backend.service import knowledge_service
from backend.utils import logger


class StopRequested(Exception):
    pass


async def _heartbeat(lease):
    while True:
        await asyncio.sleep(LEASE_SECONDS / 3)
        async with get_session_maker()() as db:
            await lease.renew(db)


async def _check_cancel(lease):
    async with get_session_maker()() as db:
        if (await lease.lock(db)).cancel_requested:
            raise StopRequested()


async def _append_result(lease, result):
    async with get_session_maker()() as db:
        row = await lease.lock(db)
        row.results = [*row.results, result]
        await db.commit()


async def _evaluate(task, lease):
    async def retrieve(query, limit):
        await _check_cancel(lease)
        async with get_session_maker()() as db:
            result = await knowledge_service.search_chunks(
                db, uid=task.uid, kb_id=task.kb_id, query=query, limit=limit
            )
        await _append_result(lease, {"query": query, "success": True, "hit_count": len(result["hits"])})
        return result["hits"]

    dataset = RetrievalDataset.from_dict({**task.payload, "uid": task.uid, "kb_id": task.kb_id})
    report = await RetrievalEvaluator(retrieve=retrieve, ks=task.payload["ks"]).evaluate(dataset)
    return report.to_dict()


async def _files(task, lease):
    operation = {
        "parse": knowledge_service.parse_file,
        "index": knowledge_service.index_file,
        "extract": knowledge_service.extract_file,
        "delete": knowledge_service.delete_file,
    }[task.operation]
    done = {item["file_id"] for item in task.results}
    for file_id in task.payload["file_ids"]:
        if file_id in done:
            continue
        await _check_cancel(lease)
        try:
            async with get_session_maker()() as db:
                kwargs = {"lease": lease} if task.operation == "parse" else {}
                await operation(db, uid=task.uid, kb_id=task.kb_id, file_id=file_id, **kwargs)
            result = {"file_id": file_id, "success": True}
        except LeaseLost:
            raise
        except Exception as exc:
            logger.exception("处理知识文件失败：task=%s file=%s", task.task_id, file_id)
            result = {"file_id": file_id, "success": False, "error": str(exc)[:1000]}
        await _append_result(lease, result)


async def process_task(task):
    lease = TaskLease(task.task_id, task.lease_token)
    report = error = None
    try:
        if task.operation == "evaluate":
            report = await _evaluate(task, lease)
        else:
            await _files(task, lease)
    except StopRequested:
        pass
    except LeaseLost:
        raise
    except Exception as exc:
        logger.exception("知识任务失败：task=%s", task.task_id)
        error = str(exc)[:1000] or type(exc).__name__
    async with get_session_maker()() as db:
        row = await lease.lock(db)
        finish(row, error=error, report=report)
        await db.commit()


async def work_once():
    async with get_session_maker()() as db:
        task = await claim_next(db)
    if task is None:
        return False
    # 续租失败时 TaskGroup 取消执行，异常退出时由其他消费者检查到期租约。
    async with asyncio.TaskGroup() as group:
        heartbeat = group.create_task(_heartbeat(TaskLease(task.task_id, task.lease_token)))
        try:
            async with asyncio.timeout(config.task_timeout_seconds):
                await process_task(task)
        finally:
            heartbeat.cancel()
    return True


async def run():
    try:
        await postgres_manager.initialize()
        while True:
            try:
                if await work_once():
                    continue
            except Exception:
                logger.exception("知识任务执行异常，稍后重试")
            await asyncio.sleep(2)
    finally:
        await postgres_manager.dispose()


if __name__ == "__main__":
    asyncio.run(run())
