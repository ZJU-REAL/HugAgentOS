"""Disposable customer-chat full-app test environment. Run from WSL project root; never uses .env."""
import os
import shutil
from pathlib import Path
from lib.e2e_env import run_e2e_cli

def _prepare_public(root: Path, work: Path) -> Path:
    public = work / "public"
    source = Path(os.environ.get("CHAT_E2E_DIST", str(root / "src/frontend/dist"))).resolve()
    shutil.copytree(source, public, dirs_exist_ok=True)
    shutil.copytree(root / "examples/customer-chat/standalone-dist", public / "customer", dirs_exist_ok=True)
    shutil.copytree(root / "packages/chat-sdk/dist", public / "sdk", dirs_exist_ok=True)
    return public

if __name__ == "__main__":
    run_e2e_cli(
        slug="customization-e2e", work_dir_name="chat-customization-e2e", backend_alias="customization-backend",
        model_script="chat-customization-model.py", model_name="component-test",
        frontend_port=3400, backend_port=3401, usage_name="component-e2e-environment.py",
        model_extra_args=("--no-healthcheck",), prepare_html_root=_prepare_public,
    )
