"""UI-only sample package and shared helpers for workbench HTTP tests."""

from datetime import datetime, timedelta
import io
import json
import zipfile


def package(
    entry="web/index.html",
    required=None,
    html="<h1>Package page</h1>",
    assets=None,
    *,
    mutate_manifest=None,
):
    app = {
        "schemaVersion": "1.0.0",
        "id": "reports",
        "title": "SDK reports",
        "target": {"kind": "plugin", "moduleId": "page"},
    }
    if required:
        app["compatibility"] = {"requiredCapabilities": required}
    manifest = {
        "name": "wb-sdk-reports",
        "version": "1.0.0",
        "extensions": {
            "org.hugagent": {
                "ui": {
                    "version": 3,
                    "contributes": {
                        "modules": [
                            {
                                "id": "page",
                                "surface": "workspace",
                                "entry": entry,
                                "title": "Reports",
                                "grants": [],
                            }
                        ],
                        "applications": [app],
                    },
                }
            }
        },
    }
    if mutate_manifest is not None:
        mutate_manifest(manifest)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as z:
        z.writestr("plugin.json", json.dumps(manifest))
        z.writestr("web/index.html", html)
        for path, data in (assets or {}).items():
            z.writestr(path, data)
    return output.getvalue()


def freeze_datetime(monkeypatch, module, initial: datetime):
    """Replace ``module.datetime`` with a controllable subclass whose ``now()`` returns ``Clock.instant``."""

    class Clock(datetime):
        instant = initial

        @classmethod
        def now(cls, tz=None):
            return cls.instant if tz else cls.instant.replace(tzinfo=None)

        @classmethod
        def advance(cls, seconds: float = 0, **delta_kw) -> datetime:
            cls.instant = cls.instant + timedelta(seconds=seconds, **delta_kw)
            return cls.instant

    monkeypatch.setattr(module, "datetime", Clock)
    return Clock
