"""Project request contracts."""

from typing import Literal, Optional

from core.workspace.projects.environment.config import ProjectEnvironment
from pydantic import BaseModel, Field


class CreateProjectBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: Optional[str] = Field(None, max_length=2000)
    kind: Literal["personal", "local"] = "personal"
    # Optional: reuse an existing folder linkage; if not passed the backend creates a same-named folder at the root
    linked_folder_id: Optional[str] = None  # effective when kind='personal'
    # kind=local（桌面本地模式）：绑定的本机真实文件夹绝对路径 + 机器标识
    local_path: Optional[str] = None
    local_machine: Optional[str] = None
    environment: Optional[ProjectEnvironment] = None


class UpdateProjectBody(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=120)
    description: Optional[str] = Field(None, max_length=2000)
    instructions: Optional[str] = Field(None, max_length=32768)
    instructions_revision: Optional[str] = Field(None, max_length=64)
    pinned: Optional[bool] = None
    icon_color: Optional[str] = Field(None, max_length=20)
    # Project-level memory switches (read / write) — inside a project they fully override the user-level memory_enabled / memory_write_enabled.
    memory_enabled: Optional[bool] = None
    memory_write_enabled: Optional[bool] = None


class UpdateInstructionsBody(BaseModel):
    instructions: str = Field("", max_length=32768)
    instructions_revision: Optional[str] = Field(None, max_length=64)
