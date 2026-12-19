"""Tests for agent_skills.deps_detector."""
from __future__ import annotations

import pytest

from core.capabilities.skills.deps.detector import detect_dependencies


def _names(deps: list[dict]) -> list[str]:
    return [d["name"] for d in deps]


def test_empty_input() -> None:
    result = detect_dependencies({})
    assert result == {"pip": [], "npm": [], "apt": [], "warnings": []}
    assert detect_dependencies(None) == result


def test_requirements_txt_parsing() -> None:
    files = {
        "requirements.txt": (
            "# comment line\n"
            "pandas>=1.5\n"
            "numpy==1.24.0\n"
            "requests\n"
            "openpyxl[xlsx]>=3.0 ; python_version >= '3.8'\n"
            "-e git+https://github.com/foo/bar  # ignored\n\n"
        ),
    }
    pip_by_name = {d["name"]: d for d in detect_dependencies(files)["pip"]}
    assert (pip_by_name["pandas"]["version"], pip_by_name["pandas"]["source"]) == (">=1.5", "requirements.txt")
    assert pip_by_name["numpy"]["version"] == "==1.24.0"
    assert pip_by_name["requests"]["version"] is None
    assert pip_by_name["openpyxl"]["version"] == ">=3.0"
    assert "bar" not in pip_by_name


@pytest.mark.parametrize(
    ("toml_body", "expected_version", "excluded"),
    [
        pytest.param('[project]\nname = "demo"\ndependencies = ["pandas>=1.0", "requests"]\n', ">=1.0", (), id="pep621"),
        pytest.param(
            '[tool.poetry.dependencies]\npython = "^3.11"\npandas = "^1.5"\nrequests = {version = "^2.0"}\n',
            None,
            ("python",),
            id="poetry",
        ),
    ],
)
def test_pyproject_toml_parsing(toml_body, expected_version, excluded) -> None:
    pip_by_name = {d["name"]: d for d in detect_dependencies({"pyproject.toml": toml_body})["pip"]}
    assert "pandas" in pip_by_name and pip_by_name["pandas"]["source"] == "pyproject.toml"
    if expected_version is not None:
        assert pip_by_name["pandas"]["version"] == expected_version
    for name in excluded:
        assert name not in pip_by_name


def test_package_json() -> None:
    files = {
        "package.json": '{\n  "dependencies": {"pptxgenjs": "^3.0", "lodash": "*"},\n  "devDependencies": {"vite": "^4.0"}\n}\n'
    }
    npm_by_name = {d["name"]: d for d in detect_dependencies(files)["npm"]}
    assert (npm_by_name["pptxgenjs"]["version"], npm_by_name["pptxgenjs"]["source"]) == ("^3.0", "package.json")
    assert npm_by_name["lodash"]["version"] is None
    assert "vite" not in npm_by_name


def test_apt_requirements() -> None:
    result = detect_dependencies({"apt-requirements.txt": "pandoc\n# heavy\nlibreoffice\n"})
    assert _names(result["apt"]) == ["libreoffice", "pandoc"]
    assert all(d["source"] == "apt-requirements.txt" for d in result["apt"])


@pytest.mark.parametrize(
    ("files", "present", "absent"),
    [
        pytest.param(
            {"main.py": "import pandas\nimport numpy as np\nfrom os import path\n"},
            ("pandas", "numpy"),
            ("os",),
            id="basic_stdlib_filtered",
        ),
        pytest.param(
            {"script.py": "import cv2\nfrom PIL import Image\nimport yaml\nimport sklearn.linear_model\nimport docx\n"},
            ("opencv-python", "Pillow", "PyYAML", "scikit-learn", "python-docx"),
            ("cv2", "PIL", "docx"),
            id="import_name_mapping",
        ),
        pytest.param(
            {"helper.py": "def f(): pass\n", "main.py": "from helper import f\nimport pandas\n"},
            ("pandas",),
            ("helper",),
            id="intra_skill_modules_skipped",
        ),
        pytest.param(
            {"pkg/__init__.py": "", "pkg/main.py": "from . import sub\nfrom ..util import helper\nimport pandas\n"},
            ("pandas",),
            ("sub", "util"),
            id="relative_imports_skipped",
        ),
        pytest.param(
            {
                "requirements.txt": "openpyxl>=3.0.0\n",
                "scripts/main.py": "import sys\nfrom core.parser import parse\nimport openpyxl\n",
                "scripts/core/__init__.py": "",
                "scripts/core/parser.py": "from core.saver import save\n",
                "scripts/core/saver.py": "import json\n",
            },
            ("openpyxl",),
            ("core", "scripts"),
            id="intra_skill_subpackage_not_flagged",
        ),
        pytest.param(
            {
                "requirements.txt": "pandas>=1.3.0\n",
                "scripts/app.py": "import pandas\n",
                "tests/test_app.py": "import pytest\nimport responses\n",
                "tests/conftest.py": "import hypothesis\n",
                "scripts/helpers_test.py": "import pytest\n",
            },
            ("pandas",),
            ("pytest", "responses", "hypothesis"),
            id="test_files_excluded",
        ),
    ],
)
def test_static_import_detection_and_exclusions(files, present, absent) -> None:
    names = _names(detect_dependencies(files)["pip"])
    for pkg in present:
        assert pkg in names
    for pkg in absent:
        assert pkg not in names


@pytest.mark.parametrize(
    ("files", "filename", "token"),
    [
        pytest.param({"bad.py": "def f(:\n  pass\n"}, "bad.py", "解析失败", id="syntax_error"),
        pytest.param(
            {"dyn.py": "import importlib\nmod = importlib.import_module('some_pkg')\n"},
            "dyn.py",
            "importlib",
            id="dynamic_import",
        ),
    ],
)
def test_static_scan_warnings(files, filename, token) -> None:
    warnings = detect_dependencies(files)["warnings"]
    assert any(filename in w and token in w for w in warnings)


def test_dedup_prefers_manifest_over_static() -> None:
    files = {"requirements.txt": "pandas>=1.5\n", "main.py": "import pandas\nimport numpy\n"}
    pip_by_name = {d["name"]: d for d in detect_dependencies(files)["pip"]}
    assert (pip_by_name["pandas"]["source"], pip_by_name["pandas"]["version"]) == ("requirements.txt", ">=1.5")
    assert pip_by_name["numpy"]["source"] == "static_scan"


def test_results_sorted_by_name() -> None:
    names = _names(detect_dependencies({"main.py": "import zlib_helper\nimport apple\nimport banana\n"})["pip"])
    assert names == sorted(names, key=str.lower)
