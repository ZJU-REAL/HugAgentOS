"""对话模式（chat mode）表。

一个「模式」= 一段对话的**装配契约**：能用哪些 MCP 工具 / 技能 / 插件、配哪段专属提示词、
默认想多深（前端见 ``components/chat/ChatModeSwitch.tsx``）。两类行靠 ``owner_user_id`` 区分：

* **官方模式**（``owner_user_id IS NULL``）——全员可见，只有 Config 台能改。内置的
  「标准模式」「极速模式」``is_builtin`` 置位、不可删。
* **私有模式**（``owner_user_id`` = 建者）——只有本人能看见能用。

提示词写在 ``prompt_text`` 上。``prompt_kind`` 只留给内置极速模式（正文在提示词版本池的
``turbo`` 里），新模式不要用。极速模式的旧配置键 ``turbo.*`` 已由迁移搬进本表，不再是真源。
"""

from core.foundation.db.utc_datetime import UTCDateTime
from core.foundation.infra.time import utc_now


from core.foundation.db.engine import Base
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from core.foundation.db.models.column_types import JSONType
from core.foundation.db.constants import TOOL_SCOPE_RESTRICTED


class ChatMode(Base):
    __tablename__ = "chat_modes"

    id = Column(String(64), primary_key=True)
    #: 落到线上 ``mode_slug`` 字段的值；官方模式全局唯一，私有模式在人内唯一。
    slug = Column(String(64), nullable=False)
    name = Column(String(100), nullable=False)
    description = Column(String(500), default="")

    #: NULL = 官方模式（全员可见）；非空 = 该用户的私有模式。
    owner_user_id = Column(
        String(64),
        ForeignKey("users_shadow.user_id", ondelete="CASCADE"),
        nullable=True,
    )
    #: 内置行（标准 / 极速）：可改配置，不可删、不可改 slug。
    is_builtin = Column(Boolean, nullable=False, default=False)
    enabled = Column(Boolean, nullable=False, default=True)
    sort_order = Column(Integer, nullable=False, default=100)

    # ── 工具面 ──
    tool_scope = Column(String(16), nullable=False, default=TOOL_SCOPE_RESTRICTED)
    mcp_server_ids = Column(JSONType, nullable=False, default=list)
    skill_ids = Column(JSONType, nullable=False, default=list)
    plugin_ids = Column(JSONType, nullable=False, default=list)
    #: 这个模式下可入场的子智能体（``UserAgent.agent_id``）。收窄模式下只有这批
    #: （加上本轮被显式 @ 的那个）能被委派；标准模式不收窄。
    agent_ids = Column(JSONType, nullable=False, default=list)
    #: 是否允许用户本轮显式呼唤（/技能、@子智能体、插件）临时装配到这个模式里。
    manual_invoke_enabled = Column(Boolean, nullable=False, default=True)
    #: 收窄模式（restricted）下是否保留沙箱代码执行与文件工具（bash / 读写文件 / 产物进出等
    #: 原生内置工具）。``all`` 作用域不看这个位（全量装配，仍受全局
    #: ``sandbox.code_capability_enable`` 总开关约束）。
    code_exec_enabled = Column(Boolean, nullable=False, default=False)
    #: ReAct 迭代硬上限；NULL = 不额外收紧，走全局默认。
    max_iters = Column(Integer, nullable=True)

    # ── 思考策略 ──
    #: 选中该模式时右侧思考强度位跟随切到这一档。
    default_effort = Column(String(16), nullable=False, default="fast")
    #: 锁死则用户改不了强度（极速模式即如此：那条链路本就不思考）。
    effort_locked = Column(Boolean, nullable=False, default=False)

    # ── 提示词 ──
    #: 遗留字段：只有内置极速模式用它（值 ``turbo``），指向提示词版本池里那段正文；新建的一律走 prompt_text。
    prompt_kind = Column(String(64), nullable=True)
    #: 这个模式的专属提示词正文。非空时优先于 prompt_kind。
    prompt_text = Column(Text, nullable=True)

    deleted_at = Column(UTCDateTime(timezone=True))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        # 官方模式（owner NULL）之间 slug 唯一；私有模式在人内唯一。两条约束都带上
        # owner，NULL 在唯一索引里各自独立，所以官方那条另用部分索引保证。
        UniqueConstraint("owner_user_id", "slug", name="uq_chat_modes_owner_slug"),
        CheckConstraint(
            "tool_scope IN ('all', 'restricted')", name="ck_chat_modes_tool_scope"
        ),
        CheckConstraint(
            "default_effort IN ('fast', 'medium', 'high', 'max')",
            name="ck_chat_modes_effort",
        ),
        Index(
            "uq_chat_modes_official_slug", "slug", unique=True,
            postgresql_where=text("owner_user_id IS NULL AND deleted_at IS NULL"),
            sqlite_where=text("owner_user_id IS NULL AND deleted_at IS NULL"),
        ),
        Index("idx_chat_modes_owner", "owner_user_id"),
        Index("idx_chat_modes_sort", "sort_order"),
    )
