"""OpenAPI 3.1 description of the stock-forecast REST API."""

from .research import SOURCE_LABELS


API_TITLE = "Kronos Forecast Anything Stock API"
API_VERSION = "1.0.0"

INTERVALS = ["1m", "5m", "15m", "1h", "1d"]
SOURCES = ["alpaca", "demo", "csv"]
ADJUSTMENTS = ["split", "raw"]
RUN_STATES = ["queued", "running", "completed", "failed"]
JOB_STATES = ["queued", "running", "completed", "failed", "cancelled"]
MODEL_KEY_PATTERN = r"^(kronos-(mini|small|base|large)|chronos-3-(base|small|large)|timesfm-3\.0|tuned-[a-f0-9]{32})$"
ID_PATTERN = r"^[a-f0-9]{32}$"

ERROR_REF = {"$ref": "#/components/schemas/Error"}


def _query(name, schema, description=None, required=False):
    parameter = {"name": name, "in": "query", "required": required, "schema": schema}
    if description:
        parameter["description"] = description
    return parameter


def _path(name, description=None):
    parameter = {"name": name, "in": "path", "required": True, "schema": {"type": "string"}}
    if description:
        parameter["description"] = description
    return parameter


def _json(description, schema=None):
    response = {"description": description}
    if schema is not None:
        response["content"] = {"application/json": {"schema": schema}}
    return response


def _error(description):
    return _json(description, ERROR_REF)


def _common_errors(*, not_found=True, conflict=False, too_large=False):
    responses = {"400": _error("Invalid request parameters or validation failed.")}
    if not_found:
        responses["404"] = _error("Run, job, model, or data was not found.")
    if conflict:
        responses["409"] = _error("The requested operation conflicts with the current state.")
    if too_large:
        responses["413"] = _error("Uploaded CSV exceeds the 5 MB limit.")
    responses["502"] = _error("The model provider returned an invalid result.")
    responses["503"] = _error("A required provider or runtime is unavailable.")
    return responses


def _selection_parameters(required_source=True):
    return [
        _query("symbol", {"type": "string"}, "US equity ticker, e.g. AAPL.", True),
        _query("interval", {"type": "string", "enum": INTERVALS, "default": "1d"}, "Bar interval."),
        _query("source", {"type": "string", "enum": SOURCES, "default": "demo"}, "Data source.", required_source),
        _query("adjustment", {"type": "string", "enum": ADJUSTMENTS, "default": "split"}, "Price adjustment."),
        _query("dataset_id", {"type": "string", "pattern": ID_PATTERN}, "Uploaded CSV dataset ID (required for csv)."),
    ]


def openapi_document():
    """Return the OpenAPI 3.1 document for the stock forecast endpoints."""
    schemas = {
        "Error": {
            "type": "object",
            "properties": {"error": {"type": "string"}},
            "required": ["error"],
        },
        "DefaultModels": {
            "type": "object",
            "properties": {
                "default_models": {"type": "array", "items": {"type": "string"}},
                "gpu_available": {"type": "boolean"},
                "recommended_default_models": {"type": "array", "items": {"type": "string"}},
                "models": {"type": "object"},
            },
        },
        "DefaultModelsRequest": {
            "type": "object",
            "properties": {
                "default_models": {"type": "array", "items": {"type": "string", "pattern": MODEL_KEY_PATTERN}, "minItems": 1},
            },
            "required": ["default_models"],
        },
        "DataSelection": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "US equity ticker; normalized to uppercase."},
                "interval": {"type": "string", "enum": INTERVALS, "default": "1d"},
                "source": {"type": "string", "enum": SOURCES},
                "adjustment": {"type": "string", "enum": ADJUSTMENTS, "default": "split"},
                "dataset_id": {"type": "string", "pattern": ID_PATTERN, "description": "Required for csv source."},
            },
            "required": ["symbol", "source"],
        },
        "ForecastRequest": {
            "allOf": [
                {"$ref": "#/components/schemas/DataSelection"},
                {
                    "type": "object",
                    "properties": {
                        "mode": {"type": "string", "enum": ["latest", "replay"], "default": "replay"},
                        "model_key": {"type": "string", "pattern": MODEL_KEY_PATTERN},
                        "cutoff": {"type": "string", "format": "date", "description": "Required for replay mode."},
                        "as_of": {"type": "string", "format": "date-time", "description": "Latest-bar timestamp."},
                        "lookback": {"type": "integer", "minimum": 32, "maximum": 2048, "default": 400},
                        "allow_short_lookback": {"type": "boolean", "default": False},
                        "horizon": {"type": "integer", "minimum": 1, "maximum": 120, "default": 5},
                        "buy_threshold_bps": {"type": "number", "minimum": 0, "maximum": 10000, "default": 100},
                        "sell_threshold_bps": {"type": "number", "minimum": 0, "maximum": 10000, "default": 100},
                        "sample_count": {"type": "integer", "minimum": 1, "maximum": 20, "default": 1},
                        "cutoff_adjustment": {
                            "type": "object",
                            "properties": {
                                "original_cutoff": {"type": "string"},
                                "automatic": {"type": "boolean"},
                            },
                            "required": ["original_cutoff", "automatic"],
                        },
                    },
                },
            ]
        },
        "ComparisonRequest": {
            "allOf": [
                {"$ref": "#/components/schemas/ForecastRequest"},
                {
                    "type": "object",
                    "properties": {
                        "model_keys": {
                            "type": "array",
                            "items": {"type": "string", "pattern": MODEL_KEY_PATTERN},
                            "minItems": 2,
                            "maxItems": 6,
                        },
                    },
                    "required": ["model_keys"],
                },
            ]
        },
        "StrategySettings": {
            "type": "object",
            "properties": {
                "threshold_bps": {"type": "number", "minimum": 0, "maximum": 10000},
                "fee_bps": {"type": "number", "minimum": 0, "maximum": 1000, "default": 1},
                "slippage_bps": {"type": "number", "minimum": 0, "maximum": 1000, "default": 2},
                "capital": {"type": "number", "exclusiveMinimum": 0, "maximum": 1000000000, "default": 10000},
            },
        },
        "BacktestRequest": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "interval": {"type": "string", "enum": INTERVALS, "default": "1d"},
                "source": {"type": "string", "enum": SOURCES},
                "adjustment": {"type": "string", "enum": ADJUSTMENTS, "default": "split"},
                "dataset_id": {"type": "string", "pattern": ID_PATTERN},
                "model_keys": {
                    "type": "array",
                    "items": {"type": "string", "pattern": MODEL_KEY_PATTERN},
                    "minItems": 1,
                    "maxItems": 6,
                },
                "start": {"type": "string", "format": "date"},
                "end": {"type": "string", "format": "date"},
                "lookback": {"type": "integer", "minimum": 32, "maximum": 2048, "default": 64},
                "horizon": {"type": "integer", "minimum": 1, "maximum": 120, "default": 5},
                "stride": {"type": "integer", "minimum": 1, "maximum": 8000, "default": 5},
                "buy_threshold_bps": {"type": "number", "minimum": 0, "maximum": 10000},
                "sell_threshold_bps": {"type": "number", "minimum": 0, "maximum": 10000},
                "strategy": {"$ref": "#/components/schemas/StrategySettings"},
            },
            "required": ["symbol", "source", "model_keys", "start", "end"],
        },
        "IndicatorRequest": {
            "type": "object",
            "properties": {
                "settings": {
                    "type": "object",
                    "properties": {
                        "bollinger_period": {"type": "integer", "minimum": 2, "maximum": 200, "default": 20},
                        "bollinger_deviations": {"type": "number", "exclusiveMinimum": 0, "maximum": 10, "default": 2},
                        "macd_fast": {"type": "integer", "minimum": 1, "maximum": 200, "default": 12},
                        "macd_slow": {"type": "integer", "minimum": 2, "maximum": 200, "default": 26},
                        "macd_signal": {"type": "integer", "minimum": 1, "maximum": 200, "default": 9},
                    },
                },
                "closes": {"type": "array", "items": {"type": "number"}, "minItems": 1, "maxItems": 8000},
                "warmup": {"type": "array", "items": {"type": "number"}, "maxItems": 1000},
            },
            "required": ["settings", "closes"],
        },
        "ForecastRun": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "pattern": ID_PATTERN},
                "state": {"type": "string", "enum": RUN_STATES},
                "request": {"type": "object"},
                "chart_url": {"type": "string"},
                "result": {
                    "type": "object",
                    "nullable": True,
                    "description": "Forecast result: cutoff, model metadata, history, forecast, signal, and score.",
                },
                "error": {"type": "string", "nullable": True},
            },
        },
        "Job": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "pattern": ID_PATTERN},
                "kind": {"type": "string", "enum": ["comparison", "backtest", "finetune"]},
                "request": {"type": "object"},
                "state": {"type": "string", "enum": JOB_STATES},
                "progress": {"type": "object", "nullable": True},
                "result": {"type": "object", "nullable": True},
                "error": {"type": "string", "nullable": True},
            },
        },
        "ModelPublication": {
            "type": "object",
            "properties": {"published": {"type": "boolean"}},
            "required": ["published"],
        },
    }

    paths = {
        "/api/research/health": {
            "get": {
                "tags": ["Service"],
                "summary": "Health check",
                "description": "Lightweight readiness probe for the REST service.",
                "responses": {"200": _json("Service is up.", {"type": "object", "properties": {"status": {"type": "string"}}})},
            }
        },
        "/api/research/config": {
            "get": {
                "tags": ["Service"],
                "summary": "Dashboard configuration",
                "description": "Returns sources, intervals, available models, defaults, and Alpaca/TimesFM availability.",
                "responses": {"200": _json("Configuration and model catalog.")},
            }
        },
        "/api/research/openapi.json": {
            "get": {
                "tags": ["Service"],
                "summary": "OpenAPI document",
                "description": "Machine-readable OpenAPI 3.1 description of this API.",
                "responses": {"200": _json("OpenAPI 3.1 document.")},
            }
        },
        "/api/research/docs": {
            "get": {
                "tags": ["Service"],
                "summary": "API documentation page",
                "description": "Self-contained HTML reference rendered from the OpenAPI document.",
                "responses": {"200": {"description": "HTML documentation page.", "content": {"text/html": {}}}},
            }
        },
        "/api/research/symbols": {
            "get": {
                "tags": ["Market data"],
                "summary": "Search supported demo symbols",
                "parameters": [_query("q", {"type": "string"}, "Case-insensitive ticker or company search.")],
                "responses": {"200": _json("Up to 12 matching symbols.")},
            }
        },
        "/api/research/history": {
            "get": {
                "tags": ["Market data"],
                "summary": "Load OHLCV history and indicators",
                "parameters": [
                    *_selection_parameters(),
                    _query("start", {"type": "string", "format": "date"}, "First requested date.", True),
                    _query("end", {"type": "string", "format": "date"}, "Last requested date.", True),
                    _query("total_intervals", {"type": "integer", "minimum": 1, "maximum": 8000},
                           "Number of latest bars to return (non-CSV sources)."),
                    _query("include_indicator_warmup", {"type": "boolean", "default": False}),
                ],
                "responses": {
                    "200": _json("Coverage, stats, bars, indicators, and optional events."),
                    **_common_errors(),
                },
            }
        },
        "/api/research/history-range": {
            "get": {
                "tags": ["Market data"],
                "summary": "Suggest a start date for a bar budget",
                "parameters": [
                    _query("interval", {"type": "string", "enum": INTERVALS}, "Bar interval.", True),
                    _query("end", {"type": "string", "format": "date"}, "End date.", True),
                    _query("source", {"type": "string", "enum": ["alpaca", "demo"], "default": "alpaca"}),
                    _query("total_intervals", {"type": "integer", "minimum": 1, "maximum": 8000}),
                ],
                "responses": {"200": _json("Suggested start date.", {"type": "object", "properties": {"start": {"type": "string", "format": "date"}}}), **_common_errors(not_found=False)},
            }
        },
        "/api/research/indicators": {
            "post": {
                "tags": ["Market data"],
                "summary": "Compute MACD and Bollinger Bands",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/IndicatorRequest"}}}},
                "responses": {"200": _json("Indicator series aligned to closes."), **_common_errors(not_found=False)},
            }
        },
        "/api/research/uploads": {
            "post": {
                "tags": ["Market data"],
                "summary": "Upload a CSV dataset",
                "description": "Multipart form with file, symbol, and interval fields. Maximum file size is 5 MB.",
                "requestBody": {
                    "required": True,
                    "content": {"multipart/form-data": {"schema": {
                        "type": "object",
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            "symbol": {"type": "string"},
                            "interval": {"type": "string", "enum": INTERVALS},
                        },
                        "required": ["file", "symbol", "interval"],
                    }}},
                },
                "responses": {"201": _json("Dataset metadata including dataset_id."), **_common_errors(not_found=False, too_large=True)},
            }
        },
        "/api/research/forecasts": {
            "post": {
                "tags": ["Forecasts"],
                "summary": "Queue a forecast run",
                "description": "Returns immediately with a queued run. Poll /forecasts/{run_id} until state is completed or failed. Identical replay requests deduplicate to the same run ID.",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ForecastRequest"}}}},
                "responses": {"202": _json("Queued run.", {"$ref": "#/components/schemas/ForecastRun"}), **_common_errors()},
            },
            "get": {
                "tags": ["Forecasts"],
                "summary": "List recent forecast runs",
                "responses": {"200": _json("Up to 12 recent runs with id, request summary, and state.")},
            },
        },
        "/api/research/forecasts/availability": {
            "post": {
                "tags": ["Forecasts"],
                "summary": "Check forecast input availability",
                "description": "Reports available_bars, minimum_bars, and a suggested_cutoff without queuing a run.",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ForecastRequest"}}}},
                "responses": {"200": _json("Availability result."), **_common_errors(not_found=False)},
            }
        },
        "/api/research/forecasts/{run_id}": {
            "get": {
                "tags": ["Forecasts"],
                "summary": "Get a forecast run",
                "parameters": [_path("run_id", "32-character hex run ID.")],
                "responses": {"200": _json("Run state and result.", {"$ref": "#/components/schemas/ForecastRun"}), **_common_errors()},
            }
        },
        "/api/research/forecasts/{run_id}/summary.json": {
            "get": {
                "tags": ["Forecasts"],
                "summary": "Download forecast summary JSON",
                "parameters": [_path("run_id")],
                "responses": {"200": _json("Model and baseline summary rows."), **_common_errors()},
            }
        },
        "/api/research/forecasts/{run_id}/summary.csv": {
            "get": {
                "tags": ["Forecasts"],
                "summary": "Download forecast summary CSV",
                "parameters": [_path("run_id")],
                "responses": {"200": {"description": "CSV summary.", "content": {"text/csv": {}}}, **_common_errors()},
            }
        },
        "/api/research/forecasts/{run_id}/predictions.csv": {
            "get": {
                "tags": ["Forecasts"],
                "summary": "Download forecast predictions CSV",
                "parameters": [_path("run_id"), _query("include_history", {"type": "boolean"}, "Include input history rows.")],
                "responses": {"200": {"description": "CSV predictions.", "content": {"text/csv": {}}}, **_common_errors()},
            }
        },
        "/api/research/forecasts/{run_id}/settings.json": {
            "get": {
                "tags": ["Forecasts"],
                "summary": "Download forecast settings JSON",
                "parameters": [_path("run_id")],
                "responses": {"200": _json("Reproducible request settings."), **_common_errors()},
            }
        },
        "/api/research/jobs": {
            "get": {
                "tags": ["Jobs"],
                "summary": "List recent jobs",
                "parameters": [_query("kind", {"type": "string", "enum": ["comparison", "backtest", "finetune"]})],
                "responses": {"200": _json("Up to 15 recent jobs.")},
            }
        },
        "/api/research/jobs/comparison": {
            "post": {
                "tags": ["Jobs"],
                "summary": "Queue a multi-model comparison",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ComparisonRequest"}}}},
                "responses": {"202": _json("Queued comparison job.", {"$ref": "#/components/schemas/Job"}), **_common_errors()},
            }
        },
        "/api/research/jobs/backtest": {
            "post": {
                "tags": ["Jobs"],
                "summary": "Queue a walk-forward backtest",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/BacktestRequest"}}}},
                "responses": {"202": _json("Queued backtest job.", {"$ref": "#/components/schemas/Job"}), **_common_errors()},
            }
        },
        "/api/research/jobs/finetune": {
            "post": {
                "tags": ["Jobs"],
                "summary": "Queue a fine-tuning job",
                "description": "Fine-tunes a Kronos checkpoint on the selected range and registers it as an unpublished tuned model.",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object"}}}},
                "responses": {"202": _json("Queued fine-tune job.", {"$ref": "#/components/schemas/Job"}), **_common_errors()},
            }
        },
        "/api/research/jobs/{job_id}": {
            "get": {
                "tags": ["Jobs"],
                "summary": "Get a job",
                "parameters": [_path("job_id", "32-character hex job ID.")],
                "responses": {"200": _json("Job state, progress, and result.", {"$ref": "#/components/schemas/Job"}), **_common_errors()},
            }
        },
        "/api/research/jobs/{job_id}/cancel": {
            "post": {
                "tags": ["Jobs"],
                "summary": "Cancel a queued or running job",
                "parameters": [_path("job_id")],
                "responses": {"200": _json("Updated job.", {"$ref": "#/components/schemas/Job"}), **_common_errors()},
            }
        },
        "/api/research/jobs/{job_id}/retry": {
            "post": {
                "tags": ["Jobs"],
                "summary": "Retry failed models in a comparison",
                "parameters": [_path("job_id")],
                "responses": {"202": _json("Requeued comparison job.", {"$ref": "#/components/schemas/Job"}), **_common_errors(conflict=True)},
            }
        },
        "/api/research/jobs/{job_id}/predictions.csv": {
            "get": {
                "tags": ["Jobs"],
                "summary": "Download job predictions CSV",
                "parameters": [_path("job_id")],
                "responses": {"200": {"description": "CSV predictions.", "content": {"text/csv": {}}}, **_common_errors()},
            }
        },
        "/api/research/jobs/{job_id}/summary.csv": {
            "get": {
                "tags": ["Jobs"],
                "summary": "Download job summary CSV",
                "parameters": [_path("job_id")],
                "responses": {"200": {"description": "CSV summary.", "content": {"text/csv": {}}}, **_common_errors()},
            }
        },
        "/api/research/jobs/{job_id}/summary.json": {
            "get": {
                "tags": ["Jobs"],
                "summary": "Download job summary JSON",
                "parameters": [_path("job_id")],
                "responses": {"200": _json("Summary rows."), **_common_errors()},
            }
        },
        "/api/research/jobs/{job_id}/settings.json": {
            "get": {
                "tags": ["Jobs"],
                "summary": "Download job settings JSON",
                "parameters": [_path("job_id")],
                "responses": {"200": _json("Reproducible job settings."), **_common_errors()},
            }
        },
        "/api/research/jobs/{job_id}/signal-summary.csv": {
            "get": {
                "tags": ["Jobs"],
                "summary": "Download backtest signal summary CSV",
                "parameters": [_path("job_id")],
                "responses": {"200": {"description": "CSV signal summary.", "content": {"text/csv": {}}}, **_common_errors()},
            }
        },
        "/api/research/jobs/{job_id}/report.json": {
            "get": {
                "tags": ["Jobs"],
                "summary": "Download full job report JSON",
                "parameters": [_path("job_id")],
                "responses": {"200": _json("Full job report."), **_common_errors()},
            }
        },
        "/api/research/finetune-preview": {
            "post": {
                "tags": ["Jobs"],
                "summary": "Preview fine-tuning split sizes",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"type": "object"}}}},
                "responses": {"200": _json("Train/validation bar and window counts."), **_common_errors(not_found=False)},
            }
        },
        "/api/research/finetune-test-range": {
            "get": {
                "tags": ["Jobs"],
                "summary": "Suggest a held-out test range",
                "parameters": [
                    *_selection_parameters(),
                    _query("validation_end", {"type": "string", "format": "date"}, None, True),
                    _query("horizon", {"type": "integer", "minimum": 1, "maximum": 120}, None, True),
                ],
                "responses": {"200": _json("Suggested test start and end dates."), **_common_errors(not_found=False)},
            }
        },
        "/api/research/models": {
            "get": {
                "tags": ["Models"],
                "summary": "List fine-tuned model registry",
                "responses": {"200": _json("Fine-tuned model metadata and publication state.")},
            }
        },
        "/api/research/models/{model_key}": {
            "get": {
                "tags": ["Models"],
                "summary": "Get a fine-tuned model",
                "parameters": [_path("model_key", "tuned-<32 hex> key.")],
                "responses": {"200": _json("Model metadata."), **_common_errors()},
            },
            "patch": {
                "tags": ["Models"],
                "summary": "Publish or unpublish a fine-tuned model",
                "parameters": [_path("model_key")],
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ModelPublication"}}}},
                "responses": {"200": _json("Updated model metadata."), **_common_errors()},
            },
            "delete": {
                "tags": ["Models"],
                "summary": "Delete a fine-tuned model",
                "parameters": [_path("model_key")],
                "responses": {"200": _json("Deletion result."), **_common_errors(conflict=True)},
            },
        },
        "/api/research/models/defaults": {
            "get": {
                "tags": ["Models"],
                "summary": "Get default model selection",
                "description": "Returns the persisted default model keys, GPU availability, and recommended defaults for the current hardware.",
                "responses": {"200": _json("Default model configuration.", {"$ref": "#/components/schemas/DefaultModels"})},
            },
            "put": {
                "tags": ["Models"],
                "summary": "Save default model selection",
                "description": "Persists the chosen default model keys to models/models-config.yaml.",
                "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/DefaultModelsRequest"}}}},
                "responses": {"200": _json("Updated default model configuration.", {"$ref": "#/components/schemas/DefaultModels"}), **_common_errors()},
            },
        },
    }

    return {
        "openapi": "3.1.0",
        "info": {
            "title": API_TITLE,
            "version": API_VERSION,
            "description": (
                "Local stock-forecast API backing the Forecast Anything WebUI and MCP adapter. "
                "The service accepts browser requests only from localhost/127.0.0.1. "
                f"Sources: {', '.join(f'{key} ({value})' for key, value in SOURCE_LABELS.items())}. "
                "Demo prices are synthetic."
            ),
        },
        "servers": [{"url": "http://127.0.0.1:7070", "description": "Local Forecast Anything WebUI"}],
        "tags": [
            {"name": "Service", "description": "Configuration, health, and API metadata."},
            {"name": "Market data", "description": "History, indicators, symbols, and CSV uploads."},
            {"name": "Forecasts", "description": "Single-model forecast runs and exports."},
            {"name": "Jobs", "description": "Comparisons, backtests, fine-tuning, and exports."},
            {"name": "Models", "description": "Fine-tuned model registry and publication."},
        ],
        "paths": paths,
        "components": {"schemas": schemas},
    }
