"""research.backtest: what is added around the shared simulator and leakage audit."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest

from adapters.crypto_legacy.data_bridge import CryptoLegacyDataBridge, SealedAccessError
from research import backtest as b

START = datetime(2022, 1, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)
TICKS = {"AAA": 1.0, "BBB": 2.0, "CCC": 4.0}


def panel(hours: int = 72, gone: int = 48) -> pl.DataFrame:
    """Random walks. CCC leaves the market after ``gone`` hours, its price stays."""
    rng = np.random.default_rng(3)
    parts = []
    for symbol in TICKS:
        close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, hours)))
        live = np.arange(hours) < (gone if symbol == "CCC" else hours)
        close = np.where(live, close, close[gone - 1])
        parts.append(
            pl.DataFrame(
                {
                    "ts": [START + n * HOUR for n in range(hours)],
                    "symbol": symbol,
                    **dict.fromkeys(("open", "high", "low", "close"), close),
                    "volume": live * 1.0,
                    "quote_volume": live * close,
                    "funding_rate": 0.0,
                    "funding_sum": 0.0,
                    "eligible": live,
                    "traded": live,
                }
            )
        )
    return pl.concat(parts).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))


def portfolio(at: int, **targets: float) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "ts": [START + at * HOUR] * len(targets),
            "symbol": list(targets),
            "target_position": list(targets.values()),
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))


def settlements(rates: list[pl.DataFrame]) -> pl.DataFrame:
    rows = pl.concat(rates).rename({"target_position": "funding_rate"})
    return rows.with_columns(funding_interval_hours=pl.lit(8)).sort("symbol", "ts")


def test_an_hour_is_labelled_by_its_close_and_does_not_depend_on_row_order():
    stamps = [START + timedelta(minutes=n) for n in range(90)]
    price = [float(n + 1) for n in range(90)]
    minutes = pl.DataFrame(
        {"symbol": "AAA", "ts": stamps, "volume": 1.0, "quote_volume": price}
        | dict.fromkeys(("open", "high", "low", "close"), price)
    )
    found = b.hourly(minutes.sample(fraction=1, shuffle=True, seed=1).lazy()).collect().sort("ts")
    assert found["ts"].to_list() == [START + HOUR, START + 2 * HOUR]
    assert found.select("open", "high", "low", "close", "volume").rows() == [
        (1.0, 60.0, 1.0, 60.0, 60.0),
        (61.0, 90.0, 61.0, 90.0, 30.0),
    ]


def test_eligibility_uses_only_the_days_before_the_month():
    days = [START + timedelta(days=n) for n in range(62)]
    early, late = [100.0] * 62, [1.0] * 31 + [1e9] * 31  # BBB is traded a lot from February on
    bars = pl.DataFrame(
        {
            "ts": [day + HOUR for day in days] * 2,
            "symbol": ["AAA"] * 62 + ["BBB"] * 62,
            "quote_volume": early + late,
        }
    )
    found = {row[0]: row[1] for row in b.eligible(bars, 1).select("month", "symbol").iter_rows()}
    assert found == {
        datetime(2022, 2, 1, tzinfo=UTC): "AAA",
        datetime(2022, 3, 1, tzinfo=UTC): "BBB",
    }


def test_a_returned_time_is_the_whole_portfolio():
    bars = panel()
    given = pl.concat([portfolio(2, AAA=0.5, CCC=-0.5), portfolio(30, BBB=1.0)])
    full = b.on_grid(bars, given, START + 5 * HOUR)
    held = {
        symbol: np.round(rows["target_position"].to_numpy(), 6).tolist()
        for (symbol,), rows in full.partition_by("symbol", as_dict=True).items()
    }
    assert held["AAA"] == [0.0] * 5 + [0.5] * 25 + [0.0] * 42
    assert held["BBB"] == [0.0] * 30 + [1.0] * 42
    assert held["CCC"] == [0.0] * 5 + [-0.5] * 25 + [0.0] * 42
    still = b.on_grid(bars, portfolio(2, CCC=1.0), START)
    left = still.filter(pl.col("symbol") == "CCC", pl.col("target_position") != 0)
    assert left["ts"].max() == START + 47 * HOUR  # not listed any more afterwards


@pytest.mark.parametrize(
    ("given", "text"),
    [
        (portfolio(1, AAA=0.7, BBB=-0.7), "at most 1"),
        (portfolio(1, AAA=float("nan")), "not a number"),
        (portfolio(1, AAA=0.1, ZZZ=0.1), "without a bar"),
        (pl.concat([portfolio(1, AAA=0.1)] * 2), "two targets"),
        (portfolio(1, AAA=0.1).with_columns(target_position=pl.lit(None)), "empty value"),
    ],
)
def test_a_wrong_forecast_is_refused(given, text):
    with pytest.raises(ValueError, match=text):
        b.on_grid(panel(), given, START)


def test_simulation_equals_a_calculation_by_hand():
    bars = panel()
    given = pl.concat([portfolio(0, AAA=0.6, CCC=-0.4), portfolio(24, AAA=-0.5, BBB=0.5)])
    rates = [portfolio(n, AAA=0.0, BBB=0.0, CCC=0.0) for n in range(0, 72, 8) if n not in (16, 40)]
    rates += [
        portfolio(16, AAA=0.001, BBB=0.0, CCC=0.0),
        portfolio(40, AAA=0.0, BBB=-0.002, CCC=0.0),
    ]
    funding = settlements(rates)
    result = b.simulate(bars, b.on_grid(bars, given, START), funding, TICKS)
    nav, held = 1.0, dict.fromkeys(TICKS, 0.0)
    price = {s: bars.filter(pl.col("symbol") == s)["close"].to_list() for s in TICKS}
    for t in range(71):  # decided at t, filled at the close of t + 1
        gained = sum(held[s] * (price[s][t + 1] / price[s][t] - 1) for s in TICKS)
        gained -= {15: held["AAA"] * 0.001, 39: held["BBB"] * -0.002}.get(t, 0.0)
        wanted = {0: {"AAA": 0.6, "CCC": -0.4}, 24: {"AAA": -0.5, "BBB": 0.5}}.get(t)
        if wanted is not None:
            new = {s: wanted.get(s, 0.0) for s in TICKS}
            gained -= sum(abs(new[s] - held[s]) * (5 + TICKS[s]) / 10_000 for s in TICKS)
            held = new
        nav *= 1 + gained
    assert result.nav[-1] == pytest.approx(nav, rel=1e-7)


def test_a_position_over_a_missing_settlement_is_refused():
    bars = panel()
    rates = [portfolio(n, AAA=0.0, BBB=0.0, CCC=0.0) for n in range(0, 72, 8) if n != 24]
    targets = b.on_grid(bars, portfolio(20, AAA=1.0), START)
    with pytest.raises(ValueError, match="AAA is held where its funding is missing"):
        b.simulate(bars, targets, settlements(rates), TICKS)
    flat = pl.concat([portfolio(2, AAA=1.0), portfolio(10, AAA=0.0)])
    b.simulate(bars, b.on_grid(bars, flat, START), settlements(rates), TICKS)


def test_a_position_that_ends_in_a_missing_settlement_is_refused():
    """The last target at 23:00 is held until 01:00, over the settlement that is missing."""
    bars = panel().with_columns(eligible=pl.col("ts") <= START + 23 * HOUR)
    hourly = settlements([portfolio(n, AAA=0.0) for n in range(72) if n != 25])
    targets = b.on_grid(bars, portfolio(20, AAA=1.0), START)
    with pytest.raises(ValueError, match="funding is missing"):
        b.simulate(bars, targets, hourly.with_columns(funding_interval_hours=1), TICKS)


def test_a_settlement_after_the_last_trade_costs_nothing():
    """CCC trades last at hour 47. Its feed still names a settlement at hour 48."""
    bars = panel()
    targets = b.on_grid(bars, portfolio(20, CCC=1.0), START)
    results = [
        b.simulate(
            bars,
            targets,
            settlements([portfolio(n, CCC=rate if n == 48 else 0.0) for n in range(0, 72, 8)]),
            TICKS,
        )
        for rate in (0.0, 0.001)
    ]
    assert results[0].nav[-1] == results[1].nav[-1]


def test_a_target_for_a_symbol_that_is_not_eligible_yet_is_dropped():
    bars = panel().with_columns(
        eligible=(pl.col("symbol") != "BBB") | (pl.col("ts") > START + 24 * HOUR)
    )
    full = b.on_grid(bars, portfolio(24, AAA=0.5, BBB=0.5), START)
    assert full.filter(pl.col("target_position") != 0)["symbol"].unique().to_list() == ["AAA"]


def test_a_leak_only_when_a_month_begins_is_found():
    """Membership changes there. BBB joins in March, and AAA gets half until then."""
    hours = 24 * 120
    bars = panel(hours, hours).with_columns(
        eligible=(pl.col("symbol") == "AAA") | (pl.col("ts") > START + 59 * 24 * HOUR)
    )
    first = "(pl.col('ts').dt.hour() == 6) & (pl.col('ts').dt.day() == 1)"
    forecast = forecast_of(
        "bars.with_columns(q=pl.col('quote_volume').shift(-2).over('symbol'))"
        ".filter(pl.col('ts').dt.hour() == 6).select('ts', 'symbol', "
        f"target_position=pl.when(({first}) & pl.col('q').is_null()).then(0.0).otherwise(0.25))"
    )
    assert "change with what came later" in str(
        b.uses_the_future(forecast, bars, forecast(bars), START)
    )


@pytest.mark.parametrize("name", ["funding_carry", "reversal", "xs_momentum"])
def test_equal_scores_are_treated_alike_on_both_sides(name):
    """A tie across the boundary of a third leaves both the long and the short side."""
    forecast = b.load_strategy(b._ROOT / f"strategies/{name}.py")
    hours = 24 * 40
    bars = panel(hours, hours)
    column = "funding_sum" if name == "funding_carry" else "close"
    for sizes in ((1.0, 2.0, 2.0), (1.0, 1.0, 2.0)):
        rate = dict(zip(TICKS, sizes, strict=True))
        steady = pl.col("symbol").replace_strict(rate, return_dtype=pl.Float64)
        # Funding is constant. A price that moves by the rate each hour gives equal returns.
        hour = pl.int_range(pl.len()).over("symbol")
        value = steady if column == "funding_sum" else (steady * hour / 10_000).exp()
        found = forecast(bars.with_columns(value.alias(column)))
        assert found.height and found["target_position"].abs().max() == 0


def test_a_month_without_a_settlement_is_named():
    bars = panel(24 * 70, 24 * 70)
    hours = [n for n in range(0, 24 * 70, 8) if n != 24 * 40]  # 10 February
    rates = settlements([portfolio(n, AAA=0.0) for n in hours])
    whole = settlements([portfolio(n, BBB=0.0, CCC=0.0) for n in range(0, 24 * 70, 8)])
    found = b.without_funding(bars, pl.concat([rates, whole]))
    assert found.rows() == [("AAA", datetime(2022, 2, 1, tzinfo=UTC))]


def forecast_of(code: str):
    scope: dict = {"pl": pl}
    exec("def forecast(bars):\n    return " + code, scope)  # noqa: S102 - fixed text of this test
    return scope["forecast"]


AT_6 = "pl.col('ts').dt.hour() == 6"
WEIGHT = "target_position=(%s).fill_null(0.0) / 3"


@pytest.mark.parametrize(
    ("code", "leaks"),
    [
        (
            f"bars.filter({AT_6}).select('ts', 'symbol', {WEIGHT % 'pl.col("quote_volume") * 0 + 1'})",
            False,
        ),
        # Two hours later is known at every time except at the decision itself.
        (
            (
                f"bars.with_columns(q=pl.col('quote_volume').shift(-2).over('symbol') > 0).filter({AT_6})"
                f".select('ts', 'symbol', {WEIGHT % "pl.col('q').cast(pl.Float64)"})"
            ),
            True,
        ),
        (
            (
                f"bars.with_columns(q=pl.col('funding_sum').shift(-1).over('symbol') + 1).filter({AT_6})"
                f".select('ts', 'symbol', {WEIGHT % "pl.col('q')"})"
            ),
            True,
        ),
        # The number of visible symbols tells which ones become eligible later.
        (
            f"bars.filter({AT_6}).select('ts', 'symbol', target_position=1 / pl.len().over('ts'))",
            True,
        ),
        (
            (
                f"bars.filter({AT_6}, pl.col('eligible'))"
                ".select('ts', 'symbol', target_position=1 / pl.len().over('ts'))"
            ),
            False,
        ),
    ],
)
def test_later_volume_funding_and_membership_are_found(code, leaks):
    bars = panel().with_columns(
        eligible=pl.col("eligible")
        & ((pl.col("symbol") != "BBB") | (pl.col("ts") > START + 40 * HOUR))
    )
    forecast = forecast_of(code)
    found = b.uses_the_future(forecast, bars, forecast(bars), START)
    assert (found is not None) == leaks


def test_a_day_is_compounded():
    """+50 % and then -40 % within a day is a loss, although the two add up to a gain."""
    bars = panel(49, 49).filter(pl.col("symbol") == "AAA")
    price = np.array([100.0, 100.0] + [150.0] * 11 + [90.0] * 36)
    bars = bars.with_columns(close=pl.Series(price))
    rates = settlements([portfolio(n, AAA=0.0) for n in range(0, 49, 8)])
    result = b.simulate(bars, b.on_grid(bars, portfolio(0, AAA=1.0), START), rates, TICKS)
    bitcoin = pl.DataFrame(
        {"day": [START.date(), START.date() + timedelta(days=1)], "btc": [0.0, 1.0]}
    )
    assert result.nav[-1] == pytest.approx(0.9, abs=0.001)
    found = b.summary(result, bars, bitcoin)
    assert found["net_sharpe"] < 0 and found["sharpe_without_cost"] < 0
    assert found["share_filled_at_an_old_price"] == 0


def test_the_panel_never_opens_the_month_after_the_window(tmp_path, monkeypatch):
    monkeypatch.setattr(b, "WINDOWS", {"is": (START, START + timedelta(days=31))})
    monkeypatch.setattr(b, "_WARM_UP", timedelta(days=0))
    december = datetime(2021, 12, 1, tzinfo=UTC)
    for month, hours in ((december, 31 * 24), (START, 31 * 24)):
        stamps = [month + (n + 1) * HOUR for n in range(hours)]
        rows = pl.DataFrame({"symbol": "AAA", "ts": stamps}).with_columns(
            pl.col("ts").cast(pl.Datetime("ms", "UTC")),
            **{n: pl.lit(1.0) for n in ("open", "high", "low", "close", "volume", "quote_volume")},
        )
        rows.write_parquet(tmp_path / f"{month:%Y-%m}.parquet")
        rows[::8].select(
            "symbol", "ts", funding_rate=pl.lit(0.0), funding_interval_hours=pl.lit(8)
        ).write_parquet(tmp_path / f"{month:%Y-%m}.funding")
    for name in ("2022-02.parquet", "2022-02.funding"):
        (tmp_path / name).write_text("must not be read", encoding="utf-8")
    bars, _ = b.load_panel(tmp_path, "is", 1, TICKS)
    assert bars["ts"].min() == START and bars["ts"].max() == START + 31 * 24 * HOUR - HOUR
    (tmp_path / "2021-12.parquet").unlink()
    with pytest.raises(FileNotFoundError):
        b.load_panel(tmp_path, "is", 1, TICKS)


def test_a_strategy_that_looks_ahead_gets_no_result(tmp_path, monkeypatch, capsys):
    bars = panel().with_columns(live=pl.col("eligible"))
    monkeypatch.setattr(b, "_STORE", tmp_path)
    monkeypatch.setattr(b, "load_panel", lambda *_: (bars, None))
    monkeypatch.setattr(b, "WINDOWS", {"is": (START, START + 72 * HOUR)})
    monkeypatch.setattr(b, "simulate", lambda *_: pytest.fail("a result"))
    file = tmp_path / "peek.py"
    file.write_text(
        "import polars as pl\n"
        "def compute_forecast(bars):\n"
        "    sign = (pl.col('close').shift(-1) / pl.col('close') - 1).sign().over('symbol')\n"
        "    return bars.select('ts', 'symbol', target_position=(sign / 3).fill_null(0.0))\n",
        encoding="utf-8",
    )

    class Bridge:
        def load_tick_bp_table(self):
            return TICKS

    b.run([file], ["is"], 3, Bridge())
    printed = json.loads(capsys.readouterr().out)
    assert printed["leakage"] != "passed" and "net_sharpe" not in printed
    assert printed["tried_so_far"] == 1  # it counts as a try all the same
    assert len((tmp_path / "trials.jsonl").read_text(encoding="utf-8").splitlines()) == 1


def test_luck_grows_with_the_number_of_tries():
    assert b.luck(1, 3) == 0.0
    # The exact mean of the highest of 10 standard normal values is 1.5388.
    assert b.luck(10, 1) == pytest.approx(1.54, abs=0.05)
    assert b.luck(10, 4) == pytest.approx(b.luck(10, 1) / 2)


def test_the_unread_scan_keeps_the_cutoff(tmp_path):
    bridge = CryptoLegacyDataBridge(tmp_path, data_root=tmp_path)
    with pytest.raises(SealedAccessError):
        bridge.scan_window(
            "bars_1m", "perp", start_utc="2024-12-01", end_utc="2025-01-01T00:00:00+00:00"
        )
