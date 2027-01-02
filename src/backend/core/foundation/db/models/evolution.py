"""SQLAlchemy ORM models — GCE evolution evidence plane.

These tables hold the causal skeleton of a run plus references, never content: tool
results, memory text and skill bodies stay in their own tables, so the privacy surface
does not widen and the event table stays queryable at volume.

The join key is ``message_id``: every log table already carries it and the run executor
pre-allocates it, so history can be reconstructed without back-filling a new column.
"""

from core.foundation.db.utc_datetime import UTCDateTime
from core.foundation.infra.time import utc_now


from core.foundation.db.engine import Base
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from core.foundation.db.models.column_types import JSONType


class EvolutionEpisode(Base):
    """One task, viewed as a single causal unit.

    Assembled *after* the response closes; the response path only binds versions and
    appends events, so nothing expensive hits the user's latency budget.
    """

    __tablename__ = "evolution_episodes"

    episode_id = Column(String(64), primary_key=True)
    run_id = Column(String(64))
    message_id = Column(String(64), nullable=False)
    chat_id = Column(String(64))
    user_id = Column(String(64))
    tenant_id = Column(String(64), default="default")

    task_type = Column(String(64), default="chat")
    objective_hash = Column(String(64))
    objective_preview = Column(String(500), default="")

    # The exact asset versions this run was pinned to. Null / partial rules the episode out
    # for counterfactual replay, whose premise is "everything else frozen".
    asset_bundle_id = Column(String(64))
    asset_bundle = Column(JSONType)
    bundle_partial = Column(Boolean, default=False, nullable=False)

    # True for episodes reconstructed from historical logs (ticket 08). Usable
    # for pattern mining and attribution-rule tuning, never for replay.
    backfilled = Column(Boolean, default=False, nullable=False)

    outcome = Column(JSONType)
    quality_score = Column(Float)
    cost_usd = Column(Float)
    latency_ms = Column(Integer)
    risk_result = Column(String(32))

    # Governs whether this episode may feed cross-tenant / global learning.
    privacy_class = Column(String(16), default="tenant", nullable=False)

    event_count = Column(Integer, default=0, nullable=False)
    started_at = Column(UTCDateTime(timezone=True))
    completed_at = Column(UTCDateTime(timezone=True))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        # One run yields exactly one episode; the assembler is idempotent and
        # this constraint is what enforces it under concurrency.
        UniqueConstraint("message_id", name="uq_evolution_episodes_message"),
        CheckConstraint(
            "privacy_class IN ('public', 'tenant', 'private')",
            name="evolution_episodes_privacy_check",
        ),
        Index("idx_evolution_episodes_tenant_task", "tenant_id", "task_type", "completed_at"),
        Index("idx_evolution_episodes_user", "user_id", "created_at"),
        Index("idx_evolution_episodes_chat", "chat_id"),
        Index("idx_evolution_episodes_bundle", "asset_bundle_id"),
        Index("idx_evolution_episodes_created", "created_at"),
        # Cross-user mining reads only these, and asks after every turn whether new ones came in.
        Index(
            "idx_evolution_episodes_shared", "created_at",
            postgresql_where=text("privacy_class <> 'private'"),
            sqlite_where=text("privacy_class <> 'private'"),
        ),
    )


class EvolutionTraceEvent(Base):
    """Append-only observation stream, joined to an episode by message id."""

    __tablename__ = "evolution_trace_events"

    event_id = Column(String(64), primary_key=True)
    episode_id = Column(String(64), index=True)
    message_id = Column(String(64), nullable=False)
    run_id = Column(String(64))
    chat_id = Column(String(64))
    user_id = Column(String(64))

    seq = Column(Integer, nullable=False, default=0)
    event_type = Column(String(48), nullable=False)
    actor_type = Column(String(16), default="system")
    actor_id = Column(String(128), default="")

    asset_kind = Column(String(16), default="")
    asset_version_id = Column(String(128), default="")

    payload = Column(JSONType)
    # Set when the payload was a result body rather than evidence; the content
    # itself stays in whichever table already owns it.
    payload_ref = Column(String(256), default="")

    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint("message_id", "seq", name="uq_evolution_events_msg_seq"),
        Index("idx_evolution_events_episode_seq", "episode_id", "seq"),
        Index("idx_evolution_events_type", "event_type", "created_at"),
        Index("idx_evolution_events_created", "created_at"),
    )


class EvolutionCandidate(Base):
    """A proposed change, in the shared IR envelope.

    Candidates are proposals and nothing more. Only the release controller may
    move a version pointer, and it will not look at a candidate that has not
    cleared the verification its risk tier demands.
    """

    __tablename__ = "evolution_candidates"

    candidate_id = Column(String(64), primary_key=True)
    target_kind = Column(String(16), nullable=False)
    target_asset_id = Column(String(128), nullable=False)
    base_version_id = Column(String(128))
    operation = Column(String(32), nullable=False)

    ir = Column(JSONType, nullable=False)
    hypothesis = Column(Text, default="")
    # Content hash of the change; de-duplicates repeated evidence proposing the
    # same edit so the review queue does not fill with copies.
    change_checksum = Column(String(64), nullable=False)

    evidence_refs = Column(JSONType, default=list)
    # The immutable, content-addressed evidence pack this candidate was compiled
    # from (``evolution_evidence_packs``). ``evidence_refs`` stays as the quick
    # display list; the pack is the authoritative, resolvable evidence.
    evidence_pack_id = Column(String(64), index=True)
    credit_decision = Column(JSONType)
    risk_tier = Column(String(16), default="medium", nullable=False)
    scope = Column(JSONType, default=dict)

    status = Column(String(24), nullable=False, default="draft")
    reject_reason = Column(Text)
    # Who proposed it. Recorded so the "a generator never approves its own
    # output" rule can be enforced rather than merely asserted.
    proposer = Column(String(64), default="system")
    approved_by = Column(String(64))
    approved_at = Column(UTCDateTime(timezone=True))

    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        UniqueConstraint(
            "target_kind",
            "target_asset_id",
            "base_version_id",
            "change_checksum",
            name="uq_evolution_candidates_dedup",
        ),
        CheckConstraint(
            "status IN ('draft','replay_passed','shadow','canary','active','retired',"
            "'rejected','rolled_back')",
            name="evolution_candidates_status_check",
        ),
        CheckConstraint(
            "risk_tier IN ('low','medium','high')",
            name="evolution_candidates_risk_check",
        ),
        Index("idx_evolution_candidates_status", "status", "target_kind", "created_at"),
        Index("idx_evolution_candidates_asset", "target_kind", "target_asset_id"),
    )


class EvolutionRelease(Base):
    """The release record for one candidate.

    At most one release may be in flight per asset: concurrent ones would make a measured
    effect unattributable and leave rollback without a single target.
    """

    __tablename__ = "evolution_releases"

    release_id = Column(String(64), primary_key=True)
    candidate_id = Column(String(64), nullable=False, index=True)
    target_kind = Column(String(16), nullable=False)
    target_asset_id = Column(String(128), nullable=False)

    stage = Column(String(24), nullable=False, default="draft")
    traffic_percent = Column(Integer, default=0, nullable=False)
    scope_filter = Column(JSONType, default=dict)
    guardrails = Column(JSONType, default=dict)

    # Recorded at promotion time, so the target is known before anything goes wrong.
    rollback_version_id = Column(String(128))
    rolled_back_at = Column(UTCDateTime(timezone=True))
    rollback_reason = Column(Text)
    # Distinguishes "the guardrails worked" from "the evaluation missed it" —
    # collapsing the two hides evaluation quality problems.
    rollback_kind = Column(String(16))

    approved_by = Column(String(64))
    # When the current stage and traffic step began, and when the release first reached anyone
    # (null while it has not). ``created_at`` answers neither for a release that was ramped.
    stage_started_at = Column(UTCDateTime(timezone=True), default=utc_now)
    exposed_at = Column(UTCDateTime(timezone=True))
    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now)

    __table_args__ = (
        CheckConstraint(
            "stage IN ('draft','replay_passed','shadow','canary','active','retired',"
            "'rejected','rolled_back')",
            name="evolution_releases_stage_check",
        ),
        CheckConstraint(
            "traffic_percent >= 0 AND traffic_percent <= 100",
            name="evolution_releases_traffic_check",
        ),
        CheckConstraint(
            "rollback_kind IS NULL OR rollback_kind IN ('guardrail','manual')",
            name="evolution_releases_rollback_kind_check",
        ),
        Index("idx_evolution_releases_stage", "stage", "updated_at"),
        Index("idx_evolution_releases_asset", "target_kind", "target_asset_id", "stage"),
        Index(
            "uq_evolution_releases_in_flight", "target_kind", "target_asset_id", unique=True,
            postgresql_where=text("stage IN ('draft', 'replay_passed', 'shadow', 'canary')"),
            sqlite_where=text("stage IN ('draft', 'replay_passed', 'shadow', 'canary')"),
        ),
    )


class EvolutionEvaluation(Base):
    """One evaluation run against a candidate (replay / counterfactual / shadow)."""

    __tablename__ = "evolution_evaluations"

    evaluation_id = Column(String(64), primary_key=True)
    candidate_id = Column(String(64), nullable=False, index=True)
    eval_type = Column(String(24), nullable=False)

    # Frozen so a conclusion stays reproducible; a dataset edited after the fact
    # invalidates every result computed from it.
    dataset_snapshot = Column(JSONType)
    baseline_metrics = Column(JSONType)
    candidate_metrics = Column(JSONType)
    guardrails = Column(JSONType)
    verdict = Column(String(16))
    # Paired statistics: the same tasks under both arms, which is what makes a
    # few-percentage-point difference detectable at these sample sizes.
    effect_size = Column(Float)
    p_value = Column(Float)
    sample_size = Column(Integer)

    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        Index("idx_evolution_evaluations_candidate", "candidate_id", "eval_type", "created_at"),
    )


class EvolutionAgentProfile(Base):
    """A published orchestration profile — see :mod:`core.evolution.profiles.agent_profile`.

    One JSON payload rather than a column per knob: the profile's shape is itself under
    evolution. Resolution validates whole rows in Python, so an unreadable payload is
    rejected rather than partially applied.
    """

    __tablename__ = "evolution_agent_profiles"

    profile_id = Column(String(128), primary_key=True)
    version = Column(String(32), nullable=False, default="v1")
    # Denormalised out of the payload purely so resolution can filter in SQL.
    task_types = Column(JSONType, default=list)
    scope = Column(JSONType, default=dict)

    payload = Column(JSONType, nullable=False)
    # The candidate it was materialised from: its explanation and its rollback target.
    candidate_id = Column(String(64), index=True)
    is_active = Column(Boolean, default=False, nullable=False)

    created_by = Column(String(64), default="evolution")
    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)
    updated_at = Column(
        UTCDateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    __table_args__ = (
        Index("idx_evolution_profiles_active", "is_active", "updated_at"),
    )


class EvolutionEvidencePack(Base):
    """One immutable, content-addressed evidence pack (compiler V2, P1).

    ``pack_id`` derives from the canonical content, so the same evidence always yields
    the same row: repeated cycles mint no duplicate candidates, and "which exact evidence
    was this skill compiled from?" stays answerable. Rows are never updated.
    """

    __tablename__ = "evolution_evidence_packs"

    pack_id = Column(String(64), primary_key=True)
    schema_version = Column(String(8), nullable=False, default="2")
    pack_hash = Column(String(80), nullable=False)
    scope = Column(JSONType, default=dict)
    pack = Column(JSONType, nullable=False)
    support = Column(JSONType, default=dict)
    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        UniqueConstraint("pack_hash", name="uq_evolution_evidence_packs_hash"),
        Index("idx_evolution_evidence_packs_created", "created_at"),
    )


class EvolutionCreditDecision(Base):
    """One persisted attribution verdict, for every decision that reaches the candidate builder.

    Includes decisions that produced nothing, so "why did this cycle blame L2 rather than
    L3?" stays auditable. Candidates reference the decision id.
    """

    __tablename__ = "evolution_credit_decisions"

    decision_id = Column(String(64), primary_key=True)
    episode_id = Column(String(64), index=True)
    selected = Column(String(32), nullable=False, default="no_update")
    verdict = Column(String(32), default="")
    confidence = Column(Float, default=0.0)
    scores = Column(JSONType, default=dict)
    features = Column(JSONType, default=dict)
    explanation = Column(Text, default="")
    assigner_version = Column(String(32), default="")
    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        Index("idx_evolution_credit_selected", "selected", "created_at"),
    )


class EvolutionPromotionLink(Base):
    """One edge of the promotion lineage graph.

    First-class rather than derived, because its questions span tables that each know only
    their own side: ``compiled_from`` (L2 memories of a skill), ``constrained_by`` (L3
    relations), ``validated_by`` (episodes), ``assembled_into`` (profile), ``rolled_back_to``.
    """

    __tablename__ = "evolution_promotion_links"

    link_id = Column(String(64), primary_key=True)
    source_kind = Column(String(24), nullable=False)
    source_id = Column(String(160), nullable=False)
    relation = Column(String(32), nullable=False)
    target_kind = Column(String(24), nullable=False)
    target_id = Column(String(160), nullable=False)
    candidate_id = Column(String(64), index=True)
    created_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)

    __table_args__ = (
        # One fact, one row — re-materialising must not duplicate the lineage.
        UniqueConstraint(
            "source_kind",
            "source_id",
            "relation",
            "target_kind",
            "target_id",
            name="uq_evolution_promotion_links_edge",
        ),
        Index("idx_evolution_promotion_links_target", "target_kind", "target_id"),
        Index("idx_evolution_promotion_links_source", "source_kind", "source_id"),
    )


class EvolutionMemoryOp(Base):
    """One applied change to the memory store, with its undo.

    Users think of this store as *theirs*, so the previous state is kept inline: by the
    time of an undo the store may have merged or renumbered the row, and recomputing "what
    it was before" from a later snapshot would miss its target.
    """

    __tablename__ = "evolution_memory_ops"

    op_id = Column(String(64), primary_key=True)
    candidate_id = Column(String(64), index=True)
    user_id = Column(String(64), index=True)
    workspace_id = Column(String(64), default="default")

    operation = Column(String(24), nullable=False)
    # Content-derived, so it survives the store renumbering its own ids.
    memory_ref = Column(String(64), nullable=False)
    external_id = Column(String(128))

    before_state = Column(JSONType)
    after_state = Column(JSONType)
    reason = Column(Text, default="")

    status = Column(String(24), nullable=False, default="applied")
    applied_at = Column(UTCDateTime(timezone=True), default=utc_now, nullable=False)
    reverted_at = Column(UTCDateTime(timezone=True))

    __table_args__ = (
        Index("idx_evolution_memory_ops_user", "user_id", "status", "applied_at"),
    )
