"""Channel state responsibilities."""
from __future__ import annotations
import asyncio
from collections import OrderedDict, defaultdict

conv_locks: "defaultdict[str, asyncio.Lock]" = defaultdict(asyncio.Lock)


seen_message_ids: "OrderedDict[str, None]" = OrderedDict()
