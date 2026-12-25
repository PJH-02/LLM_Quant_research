"""Catalogue collection over a fake HTTP transport. Every response here is synthetic."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from adapters.genomic_wqb import module_guard
from core.file_lock import exclusive_file_lock
from silos.worldquant import cli
from silos.worldquant.catalog import CatalogField, CatalogOperator, WQCatalog, load_catalog
from silos.worldquant.w1_seeder import _PROMPT_FIELDS, prompt_catalog
from tests.unit.test_wq_live_transport import RC, Clock, Wire, clock, wire

__all__ = ["clock", "wire"]  # fixtures

pytestmark = pytest.mark.skipif(
    not (module_guard.default_wqb_root() / "server/wqb_api.py").is_file(),
    reason="requires the pinned read-only GenomicWQB checkout",
)
CATALOG = ["catalog", "--live", "--account", RC]
Answer = tuple[int, Any, dict[str, str]]


def _field(dataset: str, number: int, kind: str = "MATRIX") -> dict[str, Any]:
    return {
        "id": f"{dataset}_f{number}",
        "description": "synthetic",
        "dataset": {"id": dataset, "name": dataset},
        "category": {"id": "pv", "name": "Price Volume"},
        "type": kind,
        "coverage": 0.5,
        "userCount": number,
        "alphaCount": None,
    }


class Brain:
    """Answers by path. ``on`` replaces the answer of one dataset and offset once or for good."""

    def __init__(self, wire: Wire) -> None:
        self.wire = wire
        self.fields = {
            "ds1": [_field("ds1", n) for n in range(120)],
            "ds2": [_field("ds2", 0, "VECTOR"), _field("ds2", 1, "GROUP")],
            "ds3": [_field("ds3", n) for n in range(50)],
        }
        self.seen: list[tuple[str, str | None, int]] = []
        self.on: dict[tuple[str, int], list[Answer]] = {}

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        url = urlsplit(request.url or "")
        query = {key: value[0] for key, value in parse_qs(url.query).items()}
        dataset, offset = query.get("dataset.id"), int(query.get("offset", 0))
        code, body, headers = 200, None, {}
        if url.path in ("/data-fields", "/data-sets", "/operators"):
            self.seen.append((url.path, dataset, offset))
            answers = self.on.get((dataset or url.path, offset))
            if answers:
                code, body, headers = answers.pop(0)
            else:
                body = self.answer(url.path, dataset, offset)
            if url.path != "/operators":
                assert query["limit"] == "50" and query["region"] == "USA"
        self.wire.add(request.method or "", request.path_url, code, body, **headers)
        return self.wire.send(request, **kwargs)

    def answer(self, path: str, dataset: str | None, offset: int) -> Any:
        if path == "/operators":
            scope = ["COMBO", "REGULAR"]
            return [{"name": "rank", "category": "X", "scope": scope, "definition": "rank(x)"}]
        if path == "/data-sets":
            rows = [{"id": name, "fieldCount": len(f)} for name, f in self.fields.items()]
        else:
            rows = self.fields[dataset or ""]
        return {"count": len(rows), "results": rows[offset : offset + 50]}


@pytest.fixture
def brain(wire: Wire, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Brain:
    wire.login(capsys)
    brain = Brain(wire)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", brain.send)
    return brain


@pytest.fixture
def run(brain: Brain, capsys: pytest.CaptureFixture[str]) -> Callable[..., Any]:
    def run(*extra: str) -> tuple[int, dict[str, Any] | None, str]:
        code = brain.wire.run([*CATALOG, *extra])
        captured = capsys.readouterr()
        return code, json.loads(captured.out) if captured.out else None, captured.err

    return run


def _files(wire: Wire, pattern: str) -> list[Path]:
    return sorted((wire.zone / "catalogs").glob(pattern))


def test_complete_catalogue_and_status(
    brain: Brain, run: Callable[..., Any], capsys: pytest.CaptureFixture[str], clock: Clock
) -> None:
    code, result, progress = run()
    assert code == 0 and result["status"] == "COMPLETE"
    assert (result["fields"], result["operators"], result["requests"]) == (172, 1, 8)
    assert "elapsed_seconds" in result and "minutes left" in progress
    assert clock.sleeps == [1.5] * 7
    catalog = load_catalog(Path(result["path"]))
    assert catalog.missing_datasets == () and len(catalog.fields) == 172
    assert {f.type for f in catalog.fields} == {"MATRIX", "VECTOR", "GROUP"}
    assert _files(brain.wire, "*.partial.jsonl") == [] and _files(brain.wire, "*.tmp") == []
    assert brain.wire.run(["status"]) == 0
    listed = json.loads(capsys.readouterr().out)["catalogs"]
    assert listed["unfinished"] == []
    (entry,) = listed["finished"]
    assert (entry["fields"], entry["operators"], entry["missing_datasets"]) == (172, 1, 0)
    assert entry["collected_at_utc"] == catalog.collected_at_utc


def test_rate_limits_with_and_without_retry_after(
    brain: Brain, run: Callable[..., Any], clock: Clock
) -> None:
    brain.on[("ds1", 50)] = [(429, None, {"Retry-After": "37"}), (429, None, {}), (429, None, {})]
    code, result, _ = run()
    assert code == 0 and result["fields"] == 172 and result["requests"] == 11
    assert [s for s in clock.sleeps if s != 1.5] == [37.0, 5.0, 10.0]


def test_a_too_long_rate_limit_stops_and_keeps_finished_datasets(
    brain: Brain, run: Callable[..., Any]
) -> None:
    brain.on[("ds2", 0)] = [(429, None, {"Retry-After": "3600"})]
    code, result, error = run()
    assert code == 1 and result is None
    assert "BRAIN wants 3600s more" in error and "1 datasets are kept" in error
    assert _files(brain.wire, "*.json") == []


@pytest.mark.parametrize("stop", [(401, None, {}), (0, None, {})])
def test_resume_after_an_expired_session_or_lost_connection(
    brain: Brain, run: Callable[..., Any], stop: Answer
) -> None:
    brain.on[("ds3", 0)] = [stop]
    code, result, error = run()
    assert code == 1 and result is None and "2 datasets are kept" in error
    assert _files(brain.wire, "*.json") == []
    (partial,) = _files(brain.wire, "*.partial.jsonl")
    with partial.open("ab") as handle:  # a write that was cut off
        handle.write(b'{"dataset": "ds3", "fie')
    brain.seen.clear()
    code, result, _ = run()
    assert code == 0 and result["status"] == "COMPLETE" and result["fields"] == 172
    assert brain.seen == [("/data-fields", "ds3", 0)]


def _page(rows: list[dict[str, Any]], count: int) -> Answer:
    return 200, {"count": count, "results": rows}, {}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (_page([_field("ds3", n) for n in range(30)], 50), "received 30 of 50"),
        (_page([], 0), "received 0 fields, but /data-sets announces 50"),
        (_page([_field("ds3", 0)], 1), "received 1 fields, but /data-sets announces 50"),
        (_page([_field("ds3", 0)] * 50, 50), "came twice"),
        (_page([_field("ds1", n) for n in range(50)], 50), "does not belong"),
        (_page([_field("ds3", 0)], 10_000), "cap of one query"),
        (_page([_field("ds3", 7, "TENSOR")], 1), "field ds3_f7 has an unknown type: TENSOR"),
        ((400, None, {}), "BRAIN HTTP 400"),
        ((200, {"results": []}, {}), "no results or count"),
    ],
)
def test_a_bad_dataset_is_named_and_only_it_is_fetched_again(
    brain: Brain, run: Callable[..., Any], answer: Answer, reason: str
) -> None:
    brain.on[("ds3", 0)] = [answer]
    code, result, progress = run()
    assert code == 1 and result["status"] == "INCOMPLETE"
    assert reason in result["failed_datasets"]["ds3"] and "Dataset ds3 failed" in progress
    assert load_catalog(Path(result["path"])).missing_datasets == ("ds3",)
    brain.seen.clear()
    code, result, _ = run("--out", str(brain.wire.zone / "catalogs/again.json"))
    assert code == 0 and result["status"] == "COMPLETE"
    assert brain.seen == [("/data-fields", "ds3", 0)]


def test_changing_count_and_truncated_dataset_list_fail(
    brain: Brain, run: Callable[..., Any]
) -> None:
    brain.on[("ds1", 50)] = [_page([_field("ds1", n) for n in range(50, 100)], 121)]
    code, result, _ = run()
    assert code == 1 and "count changed from 120 to 121" in result["failed_datasets"]["ds1"]
    (partial,) = _files(brain.wire, "*.partial.jsonl")
    partial.unlink()
    brain.on[("/data-sets", 0)] = [_page([{"id": "ds1", "fieldCount": 1}], 3)]
    code, result, error = run()
    assert code == 1 and result is None and "received 1 of 3 rows" in error


def test_a_chosen_subset_names_the_rest_as_missing(brain: Brain, run: Callable[..., Any]) -> None:
    code, result, _ = run("--datasets", "ds2, ds3")
    assert code == 0 and result["status"] == "SUBSET" and result["fields"] == 52
    assert load_catalog(Path(result["path"])).missing_datasets == ("ds1",)
    code, result, error = run("--datasets", "nope")
    assert code == 1 and "no dataset nope" in error


def test_an_old_partial_is_not_mixed_in(brain: Brain, run: Callable[..., Any]) -> None:
    brain.on[("ds3", 0)] = [(401, None, {})]
    assert run()[0] == 1
    (partial,) = _files(brain.wire, "*.partial.jsonl")
    header, *rest = partial.read_text(encoding="utf-8").splitlines()
    old = (datetime.now(UTC) - timedelta(days=8)).isoformat()
    header = json.dumps({**json.loads(header), "started_at_utc": old})
    partial.write_text("\n".join([header, *rest]) + "\n", encoding="utf-8")
    code, result, progress = run()
    assert code == 0 and "too old" in progress and result["requests"] == 8


def test_output_stays_in_zone_c_and_is_never_overwritten(
    brain: Brain, run: Callable[..., Any], tmp_path: Path
) -> None:
    code, _, error = run("--out", str(tmp_path / "catalog.json"))
    assert code == 1 and "ZoneAccessDeniedError" in error
    out = brain.wire.zone / "catalogs/mine.json"
    out.parent.mkdir(parents=True)
    out.write_text("keep", encoding="utf-8")
    code, _, error = run("--out", str(out))
    assert code == 1 and "already exists" in error
    assert out.read_text(encoding="utf-8") == "keep" and brain.seen == []


def _catalog(fields: list[CatalogField]) -> WQCatalog:
    def op(name: str, *scope: str) -> CatalogOperator:
        return CatalogOperator(name=name, category="", scope=scope, definition="", description="")

    return WQCatalog(
        region="USA",
        universe="TOP3000",
        delay=1,
        collected_at_utc="2026-12-25T00:00:00Z",
        operators=(
            op("rank", "REGULAR"),
            op("ts_mean", "REGULAR", "COMBO"),
            op("vec_avg", "REGULAR"),
            op("combo_a", "COMBO"),
        ),
        fields=tuple(fields),
        missing_datasets=(),
    )


def _catalog_field(name: str, category: str, **over: Any) -> CatalogField:
    base = {"type": "MATRIX", "coverage": 1.0, "user_count": 1, "alpha_count": 1}
    return CatalogField(
        id=name, description="", dataset_id="d", category=category, **{**base, **over}
    )


def test_prompt_subset_is_bounded_balanced_and_deterministic() -> None:
    fields = [_catalog_field(f"news_{n}", "news", user_count=n) for n in range(500)]
    fields += [_catalog_field(f"pv_{n}", "pv") for n in range(5)]
    fields += [
        _catalog_field("empty", "other", coverage=None),
        _catalog_field("vector", "other", type="VECTOR"),
        _catalog_field("bad-name", "other"),
    ]
    subset = prompt_catalog(_catalog(fields))
    assert subset == prompt_catalog(_catalog(fields[::-1]))
    assert len(subset["allowed_fields"]) == _PROMPT_FIELDS
    assert subset["allowed_fields"][:3] == ["news_499", "empty", "pv_0"]
    assert {"pv_0", "pv_1", "pv_2", "pv_3", "pv_4"} <= set(subset["allowed_fields"])
    assert not {"vector", "bad-name"} & set(subset["allowed_fields"])
    assert subset["allowed_ops"] == ["rank", "ts_mean"]


def test_w1_reads_a_collected_catalogue(
    wire: Wire, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "catalog.json"
    names = [_catalog_field("returns", "pv")]
    path.write_text(_catalog(names).model_dump_json(), encoding="utf-8")
    draft = {
        "economic_idea": "Temporary price pressure reverses.",
        "fields": ["returns"],
        "operators": ["rank", "ts_mean"],
        "expression_template": "rank(ts_mean(returns, {d}))",
        "parameter_slots": {"d": [3, 5]},
        "expected_behavior": "Rank short-term returns.",
        "family": "flow",
        "source_atom_ids": ["M-FORCED-FLOW-001"],
    }
    answer = tmp_path / "answer.json"
    body = {"status": "OK", "artifact": {"templates": [draft]}}
    answer.write_text(json.dumps(body), encoding="utf-8")
    args = ["w1", "--offline-response-file", str(answer), "--campaign-id", "c"]
    args += ["--catalog-file", str(path)]
    assert wire.run(args) == 0
    assert json.loads(capsys.readouterr().out)["candidate_count"] == 2
    assert wire.run([*args, "--universe", "TOP1000"]) == 1
    assert "not for the requested grid" in capsys.readouterr().err
    assert cli._CATALOGS == "catalogs"


RANK = {"name": "rank", "scope": ["REGULAR"]}


@pytest.mark.parametrize(
    "body",
    [
        {"count": 2, "results": [RANK]},
        {"count": 1, "results": [RANK], "next": "/operators?offset=1"},
        {"results": [RANK]},
        {"count": 2, "results": [RANK, RANK]},
        [RANK, RANK],
        [],
    ],
)
def test_an_incomplete_operator_list_is_refused(
    brain: Brain, run: Callable[..., Any], body: Any
) -> None:
    brain.on[("/operators", 0)] = [(200, body, {})]
    code, result, error = run()
    assert code == 1 and result is None and "/operators" in error
    assert _files(brain.wire, "*") == [] or not _files(brain.wire, "*.json")


@pytest.mark.parametrize(
    "name", ["USA_TOP3000_D1.wq_rc_main.partial.jsonl", "a.lock", "a.json:b.json"]
)
def test_out_cannot_be_an_internal_file(brain: Brain, run: Callable[..., Any], name: str) -> None:
    code, result, _ = run("--out", str(brain.wire.zone / "catalogs" / name))
    assert code == 1 and result is None and brain.seen == []


def test_two_runs_cannot_write_the_same_file(brain: Brain, run: Callable[..., Any]) -> None:
    out = brain.wire.zone / "catalogs/mine.json"
    out.parent.mkdir(parents=True)
    with exclusive_file_lock(Path(f"{out}.lock"), timeout_sec=0):
        code, result, _ = run("--out", str(out), "--universe", "TOP1000")
    assert code == 1 and result is None and brain.seen == [] and not out.exists()


def test_a_file_that_appears_during_the_run_is_kept(
    brain: Brain, run: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    out = brain.wire.zone / "catalogs/mine.json"
    answer = brain.answer

    def appear(path: str, dataset: str | None, offset: int) -> Any:
        if dataset == "ds3":
            out.write_text("keep", encoding="utf-8")
        return answer(path, dataset, offset)

    monkeypatch.setattr(brain, "answer", appear)
    code, _, error = run("--out", str(out))
    assert code == 1 and "already exists" in error
    assert out.read_text(encoding="utf-8") == "keep" and _files(brain.wire, "*.tmp") == []


def test_resumed_datasets_are_checked_like_fresh_ones(
    brain: Brain, run: Callable[..., Any]
) -> None:
    brain.on[("ds3", 0)] = [(401, None, {})]
    assert run()[0] == 1
    (partial,) = _files(brain.wire, "*.partial.jsonl")
    header, first, second = partial.read_text(encoding="utf-8").splitlines()
    cut = json.loads(first)
    cut["fields"].pop()
    partial.write_text("\n".join([header, json.dumps(cut), second]) + "\n", encoding="utf-8")
    brain.seen.clear()
    code, result, progress = run()
    assert code == 0 and result["fields"] == 172
    assert "ds1" in progress and "announces 120" in progress
    assert {dataset for _, dataset, _ in brain.seen} == {"ds1", "ds3"}


def test_a_next_page_after_the_last_row_is_a_discrepancy(
    brain: Brain, run: Callable[..., Any]
) -> None:
    code, body, headers = _page([_field("ds3", n) for n in range(50)], 50)
    brain.on[("ds3", 0)] = [(code, {**body, "next": "/data-fields?offset=50"}, headers)]
    code, result, _ = run()
    assert code == 1 and "next page" in result["failed_datasets"]["ds3"]


def test_reasons_are_shown_when_every_dataset_fails(brain: Brain, run: Callable[..., Any]) -> None:
    for name in brain.fields:
        brain.on[(name, 0)] = [(400, None, {})]
    code, result, error = run()
    assert code == 1 and result is None and _files(brain.wire, "*.json") == []
    last = error.splitlines()[-1]
    assert all(f"{name}: BRAIN HTTP 400" in last for name in brain.fields)
