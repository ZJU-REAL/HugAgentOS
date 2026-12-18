"""Map environment variables to the system-config keys that override them."""
from __future__ import annotations
from typing import Optional
from core.config.constants import ENV_TO_CONFIG_KEY

def get_config_key_for_env(env_var: str) -> Optional[str]:
    """Return the system-config key that backs ``env_var``, if any.

    Public lookup helper so callers (e.g. ``runtime_env``) don't need to import
    the internal reverse map.
    """
    return ENV_TO_CONFIG_KEY.get(env_var)
