"""Disposable full-app test environment. Run from WSL project root; never uses .env."""
from lib.e2e_env import run_e2e_cli

if __name__ == "__main__":
    run_e2e_cli(
        slug="component-e2e", work_dir_name="component-e2e", backend_alias="component-backend",
        model_script="component-e2e-model.py", model_name="component-test",
        frontend_port=3300, backend_port=3301, usage_name="component-e2e-environment.py",
    )
