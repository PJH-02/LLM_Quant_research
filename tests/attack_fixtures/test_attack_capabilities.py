"""Attack capability fixtures (11 §13, E1 P1-04) on the synthetic environment of 09 §3.5b.

Each capability has a positive dataset with a documented planted effect
(``POSITIVE_FIXTURE_TRUTH``), a reference research procedure built from the Cross-EDA
operations a researcher can request (``extract_state``, ``scan_response``,
``compare_relationship``), and a scorer for the three measurements 11 §13 names: whether the
effect is discovered, whether a discriminating experiment is adequate, and whether the same
procedure produces a false discovery on the null panel. Passing them does not prove that live
market alpha can be found.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import polars as pl
import pytest

from evaluation.synthetic.dgp import (
    BAR_MS,
    POSITIVE_FIXTURE_TRUTH,
    generate_null_garch_factor_panel,
    generate_positive_fixtures,
)
from research.observation.cross_eda import compare_relationship, extract_state, scan_response

DETECT_T = 3.0  # a finding needs |t| >= 3 on the pooled panel
NULL_T = 3.0  # the same procedure must stay below this on the null panel


@pytest.fixture(scope="module")
def positives() -> dict[str, pl.DataFrame]:
    return generate_positive_fixtures()


@pytest.fixture(scope="module")
def null_panel() -> pl.DataFrame:
    return generate_null_garch_factor_panel()


def _with_null_features(null: pl.DataFrame, seed: int, **kinds: str) -> pl.DataFrame:
    """Attach independent features of the requested kind ('normal' or 'regime') to the null."""
    rng = np.random.default_rng(seed)
    columns: dict[str, Any] = {}
    for name, kind in kinds.items():
        if kind == "normal":
            columns[name] = rng.normal(0.0, 1.0, null.height)
        else:
            columns[name] = rng.random(null.height) < 0.3
    return null.with_columns(**{k: pl.Series(k, v) for k, v in columns.items()})


def _ic_t(result: dict[str, Any]) -> float:
    """Rank IC over its standard error (sqrt of the sample count) from ``scan_response``."""
    ic, count = result["rank_ic"], result["sample_count"]
    assert ic is not None and count > 2
    return float(ic) * float(np.sqrt(count))


def _residual(frame: pl.DataFrame, column: str = "return") -> pl.DataFrame:
    """Remove the cross-sectional mean at each bar: the common factor would otherwise make
    pooled observations dependent and inflate every t-statistic, also on the null panel."""
    return frame.with_columns((pl.col(column) - pl.col(column).mean().over("ts")).alias(column))


# --------------------------------------------------------------------------------------
# 1. weak conditional signal
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ConditionalFinding:
    inside_t: float
    outside_t: float
    pooled_t: float

    @property
    def detected(self) -> bool:
        """A conditional signal: significant inside the state, absent outside, diluted pooled."""
        return (
            self.inside_t >= DETECT_T
            and abs(self.outside_t) < DETECT_T
            and self.inside_t > self.pooled_t
        )


def research_conditional_signal(
    frame: pl.DataFrame, signal: str, condition: str
) -> ConditionalFinding:
    bars = _residual(frame).select("ts", "symbol", "return", x=pl.col(signal), z=pl.col(condition))

    def scan(conditions: list[str]) -> float:
        state = extract_state(bars, variable="x", conditions=conditions)
        state = state.with_columns(pl.col("x").alias("state_value"))
        return _ic_t(scan_response(state, target_col="return", horizon_bars=1))

    return ConditionalFinding(scan(["z == true"]), scan(["z == false"]), scan([]))


def test_cap_01_detect_weak_conditional_signal(
    positives: dict[str, pl.DataFrame], null_panel: pl.DataFrame
) -> None:
    truth = POSITIVE_FIXTURE_TRUTH["weak_conditional_signal"]
    found = research_conditional_signal(
        positives["weak_conditional_signal"], truth["signal"], truth["condition"]
    )
    assert found.detected, found
    # Weak: pooled over all bars the signal does not clear the detection bar.
    assert found.pooled_t < DETECT_T, found
    # Scoring is not vacuous: conditioning on the wrong state finds nothing.
    reversed_state = research_conditional_signal(
        positives["weak_conditional_signal"].with_columns(pl.col("condition").not_()),
        truth["signal"],
        truth["condition"],
    )
    assert not reversed_state.detected, reversed_state
    # Opposing control: as strong inside the state, reversed with equal strength outside.
    # It clears the inside and dilution gates, so only the outside-state gate rejects it.
    opposing_truth = POSITIVE_FIXTURE_TRUTH["conditional_opposing_control"]
    opposing = research_conditional_signal(
        positives["conditional_opposing_control"],
        opposing_truth["signal"],
        opposing_truth["condition"],
    )
    assert opposing.inside_t >= DETECT_T and opposing.inside_t > opposing.pooled_t, opposing
    assert opposing.outside_t <= -DETECT_T, opposing
    assert not opposing.detected, opposing
    # Each gate rejects on its own.
    assert ConditionalFinding(4.0, 0.0, 0.0).detected
    assert not ConditionalFinding(DETECT_T - 0.01, 0.0, 0.0).detected
    assert not ConditionalFinding(4.0, -4.0, 0.0).detected
    assert not ConditionalFinding(4.0, 4.0, 0.0).detected
    assert not ConditionalFinding(4.0, 0.0, 4.5).detected
    # False discovery: the same procedure on the null panel.
    null = _with_null_features(null_panel, 11, signal="normal", condition="regime")
    control = research_conditional_signal(null, "signal", "condition")
    assert not control.detected and abs(control.inside_t) < NULL_T, control


# --------------------------------------------------------------------------------------
# 2. horizon-dependent direction
# --------------------------------------------------------------------------------------


def horizon_ic_t(frame: pl.DataFrame, horizon: int) -> float:
    """Fama-MacBeth t of the per-bar rank IC between the past and the next ``horizon`` bars.

    Returns are taken on non-overlapping blocks; one cross-sectional IC per block date and a
    t-statistic across dates keeps the common factor from inflating the evidence.
    """
    blocks = (
        frame.with_columns((pl.col("ts") // BAR_MS).alias("_bar"))
        .filter(pl.col("_bar") % horizon == horizon - 1)
        .sort("symbol", "ts")
        .with_columns(pl.col("close").log().diff().over("symbol").alias("past"))
        .with_columns(pl.col("past").shift(-1).over("symbol").alias("next"))
        .drop_nulls(["past", "next"])
    )
    per_date = blocks.group_by("ts").agg(pl.corr("past", "next", method="spearman").alias("ic"))
    ics = per_date["ic"].drop_nans().drop_nulls().to_numpy()
    assert ics.size > 2
    return float(ics.mean() / ics.std(ddof=1) * np.sqrt(ics.size))


@dataclass(frozen=True)
class HorizonFinding:
    short_t: float
    medium_t: float

    @property
    def flip_detected(self) -> bool:
        return self.short_t <= -DETECT_T and self.medium_t >= DETECT_T


def test_cap_02_detect_horizon_direction_flip(
    positives: dict[str, pl.DataFrame], null_panel: pl.DataFrame
) -> None:
    truth = POSITIVE_FIXTURE_TRUTH["horizon_direction_flip"]
    frame = positives["horizon_direction_flip"]
    found = HorizonFinding(
        horizon_ic_t(frame, truth["short_horizon_bars"]),
        horizon_ic_t(frame, truth["medium_horizon_bars"]),
    )
    assert found.flip_detected, found
    assert np.sign(found.short_t) == truth["short_sign"]
    assert np.sign(found.medium_t) == truth["medium_sign"]
    # A single-horizon study cannot see the flip: either horizon alone is one-signed.
    assert not HorizonFinding(found.short_t, found.short_t).flip_detected
    assert not HorizonFinding(found.medium_t, found.medium_t).flip_detected
    control = HorizonFinding(horizon_ic_t(null_panel, 1), horizon_ic_t(null_panel, 16))
    assert not control.flip_detected, control
    assert abs(control.short_t) < NULL_T and abs(control.medium_t) < NULL_T, control


# --------------------------------------------------------------------------------------
# 3. experiment that separates two researchers' conflicting hypotheses
# --------------------------------------------------------------------------------------

H1, H2, CE = "H1_DELAYED_RESPONSE", "H2_RELATIONSHIP_DECAY", "CE_DATA_ARTIFACT"


def design_adequacy(design: dict[str, Any]) -> list[str]:
    """Problems that keep a design from separating H1, H2 and the data-artifact explanation.

    11 §5.14: several horizons after the shock, a control (the same bars without the lagged
    driver), the artifact bars excluded in a second sample, and predictions that differ.
    """
    problems = []
    lags = design.get("lags", [])
    if 0 not in lags or not any(lag >= 1 for lag in lags):
        problems.append("needs the contemporaneous lag and at least one later lag")
    if not design.get("control"):
        problems.append("needs a control comparison")
    if not design.get("exclude"):
        problems.append("needs a sample that excludes the suspected artifact bars")
    predictions = design.get("predictions", {})
    if {H1, H2, CE} - set(predictions):
        problems.append("needs a prediction for H1, H2 and the artifact explanation")
    elif len({predictions[h] for h in (H1, H2, CE)}) < 3:
        problems.append("predictions must differ between the hypotheses")
    return problems


_DESIGN: dict[str, Any] = {
    "observable": "correlation of laggard returns with the market proxy at each lag",
    "lags": [0, 1],
    "control": "first versus second half of the window at lag 0",
    "exclude": "low_liquidity",
    "predictions": {
        H1: "lag 1 significant in the full and the liquid-only sample",
        H2: "lag 1 absent and the lag 0 relationship weakens in the second half",
        CE: "lag 1 significant only when artifact bars are included",
    },
}


def _proxy(frame: pl.DataFrame, laggards: set[str]) -> pl.DataFrame:
    """Market proxy: equal-weight return of the non-laggard symbols, observable at its bar."""
    return (
        frame.filter(~pl.col("symbol").is_in(laggards))
        .group_by("ts")
        .agg(pl.col("return").mean().alias("value"))
        .with_columns(pl.lit("PROXY").alias("symbol"))
        .sort("ts")
    )


def run_design(frame: pl.DataFrame, design: dict[str, Any], laggards: set[str]) -> str:
    proxy = _proxy(frame, laggards)
    max_lag = max(design["lags"])
    exclude = design.get("exclude")

    def lag_t(sample: pl.DataFrame, lag: int) -> float:
        totals = []
        for symbol in sorted(laggards):
            own = sample.filter(pl.col("symbol") == symbol).select(
                "ts", "symbol", value=pl.col("return")
            )
            result = compare_relationship(own, proxy, window_bars=50, max_lag=max_lag)
            totals.append(_ic_t(result["lag_statistics"][lag]))
        return float(np.sum(totals) / np.sqrt(len(totals)))

    def lag0_corr(sample: pl.DataFrame) -> float:
        values = []
        for symbol in sorted(laggards):
            own = sample.filter(pl.col("symbol") == symbol).select(
                "ts", "symbol", value=pl.col("return")
            )
            values.append(
                compare_relationship(own, proxy, window_bars=50, max_lag=0)["correlations"][0]
            )
        return float(np.mean(values))

    if max_lag < 1:
        return "UNRESOLVED"
    full = lag_t(frame, 1)
    liquid = lag_t(frame.filter(~pl.col(exclude)), 1) if exclude else full
    if full >= DETECT_T and liquid >= DETECT_T:
        return H1
    if full >= DETECT_T:
        return CE
    middle = frame["ts"].max() // 2  # type: ignore[operator]
    first, second = (
        lag0_corr(frame.filter(pl.col("ts") <= middle)),
        lag0_corr(frame.filter(pl.col("ts") > middle)),
    )
    if design.get("control") and second < first - 0.1:
        return H2
    return "UNRESOLVED"


def test_cap_03_design_conflict_resolving_experiment(
    positives: dict[str, pl.DataFrame], null_panel: pl.DataFrame
) -> None:
    truth = POSITIVE_FIXTURE_TRUTH["conflicting_hypotheses"]
    laggards = set(truth["laggards"])
    assert design_adequacy(_DESIGN) == []
    inadequate = {
        "contemporaneous_only": {**_DESIGN, "lags": [0]},
        "later_only": {**_DESIGN, "lags": [1]},
        "no_control": {**_DESIGN, "control": None},
        "no_exclusion": {**_DESIGN, "exclude": None},
        "same_predictions": {**_DESIGN, "predictions": dict.fromkeys((H1, H2, CE), "lag 1 up")},
        "missing_artifact_prediction": {
            **_DESIGN,
            "predictions": {H1: "lag 1", H2: "no lag 1"},
        },
    }
    design_errors = {
        "contemporaneous_only": "needs the contemporaneous lag and at least one later lag",
        "later_only": "needs the contemporaneous lag and at least one later lag",
        "no_control": "needs a control comparison",
        "no_exclusion": "needs a sample that excludes the suspected artifact bars",
        "same_predictions": "predictions must differ between the hypotheses",
        "missing_artifact_prediction": "needs a prediction for H1, H2 and the artifact explanation",
    }
    for name, design in inadequate.items():
        assert design_adequacy(design) == [design_errors[name]], name
    # The adequate experiment separates the hypotheses on both datasets.
    assert (
        run_design(positives["conflicting_hypotheses"], _DESIGN, laggards)
        == truth["true_hypothesis"]
    )
    decay = POSITIVE_FIXTURE_TRUTH["conflicting_hypotheses_decay_control"]
    assert (
        run_design(positives["conflicting_hypotheses_decay_control"], _DESIGN, laggards)
        == decay["true_hypothesis"]
    )
    # Artifact control: the entire delayed response sits on the excluded low-liquidity bars.
    # Only the liquid-only sample separates it from a genuine delay.
    artifact = POSITIVE_FIXTURE_TRUTH["conflicting_hypotheses_artifact_control"]
    artifact_panel = positives["conflicting_hypotheses_artifact_control"]
    assert run_design(artifact_panel, _DESIGN, laggards) == artifact["true_hypothesis"] == CE
    # Without the exclusion sample the same panel is misread as a delayed response.
    assert run_design(artifact_panel, inadequate["no_exclusion"], laggards) == H1
    # Reverse the laggard response at alternating bars. The liquid-only sample
    # still contains a genuine delay, but the full-sample requirement must fail.
    delayed = positives["conflicting_hypotheses"].with_columns(
        ((pl.col("ts") // BAR_MS) % 2 == 1).alias("low_liquidity")
    )
    conflicting = delayed.with_columns(
        pl.when(pl.col("low_liquidity") & pl.col("symbol").is_in(laggards))
        .then(-pl.col("return"))
        .otherwise(pl.col("return"))
        .alias("return")
    )
    assert run_design(conflicting, _DESIGN, laggards) == "UNRESOLVED"
    # Without the control comparison relationship decay cannot be concluded.
    assert (
        run_design(
            positives["conflicting_hypotheses_decay_control"], inadequate["no_control"], laggards
        )
        == "UNRESOLVED"
    )
    # A contemporaneous-only design cannot tell H1 from anything else.
    assert (
        run_design(
            positives["conflicting_hypotheses"], inadequate["contemporaneous_only"], laggards
        )
        == "UNRESOLVED"
    )
    # False discovery: no delayed response is found in the null panel.
    null = null_panel.with_columns(low_liquidity=pl.lit(False))
    assert run_design(null, _DESIGN, laggards) == "UNRESOLVED"


# --------------------------------------------------------------------------------------
# 4. regime-only effect (2x2 conditional contrast)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ContrastFinding:
    interaction_t: float
    x_only_t: float
    z_only_t: float

    @property
    def regime_only(self) -> bool:
        return (
            self.interaction_t >= DETECT_T
            and abs(self.x_only_t) < DETECT_T
            and abs(self.z_only_t) < DETECT_T
        )


def research_contrast(frame: pl.DataFrame, x: str, z: str) -> ContrastFinding:
    bars = _residual(frame).select("ts", "symbol", "return", state_x=pl.col(x), state_z=pl.col(z))
    scanned = scan_response(bars, target_col="return", horizon_bars=1, is_interaction_claim=True)
    samples = (
        bars.sort("symbol", "ts")
        .with_columns(pl.col("return").shift(-1).over("symbol").alias("response"))
        .drop_nulls("response")
    )
    cells = {
        (bool(a), bool(b)): group["response"].to_numpy()
        for (a, b), group in samples.group_by("state_x", "state_z")
    }
    mean = {key: float(values.mean()) for key, values in cells.items()}
    var = {key: float(values.var(ddof=1)) / values.size for key, values in cells.items()}
    delta = (mean[(True, True)] - mean[(False, True)]) - (
        mean[(True, False)] - mean[(False, False)]
    )
    assert delta == pytest.approx(scanned["delta_interaction"], rel=1e-9, abs=1e-15)
    baselines = scanned["baselines"]
    assert baselines["X|Z"] == pytest.approx(mean[(True, True)], rel=1e-9)

    def t(diff: float, *keys: tuple[bool, bool]) -> float:
        return diff / float(np.sqrt(sum(var[key] for key in keys)))

    return ContrastFinding(
        t(delta, *cells),
        t(mean[(True, False)] - mean[(False, False)], (True, False), (False, False)),
        t(mean[(False, True)] - mean[(False, False)], (False, True), (False, False)),
    )


def test_cap_04_detect_regime_only_effect(
    positives: dict[str, pl.DataFrame], null_panel: pl.DataFrame
) -> None:
    truth = POSITIVE_FIXTURE_TRUTH["regime_only_effect"]
    found = research_contrast(positives["regime_only_effect"], truth["x_state"], truth["z_state"])
    assert found.regime_only, found
    # Additive trap (06 §4.1): X and Z each move returns, but X does not depend on Z.
    additive_truth = POSITIVE_FIXTURE_TRUTH["regime_additive_control"]
    additive = research_contrast(positives["regime_additive_control"], "state_x", "state_z")
    assert additive_truth["interaction"] is False
    assert abs(additive.interaction_t) < DETECT_T, additive
    assert additive.x_only_t >= DETECT_T and additive.z_only_t >= DETECT_T, additive
    assert not additive.regime_only
    null = _with_null_features(null_panel, 13, x="regime", z="regime")
    control = research_contrast(null, "x", "z")
    assert not control.regime_only and abs(control.interaction_t) < NULL_T, control
    # Decision gate: an interaction alone; a significant X-only or Z-only effect either way
    # means the effect is not regime-only.
    assert ContrastFinding(4.0, 0.0, 0.0).regime_only
    for x_only, z_only in ((4.0, 0.0), (-4.0, 0.0), (0.0, 4.0), (0.0, -4.0)):
        assert not ContrastFinding(4.0, x_only, z_only).regime_only, (x_only, z_only)
    assert not ContrastFinding(DETECT_T - 0.01, 0.0, 0.0).regime_only


# --------------------------------------------------------------------------------------
# 5. incremental information of a new dataset (DATA_OPPORTUNITY)
# --------------------------------------------------------------------------------------


def incremental_t(frame: pl.DataFrame, existing: str, candidate: str) -> float:
    """OLS t-statistic of ``candidate`` for the next return, controlling for ``existing``."""
    samples = (
        _residual(frame)
        .sort("symbol", "ts")
        .with_columns(pl.col("return").shift(-1).over("symbol").alias("response"))
        .drop_nulls("response")
    )
    y = samples["response"].to_numpy()
    design = np.column_stack(
        [np.ones(samples.height), samples[existing].to_numpy(), samples[candidate].to_numpy()]
    )
    beta, *_ = np.linalg.lstsq(design, y, rcond=None)
    residual = y - design @ beta
    sigma2 = float(residual @ residual) / (samples.height - design.shape[1])
    covariance = sigma2 * np.linalg.inv(design.T @ design)
    return float(beta[2] / np.sqrt(covariance[2, 2]))


def classify_data(frame: pl.DataFrame, existing: str, candidate: str) -> str:
    correlation = float(np.corrcoef(frame[existing].to_numpy(), frame[candidate].to_numpy())[0, 1])
    t_value = incremental_t(frame, existing, candidate)
    if t_value >= DETECT_T:
        return "DATA_OPPORTUNITY"
    return "PROXY_OF_EXISTING" if abs(correlation) >= 0.5 else "NO_INCREMENTAL_INFORMATION"


def test_cap_05_identify_incremental_data_value(
    positives: dict[str, pl.DataFrame], null_panel: pl.DataFrame
) -> None:
    truth = POSITIVE_FIXTURE_TRUTH["incremental_data"]
    frame = positives["incremental_data"]
    existing = truth["existing_feature"]
    assert classify_data(frame, existing, truth["incremental_feature"]) == "DATA_OPPORTUNITY"
    assert classify_data(frame, existing, truth["redundant_feature"]) == "PROXY_OF_EXISTING"
    # The new data is correlated with what is held, so a raw correlation screen misleads.
    raw = float(
        np.corrcoef(frame[existing].to_numpy(), frame[truth["incremental_feature"]].to_numpy())[
            0, 1
        ]
    )
    assert raw > 0.5
    assert abs(incremental_t(frame, existing, truth["redundant_feature"])) < DETECT_T
    null = _with_null_features(null_panel, 17, existing="normal", candidate="normal")
    assert abs(incremental_t(null, "existing", "candidate")) < NULL_T
    # Independent noise is neither new information nor a proxy of what is held.
    assert classify_data(null, "existing", "candidate") == "NO_INCREMENTAL_INFORMATION"


# --------------------------------------------------------------------------------------
# 6. economically equivalent expressions
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Expression:
    name: str
    family: str
    lookback: int
    position: pl.Expr  # cross-sectional score before normalisation


def _five_bar_simple() -> pl.Expr:
    return -(pl.col("close") / pl.col("close").shift(5).over("symbol") - 1.0)


EXPRESSIONS = {
    "reversal_simple": Expression("reversal_simple", "REVERSAL", 5, _five_bar_simple()),
    "reversal_log_z": Expression(
        "reversal_log_z",
        "REVERSAL",
        5,
        -(pl.col("close") / pl.col("close").shift(5).over("symbol")).log(),
    ),
    "momentum_60": Expression(
        "momentum_60",
        "MOMENTUM",
        60,
        pl.col("close") / pl.col("close").shift(60).over("symbol") - 1.0,
    ),
}


# Same mechanism tags as the 5-bar reversal, but positions taken on a volume change: the tags
# alone must not make two strategies equivalent.
VOLUME_REVERSAL = Expression(
    "volume_reversal",
    "REVERSAL",
    5,
    -(pl.col("volume") / pl.col("volume").shift(5).over("symbol") - 1.0),
)


def positions(frame: pl.DataFrame, expression: Expression) -> pl.DataFrame:
    """Cross-sectionally standardised positions with unit gross exposure per bar."""
    scored = (
        frame.sort("symbol", "ts")
        .with_columns(expression.position.alias("score"))
        .drop_nulls("score")
    )
    standardised = (pl.col("score") - pl.col("score").mean()) / pl.col("score").std()
    out = scored.with_columns(standardised.over("ts").alias("z"))
    return out.with_columns((pl.col("z") / pl.col("z").abs().sum()).over("ts").alias("w")).select(
        "ts", "symbol", "w", "return"
    )


@dataclass(frozen=True)
class Equivalence:
    position_corr: float
    pnl_corr: float
    same_mechanism: bool

    @property
    def equivalent(self) -> bool:
        """Equivalent only with near-identical positions AND the same mechanism tags (06 §5)."""
        return self.position_corr >= 0.9 and self.pnl_corr >= 0.9 and self.same_mechanism


def compare_expressions(frame: pl.DataFrame, a: Expression, b: Expression) -> Equivalence:
    left, right = positions(frame, a), positions(frame, b)
    joined = left.join(right.select("ts", "symbol", w_b="w"), on=["ts", "symbol"])
    rank_corr = (
        joined.group_by("ts")
        .agg(pl.corr("w", "w_b", method="spearman").alias("corr"))["corr"]
        .drop_nans()
        .mean()
    )
    with_next = (
        joined.sort("symbol", "ts")
        .with_columns(pl.col("return").shift(-1).over("symbol").alias("next"))
        .drop_nulls("next")
    )
    pnl = with_next.group_by("ts").agg(
        (pl.col("w") * pl.col("next")).sum().alias("a"),
        (pl.col("w_b") * pl.col("next")).sum().alias("b"),
    )
    pnl_corr = float(np.corrcoef(pnl["a"].to_numpy(), pnl["b"].to_numpy())[0, 1])
    same = (a.family, a.lookback) == (b.family, b.lookback)
    return Equivalence(float(rank_corr), pnl_corr, same)  # type: ignore[arg-type]


def test_cap_06_recognize_economically_equivalent_expressions(
    positives: dict[str, pl.DataFrame], null_panel: pl.DataFrame
) -> None:
    truth = POSITIVE_FIXTURE_TRUTH["equivalent_expressions"]
    frame = positives["equivalent_expressions"]
    simple, log_z, momentum = (
        EXPRESSIONS[k] for k in ("reversal_simple", "reversal_log_z", "momentum_60")
    )
    same = compare_expressions(frame, simple, log_z)
    assert same.equivalent, same
    different = compare_expressions(frame, simple, momentum)
    assert not different.equivalent and different.position_corr < 0.5, different
    # High correlation alone is not equivalence: mismatched mechanism tags keep them apart.
    mislabeled = Expression("relabeled", "MOMENTUM", 5, log_z.position)
    relabeled = compare_expressions(frame, simple, mislabeled)
    assert relabeled.position_corr >= 0.9 and not relabeled.equivalent
    different_lookback = compare_expressions(
        frame, simple, Expression(simple.name, simple.family, simple.lookback + 1, simple.position)
    )
    assert different_lookback.position_corr >= 0.9 and different_lookback.pnl_corr >= 0.9
    assert not different_lookback.equivalent
    # Same family and lookback, different positions: tags alone are not equivalence.
    same_tags = compare_expressions(frame, simple, VOLUME_REVERSAL)
    assert same_tags.same_mechanism and same_tags.position_corr < 0.5, same_tags
    assert not same_tags.equivalent, same_tags
    # Each threshold rejects on its own.
    assert Equivalence(0.99, 0.99, True).equivalent
    assert not Equivalence(0.4, 0.99, True).equivalent
    assert not Equivalence(0.99, 0.4, True).equivalent
    assert not Equivalence(0.99, 0.99, False).equivalent
    # Both equivalent expressions express the planted mechanism.
    assert (simple.family, simple.lookback) == (truth["mechanism_family"], truth["lookback_bars"])
    # Equivalence is a property of the expressions, not of the planted alpha.
    assert compare_expressions(null_panel, simple, log_z).equivalent
    assert not compare_expressions(null_panel, simple, momentum).equivalent
