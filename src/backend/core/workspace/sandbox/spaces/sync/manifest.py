"""Three-way comparison of object storage, the sandbox copy and the last sync.

Pure functions only: every decision about which side wins lives here, so the
sync rules can be tested without a sandbox or a bucket.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Remote:
    etag: str
    size: int
    modified: float = 0.0

    @property
    def md5(self) -> str | None:
        """S3 ETag of a single-part upload is the content MD5; multipart ETags are not."""
        value = self.etag.strip('"')
        return None if "-" in value else value.lower()


@dataclass(frozen=True)
class Local:
    size: int
    mtime_ns: int
    md5: str | None = None


@dataclass(frozen=True)
class Base:
    etag: str
    size: int
    mtime_ns: int


@dataclass
class Baseline:
    files: dict[str, Base] = field(default_factory=dict)
    dirs: set[str] = field(default_factory=set)
    # Remote files deliberately kept out of the copy, reported once each.
    skipped: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, data) -> "Baseline":
        if not isinstance(data, dict) or data.get("version") != 1:
            return cls()
        files = {}
        for rel, item in (data.get("files") or {}).items():
            try:
                files[rel] = Base(str(item["etag"]), int(item["size"]), int(item["mtime_ns"]))
            except (KeyError, TypeError, ValueError):
                continue
        return cls(files, set(data.get("dirs") or ()), dict(data.get("skipped") or {}))

    def dump(self) -> dict:
        return {
            "version": 1,
            "files": {
                rel: {"etag": b.etag, "size": b.size, "mtime_ns": b.mtime_ns}
                for rel, b in sorted(self.files.items())
            },
            "dirs": sorted(self.dirs),
            "skipped": dict(sorted(self.skipped.items())),
        }


@dataclass
class Plan:
    # Remote content replaces the sandbox file (expected local state is recorded).
    downloads: list[str] = field(default_factory=list)
    # Sandbox content replaces the object; value is the ETag it must still have
    # (None: the object must not exist yet).
    uploads: dict[str, str | None] = field(default_factory=dict)
    remote_deletes: dict[str, str] = field(default_factory=dict)
    local_deletes: list[str] = field(default_factory=list)
    # Both sides changed: keep the sandbox version under a new name, then download.
    conflicts: list[str] = field(default_factory=list)
    # Both sides hold identical new content; only the baseline is recorded.
    adopt: dict[str, str] = field(default_factory=dict)
    forget: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    newly_skipped: dict[str, str] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)
    remote_mkdirs: list[str] = field(default_factory=list)
    remote_rmdirs: list[str] = field(default_factory=list)
    local_mkdirs: list[str] = field(default_factory=list)
    local_rmdirs: list[str] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not any(
            (
                self.downloads,
                self.uploads,
                self.remote_deletes,
                self.local_deletes,
                self.conflicts,
                self.adopt,
                self.forget,
                self.remote_mkdirs,
                self.remote_rmdirs,
                self.local_mkdirs,
                self.local_rmdirs,
                self.newly_skipped,
            )
        )


def local_changed(local: Local | None, base: Base | None) -> bool:
    if local is None or base is None:
        return (local is None) != (base is None)
    return local.size != base.size or local.mtime_ns != base.mtime_ns


def remote_changed(remote: Remote | None, base: Base | None) -> bool:
    if remote is None or base is None:
        return (remote is None) != (base is None)
    return remote.etag != base.etag


def locally_changed(local: dict[str, Local], local_dirs: set[str], baseline: Baseline) -> bool:
    """Whether the sandbox copy differs from the last sync at all."""
    if local_dirs != baseline.dirs or set(local) - set(baseline.files) - set(baseline.skipped):
        return True
    return any(local_changed(local.get(rel), base) for rel, base in baseline.files.items())


def eligible(remote: dict[str, Remote], *, max_file_bytes: int, max_total_bytes: int) -> set[str]:
    """Newest files first until the copy reaches its total size limit."""
    chosen, total = set(), 0
    for rel, item in sorted(remote.items(), key=lambda kv: (-kv[1].modified, kv[0])):
        if item.size > max_file_bytes or total + item.size > max_total_bytes:
            continue
        chosen.add(rel)
        total += item.size
    return chosen


def plan(
    remote: dict[str, Remote],
    remote_dirs: set[str],
    local: dict[str, Local],
    local_dirs: set[str],
    baseline: Baseline,
    *,
    writable: bool,
    max_file_bytes: int,
    max_total_bytes: int,
) -> Plan:
    result = Plan()
    allowed = eligible(remote, max_file_bytes=max_file_bytes, max_total_bytes=max_total_bytes)
    for rel in sorted(set(remote) | set(local) | set(baseline.files)):
        file = _File(rel, remote.get(rel), local.get(rel), baseline.files.get(rel))
        too_big = file.local is not None and file.local.size > max_file_bytes
        if file.remote is not None and rel not in allowed:
            _plan_unmirrored(result, file, baseline, keep_local=writable and not too_big)
        elif not file.local_changed and not file.remote_changed:
            continue
        elif not writable:
            _plan_read_only(result, file)
        elif too_big and file.local_changed:
            _skip(result, rel, "local", baseline)
        else:
            _plan_writable(result, file)
    _plan_directories(result, remote_dirs, local_dirs, baseline.dirs, writable=writable)
    return result


@dataclass(frozen=True)
class _File:
    """One path as storage, the sandbox and the last sync have it."""

    rel: str
    remote: Remote | None
    local: Local | None
    base: Base | None

    @property
    def local_changed(self) -> bool:
        return local_changed(self.local, self.base)

    @property
    def remote_changed(self) -> bool:
        return remote_changed(self.remote, self.base)


def _skip(result: Plan, rel: str, version: str, baseline: Baseline) -> None:
    result.skipped[rel] = version
    if baseline.skipped.get(rel) != version:
        result.newly_skipped[rel] = version


def _plan_unmirrored(result: Plan, file: _File, baseline: Baseline, *, keep_local: bool) -> None:
    """A remote file the size limits keep out of the copy."""
    _skip(result, file.rel, file.remote.etag, baseline)
    if file.local is not None and file.local_changed and keep_local:
        # A local file at a path we never mirrored: keep both versions.
        result.conflicts.append(file.rel)
    elif file.base is not None and file.local is not None and not file.local_changed:
        result.local_deletes.append(file.rel)
    elif file.base is not None:
        result.forget.append(file.rel)


def _plan_read_only(result: Plan, file: _File) -> None:
    """The remote version always wins; a local change is reported as rejected."""
    if file.local_changed:
        result.rejected.append(file.rel)
    if file.remote is not None:
        result.downloads.append(file.rel)
    elif file.local is not None:
        result.local_deletes.append(file.rel)
    else:
        result.forget.append(file.rel)


def _plan_writable(result: Plan, file: _File) -> None:
    """At least one side changed; whatever only one side changed is carried to the other."""
    rel, remote, local, base = file.rel, file.remote, file.local, file.base
    if not file.remote_changed:
        if local is None:
            result.remote_deletes[rel] = base.etag
        else:
            result.uploads[rel] = base.etag if base is not None else None
    elif not file.local_changed:
        (result.local_deletes if remote is None else result.downloads).append(rel)
    elif remote is None and local is None:
        result.forget.append(rel)
    elif remote is None:
        # Deleted remotely, edited here: the edit survives.
        result.uploads[rel] = None
    elif local is None:
        # Deleted here, edited remotely: the remote edit survives.
        result.downloads.append(rel)
    elif base is None and local.md5 is not None and local.md5 == remote.md5:
        result.adopt[rel] = remote.etag
    else:
        result.conflicts.append(rel)


def _plan_directories(
    result: Plan, remote: set[str], local: set[str], base: set[str], *, writable: bool
) -> None:
    gone_here = sorted((base & remote) - local)
    result.local_mkdirs += sorted(remote - base - local)
    result.local_rmdirs += sorted((base & local) - remote)
    created_here = sorted(local - base - remote)
    if writable:
        result.remote_rmdirs += gone_here
        result.remote_mkdirs += created_here
    else:
        result.local_mkdirs += gone_here
        result.local_rmdirs += created_here
    # Deepest first: a parent is only empty once its children are gone.
    result.local_rmdirs.sort(key=lambda p: (-p.count("/"), p))
    result.remote_rmdirs.sort(key=lambda p: (-p.count("/"), p))


def conflict_name(rel: str, stamp: str) -> str:
    """``dir/report.xlsx`` -> ``dir/report (沙盒冲突 20261029-101500).xlsx``."""
    head, _, name = rel.rpartition("/")
    stem, dot, ext = name.rpartition(".")
    if not stem or not dot:
        stem, ext, dot = name, "", ""
    renamed = f"{stem} (沙盒冲突 {stamp}){dot}{ext}"
    return f"{head}/{renamed}" if head else renamed
