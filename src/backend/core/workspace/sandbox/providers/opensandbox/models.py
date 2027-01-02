"""State owned by one persistent OpenSandbox session."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional


@dataclass
class SandboxSessionRecord:
    sandbox: Any  # opensandbox.Sandbox
    # None identifies an anonymous session without account volumes.
    user_id: Optional[str] = None
    # Where this sandbox came from: 'user' (the account's pool), 'general' (no account),
    # 'attached' (bound by another worker) or 'none' (restored from a snapshot). Only 'user'
    # goes back to a pool, and **release must follow this, never re-decide**: returning any
    # other one would push in_flight negative and hand this chat's /workspace/scratch to the
    # same user's next chat.
    pool_source: str = "none"
    # Whether the directory conventions (scratch/myspace/symlinks) are set up.
    setup_done: bool = False
    # 已建好 /myspace 软链的 uid。不带 user_id 的调用方会让 setup 跳过 myspace 那一半，
    # 只看 setup_done 会把残缺状态当成完成，并随沙箱回到空闲池污染后续会话。
    myspace_link_uid: Optional[str] = None
    last_renew_ts: float = 0.0
    # Monotonic time of the last business request; the idle reaper compares it with the TTL.
    last_active_ts: float = 0.0
    # Set when the background renew learns that the sandbox is gone (structured
    # DOCKER::SANDBOX_NOT_FOUND); the next acquire rebuilds it under the lock, which spares
    # the request path a synchronous renew.
    stale_marked: bool = False
    # Diagnostic only: transient failures never authorize destruction.
    consecutive_renew_failures: int = 0
