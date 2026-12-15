#!/usr/bin/env python3
"""Ship bytecode for the runtime modules the local server imports when it starts.

The desktop shell runs the server with PYTHONDONTWRITEBYTECODE, so without these files every
process compiles the same third-party modules again. Bytecode is validated by source hash: the
archive resets file times, and a later `pip install` may replace a module.
"""
import argparse
import importlib.util
import os
from pathlib import Path
import py_compile
import sys

smoke = importlib.util.spec_from_file_location("runtime_smoke", Path(__file__).with_name("runtime-smoke.py"))
runtime_smoke = importlib.util.module_from_spec(smoke)
smoke.loader.exec_module(runtime_smoke)


def compile_modules(runtime, modules):
    """Compile the modules below `runtime`; returns how many."""
    runtime = Path(runtime).resolve()
    count = 0
    for name in modules:
        path = Path(os.path.realpath(name))
        if path.suffix != ".py" or not path.is_relative_to(runtime):
            continue
        # Python replaces the recorded path with the real one when it loads the file.
        py_compile.compile(str(path), dfile=path.relative_to(runtime).as_posix(), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
        count += 1
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    modules = runtime_smoke.check_application(args.source)
    print(f"Compiled {compile_modules(args.runtime, modules)} startup modules with Python {sys.version.split()[0]}")
