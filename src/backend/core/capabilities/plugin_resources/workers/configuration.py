"""Resolve declared non-secret runtime settings at the installation boundary."""

import logging
import os
import re

logger = logging.getLogger(__name__)

# A manifest is written by whoever uploaded the plugin, and its worker receives the
# values. The host therefore names what it offers: filtering secret-looking names
# still handed over DATABASE_URL and other addresses that carry credentials.
PLUGIN_READABLE_ENV = frozenset(
    {
        "BROWSER_ALLOWED_HOSTS",
        "BROWSER_ALLOW_PRIVATE_NETWORK",
        "BROWSER_CHROMIUM_SANDBOX",
        "BROWSER_DNS_RESOLVER_URL",
        "HUGAGENT_BROWSER_CDP_ENDPOINT",
        "PLAYWRIGHT_CHROMIUM_EXECUTABLE",
    }
)


def runtime_configuration(resource):
    config = {}
    for key, spec in (resource.get("configuration") or {}).items():
        if not isinstance(spec, dict) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key):
            raise ValueError("invalid_runtime_configuration")
        env = spec.get("env", "")
        value = None
        if env in PLUGIN_READABLE_ENV:
            value = os.getenv(env)
        else:
            # The declared default applies, so a package newer than this host still starts.
            logger.warning("plugin runtime setting %r is not offered by this host", env)
        kind = spec.get("type", "string")
        if value is None:
            value = spec.get("default")
        elif kind == "boolean":
            if value.lower() not in {"true", "false"}:
                raise ValueError("invalid_boolean_configuration")
            value = value.lower() == "true"
        elif kind == "array":
            value = [x.strip() for x in value.split(",") if x.strip()]
        elif kind == "integer":
            value = int(value)
        elif kind != "string":
            raise ValueError("unsupported_configuration_type")
        expected = {"string": str, "boolean": bool, "array": list, "integer": int}.get(kind)
        if (
            expected is None
            or not isinstance(value, expected)
            or (kind == "integer" and isinstance(value, bool))
        ):
            raise ValueError("invalid_runtime_configuration_type")
        if kind == "array" and not all(isinstance(item, str) for item in value):
            raise ValueError("invalid_array_configuration")
        config[key] = value
    return config
