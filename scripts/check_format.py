#!/usr/bin/env python3
"""Fail when a change makes Python formatting worse (black, isort).

Most existing files were never run through the formatters, so checking the whole tree
reports thousands of old files and says nothing about a change. Compared with the base
revision, this requires: a new file is formatted, and a file that was formatted stays so.

    python3 scripts/check_format.py                 # against the upstream branch
    python3 scripts/check_format.py --base <rev>
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import black
import isort

_ROOT = Path(__file__).resolve().parents[1]


def _git(*args: str, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=_ROOT, capture_output=True, text=True)
    if check and done.returncode:
        sys.exit(f"git {' '.join(args)}: {done.stderr.strip()}")
    return done.stdout


def _default_base() -> str:
    upstream = _git("rev-parse", "--abbrev-ref", "@{upstream}", check=False).strip()
    return _git("merge-base", "HEAD", upstream).strip() if upstream else "HEAD"


def _problems(source: str, mode: black.Mode, config: isort.Config) -> list[str]:
    found = []
    try:
        if black.format_str(source, mode=mode) != source:
            found.append("black")
    except black.InvalidInput as error:
        found.append(f"black ({error})")
    if isort.code(source, config=config) != source:
        found.append("isort")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", help="revision to compare with")
    base = parser.parse_args().base or _default_base()
    settings = black.parse_pyproject_toml(str(_ROOT / "pyproject.toml"))
    mode = black.Mode(
        line_length=settings["line_length"],
        target_versions={black.TargetVersion[v.upper()] for v in settings["target_version"]},
    )
    config = isort.Config(settings_path=str(_ROOT))

    changed = {}  # path now -> path at the base; a moved file is held to what it was before
    listed = _git("diff", "--name-status", "-M", "-l0", "--diff-filter=AMR", base, "--", "*.py")
    for line in listed.splitlines():
        _, *paths = line.split("\t")
        changed[paths[-1]] = paths[0]
    untracked = _git("ls-files", "--others", "--exclude-standard", "--", "*.py")
    failures = 0
    names = sorted({*changed, *untracked.splitlines()})
    for name in names:
        now = _problems((_ROOT / name).read_text(encoding="utf-8"), mode, config)
        if not now:
            continue
        before = subprocess.run(
            ["git", "show", f"{base}:{changed.get(name, name)}"],
            cwd=_ROOT,
            capture_output=True,
            text=True,
        )
        known = [] if before.returncode else _problems(before.stdout, mode, config)
        # Compare by tool: black's parse error text may differ between revisions.
        known_tools = {problem.split()[0] for problem in known}
        added = [problem for problem in now if problem.split()[0] not in known_tools]
        if added:
            failures += 1
            print(f"{name}: needs {', '.join(added)}")
    if failures:
        print("Format these files with: black <file> && isort <file>")
        return 1
    print(f"Format check passed ({len(names)} changed file(s) against {base[:12]}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
