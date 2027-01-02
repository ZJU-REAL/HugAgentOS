"""Settings for the external file-parsing service."""
from __future__ import annotations
import os
from core.foundation.config.store import system_config
from core.foundation.config.constants import CONFIG_KEY_TO_ENV
from core.foundation.infra.failures import record_best_effort_failure

def svc_get(key: str, default: str = "") -> str:
    """Read from SystemConfigService (DB-first), fall back to env."""
    try:
        val = system_config.SystemConfigService.get_instance().get(key)
        if val is not None:
            return val.strip()
    except Exception as fallback_error:
        record_best_effort_failure('core.workspace.files.content.parsers.parser_config:svc_get', fallback_error)
    return (os.getenv(CONFIG_KEY_TO_ENV.get(key, ""), default) or default).strip()


def cfg_api_url() -> str:
    return svc_get("file_parser.api_url")


def cfg_timeout() -> int:
    try:
        return int(svc_get("file_parser.timeout", "60"))
    except ValueError:
        return 60


def cfg_parse_params() -> dict:
    return {
        "lang_list": svc_get("file_parser.lang_list", "ch"),
        "backend": svc_get("file_parser.backend", "pipeline"),
        "parse_method": svc_get("file_parser.parse_method", "auto"),
        "formula_enable": svc_get("file_parser.formula_enable", "true"),
        "table_enable": svc_get("file_parser.table_enable", "true"),
    }
