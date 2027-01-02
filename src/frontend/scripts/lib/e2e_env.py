"""Shared helper for disposable Docker full-app E2E environments."""
from pathlib import Path
import json
import subprocess
import sys
import time
import urllib.request

_ROOT = Path(__file__).resolve().parents[4]

def _docker(*args, check=True):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=check).stdout.strip()

def _exists(name):
    return subprocess.run(["docker", "inspect", name], capture_output=True).returncode == 0

def run_e2e_cli(
    *,
    slug: str,
    work_dir_name: str,
    backend_alias: str,
    model_script: str,
    model_name: str,
    frontend_port: int,
    backend_port: int,
    usage_name: str,
    model_extra_args=(),
    prepare_html_root=None,
):
    network = f"hugagent-{slug}"
    label = f"com.hugagent.{slug}"
    names = [f"{network}-{role}" for role in ("frontend", "backend", "model", "redis")]
    conf = (
        f"server {{ listen 80; root /usr/share/nginx/html; index index.html; "
        f"location / {{ try_files $uri $uri/ /index.html; }} "
        f"location /login {{ proxy_pass http://{backend_alias}:3001; }} "
        f"location /api/ {{ proxy_pass http://{backend_alias}:3001/; proxy_buffering off; proxy_read_timeout 180s; client_max_body_size 50m; }} }}"
    )

    def down():
        for name in names:
            if not _exists(name):
                continue
            if json.loads(_docker("inspect", name))[0]["Config"].get("Labels", {}).get(label) != "true":
                raise RuntimeError("Refusing to remove an unlabelled container: " + name)
            _docker("rm", "-f", name)
        if subprocess.run(["docker", "network", "inspect", network], capture_output=True).returncode == 0:
            if json.loads(_docker("network", "inspect", network))[0].get("Labels", {}).get(label) != "true":
                raise RuntimeError("Refusing to remove an unlabelled network")
            _docker("network", "rm", network)
        print("Removed only the labelled disposable test environment.")

    def up():
        if any(_exists(name) for name in names):
            raise RuntimeError("Test containers already exist; run down first.")
        work = _ROOT / ".scratch" / work_dir_name
        work.mkdir(parents=True, exist_ok=True)
        (work / "nginx.conf").write_text(conf)
        html_root = prepare_html_root(_ROOT, work) if prepare_html_root else (_ROOT / "src/frontend/dist")
        if not (_ROOT / "src/frontend/dist/index.html").exists():
            raise RuntimeError("Build the frontend before starting the test environment.")
        _docker("network", "create", "--label", label + "=true", network)
        common = ["run", "-d", "--label", label + "=true", "--network", network]
        _docker(*common, "--name", names[3], "--network-alias", "redis", "redis:7-alpine")
        _docker(*common, *model_extra_args, "--name", names[2], "--network-alias", "model", "--entrypoint", "python", "-v", f"{_ROOT / 'src/frontend/scripts' / model_script}:/tmp/model.py:ro", "hugagent-backend", "/tmp/model.py")
        env = {
            "DATABASE_URL": "sqlite:////app/storage/e2e.db", "AUTH_MODE": "session",
            "LOGIN_APP_BASE": f"http://localhost:{frontend_port}",
            "SESSION_STORE": "memory", "SESSION_COOKIE_SECURE": "false",
            "REDIS_URL": "redis://redis:6379/0", "JX_EDITION": "ee",
            "JX_LICENSE_REQUIRED": "false", "MEM0_ENABLED": "false",
            "ENABLE_SUMMARY": "false", "SANDBOX_TOOLS_ENABLED": "false",
            "STORAGE_TYPE": "local", "STORAGE_PATH": "/app/storage",
        }
        args = [*common, "--name", names[1], "--network-alias", backend_alias, "-p", f"127.0.0.1:{backend_port}:3001", "--tmpfs", "/app/storage:mode=1777", "-v", f"{_ROOT / 'src/backend'}:/app/src/backend:ro"]
        for k, v in env.items():
            args.extend(["-e", f"{k}={v}"])
        _docker(*args, "hugagent-backend")
        for _ in range(90):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{backend_port}/ready", timeout=2) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(1)
        else:
            raise RuntimeError("Isolated backend did not become ready; inspect its logs.")
        seed = (
            "from core.foundation.db.engine import SessionLocal\n"
            "from core.foundation.auth.accounts.local_users import LocalUserService\n"
            "from core.models.repository import create_provider, assign_role\n"
            "with SessionLocal() as db:\n"
            f"    provider = create_provider(db, display_name='Component E2E', provider_type='chat', base_url='http://model:8081/v1', api_key='e2e-placeholder', model_name={model_name!r}, extra_config={{'api_protocol':'chat_completions','supports_thinking':True,'context_length':32000}})\n"
            "    assert assign_role(db, 'main_agent', provider.provider_id, updated_by='component-e2e')\n"
            "    created = LocalUserService(db).create_by_admin('e2e_user', 'e2e-Password-1')\n"
            "    assert created.ok, created.message\n"
        )
        subprocess.run(["docker", "exec", "-i", names[1], "python", "-"], input=seed, text=True, check=True)
        _docker(*common, "--name", names[0], "-p", f"127.0.0.1:{frontend_port}:80", "--entrypoint", "nginx", "-v", f"{html_root}:/usr/share/nginx/html:ro", "-v", f"{work / 'nginx.conf'}:/etc/nginx/conf.d/default.conf:ro", "hugagent-frontend", "-g", "daemon off;")
        print(f"Isolated full application ready at http://localhost:{frontend_port}; model replies are deterministic.")

    if sys.argv[1:] == ["up"]:
        up()
    elif sys.argv[1:] == ["down"]:
        down()
    else:
        raise SystemExit(f"Usage: {usage_name} up|down")
