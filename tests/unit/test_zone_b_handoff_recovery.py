"""``freeze-request`` and ``zone-b-eval``: early refusals, one admission, crash recovery.

The market is synthetic, the clock is set by the test and Docker is emulated in process. A crash
is an exception raised at one step; the next call of the same command must finish the work with
one run, one charge and one release.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from core.budget import BudgetManager
from core.contracts import OwnLifecycleState, ZoneId
from core.schemas import CohortContract
from evaluation.freeze import FreezeWorkflow, FrozenBundle13, sign_freeze_authorization
from evaluation.freeze_trust import utc_time
from evaluation.zone_b import freeze_handoff, trusted_runner
from evaluation.zone_b.trusted_judge import ZoneBTrustedJudge
from evaluation.zone_b.trusted_runner import ZoneBTrustedRunner, register_frozen_cohort
from registry.ledger import AppendOnlyLedger
from research.cycle import cli
from research.hypothesis.registration import compute_spec_hash
from tests.unit.test_freeze_and_report import (
    APPROVER,
    CARD_ID,
    EVALUATED,
    ISSUED,
    REGISTERED,
    SIGNED,
    START,
    STRATEGY,
    Case,
    make_case,
)

ROOT = Path(__file__).resolve().parents[2]
_E2E = ROOT / "tests" / "pipeline" / "test_controller_to_zone_b_e2e.py"
STEP = 4  # hours a bar; coarse to keep the replays short
HOURS = 24 * 30 + 1  # START..END
SOURCE = STRATEGY.replace("\n", os.linesep)  # the bytes make_case writes


class Crash(Exception):
    """The process stops here."""


def _crash(*_: Any, **__: Any) -> Any:
    raise Crash


def _emulate_docker(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The pipeline test's in-process Docker emulation; returns its list of sandbox calls."""
    spec = importlib.util.spec_from_file_location("zone_b_recovery_e2e_helpers", _E2E)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    mounts: list[Any] = module.emulate_docker(monkeypatch).mounts
    return mounts


class Bench:
    """One frozen Card, its vault files and the ``zone-b-eval`` command."""

    def __init__(self, case: Case, monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
        self.case, self.capsys, self.now = case, capsys, REGISTERED
        self.runs = _emulate_docker(monkeypatch)

        def clock() -> datetime:
            return utc_time(self.now)

        for function in (
            register_frozen_cohort,
            ZoneBTrustedRunner.__init__,
            ZoneBTrustedJudge.__init__,
            freeze_handoff.issue_freeze_handoff,
        ):
            monkeypatch.setitem(function.__kwdefaults__, "clock", clock)
        monkeypatch.setattr(cli, "system_clock", clock, raising=False)
        vault = case.layout[ZoneId.ZONE_B].sealed_vault
        assert vault is not None
        self.bars, self.funding = vault / "bars.parquet", vault / "funding.parquet"
        ts = [utc_time(START) + timedelta(hours=hour) for hour in range(0, HOURS, STEP)]
        prices = [100.0 * 1.0012**i * (1.0 + 0.003 * (i % 3)) for i in range(len(ts))]
        pl.DataFrame({"ts": ts, "symbol": ["BTCUSDT"] * len(ts), "close": prices}).with_columns(
            pl.col("ts").cast(pl.Datetime("ms", "UTC"))
        ).write_parquet(self.bars)
        self.write_funding(range(0, HOURS, 8))
        self.cohort = case.root / "cohort.json"
        self.cohort.write_text(case.cohort.model_dump_json(), encoding="utf-8")
        self.handoff = case.root / "handoff.json"

    def write_funding(self, hours: range, late_ms: int = 0) -> None:
        pl.DataFrame(
            {
                "ts": [
                    utc_time(START) + timedelta(hours=hour, milliseconds=late_ms) for hour in hours
                ],
                "symbol": ["BTCUSDT"] * len(hours),
                "funding_rate": [0.0] * len(hours),
            },
            schema={
                "ts": pl.Datetime("ms", "UTC"),
                "symbol": pl.String,
                "funding_rate": pl.Float64,
            },
        ).write_parquet(self.funding)

    def run(self, *argv: str) -> tuple[int, str, str]:
        self.capsys.readouterr()
        code = cli.main([*argv, "--json"])
        out, err = self.capsys.readouterr()
        return code, out, err

    def zone_b_eval(
        self, *extra: str, funding: bool = True, interval_ms: int | None = STEP * 3_600_000
    ) -> tuple[int, str, str]:
        case = self.case
        return self.run(
            "zone-b-eval",
            *("--zone-root", str(case.root / "zones"), "--ledger-path", str(case.a.db_path)),
            *("--card-id", CARD_ID, "--cohort-json", str(self.cohort)),
            *("--strategy", str(case.strategy), "--approved-by", APPROVER),
            *("--trust-anchors", str(case.anchors), "--release-policy", str(case.release_policy)),
            *("--bars-parquet", str(self.bars)),
            *(("--bar-interval-ms", str(interval_ms)) if interval_ms else ()),
            *(("--funding-parquet", str(self.funding)) if funding else ()),
            *("--handoff-out", str(self.handoff)),
            *extra,
        )

    def register(self) -> None:
        code, _, err = self.zone_b_eval("--register-only")
        assert code == 0, err

    def count(self, event_type: str) -> int:
        return len(self.case.b.query_events(filters={"event_type": event_type}, limit=1_000))

    def admissions(self) -> int:
        rows = self.case.a.query_events(
            table="exposures", filters={"source": "COHORT_CANDIDATE_ACCESS"}
        )
        return len(rows)

    def charged(self) -> tuple[int, int]:
        """Cohort queries charged or reserved, and reservations still open."""
        path = self.case.a.db_path.with_suffix(".budget.sqlite")
        if not path.is_file():
            return 0, 0
        with closing(sqlite3.connect(path)) as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(cohort_queries), 0), "
                "COUNT(CASE WHEN status = 'RESERVED' THEN 1 END) FROM reservation_ledger"
            ).fetchone()
        return int(row[0]), int(row[1])

    def assert_done_once(self) -> None:
        for event_type in (
            "ZONE_B_ATTEMPT_CLAIMED",
            "ZONE_B_STRATEGY_RUN",
            "ZONE_B_COHORT_EVALUATION_CLAIM",
            "ZONE_B_COHORT_EVALUATED",
            "ZONE_B_RELEASE",
            freeze_handoff.HANDOFF_EVENT_TYPE,
        ):
            assert self.count(event_type) == 1, event_type
        assert self.count("ZONE_B_RELEASE_BLOCKED") == 0
        assert len(self.case.b.query_events(table="verdicts")) == 1
        assert self.admissions() == 1
        assert self.charged() == (1, 0)


@pytest.fixture
def bench(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Bench:
    case = make_case(tmp_path_factory.mktemp("recovery"), producer_key=True)
    case.approve()
    return Bench(case, monkeypatch, capsys)


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Names of the parquet files the command opened."""
    opened: list[str] = []
    read = pl.read_parquet

    def spy(source: Any, *args: Any, **kwargs: Any) -> pl.DataFrame:
        opened.append(Path(source).name)
        return read(source, *args, **kwargs)

    monkeypatch.setattr(cli.pl, "read_parquet", spy)
    return opened


# --------------------------------------------------------------------------------------
# AR-02 funding coverage, AR-05 read order
# --------------------------------------------------------------------------------------


def test_incomplete_funding_is_refused_and_a_complete_feed_still_runs(bench: Bench) -> None:
    bench.register()
    bench.now = ISSUED
    refusals = {
        range(0): "DATA_GAP",
        range(1): "DATA_GAP",
        range(0, HOURS, 16): "DATA_GAP",
        range(0, HOURS - 1, 8): "DATA_GAP",  # only the settlement on the last bar is lost
    }
    for hours, reason in refusals.items():
        bench.write_funding(hours)
        code, _, err = bench.zone_b_eval()
        assert code == 2 and reason in err
    code, _, err = bench.zone_b_eval(funding=False)
    assert code == 2 and "--funding-parquet" in err
    assert bench.count("ZONE_B_ATTEMPT_CLAIMED") == 0
    assert bench.charged() == (0, 0)
    bench.write_funding(range(0, HOURS, 8))
    code, _, err = bench.zone_b_eval()
    assert code == 0, err
    bench.assert_done_once()


@pytest.mark.parametrize("integer", [False, True])
def test_settlements_stamped_late_are_put_on_their_minute(bench: Bench, integer: bool) -> None:
    def write(late_ms: int) -> None:
        bench.write_funding(range(0, HOURS, 8), late_ms=late_ms)
        if integer:
            frame = pl.read_parquet(bench.funding).with_columns(pl.col("ts").dt.epoch("ms"))
            frame.write_parquet(bench.funding)

    bench.register()
    bench.now = ISSUED
    write(101)  # not a stamping delay
    code, _, err = bench.zone_b_eval()
    assert code == 2 and "ms after its minute" in err
    assert bench.count("ZONE_B_ATTEMPT_CLAIMED") == 0
    write(47)
    code, _, err = bench.zone_b_eval()
    assert code == 0, err
    bench.assert_done_once()


def test_one_minute_bars_need_no_interval(bench: Bench) -> None:
    ts = pl.datetime_range(
        utc_time(START), utc_time(START) + timedelta(hours=HOURS - 1), "1m", eager=True
    ).cast(pl.Datetime("ms", "UTC"))
    bars = pl.DataFrame({"ts": ts}).with_columns(
        pl.lit("BTCUSDT").alias("symbol"),
        (100.0 + pl.int_range(pl.len()) * 0.001).alias("close"),
    )
    bars.write_parquet(bench.bars)
    bench.register()
    bench.now = ISSUED
    code, _, err = bench.zone_b_eval(interval_ms=None)
    assert code == 0, err
    bench.assert_done_once()


def test_funding_is_not_read_early_or_after_the_attempt(
    bench: Bench, reads: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.register()
    code, _, err = bench.zone_b_eval()
    assert code == 2 and "evaluation_at" in err
    assert reads == []
    bench.now = EVALUATED
    with monkeypatch.context() as patch:
        patch.setattr(trusted_runner, "_approved_view", _crash)
        with pytest.raises(Crash):
            bench.zone_b_eval()
    reads.clear()
    # The bars may have been seen: this attempt stays used, and nothing is charged again.
    code, _, err = bench.zone_b_eval()
    assert code == 2 and "single evaluation attempt" in err
    assert reads == [] and bench.runs == []
    assert bench.count("ZONE_B_ATTEMPT_CLAIMED") == 1
    assert bench.charged() == (1, 0)


# --------------------------------------------------------------------------------------
# AR-10 admission, AR-11 handoff: stop at every step, then call again
# --------------------------------------------------------------------------------------


def _crash_on(monkeypatch: pytest.MonkeyPatch, method: str, matches: Callable[[Any], bool]) -> None:
    original = getattr(AppendOnlyLedger, method)

    def write(self: AppendOnlyLedger, first: Any, *args: Any, **kwargs: Any) -> Any:
        if matches(first):
            raise Crash
        return original(self, first, *args, **kwargs)

    monkeypatch.setattr(AppendOnlyLedger, method, write)


def _event(event_type: str) -> Callable[[pytest.MonkeyPatch], None]:
    return lambda patch: _crash_on(patch, "append_event", lambda e: e.event_type == event_type)


STOPS: dict[str, Callable[[pytest.MonkeyPatch], None]] = {
    "reserved-not-admitted": lambda patch: _crash_on(
        patch, "insert_record", lambda table: table == "exposures"
    ),
    "admitted-not-settled": lambda patch: patch.setattr(BudgetManager, "settle", _crash),
    "admitted-not-claimed": _event("ZONE_B_ATTEMPT_CLAIMED"),
    "run-not-judged": lambda patch: patch.setattr(ZoneBTrustedJudge, "evaluate_cohort", _crash),
    "judge-claimed-no-verdict": lambda patch: _crash_on(
        patch, "insert_record", lambda table: table == "verdicts"
    ),
    "verdict-not-completed": _event("ZONE_B_COHORT_EVALUATED"),
    "completed-not-released": _event("ZONE_B_RELEASE"),
    "released-not-signed": _event(freeze_handoff.HANDOFF_EVENT_TYPE),
    "signed-not-written": lambda patch: patch.setattr(cli, "_write_new", _crash),
}


@pytest.mark.parametrize("stop", STOPS)
def test_a_stopped_evaluation_is_finished_by_the_next_call(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, stop: str
) -> None:
    bench.register()
    bench.now = ISSUED
    with monkeypatch.context() as patch:
        STOPS[stop](patch)
        with pytest.raises(Crash):
            bench.zone_b_eval()
    assert not bench.handoff.exists()
    ran = len(bench.runs)
    if ran:  # what follows a finished run needs neither the strategy nor the vault files
        bench.bars.unlink()
        bench.funding.unlink()
    code, out, err = bench.zone_b_eval()
    assert code == 0, err
    result = json.loads(out)
    assert (result["status"], result["decision"]) == ("EVALUATED", "ADVANCE")
    assert result["isolation"] == "DOCKER_TIER_A"
    assert ran == 0 or len(bench.runs) == ran
    bench.assert_done_once()


def test_an_admission_without_its_budget_record_is_not_taken_as_paid(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.register()
    bench.now = ISSUED
    with monkeypatch.context() as patch:
        STOPS["admitted-not-claimed"](patch)
        with pytest.raises(Crash):
            bench.zone_b_eval()
    bench.case.a.db_path.with_suffix(".budget.sqlite").unlink()
    code, _, err = bench.zone_b_eval()
    assert code == 2 and "budget reservation" in err
    assert bench.count("ZONE_B_ATTEMPT_CLAIMED") == 0


def test_early_evaluation_waits_for_release_and_a_lost_handoff_is_issued_again(
    bench: Bench,
) -> None:
    bench.register()
    bench.now = EVALUATED
    for _ in range(2):  # calling again while waiting changes nothing
        code, out, err = bench.zone_b_eval()
        assert code == 0, err
        waiting = json.loads(out)
        assert waiting["status"] == "RELEASE_PENDING"
        assert not {"decision", "evidence_class", "execution_status", "isolation"} & set(waiting)
        assert "ADVANCE" not in out + err
        assert bench.count("ZONE_B_RELEASE") == bench.count("ZONE_B_RELEASE_BLOCKED") == 0
        assert not bench.handoff.exists()
    ran = len(bench.runs)
    bench.now = ISSUED
    code, _, err = bench.zone_b_eval()
    assert code == 0, err
    first = bench.handoff.read_bytes()
    bench.handoff.unlink()
    code, _, err = bench.zone_b_eval()
    assert code == 0, err
    assert bench.handoff.read_bytes() == first
    assert len(bench.runs) == ran
    bench.assert_done_once()


# --------------------------------------------------------------------------------------
# AR-01 and AR-11: cohorts that must not be locked, registered or evaluated
# --------------------------------------------------------------------------------------


def _other_cohort(case: Case, defect: str) -> CohortContract:
    data = case.cohort.model_dump(mode="json")
    data["cohort_id"] = "cohort-other"
    scope, window = data["evidence_scope"], data["evaluation_window"]
    if defect == "window":
        for bounds in (scope, window):
            bounds.update(start_utc="2022-01-01T00:00:00Z", end_utc="2022-02-14T00:00:00Z")
    elif defect == "naive":
        window["end_utc"] = window["end_utc"].removesuffix("Z").removesuffix("+00:00")
    elif defect == "scope":
        scope["start_utc"] = "2024-12-31T23:00:00Z"
    elif defect == "version":
        del scope["card_version"]
    else:
        data["candidate_ids"].append("card-second")
        data["test_count"] = 2
    return CohortContract.model_validate(data)


DEFECTS = {
    "window": "F_WINDOW_NOT_OOS",
    "scope": "F_WINDOW_NOT_OOS",
    "naive": "F_NOT_UTC",
    "version": "F_COHORT_CARD",
    "candidates": "F_COHORT_CARD",
}


def _register_card(case: Case) -> None:
    card = case.card
    case.a.insert_record(
        "cards",
        {
            "card_id": card.card_id,
            "version": card.version,
            "root_id": card.root_id,
            "campaign_id": card.campaign_id,
            "lifecycle_state": "REGISTERED",
            "spec_hash": compute_spec_hash(card),
            "payload_json": {"card": card.model_dump(mode="json")},
        },
    )


def test_a_lost_bundle_file_is_exported_again_for_the_same_approval_only(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    case = make_case(tmp_path_factory.mktemp("approve"))
    _register_card(case)
    monkeypatch.setitem(FreezeWorkflow.__init__.__kwdefaults__, "clock", lambda: utc_time(case.at))
    cohort = case.root / "cohort.json"
    cohort.write_text(case.cohort.model_dump_json(), encoding="utf-8")

    def authorize(name: str) -> Path:
        signed = sign_freeze_authorization(case.request(), case.human, APPROVER)
        path = case.root / name
        path.write_text(json.dumps(signed.envelope()), encoding="utf-8")
        return path

    first, second = authorize("first.json"), authorize("second.json")

    def approve(out: str, auth: Path = first, **files: Path) -> tuple[int, str]:
        code = cli.main(
            [
                *("freeze-approve", "--ledger-path", str(case.a.db_path), "--card-id", CARD_ID),
                *("--cohort-json", str(cohort), "--authorization", str(auth)),
                *("--strategy", str(files.get("strategy", case.strategy))),
                *("--release-policy", str(files.get("policy", case.release_policy))),
                *("--trust-anchors", str(case.anchors), "--bundle-out", str(case.root / out)),
            ]
        )
        return code, capsys.readouterr().err

    with monkeypatch.context() as patch:
        patch.setattr(cli, "_write_new", _crash)
        with pytest.raises(Crash):
            approve("bundle.json")
    frozen = case.a.query_events()
    strategy = case.strategy.with_name("other.py")
    strategy.write_bytes(case.strategy.read_bytes() + b"\n")
    policy = case.root / "other-policy.yaml"
    policy.write_bytes(case.release_policy.read_bytes() + b"\n")
    # A second signature over the same terms, or other inputs, is another approval.
    for code, err in (
        approve("bad.json", second),
        approve("bad.json", strategy=strategy),
        approve("bad.json", policy=policy),
    ):
        assert code == 2 and "F_" in err
    assert not (case.root / "bad.json").exists()

    code, err = approve("bundle.json")
    assert code == 0, err
    exported = (case.root / "bundle.json").read_bytes()
    assert json.loads(exported) == case.record()["bundle"]
    code, err = approve("bundle.json")
    assert code == 2 and "refusing to overwrite" in err
    assert (case.root / "bundle.json").read_bytes() == exported
    assert case.a.query_events() == frozen


@pytest.mark.parametrize("defect", DEFECTS)
def test_freeze_request_refuses_the_cohort_before_locking_it(
    tmp_path_factory: pytest.TempPathFactory, capsys: pytest.CaptureFixture[str], defect: str
) -> None:
    case = make_case(
        tmp_path_factory.mktemp("request"),
        stage3={"run": {"payload_json": {"strategy_source": SOURCE}}},
    )
    _register_card(case)

    def request(cohort: CohortContract, name: str) -> int:
        path = case.root / f"{name}.json"
        path.write_text(cohort.model_dump_json(), encoding="utf-8")
        return cli.main(
            [
                *("freeze-request", "--ledger-path", str(case.a.db_path), "--card-id", CARD_ID),
                *("--cohort-json", str(path), "--strategy-out", str(case.root / f"{name}.py")),
                *("--request-out", str(case.root / f"{name}-request.json")),
                *("--approver-id", APPROVER, "--signed-at", SIGNED),
            ]
        )

    assert request(_other_cohort(case, defect), "bad") == 2
    assert DEFECTS[defect] in capsys.readouterr().err
    assert [row["cohort_id"] for row in case.a.query_events(table="cohorts")] == ["cohort-own"]
    assert not (case.root / "bad.py").exists()
    assert request(case.cohort, "good") == 0


@pytest.mark.parametrize("defect", ["window", "version"])
def test_zone_b_refuses_a_cohort_frozen_before_these_checks(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    defect: str,
) -> None:
    case = make_case(tmp_path_factory.mktemp("old-freeze"), producer_key=True)
    case.cohort = _other_cohort(case, defect)
    case.manager.preregister_cohort(case.cohort)
    monkeypatch.setattr("evaluation.freeze.require_oos_cohort", lambda *_: None, raising=False)
    case.approve()
    bench = Bench(case, monkeypatch, capsys)
    code, _, err = bench.zone_b_eval("--register-only")
    assert code == 2 and DEFECTS[defect] in err
    assert case.b.query_events() == []


@pytest.mark.parametrize("wrong", ["approver", "policy"])
def test_unapproved_terms_are_refused_before_registration(bench: Bench, wrong: str) -> None:
    policy = bench.case.root / "other-policy.yaml"
    policy.write_bytes(bench.case.release_policy.read_bytes() + b"\n")
    flags = {
        "approver": ("--approved-by", "human:other"),
        "policy": ("--release-policy", str(policy)),
    }[wrong]
    code, _, err = bench.zone_b_eval("--register-only", *flags)
    assert code == 2 and "H_REG" in err
    assert bench.case.b.query_events() == []
    bench.register()


def test_a_stored_registration_nobody_approved_never_spends_the_attempt(bench: Bench) -> None:
    case = bench.case
    register_frozen_cohort(
        case.b,
        case.cohort,
        code_sha256={CARD_ID: case.record()["bundle"]["code_hash"]},
        approved_by="human:other",
        release_policy_path=case.release_policy,
        exposure_ledger=case.a,
    )
    bench.now = ISSUED
    before = case.b.query_events()
    code, _, err = bench.zone_b_eval()
    assert code == 2 and "H_REG" in err
    assert case.b.query_events() == before and bench.runs == []
    assert bench.charged() == (0, 0)


def test_the_recovered_handoff_finalizes(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    bench.register()
    bench.now = ISSUED
    with monkeypatch.context() as patch:
        STOPS["run-not-judged"](patch)
        with pytest.raises(Crash):
            bench.zone_b_eval()
    assert bench.zone_b_eval()[0] == 0
    case = bench.case
    bundle = FrozenBundle13(**case.record()["bundle"])
    handoff = json.loads(bench.handoff.read_text(encoding="utf-8"))
    assert case.finalize(bundle, handoff) is OwnLifecycleState.LIVE_PILOT_READY
