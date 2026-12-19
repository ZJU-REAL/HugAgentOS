"""Shared script loader for desktop/scripts Python tests."""
from __future__ import annotations

import importlib.util
from pathlib import Path


def load_script(name: str):
    path = Path(__file__).with_name(name + ".py")
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module
