"""Local dashboard routes for the shared research service."""

import csv
import io
import json
from functools import lru_cache
from math import hypot, sqrt
from pathlib import Path
from statistics import fmean

import pandas as pd
import plotly
from flask import Blueprint, Response, jsonify, render_template, request, send_file, stream_with_context
from pydantic import ValidationError
from werkzeug.exceptions import RequestEntityTooLarge

from .benchmarks import BenchmarkQuery, catalog
from .market_data import SYMBOLS, ResearchError
from .model_catalog import AVAILABLE_MODELS, default_models_config, save_default_models
from .openapi import openapi_document
from .research import ForecastQuery, HistoryQuery, HistoryRange, IndicatorQuery, ResearchService, indicators, json_series
from .experiments import BacktestQuery, ComparisonQuery, FineTuneQuery, TestRangeQuery
from .series import SeriesQuery, SeriesSelection
from .series_experiments import SeriesBacktestQuery, SeriesFineTuneQuery
from .series_models import Publication
from .research_agent import ChatRequest, chat_is_configured, stream_research_chat


research = Blueprint("research", __name__)


@lru_cache(maxsize=1)
def service():
    return ResearchService()


@research.errorhandler(ResearchError)
def research_error(error):
    return jsonify({"error": str(error)}), error.status


@research.errorhandler(ValidationError)
def validation_error(error):
    messages = [
        f"{'.'.join(map(str, item['loc']))} · {item['msg']}" if item["loc"] else item["msg"]
        for item in error.errors(include_input=False)
    ]
    return jsonify({"error": " ".join(messages)}), 400


@research.errorhandler(RequestEntityTooLarge)
def too_large(_error):
    return jsonify({"error": "CSV uploads are limited to 5 MB."}), 413


@research.get("/")
@research.get("/research/runs/<run_id>")
@research.get("/research/comparisons/<comparison_id>")
def dashboard(run_id=None, comparison_id=None):
    return render_template("research.html", run_id=run_id, comparison_id=comparison_id)


@research.get("/research/<any(finetune,backtest):kind>")
@research.get("/research/<any(finetune,backtest):kind>/<job_id>")
def experiment_page(kind, job_id=None):
    return render_template("experiments.html", kind=kind, job_id=job_id)


@research.get("/research/time-series")
@research.get("/research/time-series/<job_id>")
@research.get("/research/time-series/<any(backtest,finetune):section>")
@research.get("/research/time-series/<any(backtest,finetune):section>/<job_id>")
def series_page(job_id=None, section=None):
    kind = "series-" + section if section else "series"
    return render_template("series.html", kind=kind, job_id=job_id)


@research.get("/research/time-series/benchmarks")
@research.get("/research/time-series/benchmarks/<job_id>")
def benchmarks_page(job_id=None):
    return render_template("benchmarks.html", kind="series-benchmark", job_id=job_id)


@research.get("/research/model-defaults")
def model_defaults_page():
    return render_template("model_defaults.html")


@research.get("/api/research/benchmarks")
def benchmark_catalog():
    return jsonify(catalog())


@research.get("/api/research/benchmarks/<job_id>/log")
def benchmark_log(job_id):
    experiments = service().experiments
    value = experiments.get(job_id)
    path = experiments.root / value["id"] / "benchmark.log"
    if value["kind"] != "series-benchmark" or not path.is_file():
        raise ResearchError("Benchmark log is not available yet.", 404)
    return send_file(path, mimetype="text/plain", as_attachment=True, download_name=f"benchmark-{job_id}.log")


@research.get("/api/research/benchmarks/<job_id>/metrics.csv")
def benchmark_metrics(job_id):
    value = service().experiments.get(job_id)
    if value["kind"] != "series-benchmark" or value["state"] != "completed":
        raise ResearchError("Complete a benchmark before exporting metrics.", 409)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["suite", "task", "model", "mode", "model_revision", "dataset_revision",
                     "horizon", "windows", "metric", "score"])
    result = value["result"]
    for run in result.get("runs", [result]):
        manifest = run["manifest"]
        for task in run["tasks"]:
            for metric, score in task["metrics"].items():
                task_name = task["name"] if manifest.get("scope") == "Full suite" else task["key"]
                writer.writerow([manifest["suite"], task_name, manifest["model"], manifest["mode"],
                                 manifest["model_revision"], manifest["dataset_revision"],
                                 task["horizon"], task["windows"], metric, score])
    return Response(output.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="benchmark-{job_id}.csv"'})


@research.post('/api/research/jobs/<any(comparison,backtest,finetune,series,"series-backtest","series-finetune","series-benchmark"):kind>')
def submit_job(kind):
    schema = {"comparison": ComparisonQuery, "backtest": BacktestQuery, "finetune": FineTuneQuery,
              "series": SeriesQuery, "series-backtest": SeriesBacktestQuery, "series-finetune": SeriesFineTuneQuery,
              "series-benchmark": BenchmarkQuery}[kind]
    return jsonify(service().experiments.submit(kind, schema.model_validate(request.get_json()))), 202


@research.get("/api/research/jobs")
def recent_jobs():
    return jsonify(service().experiments.recent(request.args.get("kind")))


@research.get("/api/research/jobs/<job_id>")
def job(job_id):
    return jsonify(service().experiments.get(job_id))


@research.post("/api/research/jobs/<job_id>/cancel")
def cancel_job(job_id):
    return jsonify(service().experiments.cancel(job_id))


@research.post("/api/research/jobs/<job_id>/retry")
def retry_job(job_id):
    return jsonify(service().experiments.retry_comparison(job_id)), 202


@research.post("/api/research/finetune-preview")
def finetune_preview():
    return jsonify(service().experiments.training_preview(FineTuneQuery.model_validate(request.get_json())))


@research.get("/api/research/finetune-test-range")
def finetune_test_range():
    return jsonify(service().experiments.test_range(TestRangeQuery.model_validate(request.args.to_dict())))

SIGNAL_CSV_FIELDS = ("signal", "predicted_return_pct", "buy_threshold_bps", "sell_threshold_bps")


def csv_signal(signal):
    if signal is None:
        return {}
    return {
        "signal": signal["side"],
        "predicted_return_pct": signal["predicted_return"] * 100,
        "buy_threshold_bps": signal["buy_threshold_bps"],
        "sell_threshold_bps": signal["sell_threshold_bps"],
    }


def wide_forecast_csv(filename, history, history_fields, forecasts, value_field, context, *, include_signals=False):
    output = io.StringIO()
    model_fields = (("forecast", value_field), ("p10", "p10"), ("p90", "p90"))
    forecast_fields = [
        f"{prefix}_{key}" for key, _ in forecasts
        for prefix in ("forecast", "p10", "p90", "signed_error", "absolute_error",
                       "signed_percentage_error", "absolute_percentage_error")
    ]
    if include_signals:
        forecast_fields.extend(f"{field}_{key}" for key, _ in forecasts for field in SIGNAL_CSV_FIELDS)
    writer = csv.DictWriter(output, fieldnames=[
        "row_type", "timestamp", *context, *history_fields, "baseline", "actual", *forecast_fields,
    ])
    writer.writeheader()
    timeline = {
        point["timestamp"]: {
            **context, "timestamp": point["timestamp"], "row_type": "historical",
            **{field: point.get(field) for field in history_fields},
        }
        for point in history
    }
    for key, result in forecasts:
        for point in result["forecast"]:
            timestamp = point["timestamp"]
            row = timeline.setdefault(timestamp, {**context, "timestamp": timestamp, "row_type": "forecast"})
            row.update({f"{prefix}_{key}": point.get(field) for prefix, field in model_fields})
            for field in ("baseline", "actual"):
                if row.get(field) is None:
                    row[field] = point.get(field)
        signal = result.get("signal") if include_signals else None
        if signal:
            timeline[signal["target"]].update({f"{field}_{key}": data for field, data in csv_signal(signal).items()})
    for timestamp in sorted(timeline):
        row = timeline[timestamp]
        observed = row.get("actual")
        if observed is not None:
            for key, _ in forecasts:
                prediction = row.get(f"forecast_{key}")
                if prediction is not None:
                    error = prediction - observed
                    row[f"signed_error_{key}"] = error
                    row[f"absolute_error_{key}"] = abs(error)
                    if observed != 0:
                        percentage = error / abs(observed) * 100
                        row[f"signed_percentage_error_{key}"] = percentage
                        row[f"absolute_percentage_error_{key}"] = abs(percentage)
        writer.writerow(row)
    return Response(output.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}-side-by-side.csv"'})


def stock_predictions_csv(value, forecasts):
    if value["state"] != "completed":
        raise ResearchError("Complete a stock forecast before exporting predictions.", 409)
    include_history = request.args.get("include_history") == "1"
    forecasts = list(forecasts)
    query = value["request"]
    context = {"symbol": query["symbol"], "interval": query["interval"]}
    if request.args.get("layout") == "wide" and forecasts:
        result = forecasts[0][1]
        return wide_forecast_csv(
            f'stock-forecast-{value["id"]}', result["history"], ("open", "high", "low", "close", "volume", "partial"),
            forecasts, "close", {**context, "cutoff": result["cutoff"]},
            include_signals=True,
        )
    output = io.StringIO()
    point_fields = ("timestamp", "close", "p10", "p90", "baseline", "actual", "error")
    history_fields = ("open", "high", "low", "volume", "partial")
    fields = ["symbol", "interval", "cutoff", "model", "revision", "runtime", *point_fields]
    if include_history:
        fields = ["row_type", *fields, *history_fields]
    fields.extend(SIGNAL_CSV_FIELDS)
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    if include_history and forecasts:
        _, result = forecasts[0]
        writer.writerows({
            **context, "cutoff": result["cutoff"], "row_type": "historical",
            **{key: bar.get(key) for key in ("timestamp", "close", *history_fields)},
        } for bar in result["history"])
    for model_key, result in forecasts:
        details = {**context, "cutoff": result["cutoff"],
                   "model": model_key, "revision": result["model_revision"], "runtime": result.get("model_runtime")}
        if include_history:
            details["row_type"] = "forecast"
        signal = result.get("signal")
        for point in result["forecast"]:
            row = {**details, **{key: point.get(key) for key in point_fields}}
            if signal and point["timestamp"] == signal["target"]:
                row.update(csv_signal(signal))
            writer.writerow(row)
    suffix = "-with-history" if include_history else ""
    return Response(output.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="stock-forecast-{value["id"]}{suffix}.csv"'})


def completed_stock_models(value):
    return (
        (model["key"], model["result"]) for model in (value["result"] or {}).get("models", [])
        if model["state"] == "completed"
    )


def replay_error_metrics(points, value_field):
    errors = []
    relative_errors = []
    for point in points:
        observed = point.get("actual")
        prediction = point.get(value_field)
        if observed is None or prediction is None:
            continue
        error = abs(prediction - observed)
        errors.append(error)
        if observed != 0:
            relative_errors.append(error / abs(observed))
    count = len(errors)
    return {
        "scored_rows": count, "mae": fmean(errors) if count else None,
        "rmse": hypot(*errors) / sqrt(count) if count else None,
        "mape_pct": fmean(relative_errors) * 100 if relative_errors else None,
        "mape_scored_rows": len(relative_errors),
    }


def replay_summary_rows(forecasts, value_field):
    for key, result in forecasts:
        yield {
            "model": key, "model_name": result.get("model_name") or key, "revision": result["model_revision"],
            **replay_error_metrics(result["forecast"], value_field),
            "coverage": result.get("metrics", {}).get("coverage"),
        }


def replay_summary_response(filename, forecasts, value_field, as_json, *, include_signals=False):
    forecasts = list(forecasts)
    rows = list(replay_summary_rows(forecasts, value_field))
    improvement_fields = {"mae": "mae_improvement_pct", "rmse": "rmse_improvement_pct",
                          "mape_pct": "mape_improvement_pct"}
    if forecasts:
        # Every model in a replay uses the same observations and last input value.
        baseline = replay_error_metrics(forecasts[0][1]["forecast"], "baseline")
        for row in rows:
            for metric, field in improvement_fields.items():
                reference = baseline[metric]
                score = row[metric]
                row[field] = 100 * ((reference - score) / reference) if reference and score is not None else None
        rows.append({
            "model": "last-value-baseline", "model_name": "Last-value baseline", "is_baseline": True,
            **baseline, **dict.fromkeys(improvement_fields.values()),
        })
    if as_json:
        return jsonify(rows)
    output = io.StringIO()
    fields = ["model", "revision", "scored_rows", "mae", "rmse", "mape_pct", "mape_scored_rows",
              *improvement_fields.values()]
    if include_signals:
        fields.extend(SIGNAL_CSV_FIELDS)
        for row, (_, result) in zip(rows, forecasts):
            row.update(csv_signal(result.get("signal")))
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    return Response(output.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}-replay-summary.csv"'})


def replay_settings(value, forecasts, *, series=False):
    query = value["request"]
    reference = value["result"] if series else forecasts[0][1]
    history = reference["history"]
    settings = {
        "run_id": value["id"],
        "mode": query["mode"],
        "replay_cutoff": query["cutoff"],
        "effective_cutoff": history[-1]["timestamp"] if series else reference["cutoff"],
        "interval": reference["cadence"] if series else query["interval"],
        "lookback": query["lookback"],
        "input_rows": len(history),
        "forecast_horizon": query["horizon"],
        "models": [
            {
                "key": key, "name": result.get("model_name") or key, "revision": result["model_revision"],
                "runtime": result.get("model_runtime"),
                **{field: result[field] for field in ("tokenizer", "tokenizer_revision") if result.get(field)},
            }
            for key, result in forecasts
        ],
    }
    if series:
        settings.update(dataset=reference["dataset"], dataset_id=query["dataset_id"],
                        timestamp_column=query["timestamp_column"], target_column=query["value_column"])
    else:
        settings.update(symbol=query["symbol"], source=query["source"], adjustment=query.get("adjustment"),
                        allow_short_lookback=query.get("allow_short_lookback", False))
        settings.update({field: reference["signal"][field] for field in ("buy_threshold_bps", "sell_threshold_bps")})
        cutoff_adjustment = query.get("cutoff_adjustment")
        if cutoff_adjustment is not None:
            settings.update(original_cutoff=cutoff_adjustment["original_cutoff"], adjusted_cutoff=query["cutoff"],
                            auto_adjust_applied=cutoff_adjustment["automatic"])
        elif "cutoff_adjustment" in query:
            settings.update(original_cutoff=query["cutoff"], adjusted_cutoff=None, auto_adjust_applied=False)
        else:
            settings.update(original_cutoff=None, adjusted_cutoff=None, auto_adjust_applied=None)
        if query.get("dataset_id"):
            settings["dataset_id"] = query["dataset_id"]
    return jsonify(settings)


@research.get("/api/research/forecasts/<run_id>/summary.csv", defaults={"file_type": "csv"})
@research.get("/api/research/forecasts/<run_id>/summary.json", defaults={"file_type": "json"})
@research.get("/api/research/forecasts/<run_id>/settings.json", defaults={"file_type": "settings"})
def export_stock_replay_summary(run_id, file_type):
    value = service().get_run(run_id)
    if value["state"] != "completed" or value["request"]["mode"] != "replay":
        raise ResearchError("Complete a Historical replay forecast before exporting its summary.", 409)
    forecasts = [(value["request"]["model_key"], value["result"])]
    if file_type == "settings":
        return replay_settings(value, forecasts)
    return replay_summary_response(f"stock-forecast-{run_id}", forecasts, "close", file_type == "json", include_signals=True)


@research.get("/api/research/jobs/<job_id>/summary.csv", defaults={"file_type": "csv"})
@research.get("/api/research/jobs/<job_id>/summary.json", defaults={"file_type": "json"})
@research.get("/api/research/jobs/<job_id>/settings.json", defaults={"file_type": "settings"})
def export_job_replay_summary(job_id, file_type):
    value = service().experiments.get(job_id)
    if (value["kind"] not in {"comparison", "series"} or value["state"] != "completed"
            or value["request"]["mode"] != "replay"):
        raise ResearchError("Complete a Historical replay forecast before exporting its summary.", 409)
    if value["kind"] == "comparison":
        forecasts = list(completed_stock_models(value))
        if file_type == "settings":
            return replay_settings(value, forecasts)
        return replay_summary_response(f"stock-forecast-{job_id}", forecasts, "close", file_type == "json", include_signals=True)
    result = value["result"]
    forecasts = [(model["model"], model) for model in result.get("models", [result])]
    if file_type == "settings":
        return replay_settings(value, forecasts, series=True)
    return replay_summary_response(f"time-series-{job_id}", forecasts, "value", file_type == "json")


@research.get("/api/research/forecasts/<run_id>/predictions.csv")
def export_stock_forecast(run_id):
    value = service().get_run(run_id)
    return stock_predictions_csv(value, [(value["request"]["model_key"], value["result"])])


@research.get("/api/research/jobs/<job_id>/predictions.csv")
def export_predictions(job_id):
    value = service().experiments.get(job_id)
    if value["kind"] == "comparison":
        return stock_predictions_csv(value, completed_stock_models(value))
    if value["kind"] == "series" and value["state"] != "completed":
        raise ResearchError("Complete a time series forecast before exporting predictions.", 409)
    if value["kind"] == "series":
        include_history = request.args.get("include_history") == "1"
        output = io.StringIO()
        result = value["result"]
        models = result.get("models", [result])
        if request.args.get("layout") == "wide":
            return wide_forecast_csv(
                f"time-series-{job_id}", result["history"], ("value", "filled"),
                [(model["model"], model) for model in models], "value", {},
            )
        fields = ["timestamp", "value", "p10", "p90", "baseline", "actual"]
        fields = (["model", "revision", *fields] if "models" in result else [*fields, "model", "revision"])
        fields.append("runtime")
        if include_history:
            fields = ["row_type", *fields, "filled"]
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        if include_history:
            writer.writerows({
                "row_type": "historical",
                **{key: point.get(key) for key in ("timestamp", "value", "filled")},
            } for point in result["history"])
        for model in models:
            details = {"model": model["model"], "revision": model["model_revision"],
                       "runtime": model.get("model_runtime", result.get("model_runtime"))}
            if include_history:
                details["row_type"] = "forecast"
            writer.writerows({**details, **row} for row in model["forecast"])
        suffix = "-with-history" if include_history else ""
        return Response(output.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="time-series-{job_id}{suffix}.csv"'})
    if value["kind"] not in {"backtest", "series-backtest"} or value["state"] != "completed":
        raise ResearchError("Complete a backtest before exporting predictions.", 409)
    output = io.StringIO()
    fields = ["model", "revision", "cutoff", "timestamp", "lead", "forecast", "actual", "baseline", "p10", "p90"]
    if value["kind"] == "series-backtest":
        fields.extend(("seasonal", "runtime"))
    else:
        fields.extend(SIGNAL_CSV_FIELDS)
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for model in value["result"]["models"]:
        details = {"model": model["key"], "revision": model["revision"]}
        if value["kind"] == "series-backtest":
            details["runtime"] = model.get("runtime")
        signals = {(signal["cutoff"], signal["target"]): csv_signal(signal) for signal in model.get("signals", [])}
        for row in model["predictions"]:
            writer.writerow({**details, **row, **signals.get((row["cutoff"], row["timestamp"]), {})})
    return Response(output.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="backtest-{job_id}.csv"'})


@research.get("/api/research/jobs/<job_id>/signal-summary.csv")
def export_backtest_signal_summary(job_id):
    value = service().experiments.get(job_id)
    if value["kind"] != "backtest" or value["state"] != "completed":
        raise ResearchError("Complete a stock backtest before exporting its signal summary.", 409)
    output = io.StringIO()
    fields = ["model", "model_name", "revision", "signal", "count", "scored", "matched", "match_rate_pct"]
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for model in value["result"]["models"]:
        for row in model["signal_summary"]:
            rate = row["match_rate"]
            writer.writerow({
                "model": model["key"], "model_name": model["name"], "revision": model["revision"],
                **{field: row[field] for field in ("signal", "count", "scored", "matched")},
                "match_rate_pct": rate * 100 if rate is not None else None,
            })
    return Response(output.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="backtest-{job_id}-signal-summary.csv"'})


@research.get("/api/research/jobs/<job_id>/report.json")
def export_report(job_id):
    value = service().experiments.get(job_id)
    if value["kind"] not in {"backtest", "series-backtest"} or value["state"] != "completed":
        raise ResearchError("Complete a backtest before exporting its report.", 409)
    response = jsonify(value)
    response.headers["Content-Disposition"] = f'attachment; filename="backtest-{job_id}.json"'
    return response


@research.get("/assets/plotly.min.js")
def plotly_bundle():
    return send_file(Path(plotly.__file__).parent / "package_data" / "plotly.min.js",
                     mimetype="text/javascript", max_age=86400)


@research.get("/api/research/config")
def config():
    return jsonify(service().info())


@research.get("/api/research/health")
def health():
    return jsonify({"status": "ok"})


@research.get("/api/research/models/defaults")
def model_defaults():
    return jsonify(default_models_config())


@research.put("/api/research/models/defaults")
def save_model_defaults():
    body = request.get_json(silent=True) or {}
    models = body.get("default_models")
    if not isinstance(models, list) or not models:
        raise ResearchError("default_models must be a non-empty list of model keys.", 400)
    valid_keys = set(AVAILABLE_MODELS.keys()) | {"timesfm-3.0"}
    invalid = [key for key in models if key not in valid_keys]
    if invalid:
        raise ResearchError(f"Unknown model keys: {', '.join(invalid)}", 400)
    if len(models) > len(set(models)):
        raise ResearchError("Duplicate model keys are not allowed.", 400)
    save_default_models(models)
    return jsonify(default_models_config())


@research.get("/api/research/openapi.json")
def openapi_json():
    return jsonify(openapi_document())


@research.get("/api/research/docs")
def api_docs():
    return render_template("api_docs.html")


@research.post("/api/research/series/datasets")
def upload_series():
    max_bytes = 5 * 1024 * 1024
    if request.content_length and request.content_length > max_bytes + 8192:
        raise RequestEntityTooLarge()
    file = request.files.get("file")
    if file is None:
        raise ResearchError("Choose a CSV file.")
    content = file.stream.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise RequestEntityTooLarge()
    return jsonify(service().experiments.series.upload(file.filename or "dataset.csv", content)), 201


@research.get("/api/research/series/datasets/<dataset_id>")
def get_series_dataset(dataset_id):
    datasets = service().experiments.series
    name, frame = datasets.load(dataset_id)
    return jsonify(datasets.describe(dataset_id, name, frame))


@research.post("/api/research/series/preview")
def preview_series():
    selection = SeriesSelection.model_validate(request.get_json())
    return jsonify(service().experiments.series.preview(selection))


@research.post("/api/research/series/models")
def series_models():
    selection = SeriesSelection.model_validate(request.get_json())
    experiments = service().experiments
    _, _, cadence = experiments.series.prepare(selection)
    return jsonify(experiments.series_experiments.model_options({**selection.model_dump(), "cadence": cadence}))


@research.get("/api/research/series/models")
def series_model_registry():
    return jsonify(service().experiments.series_experiments.registry.entries())


@research.get("/api/research/series/models/<model_key>")
def series_model_summary(model_key):
    return jsonify(service().experiments.series_experiments.registry.get(model_key))


@research.patch("/api/research/series/models/<model_key>")
def publish_series_model(model_key):
    update = Publication.model_validate(request.get_json())
    return jsonify(service().experiments.series_experiments.registry.publish(model_key, update.published))


@research.delete("/api/research/series/models/<model_key>")
def delete_series_model(model_key):
    return jsonify(service().experiments.series_experiments.registry.delete(model_key))


@research.post("/api/research/series/training-preview")
def series_training_preview():
    query = SeriesFineTuneQuery.model_validate(request.get_json())
    return jsonify(service().experiments.series_experiments.preview(query))


@research.get("/api/research/models")
def stock_model_registry():
    return jsonify(service().tuned_registry())


@research.get("/api/research/models/<model_key>")
def stock_model_summary(model_key):
    return jsonify(service().tuned_registry(model_key))


@research.patch("/api/research/models/<model_key>")
def publish_stock_model(model_key):
    update = Publication.model_validate(request.get_json())
    return jsonify(service().publish_tuned_model(model_key, update.published))


@research.delete("/api/research/models/<model_key>")
def delete_model(model_key):
    return jsonify(service().delete_tuned_model(model_key))


@research.get("/api/research/symbols")
def symbols():
    query = request.args.get("q", "").strip().lower()
    matches = [
        {"symbol": ticker, "name": name} for ticker, name in SYMBOLS.items()
        if query in ticker.lower() or query in name.lower()
    ]
    return jsonify(matches[:12])


@research.get("/api/research/history")
def history():
    query = HistoryQuery.model_validate(request.args.to_dict())
    return jsonify(service().history(query))


@research.get("/api/research/alpaca-history-range")
@research.get("/api/research/history-range")
def history_range():
    query = HistoryRange.model_validate(request.args.to_dict())
    return jsonify(service().history_range(query))


@research.post("/api/research/indicators")
def chart_indicators():
    query = IndicatorQuery.model_validate(request.get_json())
    values = indicators(pd.Series(query.warmup + query.closes, dtype=float), query.settings)
    return jsonify({key: json_series(series.iloc[len(query.warmup):]) for key, series in values.items()})


@research.post("/api/research/uploads")
def upload():
    max_bytes = 5 * 1024 * 1024
    if request.content_length and request.content_length > max_bytes + 8192:
        raise RequestEntityTooLarge()
    file = request.files.get("file")
    if file is None:
        raise ResearchError("Choose a CSV to upload.")
    content = file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise RequestEntityTooLarge()
    return jsonify(service().market.store_csv(content, request.form.get("symbol"), request.form.get("interval"), file.filename)), 201


@research.post("/api/research/forecasts")
def forecast():
    query = ForecastQuery.model_validate(request.get_json())
    return jsonify(service().submit(query)), 202


@research.post("/api/research/forecasts/availability")
def forecast_availability():
    query = ForecastQuery.model_validate(request.get_json())
    return jsonify(service().forecast_availability(query))


@research.get("/api/research/forecasts")
def recent_forecasts():
    return jsonify(service().recent_runs())


@research.get("/api/research/forecasts/<run_id>")
def forecast_run(run_id):
    return jsonify(service().get_run(run_id))


@research.get("/research/chat")
def chat_page():
    return render_template("research_chat.html", enabled=chat_is_configured())


@research.post("/api/research/chat")
def chat():
    if not chat_is_configured():
        raise ResearchError("Set OPENAI_API_KEY and KRONOS_CHAT_MODEL to enable research chat.", 503)
    conversation = ChatRequest.model_validate(request.get_json())
    if conversation.messages[-1].role != "user":
        raise ResearchError("Send a user message to start a research turn.")
    events = stream_research_chat(service(), conversation.messages)
    return Response(
        stream_with_context(json.dumps(event) + "\n" for event in events),
        mimetype="application/x-ndjson", headers={"Cache-Control": "no-store"},
    )
