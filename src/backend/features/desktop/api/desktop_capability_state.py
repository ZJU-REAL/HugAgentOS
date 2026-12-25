"""Shared state of the desktop capability gateway routes: lazy upstream HTTP client and bearer scheme."""
from __future__ import annotations
from typing import Optional
import httpx
from fastapi.security import HTTPBearer


gateway_client: Optional[httpx.AsyncClient] = None


bearer = HTTPBearer(auto_error=False)
