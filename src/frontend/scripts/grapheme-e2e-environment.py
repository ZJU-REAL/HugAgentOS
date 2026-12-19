"""Disposable full-app test environment. Run from WSL project root; never uses .env."""
from lib.e2e_env import run_e2e_cli

if __name__ == "__main__":
    run_e2e_cli(
        slug="grapheme-reveal-e2e", work_dir_name="grapheme-reveal-e2e", backend_alias="component-backend",
        model_script="grapheme-e2e-model.py", model_name="grapheme-test",
        frontend_port=3320, backend_port=3321, usage_name="grapheme-e2e-environment.py",
    )
