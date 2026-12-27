"""会话、输入、轮次、执行与消息的持久化映射。"""

# 在加载任一具体映射前初始化共享注册表，数据库包也会反向导出这些模型。
from backend.infrastructure.database.base import Base as Base
