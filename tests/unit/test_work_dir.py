"""Work directories of finished child processes."""

from __future__ import annotations

import subprocess
import sys
import time
import warnings
from pathlib import Path

import pytest

from core import work_dir
from core.work_dir import process_work_dir

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="only Windows locks a cwd")


def _holder(directory: Path, seconds: float) -> subprocess.Popen[bytes]:
    process = subprocess.Popen(
        [sys.executable, "-c", f"print(flush=True); import time; time.sleep({seconds})"],
        cwd=directory,
        stdout=subprocess.PIPE,
    )
    assert process.stdout is not None
    process.stdout.readline()  # It runs inside the directory now.
    return process


def test_waits_for_a_helper_that_outlives_the_cli(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with process_work_dir("job-", parent=tmp_path) as directory:
        (directory / "out.txt").write_text("x", encoding="utf-8")
        holder = _holder(directory, 1.5)
    assert list(tmp_path.iterdir()) == [] and not caplog.records
    holder.communicate()


@pytest.mark.parametrize("fails", [False, True])
def test_a_lasting_holder_is_logged_and_never_replaces_the_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fails: bool,
) -> None:
    monkeypatch.setattr(work_dir, "_CLEANUP_RETRY_SEC", 0.5)
    holders = []

    def job() -> str:
        with process_work_dir("job-", parent=tmp_path) as directory:
            holders.append(_holder(directory, 60))
            if fails:
                raise ValueError("quota")
            return "answer"

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        if fails:
            with pytest.raises(ValueError, match="quota"):
                job()
        else:
            assert job() == "answer"
    assert [record.levelname for record in caplog.records] == ["WARNING"]
    assert "job-" in caplog.text
    holders[0].kill()
    holders[0].communicate()


def test_an_inaccessible_directory_does_not_replace_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def denied(*_: object, **__: object) -> None:
        raise PermissionError(5, "denied")

    def job() -> str:
        with process_work_dir("job-", parent=tmp_path):
            monkeypatch.setattr(work_dir.shutil, "rmtree", denied)
            monkeypatch.setattr(Path, "lstat", denied)
            monkeypatch.setattr(Path, "stat", denied)
            return "answer"

    monkeypatch.setattr(work_dir, "_CLEANUP_RETRY_SEC", 0.5)
    result = job()
    monkeypatch.undo()
    assert result == "answer" and "denied" in caplog.text


def test_a_vanishing_child_does_not_retry_forever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def vanishing(_: Path) -> None:
        raise FileNotFoundError("child")

    monkeypatch.setattr(work_dir, "_CLEANUP_RETRY_SEC", 0.5)
    monkeypatch.setattr(work_dir.shutil, "rmtree", vanishing)
    started = time.monotonic()
    with process_work_dir("job-", parent=tmp_path):
        pass
    assert time.monotonic() - started < 10


def test_errors_inside_the_block_are_kept(tmp_path: Path) -> None:
    with (
        pytest.raises(ValueError, match="job failed"),
        process_work_dir("job-", parent=tmp_path),
    ):
        raise ValueError("job failed")
    assert list(tmp_path.iterdir()) == []


def test_every_cli_work_directory_uses_the_helper() -> None:
    root = Path(work_dir.__file__).parents[1]
    for name in (
        "research/cycle/autopsy.py",
        "research/cycle/controller.py",
        "research/diagnosis/retrospective.py",
        "silos/worldquant/w1_seeder.py",
        "evaluation/synthetic/full_pipeline_replay.py",
    ):
        source = (root / name).read_text(encoding="utf-8")
        assert "process_work_dir(" in source and "TemporaryDirectory" not in source, name
