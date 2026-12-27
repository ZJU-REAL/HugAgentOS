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
ASSET_MEMORY = "memory"  # memory asset; runtime_binding, credit targets, prefs mechanisms, timescales
ASSET_SKILL = "skill"  # skill asset; runtime_binding, credit targets, candidate generators, prefs
ASSET_WORKFLOW = "workflow"  # workflow asset; runtime_binding, prefs mechanisms, timescales
ASSET_ONTOLOGY = "ontology"  # ontology asset; runtime_binding, credit targets, timescales
ASSET_PROMPT = "prompt"  # prompt asset; runtime_binding, credit targets
ASSET_MODEL = "model"  # model asset; runtime_binding, credit targets (capability mismatch)
ASSET_KB = "kb"  # knowledge-base asset; runtime_binding

# Credit-assignment target that is not an asset kind (persisted in ``selected``).
T_ORCHESTRATION = "orchestration"  # orchestration fault; evidence/credit, cycle/composition_candidates

# Release stages a candidate travels through (``release.py``); persisted stage
# column with a DB CHECK constraint, mirrored by the frontend.
DRAFT = "draft"  # first stage; release, candidate_records, skill_candidate_engine
REPLAY_PASSED = "replay_passed"  # passed offline replay; release, activation, personal_review
SHADOW = "shadow"  # runs alongside, never user-visible; release, skill_release, exposure
CANARY = "canary"  # partial traffic; release, skill_release, usage_evidence, exposure
ACTIVE = "active"  # live version; release, activation, skill_release, profile_release, exposure
RETIRED = "retired"  # retired after being active; release, skill_release
REJECTED = "rejected"  # refused before activation; release
ROLLED_BACK = "rolled_back"  # rolled back to the recorded target; release, skill_release, EE admin route
TERMINAL_STAGES = (RETIRED, REJECTED, ROLLED_BACK)  # no longer live; personal_review, activation_policy
UNDONE_STAGES = (REJECTED, ROLLED_BACK)  # a release that no longer describes its asset; exposure, activation_policy
IN_FLIGHT_STAGES = (DRAFT, REPLAY_PASSED, SHADOW, CANARY)  # not yet live; activation, activation_policy

# System config key of the learning loop's master switch (default on); cycle/trigger, EE admin route.
LOOP_ENABLED_KEY = "evolution.enabled"

# Rollback kinds recorded on a release (persisted, DB CHECK constraint).
ROLLBACK_GUARDRAIL = "guardrail"  # automatic guardrail rollback; skill_release
ROLLBACK_MANUAL = "manual"  # operator rollback; skill_release, EE admin route

# Candidate risk tiers (``risk_tier`` column); decide the verification required.
RISK_LOW = "low"  # ir, activation_policy, personal
RISK_MEDIUM = "medium"  # ir, cycle candidate generators, loop
RISK_HIGH = "high"  # ir, cycle candidate generators, loop, skill_candidate_engine

# Evidence event types (DB ``event_type``), kept as readable plain strings.
EV_MEMORY_RETRIEVED = "memory.retrieved"  # agent_runtime evolution integration, episode_views, metrics
EV_SKILL_SELECTED = "skill.selected"  # agent_runtime evolution integration, episode_views, metrics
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

# Evidence-pack layer name for L2 procedures (``profile/procedure/graph``
# vocabulary; the graph layer is ``core.memory.constants.LAYER_GRAPH``).
LAYER_PROCEDURE = "procedure"  # evidence_contract, evidence_resolver

# Pattern kinds found by the promotion miner.
PATTERN_REPEATED_FAILURE = "repeated_failure"  # patterns, candidate_records
PATTERN_SUCCESS_SUBSEQUENCE = "success_subsequence"  # patterns, promotion, loop, personal

# Retirement actions proposed for an exposed skill.
ACTION_LOWER_EXPOSURE = "lower_exposure"  # retirement, EE admin route
ACTION_REWRITE = "rewrite"  # retirement, composition_candidates, EE admin route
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
TARGET_KIND = "agent_profile"  # composition_candidates, profile_release

# Intent-similarity method recorded on a cluster.
METHOD_EMBEDDING = "embedding"  # assessment/similarity
METHOD_LEXICAL = "lexical_ngram"  # assessment/similarity
METHOD_NONE = "unavailable"  # no similarity service; similarity, promotion

# Memory maintenance operation and scope (evolution side; the weight-ledger
# operations live in ``core.memory.constants``).
OP_MERGE = "merge"  # memory_ops, memory_findings, memory_apply
SCOPE_USER = "user"  # memory_ops, memory_findings

# Finding kinds from the memory store scan.
FINDING_DUPLICATE = "duplicate"  # memory_scan, memory_findings
FINDING_CONTRADICTION = "contradiction"  # memory_scan, memory_findings
FINDING_STALE = "stale"  # memory_scan, memory_findings

# Outcome of one skill-candidate generation attempt.
STATUS_CREATED = "created"  # skill_candidate_engine, loop, memory_candidates
STATUS_DRY_RUN = "dry_run"  # skill_candidate_engine, loop, memory_candidates
STATUS_NOT_WRITTEN = "not_written"  # skill_candidate_engine, memory_candidates
STATUS_REJECTED = "rejected"  # skill_candidate_engine, loop, memory_candidates

# Draft rejection codes shared by the skill and prompt generators; they surface
# in ``DraftResult.violations`` and candidate results.
REJECT_CODE_BLOCK = "contains_code_block"  # skill_drafting, prompt_gen
REJECT_EMPTY = "empty_draft"  # skill_drafting, prompt_gen

# Per-turn evolution settlement lifecycle (message metadata, frontend card).
SETTLE_PENDING = "pending"  # settlement, api/routes/v1/evolution
SETTLE_SETTLED = "settled"  # settlement
SETTLE_EMPTY = "empty"  # settlement

# Privacy class of evolution evidence (``privacy_class`` column).
PRIVACY_PRIVATE = "private"  # user_settings, trigger, episode_views, personal_review
PRIVACY_TENANT = "tenant"  # user_settings, trace_assembler, agent_runtime evolution integration

# Ontology binding modes in a user's evolution prefs (frontend mirror).
ONTOLOGY_NONE = "none"  # prefs
ONTOLOGY_ANY = "any"  # prefs
ONTOLOGY_SPECIFIC = "specific"  # prefs
ONTOLOGY_MODES = (ONTOLOGY_NONE, ONTOLOGY_ANY, ONTOLOGY_SPECIFIC)  # prefs, api/routes/v1/evolution

# Keys and markers written into user metadata, messages and skills.
PREFS_KEY = "evolution_prefs"  # user metadata key; prefs, user_settings
METADATA_KEY = "evolution"  # message metadata key for settlement; settlement_store, memory_service
EVOLUTION_PREFIX = "evo-"  # id prefix of evolved skills; activation, evidence/exposure
TRIAL_SUFFIX = "-next"  # id suffix of an upgrade under trial beside the live skill; activation, evidence/exposure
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

# ── Paths and file names ─────────────────────────────────────────────────────

MANIFEST_FILE = "evolution_manifest.json"  # evolved skill manifest; applicability, activation
