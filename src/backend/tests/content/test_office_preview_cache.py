"""Converted office previews are cached per content and converted once at a time."""

import errno
import fcntl
import multiprocessing
import shutil
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import core.workspace.files.content.office_preview_cache as cache
import pytest


def _render(args):
    """One preview request; every real conversion appends its input to ``calls``."""
    source, root, calls, version = args

    def convert(path, file_id):
        content = Path(path).read_bytes()
        with open(calls, "ab") as log:
            log.write(content + b"\n")
        time.sleep(0.05)
        target = Path(path).parent / "converted"
        target.mkdir()
        (target / "preview.pdf").write_bytes(b"%PDF-1.4 " + content)
        return str(target / "preview.pdf"), str(target)

    pdf, work = cache.cached_office_pdf(source, "doc", convert, root=root, version=version)
    data = Path(pdf).read_bytes()
    shutil.rmtree(work)
    return data


@pytest.fixture
def request_args(tmp_path):
    (tmp_path / "document.docx").write_bytes(b"first")
    return str(tmp_path / "document.docx"), str(tmp_path / "cache"), str(tmp_path / "calls"), "v1"


def test_preview_cache_deduplicates_and_invalidates(request_args):
    source, root, calls, _ = request_args
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert list(pool.map(_render, [request_args] * 6)) == [b"%PDF-1.4 first"] * 6
    assert Path(calls).read_text().split() == ["first"]
    Path(source).write_bytes(b"second")
    assert _render(request_args) == b"%PDF-1.4 second"
    assert _render((source, root, calls, "v2")) == b"%PDF-1.4 second"
    assert Path(calls).read_text().split() == ["first", "second", "second"]


def test_preview_deduplicates_across_worker_processes(request_args):
    context = multiprocessing.get_context("fork")
    with ProcessPoolExecutor(max_workers=3, mp_context=context) as pool:
        assert list(pool.map(_render, [request_args] * 3)) == [b"%PDF-1.4 first"] * 3
    assert Path(request_args[2]).read_text().split() == ["first"]


def test_eviction_keeps_response_file_available(monkeypatch, request_args):
    monkeypatch.setattr(cache, "CACHE_ENTRIES", 0)
    assert _render(request_args) == b"%PDF-1.4 first"
    assert not list(Path(request_args[1]).glob("*.pdf"))


def test_failed_conversion_is_not_cached(request_args):
    def fail(*args):
        raise RuntimeError("conversion failed")

    source, root, _, version = request_args
    with pytest.raises(RuntimeError):
        cache.cached_office_pdf(source, "doc", fail, root=root, version=version)
    assert not list(Path(root).glob("*.pdf"))


def test_unexpected_lock_errors_are_not_retried(monkeypatch, tmp_path):
    def fail(*args):
        raise OSError(errno.ENOLCK, "no locks available")

    monkeypatch.setattr(fcntl, "flock", fail)
    with (tmp_path / "lock").open("w+b") as handle:
        with pytest.raises(OSError) as error:
            cache._try_lock(handle)
    assert error.value.errno == errno.ENOLCK
