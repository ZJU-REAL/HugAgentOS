"""Shipped bytecode must load after the archive resets file times and the runtime moves."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys

SCRIPT = Path(__file__).with_name("compile-startup-modules.py")
spec = importlib.util.spec_from_file_location("compile_startup_modules", SCRIPT)
compiler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compiler)


def load(module):
    """Import `module`; report whether its bytecode came from the cache, its value and its path."""
    code = ("import sys, importlib.util, builtins; sys.path.insert(0, sys.argv[1]); real = builtins.compile\n"
            "import _frozen_importlib_external as external; source = external.SourceLoader.source_to_code\n"
            "calls = []\n"
            "external.SourceLoader.source_to_code = lambda self, data, path, **kw: calls.append(path) or source(self, data, path, **kw)\n"
            "import library; print(len(calls), library.VALUE, library.where.__code__.co_filename)")
    result = subprocess.run([sys.executable, "-B", "-c", code, str(module.parent)], capture_output=True, text=True, check=True)
    return result.stdout.split(maxsplit=2)


def test_bytecode_survives_relocation_and_follows_a_changed_source(tmp_path):
    runtime = tmp_path / "build"
    module = runtime / "site" / "library.py"
    module.parent.mkdir(parents=True)
    module.write_text("VALUE = 1\ndef where(): pass\n")
    outside = tmp_path / "source.py"
    outside.write_text("pass\n")
    assert compiler.compile_modules(runtime, [str(module), str(outside), str(module.with_suffix(".so"))]) == 1
    assert not (tmp_path / "__pycache__").exists()
    cached = next(module.parent.glob("__pycache__/*.pyc")).read_bytes()
    assert str(tmp_path).encode() not in cached

    moved = tmp_path / "installed"
    runtime.rename(moved)
    module = moved / "site" / "library.py"
    os.utime(module, (0, 0))
    assert load(module) == ["0", "1", f"{module}\n"]
    module.write_text("VALUE = 2\ndef where(): pass\n")
    assert load(module)[:2] == ["1", "2"]
