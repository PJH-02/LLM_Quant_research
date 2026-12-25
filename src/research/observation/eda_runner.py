"""Zone A controller for the bounded exploratory observation sub-loop."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import RLock
from typing import Any
from uuid import uuid4

import polars as pl

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge
from core.budget import BudgetManager
from core.contracts import LedgerProtocol, ZoneId, assert_market_clock, canonical_json_hash
from core.exceptions import BudgetExceededError, LookaheadViolationError, PolicyViolationError
from core.schemas import BudgetDelta, BudgetRequest, EDARequest, ResearchMandate
from research.requirements import listed

from .cross_eda import (
    _COMPARISON,
    _NULL_TEST,
    _OPERATORS,
    _PERCENTILES,
    _VARIABLES,
    ALLOWED_OPERATIONS,
    ALLOWED_STATISTICS,
    _by_symbol,
    _check_bar_availability,
    _condition,
    _decision_ms,
    _number_column,
    _ordered_bars,
    _state_statistics,
    _variable,
    compare_relationship,
    extract_state,
    scan_response,
)
from .fixed_panels import (
    _CUTOFF,
    _IS_START,
    _MILLISECOND,
    _loaded_months,
    _record_exposure,
    _scope,
    _utc,
    _zone_a_ledger,
)

_ZONE_LABELS = frozenset({"DISCOVERY", "ADAPTIVE_DEV", "RECENT_OBS"})
_SOURCE = "EXPLORATORY_EDA"
_DATASET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:@[A-Za-z0-9][A-Za-z0-9_.-]*)?")
_ATTEMPT_LOCK = RLock()


class EDABoundExceededError(PolicyViolationError):
    """The question has reached its EDA attempt limit."""


@dataclass(frozen=True)
class _Plan:
    start: datetime
    end: datetime
    conditions: list[str]
    horizon: int
    window_bars: int
    max_lag: int
    interaction: bool
    cells: int


_WINDOW_ZONES = {"discovery": "DISCOVERY", "is": "ADAPTIVE_DEV"}


def _endpoint(window: dict[str, Any], key: str, *, end: bool) -> datetime:
    """Parse every supplied alias; an explicit null is a supplied, invalid value."""
    supplied = [alias for alias in (key, f"{key}_utc") if alias in window]
    if not supplied:
        raise ValueError(f"Window requires {key} or {key}_utc")
    values = {alias: _utc(window[alias], end=end) for alias in supplied}
    if len(set(values.values())) != 1:
        raise ValueError(f"Window {key} and {key}_utc disagree")
    return values[supplied[0]]


def _window_endpoints(window: dict[str, Any]) -> tuple[datetime, datetime]:
    """Resolve start/start_utc and end/end_utc; aliases must name the same instant."""
    return _endpoint(window, "start", end=False), _endpoint(window, "end", end=True)


def _window_zone_label(window: dict[str, Any], default: str) -> str:
    """Explicit zone_label wins; a logical window label maps to one zone; else default.

    An unknown or non-string label invalidates the whole mandate entry.
    """
    if "zone_label" in window:
        label = window["zone_label"]
        if not isinstance(label, str) or label not in _ZONE_LABELS:
            raise ValueError(f"Mandate window has an invalid zone_label: {label!r}")
        return label
    if "window" in window:
        name = window["window"]
        zone = _WINDOW_ZONES.get(name.strip().casefold()) if isinstance(name, str) else None
        if zone is None:
            raise ValueError(f"Mandate window has an unknown window label: {name!r}")
        return zone
    return default


def _contained(req: EDARequest, mandate: ResearchMandate) -> tuple[datetime, datetime]:
    zone_label = req.window.get("zone_label")
    if (
        mandate.zone != ZoneId.ZONE_A
        or not isinstance(zone_label, str)
        or zone_label not in _ZONE_LABELS
    ):
        raise PolicyViolationError("EDA requires a Zone A mandate and an approved window zone")
    try:
        start, end = _window_endpoints(req.window)
        if start > end:
            raise ValueError("Window start follows its end")
        if end >= _CUTOFF:
            raise LookaheadViolationError("EDA window reaches the Zone A cutoff")
        if start < datetime(2020, 1, 1, tzinfo=UTC):
            raise PolicyViolationError("EDA window precedes Campaign 1")
        if (zone_label == "DISCOVERY" and end >= _IS_START) or (
            zone_label == "ADAPTIVE_DEV" and start < _IS_START
        ):
            raise PolicyViolationError("EDA window does not match its Campaign 1 zone")
        # Validate every entry before deciding: a match must not hide a malformed entry.
        matched = False
        for window in mandate.allowed_windows:
            if not isinstance(window, dict):
                raise TypeError("Mandate windows must be mappings")
            lower, upper = _window_endpoints(window)
            if lower > upper:
                raise ValueError("Mandate window start follows its end")
            entry_label = _window_zone_label(window, zone_label)
            if entry_label == zone_label and lower <= start <= end <= upper:
                matched = True
    except (TypeError, ValueError) as exc:
        raise PolicyViolationError(f"Invalid EDA window: {exc}") from exc
    if not matched:
        raise PolicyViolationError("EDA window is outside the mandate")
    return start, end


_CLOCK_KEYS = (
    ("event_ms", "event_time"),
    ("available_ms", "available_time"),
    ("decision_ms", "decision_time"),
    ("execution_ms", "execution_time"),
)
_INTERACTION = "cond_2x2_contrast"
_MAX_DATASETS = {"extract_state": 1, "scan_response": 1, "compare_relationship": 2}
_ARITY = {"extract_state": 1, "scan_response": 2, "compare_relationship": 2}
_INTERACTION_ARITY = 3
_INTERACTION_CONDITIONS = 2
_MIN_HORIZON_BARS = 1
_MIN_WINDOW_BARS = 2
_MIN_LAG = 0


def _clock(req: EDARequest) -> None:
    values: list[int] = []
    for canonical, alternate in _CLOCK_KEYS:
        value = req.time_alignment.get(canonical, req.time_alignment.get(alternate))
        if type(value) is not int or (
            alternate in req.time_alignment
            and (
                type(req.time_alignment[alternate]) is not int
                or value != req.time_alignment[alternate]
            )
        ):
            raise LookaheadViolationError(f"EDA time_alignment requires integer {canonical}")
        values.append(value)
    assert_market_clock(values[0], values[1], values[2], values[3])


def _int_option(req: EDARequest, key: str, default: int, minimum: int) -> int:
    value = req.time_alignment.get(key, default)
    if type(value) is not int or value < minimum:
        raise PolicyViolationError(f"{key} must be an integer of at least {minimum}")
    return value


def _conditions(req: EDARequest, interaction: bool) -> list[str]:
    conditions = []
    for index, condition in enumerate(req.conditions):
        if not isinstance(condition, str):
            raise PolicyViolationError("EDA conditions must be declarative strings")
        own = interaction and index < _INTERACTION_CONDITIONS
        variable = req.variables[index if own else 0]
        _condition(condition, variable)
        conditions.append(condition)
    if interaction and len(conditions) != _INTERACTION_CONDITIONS:
        raise PolicyViolationError("An interaction requires one predicate each for X and Z")
    return conditions


def _budget_request(req: EDARequest, attempt_id: str) -> BudgetRequest:
    return BudgetRequest(request_id=attempt_id, eda_cells=req.expected_evaluated_cells)


def _attempt_scope(req: EDARequest) -> dict[str, Any]:
    return {
        "zone": ZoneId.ZONE_A.value,
        "source_kind": _SOURCE,
        "data_accessed": False,
        "requested_dataset_ids": req.dataset_ids,
        "requested_window": req.window,
    }


class BoundedEDARunner:
    """Run one declarative request per call and account for every attempted call.

    Dataset IDs are approved bridge dataset names with an optional @venue
    suffix (perp by default). A relationship can select left_symbol and
    right_symbol in time_alignment. A response uses variables [state, target],
    or [X, Z, target] with two predicates for cond_2x2_contrast.
    """

    def __init__(
        self,
        data_bridge: CryptoLegacyDataBridge,
        budget_mgr: BudgetManager,
        ledger: LedgerProtocol,
        *,
        max_eda_per_question: int = 3,
    ) -> None:
        if type(max_eda_per_question) is not int or max_eda_per_question < 1:
            raise ValueError("max_eda_per_question must be a positive integer")
        self._bridge = data_bridge
        self._budget = budget_mgr
        self._ledger = _zone_a_ledger(ledger)
        self._max_attempts = max_eda_per_question

    def _variables(self, dataset_id: str, end: datetime) -> list[str]:
        """The allowlisted numeric columns the dataset holds at ``end`` (schema only)."""
        dataset, _, venue = dataset_id.partition("@")
        instant = end.isoformat()
        schema = self._bridge.load_bars_window(
            dataset,
            venue or "perp",
            logical_window="discovery" if end < _IS_START else "is",
            start_utc=instant,
            end_utc=instant,
        ).schema
        names = {name for name, dtype in schema.items() if dtype.is_numeric()} & _VARIABLES
        return sorted(names | ({"return"} if "close" in names else set()))

    def requirements(self, mandate: ResearchMandate, *, observed_until: str) -> list[str]:
        """The rules of ``_validate`` in words, from the constants it checks with.

        The variables listed are the columns the archive holds at ``observed_until``.
        """
        windows = []
        for window in mandate.allowed_windows:
            start, end = _window_endpoints(window)
            label = _window_zone_label(window, listed(_ZONE_LABELS))
            windows.append((label, start, end))
        _, start, _ = windows[0]
        event_ms = (start - datetime(1970, 1, 1, tzinfo=UTC)) // _MILLISECOND
        clock = dict(
            zip(
                (canonical for canonical, _ in _CLOCK_KEYS),
                (event_ms, event_ms + 59_999, event_ms + 59_999, event_ms + 60_000),
                strict=True,
            )
        )
        datasets = {
            dataset: self._variables(dataset, datetime.fromisoformat(observed_until))
            for dataset in mandate.allowed_dataset_ids
            if self._bridge.serves(dataset)
        }
        operations = ALLOWED_OPERATIONS & set(mandate.allowed_tools or ALLOWED_OPERATIONS)
        statistics = ALLOWED_STATISTICS & set(mandate.allowed_statistics or ALLOWED_STATISTICS)
        return [
            (
                "window has start and end (ISO 8601 UTC, at most millisecond precision) and "
                "zone_label, inside one of: "
                + "; ".join(
                    f"zone_label {label} from {lower.isoformat()} to {upper.isoformat()}"
                    for label, lower, upper in windows
                )
                + "."
            ),
            (
                "A request loads every instrument of its whole window into memory: keep the "
                "window to about one calendar month."
            ),
            (
                "time_alignment holds integer epoch milliseconds "
                f"{', '.join(clock)}, with event at or before available, available at or before "
                "decision, and decision strictly before execution. For the first bar of the "
                "window: " + ", ".join(f"{key} {value}" for key, value in clock.items()) + "."
            ),
            (
                f"operation is one of: {listed(operations)}. statistic is one of: "
                f"{listed(statistics)}. adaptive_flag is true."
            ),
            (
                "dataset_ids and the variables each holds: "
                + "; ".join(f"{name} has {', '.join(held)}" for name, held in datasets.items())
                + ". No other dataset or variable can be used. dataset_ids is never empty. With two "
                "datasets the first variable is read from the first and the second from the second."
            ),
            (
                "Number of dataset_ids at most: "
                + ", ".join(f"{name} {count}" for name, count in _MAX_DATASETS.items())
                + ". Number of variables exactly: "
                + ", ".join(f"{name} {count}" for name, count in _ARITY.items())
                + f" (but {_INTERACTION_ARITY} with statistic {_INTERACTION})."
            ),
            (
                "scan_response takes variables [state, target] and measures the target value "
                "time_alignment.horizon_bars bars later. horizon_bars and its alias label_horizon "
                f"are integers of at least {_MIN_HORIZON_BARS}, each checked whenever given."
            ),
            (
                f"statistic {_INTERACTION} needs operation scan_response, "
                f"{_INTERACTION_ARITY} variables [X, Z, target] and exactly "
                f"{_INTERACTION_CONDITIONS} conditions, one "
                "for X and one for Z."
            ),
            (
                "compare_relationship takes optional time_alignment integers window_bars (at "
                f"least {_MIN_WINDOW_BARS}) and max_lag (at least {_MIN_LAG}), and optional left_symbol and right_symbol "
                "naming one instrument each; name both to compare two instruments."
            ),
            (
                "Each condition is a string: an optional variable name, one of the operators "
                f"{' '.join(_OPERATORS)}, and a finite number or a percentile such as p90 or "
                f"percentile(97.5), from {_PERCENTILES[0]} to {_PERCENTILES[1]}; or a variable "
                "name followed by is_not_null. No and/or. Every variable above is numeric, so "
                "never compare with true or false. With two datasets, conditions apply to the first "
                "and can name only its variables. The whole string matches one of these "
                f"patterns: {_COMPARISON.pattern} or {_NULL_TEST.pattern}"
            ),
            (
                "expected_evaluated_cells is an integer of at least 1, or max_lag + 1 for "
                "compare_relationship."
            ),
        ]

    def _validate(self, req: EDARequest, mandate: ResearchMandate, attempts: int) -> _Plan:
        start, end = _contained(req, mandate)
        if req.operation not in ALLOWED_OPERATIONS or req.statistic not in ALLOWED_STATISTICS:
            raise PolicyViolationError("EDA operation or statistic is outside the allowlist")
        if req.adaptive_flag is not True:
            raise PolicyViolationError("EDA requires an adaptive research request")
        if (mandate.allowed_tools and req.operation not in mandate.allowed_tools) or (
            mandate.allowed_statistics and req.statistic not in mandate.allowed_statistics
        ):
            raise PolicyViolationError("EDA operation or statistic is outside the mandate")
        if type(attempts) is not int or attempts < 0:
            raise PolicyViolationError("current_question_attempts must be a nonnegative integer")
        logged = self._ledger.query_events(
            table="eda_requests",
            filters={"campaign_id": mandate.campaign_id, "question_id": req.question_id},
        )
        if max(attempts, len(logged)) >= self._max_attempts:
            raise EDABoundExceededError(
                f"EDA question attempt limit reached ({self._max_attempts})"
            )
        if not req.dataset_ids or not all(
            dataset in mandate.allowed_dataset_ids and _DATASET.fullmatch(dataset)
            for dataset in req.dataset_ids
        ):
            raise PolicyViolationError("EDA dataset is outside the mandate")
        if len(req.dataset_ids) > _MAX_DATASETS[req.operation]:
            raise PolicyViolationError("Too many datasets for this EDA operation")
        _clock(req)
        interaction = req.statistic == _INTERACTION
        if interaction and req.operation != "scan_response":
            raise PolicyViolationError("The 2x2 contrast requires scan_response")
        arity = _INTERACTION_ARITY if interaction else _ARITY[req.operation]
        if len(req.variables) != arity:
            raise PolicyViolationError(f"{req.operation} requires {arity} variables")
        for variable in req.variables:
            _variable(variable)
        conditions = _conditions(req, interaction)
        horizon, window_bars, max_lag = 1, 20, 0
        if req.operation == "scan_response":
            horizon = _int_option(req, "label_horizon", _MIN_HORIZON_BARS, _MIN_HORIZON_BARS)
            horizon = _int_option(req, "horizon_bars", horizon, _MIN_HORIZON_BARS)
        if req.operation == "compare_relationship":
            window_bars = _int_option(req, "window_bars", 20, _MIN_WINDOW_BARS)
            max_lag = _int_option(req, "max_lag", _MIN_LAG, _MIN_LAG)
        cells = max_lag + 1
        if type(req.expected_evaluated_cells) is not int or req.expected_evaluated_cells < cells:
            raise BudgetExceededError(f"EDA requires a reservation for at least {cells} cells")
        # BudgetManager exposes throttle status but no projected-usage preflight.
        # Reuse its exact capacity check for validation and reserve atomically at execution.
        with self._budget._transaction(write=False) as connection:
            now = datetime.now(UTC)
            self._budget._check_capacity(
                connection,
                _budget_request(req, req.eda_request_id),
                mandate.campaign_id,
                now,
            )
            if mandate.budget_limits is not None:
                resources, _, _ = self._budget._capacities(connection, mandate.campaign_id, now)
                if (
                    resources["SEARCH"][0].used + req.expected_evaluated_cells
                    > mandate.budget_limits.eda_cells
                ):
                    raise BudgetExceededError(
                        "EDA request exceeds the mandate's remaining Search limit"
                    )
        return _Plan(start, end, conditions, horizon, window_bars, max_lag, interaction, cells)

    def _audit(
        self,
        req: EDARequest,
        mandate: ResearchMandate,
        attempt_id: str,
        *,
        status: str,
        scope_records: list[dict[str, Any]],
        evaluated: int = 0,
        reason: str | None = None,
        result: dict[str, Any] | None = None,
    ) -> None:
        payload = {
            "status": status,
            "rejection_reason": reason,
            "question_id": req.question_id,
            "eda_request_id": req.eda_request_id,
            "requested_dimensions": {
                "variables": req.variables,
                "datasets": req.dataset_ids,
                "conditions": req.conditions,
                "window": req.window,
            },
            "evaluated_cells": evaluated,
            "visible_cells": evaluated if result is not None else 0,
            "selection_rule": "all_evaluated" if result is not None else None,
        }
        self._ledger.insert_record(
            "eda_requests",
            {
                "eda_request_id": req.eda_request_id,
                "question_id": req.question_id,
                "campaign_id": mandate.campaign_id,
                "operation": req.operation if req.operation in ALLOWED_OPERATIONS else None,
                "statistic": req.statistic,
                "expected_evaluated_cells": (
                    req.expected_evaluated_cells
                    if type(req.expected_evaluated_cells) is int
                    and req.expected_evaluated_cells >= 0
                    else None
                ),
                "status": status,
                "payload_json": {**payload, "request": req.model_dump(mode="json")},
            },
            idempotency_key=attempt_id,
        )
        self._ledger.insert_record(
            "eda_queries",
            {
                "eda_query_id": attempt_id,
                "eda_request_id": req.eda_request_id,
                "evaluated_cells": evaluated,
                "status": status,
                "result_json": result,
                "payload_json": payload,
            },
            idempotency_key=attempt_id,
        )
        fingerprint = canonical_json_hash(
            {
                "question_id": req.question_id,
                "operation": req.operation,
                "statistic": req.statistic,
                "dimensions": payload["requested_dimensions"],
                "time_alignment": req.time_alignment,
            }
        )
        previous = self._ledger.query_events(
            table="trials",
            filters={"campaign_id": mandate.campaign_id, "root_id": fingerprint},
        )
        self._ledger.insert_record(
            "trials",
            {
                "trial_id": attempt_id,
                "campaign_id": mandate.campaign_id,
                "root_id": fingerprint,
                "N_raw": 1,
                "N_unique": int(not previous),
                "N_hypothesis": 0,
                "payload_json": payload,
            },
            idempotency_key=attempt_id,
        )
        for scope in scope_records or [_attempt_scope(req)]:
            _record_exposure(self._ledger, attempt_id, scope, payload)

    def validate_request(
        self,
        req: EDARequest,
        *,
        mandate: ResearchMandate,
        current_question_attempts: int,
    ) -> tuple[bool, str]:
        """Check the request without reserving budget and record rejected preflights."""
        with _ATTEMPT_LOCK:
            try:
                self._validate(req, mandate, current_question_attempts)
            except (PolicyViolationError, LookaheadViolationError, BudgetExceededError) as exc:
                self._audit(
                    req, mandate, uuid4().hex, status="REJECTED", scope_records=[], reason=str(exc)
                )
                return False, str(exc)
        return True, ""

    def _load(
        self,
        req: EDARequest,
        plan: _Plan,
        scopes: list[dict[str, Any]],
    ) -> list[pl.DataFrame]:
        _, root_id = self._bridge._data_root()
        datasets = []
        for index, dataset_id in enumerate(req.dataset_ids):
            # With two datasets each side holds its own variable; conditions belong to the first.
            wanted = set(req.variables if len(req.dataset_ids) == 1 else [req.variables[index]])
            if index == 0:
                wanted |= {_condition(text, req.variables[0])[0] for text in plan.conditions}
            dataset, _, venue = dataset_id.partition("@")
            venue = venue or "perp"
            source = _loaded_months(self._bridge, dataset, venue, plan.start, plan.end)
            frames = []
            for bars, month in source:
                scopes.append(
                    _scope(
                        bars,
                        dataset=dataset,
                        venue=venue,
                        version=f"{root_id}:{dataset}:{venue}",
                        month=month,
                        source=_SOURCE,
                    )
                )
                frames.append(bars)
            combined = _ordered_bars(pl.concat(frames, how="diagonal_relaxed"))
            if {"available_ms", "decision_ms"} & set(combined.columns):
                _check_bar_availability(combined)
                end_ms = (plan.end - datetime(1970, 1, 1, tzinfo=UTC)) // _MILLISECOND
                combined = combined.filter(_decision_ms(combined) <= end_ms)
            if "return" in wanted and "return" not in combined.columns:
                price = _number_column(combined, "close")
                combined = combined.with_columns(
                    _by_symbol(price / price.shift(1) - 1, combined).alias("return"),
                )
            datasets.append(combined)
        return datasets

    def _run(self, req: EDARequest, plan: _Plan, datasets: list[pl.DataFrame]) -> dict[str, Any]:
        first = datasets[0]
        variable = req.variables[0]
        if req.operation == "extract_state":
            state = extract_state(first, variable=variable, conditions=plan.conditions)
            result = _state_statistics(state, variable)
        elif req.operation == "scan_response":
            if plan.interaction:
                z, target = req.variables[1:]
                state = extract_state(
                    first, variable=variable, conditions=plan.conditions[:1]
                ).rename(
                    {"state": "state_x"},
                )
                state = extract_state(state, variable=z, conditions=plan.conditions[1:]).rename(
                    {"state": "state_z"},
                )
            else:
                target = req.variables[1]
                state = extract_state(first, variable=variable, conditions=plan.conditions)
            state_value = (
                pl.col(variable).cast(pl.Float64)
                if state.schema[variable] == pl.Boolean
                else (_number_column(state, variable))
            )
            state = state.with_columns(state_value.alias("state_value"))
            result = scan_response(
                state,
                target_col=target,
                horizon_bars=plan.horizon,
                is_interaction_claim=plan.interaction,
            )
        else:
            second = datasets[-1]
            left = self._relationship_input(first, req, variable, "left_symbol", plan.conditions)
            right = self._relationship_input(second, req, req.variables[1], "right_symbol", [])
            result = compare_relationship(
                left, right, window_bars=plan.window_bars, max_lag=plan.max_lag
            )
            result["statistic_by_lag"] = {
                lag: stats[req.statistic] for lag, stats in result["lag_statistics"].items()
            }
        result["statistic"] = req.statistic
        if req.operation != "compare_relationship":
            result["statistic_value"] = result[req.statistic]
        return result

    @staticmethod
    def _relationship_input(
        bars: pl.DataFrame,
        req: EDARequest,
        variable: str,
        side: str,
        conditions: list[str],
    ) -> pl.DataFrame:
        symbol = req.time_alignment.get(side)
        if symbol is not None:
            if not isinstance(symbol, str) or symbol not in bars["symbol"]:
                raise PolicyViolationError(f"Unavailable instrument selector: {side}")
            bars = bars.filter(pl.col("symbol") == symbol)
        state = extract_state(bars, variable=variable, conditions=conditions)
        value = pl.when(pl.col("state")).then(_number_column(state, variable))
        return state.with_columns(value.alias("value"))

    def execute_request(
        self,
        req: EDARequest,
        *,
        mandate: ResearchMandate,
        current_question_attempts: int,
    ) -> dict[str, Any]:
        """Execute against pinned windows, settle budget, and record the terminal attempt."""
        with _ATTEMPT_LOCK:
            return self._execute(req, mandate, current_question_attempts)

    def _execute(self, req: EDARequest, mandate: ResearchMandate, attempts: int) -> dict[str, Any]:
        attempt_id = uuid4().hex
        scopes: list[dict[str, Any]] = []
        try:
            plan = self._validate(req, mandate, attempts)
            reservation = self._budget.reserve(
                _budget_request(req, attempt_id),
                campaign_id=mandate.campaign_id,
            )
        except Exception as exc:
            self._audit(
                req, mandate, attempt_id, status="REJECTED", scope_records=scopes, reason=str(exc)
            )
            raise

        evaluated = 0
        try:
            datasets = self._load(req, plan, scopes)
            evaluated = plan.cells
            result = self._run(req, plan, datasets)
        except Exception as exc:
            try:
                self._audit(
                    req,
                    mandate,
                    attempt_id,
                    status="FAILED",
                    scope_records=scopes,
                    evaluated=evaluated,
                    reason=str(exc),
                )
            finally:
                self._budget.settle(
                    reservation.reservation_id,
                    BudgetDelta(eda_cells=evaluated),
                    "CANCELLED",
                )
            raise
        try:
            self._budget.settle(reservation.reservation_id, BudgetDelta(eda_cells=evaluated))
        except Exception as exc:
            self._audit(
                req,
                mandate,
                attempt_id,
                status="FAILED",
                scope_records=scopes,
                evaluated=evaluated,
                reason=str(exc),
            )
            raise
        # The ledger requires JSON object keys to be strings.
        if req.operation == "compare_relationship":
            result = {
                key: {str(lag): value for lag, value in values.items()}
                if isinstance(values, dict)
                else values
                for key, values in result.items()
            }
        self._audit(
            req,
            mandate,
            attempt_id,
            status="COMPLETED",
            scope_records=scopes,
            evaluated=evaluated,
            result=result,
        )
        return result
