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


def test_waits_for_a_helper_that_outlives_the_cli(tmp_path: Path) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with process_work_dir("job-", parent=tmp_path) as directory:
            (directory / "out.txt").write_text("x", encoding="utf-8")
            holder = _holder(directory, 1.5)
    assert list(tmp_path.iterdir()) == []
    holder.communicate()


def test_a_lasting_holder_costs_a_warning_not_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(work_dir, "_CLEANUP_RETRY_SEC", 0.5)
    started = time.monotonic()
    with (
        pytest.warns(RuntimeWarning, match="left .*job-"),
        process_work_dir("job-", parent=tmp_path) as directory,
    ):
        holder = _holder(directory, 60)
    assert time.monotonic() - started < 30
    holder.kill()
    holder.communicate()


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
