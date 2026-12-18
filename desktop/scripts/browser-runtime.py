#!/usr/bin/env python3
"""Install and verify the browser that offline runtimes give Playwright.

No Chromium ships on macOS or Linux. Browser automation drives the desktop shell's own Chromium
(desktop/src/main/browser-host), and skill scripts that call ``chromium.launch()`` start
render-relay.py, installed where Playwright looks for Chromium's headless shell; it hands the
rendering to the shell. Windows still ships the headless shell until the relay has a native
launcher there.
"""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

RELAY = "render-relay.py"
# Playwright reads these markers next to a browser it considers installed.
MARKERS = ("INSTALLATION_COMPLETE", "DEPENDENCIES_VALIDATED")


def expected_shell(browsers):
    """Where this Playwright looks for chromium-headless-shell, asked from its own registry."""
    import playwright
    driver = Path(playwright.__file__).parent / "driver"
    node = driver / ("node.exe" if os.name == "nt" else "node")
    registry = driver / "package" / "lib" / "server" / "registry" / "index.js"
    script = ("const {registry}=require(process.argv[1]);"
              "process.stdout.write(registry.findExecutable('chromium-headless-shell').executablePath('python'))")
    env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(browsers)}
    out = subprocess.run([str(node), "-e", script, str(registry)], check=True, capture_output=True, text=True, env=env, timeout=60)
    return Path(out.stdout.strip())


def relay_launcher(root, executable):
    """POSIX launcher at the headless shell's path: the runtime's own Python runs the relay."""
    shell = expected_shell(root / "native/browser")
    shell.parent.mkdir(parents=True, exist_ok=True)
    up = "/".join([".."] * len(shell.parent.relative_to(root).parts))
    shell.write_text(
        "#!/bin/sh\n"
        "# Playwright's headless shell in this runtime: hands rendering to the desktop shell.\n"
        'here=$(cd "$(dirname "$0")" && pwd -P)\n'
        f'exec "$here/{up}/{executable}" -I "$here/{up}/{RELAY}" "$@"\n',
        encoding="utf-8",
    )
    shell.chmod(shell.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    for marker in MARKERS:
        (shell.parent.parent / marker).touch()
    return shell


def check(root):
    root = Path(root).resolve()
    manifest = json.loads((root / "browser-runtime.json").read_text())
    browsers = root / manifest["browsers_path"]
    if any(browsers.glob("chromium-[0-9]*")):
        raise RuntimeError("The full Chromium must not ship; the desktop shell provides the browser")
    if manifest["playwright"] != importlib.metadata.version("playwright"):
        raise RuntimeError("Browser driver version differs from the bundled manifest")
    executable = root / manifest["executable"]
    executable.resolve().relative_to(root)
    if hashlib.sha256(executable.read_bytes()).hexdigest() != manifest["executable_sha256"]:
        raise RuntimeError("Bundled browser integrity check failed")
    if manifest["mode"] == "relay":
        if executable != expected_shell(browsers):
            raise RuntimeError("Playwright no longer looks for the headless shell where the relay is installed")
        if not (root / RELAY).is_file() or not os.access(executable, os.X_OK):
            raise RuntimeError("Render relay is incomplete")
        if any(path.stat().st_size > 1024 * 1024 for path in browsers.rglob("*") if path.is_file()):
            raise RuntimeError("A browser binary ships beside the render relay")
        return {"playwright": manifest["playwright"], "mode": "relay"}
    from playwright.sync_api import sync_playwright
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers)
    with sync_playwright() as playwright:
        with playwright.chromium.launch(headless=True, chromium_sandbox=False) as browser:
            page = browser.new_page()
            page.set_content('<input aria-label="name"><button onclick="document.body.dataset.ok=document.querySelector(\'input\').value">Submit</button>')
            page.get_by_role("textbox").fill("离线浏览器")
            page.get_by_role("button").click()
            if page.locator("body").get_attribute("data-ok") != "离线浏览器":
                raise RuntimeError("Bundled browser form smoke test failed")
            if not page.screenshot():
                raise RuntimeError("Bundled browser screenshot smoke test failed")
    return {"playwright": manifest["playwright"], "mode": "headless-shell", "chromium": manifest["chromium"]}


def install(root, python_executable):
    root = Path(root).resolve()
    browsers = root / "native/browser"
    manifest = {"schema": 2, "playwright": importlib.metadata.version("playwright"), "browsers_path": "native/browser"}
    if os.name == "nt":
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browsers)
        subprocess.run([sys.executable, "-m", "playwright", "install", "--only-shell", "chromium"], check=True, timeout=600)
        executable = expected_shell(browsers)
        from playwright.sync_api import sync_playwright
        with sync_playwright() as playwright:
            with playwright.chromium.launch(headless=True, chromium_sandbox=False) as browser:
                manifest["chromium"] = browser.version
        manifest["mode"] = "headless-shell"
    else:
        shutil.copyfile(Path(__file__).with_name(RELAY), root / RELAY)
        executable = relay_launcher(root, python_executable)
        manifest["mode"] = "relay"
    manifest["executable"] = executable.relative_to(root).as_posix()
    manifest["executable_sha256"] = hashlib.sha256(executable.read_bytes()).hexdigest()
    (root / "browser-runtime.json").write_text(json.dumps(manifest, indent=2) + "\n")
    check(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", required=True)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--python", default="python/bin/python3.11", help="runtime-relative Python executable")
    args = parser.parse_args()
    if args.check:
        print(json.dumps(check(args.runtime)))
    else:
        install(args.runtime, args.python)
