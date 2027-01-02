"""Workspace persona files (OpenClaw style) and the Personal Agent system prompt.

The agent's persona, user model and memory live as Markdown files at the root of its
permanent workspace. They are injected into every task prompt, below the platform
rules, which always take precedence. Platform rules and the files' seed templates are
prompt parts, edited in the Config console. The backend reads the host side of the workspace
volume and never follows a link: the task user owns these files.
"""
import os

from personal_agent.workspace.files import (
    WorkspaceUnavailable, _open_dir, _own, _raw, create_workspace, etag, local_workspace, read_file, write_file,
)
from personal_agent.workspace.prompting import prompt_part
from personal_agent.constants import BOOTSTRAP_FILE, DEFAULT_NAME, PROFILE_FILES, TEMPLATE_PARTS

def seed(ident, name=None):
    """Create missing default files once per workspace. Returns True when files were written.

    BOOTSTRAP.md is only written into a brand-new workspace, like OpenClaw's first-run ritual.
    Existing files are never overwritten.
    """
    fd = _open_dir(create_workspace(ident), [])
    try:
        def exists(rel):
            try: os.stat(rel, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError: return False
            return True
        fresh = not any(exists(rel) for rel in ("AGENTS.md", "SOUL.md", "IDENTITY.md", "USER.md", "memory", "journal"))
        wrote = False
        for rel, part_id in TEMPLATE_PARTS.items():
            if rel == "BOOTSTRAP.md" and not fresh: continue
            if exists(rel): continue
            body = prompt_part(part_id).replace("{name}", name or DEFAULT_NAME) + "\n"
            out = os.open(rel, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            with os.fdopen(out, "wb") as handle: handle.write(body.encode("utf-8"))
            _own(rel, fd)
            wrote = True
    finally:
        os.close(fd)
    _seed_memory(ident)
    return wrote

def _seed_memory(ident, config=None):
    """The wiki's own files (memory/_schema.md, memory/_index.md) and the old-layout migration.
    Runs for every workspace, new or old; a concurrent write holding the lock defers it to the next turn."""
    from personal_agent.memory import seed as memory_seed
    try: memory_seed.seed(ident, config)
    except BlockingIOError: pass

def ensure_seeded(ident):
    """Seed the persona files once (the flag keeps a deliberately deleted file from coming back);
    the wiki's own files are checked every time."""
    from core.foundation.db.engine import SessionLocal
    from personal_agent.models import PersonalAgent
    with SessionLocal() as db:
        row = db.get(PersonalAgent, ident)
        if row is None: return False
        config = dict(row.config or {})
        seeded, name = config.get("workspace_seeded"), config.get("name")
    if seeded:
        _seed_memory(ident, config)
        return False
    seed(ident, name)
    # What the profile files looked like when seeded: a change to one of them ends the first run.
    hashes = {rel: etag(data) for rel in PROFILE_FILES if (data := _raw(ident, rel)) is not None}
    with SessionLocal() as db:
        row = db.query(PersonalAgent).filter(PersonalAgent.id == ident).with_for_update(key_share=True).one()
        row.config = {**(row.config or {}), "workspace_seeded": True, "seed_hashes": hashes}
        db.commit()
    return True

def _configured(ident, config):
    """Only profile changes finish onboarding; automatic journals do not."""
    seeded = config.get("seed_hashes") or {}
    for rel in PROFILE_FILES:
        data = _raw(ident, rel)
        if data is None: continue
        # A workspace seeded before the hashes were kept compares with the template.
        expected = seeded.get(rel) or etag((prompt_part(TEMPLATE_PARTS[rel]).replace("{name}", config.get("name") or DEFAULT_NAME) + "\n").encode("utf-8"))
        if etag(data) != expected: return True
    return False

def settle_bootstrap(ident, config):
    """True while the first run is pending. Like OpenClaw, the platform removes BOOTSTRAP.md once
    the workspace is configured; the agent never has to delete it. config is the agent's config."""
    root = local_workspace(ident)
    if _raw(ident, BOOTSTRAP_FILE) is None: return False
    if not _configured(ident, config or {}): return True
    fd = _open_dir(root, [])
    try: os.unlink(BOOTSTRAP_FILE, dir_fd=fd)
    except FileNotFoundError: pass
    finally: os.close(fd)
    return False

def _is_name_line(line):
    return line.lstrip().startswith("- **名字：**") or line.lstrip().lower().startswith("- **name:**")

def identity_name(content):
    """The name on the name line of IDENTITY.md, or None when there is no usable one."""
    for line in (content or "").split("\n"):
        if _is_name_line(line):
            value = line[line.index("**", line.index("**") + 2) + 2:].strip()
            # A placeholder such as "_(...)_" is not a name.
            return value if value and not value.startswith("_") else None
    return None

def sync_name(ident, name):
    """Settings rename: rewrite the name line of IDENTITY.md, if the file still has one."""
    try: current = read_file(ident, "IDENTITY.md")
    except (WorkspaceUnavailable, LookupError, PermissionError): return
    if current["binary"] or current["truncated"]: return
    lines, changed = current["content"].split("\n"), False
    for index, line in enumerate(lines):
        if _is_name_line(line):
            prefix = line[:line.index("**", line.index("**") + 2) + 2]
            lines[index] = prefix + " " + name
            changed = True
            break
    if changed:
        try: write_file(ident, "IDENTITY.md", "\n".join(lines), current["etag"])
        except (ValueError, PermissionError, OSError): pass
