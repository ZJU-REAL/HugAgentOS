"""Constants shared by more than one module of the evolution package.

Owner module for every evolution constant read outside the file that uses it.
Most values here are persisted (DB columns and CHECK constraints, system config
keys, message metadata) or mirrored by the frontend, so a name may move but a
value must not change.

Imports only the standard library and other ``constants`` modules.
"""

from __future__ import annotations

# ── Vocabularies ─────────────────────────────────────────────────────────────

# Governed asset kinds (``AssetRef.kind``). Prompt is included because prompts
# already have an activation pointer, so it is the cheapest asset to govern.
ASSET_MEMORY = "memory"  # memory asset; runtime_binding, credit targets, prefs mechanisms
ASSET_SKILL = "skill"  # skill asset; runtime_binding, credit targets, cycle/candidates, prefs
ASSET_WORKFLOW = "workflow"  # workflow asset; runtime_binding, prefs mechanisms
ASSET_ONTOLOGY = "ontology"  # ontology asset; runtime_binding, credit targets
ASSET_PROMPT = "prompt"  # prompt asset; runtime_binding, credit targets
ASSET_MODEL = "model"  # model asset; runtime_binding, credit targets (capability mismatch)
ASSET_KB = "kb"  # knowledge-base asset; runtime_binding

# Credit-assignment target that is not an asset kind (persisted in ``selected``).
T_ORCHESTRATION = "orchestration"  # orchestration fault; evidence/credit, cycle/candidates/orchestration

# Release stages a candidate travels through (``release/stages.py``); persisted stage
# column with a DB CHECK constraint, mirrored by the frontend.
DRAFT = "draft"  # first stage; release, cycle/candidates/records, cycle/candidates/skill
REPLAY_PASSED = "replay_passed"  # passed offline replay; release, activation, personal_review
SHADOW = "shadow"  # runs alongside, never user-visible; release, skill_release, exposure
CANARY = "canary"  # partial traffic; release, skill_release, usage_evidence, exposure
ACTIVE = "active"  # live version; release, activation, skill_release, profile_release, exposure
RETIRED = "retired"  # retired after being active; release, skill_release
REJECTED = "rejected"  # refused before activation; release
ROLLED_BACK = "rolled_back"  # rolled back to the recorded target; release, skill_release, EE admin route
TERMINAL_STAGES = (RETIRED, REJECTED, ROLLED_BACK)  # no longer live; personal_review, release policy
UNDONE_STAGES = (REJECTED, ROLLED_BACK)  # a release that no longer describes its asset; exposure, release policy
IN_FLIGHT_STAGES = (DRAFT, REPLAY_PASSED, SHADOW, CANARY)  # not yet live; activation, release policy

# System config key of the learning loop's master switch (default on); cycle/trigger, EE admin route.
LOOP_ENABLED_KEY = "evolution.enabled"

# Rollback kinds recorded on a release (persisted, DB CHECK constraint).
ROLLBACK_GUARDRAIL = "guardrail"  # automatic guardrail rollback; skill_release
ROLLBACK_MANUAL = "manual"  # operator rollback; skill_release, EE admin route

# Candidate risk tiers (``risk_tier`` column); decide the verification required.
RISK_LOW = "low"  # ir, release policy, personal
RISK_MEDIUM = "medium"  # ir, cycle/candidates, loop
RISK_HIGH = "high"  # ir, cycle/candidates, loop, cycle/candidates/skill

# Evidence event types (DB ``event_type``), kept as readable plain strings.
EV_MEMORY_RETRIEVED = "memory.retrieved"  # core/agent/turn/wrap_up/evolution, episode_views, metrics
EV_SKILL_SELECTED = "skill.selected"  # core/agent/turn/wrap_up/evolution, episode_views, metrics
# The model opened a skill's SKILL.md: the only evidence a skill was used, not
# merely offered. Retirement and merge decisions read this, never selection.
EV_SKILL_OPENED = "skill.opened"  # trace_assembler, episode_views
EV_TOOL_CALLED = "tool.called"  # trace_assembler, episode_views

# Lineage relation types between assets (persisted lineage rows).
REL_COMPILED_FROM = "compiled_from"  # L2 memory → skill; evidence/lineage
REL_CONSTRAINED_BY = "constrained_by"  # L3 relation → skill; evidence/lineage
REL_VALIDATED_BY = "validated_by"  # episode → skill; evidence/lineage
REL_ASSEMBLED_INTO = "assembled_into"  # skill → agent profile; lineage, profile_release
REL_ROLLED_BACK_TO = "rolled_back_to"  # skill version → prior version; lineage, skill_release
REL_PERSONALIZED_BY = "personalized_by"  # L1 policy → skill (runtime binding); evidence/lineage


# Pattern kinds found by the promotion miner.
PATTERN_REPEATED_FAILURE = "repeated_failure"  # patterns, cycle/candidates/records
PATTERN_SUCCESS_SUBSEQUENCE = "success_subsequence"  # patterns, promotion, loop, personal

# Retirement actions proposed for an exposed skill.
ACTION_LOWER_EXPOSURE = "lower_exposure"  # retirement, EE admin route
ACTION_REWRITE = "rewrite"  # cycle/retirement, cycle/candidates/retirement, EE admin route
ACTION_RETIRE = "retire"  # retirement, EE admin route
ACTION_ROLLBACK = "rollback"  # retirement, EE admin route

# ReAct/loop stall signals allowed in agent-profile intervention rules
# (persisted in profile rules).
SIGNAL_NO_PROGRESS = "no_progress"  # agent_profile, stall_hook
SIGNAL_REPEATED_ACTIONS = "repeated_actions"  # agent_profile, stall_hook
SIGNAL_NO_DIFF = "no_diff"  # loop-only signal; agent_profile
SIGNAL_REVIEWER_FLAT = "reviewer_score_flat"  # loop-only signal; agent_profile
SIGNAL_BUDGET_LOW = "budget_low"  # agent_profile
SIGNAL_TOOL_ERROR_STREAK = "tool_error_streak"  # agent_profile, stall_hook
ALLOWED_SIGNALS = (
    SIGNAL_NO_PROGRESS,
    SIGNAL_REPEATED_ACTIONS,
    SIGNAL_NO_DIFF,
    SIGNAL_REVIEWER_FLAT,
    SIGNAL_BUDGET_LOW,
    SIGNAL_TOOL_ERROR_STREAK,
)  # every signal a profile rule may name; agent_profile

# Intervention actions allowed in agent-profile rules (persisted in profile rules).
ACTION_RETRY = "retry"  # agent_profile, stall_hook
ACTION_CHANGE_STRATEGY = "change_strategy"  # agent_profile, stall_hook
ACTION_ROLLBACK_AND_FORK = "rollback_and_fork"  # agent_profile, stall_hook
ACTION_NARROW_SCOPE = "narrow_scope"  # agent_profile, stall_hook
ACTION_DELEGATE = "delegate"  # agent_profile, stall_hook
ACTION_ESCALATE = "escalate"  # agent_profile, stall_hook
ACTION_STOP = "stop"  # agent_profile, stall_hook
ALLOWED_ACTIONS = (
    ACTION_RETRY,
    ACTION_CHANGE_STRATEGY,
    ACTION_ROLLBACK_AND_FORK,
    ACTION_NARROW_SCOPE,
    ACTION_DELEGATE,
    ACTION_ESCALATE,
    ACTION_STOP,
)  # every action a profile rule may name; agent_profile

# Candidate target kind for agent profiles (persisted ``target_kind``).
TARGET_KIND = "agent_profile"  # cycle/candidates/orchestration, release/profile_release

# Intent-similarity method recorded on a cluster.
METHOD_EMBEDDING = "embedding"  # assessment/similarity
METHOD_LEXICAL = "lexical_ngram"  # assessment/similarity
METHOD_NONE = "unavailable"  # no similarity service; similarity, promotion

# Memory maintenance operation and scope (evolution side; the weight-ledger
# operations live in ``core.memory.constants``).
OP_MERGE = "merge"  # memory_ops, findings, release memory_ops
SCOPE_USER = "user"  # memory_ops, findings

# Finding kinds from the memory store scan.
FINDING_DUPLICATE = "duplicate"  # memory_scan, findings
FINDING_CONTRADICTION = "contradiction"  # memory_scan, findings
FINDING_STALE = "stale"  # memory_scan, findings

# Outcome of one skill-candidate generation attempt.
STATUS_CREATED = "created"  # cycle/candidates/skill, loop, cycle/candidates/intent
STATUS_DRY_RUN = "dry_run"  # cycle/candidates/skill, loop, cycle/candidates/intent
STATUS_NOT_WRITTEN = "not_written"  # cycle/candidates/skill, cycle/candidates/intent
STATUS_REJECTED = "rejected"  # cycle/candidates/skill, loop, cycle/candidates/intent

# Draft rejection codes shared by the skill and prompt drafts; they surface
# in ``DraftResult.violations`` and candidate results.
REJECT_CODE_BLOCK = "contains_code_block"  # drafting/skill_text, drafting/prompt
REJECT_EMPTY = "empty_draft"  # drafting/skill_text, drafting/prompt

# Per-turn evolution settlement lifecycle (message metadata, frontend card).
SETTLE_PENDING = "pending"  # settlement, api/routes/v1/evolution
SETTLE_SETTLED = "settled"  # settlement
SETTLE_EMPTY = "empty"  # settlement

# Privacy class of evolution evidence (``privacy_class`` column).
PRIVACY_PRIVATE = "private"  # prefs, trigger, episode_views, personal_review
PRIVACY_TENANT = "tenant"  # prefs, trace_assembler, core/agent/turn/wrap_up/evolution

# Ontology binding modes in a user's evolution prefs (frontend mirror).
ONTOLOGY_NONE = "none"  # prefs
ONTOLOGY_ANY = "any"  # prefs
ONTOLOGY_SPECIFIC = "specific"  # prefs
ONTOLOGY_MODES = (ONTOLOGY_NONE, ONTOLOGY_ANY, ONTOLOGY_SPECIFIC)  # prefs, api/routes/v1/evolution

# Relations that allow one target per source; cycle/graph_scan, evidence/pack
FUNCTIONAL_PREDICATES = frozenset({"depends_on", "belongs_to", "responsible_for", "located_in"})

# Keys and markers written into user metadata, messages and skills.
PREFS_KEY = "evolution_prefs"  # user metadata key; prefs
METADATA_KEY = "evolution"  # message metadata key for settlement; settlement_store, memory_adapter
EVOLUTION_PREFIX = "evo-"  # id prefix of evolved skills; activation, release/exposure
TRIAL_SUFFIX = "-next"  # id suffix of an upgrade under trial beside the live skill; activation, release/exposure
TRIAL_KEY = "trial_skill_id"  # ``guardrails`` key naming that row; activation, skill_release, undo, exposure

# ── Limits and thresholds ────────────────────────────────────────────────────

# Episodes a pattern needs before promotion; patterns, promotion, ordering.
# A personal cycle passes its own, lower floor as an argument.
MIN_SUPPORT = 5
SKILL_MIN_SUCCESS_RATE = 0.7  # success rate a skill pattern needs; patterns, promotion
# Canary traffic ramp in percent. Small first step on purpose: the cost of a bad
# release scales with how much traffic saw it before anyone noticed.
CANARY_STEPS = (5, 25, 100)  # release, skill_release
OWN_EVIDENCE_THRESHOLD = 0.6  # own-evidence share for personal approval; personal_review, api evolution
