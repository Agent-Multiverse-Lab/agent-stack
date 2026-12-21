import asyncio
from collections.abc import Awaitable
from hashlib import sha256


def hashstr(value: str, length: int):
    return sha256(value.encode()).hexdigest()[:length]


async def await_io[T](operation: Awaitable[T]) -> T:
    """取消时等待当前 I/O 结束，让调用方随后可靠回收副作用。"""
    task = asyncio.ensure_future(operation)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            cancelled = True
            if task.done():
                break
        except Exception:
            if cancelled:
                raise asyncio.CancelledError() from None
            raise
    if cancelled:
        # 取走线程异常，避免取消后留下未消费的任务异常。
        if not task.cancelled():
            task.exception()
        raise asyncio.CancelledError()
    return result
