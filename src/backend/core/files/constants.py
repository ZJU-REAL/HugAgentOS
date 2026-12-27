"""Constants shared across the files domain: artifacts, content blocks, spaces.

Only the standard library and other ``constants`` modules may be imported here.
Block ids, artifact sources and the mount tag are stored or read by another
process: move them, never edit them.

Not here on purpose: ``content/content_blocks_constants.py`` keeps the default
page/app/prompt payloads, which embed the product name read from settings.
"""

# ── Value vocabularies ───────────────────────────────────────────────────────

# Canonical source values stored in Artifact.extra_data["source"]
# (artifacts/reader.py, core/chat/context.py, core/llm/runtime/file_context.py).
SOURCE_USER_UPLOAD = "user_upload"
# Artifact written by the agent or a tool.
SOURCE_AI_GENERATED = "ai_generated"

# Snapshot section → ContentBlock id of a docs/config block
# (content/content_blocks.py, api/routes/v1/content.py FULL and CE, features/workbench).
DOCS_BLOCK_MAP = {
    "updates": "docs_updates",
    "capabilities": "docs_capabilities",
    "prompt_hub": "prompt_hub",
    "page_config": "page_config",
    "app_config": "app_config",
}
# Snapshot sections no longer imported (content/content_blocks.py).
RETIRED_BLOCK_ALIASES = {"homepage_shortcuts"}
# Blocks whose payload is a dict, not a list (content_blocks.py, branding.py, api content routes).
DICT_PAYLOAD_BLOCKS = {"page_config", "prompt_versions", "app_config"}
# Snapshot alias of the prompt version pool. The pool itself is stored in the
# prompt_pool_* tables; snapshots keep this alias and the legacy document shape.
# Same value as core/db/prompt_pool_upgrade.LEGACY_BLOCK_ID (frozen migration copy).
PROMPT_VERSIONS_ALIAS = "prompt_versions"
# Snapshot section → prompt block (content_blocks.py, api/routes/v1/content.py).
PROMPT_BLOCK_MAP = {
    PROMPT_VERSIONS_ALIAS: "prompt_versions",
    "prompt_hub": "prompt_hub",
}
# Version written into exported content snapshots (content_blocks.py, api/routes/v1/content.py).
SNAPSHOT_SCHEMA_VERSION = 1

# File extension → parser kind (content/file_parser.py).
PARSER_EXT_MAP: dict[str, str] = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".doc": "doc_wps",
    ".wps": "doc_wps",
    ".txt": "txt",
    ".xlsx": "xlsx",
    ".xls": "xls",
    ".et": "xls",  # WPS Spreadsheets
    ".csv": "csv",
    ".pptx": "pptx",
    ".dps": "dps",  # WPS Presentation
}
# Extensions the parser passes through as plain text (content/file_parser.py).
PARSER_RAW_TEXT_EXTS = {
    ".html", ".htm",
    ".md", ".markdown",
    ".json", ".jsonl", ".ndjson",
    ".yaml", ".yml",
    ".toml", ".ini", ".cfg",
    ".xml", ".svg",
    ".log",
    ".py", ".js", ".ts", ".tsx", ".jsx", ".sh", ".bash",
    ".css", ".scss",
    ".tex", ".rst",
    ".sql",
}
# Every extension the parser accepts, as listed by api/routes/v1/file_parse.py.
PARSER_SUPPORTED_EXTENSIONS = list(PARSER_EXT_MAP.keys()) + sorted(PARSER_RAW_TEXT_EXTS)

# Extensions editable as text online (artifacts/text.py, spaces/text.py).
EDITABLE_TEXT_EXTENSIONS = frozenset(
    "md markdown mdx txt log csv tsv json json5 jsonl ndjson xml yaml yml ini conf "
    "env toml lock py js ts tsx jsx mjs cjs html htm css scss sass less "
    "sh bash zsh fish ps1 bat cmd go rs java kt swift c cpp cc h hpp rb php r "
    "sql graphql gql proto vue svelte astro".split()
)

# Sandbox metadata tag carrying the space mount revision (spaces/mounts.py, spaces/sandbox.py,
# transport/object_fs.py, personal_agent/computer/sandbox.py). The OpenSandbox controller
# reads the same string as ``REVISION`` in docker/opensandbox-server/opensandbox_mount_recovery.py.
MOUNT_REVISION_TAG = "hugagent-space-revision"

# ── Limits and timeouts ──────────────────────────────────────────────────────

# Size of the pieces a ranged read yields (storage/local.py, storage/s3.py, storage/oss.py).
READ_CHUNK_BYTES = 1024 * 1024

# Largest text file editable online (artifacts/text.py, spaces/text.py).
EDITABLE_TEXT_MAX_BYTES = 2 * 1024 * 1024
# Largest archive the archive browser opens (content/archive_browser.py, api/routes/file_archive.py).
MAX_ARCHIVE_BYTES = 100 * 1024 * 1024

# ── Paths and file names ─────────────────────────────────────────────────────

# Directory name of the space sync baseline inside a sandbox (spaces/transport/sync, spaces/sandbox.py).
SYNC_STATE_DIR_NAME = ".hugagent-sync"
# Absolute path of that baseline: root-owned, outside every space copy, survives workspace reset.
SYNC_STATE_DIR = "/workspace/" + SYNC_STATE_DIR_NAME
