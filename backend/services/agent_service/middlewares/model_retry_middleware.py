from langchain.agents.middleware import ModelRetryMiddleware

from .authorization import ExecutionRevoked


def retry_execution(exc: Exception) -> bool:
    # ModelRetry 的 continue 会把不可重试异常也转成模型消息，撤权必须直接终止执行。
    if isinstance(exc, ExecutionRevoked):
        raise exc
    return True


def create_model_retry_middleware(*, max_retries: int = 1) -> ModelRetryMiddleware:
    """创建模型调用重试中间件。"""

    return ModelRetryMiddleware(max_retries=max_retries, retry_on=retry_execution, on_failure="continue")
