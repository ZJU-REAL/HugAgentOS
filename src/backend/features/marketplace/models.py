"""Marketplace submissions, listings, versions and installations."""
from core.foundation.db.utc_datetime import UTCDateTime
from core.foundation.infra.time import utc_now
from core.foundation.db.engine import Base
from core.foundation.db.edition import MarketplaceListingEditionFields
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
from sqlalchemy.orm import query_expression
from core.foundation.db.models.column_types import JSONType

class McpMarketItem(Base):
    """Installable MCP marketplace entry.

    The definition is credential-free: credentials and enablement live on the
    ``AdminMcpServer`` created for each installation.
    """

    __tablename__ = "mcp_market_items"

    slug = Column(String(128), primary_key=True)
    display_name = Column(String(255), nullable=False)
    description = Column(Text, nullable=False, default="")
    user_intro = Column(Text)
    category = Column(String(64), nullable=False, default="通用工具")
    tags = Column(JSONType, default=list)
    icon = Column(String(500))
    publisher_id = Column(String(64))
    publisher_name = Column(String(255), nullable=False, default="")
    source = Column(String(16), nullable=False, default="community")
    latest_version_id = Column(String(64), nullable=False)
    # active = installable; changed = remote tool drift awaiting review;
    # suspended = security kill switch (derived installations are disabled).
    status = Column(String(16), nullable=False, default="active")
    status_reason = Column(Text)
    last_verified_at = Column(UTCDateTime(timezone=True))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(
        UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )
    deleted_at = Column(UTCDateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "source IN ('admin', 'community')",
            name="mcp_market_items_source_check",
        ),
        CheckConstraint(
            "status IN ('active', 'changed', 'suspended')",
            name="mcp_market_items_status_check",
        ),
        Index("idx_mcp_market_items_status", "status", "updated_at"),
        Index("idx_mcp_market_items_category", "category"),
    )

class McpMarketVersion(Base):
    """Immutable, reviewed MCP marketplace version snapshot."""

    __tablename__ = "mcp_market_versions"

    version_id = Column(String(64), primary_key=True)
    slug = Column(
        String(128),
        ForeignKey("mcp_market_items.slug", ondelete="CASCADE"),
        nullable=False,
    )
    version = Column(String(50), nullable=False, default="1.0.0")
    transport = Column(String(20), nullable=False, default="streamable_http")
    url = Column(Text, nullable=False)
    # [{key, label, target: "header" | "query" | "url", required, secret, ...}];
    # values are never stored here.
    auth_schema = Column(JSONType, default=list)
    # Provider-neutral authentication contract.  ``methods`` may contain
    # none/token/oauth2 options; OAuth endpoint discovery follows MCP metadata.
    auth_config = Column(JSONType, default=dict)
    tools_json = Column(JSONType, default=list)
    tool_hash = Column(String(64), nullable=False)
    listing_notice = Column(JSONType, default=dict)
    source_server_id = Column(String(100))
    approved_by = Column(String(64))
    approved_at = Column(UTCDateTime(timezone=True))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "transport IN ('streamable_http', 'sse')",
            name="mcp_market_versions_transport_check",
        ),
        UniqueConstraint("slug", "version", name="uq_mcp_market_versions_slug_version"),
        Index("idx_mcp_market_versions_slug", "slug", "created_at"),
    )

class McpMarketSubmission(Base):
    """Credential-free snapshot submitted by a user for MCP marketplace review."""

    __tablename__ = "mcp_market_submissions"

    submission_id = Column(String(64), primary_key=True)
    slug = Column(String(128), nullable=False)
    source_server_id = Column(String(100), nullable=False)
    owner_user_id = Column(String(64), nullable=False)
    submitter_name = Column(String(255), nullable=False, default="")
    display_name = Column(String(255), nullable=False)
    description = Column(Text, nullable=False, default="")
    user_intro = Column(Text)
    category = Column(String(64), nullable=False, default="通用工具")
    tags = Column(JSONType, default=list)
    icon = Column(String(500))
    version = Column(String(50), nullable=False, default="1.0.0")
    transport = Column(String(20), nullable=False)
    url = Column(Text, nullable=False)
    auth_schema = Column(JSONType, default=list)
    auth_config = Column(JSONType, default=dict)
    tools_json = Column(JSONType, default=list)
    tool_hash = Column(String(64), nullable=False)
    listing_notice = Column(JSONType, default=dict)
    note = Column(Text, nullable=False, default="")
    status = Column(String(16), nullable=False, default="pending")
    review_note = Column(Text)
    reviewed_by = Column(String(64))
    reviewed_at = Column(UTCDateTime(timezone=True))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(
        UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )
    deleted_at = Column(UTCDateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'withdrawn')",
            name="mcp_market_submissions_status_check",
        ),
        CheckConstraint(
            "transport IN ('streamable_http', 'sse')",
            name="mcp_market_submissions_transport_check",
        ),
        Index("idx_mcp_market_submissions_status", "status", "created_at"),
        Index("idx_mcp_market_submissions_owner", "owner_user_id", "created_at"),
        Index("idx_mcp_market_submissions_slug", "slug"),
        # One application per server waits for review at a time.
        Index(
            "uq_mcp_market_submissions_pending",
            "source_server_id",
            "owner_user_id",
            unique=True,
            postgresql_where=text("status = 'pending' AND deleted_at IS NULL"),
            sqlite_where=text("status = 'pending' AND deleted_at IS NULL"),
        ),
    )

class McpMarketInstallation(Base):
    """Links a reviewed market version to the concrete installed MCP server."""

    __tablename__ = "mcp_market_installations"

    install_id = Column(String(64), primary_key=True)
    slug = Column(
        String(128),
        ForeignKey("mcp_market_items.slug", ondelete="CASCADE"),
        nullable=False,
    )
    version_id = Column(
        String(64),
        ForeignKey("mcp_market_versions.version_id", ondelete="RESTRICT"),
        nullable=False,
    )
    server_id = Column(
        String(100),
        ForeignKey("admin_mcp_servers.server_id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    # NULL means the admin installed it globally; otherwise it is private to the user.
    owner_user_id = Column(String(64))
    status = Column(String(16), nullable=False, default="active")
    installed_by = Column(String(64))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(
        UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'suspended')",
            name="mcp_market_installations_status_check",
        ),
        Index("idx_mcp_market_installations_owner", "owner_user_id", "created_at"),
        Index("idx_mcp_market_installations_slug", "slug", "status"),
        Index(
            "uq_mcp_market_installations_user_slug",
            "slug",
            "owner_user_id",
            unique=True,
            postgresql_where=text("owner_user_id IS NOT NULL"),
            sqlite_where=text("owner_user_id IS NOT NULL"),
        ),
        Index(
            "uq_mcp_market_installations_global_slug",
            "slug",
            unique=True,
            postgresql_where=text("owner_user_id IS NULL"),
            sqlite_where=text("owner_user_id IS NULL"),
        ),
    )

class McpMarketOAuthClient(Base):
    """Administrator-registered OAuth App used by every installer of one MCP listing.

    For authorization servers without dynamic registration or client metadata documents
    (GitHub, many enterprise IdPs). The client secret is encrypted here and never copied into
    market items or versions; users' access/refresh tokens live on their own installation.
    """

    __tablename__ = "mcp_market_oauth_clients"

    slug = Column(
        String(128),
        ForeignKey("mcp_market_items.slug", ondelete="CASCADE"),
        primary_key=True,
    )
    client_id = Column(String(512), nullable=False)
    client_secret = Column(Text)
    updated_by = Column(String(64))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(
        UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

class MarketplaceSubmission(Base):
    """A skill listed on, or submitted to, the skill marketplace (approved rows are listed).

    Review and listing use the content snapshot taken at submission, so later edits or
    deletion of the source ``AdminSkill`` do not affect listed content.
    """

    __tablename__ = "marketplace_submissions"

    submission_id = Column(String(64), primary_key=True)
    # Also the entry_name once listed; never clashes with the preset marketplace catalog.
    slug = Column(String(128), nullable=False, unique=True)
    skill_id = Column(String(100), nullable=False)
    owner_user_id = Column(String(64), nullable=False)
    submitter_name = Column(String(255), default="")

    display_name = Column(String(255), nullable=False)
    summary = Column(Text, default="")
    user_intro = Column(Text)  # NULL falls back to SKILL.md
    category = Column(String(64), default="社区共享")
    tags = Column(JSONType, default=list)
    version = Column(String(50), default="1.0.0")
    note = Column(Text, default="")

    skill_content = Column(Text, nullable=False)
    extra_files = Column(JSONType, default=dict)  # {path: content}
    # Set only by list queries that skip extra_files (skill_submission_data.list_options).
    listed_file_count = query_expression()

    status = Column(String(16), nullable=False, default="pending")
    review_note = Column(Text)
    reviewed_at = Column(UTCDateTime(timezone=True))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="marketplace_submissions_status_check",
        ),
        Index("idx_marketplace_submissions_status", "status", "created_at"),
        Index("idx_marketplace_submissions_owner", "owner_user_id"),
    )

class PluginMarketPackage(Base):
    """Admin-uploaded plugin package: an installable source, not an install record.

    A preset package on disk with the same slug takes precedence over the row here.
    """

    __tablename__ = "plugin_market_packages"

    slug = Column(String(100), primary_key=True)
    name = Column(String(255), nullable=False)
    version = Column(String(50), nullable=False, default="1.0.0")
    description = Column(Text, default="")
    category = Column(String(64), default="")
    # Library path / URL / inline data-URI (capped at ~200KB by the service layer)
    icon = Column(Text)
    # native / claude / codex, display only
    kind = Column(String(16), nullable=False, default="native")
    skills_count = Column(Integer, nullable=False, default=0)
    required_secrets = Column(JSONType, default=list)
    has_admin_config = Column(Boolean, nullable=False, default=False)
    package_b64 = Column(Text, nullable=False)
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)
    created_by = Column(String(64))

    __table_args__ = (Index("idx_plugin_market_packages_category", "category"),)

class PluginMarketSkillExclusion(Base):
    """A skill the admin removed from a marketplace plugin.

    Filters listing, detail and later installs of both preset and uploaded packages (preset
    files cannot be modified at runtime). Installed instances are unaffected.
    """

    __tablename__ = "plugin_market_skill_exclusions"

    slug = Column(String(100), primary_key=True)
    skill_name = Column(String(100), primary_key=True)
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    created_by = Column(String(64))

class MarketplaceListingState(MarketplaceListingEditionFields, Base):
    """Whether a marketplace item is listed. **A missing row counts as enabled.**"""

    __tablename__ = "marketplace_listing_states"

    kind = Column(String(16), primary_key=True)
    item_id = Column(String(160), primary_key=True)  # marketplace slug
    enabled = Column(Boolean, nullable=False, default=True)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)
    updated_by = Column(String(64))

class AgentMarketSubmission(Base):
    """``MarketplaceSubmission`` for sub-agents: a content snapshot of the source ``UserAgent``.

    Direct admin uploads carry the sentinel owner ``__admin_upload__``.
    """

    __tablename__ = "agent_market_submissions"

    submission_id = Column(String(64), primary_key=True)
    # Never clashes with the preset marketplace catalog.
    slug = Column(String(128), nullable=False, unique=True)
    agent_id = Column(String(64), nullable=False)
    owner_user_id = Column(String(64), nullable=False)
    submitter_name = Column(String(255), default="")

    name = Column(String(255), nullable=False)
    avatar = Column(Text)
    description = Column(Text, default="")
    summary = Column(Text, default="")
    category = Column(String(64), default="通用助手")
    tags = Column(JSONType, default=list)
    version = Column(String(50), default="1.0.0")
    note = Column(Text, default="")

    system_prompt = Column(Text, default="")
    welcome_message = Column(Text, default="")
    suggested_questions = Column(JSONType, default=list)
    # {temperature, max_tokens, max_iters, timeout}
    model_config_snapshot = Column(JSONType, default=dict)
    # {skill_ids, mcp_server_ids, plugin_ids, kb_ids}
    bindings_snapshot = Column(JSONType, default=dict)

    status = Column(String(16), nullable=False, default="pending")
    review_note = Column(Text)
    reviewed_at = Column(UTCDateTime(timezone=True))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="agent_market_submissions_status_check",
        ),
        Index("idx_agent_market_submissions_status", "status", "created_at"),
        Index("idx_agent_market_submissions_owner", "owner_user_id"),
    )
