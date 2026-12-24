"""The files of proactive checks in the workspace: the owner's list (HEARTBEAT.md) and the drafts
that proactive tasks leave for the owner."""

import logging
import os
import re
import stat
import time

from personal_agent.constants import DEFAULT_NAME, HEARTBEAT_FILE

log = logging.getLogger(__name__)

# The heading of the untouched empty template of the older heartbeat.
_LEGACY_HEADING = "# HEARTBEAT.md - 心跳清单"
# Drafts of proactive tasks (/workspace/drafts/) are removed after this.
_DRAFTS_DIR = "drafts"
_DRAFT_KEEP_SEC = 14 * 86400
_DRAFT_SWEEP_SEC = 6 * 3600


def checklist_items(text):
    """The checklist without comments, headings, blank lines and empty list items."""
    text = re.sub(r"<!--.*?-->", "", text or "", flags=re.DOTALL)
    lines = []
    for line in text.split("\n"):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if re.fullmatch(r"([-*+]|\d+[.)])(\s*\[[ xX]?\])?", stripped):
            continue
        lines.append(line.rstrip())
    return "\n".join(lines).strip()


def read_checklist(agent_id):
    from personal_agent.workspace.files import WorkspaceUnavailable, read_text

    try:
        return read_text(agent_id, HEARTBEAT_FILE)
    except (WorkspaceUnavailable, OSError):
        return None


def ensure_checklist(agent_id, name=None, first=False):
    """Write the default list when HEARTBEAT.md is missing; with first, also when it is still the untouched
    empty template of the older heartbeat. A list the user changed or emptied is never replaced.
    True when written, False when left as it is, None when the workspace could not be reached.

    Called once, when the scheduler first looks at the agent (_look): an empty list is how the user stops
    the checks, so it must not be filled again later. It opens its own sessions: call it without a row lock.
    """
    from personal_agent.workspace.files import WorkspaceUnavailable, read_file, write_file
    from personal_agent.workspace.persona import ensure_seeded
    from personal_agent.workspace.prompting import prompt_part

    try:
        ensure_seeded(agent_id)
        template = prompt_part("template_heartbeat").replace("{name}", name or DEFAULT_NAME) + "\n"
        # read_file raises LookupError for a missing file.
        try:
            current = read_file(agent_id, HEARTBEAT_FILE)
        except LookupError:
            current = None
        if current is None:
            write_file(agent_id, HEARTBEAT_FILE, template, expected="")
            return True
        if not first:
            return False
        body = re.sub(r"<!--.*?-->", "", current["content"] or "", flags=re.DOTALL).strip()
        if body != _LEGACY_HEADING:
            return False
        write_file(agent_id, HEARTBEAT_FILE, template, expected=current["etag"])
        return True
    except ValueError:
        # The file changed while it was looked at (another worker seeding it, or the user saving): nothing is
        # decided yet. The next cycle reads it again; a list the user wrote is then left as it is.
        return None
    except (WorkspaceUnavailable, LookupError, PermissionError, OSError) as exc:
        log.info("Proactive list not written (%s)", type(exc).__name__)
        return None


def has_news(text):
    """Whether the list asks for news: its checks look on the internet, and their summaries give web addresses."""
    return bool(re.search(r"资讯|新闻|news", checklist_items(text), re.IGNORECASE))


def _sweep(fd, cutoff, depth=0):
    """Remove the files older than cutoff below the open directory fd. Links are removed, never followed."""
    removed = 0
    for name in os.listdir(fd):
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                if depth >= 4:
                    continue
                sub = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    removed += _sweep(sub, cutoff, depth + 1)
                finally:
                    os.close(sub)
            elif info.st_mtime < cutoff:
                os.unlink(name, dir_fd=fd)
                removed += 1
        except OSError:
            continue
    return removed


def clean_drafts(agent_id, now=None):
    """Remove one agent's drafts of proactive tasks (/workspace/drafts/) that are older than 14 days."""
    from personal_agent.workspace.files import WorkspaceUnavailable, _open_dir, local_workspace

    try:
        fd = _open_dir(local_workspace(agent_id), [_DRAFTS_DIR])
    except (WorkspaceUnavailable, OSError):
        return 0
    try:
        return _sweep(fd, (now or time.time()) - _DRAFT_KEEP_SEC)
    finally:
        os.close(fd)


_drafts_swept = 0.0


def sweep_drafts(now=None):
    """clean_drafts for every workspace on this backend's volume, a few times a day."""
    global _drafts_swept
    from personal_agent.workspace.files import WorkspaceUnavailable, local_workspace

    if time.monotonic() - _drafts_swept < _DRAFT_SWEEP_SEC and _drafts_swept:
        return 0
    _drafts_swept = time.monotonic()
    try:
        root = local_workspace("x").parent.parent
        names = [entry.name for entry in os.scandir(root) if entry.is_dir(follow_symlinks=False)]
    except (WorkspaceUnavailable, OSError):
        return 0
    return sum(clean_drafts(name, now) for name in names)
