"""Probe inside the active sandbox whether skill dependencies are actually installed.

A declared pip/npm/apt dependency does not mean the package exists in the sandbox, so a
script checks each one there:

- pip: ``importlib.metadata.distribution(name)`` in the sandbox Python interpreter;
- apt: ``dpkg -s <name>`` exit code;
- npm: ``npm ls -g <name>`` exit code (dependencies are baked in via ``npm install -g``,
  see docker/sandbox/Dockerfile.opensandbox).
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from core.capabilities.constants import DEP_KINDS
from core.workspace.sandbox import factory as sandbox_factory
from core.workspace.sandbox.protocol import ProcessRequest

logger = logging.getLogger(__name__)

_MARKER = "__SKILL_DEP_PROBE__"


def names_of(entries: Any) -> list[str]:
    """Package names of detect_dependencies entries (``{name,version,source}`` or plain strings)."""
    out: list[str] = []
    for e in entries or []:
        if isinstance(e, str):
            n = e.strip()
        elif isinstance(e, dict):
            n = str(e.get("name") or "").strip()
        else:
            n = ""
        if n and n not in out:
            out.append(n)
    return out


def _build_script(names: dict[str, list[str]]) -> str:
    """The probe script, with names embedded as JSON (from the detector, not free user input).

    The sandbox runs it with the system ``/usr/bin/python3``, while skill pip dependencies are
    installed under ``$PY_BIN`` (docker/sandbox/Dockerfile.opensandbox). pip must therefore be
    queried **against the $PY_BIN interpreter**, otherwise everything is judged missing.
    """
    declared = json.dumps(names, ensure_ascii=False)
    return (
        "import json, os, sys, subprocess, glob, shutil\n"
        f"DECLARED = json.loads(r'''{declared}''')\n"
        "def _pip_target():\n"
        "    c = os.environ.get('PY_BIN')\n"
        "    cands = ([c] if c else []) + sorted(glob.glob('/opt/python/versions/cpython-*/bin/python3'))\n"
        "    for p in cands:\n"
        "        if p and os.path.exists(p): return p\n"
        "    return sys.executable\n"
        "def _pip_missing(ns):\n"
        "    if not ns: return []\n"
        "    py = _pip_target()\n"
        "    code = ('import importlib.metadata as m,json,sys\\n'\n"
        "            'ns=json.loads(sys.argv[1]); out=[]\\n'\n"
        "            'for n in ns:\\n'\n"
        "            ' try: m.distribution(n)\\n'\n"
        "            ' except Exception: out.append(n)\\n'\n"
        "            'print(json.dumps(out))')\n"
        "    try:\n"
        "        r = subprocess.run([py,'-c',code,json.dumps(ns)], capture_output=True, text=True, timeout=60)\n"
        "        if r.returncode == 0 and r.stdout.strip():\n"
        "            return json.loads(r.stdout.strip().splitlines()[-1])\n"
        "    except Exception:\n"
        "        pass\n"
        "    try:\n"
        "        import importlib.metadata as _m\n"
        "        out = []\n"
        "        for n in ns:\n"
        "            try: _m.distribution(n)\n"
        "            except Exception: out.append(n)\n"
        "        return out\n"
        "    except Exception:\n"
        "        return list(ns)\n"
        "def _apt_missing(ns):\n"
        "    out = []\n"
        "    for n in ns:\n"
        "        try:\n"
        "            r = subprocess.run(['dpkg','-s',n], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "            if r.returncode != 0: out.append(n)\n"
        "        except Exception:\n"
        "            out.append(n)\n"
        "    return out\n"
        "def _npm_bin():\n"
        "    for c in ['npm','/opt/node/v22.2.0/bin/npm']:\n"
        "        if shutil.which(c) or os.path.exists(c): return c\n"
        "    g = glob.glob('/opt/node/*/bin/npm')\n"
        "    return g[0] if g else 'npm'\n"
        "def _npm_missing(ns):\n"
        "    if not ns: return []\n"
        "    npm = _npm_bin(); out = []\n"
        "    for n in ns:\n"
        "        try:\n"
        "            r = subprocess.run([npm,'ls','-g',n,'--depth=0'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        "            if r.returncode != 0: out.append(n)\n"
        "        except Exception:\n"
        "            out.append(n)\n"
        "    return out\n"
        "res = {'pip': _pip_missing(DECLARED.get('pip',[])),\n"
        "       'npm': _npm_missing(DECLARED.get('npm',[])),\n"
        "       'apt': _apt_missing(DECLARED.get('apt',[]))}\n"
        f"print('{_MARKER}' + json.dumps(res))\n"
    )


async def probe_still_missing(
    declared: Optional[dict], *, timeout: int = 90
) -> Optional[dict[str, list[str]]]:
    """Names in ``declared`` that are still missing, by kind.

    ``None`` when the probe is uncertain (sandbox error, unparseable output): the caller
    must then treat the packages as missing.
    """
    names = {k: names_of((declared or {}).get(k)) for k in DEP_KINDS}
    if not any(names.values()):
        return {k: [] for k in DEP_KINDS}

    script = _build_script(names)
    try:
        provider = sandbox_factory.get_sandbox_provider()
        result = await provider.run_to_completion(
            ProcessRequest(
                script_content=script,
                script_name="skill_dep_probe.py",
                language="python",
                timeout=timeout,
                session_id="system:skill-dependency-probe",
            )
        )
    except Exception as exc:  # noqa: BLE001 - a probe failure is always uncertain
        logger.warning("[skill-deps] probe execute failed: %s", exc)
        return None

    out = result.stdout or ""
    idx = out.rfind(_MARKER)
    if idx < 0:
        logger.warning(
            "[skill-deps] probe marker missing (exit=%s, stderr=%s)",
            result.exit_code,
            (result.stderr or "")[:300],
        )
        return None
    try:
        payload = out[idx + len(_MARKER) :].strip().splitlines()[0]
        data = json.loads(payload)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[skill-deps] probe output parse failed: %s", exc)
        return None
    return {k: list(data.get(k) or []) for k in DEP_KINDS}
