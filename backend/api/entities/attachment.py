"""用户附件的请求与响应。"""

from datetime import datetime

from pydantic import BaseModel, Field


class AttachmentItem(BaseModel):
    """附件页面中的一个文件。"""

    file_id: str
    file_name: str
    suffix: str
    content_type: str
    file_size: int
    category: str
    access_url: str
    created_at: datetime
    updated_at: datetime


class AttachmentListResponse(BaseModel):
    """附件列表的一页数据。"""

    items: list[AttachmentItem]
    next_before_id: int | None


class AttachmentRenameRequest(BaseModel):
    """修改附件展示文件名。"""

    file_name: str = Field(min_length=1, max_length=255)


class UploadedAttachmentResponse(BaseModel):
    """上传成功的用户附件。"""

    file_id: str
    file_name: str
    content_type: str
    file_size: int
    bucket_name: str
    object_name: str
    access_url: str
