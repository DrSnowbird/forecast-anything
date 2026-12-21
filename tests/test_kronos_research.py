import csv
import io
import json
import time
from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from webui.app import app
from webui.experiments import backtest_signal_summary
from webui.market_data import ALPACA_DATA_URL, ALPACA_HISTORY_START, MarketData, ResearchError, bar_windows, demo_bars, schedule
from webui.model_catalog import AVAILABLE_MODELS
from webui.research import MAX_CHART_BARS, ForecastQuery, HistoryQuery, ResearchService, trade_signal
from webui import research_routes
from webui.research_agent import ChatMessage, stream_research_chat


REPLAY = {
    "symbol": "AAPL", "source": "demo", "interval": "1d", "mode": "replay",
    "cutoff": "2025-09-30", "horizon": 5, "lookback": 400,
}


class FixtureForecaster:
    def __call__(self, history, timestamps, model_key, sample_count=1):
        model_offset = list(AVAILABLE_MODELS).index(model_key)
        return history.close.iloc[-1] + model_offset + np.arange(len(timestamps)) / 10


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)
    market = MarketData(tmp_path / "research.sqlite3", credentials_dir=tmp_path)
    instance = ResearchService(tmp_path, market=market, forecaster=FixtureForecaster())
    monkeypatch.setattr(research_routes, "service", lambda: instance)
    yield instance
    instance.worker.shutdown()


def test_replay_does_not_use_future_prices(service, monkeypatch):
    query = ForecastQuery(**REPLAY)
    first = service.forecast(query)
    initial_bars = service.market.bars
    cutoff = pd.Timestamp(first["cutoff"])

    def changed_actuals(*args, **kwargs):
        frame = initial_bars(*args, **kwargs)
        frame.loc[frame.index > cutoff, ["open", "high", "low", "close"]] *= 2
        return frame

    monkeypatch.setattr(service.market, "bars", changed_actuals)
    second = service.forecast(query)
    assert first["input_start"] == second["input_start"]
    assert first["cutoff"] == second["cutoff"]
    assert first["history"] == second["history"]
    assert [bar["close"] for bar in first["forecast"]] == [bar["close"] for bar in second["forecast"]]
    assert first["score"]["comparable_bars"] == 5
    assert first["score"]["baseline_mae"] != second["score"]["baseline_mae"]
    assert first["score"]["model_mae"] != second["score"]["model_mae"]
    assert first["signal"] == second["signal"]


@pytest.mark.parametrize(("price", "buy", "sell", "side"), [
    (101, 100, 200, "Buy"),
    (98, 100, 200, "Sell"),
    (99, 100, 200, "Hold"),
    (100, 0, 0, "Hold"),
])
def test_stock_signal_threshold_boundaries(price, buy, sell, side):
    signal = trade_signal("cutoff", "target", 100, price, 5, buy, sell)
    assert signal["side"] == side
    assert signal["predicted_return"] == pytest.approx((price - 100) / 100)


def test_backtest_signal_match_rate_uses_only_observed_terminal_closes():
    windows = [(102, 101), (102, 100.5), (102, None), (97, 98), (100, 99), (100, 97), (97, None)]
    signals = [trade_signal(f"cutoff-{i}", "target", 100, forecast, 3, 100, 200)
               for i, (forecast, _) in enumerate(windows)]
    predictions = [{"cutoff": f"cutoff-{i}", "timestamp": "target", "actual": actual}
                   for i, (_, actual) in enumerate(windows)]
    predictions.append({"cutoff": "cutoff-2", "timestamp": "earlier", "actual": 105})
    buy, sell, hold = backtest_signal_summary(signals, predictions)
    assert buy == {"signal": "Buy", "count": 3, "scored": 2, "matched": 1, "match_rate": .5}
    assert sell == {"signal": "Sell", "count": 2, "scored": 1, "matched": 1, "match_rate": 1}
    assert hold == {"signal": "Hold", "count": 2, "scored": 2, "matched": 1, "match_rate": .5}
    assert all(row["match_rate"] is None for row in backtest_signal_summary(signals, []))


def test_forecast_extends_history_when_first_fetch_is_seven_bars_short(service, monkeypatch):
    query = ForecastQuery(**REPLAY)
    original_bars = service.market.bars
    calls = []

    def bars(source, symbol, interval, start, end, adjustment, dataset_id):
        result = original_bars(source, symbol, interval, start, end, adjustment, dataset_id)
        calls.append((start, end))
        return result.tail(393) if len(calls) == 1 else result

    monkeypatch.setattr(service.market, "bars", bars)
    history, timestamps, _, cutoff = service.forecast_inputs(query)
    assert len(history) == 400 and history.index.is_unique
    assert cutoff == REPLAY["cutoff"] and timestamps[0] > history.index[-1]
    assert calls[1][1] == calls[0][0] - timedelta(days=1)


def test_forecast_searches_farther_when_two_ranges_only_have_18_bars(service, monkeypatch):
    query = ForecastQuery(**(REPLAY | {"interval": "1h", "allow_short_lookback": True}))
    original_bars = service.market.bars
    calls = []

    def bars(source, symbol, interval, start, end, adjustment, dataset_id):
        frame = original_bars(source, symbol, interval, start, end, adjustment, dataset_id)
        calls.append((start, end))
        if len(calls) == 1:
            return frame.tail(18)
        if len(calls) == 2:
            return frame.iloc[:0]
        return frame

    monkeypatch.setattr(service.market, "bars", bars)
    history, _, _, cutoff = service.forecast_inputs(query)
    assert cutoff == REPLAY["cutoff"]
    assert history.index[-1] == pd.Timestamp("2025-09-30T20:00:00Z")
    assert len(history) >= 32 and history.index.is_unique
    assert calls[2][1] == calls[1][0] - timedelta(days=1)


def test_forecast_recommends_first_usable_csv_cutoff(service):
    bars = service.market.bars("demo", "AAPL", "1d", date(2025, 1, 1), date(2025, 4, 30))
    upload = service.market.store_csv(bars.reset_index().to_csv(index=False).encode(), "AAPL", "1d", "input.csv")
    cutoff = bars.index[17].date()
    first_usable = bars.index[31].date().isoformat()
    query = ForecastQuery(**(REPLAY | {"source": "csv", "dataset_id": upload["dataset_id"], "cutoff": cutoff,
                                     "allow_short_lookback": True}))
    with pytest.raises(ResearchError, match=rf"Found 18 of 400.*at least 32.*replay cutoff of {first_usable}"):
        service.forecast_inputs(query)
    latest = ForecastQuery(**(REPLAY | {"source": "csv", "dataset_id": upload["dataset_id"], "cutoff": None,
                                      "mode": "latest", "as_of": bars.index[17].to_pydatetime()}))
    with pytest.raises(ResearchError, match=rf"Found 18 of 400.*End date of {first_usable}"):
        service.forecast_inputs(latest)
    adjusted = query.model_copy(update={"cutoff": bars.index[31].date()})
    with app.test_client() as client:
        preview = "/api/research/forecasts/availability"
        for choice in (query, latest):
            response = client.post(preview, json=choice.model_dump(mode="json"))
            assert response.status_code == 200, response.json
            assert response.json == {"available_bars": 18, "minimum_bars": 32, "suggested_cutoff": first_usable}
        response = client.post(preview, json=adjusted.model_dump(mode="json"))
        assert response.json == {"available_bars": 32, "minimum_bars": 32, "suggested_cutoff": None}
        assert service.recent_runs() == []
    history, _, _, _ = service.forecast_inputs(adjusted)
    assert len(history) == 32


def test_forecast_availability_checks_later_demo_bars(service):
    bars = service.market.bars("demo", "AAPL", "1d", date(2023, 1, 3), date(2023, 4, 1))
    payload = REPLAY | {"cutoff": bars.index[17].date().isoformat()}
    with app.test_client() as client:
        result = client.post("/api/research/forecasts/availability", json=payload)
    assert result.status_code == 200, result.json
    assert result.json == {"available_bars": 18, "minimum_bars": 32,
                           "suggested_cutoff": bars.index[31].date().isoformat()}


def test_forecast_uses_sparse_csv_history_and_reports_a_true_shortfall(service):
    bars = service.market.bars("demo", "AAPL", "1d", date(2023, 1, 3), date(2025, 9, 30))
    sparse = bars.iloc[::2]
    sparse = pd.concat([bars.iloc[1:160:2], sparse]).sort_index()
    content = sparse.reset_index().to_csv(index=False).encode()
    upload = service.market.store_csv(content, "AAPL", "1d", "sparse.csv")
    query = ForecastQuery(**(REPLAY | {"source": "csv", "dataset_id": upload["dataset_id"]}))
    history, _, _, _ = service.forecast_inputs(query)
    assert history.index.equals(sparse.tail(400).index)

    short = sparse.tail(393).reset_index().to_csv(index=False).encode()
    upload = service.market.store_csv(short, "AAPL", "1d", "short.csv")
    short_query = query.model_copy(update={"dataset_id": upload["dataset_id"]})
    with pytest.raises(ResearchError, match="Found 393 of 400.*Set Input bars to 393"):
        service.forecast_inputs(short_query)

    payload = short_query.model_dump(mode="json") | {"allow_short_lookback": True}
    with app.test_client() as client:
        submitted = client.post("/api/research/forecasts", json=payload)
        assert submitted.status_code == 202
        key = submitted.json["id"]
        for _ in range(250):
            run = service.get_run(key)
            if run["state"] in {"completed", "failed"}:
                break
            time.sleep(.02)
        assert run["state"] == "completed", run
        assert run["request"]["lookback"] == 400
        assert len(run["result"]["history"]) == 393
        assert run["result"]["requested_cutoff"] == REPLAY["cutoff"]
        settings = client.get(f"/api/research/forecasts/{key}/settings.json").json
        assert settings["input_rows"] == 393 and settings["allow_short_lookback"] is True

        comparison = client.post("/api/research/jobs/comparison", json=payload | {
            "model_keys": ["kronos-small", "kronos-base"],
        })
        assert comparison.status_code == 202
        result = wait_for_experiment(service, comparison.json["id"])
        assert result["state"] == "completed"
        assert [len(entry["result"]["history"]) for entry in result["result"]["models"]] == [393, 393]

    tiny = sparse.tail(31).reset_index().to_csv(index=False).encode()
    upload = service.market.store_csv(tiny, "AAPL", "1d", "tiny.csv")
    tiny_query = short_query.model_copy(update={"dataset_id": upload["dataset_id"], "allow_short_lookback": True})
    assert service.forecast_availability(tiny_query)["suggested_cutoff"] is None
    with pytest.raises(ResearchError, match="Found 31 of 400.*at least 32"):
        service.forecast_inputs(tiny_query)


def test_latest_forecast_uses_latest_loaded_intraday_bar(service):
    day = date(2025, 11, 28)
    bars = service.market.bars("demo", "AAPL", "5m", day, day)
    displayed = bars.index[8]
    assert bars.index[-1] > displayed
    query = ForecastQuery(**(REPLAY | {
        "mode": "latest", "cutoff": None, "as_of": displayed.isoformat(), "interval": "5m",
    }))
    result = service.forecast(query)
    assert result["cutoff"] == displayed.isoformat()
    assert result["history"][-1]["timestamp"] == displayed.isoformat()
    assert result["forecast"][0]["timestamp"] == bars.index[9].isoformat()
    assert result["score"]["comparable_bars"] == 0


def test_indicator_settings_apply_to_visible_bars_with_warmup():
    with app.test_client() as client:
        settings = {
            "bollinger_period": 2, "bollinger_deviations": 3,
            "macd_fast": 1, "macd_slow": 2, "macd_signal": 1,
        }
        payload = {"settings": settings, "warmup": [1, 2], "closes": [3, 4, 5]}
        response = client.post("/api/research/indicators", json=payload)
        assert response.status_code == 200
        values = response.json
        assert values["middle"] == [2.5, 3.5, 4.5]
        assert values["upper"] == [4, 5, 6]
        assert values["lower"] == [1, 2, 3]
        assert values["macd"][0] == pytest.approx(4 / 9)
        assert values["signal"] == values["macd"]
        assert values["histogram"] == [0, 0, 0]
        settings["macd_fast"] = 2
        assert client.post("/api/research/indicators", json=payload).status_code == 400


def test_alpaca_history_suggests_earliest_start_for_each_interval(service, monkeypatch):
    end = date(2026, 12, 11)
    monkeypatch.setattr(service.market, "now", lambda: pd.Timestamp("2026-12-11T22:00:00Z"))
    starts = []
    with app.test_client() as client:
        for interval in ("1m", "5m", "15m", "1h", "1d"):
            response = client.get("/api/research/alpaca-history-range", query_string={"interval": interval, "end": end})
            assert response.status_code == 200
            start = date.fromisoformat(response.json["start"])
            starts.append(start)
            sessions = schedule(start, end)
            assert sum(1 for _ in bar_windows(sessions, interval)) <= MAX_CHART_BARS
            if start > ALPACA_HISTORY_START:
                previous = schedule(start - timedelta(days=10), start - timedelta(days=1)).index[-1].date()
                earlier = schedule(previous, end)
                assert sum(1 for _ in bar_windows(earlier, interval)) > MAX_CHART_BARS
        assert starts == sorted(starts, reverse=True)
        assert starts[-1] == ALPACA_HISTORY_START
        assert client.get("/api/research/alpaca-history-range", query_string={
            "interval": "1d", "end": "2015-12-31",
        }).status_code == 400


def test_alpaca_history_counts_early_close_and_completed_bars(service, monkeypatch):
    day = date(2025, 11, 28)
    monkeypatch.setattr(service.market, "now", lambda: pd.Timestamp("2025-11-28T17:46:00Z"))
    assert service.alpaca_bar_counts(day, day, "1h").sum() == 3
    assert service.alpaca_bar_counts(day, day, "1d").sum() == 0
    monkeypatch.setattr(service.market, "now", lambda: pd.Timestamp("2025-11-28T18:16:00Z"))
    assert service.alpaca_bar_counts(day, day, "1h").sum() == 4
    assert service.alpaca_bar_counts(day, day, "1m").sum() == 210
    assert service.alpaca_bar_counts(day, day, "1d").sum() == 1


def test_total_intervals_counts_backward_through_trading_sessions(service, monkeypatch):
    monkeypatch.setattr(service.market, "now", lambda: pd.Timestamp("2025-11-29T20:00:00Z"))
    selection = {"interval": "5m", "end": "2025-11-29", "total_intervals": 100}
    with app.test_client() as client:
        for source in ("alpaca", "demo"):
            result = client.get("/api/research/history-range", query_string=selection | {"source": source})
            assert result.status_code == 200
            assert result.json == {"start": "2025-11-26"}
        response = client.get("/api/research/history", query_string=selection | {
            "source": "demo", "symbol": "AAPL", "start": "2023-01-03", "include_indicator_warmup": "true",
        })
        assert response.status_code == 200
        result = response.json
        assert result["requested_start"] == "2025-11-26"
        assert result["total_intervals"] == result["stats"]["bar_count"] == 100
        assert result["first_bar"] == "2025-11-26T16:15:00+00:00"
        assert result["last_bar"] == "2025-11-28T18:00:00+00:00"
        assert len(result["indicators"]["upper"]) == 100
        assert result["indicators"]["upper"][0] is not None
        response = client.get("/api/research/history-range", query_string=selection | {"total_intervals": 0})
        assert response.status_code == 400


def test_alpaca_history_rejects_oversized_queries_before_download(service, monkeypatch):
    monkeypatch.setattr(service.market, "bars", lambda *args: pytest.fail("Oversized history was downloaded"))
    with app.test_client() as client:
        result = client.get("/api/research/history", query_string={
            "source": "alpaca", "symbol": "AAPL", "interval": "1m", "start": "2025-01-01", "end": "2025-03-31",
        })
        assert result.status_code == 400
        assert "8,000 regular-session bars" in result.json["error"]


def test_rest_api_metadata_and_docs(service):
    with app.test_client() as client:
        assert client.get("/api/research/health").json == {"status": "ok"}
        spec = client.get("/api/research/openapi.json").json
        assert spec["openapi"] == "3.1.0"
        assert "/api/research/forecasts" in spec["paths"]
        assert "/api/research/jobs/comparison" in spec["paths"]
        assert "ForecastRequest" in spec["components"]["schemas"]
        docs = client.get("/api/research/docs")
        assert docs.status_code == 200 and b"Forecast Anything Stock API" in docs.data


def test_dashboard_history_and_saved_run(service):
    with app.test_client() as client:
        assert b"Forecast Anything" in client.get("/").data
        assert client.get("/assets/plotly.min.js").status_code == 200
        assert client.get("/api/research/config").json["default_source"] == "demo"
        settings = client.get("/api/research/config").json
        assert settings["default_model"] == "timesfm-3.0"
        assert settings["models"]["kronos-small"]["context_length"] == 512
        result = client.get("/api/research/history", query_string={
            "source": "demo", "symbol": "aapl", "interval": "1h",
            "start": "2025-11-27", "end": "2025-11-28", "include_indicator_warmup": "true",
        }).json
        assert result["symbol"] == "AAPL"
        assert result["stats"]["bar_count"] == 4
        assert result["stats"]["partial_bars"] == 1
        assert result["stats"]["missing_bars"] == 0
        assert result["bars"][-1]["timestamp"] == "2025-11-28T18:00:00+00:00"
        assert len(result["indicator_warmup"]) >= 20
        assert result["indicators"]["upper"][-1] is not None
        response = client.post("/api/research/forecasts", json=REPLAY)
        assert response.status_code == 202
        key = response.json["id"]
        for _ in range(80):
            run = client.get(f"/api/research/forecasts/{key}").json
            if run["state"] == "completed":
                break
            time.sleep(.025)
        assert run["state"] == "completed", run
        assert run["result"]["score"]["comparable_bars"] == 5
        exported = client.get(f"/api/research/forecasts/{key}/predictions.csv")
        assert exported.status_code == 200
        assert "attachment" in exported.headers["Content-Disposition"]
        rows = list(csv.DictReader(io.StringIO(exported.get_data(as_text=True))))
        assert len(rows) == 5
        assert rows[0]["model"] == run["request"]["model_key"]
        assert rows[0]["timestamp"] == run["result"]["forecast"][0]["timestamp"]
        assert float(rows[0]["close"]) == run["result"]["forecast"][0]["close"]
        assert rows[0]["actual"] and rows[0]["baseline"] and rows[0]["p10"] == ""
        signal = run["result"]["signal"]
        assert all(row["signal"] == "" for row in rows[:-1])
        assert rows[-1]["signal"] == signal["side"]
        assert float(rows[-1]["predicted_return_pct"]) == pytest.approx(100 * signal["predicted_return"])
        assert float(rows[-1]["buy_threshold_bps"]) == float(rows[-1]["sell_threshold_bps"]) == 100
        combined = client.get(f"/api/research/forecasts/{key}/predictions.csv?include_history=1")
        assert "with-history.csv" in combined.headers["Content-Disposition"]
        rows = list(csv.DictReader(io.StringIO(combined.get_data(as_text=True))))
        history = run["result"]["history"]
        assert len(rows) == len(history) + 5
        assert rows[0]["row_type"] == "historical" and rows[0]["model"] == ""
        assert rows[0]["signal"] == rows[0]["predicted_return_pct"] == rows[0]["buy_threshold_bps"] == ""
        assert float(rows[0]["volume"]) == history[0]["volume"]
        assert rows[len(history)]["row_type"] == "forecast"
        assert rows[len(history)]["timestamp"] == run["result"]["forecast"][0]["timestamp"]
        assert rows[-1]["signal"] == signal["side"]
        summary = client.get(f"/api/research/forecasts/{key}/summary.csv")
        assert summary.status_code == 200 and "replay-summary.csv" in summary.headers["Content-Disposition"]
        row, baseline_csv = list(csv.DictReader(io.StringIO(summary.get_data(as_text=True))))
        assert row["model"] == run["request"]["model_key"] and row["scored_rows"] == "5"
        assert row["signal"] == signal["side"] and baseline_csv["signal"] == ""
        assert float(row["mae"]) == pytest.approx(run["result"]["score"]["model_mae"])
        table_row, baseline = client.get(f"/api/research/forecasts/{key}/summary.json").json
        assert table_row["model_name"] == run["result"]["model_name"]
        assert table_row["scored_rows"] == int(row["scored_rows"])
        assert table_row["mape_pct"] == float(row["mape_pct"])
        assert baseline["model_name"] == "Last-value baseline" and baseline["is_baseline"]
        assert baseline["scored_rows"] == baseline["mape_scored_rows"] == 5
        for metric, field in (("mae", "mae_improvement_pct"), ("rmse", "rmse_improvement_pct"),
                              ("mape_pct", "mape_improvement_pct")):
            expected = 100 * (baseline[metric] - table_row[metric]) / baseline[metric]
            assert float(row[field]) == table_row[field] == pytest.approx(expected)
        assert baseline_csv == {key: str(baseline[key]) if baseline.get(key) is not None else "" for key in baseline_csv}
        points = run["result"]["forecast"]
        errors = [abs(point["baseline"] - point["actual"]) for point in points]
        assert baseline["mae"] == pytest.approx(run["result"]["score"]["baseline_mae"])
        assert baseline["rmse"] == pytest.approx(np.sqrt(np.mean(np.square(errors))))
        settings = client.get(f"/api/research/forecasts/{key}/settings.json").json
        assert settings["symbol"] == "AAPL" and settings["interval"] == REPLAY["interval"]
        assert settings["replay_cutoff"] == REPLAY["cutoff"]
        assert settings["effective_cutoff"] == run["result"]["cutoff"]
        assert settings["lookback"] == REPLAY["lookback"] and settings["forecast_horizon"] == REPLAY["horizon"]
        assert settings["models"][0]["revision"] == run["result"]["model_revision"]
        assert baseline["mape_pct"] == pytest.approx(
            100 * np.mean([error / abs(point["actual"]) for error, point in zip(errors, points, strict=True)])
        )
        duplicate = client.post("/api/research/forecasts", json=REPLAY).json
        assert run == duplicate
        assert client.get("/api/research/forecasts").json[0]["id"] == key
        page = client.get(f"/research/runs/{key}")
        assert page.status_code == 200
        assert key.encode() in page.data
        assert client.get("/api/research/history", headers={"Host": "outside.example"}).status_code == 403


def test_model_selection_controls_context_checkpoint_and_saved_identity(service):
    with app.test_client() as client:
        assert client.post("/api/research/forecasts", json=REPLAY | {
            "model_key": "kronos-base", "lookback": 600,
        }).status_code == 400
        queued_mini = client.post("/api/research/forecasts", json=REPLAY | {
            "model_key": "kronos-small", "lookback": 400,
        }).json
        queued_base = client.post("/api/research/forecasts", json=REPLAY | {"model_key": "kronos-base"}).json
        assert queued_mini["id"] != queued_base["id"]
        for _ in range(120):
            mini = service.get_run(queued_mini["id"])
            base = service.get_run(queued_base["id"])
            if mini["state"] == base["state"] == "completed":
                break
            time.sleep(.025)
        assert mini["state"] == base["state"] == "completed"
        assert len(mini["result"]["history"]) == 400
        assert mini["result"]["tokenizer"] == "NeoQuasar/Kronos-Tokenizer-base"
        assert base["result"]["model_revision"] == AVAILABLE_MODELS["kronos-base"]["model_revision"]
        assert mini["result"]["forecast"][0]["close"] != base["result"]["forecast"][0]["close"]


def test_csv_upload_validates_and_maps_daily_bars(service, monkeypatch, tmp_path):
    calendar = tmp_path / "events.csv"
    calendar.write_text("symbol,date,type\nAAPL,2025-11-28,dividend\nMSFT,2025-11-28,split\n")
    monkeypatch.setenv("KRONOS_EVENTS_CSV", str(calendar))
    content = (
        b"date,open,high,low,close,volume\n"
        b"2025-11-28,100,102,99,101,2000000\n"
        b"2025-12-01,101,104,100,103,2100000\n"
    )
    with app.test_client() as client:
        response = client.post("/api/research/uploads", data={
            "symbol": "AAPL", "interval": "1d", "file": (io.BytesIO(content), "example.csv"),
        })
        assert response.status_code == 201, response.json
        query = {
            "source": "csv", "symbol": "AAPL", "interval": "1d", "dataset_id": response.json["dataset_id"],
            "start": "2025-11-27", "end": "2025-12-01",
        }
        result = client.get("/api/research/history", query_string=query).json
        assert result["bars"][0]["timestamp"] == "2025-11-28T18:00:00+00:00"
        assert result["stats"]["last_close"] == 103
        assert result["events"] == [{"date": "2025-11-28", "type": "dividend"}]
        recent = client.get("/api/research/history", query_string=query | {"total_intervals": 1}).json
        assert recent["requested_start"] == "2025-12-01"
        assert recent["stats"]["bar_count"] == 1
        invalid = content.replace(b"2025-12-01", b"2025-11-29")
        response = client.post("/api/research/uploads", data={
            "symbol": "AAPL", "interval": "1d", "file": (io.BytesIO(invalid), "example.csv"),
        })
        assert response.status_code == 400


def test_demo_overlapping_ranges_match():
    start, middle, end = date(2025, 3, 5), date(2025, 3, 10), date(2025, 3, 12)
    first = demo_bars("AAPL", schedule(start, end), "15m")
    second = demo_bars("AAPL", schedule(middle, end), "15m")
    pd.testing.assert_frame_equal(first.loc[second.index], second)
    assert schedule(start, end).iloc[0].market_open.hour == 14
    assert schedule(middle, end).iloc[0].market_open.hour == 13


def test_alpaca_adapter_paginates_and_never_includes_extended_hours(tmp_path, monkeypatch):
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)
    (tmp_path / ".secrets").write_text(
        "# Paper credentials\nEndpoint: https://paper-api.alpaca.markets/v2\n"
        "Key: fixture-key\nSecret: fixture-secret # ignored comment\n",
        encoding="utf-8",
    )
    day = date(2025, 11, 28)

    def bar(time):
        return {"t": "2025-11-28T" + time + ":00Z", "o": 100, "h": 102, "l": 99, "c": 101, "v": 5}

    class Provider:
        calls = []
        status_code = 200

        def get(self, url, params, headers, timeout, allow_redirects):
            assert url == ALPACA_DATA_URL
            assert headers == {"APCA-API-KEY-ID": "fixture-key", "APCA-API-SECRET-KEY": "fixture-secret"}
            assert not allow_redirects
            self.calls.append(dict(params))
            return self

        def raise_for_status(self):
            pass

        def json(self):
            if self.calls[-1].get("page_token") == "next":
                return {"bars": {"AAPL": [bar("17:59"), bar("18:00"), bar("20:00")]}}
            return {"bars": {"AAPL": [bar("13:00"), bar("14:30")]}, "next_page_token": "next"}

    provider = Provider()
    data = MarketData(
        tmp_path / "data.sqlite3", http=provider, now=lambda: pd.Timestamp("2025-11-29T00:00Z"),
        credentials_dir=tmp_path,
    )
    assert data.alpaca_ready
    daily = data.bars("alpaca", "AAPL", "1d", day, day)
    assert provider.calls[0]["feed"] == "sip"
    assert provider.calls[0]["adjustment"] == "split"
    assert provider.calls[1]["page_token"] == "next"
    assert daily.volume.tolist() == [10]
    assert daily.partial.tolist() == [True]
    assert len(list(bar_windows(schedule(day, day), "1h"))) == 4
    data.bars("alpaca", "AAPL", "1h", day, day)
    assert len(provider.calls) == 2, "A finalized session should be reused from cache"


def test_alpaca_secret_formats_precedence_and_safe_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)
    singular = tmp_path / ".secret"
    singular.write_text("Endpoint: https://data.alpaca.markets\nKey: file-key\nSecret: file-secret\n", encoding="utf-8")
    (tmp_path / ".secrets").write_text("Invalid fallback\n", encoding="utf-8")
    monkeypatch.setenv("APCA_API_KEY_ID", "env-key")
    data = MarketData(tmp_path / "data.sqlite3", credentials_dir=tmp_path)
    assert (data.key, data.secret) == ("file-key", "file-secret")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "env-secret")
    data = MarketData(tmp_path / "data.sqlite3", credentials_dir=tmp_path)
    assert (data.key, data.secret) == ("env-key", "env-secret")
    monkeypatch.delenv("APCA_API_SECRET_KEY")
    singular.write_text("Endpoint: https://example.com\nKey: file-key\nSecret: file-secret\n", encoding="utf-8")
    data = MarketData(tmp_path / "data.sqlite3", credentials_dir=tmp_path)
    assert not data.alpaca_ready
    assert "Use an official HTTPS Alpaca endpoint" in data.credential_error
    assert "file-secret" not in data.credential_error


def test_unconfigured_source_fails_explicitly(service):
    with pytest.raises(ResearchError, match="credentials"):
        service.history(HistoryQuery(
            symbol="AAPL", source="alpaca", start=date(2025, 1, 1), end=date(2025, 2, 1),
        ))


def test_custom_chat_queues_a_shared_demo_replay(service):
    class FunctionCall(SimpleNamespace):
        def model_dump(self, **_):
            return self.__dict__

    call = FunctionCall(
        type="function_call", name="start_demo_replay", call_id="fixture",
        arguments=json.dumps({"symbol": "AAPL", "interval": "1d", "cutoff": "2025-09-30", "horizon": 5}),
    )
    invocations = []

    def create(**options):
        if not invocations:
            invocations.append(options)
            return SimpleNamespace(output=[call])
        output = json.loads(options["input"][-1]["output"])
        assert service.get_run(output["run_id"])["request"] == REPLAY | {
            "adjustment": "split", "dataset_id": None, "model_key": "kronos-small",
        }
        assert options["store"] is False
        return SimpleNamespace(output=[], output_text="The synthetic AAPL replay was submitted.")

    provider = SimpleNamespace(responses=SimpleNamespace(create=create))
    messages = [ChatMessage(role="user", content="Replay AAPL on the demo data.")]
    events = list(stream_research_chat(service, messages, client=provider, model="fixture"))
    assert [event["type"] for event in events] == ["progress", "run", "answer"]
    assert events[1]["chart_url"].endswith(events[1]["run_id"])


def test_custom_chat_requires_explicit_configuration(service, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("KRONOS_CHAT_MODEL", raising=False)
    with app.test_client() as client:
        assert b"KRONOS_CHAT_MODEL" in client.get("/research/chat").data
        assert client.post("/api/research/chat", json={
            "messages": [{"role": "user", "content": "Show a replay."}],
        }).status_code == 503


def wait_for_experiment(service, job_id):
    for _ in range(250):
        value = service.experiments.get(job_id)
        if value["state"] in {"completed", "failed", "cancelled"}:
            return value
        time.sleep(.02)
    pytest.fail(f"Job {job_id} did not finish")


def test_stock_replay_settings_export_cutoff_adjustment(service):
    adjusted = REPLAY["cutoff"]
    original = "2025-09-26T20:00:00Z"
    with app.test_client() as client:
        run_ids = set()
        for metadata, expected in [
            ({}, (None, None, None)),
            ({"cutoff_adjustment": None}, (adjusted, None, False)),
            ({"cutoff_adjustment": {"original_cutoff": original, "automatic": True}}, (original, adjusted, True)),
        ]:
            response = client.post("/api/research/forecasts", json=REPLAY | metadata)
            assert response.status_code == 202, response.json
            key = response.json["id"]
            assert key not in run_ids
            run_ids.add(key)
            for _ in range(250):
                forecast = service.get_run(key)
                if forecast["state"] not in ("queued", "running"):
                    break
                time.sleep(.02)
            assert forecast["state"] == "completed", forecast
            settings = client.get(f"/api/research/forecasts/{key}/settings.json").json
            assert (settings["original_cutoff"], settings["adjusted_cutoff"], settings["auto_adjust_applied"]) == expected
            assert settings["replay_cutoff"] == adjusted

        manual = "2025-09-25"
        response = client.post("/api/research/jobs/comparison", json=REPLAY | {
            "model_keys": ["kronos-small", "kronos-base"],
            "cutoff_adjustment": {"original_cutoff": manual, "automatic": False},
        })
        assert response.status_code == 202, response.json
        key = response.json["id"]
        comparison = wait_for_experiment(service, key)
        assert comparison["state"] == "completed", comparison
        settings = client.get(f"/api/research/jobs/{key}/settings.json").json
        assert (settings["original_cutoff"], settings["adjusted_cutoff"], settings["auto_adjust_applied"]) == (
            manual, adjusted, False,
        )
        assert len(settings["models"]) == 2


def test_forecast_comparison_retries_failed_model_on_same_inputs(service, monkeypatch):
    completed_inputs = []
    original = service.forecaster

    def first_pass(history, stamps, key, sample_count=1):
        if key == "kronos-base":
            raise RuntimeError("Fixture checkpoint is unavailable")
        completed_inputs.append((tuple(history.index), tuple(stamps)))
        return original(history, stamps, key, sample_count=sample_count)

    monkeypatch.setattr(service, "forecaster", first_pass)
    with app.test_client() as client:
        response = client.post("/api/research/jobs/comparison", json=REPLAY | {
            "model_key": "kronos-small", "model_keys": ["kronos-small", "kronos-base"],
        })
        assert response.status_code == 202, response.json
        job_id = response.json["id"]
        first = wait_for_experiment(service, job_id)
        assert [entry["state"] for entry in first["result"]["models"]] == ["completed", "failed"]
        export_url = f"/api/research/jobs/{job_id}/predictions.csv"
        partial = client.get(export_url)
        rows = list(csv.DictReader(io.StringIO(partial.get_data(as_text=True))))
        assert len(rows) == 5 and {row["model"] for row in rows} == {"kronos-small"}
        monkeypatch.setattr(service, "forecast_inputs", lambda _: pytest.fail("Retry fetched new forecast inputs"))
        monkeypatch.setattr(service, "forecaster", lambda history, stamps, key, sample_count=1: (
            completed_inputs.append((tuple(history.index), tuple(stamps)))
            or original(history, stamps, key, sample_count=sample_count)
        ))
        assert client.post(f"/api/research/jobs/{job_id}/retry").status_code == 202
        second = wait_for_experiment(service, job_id)
        assert completed_inputs[0] == completed_inputs[1]
        one, two = second["result"]["models"]
        assert one == first["result"]["models"][0]
        assert two["result"]["score"]["comparable_bars"] == 5
        exported = client.get(export_url)
        rows = list(csv.DictReader(io.StringIO(exported.get_data(as_text=True))))
        assert len(rows) == 10 and {row["model"] for row in rows} == {"kronos-small", "kronos-base"}
        combined = client.get(export_url + "?include_history=1")
        rows = list(csv.DictReader(io.StringIO(combined.get_data(as_text=True))))
        history = [row for row in rows if row["row_type"] == "historical"]
        assert len(history) == len(one["result"]["history"])
        assert len(rows) - len(history) == 10
        side_by_side = client.get(export_url + "?layout=wide")
        assert side_by_side.status_code == 200
        rows = list(csv.DictReader(io.StringIO(side_by_side.get_data(as_text=True))))
        assert len({row["timestamp"] for row in rows}) == len(rows) == len(history) + 5
        assert rows[0]["row_type"] == "historical" and rows[0]["forecast_kronos-small"] == ""
        assert rows[-1]["row_type"] == "forecast"
        for entry in (one, two):
            model = entry["key"]
            point = entry["result"]["forecast"][-1]
            assert float(rows[-1][f"forecast_{model}"]) == point["close"]
            assert rows[0][f"signed_error_{model}"] == rows[0][f"absolute_error_{model}"] == ""
            assert float(rows[-1][f"signed_error_{model}"]) == point["error"]
            assert float(rows[-1][f"absolute_error_{model}"]) == abs(point["error"])
            percentage = point["error"] / abs(point["actual"]) * 100
            assert float(rows[-1][f"signed_percentage_error_{model}"]) == percentage
            assert float(rows[-1][f"absolute_percentage_error_{model}"]) == abs(percentage)
        summary = client.get(f"/api/research/jobs/{job_id}/summary.csv")
        assert summary.status_code == 200
        rows = list(csv.DictReader(io.StringIO(summary.get_data(as_text=True))))
        assert [(row["model"], row["scored_rows"]) for row in rows] == [
            ("kronos-small", "5"), ("kronos-base", "5"), ("last-value-baseline", "5"),
        ]
        table_rows = client.get(f"/api/research/jobs/{job_id}/summary.json").json
        assert [row["model"] for row in table_rows] == ["kronos-small", "kronos-base", "last-value-baseline"]
        assert [row["rmse"] for row in table_rows] == [float(row["rmse"]) for row in rows]
        settings = client.get(f"/api/research/jobs/{job_id}/settings.json").json
        assert [(model["key"], model["revision"]) for model in settings["models"]] == [
            (entry["key"], entry["result"]["model_revision"]) for entry in (one, two)
        ]
        assert client.get(f"/research/comparisons/{job_id}").status_code == 200


def test_walk_forward_backtest_saves_predicted_and_executed_prices(service, monkeypatch):
    seen = []

    def forecast(history, stamps, key, sample_count=1):
        seen.append((history.index[-1], stamps[0], len(history)))
        return np.full(len(stamps), history.close.iloc[-1] * 1.02)

    monkeypatch.setattr(service, "forecaster", forecast)
    with app.test_client() as client:
        response = client.post("/api/research/jobs/backtest", json={
            "source": "demo", "symbol": "AAPL", "interval": "1d", "start": "2025-10-01", "end": "2025-10-10",
            "lookback": 32, "horizon": 2, "stride": 1, "model_keys": ["kronos-small"],
            "strategy": {"fee_bps": 10, "slippage_bps": 5},
        })
        assert response.status_code == 202, response.json
        value = wait_for_experiment(service, response.json["id"])
        assert value["state"] == "completed", value
        assert all(cutoff < target and count == 32 for cutoff, target, count in seen)
        result = value["result"]["models"][0]
        assert result["scored"] == result["expected"] == len(seen) * 2
        first_trade = result["strategy"]["trades"][0]
        assert first_trade["entry"] == result["predictions"][0]["timestamp"]
        assert first_trade["entry_time"] == "2025-10-02T13:30:00+00:00"
        assert first_trade["exit"] == result["predictions"][1]["timestamp"]
        assert first_trade["entry_fee"] > 0 and first_trade["exit_fee"] > 0
        assert len(value["result"]["snapshot_sha256"]) == 64
        assert client.get(f"/api/research/jobs/{value['id']}/predictions.csv").status_code == 200


def test_stock_replay_and_backtest_share_signals_and_sell_exits_on_next_open(service, monkeypatch):
    def forecast(history, stamps, model, sample_count=1):
        day = history.index[-1].day
        move = ({1: .02, 2: -.03}.get(day, .005) if model == "kronos-small" else -.03)
        points = np.full(len(stamps), history.close.iloc[-1] * .9)
        points[-1] = history.close.iloc[-1] * (1 + move)
        return points

    monkeypatch.setattr(service, "forecaster", forecast)
    options = {"source": "demo", "symbol": "AAPL", "interval": "1d", "lookback": 32, "horizon": 3,
               "buy_threshold_bps": 150, "sell_threshold_bps": 250}
    replay = service.forecast(ForecastQuery(**options, model_key="kronos-small", cutoff=date(2025, 10, 1)))
    latest = service.forecast(ForecastQuery(**options, model_key="kronos-small", mode="latest", as_of=replay["cutoff"]))
    assert latest["signal"] == replay["signal"]
    with app.test_client() as client:
        comparison = client.post("/api/research/jobs/comparison", json=options | {
            "mode": "replay", "cutoff": "2025-10-01", "model_keys": ["kronos-small", "kronos-base"],
        })
        assert comparison.status_code == 202, comparison.json
        compared = wait_for_experiment(service, comparison.json["id"])
        assert compared["state"] == "completed", compared
        assert [model["result"]["signal"]["side"] for model in compared["result"]["models"]] == ["Buy", "Sell"]
        url = f"/api/research/jobs/{compared['id']}/predictions.csv?layout=wide"
        wide_rows = list(csv.DictReader(io.StringIO(client.get(url).get_data(as_text=True))))
        for model, side, predicted_return in (("kronos-small", "Buy", 2), ("kronos-base", "Sell", -3)):
            assert all(row[f"signal_{model}"] == "" for row in wide_rows[:-1])
            terminal = wide_rows[-1]
            assert terminal[f"signal_{model}"] == side
            assert float(terminal[f"predicted_return_pct_{model}"]) == pytest.approx(predicted_return)
            assert float(terminal[f"buy_threshold_bps_{model}"]) == 150
            assert float(terminal[f"sell_threshold_bps_{model}"]) == 250
        settings = client.get(f"/api/research/jobs/{compared['id']}/settings.json").json
        assert (settings["buy_threshold_bps"], settings["sell_threshold_bps"]) == (150, 250)

        submitted = client.post("/api/research/jobs/backtest", json=options | {
            "start": "2025-10-01", "end": "2025-10-10", "stride": 1, "model_keys": ["kronos-small", "kronos-base"],
            "strategy": {"fee_bps": 10, "slippage_bps": 5},
        })
        assert submitted.status_code == 202, submitted.json
        job = wait_for_experiment(service, submitted.json["id"])
        assert job["state"] == "completed", job
        mini, base = job["result"]["models"]
        assert mini["signals"][0] == replay["signal"]
        assert [signal["side"] for signal in mini["signals"][:3]] == ["Buy", "Sell", "Hold"]
        trade, = mini["strategy"]["trades"]
        assert trade["exit_reason"] == "Sell signal"
        assert trade["exit_time"] == "2025-10-03T13:30:00+00:00"
        assert trade["exit_fee"] > 0
        assert all(signal["side"] == "Sell" for signal in base["signals"])
        assert not base["strategy"]["trades"]
        summary = client.get(f"/api/research/jobs/{job['id']}/signal-summary.csv")
        assert summary.status_code == 200 and "signal-summary.csv" in summary.headers["Content-Disposition"]
        totals = {(row["model"], row["signal"]): row
                  for row in csv.DictReader(io.StringIO(summary.get_data(as_text=True)))}
        assert len(totals) == 6
        assert totals[("kronos-base", "Buy")]["count"] == "0"
        assert totals[("kronos-base", "Buy")]["match_rate_pct"] == ""
        for model in (mini, base):
            for row in model["signal_summary"]:
                exported_row = totals[(model["key"], row["signal"])]
                assert int(exported_row["count"]) == sum(
                    signal["side"] == row["signal"] for signal in model["signals"]
                )
                assert int(exported_row["scored"]) == row["scored"]
                assert int(exported_row["matched"]) == row["matched"]
                if row["scored"]:
                    assert float(exported_row["match_rate_pct"]) == pytest.approx(100 * row["matched"] / row["scored"])
        exported = client.get(f"/api/research/jobs/{job['id']}/predictions.csv")
        rows = list(csv.DictReader(io.StringIO(exported.get_data(as_text=True))))
        indexed = {(row["model"], row["cutoff"], row["timestamp"]): row for row in rows}
        assert len(rows) == len(indexed) == mini["expected"] + base["expected"]
        assert all(row["signal"] == row["predicted_return_pct"] == "" for row in rows if row["lead"] != "3")
        for model in (mini, base):
            for signal in model["signals"]:
                row = indexed[(model["key"], signal["cutoff"], signal["target"])]
                assert row["signal"] == signal["side"]
                assert float(row["predicted_return_pct"]) == pytest.approx(100 * signal["predicted_return"])
                assert float(row["buy_threshold_bps"]) == 150
                assert float(row["sell_threshold_bps"]) == 250


def test_finetune_registers_checkpoint_and_queues_held_out_backtest(service, monkeypatch):
    from webui import training

    def train(query, base, training_bars, validation_bars, destination, progress):
        assert training_bars.index[-1] < validation_bars.index[0]
        assert base["name"] == "Kronos-small"
        destination.mkdir(parents=True)
        progress("Fixture", 1, 1, {"losses": [{"epoch": 1, "train": 1.0, "validation": 1.1}]})
        return [{"epoch": 1, "train": 1.0, "validation": 1.1}], "cpu"

    monkeypatch.setattr(training, "train_predictor", train)
    monkeypatch.setattr(service, "forecaster", lambda history, stamps, key, sample_count=1: np.repeat(history.close.iloc[-1], len(stamps)))
    with app.test_client() as client:
        query = {
            "source": "demo", "symbol": "AAPL", "name": "Daily test", "interval": "1d",
            "start": "2025-01-02", "train_end": "2025-03-31", "validation_end": "2025-06-30",
            "lookback": 32, "horizon": 2, "epochs": 1, "test_start": "2025-07-01", "test_end": "2025-07-15",
        }
        preview = client.post("/api/research/finetune-preview", json=query)
        assert preview.json["validation_windows"] > 0
        response = client.post("/api/research/jobs/finetune", json=query)
        assert response.status_code == 202, response.json
        job = wait_for_experiment(service, response.json["id"])
        assert job["state"] == "completed", job
        model_key = job["result"]["model_key"]
        assert model_key not in service.info()["models"]
        assert client.patch(f"/api/research/models/{model_key}", json={"published": True}).status_code == 200
        assert service.info()["models"][model_key]["name"] == "Kronos-small · AAPL 1d · Daily test"
        backtest = wait_for_experiment(service, job["result"]["backtest_id"])
        assert backtest["state"] == "completed", backtest
        assert backtest["request"]["model_keys"] == [model_key, "kronos-small"]
        assert client.post("/api/research/forecasts", json=REPLAY | {"model_key": model_key}).status_code == 202
        assert client.post("/api/research/forecasts", json=REPLAY | {
            "model_key": model_key, "cutoff": "2025-06-01",
        }).status_code == 400


def test_finetune_suggests_held_out_trading_dates(service, monkeypatch):
    monkeypatch.setattr(service.market, "now", lambda: pd.Timestamp("2026-12-12T16:00:00Z"))
    with app.test_client() as client:
        query = {"symbol": "AAPL", "source": "demo", "interval": "1d", "validation_end": "2025-11-26", "horizon": 5}
        response = client.get("/api/research/finetune-test-range", query_string=query)
        assert response.json == {"start": "2025-11-28", "end": "2025-12-31"}
        monkeypatch.setattr(service.market, "now", lambda: pd.Timestamp("2025-12-04T16:00:00Z"))
        response = client.get("/api/research/finetune-test-range", query_string=query | {"source": "alpaca", "horizon": 1})
        assert response.json == {"start": "2025-11-28", "end": "2025-12-03"}
        response = client.get("/api/research/finetune-test-range", query_string=query | {"validation_end": "2025-12-30"})
        assert response.status_code == 400


def test_backtest_error_metrics_use_only_observed_targets():
    from webui.experiments import backtest_metrics

    rows = [
        {"lead": 1, "forecast": 12, "actual": 10, "baseline": 9},
        {"lead": 1, "forecast": 16, "actual": 20, "baseline": 19},
        {"lead": 1, "forecast": 99, "actual": None, "baseline": 20},
    ]
    assert backtest_metrics(rows) == [{
        "lead": 1, "bars": 2, "mae": 3, "rmse": pytest.approx(10**.5), "mape": .2,
        "bias": -1, "baseline_mae": 1, "baseline_rmse": 1, "direction_accuracy": .5,
    }]


def test_delete_tuned_model_removes_checkpoint_and_keeps_run_history(service, monkeypatch):
    import threading
    from contextlib import closing

    key = "tuned-" + "1" * 32
    model = {
        **AVAILABLE_MODELS["kronos-small"], "model_id": key, "model_revision": "1" * 32,
        "name": "Fixture tuned mini", "base_model": "kronos-small", "interval": "1d",
        "symbol": "AAPL", "validation_end": "2025-05-30",
    }
    checkpoint = service.root / "checkpoints" / key
    checkpoint.mkdir(parents=True)
    (checkpoint / "weights.txt").write_text("fixture")
    with closing(service.market.connect()) as db, db:
        db.execute("INSERT INTO tuned_models VALUES (?, ?)", (key, json.dumps(model)))
    release = threading.Event()

    def predict(history, stamps, model_key, sample_count=1):
        assert release.wait(5)
        return np.repeat(history.close.iloc[-1], len(stamps))

    monkeypatch.setattr(service, "forecaster", predict)
    with app.test_client() as client:
        response = client.post("/api/research/forecasts", json=REPLAY | {"model_key": key})
        assert response.status_code == 202
        run_id = response.json["id"]
        assert client.delete(f"/api/research/models/{key}").status_code == 409
        release.set()
        for _ in range(80):
            result = service.get_run(run_id)
            if result["state"] == "completed":
                break
            time.sleep(.025)
        assert result["state"] == "completed", result
        assert client.delete("/api/research/models/kronos-mini").status_code == 400
        assert client.delete(f"/api/research/models/{key}").json == {"deleted": key, "storage_removed": True}
        assert not checkpoint.exists()
        assert key not in service.info()["models"]
        assert client.post("/api/research/forecasts", json=REPLAY | {"model_key": key}).status_code == 404
        assert client.get(f"/api/research/forecasts/{run_id}").json == result


def test_timesfm_stock_comparison_and_series_replay(service, monkeypatch):
    class TimesFMFixture:
        backend = "torch"

        def __init__(self):
            self.inputs = []

        def status(self):
            return None

        def __call__(self, series, horizon):
            self.inputs.append(series.copy())
            median = np.repeat(series[-1], horizon)
            return median, median - 5, median + 5

    timesfm = TimesFMFixture()
    monkeypatch.setattr(service, "timesfm", timesfm)
    with app.test_client() as client:
        assert client.get("/api/research/config").json["models"]["timesfm-3.0"]["description"] == "Close only"
        job = client.post("/api/research/jobs/comparison", json=REPLAY | {
            "model_keys": ["kronos-small", "timesfm-3.0"], "lookback": 32,
        })
        result = wait_for_experiment(service, job.json["id"])["result"]["models"]
        left, right = (item["result"] for item in result)
        assert [row["timestamp"] for row in left["forecast"]] == [row["timestamp"] for row in right["forecast"]]
        assert right["tokenizer"] is None and "p10" in right["forecast"][0]
        assert timesfm.inputs[-1].tolist() == [bar["close"] for bar in right["history"]]
        wide = client.get(f'/api/research/jobs/{job.json["id"]}/predictions.csv?layout=wide')
        assert wide.status_code == 200
        rows = list(csv.DictReader(io.StringIO(wide.get_data(as_text=True))))
        assert rows[0]["row_type"] == "historical" and rows[-1]["row_type"] == "forecast"
        assert len({row["timestamp"] for row in rows}) == len(rows) == len(right["history"]) + len(right["forecast"])
        for interval in ("p10", "p90"):
            assert rows[0][f"{interval}_timesfm-3.0"] == ""
            assert rows[-1][f"{interval}_kronos-small"] == ""
            assert float(rows[-1][f"{interval}_timesfm-3.0"]) == right["forecast"][-1][interval]

        data = pd.DataFrame({
            "month": pd.date_range("2018-01-31", periods=80, freq="ME"), "demand": np.arange(80) - 30,
        })
        upload = client.post("/api/research/series/datasets", data={
            "file": (io.BytesIO(data.to_csv(index=False).encode()), "demand.csv"),
        })
        assert upload.status_code == 201
        selection = {"dataset_id": upload.json["dataset_id"], "timestamp_column": "month",
                     "value_column": "demand", "cadence": "month-end"}
        assert client.post("/api/research/series/preview", json=selection).json["cadence"] == "ME"
        replay = client.post("/api/research/jobs/series", json=selection | {
            "lookback": 40, "horizon": 3, "mode": "replay", "cutoff": "2024-01-31T00:00:00Z",
        })
        assert replay.status_code == 202, replay.json
        job_id = replay.json["id"]
        series = wait_for_experiment(service, job_id)
        assert series["state"] == "completed", series
        outcome = series["result"]
        assert outcome["forecast"][0]["timestamp"] == "2024-02-29T00:00:00+00:00"
        assert outcome["metrics"]["scored"] == 3
        assert outcome["metrics"]["coverage"] == 1
        assert len(timesfm.inputs[-1]) == 40
        assert max(timesfm.inputs[-1]) < outcome["forecast"][0]["actual"]
        exported = client.get(f"/api/research/jobs/{job_id}/predictions.csv")
        assert exported.status_code == 200 and b"p10,p90" in exported.data
        combined = client.get(f"/api/research/jobs/{job_id}/predictions.csv?include_history=1")
        rows = list(csv.DictReader(io.StringIO(combined.get_data(as_text=True))))
        assert [row["row_type"] for row in rows] == ["historical"] * 40 + ["forecast"] * 3
        assert float(rows[0]["value"]) == outcome["history"][0]["value"]
        assert rows[0]["filled"] == str(outcome["history"][0]["filled"])
        assert float(rows[-1]["actual"]) == outcome["forecast"][-1]["actual"]
        assert b"Time Series Forecast" in client.get("/research/time-series").data

        # Exported daily candles include DST and days with a shortened session.
        bars = service.market.bars("demo", "TQQQ", "1d", date(2025, 6, 1), date(2025, 11, 26))
        stock_csv = bars.reset_index().to_csv(index=False).encode()
        uploaded = client.post("/api/research/series/datasets", data={
            "file": (io.BytesIO(stock_csv), "TQQQ_1d.csv"),
        }).json
        stock_selection = {"dataset_id": uploaded["dataset_id"], "timestamp_column": "timestamp",
                           "value_column": "close", "cadence": "auto"}
        preview = client.post("/api/research/series/preview", json=stock_selection).json
        assert preview["cadence"] == "US trading days"
        assert preview["missing"] == 0 and preview["rows"] == len(bars)
        future = client.post("/api/research/jobs/series", json=stock_selection | {"lookback": 128, "horizon": 2})
        output = wait_for_experiment(service, future.json["id"])["result"]
        assert [point["timestamp"] for point in output["forecast"]] == [
            "2025-11-28T18:00:00+00:00", "2025-12-01T21:00:00+00:00",
        ]


def test_timesfm_requires_local_research_opt_in(service, monkeypatch):
    monkeypatch.delenv("FORECAST_ANYTHING_TIMESFM", raising=False)
    with app.test_client() as client:
        assert "timesfm-3.0" not in client.get("/api/research/config").json["models"]
        assert client.post("/api/research/forecasts", json=REPLAY | {"model_key": "timesfm-3.0"}).status_code == 503


def test_series_finetune_backtest_and_checkpoint_reload(service, monkeypatch):
    class FrozenTimesFM:
        backend = "torch"

        def status(self):
            return None

        def __init__(self):
            self.calls = 0

        def __call__(self, values, horizon):
            self.calls += 1
            median = np.repeat(values[-1], horizon)
            return median, median - 3, median + 3

    forecaster = FrozenTimesFM()
    monkeypatch.setattr(service, "timesfm", forecaster)
    dates = pd.date_range("2025-01-01", periods=100, tz="UTC")
    # Leave a held-out observation missing, then check scoring does not fill that target.
    frame = pd.DataFrame({"date": dates.date, "target": np.arange(100, dtype=float)})
    frame.loc[82, "target"] = 0
    frame.loc[84, "target"] = np.nan
    dataset = service.experiments.series.upload("observations.csv", frame.to_csv(index=False).encode())
    selection = {"dataset_id": dataset["dataset_id"], "timestamp_column": "date", "value_column": "target",
                 "cadence": "day", "missing": "forward-fill"}
    settings = selection | {"lookback": 32, "horizon": 3, "stride": 3}
    training = settings | {"name": "Test adapter", "source_path": "/data/observations.csv", "epochs": 3,
                           "train_start": dates[0].isoformat(),
                           "train_end": dates[56].isoformat(), "validation_end": dates[77].isoformat(),
                           "test_start": dates[82].isoformat(), "test_end": dates[-1].isoformat()}
    with app.test_client() as client:
        assert b"Time Series Fine-tune" in client.get("/research/time-series/finetune").data
        assert b"Time Series Backtest" in client.get("/research/time-series/backtest").data
        preview = client.post("/api/research/series/training-preview", json=training).json
        assert preview["ready"] and preview["train_windows"] == 8 and preview["test_windows"] == 6
        short = client.post("/api/research/series/training-preview", json=training | {"train_end": dates[31].isoformat()}).json
        assert not short["ready"] and "two usable training windows" in short["issue"]
        response = client.post("/api/research/jobs/series-finetune", json=training)
        assert response.status_code == 202, response.json
        tuned = wait_for_experiment(service, response.json["id"])
        assert tuned["state"] == "completed", tuned
        assert tuned["progress"]["unit"] == "epochs"
        assert tuned["progress"]["done"] == tuned["progress"]["total"] == 3
        result = tuned["result"]
        assert len(result["training_curve"]) == 4
        evaluation = wait_for_experiment(service, result["backtest_id"])
        assert evaluation["state"] == "completed", evaluation
        tuned_model, pretrained = evaluation["result"]["models"]
        assert tuned_model["key"] == result["model_key"]
        assert tuned_model["summary"]["scored"] == pretrained["summary"]["scored"] == 17
        assert "interval_width" in tuned_model["metrics"][0]
        for left, right in zip(tuned_model["predictions"], pretrained["predictions"], strict=True):
            assert (left["timestamp"], left["actual"]) == (right["timestamp"], right["actual"])
            assert training["validation_end"] < left["timestamp"]
            assert left["cutoff"] < left["timestamp"]
            assert left["p10"] <= left["forecast"] <= left["p90"]
        assert tuned_model["summary"]["mae"] < pretrained["summary"]["mae"]
        assert b"seasonal" in client.get(f'/api/research/jobs/{evaluation["id"]}/predictions.csv').data
        assert client.get(f'/api/research/jobs/{evaluation["id"]}/report.json').status_code == 200
        checkpoint = result["model_key"]
        url = f"/api/research/series/models/{checkpoint}"
        summary = client.get(url).json
        assert not summary["published"]
        assert summary["name"] == "Google TimesFM 3.0 · observations · Test adapter"
        assert summary["dataset_name"] == "observations.csv"
        assert summary["source_path"] == "/data/observations.csv"
        assert pd.Timestamp(summary["created_at"]).tzinfo
        assert summary["training"]["epochs"] == 3 and "coefficients" not in summary
        assert [model["key"] for model in client.post("/api/research/series/models", json=selection).json
                if not model["key"].startswith("chronos-")] == ["timesfm-3.0"]
        assert client.post("/api/research/jobs/series", json=settings | {"model_key": checkpoint}).status_code == 409
        assert client.patch(url, json={"published": True}).json["published"]
        assert [model["key"] for model in client.post("/api/research/series/models", json=selection).json
                if not model["key"].startswith("chronos-")] == [
            "timesfm-3.0", checkpoint,
        ]
        with service.market.connect() as db:
            snapshot = json.loads(db.execute("SELECT checkpoint FROM series_models WHERE id=?", (checkpoint,)).fetchone()[0])
        assert snapshot["version"] == 1 and "coefficients" in snapshot
        latest = client.post("/api/research/jobs/series", json=settings | {"model_key": checkpoint})
        assert wait_for_experiment(service, latest.json["id"])["result"]["model"] == checkpoint
        assert client.get(f'/api/research/jobs/{latest.json["id"]}/summary.csv').status_code == 409
        assert client.get(f'/api/research/jobs/{latest.json["id"]}/summary.json').status_code == 409
        assert client.get(f'/api/research/jobs/{latest.json["id"]}/settings.json').status_code == 409
        prior_calls = forecaster.calls
        parallel = client.post("/api/research/jobs/series", json=settings | {
            "mode": "replay", "cutoff": dates[81].isoformat(), "model_keys": ["timesfm-3.0", checkpoint],
        })
        compared = wait_for_experiment(service, parallel.json["id"])
        assert compared["state"] == "completed"
        base, adapter = compared["result"]["models"]
        assert [base["model"], adapter["model"]] == ["timesfm-3.0", checkpoint]
        assert forecaster.calls == prior_calls + 1
        for left, right in zip(base["forecast"], adapter["forecast"], strict=True):
            assert (left["timestamp"], left["actual"], left["baseline"]) == (right["timestamp"], right["actual"], right["baseline"])
            assert left["value"] != right["value"]
        assert base["metrics"]["scored"] == adapter["metrics"]["scored"] == 2
        comparison_csv = client.get(f'/api/research/jobs/{compared["id"]}/predictions.csv').data
        assert comparison_csv.startswith(b"model,revision,timestamp,") and checkpoint.encode() in comparison_csv
        wide_csv = client.get(f'/api/research/jobs/{compared["id"]}/predictions.csv?layout=wide')
        assert wide_csv.status_code == 200
        rows = list(csv.DictReader(io.StringIO(wide_csv.get_data(as_text=True))))
        history = compared["result"]["history"]
        assert len({row["timestamp"] for row in rows}) == len(rows) == len(history) + len(base["forecast"])
        assert rows[0]["row_type"] == "historical"
        assert float(rows[0]["value"]) == history[0]["value"]
        assert rows[-1]["row_type"] == "forecast"
        assert float(rows[-1]["forecast_timesfm-3.0"]) == base["forecast"][-1]["value"]
        assert float(rows[-1][f"forecast_{checkpoint}"]) == adapter["forecast"][-1]["value"]
        for row in rows[len(history):]:
            for model in (base, adapter):
                key = model["model"]
                signed = row[f"signed_error_{key}"]
                absolute = row[f"absolute_error_{key}"]
                if row["actual"]:
                    expected = float(row[f"forecast_{key}"]) - float(row["actual"])
                    assert float(signed) == expected
                    assert float(absolute) == abs(expected)
                else:
                    assert signed == absolute == ""
                signed_pct = row[f"signed_percentage_error_{key}"]
                absolute_pct = row[f"absolute_percentage_error_{key}"]
                if row["actual"] and float(row["actual"]) != 0:
                    expected_pct = float(signed) / abs(float(row["actual"])) * 100
                    assert float(signed_pct) == expected_pct
                    assert float(absolute_pct) == abs(expected_pct)
                else:
                    assert signed_pct == absolute_pct == ""
        assert rows[len(history)]["actual"] == "0.0"
        assert any(row["actual"] == "" for row in rows[len(history):])
        summary = client.get(f'/api/research/jobs/{compared["id"]}/summary.csv')
        assert summary.status_code == 200
        summaries = list(csv.DictReader(io.StringIO(summary.get_data(as_text=True))))
        table_rows = client.get(f'/api/research/jobs/{compared["id"]}/summary.json').json
        assert [row["mape_scored_rows"] for row in table_rows] == [1, 1, 1]
        assert [row["mape_pct"] for row in table_rows] == [float(row["mape_pct"]) for row in summaries]
        baseline = table_rows[-1]
        assert baseline["is_baseline"] and baseline["scored_rows"] == 2
        exported_settings = client.get(f'/api/research/jobs/{compared["id"]}/settings.json')
        assert exported_settings.status_code == 200
        saved = exported_settings.json
        assert saved["dataset"] == "observations.csv" and saved["dataset_id"] == dataset["dataset_id"]
        assert saved["interval"] == compared["result"]["cadence"]
        assert saved["effective_cutoff"] == compared["result"]["history"][-1]["timestamp"]
        assert saved["lookback"] == settings["lookback"] and saved["forecast_horizon"] == settings["horizon"]
        assert [model["revision"] for model in saved["models"]] == [base["model_revision"], adapter["model_revision"]]
        assert baseline["mae"] == pytest.approx(base["metrics"]["baseline_mae"])
        [point] = [point for point in base["forecast"] if point["actual"] not in (None, 0)]
        assert baseline["mape_pct"] == pytest.approx(abs(point["baseline"] - point["actual"]) / abs(point["actual"]) * 100)
        for row, model_summary in zip(summaries[:-1], table_rows[:-1], strict=True):
            for metric, field in (("mae", "mae_improvement_pct"), ("rmse", "rmse_improvement_pct"),
                                  ("mape_pct", "mape_improvement_pct")):
                expected = 100 * (baseline[metric] - model_summary[metric]) / baseline[metric]
                assert float(row[field]) == model_summary[field] == pytest.approx(expected)
        baseline_csv = summaries[-1]
        assert baseline_csv == {key: str(baseline[key]) if baseline.get(key) is not None else "" for key in baseline_csv}
        for row, model in zip(summaries[:-1], (base, adapter), strict=True):
            assert row["model"] == model["model"]
            assert row["scored_rows"] == "2" and row["mape_scored_rows"] == "1"
            assert float(row["mae"]) == pytest.approx(model["metrics"]["mae"])
            assert float(row["rmse"]) == pytest.approx(model["metrics"]["rmse"])
            [point] = [point for point in model["forecast"] if point["actual"] not in (None, 0)]
            assert float(row["mape_pct"]) == pytest.approx(abs(point["value"] - point["actual"]) / abs(point["actual"]) * 100)
        for interval in ("p10", "p90"):
            for model in (base, adapter):
                field = f'{interval}_{model["model"]}'
                assert rows[0][field] == ""
                assert float(rows[-1][field]) == model["forecast"][-1][interval]
        assert client.post("/api/research/jobs/series", json=settings | {
            "model_keys": ["timesfm-3.0", "timesfm-3.0"],
        }).status_code == 400
        leakage = client.post("/api/research/jobs/series-backtest", json=settings | {
            "model_keys": [checkpoint], "start": dates[68].isoformat(), "end": dates[-1].isoformat(),
        })
        failed = wait_for_experiment(service, leakage.json["id"])
        assert failed["state"] == "failed" and "after the model's validation" in failed["error"]
        seasonal = client.post("/api/research/jobs/series-backtest", json=settings | {
            "start": dates[82].isoformat(), "end": dates[-1].isoformat(), "seasonal_period": 2,
        })
        output = wait_for_experiment(service, seasonal.json["id"])
        rows = output["result"]["models"][0]["predictions"]
        assert rows[0]["seasonal"] == 80 and rows[2]["seasonal"] == 80
        assert rows[2]["actual"] is None

        assert not client.patch(url, json={"published": False}).json["published"]
        assert client.post("/api/research/jobs/series", json=settings | {
            "model_keys": ["timesfm-3.0", checkpoint],
        }).status_code == 409
        assert client.post("/api/research/jobs/series-backtest", json=settings | {
            "model_keys": [checkpoint], "start": dates[82].isoformat(), "end": dates[-1].isoformat(),
        }).status_code == 409
        assert client.delete(url).json == {"deleted": checkpoint}
        assert client.get(url).status_code == 404
        assert client.get(f'/api/research/jobs/{evaluation["id"]}').json == evaluation


def test_stock_finetune_registry_publication_controls_both_workflows(service, monkeypatch):
    from webui import training

    def fit(query, base, train, validation, checkpoint, progress):
        checkpoint.mkdir(parents=True)
        return [{"epoch": 1, "train": .25, "validation": .3}], "cpu"

    monkeypatch.setattr(training, "train_predictor", fit)
    monkeypatch.setattr(service, "forecaster", lambda history, stamps, key, sample_count=1: np.repeat(history.close.iloc[-1], len(stamps)))
    bars = service.market.bars("demo", "AAPL", "1d", date(2024, 1, 1), date(2025, 12, 31))
    filename = "AAPL_1d_2024-01-01_2025-12-31.csv"
    with app.test_client() as client:
        dataset = client.post("/api/research/uploads", data={
            "file": (io.BytesIO(bars.reset_index().to_csv(index=False).encode()), filename),
            "symbol": "AAPL", "interval": "1d",
        }).json
        settings = {"symbol": "AAPL", "source": "csv", "dataset_id": dataset["dataset_id"], "interval": "1d",
                    "lookback": 32, "horizon": 3}
        submitted = client.post("/api/research/jobs/finetune", json=settings | {
            "name": "Run 1", "start": "2024-01-02", "train_end": "2024-12-31", "validation_end": "2025-06-30",
            "test_start": "2025-09-01", "test_end": "2025-09-30", "source_path": "/datasets/" + filename,
        })
        assert submitted.status_code == 202, submitted.json
        result = wait_for_experiment(service, submitted.json["id"])
        assert result["state"] == "completed", result
        key = result["result"]["model_key"]
        child = wait_for_experiment(service, result["result"]["backtest_id"])
        assert child["state"] == "completed", child
        url = f"/api/research/models/{key}"
        summary = client.get(url).json
        assert summary["name"] == "Kronos-small · AAPL · Run 1"
        assert summary["dataset_name"] == filename and summary["source_path"].endswith(filename)
        assert summary["created_at"] and not summary["published"]
        assert summary["base_model"]["key"] == "kronos-small"
        assert key not in client.get("/api/research/config").json["models"]
        forecast = settings | {"mode": "replay", "cutoff": "2025-09-30", "model_key": key}
        comparison = settings | {"start": "2025-09-01", "end": "2025-09-30", "model_keys": [key, "kronos-small"]}
        assert client.post("/api/research/forecasts", json=forecast).status_code == 409
        assert client.post("/api/research/jobs/backtest", json=comparison).status_code == 409
        assert client.patch(url, json={"published": True}).json["published"]
        assert key in client.get("/api/research/config").json["models"]
        started = client.post("/api/research/jobs/backtest", json=comparison)
        assert wait_for_experiment(service, started.json["id"])["state"] == "completed"
        assert not client.patch(url, json={"published": False}).json["published"]
        assert client.post("/api/research/jobs/backtest", json=comparison).status_code == 409
        assert client.delete(url).status_code == 200
        assert client.get(url).status_code == 404
        assert client.get(f'/api/research/jobs/{child["id"]}').json == child


def test_benchmark_catalog_and_selected_run(service, monkeypatch):
    from webui import experiments

    monkeypatch.delenv("FORECAST_ANYTHING_TIMESFM", raising=False)
    with app.test_client() as client:
        page = client.get("/research/time-series/benchmarks")
        assert page.status_code == 200 and b"Time Series Benchmarks" in page.data
        catalog = client.get("/api/research/benchmarks").json
        assert {key: len(suite["results"]) for key, suite in catalog["suites"].items()} == {
            "gift-eval": 97, "fev-bench": 100, "time": 98,
        }
        gift = catalog["suites"]["gift-eval"]["leaderboard_snapshot"]
        fev = catalog["suites"]["fev-bench"]["leaderboard_snapshot"]
        assert len(gift["rows"]) == 196
        assert set(fev["views"]) == {"SQL", "MASE", "WQL", "WAPE"}
        for table in [gift["rows"], *fev["views"].values()]:
            assert sum(row["model"] == "TimesFM-3" for row in table) == 1
        cases = {
            "gift-eval": ("GIFT-Eval", "saugeen-daily", "MASE[0.5]"),
            "fev-bench": ("FEV-Bench", "ercot-monthly", "SQL"),
            "time": ("TIME", "auto-production-monthly", "CRPS"),
        }
        for suite, (_, task, metric) in cases.items():
            assert catalog["suites"][suite]["local_tasks"][task]["horizon"] > 0
            assert metric in catalog["suites"][suite]["local_metrics"]
        endpoint = "/api/research/jobs/series-benchmark"
        assert client.post(endpoint, json={"tasks": ["saugeen-daily"]}).status_code == 503
        assert client.post(endpoint, json={"tasks": ["../arbitrary-file"]}).status_code == 400
        assert client.post(endpoint, json={"suite": "time", "tasks": ["saugeen-daily"]}).status_code == 400
        assert client.post(endpoint, json={"suite": "fev-bench", "tasks": ["ercot-monthly"],
                                           "mode": "multivariate"}).status_code == 400

        def run(jobs, key, query):
            name, task, metric = cases[query.suite]
            jobs.progress(key, "Selected tasks complete", 1, 1, unit="tasks")
            results = [{"manifest": {"suite": name, "model": model, "mode": query.mode,
                                     "model_revision": "model", "dataset_revision": "dataset"},
                        "tasks": [{"key": task, "horizon": 30, "windows": 20, "metrics": {metric: 0.7}}]}
                       for model in query.models]
            return {"runs": results}

        monkeypatch.setattr(experiments, "benchmark_status", lambda model: None)
        monkeypatch.setattr(experiments, "benchmark_suite_status", lambda suite: None)
        monkeypatch.setattr(experiments, "run_benchmark", run)
        models = ["timesfm-3.0", "chronos-3-base", "chronos-3-small"]
        try:
            for suite, (name, task, metric) in cases.items():
                queued = client.post(endpoint, json={"suite": suite, "tasks": [task], "models": models})
                assert queued.status_code == 202
                job = wait_for_experiment(service, queued.json["id"])
                assert job["state"] == "completed" and job["progress"]["unit"] == "tasks"
                exported = client.get(f'/api/research/benchmarks/{job["id"]}/metrics.csv')
                assert exported.status_code == 200
                for model in models:
                    assert f"{name},{task},{model},univariate,model,dataset,30,20,{metric},0.7".encode() in exported.data
                assert client.get(f'/research/time-series/benchmarks/{job["id"]}').status_code == 200
        finally:
            service.experiments.benchmark_worker.shutdown()


def test_chronos_forecast_and_backtest_have_independent_runtime(service, monkeypatch):
    from contextlib import contextmanager

    timesfm = SimpleNamespace(backend="torch", inputs=[], status=lambda: "TimesFM is disabled.")

    class TimesFMFixture:
        backend = "torch"

        def status(self):
            return timesfm.status()

        def __call__(self, values, horizon):
            timesfm.inputs.append(values.copy())
            center = np.repeat(values[-1], horizon)
            return center, center - 2, center + 2

    class ChronosFixture:
        batch_size = 4

        def __init__(self):
            self.inputs = []

        def runtime(self, key):
            return ("cpu", None) if key == "chronos-3-base" else (None, "Fixture unavailable.")

        @contextmanager
        def session(self, key, device, check_active):
            assert key == "chronos-3-base" and device == "cpu"

            def predict(contexts, horizon):
                check_active()
                self.inputs.extend(context.copy() for context in contexts)
                results = []
                for context in contexts:
                    center = context[-1] + np.arange(1, horizon + 1)
                    results.append((center, center - 3, center + 3))
                return results

            yield predict

    provider = ChronosFixture()
    monkeypatch.setattr(service, "timesfm", TimesFMFixture())
    monkeypatch.setattr(service.experiments.series_experiments, "chronos", provider)
    stamps = pd.date_range("2025-01-01", periods=100, tz="UTC")
    frame = pd.DataFrame({"date": stamps.date, "target": np.arange(100)})
    uploaded = service.experiments.series.upload("history.csv", frame.to_csv(index=False).encode())
    selection = {"dataset_id": uploaded["dataset_id"], "timestamp_column": "date", "value_column": "target", "cadence": "day"}
    forecast = selection | {"lookback": 32, "horizon": 3}
    backtest = forecast | {"start": stamps[71].isoformat(), "end": stamps[86].isoformat(), "stride": 3}
    key = "chronos-3-base"

    def result(client, endpoint, payload):
        started = client.post("/api/research/jobs/" + endpoint, json=payload)
        assert started.status_code == 202, started.json
        completed = wait_for_experiment(service, started.json["id"])
        assert completed["state"] == "completed", completed
        return completed

    with app.test_client() as client:
        models = {model["key"]: model for model in client.post("/api/research/series/models", json=selection).json}
        assert models[key]["runtime"] == "cpu" and not models[key]["unavailable"]
        assert models["timesfm-3.0"]["unavailable"]
        benchmark = client.get("/api/research/benchmarks").json
        assert benchmark["model_order"] == ["timesfm-3.0", "chronos-3-base", "chronos-3-small"]
        for model_key in benchmark["model_order"]:
            assert benchmark["models"][model_key]["name"] == models[model_key]["name"]
            assert benchmark["models"][model_key]["revision"] == models[model_key]["revision"]
        assert client.post("/api/research/jobs/series", json=forecast | {"model_key": "chronos-3-small"}).status_code == 503
        latest = result(client, "series", forecast | {"model_key": key})
        assert latest["result"]["model_runtime"] == "cpu" and latest["result"]["metrics"]["scored"] == 0
        tested = result(client, "series-backtest", backtest | {"model_keys": [key]})
        assert not timesfm.inputs
        evaluated = tested["result"]["models"][0]
        assert evaluated["runtime"] == "cpu" and evaluated["summary"]["mae"] == 0
        csv_data = client.get(f'/api/research/jobs/{tested["id"]}/predictions.csv').data
        assert b"seasonal,runtime" in csv_data and b"cpu" in csv_data

        timesfm.status = lambda: None
        replay = result(client, "series", forecast | {"mode": "replay", "cutoff": stamps[70].isoformat(),
                                                      "model_keys": [key, "timesfm-3.0"]})
        compared = replay["result"]["models"]
        assert [model["model"] for model in compared] == [key, "timesfm-3.0"]
        assert [model["metrics"]["mae"] for model in compared] == [0, 2]
        np.testing.assert_array_equal(provider.inputs[-1], timesfm.inputs[-1])

        mixed = result(client, "series-backtest", backtest | {"model_keys": ["timesfm-3.0", key]})
        first, second = mixed["result"]["models"]
        assert [(p["cutoff"], p["timestamp"], p["actual"]) for p in first["predictions"]] == [
            (p["cutoff"], p["timestamp"], p["actual"]) for p in second["predictions"]
        ]


@pytest.mark.parametrize("suite,count,metric", [
    ("gift-eval", 97, "mase"), ("fev-bench", 100, "skill_score"), ("time", 98, "mase"),
])
def test_full_benchmark_ranking_uses_all_official_tasks(suite, count, metric):
    import json
    from webui.benchmark_ranking import leaderboard_comparison
    from webui.benchmark_tasks import full_manifest
    from webui.benchmarks import BenchmarkQuery, ROOT

    manifest = full_manifest(suite)
    snapshot = json.loads((ROOT / "benchmark_data" / f"{suite}-leaderboard.json").read_text())
    query = BenchmarkQuery(suite=suite, scope="full")
    assert len(query.task_keys) == count
    tasks = []
    for key in query.task_keys:
        task_name = manifest["tasks"][key]["name"]
        baseline = manifest["reference"]["baseline"][task_name]
        if suite == "gift-eval":
            scores = {"MASE[0.5]": baseline["mase"], "mean_weighted_sum_quantile_loss": baseline["crps"]}
        elif suite == "time":
            scores = {"MASE": baseline["mase"], "CRPS": baseline["crps"]}
        else:
            scores = {"SQL": baseline}
        tasks.append({"key": key, "metrics": scores})

    result = leaderboard_comparison(
        suite, [{"model_name": "Test model", "tasks": tasks}], snapshot, ["test"],
    )
    score = result["rows"][0]["scores"][metric]
    assert score["score"] == (0 if suite == "fev-bench" else 1)
    assert score["coverage"] == count and score["position"] > 0

    tasks.pop()
    result = leaderboard_comparison(
        suite, [{"model_name": "Test model", "tasks": tasks}], snapshot, ["test"],
    )
    score = result["rows"][0]["scores"][metric]
    assert score["coverage"] == count - 1 and score["position"] is None


def test_replay_improvement_is_undefined_for_zero_or_missing_baseline():
    from webui.research_routes import replay_summary_response

    fields = ("mae_improvement_pct", "rmse_improvement_pct", "mape_improvement_pct")
    for observed in (None, 10):
        forecast = {"forecast": [{"actual": observed, "baseline": 10, "value": 12}], "model_revision": "test"}
        with app.app_context():
            model, baseline = replay_summary_response("test", [("model", forecast)], "value", as_json=True).json
            assert all(row[field] is None for row in (model, baseline) for field in fields)
            response = replay_summary_response("test", [("model", forecast)], "value", as_json=False)
            assert all(row[field] == "" for row in csv.DictReader(io.StringIO(response.get_data(as_text=True)))
                       for field in fields)
