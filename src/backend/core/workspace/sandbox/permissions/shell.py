"""Shell command scanning for the local command classifier.

String-level heuristics only: see :mod:`core.workspace.sandbox.permissions.evaluator`.
"""

from __future__ import annotations

import re
import shlex
from typing import Iterator, List, Optional

from core.workspace.sandbox.constants import (
    CREDENTIAL,
    DELETE,
    NETWORK,
    PRIVILEGE,
    SYSTEM_WRITE,
)
from core.workspace.sandbox.permissions.paths import looks_like_path, resolve

_WRITE_ALL_OPERANDS = {
    "rm",
    "rmdir",
    "unlink",
    "shred",
    "touch",
    "mkdir",
    "chmod",
    "chown",
    "truncate",
    "tee",
    "remove-item",
    "set-content",
    "add-content",
    "out-file",
    "new-item",
    "rename-item",
    "set-itemproperty",
    "new-itemproperty",
    "del",
    "erase",
    "rd",
    "md",
}
_WRITE_DESTINATION_ONLY = {"cp", "copy", "install", "ln", "copy-item"}
_WRITE_SOURCE_AND_DESTINATION = {"mv", "move", "move-item", "ren", "rename"}

# Danger tables, per platform: (category, regex over the *raw* command string). Regexes are
# deliberately broad; a false positive only asks for confirmation. Bare command names must
# match in *command position* only: a plain ``\brm\b`` also fires on ``docker run --rm`` or
# ``npm rm``, and needless prompts train users to click through them.

# Start of a command: line start, a shell separator, a subshell opener, or one
# of the dispatchers that take a command as their argument.
_CMD_START = r"(?:^|[\n;&|(`]+|\$\(|(?:-execdir|-exec)\s+)\s*"

# Wrappers that precede the real command without changing its identity.
_CMD_WRAPPERS = r"(?:(?:sudo|doas|env|command|nohup|time|xargs)\s+(?:-\S+\s+)*)*"


def _command_re(names: str) -> "re.Pattern[str]":
    """Compile a danger pattern that only matches ``names`` in command position.

    The trailing guard is stricter than ``\\b``, which would take ``ssh-keygen`` for ``ssh``.
    """
    return re.compile(_CMD_START + _CMD_WRAPPERS + r"(?:\S*/)?(?:" + names + r")(?![\w.-])", re.I)


_POSIX_DANGER = [
    (DELETE, _command_re(r"rm|rmdir|unlink|shred")),
    # Destructive flag shape, wherever it appears (``find … -exec rm -rf`` and
    # friends), so position anchoring can never weaken the obvious case.
    (DELETE, re.compile(r"\brm\s+(-\w*\s+)*-\w*[rf]", re.I)),
    (DELETE, re.compile(r"\bmkfs\b|\bdd\b.*\bof=/dev/", re.I)),
    (SYSTEM_WRITE, re.compile(r">>?\s*/(etc|usr|bin|sbin|boot|sys|System|Library)\b", re.I)),
    (SYSTEM_WRITE, re.compile(r"\b(chmod|chown)\b.*\s/(etc|usr|bin|sbin|System)\b", re.I)),
    (NETWORK, _command_re(r"curl|wget|nc|ncat|scp|sftp|ssh|telnet")),
    (NETWORK, re.compile(r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba)?sh\b", re.I)),
    (PRIVILEGE, _command_re(r"sudo|doas|su")),
    # macOS keychain / freedesktop secret service / kernel keyring: the same
    # stores the desktop client itself keeps the session token in.
    (CREDENTIAL, _command_re(r"security|secret-tool|keyctl|gnome-keyring(-daemon)?")),
]

_WINDOWS_DANGER = [
    (DELETE, _command_re(r"del|erase|rd|rmdir|Remove-Item")),
    (DELETE, re.compile(r"\bformat\b|\bRemove-Item\b.*-Recurse", re.I)),
    (SYSTEM_WRITE, re.compile(r"[A-Za-z]:\\(Windows|Program Files)\b", re.I)),
    (SYSTEM_WRITE, re.compile(r"\breg\s+(add|delete)\b.*HKLM", re.I)),
    (NETWORK, _command_re(r"Invoke-WebRequest|iwr|curl|wget|certutil|bitsadmin")),
    (PRIVILEGE, re.compile(r"\brunas\b|-Verb\s+RunAs", re.I)),
    (CREDENTIAL, _command_re(r"cmdkey|vaultcmd")),
    (CREDENTIAL, re.compile(r"\b(Get-Credential|Get-StoredCredential|PasswordVault)\b", re.I)),
]


def _shell_tokens(command: str, platform: str) -> List[str]:
    try:
        if platform == "windows":
            return shlex.split(command, posix=False)
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        return list(lexer)
    except ValueError:
        # Unbalanced quotes etc. — fall back to whitespace split so we still scan.
        return command.split()


def _command_segments(command: str, platform: str) -> List[List[str]]:
    """Tokenize shell control-flow without splitting quoted separators."""
    segments: List[List[str]] = [[]]
    for token in _shell_tokens(command, platform):
        # Redirection groups contain ``<``/``>`` and stay in the command.  Pure
        # control groups delimit commands/pipeline stages.
        if token and set(token) <= {";", "&", "|"}:
            if segments[-1]:
                segments.append([])
            continue
        segments[-1].append(token)
    return [segment for segment in segments if segment]


def dangerous_categories(command: str, platform: str) -> List[str]:
    """The danger categories a command falls into, in table order."""
    table = _WINDOWS_DANGER if platform == "windows" else _POSIX_DANGER
    return list(dict.fromkeys(category for category, pattern in table if pattern.search(command)))


def mentioned_paths(command: str, cwd: str, platform: str) -> List[str]:
    """Every argument that names a path, whether read or written."""
    # strip redirection prefixes like >file or >>file
    tokens = (token.lstrip("<>") for token in _shell_tokens(command, platform))
    return [resolve(token, cwd, platform) for token in tokens if looks_like_path(token, platform)]


# Exact output-redirection operators (``>``, ``>>``, ``2>``, ``&>``, ``>&``) and
# the attached-target form (``>out.txt``) produced by the whitespace fallback
# tokenizer and by Windows non-POSIX splitting.
_REDIRECT_OP_RE = re.compile(r"^(?:\d*|&)(?:>>?|>&)$")

_REDIRECT_ATTACHED_RE = re.compile(r"^(?:\d*|&)>>?(?P<target>[^>].*)$")


# Wrappers skipped when looking for the command a segment runs.
_TRANSPARENT_COMMANDS = {"sudo", "doas", "env", "command", "nohup"}
_BARE_REDIRECTIONS = {"<", ">", ">>", "<<", "<<<"}
_GIT_WRITE_SUBCOMMANDS = {
    "add",
    "apply",
    "checkout",
    "switch",
    "restore",
    "reset",
    "clean",
    "commit",
    "merge",
    "rebase",
    "cherry-pick",
    "revert",
    "stash",
    "pull",
}


def write_targets(command: str, cwd: str, platform: str) -> List[str]:
    """Best-effort extraction of explicit filesystem mutation targets.

    Deliberately narrower than :func:`has_write_intent`: only targets clearly visible in the
    command can get a one-shot writable bind after approval; the OS sandbox confines the rest.
    """
    found: dict[str, None] = {}
    for segment in _command_segments(command, platform):
        for token in _redirection_targets(segment):
            target = token.lstrip("<>")
            # An explicit redirection also names a path when it is only a basename.
            # Descriptor duplication and unresolved shell variables are not literals.
            is_literal = bool(target) and not target.startswith(("$", "&"))
            if is_literal or looks_like_path(target, platform):
                found[resolve(target, cwd, platform)] = None
        for token in _operand_targets(segment, platform):
            target = token.lstrip("<>")
            if looks_like_path(target, platform):
                found[resolve(target, cwd, platform)] = None
    return list(found)


def _redirection_targets(segment: List[str]) -> Iterator[str]:
    """What a command's output redirections, and ``dd``'s ``of=``, write to.

    Only an *exact* operator counts: an argument that merely contains ``>`` (``"a->b"``)
    would turn its neighbour into a write and hand that path a real writable bind after
    approval.
    """
    for index, token in enumerate(segment):
        attached = _REDIRECT_ATTACHED_RE.match(token)
        if _REDIRECT_OP_RE.match(token):
            target = segment[index + 1] if index + 1 < len(segment) else None
            duplicates_descriptor = token.endswith(">&") and target and target.isdecimal()
            if target is not None and not duplicates_descriptor:
                yield target
        elif attached:
            yield attached.group("target")
        elif token.casefold().startswith("of="):
            yield token[3:]


def _executable_index(segment: List[str]) -> Optional[int]:
    """Where the executable stands, tolerating common wrappers and assignments."""
    for index, token in enumerate(segment):
        is_assignment = "=" in token and not token.startswith(("/", "\\"))
        if (
            token.casefold() in _TRANSPARENT_COMMANDS
            or is_assignment
            or token.startswith("-")
            or token in _BARE_REDIRECTIONS
        ):
            continue
        return index
    return None


def _operand_targets(segment: List[str], platform: str) -> List[str]:
    """The operands that the segment's command creates, changes or removes."""
    index = _executable_index(segment)
    if index is None:
        return []
    executable = segment[index].replace("\\", "/").rsplit("/", 1)[-1].casefold()
    args = segment[index + 1 :]
    path_args = [token for token in args if looks_like_path(token, platform)]

    def option_values(*flags: str) -> List[str]:
        return [args[args.index(flag) + 1] for flag in flags if flag in args[:-1]]

    if executable in _WRITE_DESTINATION_ONLY:
        # GNU cp/install support ``-t DIR``; otherwise the final path is the
        # destination and preceding paths are read-only sources.
        directory = option_values("-t", "--target-directory")[:1]
        return path_args and (directory or path_args[-1:])
    if executable in _WRITE_SOURCE_AND_DESTINATION:
        # Moving/renaming also removes or changes the source entry.
        return path_args
    if executable in _WRITE_ALL_OPERANDS:
        # PowerShell write cmdlets commonly spell the target after -Path.
        return path_args + option_values("-Path", "-LiteralPath", "-OutFile")
    if executable == "sed" and any(re.match(r"^-[A-Za-z]*i", arg) for arg in args):
        return path_args
    if executable == "patch":
        return option_values("-d", "--directory")
    if executable == "git" and any(arg.casefold() in _GIT_WRITE_SUBCOMMANDS for arg in args):
        return option_values("-C", "--git-dir", "--work-tree")
    return []


_POSIX_WRITE_INTENT = re.compile(
    r"(?:^|[;&|]\s*)(?:sudo\s+|env\s+)*"
    r"(?:rm|rmdir|unlink|shred|touch|mkdir|mktemp|cp|mv|install|ln|chmod|chown|"
    r"truncate|tee|patch|make|cmake|ninja|npm|pnpm|yarn|pip|uv|cargo)\b|"
    r"\bsed\s+[^;&|]*-[A-Za-z]*i\b|"
    r"\bgit\s+(?:add|apply|checkout|switch|restore|reset|clean|commit|merge|rebase|"
    r"cherry-pick|revert|stash|pull)\b|"
    r"(?:^|[^<])>>?\s*[^&]",
    re.I,
)

_WINDOWS_WRITE_INTENT = re.compile(
    r"\b(?:del|erase|rd|rmdir|copy|move|mkdir|md|ren|rename)\b|"
    r"\btype\b[^\r\n]*>\s*|"
    r"\b(?:Remove-Item|Set-Content|Add-Content|Out-File|New-Item|Copy-Item|Move-Item|"
    r"Rename-Item|Set-ItemProperty|New-ItemProperty)\b|"
    r"(?:^|[^<])>>?\s*[^&]",
    re.I,
)


def has_write_intent(command: str, platform: str) -> bool:
    """Whether a command looks like it changes files, even when no target is visible."""
    pattern = _WINDOWS_WRITE_INTENT if platform == "windows" else _POSIX_WRITE_INTENT
    return bool(pattern.search(command))
