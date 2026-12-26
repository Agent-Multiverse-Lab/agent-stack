"""独立知识任务消费者。每个进程一次处理一个任务，多个进程跳过已锁行。"""

import asyncio

from backend.configs import config
from backend.database import get_session_maker, postgres_manager
from backend.database.repositories.task_repository import LEASE_SECONDS, LeaseLost, TaskLease, claim_next, finish
from backend.knowledge.rag_eval.evaluator import RetrievalEvaluator
from backend.knowledge.rag_eval.types import RetrievalDataset
from backend.service import knowledge_service
from backend.service.knowledge_cleanup_service import cleanup_once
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
        if "file_id" in result and any(item["file_id"] == result["file_id"] for item in row.results):
            return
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
                chained = task.operation == "parse" and task.payload.get("auto_index")
                if not chained or file_id not in task.payload.get("parsed_ids", []):
                    await operation(db, uid=task.uid, kb_id=task.kb_id, file_id=file_id, lease=lease)
                if chained:
                    await _check_cancel(lease)
                    await knowledge_service.index_file(db, uid=task.uid, kb_id=task.kb_id, file_id=file_id, lease=lease)
        except (StopRequested, LeaseLost):
            raise
        except Exception as exc:
            logger.exception("处理知识文件失败：task=%s file=%s", task.task_id, file_id)
            result = {"file_id": file_id, "success": False, "error": str(exc)[:1000]}
            # 领到文件前就失败（例如排队期间被删除），也要在该批次留下记录。
            await _append_result(lease, result)


async def process_task(task):
    lease = TaskLease(task.task_id, task.lease_token)
    report = error = None
    try:
        if task.operation in {"benchmark", "evaluation_run"}:
            from backend.knowledge.evaluation import jobs

            async with get_session_maker()() as db:
                handler = jobs.generate if task.operation == "benchmark" else jobs.evaluate
                report = await handler(db, task, lease)
        elif task.operation == "evaluate":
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
    try:
        async with asyncio.TaskGroup() as group:
            heartbeat = group.create_task(_heartbeat(TaskLease(task.task_id, task.lease_token)))
            try:
                async with asyncio.timeout(config.task_timeout_seconds):
                    await process_task(task)
            finally:
                heartbeat.cancel()
    except* LeaseLost:
        # 任务已经被接管，或随知识库一起删除。旧进程不再写入结果。
        logger.info("知识任务已失去执行权：task=%s", task.task_id)
    return True


async def _clean():
    while True:
        try:
            async with get_session_maker()() as db:
                if await cleanup_once(db):
                    continue
        except Exception:
            logger.exception("知识库清理执行异常，稍后重试")
        await asyncio.sleep(2)


async def run():
    try:
        await postgres_manager.initialize()
        async with asyncio.TaskGroup() as group:
            group.create_task(_clean())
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
