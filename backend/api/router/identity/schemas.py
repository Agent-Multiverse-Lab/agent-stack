"""认证接口的请求与响应。"""

from datetime import date, datetime

from pydantic import UUID4, AwareDatetime, BaseModel, ConfigDict, EmailStr, Field, SecretStr

from backend.database.personal_keys import KeyAccess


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


class PersonalKeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    request_id: UUID4
    name: str = Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$")
    access_level: KeyAccess
    expires_at: AwareDatetime | None = None


class PersonalKeyStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_enabled: bool = Field(strict=True)


class PersonalKeyScope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    access_level: KeyAccess


class PersonalKeySummary(BaseModel):
    """只读元数据，排除摘要、密码版本及签发请求标识。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    key_prefix: str
    access_level: KeyAccess
    is_enabled: bool
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None


class PersonalKeyIssued(BaseModel):
    api_key: PersonalKeySummary
    secret: str = Field(repr=False)
