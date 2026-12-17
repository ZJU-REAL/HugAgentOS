"""Lark state responsibilities."""
from __future__ import annotations
import asyncio
from typing import Any, Dict, Optional

LOGIN_TASKS: "dict[str, asyncio.Task]" = {}


APP_INIT_TASK: "Optional[asyncio.Task]" = None


app_init_state: Dict[str, Any] = {
    "status": "idle", "verification_url": None, "qr_data_uri": None, "error": None,
}
