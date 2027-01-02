"""Constants shared by more than one Personal Agent module.

Only constants read by two or more files live here; one used by a single file stays in that file.
This module imports nothing but the standard library, so any Personal Agent module (the Router,
the Worker and the desktop device link alike) can import it without an import cycle.

Every value below is persisted, sent over the wire or written into user files somewhere:
change a name freely, never a value without a migration.
"""

import re
from pathlib import Path

# Module name and the Worker's agent profile (access, extension, ChatRun.profile in the database).
MODULE_NAME = "personal_agent"
# Account capability that admits a user to the module (access, extension; core.foundation.auth.constants).
CAPABILITY = "can_use_personal_agent"
# Agent profile of the agent's own turn, the Router (conversation.router.turn, extension).
FRONT_PROFILE = "personal_agent_front"
# Prompt kind of the persona templates in the prompt pool (workspace.prompting, extension).
PROMPT_KIND = "personal_agent"

# PersonalWorkItem statuses of a task that has not ended (router context, session watch, tasks.service).
TASK_ACTIVE_STATUSES = ("queued", "running", "waiting", "computer_wait")
# PersonalWorkItem statuses of an ended task (tasks.service, tasks.task_ops, worker.executor).
TASK_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
# Report statuses that hand the task to the user: the slot is released even while
# processes the Worker left for the user keep running (worker.settle, worker.executor).
HANDOVER_STATUSES = {"ready", "dropped", "blocked", "failed"}
# Statuses of a Trigger the agent has not finished (router.triggers, message_routing, heartbeat).
TRIGGER_OPEN_STATUSES = ("pending", "claimed")
# Approval modes an agent may be set to (tasks.approvals, identity.service).
APPROVAL_MODES = ("ask", "auto", "full")
# Approval kinds of computer actions (tasks.approvals, channels.im_actions, worker.executor).
COMPUTER_APPROVAL_KINDS = ("computer.steps", "computer.action")
# Capability selection fields of an agent's config (identity.capabilities, identity.service).
CAPABILITY_SELECTION_KEYS = ("skill_ids", "mcp_ids", "plugin_ids")
# Version of the defaults written into agent config, for default upgrades (identity.config, identity.service).
DEFAULTS_VERSION = 4

# Role of rows that are events for the agent (a finished task): the user's view lists only user
# and assistant (router.kinds, router.context, router.triggers, tools.front_tools).
EVENT_ROLE = "system"
# Event of the first-run bootstrap turn (router.kinds, router.triggers).
BOOTSTRAP_EVENT = "bootstrap"
# Event of a watched session run that finished; stored in ChatMessage.extra_data and event
# payloads (sessions.session_watch writes it, router.kinds reads it).
SESSION_RUN_EVENT = "session_run_finished"
# A user row written only as context, for example a group member who is not the owner.
# It is never a Trigger (router.kinds, router.context, worker.activation).
CONTEXT_ONLY = "context_only"
# ChatSession.extra_data marker of a channel conversation (conversation.conversations, channel_bridge, attention).
CHANNEL_MARKER = "personal_agent_channel"
# Live feed topic of computer state (conversation.live, computer.human_control).
COMPUTER_TOPIC = "computer"

# Request key prefixes of PersonalWorkItem rows; history is matched with like(prefix + "%").
# Heartbeat checks (scheduling.heartbeat, proactive_probe, proactive_tasks, tools.front_tools).
HEARTBEAT_KEY_PREFIX = "heartbeat:"
HEARTBEAT_EVENT = "heartbeat"  # inbox kind and extra_data key of a proactive check; scheduling.heartbeat, scheduling.proactive_text
PROACTIVE_WEB_ONLY = "none"  # config["heartbeat"]["channel_id"] that keeps proactive messages on the web; scheduling.heartbeat, scheduling.proactive_state
# Tasks created by a schedule: "schedule:<schedule id>:<occurrence epoch>" (scheduling.schedules, conversation.service).
SCHEDULE_KEY_PREFIX = "schedule:"
# Calls of the session tool; the run watcher follows the sends made this way (session_tool, session_watch).
SESSION_TOOL_KEY_PREFIX = "tool:"
# Session operation status: the user checked an uncertain write and said it did not happen
# (sessions.session_queue, sessions.session_tool).
RECONCILED = "reconciled"

# Keys stored in agent config, task checkpoints or ChatMessage.extra_data.
# Dreaming run state in agent config (memory.dreaming.runs, router.context).
DREAMING_KEY = "personal_dreaming"
# Journal receipt on a ChatMessage (workspace.file_memory writes it, memory.dreaming reads it).
FILE_MEMORY_KEY = "personal_file_memory"
# Lease of the single memory writer in agent config (memory.state, memory.dreaming).
MEMORY_LEASE_KEY = "memory_lease"
# Marker and version of the one-off memory layout migration in agent config
# (memory.migration, memory.seed). 1: daily journals in memory/; 2: wiki + journal/.
MEMORY_LAYOUT_MARK = "memory_layout"
MEMORY_LAYOUT_VERSION = 2
# Marker of a proactive turn whose persona changes were restored (scheduling.proactive_guard, router.kinds).
PROACTIVE_RESTORED_KEY = "proactive_restored"

# Memory wiki vocabulary (memory.layout, memory.lint, api.memory).
# Topic page types, the prefix of <type>-<name>.md.
MEMORY_TYPES = ("person", "org", "project", "topic", "procedure")
# Labels of the page types shown in the memory panel (api.memory).
MEMORY_TYPE_LABELS = {"person": "人", "org": "组织", "project": "项目", "topic": "主题与决定", "procedure": "做法"}
# Page statuses in the front matter (memory.lint).
MEMORY_PAGE_STATUSES = ("active", "archived")
# Front matter fields of a topic page, in order (memory.page, memory.lint).
MEMORY_PAGE_FIELDS = ("name", "description", "aliases", "type", "status", "updated")
# Section headings already written into users' files (memory.inject, memory.migration, memory.store, api.memory).
PINNED_HEADING = "## 置顶"
WHERE_TO_START_HEADING = "## Where to start"
PENDING_HEADING = "## 待整理"
# Writers, recorded on every memory version: who may write what is decided in memory.store.allowed.
# The agent's own turn, a channel session or a background task.
WRITER_ONLINE = "online"
# Dreaming, one source at a time.
WRITER_ANALYZER = "analyzer"
# Dreaming, the whole wiki once.
WRITER_ORGANIZER = "organizer"
# The owner in the workspace editor.
WRITER_USER = "user"
# Seeding, migration, revert, snapshot restore.
WRITER_SYSTEM = "system"
# Every writer (memory.store, api.memory).
MEMORY_WRITERS = (WRITER_ONLINE, WRITER_ANALYZER, WRITER_ORGANIZER, WRITER_USER, WRITER_SYSTEM)

# Device link protocol between the cloud and the desktop. Desktops may run an older backend:
# keep every value (device_link, computer.devices, computer.steps, features.desktop.api.device_link).
# Capability of reading and sending HugAgentOS sessions on the device.
CAPABILITY_SESSIONS = "hugagent.sessions"
# Reported only while the macOS accessibility host (embedded Cua Driver) is usable.
CAPABILITY_UI_ELEMENTS = "ui.elements"
# The complete action vocabulary. The cloud validates against it and pairs devices with it.
# ``read`` and ``steps`` are the batch commands; the others are single actions older clouds send.
DEVICE_ACTIONS = frozenset({"observe", "click", "double_click", "right_click", "move", "type", "key", "scroll",
                            "open_browser", "read", "steps"})
# Every capability a device may report (device_link, computer.devices).
DEVICE_CAPABILITIES = DEVICE_ACTIONS | {CAPABILITY_SESSIONS, CAPABILITY_UI_ELEMENTS}
# Key names a step may press, and the name the driver sends (device_link.driver, computer.computer, computer.steps).
DEVICE_KEYS = {"enter": "enter", "tab": "tab", "escape": "esc", "backspace": "backspace", "ctrl+a": "ctrl+a", "ctrl+c": "ctrl+c", "ctrl+v": "ctrl+v", "alt+left": "alt+left",
               "up": "up", "down": "down", "left": "left", "right": "right", "home": "home", "end": "end", "delete": "delete", "pageup": "pageup", "pagedown": "pagedown",
               "ctrl+l": "ctrl+l", "ctrl+t": "ctrl+t", "ctrl+w": "ctrl+w", "ctrl+z": "ctrl+z", "ctrl+x": "ctrl+x", "ctrl+r": "ctrl+r", "ctrl+f": "ctrl+f"}
# Contract A.2: the fields a step of a ``steps`` command may carry (device_link.driver, computer.steps).
DEVICE_STEP_FIELDS = frozenset({"type", "element", "x", "y", "text", "key", "keys", "amount", "direction", "url", "path"})
# Skills that teach each computer mode (device_link.driver, device_link.ui_host, computer.steps).
DEVICE_SKILLS = {"elements": "pa-computer-macos", "pixels": "pa-computer-pixels"}
# Receipt of an action that may have reached the screen before it failed: never retried
# (device_link.dispatch, device_link.runner).
LOCAL_FAILURE = {"outcome_unknown": True, "error": "local_failure; check the result before retry"}

# User-facing text and prompt fragments; they also reach IM, so they are text, not UI keys.
# Acknowledgement placeholder, edited into the reply or recalled (channels.im_actions, channel_bridge).
ACK_PLACEHOLDER = "收到，我看一下…"
# Reply to a private message from an account the owner has not listed (channels.owner_binding, channel_bridge).
NOT_LISTED_REPLY = ("这个账号还不在机器人的白名单里。主人请在网页端个人助理的「接入频道」里，"
                    "从「最近私聊过机器人的账号」中把自己的账号加入白名单。")
# Sent when a turn produced no answer (router.kinds, router.turn).
TURN_FAILED_REPLY = "抱歉，这条消息没有处理成功。可以在 Personal Agent 网页的「需要你处理」中重新处理，或稍后再发一次。"
# Told after a proactive turn tried to change the persona and was restored (proactive_guard, router.turn).
PROACTIVE_RESTORED_NOTE = "这次处理中有内容试图修改我的设定，已还原。"
# Failure notes of a proactive task (scheduling.proactive_tasks, tasks.service, worker.executor).
PROACTIVE_FAILED_NOTE = "主动服务未完成"
PROACTIVE_INTERRUPTED_NOTE = "主动服务被中断"
PROACTIVE_REVOKED_NOTE = "智能体已暂停或权限已收回，主动服务已停止"
# Task progress while an approval is pending (tasks.worker, worker.settle).
AWAITING_APPROVAL = "等待你批准操作"
# Told to the Worker when an activation resumes after a transient failure (worker.activation, worker.executor).
ACTIVATION_RETRY_NOTE = "上一次执行因临时故障中断（{reason}）。继续完成任务，不要重复已经完成的外部操作。"
# Refusal while another writer holds the memory lease (memory.store, api.memory).
MEMORY_LOCKED_MESSAGE = "记忆文件正在写入（可能是 Dreaming 或另一次保存），请稍后再试"
# Default agent name before the user picks one (workspace.persona, identity.service, scheduling.heartbeat).
DEFAULT_NAME = "Hugo"
# End of the per-turn context block the Router prepends to a message (router.context, router.turn).
CONTEXT_CLOSE = "\n</turn_context>"

# One file the agent receives, sends or moves in or out of its computer: the documented
# "20 MiB per file" (channel_bridge, delivery, tasks.attachments, tasks.service, computer.sandbox).
FILE_MAX_BYTES = 20 * 1024 * 1024
# Characters of a task goal and of a message, and attachments per task (tasks.task_ops, api.schemas).
TASK_GOAL_MAX_CHARS = 20000
TASK_MAX_INPUTS = 10
# A task's short name: the title the agent gave it, or the start of its goal (models, tasks.service, tasks.task_ops).
TASK_TITLE_MAX_CHARS = 80
# Characters of an agent name (identity.service, api.schemas).
NAME_MAX_CHARS = 30
# Concurrent tasks of an agent: the default and the upper bound (identity.service, api.schemas).
DEFAULT_CONCURRENCY = 3
MAX_CONCURRENCY = 8
# At most this many updates enter one boundary or activation; the rest follow at the next one
# (worker.inputs, worker.activation, worker.executor).
INPUTS_BATCH = 30
# Longest a Worker command may run in the background, in seconds (worker.executor, worker.tools).
BACKGROUND_LIMIT_S = 30 * 60
# One desktop, one user of it at a time: the agent and the owner share this lease, in seconds
# (computer.computer, computer.human_control).
COMPUTER_LEASE_TTL_S = 45
# A device that reported nothing for this long (seconds) is offline. The desktop sends a heartbeat
# every 5 s with requests capped at 10 s, so one lost or slow report never crosses it (computer.devices, conversation.live).
DEVICE_ONLINE_WINDOW_S = 20
# How long the cloud waits for, and the device may spend on, each batch command, in seconds
# (device_link.driver, device_link.dispatch, computer.computer, computer.devices).
DEVICE_COMMAND_SECONDS = {"read": 15, "steps": 75}
# How long a session operation may take on the device, in seconds (sessions.session_queue, sessions.session_tool).
SESSION_DEADLINE_S = 60
# A receipt that arrives just as the deadline passes is still accepted: the desktop's own
# timeout receipt is written at its deadline and needs a moment to travel (session_queue, session_manager).
SESSION_RECEIPT_GRACE_S = 5.0
# Characters of a session tool result (sessions.session_tool, tools.tools).
SESSION_OUTPUT_CHARS = 20000
# A proactive task reads several chats in one run, and every result stays in its context (session_tool, tools.tools).
PROACTIVE_OUTPUT_CHARS = 6000
# A matter told is not raised again for this long; after it, once more while it is still there
# (scheduling.heartbeat, scheduling.proactive_probe).
RETELL_SEC = 3 * 86400
# Attempts of one Dreaming run before it is given up (memory.dreaming.runs, memory.dreaming.finish).
DREAMING_MAX_ATTEMPTS = 5
# Memory wiki sizes (memory.lint, memory.dreaming.agents, memory.inject, workspace.prompting).
# One topic page.
MEMORY_PAGE_MAX_BYTES = 32 * 1024
# A page longer than this gets a "current picture" section first.
CURRENT_PICTURE_AFTER_CHARS = 8000
# The whole wiki, and its share of the source text it was built from.
WIKI_MAX_BYTES = 2 * 1024 * 1024
WIKI_MAX_RATIO = 0.5
# Injected every turn: the pinned section of MEMORY.md and the head of _index.md.
PINNED_MAX_CHARS = 6000
INDEX_HEAD_MAX_CHARS = 6000
# Lines of the "Where to start" list in _index.md.
WHERE_TO_START_MAX_LINES = 40
# Days without a source before a page is archived, then deleted (memory.lifecycle, memory.dreaming.report).
ARCHIVE_IDLE_DAYS = 60
DELETE_IDLE_DAYS = 90
# Persona files injected into the prompt: one file, USER.md, and all of them (workspace.prompting).
CONTEXT_FILE_MAX_CHARS = 20000
USER_FILE_MAX_CHARS = 4000
CONTEXT_TOTAL_MAX_CHARS = 60000
# Workspace files the editor may change, and may read (workspace.files, scheduling.proactive_guard).
EDIT_MAX_BYTES = 256 * 1024
READ_MAX_BYTES = 1024 * 1024
# Workspace tree listing: default page and the most one request may ask for (workspace.files, api.workspace).
TREE_MAX_ENTRIES = 2000
TREE_LIMIT_MAX = 20000

# Root of the permanent workspace inside the computer (workspace, api, tools, identity.capabilities).
WORKSPACE = "/workspace"
# The only folder the file tools of a proactive task may write to (scheduling.proactive_tasks, tools.front_tools).
PROACTIVE_DRAFTS = "/workspace/drafts/"
# UID of task commands in the computer; workspace files belong to it (workspace.files).
TASK_UID = 1000
# Layout of the permanent computer image, docker/personal-agent/Dockerfile.personal-agent and its
# entrypoint: built apart from the backend, so keep both sides in step (computer.*, sessions.session_cli_install).
SANDBOX_PYTHON = "/opt/python/current/bin/python3"
DESKTOP_HOME = "/home/pa-desktop"
DESKTOP_PRIVATE = "/run/pa-desktop"
# Desktop input runs as the desktop user; task Bash runs as UID 1000 and cannot read its files.
DESKTOP_RUN = {"uid": 1001, "gid": 1001, "working_directory": DESKTOP_HOME,
               "envs": {"EXECD_ACCESS_TOKEN": "", "DISPLAY": ":99", "XAUTHORITY": DESKTOP_PRIVATE + "/.Xauthority", "HOME": DESKTOP_HOME}}
# Port of the desktop stream in the image (docker/personal-agent/desktop/pa-stream.py; computer.live_stream).
STREAM_PORT = 6090
# Manifest of the platform skills and plugins synced into a workspace (capability_sync.store, capability_sync.runner).
SYNC_MANIFEST = ".synced.json"
# Sentinel queued to sync every owner whose binding names a platform skill or plugin
# (capability_sync.background, capability_sync).
SYNC_ALL_OWNERS = object()
# Image types an output resource may have, with their file extensions (delivery.delivery_resources, delivery.delivery).
IMAGE_EXTENSIONS = {"image/png": (".png",), "image/jpeg": (".jpg", ".jpeg")}

# Persona files in the workspace, relative to WORKSPACE (workspace.*, scheduling.*, router.context, memory.migration).
# Files every workspace must have.
REQUIRED_FILES = ("AGENTS.md", "SOUL.md", "IDENTITY.md")
# Files injected into the prompt, in order.
CONTEXT_FILES = ("AGENTS.md", "SOUL.md", "IDENTITY.md", "USER.md", "BOOTSTRAP.md", "MEMORY.md")
# The profile files the persona editor shows.
PROFILE_FILES = ("SOUL.md", "IDENTITY.md", "USER.md")
HEARTBEAT_FILE = "HEARTBEAT.md"
BOOTSTRAP_FILE = "BOOTSTRAP.md"
# What each workspace file and folder is for, shown in the workspace view and the prompt.
FILE_ROLES = {
    "AGENTS.md": "运行手册：工作区约定、记忆规则、红线",
    "SOUL.md": "人格：性格、语气、边界",
    "IDENTITY.md": "身份：名字、形象、风格、签名表情",
    "USER.md": "用户画像：用户明确说过的稳定偏好与长期指令",
    "BOOTSTRAP.md": "首次运行仪式：完成后由智能体删除",
    "MEMORY.md": "置顶记忆：## 置顶 段只收用户明确要求记住的话，每轮注入",
    "HEARTBEAT.md": "心跳清单：定期检查的事项",
    "DREAMS.md": "Dreaming 整理报告：观察、更新、去重和冲突",
    "memory": "记忆 wiki：按主题组织的页面 memory/<type>-<name>.md",
    "memory/_index.md": "记忆目录：Where to start 与分组，开头每轮注入",
    "memory/_schema.md": "记忆写作规则：平台写入，不能修改",
    "journal": "每日记录：平台自动写的 journal/YYYY-MM-DD.md 流水账，只读",
    "work": "任务目录：每个任务一个子目录",
    "outputs": "产出目录",
    "scratch": "临时目录",
}
# Prompt pool part of each persona file's template (workspace.persona, memory.migration).
TEMPLATE_PARTS = {
    "AGENTS.md": "template_agents",
    "SOUL.md": "template_soul",
    "IDENTITY.md": "template_identity",
    "USER.md": "template_user",
    "MEMORY.md": "template_memory",
    "BOOTSTRAP.md": "template_bootstrap",
    "HEARTBEAT.md": "template_heartbeat",
}
# Default prompt files of the workspace (workspace.prompting, memory.migration).
PROMPT_DIR = Path(__file__).resolve().parent / "workspace" / "prompts"

# The memory wiki on disk, relative to WORKSPACE (memory.*, workspace.*, tools.*, api.memory).
MEMORY_DIR = "memory"
MEMORY_SCHEMA_FILE = MEMORY_DIR + "/_schema.md"
MEMORY_INDEX_FILE = MEMORY_DIR + "/_index.md"
USER_FILE = "USER.md"
MEMORY_FILE = "MEMORY.md"
DREAMS_FILE = "DREAMS.md"
# Platform-written daily records, journal/YYYY-MM-DD.md.
JOURNAL_DIR = "journal"

# A source a memory fact came from: conv-, chan- or task-<id> (memory.sources, memory.lint, memory.store).
SOURCE_ID = re.compile(r"^(conv|chan|task)-([A-Za-z0-9_.:-]{1,120})$")
# A dated source tag in a page, "[src: <id> | as-of: YYYY-MM-DD]" (memory.page, memory.lint, memory.lifecycle).
SOURCE_TAG = re.compile(r"\[src:\s*([^\]|]+?)\s*\|\s*as-of:\s*(\d{4}-\d{2}-\d{2})\s*\]")
# A link to another topic page, [[slug]] (memory.page, memory.lint).
MEMORY_LINK = re.compile(r"\[\[([a-z0-9-]+)\]\]")
# Parts of a tag that names a matter, as models really write them: "(chat:c_1:179)", "(ref: chat_1)", "（run_7f）".
# An id is ASCII; without "ref" in front it carries a digit, or after "kind:" also "_" or "/" (scheduling.heartbeat).
TAG_ID = r"[!-'*-~]{1,300}"
TAG_KINDS = r"(?:task|approval|run|chat|email|news|pa|msg)"
# A line that is only a tag, whatever it names. Models make tags up ("(ref: drafts)", "(ref: device:dev_1)",
# "(security:mail)"): every line that is "(ref ...)" or "(word:id)" with an ASCII id is taken out of what
# the user reads, and only a proactive_told._KNOWN_TAG is a matter that was told. "(run_once)", "（task:清理）" and an
# address in brackets stay: they are text (scheduling.heartbeat, router.turn).
TAG_LINE = re.compile(r"^[ \t]*[(（][ \t]*(?:ref\b[^()（）\n]{0,300}|(?!https?[:：])[a-z][a-z_]{1,19}[:：]" + TAG_ID
                      + "|" + TAG_KINDS + r"_(?=[!-'*-~]*\d)" + TAG_ID + r")[ \t]*[)）][ \t]*$", re.MULTILINE)

# change_signal keys the claim loops wait on (claim_signals announces them): there may be a Trigger for
# the Router (conversation.router.scheduler) or a queued task for the worker (worker.executor).
TURNS_SIGNAL = "personal-agent:turns"
TASKS_SIGNAL = "personal-agent:tasks"
