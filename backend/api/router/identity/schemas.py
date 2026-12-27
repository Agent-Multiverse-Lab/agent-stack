"""认证接口的请求与响应。"""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr


class RegisterRequest(BaseModel):
    """用户注册请求。"""

    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=6, max_length=128)


class LoginRequest(BaseModel):
    """用户登录请求。"""

    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=6, max_length=128)


class ChangePasswordRequest(BaseModel):
    """仅允许本人提供当前密码与新密码。"""

    model_config = ConfigDict(extra="forbid")

    current_password: SecretStr = Field(min_length=6, max_length=128)
    new_password: SecretStr = Field(min_length=6, max_length=128)


class UserResponse(BaseModel):
    """认证接口返回的用户信息。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    uid: str
    email: EmailStr
    is_active: bool
    is_admin: bool
    created_at: datetime


class TokenResponse(BaseModel):
    """登录成功后的访问令牌。"""

    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class MessageActivityDay(BaseModel):
    """当前账户在一个上海日历日内的消息数。"""

    date: date
    message_count: int


class MessageActivityResponse(BaseModel):
    """按日期升序排列的近一年消息活动。"""

    daily_message_counts: list[MessageActivityDay]


class ManagedUser(BaseModel):
    """管理员跨账号查询的字段白名单。"""

    id: int
    uid: str
    email: str
    is_active: bool
    is_admin: bool


class ManagedUserPage(BaseModel):
    items: list[ManagedUser]
    total: int


class UserStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_active: bool = Field(strict=True)


class AgentEnvironmentView(BaseModel):
    """仅列出变量名，浏览器无法取回旧值。"""

    revision: int
    names: list[str]


class AgentEnvironmentUpdate(BaseModel):
    """按版本替换环境。null 保留原值，省略键删除。"""

    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    env: dict[str, SecretStr | None] = Field(max_length=200)


class AgentEnvironmentVerification(BaseModel):
    """最近一次探测的配置版本及逐项结果。"""

    revision: int
    verified_at: datetime
    matches: dict[str, bool]
