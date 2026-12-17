"use strict";

const byId = id => document.getElementById(id);
const form = byId("series-form");
const {kind, section, jobId} = document.body.dataset;
const forecastPage = kind === "series";
const trainingPage = kind === "series-finetune";
const pageURL = "/research/time-series" + (forecastPage ? "" : trainingPage ? "/finetune" : "/backtest");
const pageParams = new URLSearchParams(location.search);
const datasetStorage = "forecast-anything.series.selection";
const dateFields = ["cutoff", "start", "end", "train_start", "train_end", "validation_end", "test_start", "test_end"];
const numericFields = ["lookback", "horizon", "stride", "seasonal_period", "epochs", "batch_size", "learning_rate", "seed"];
const modelPicker = byId("series-models");
const extraModels = byId("series-extra-models");
const maxForecastModels = 6;
const baseModel = "timesfm-3.0";
const field = key => form.elements.namedItem(key);
const number = new Intl.NumberFormat("en-US", {maximumFractionDigits: 4});
const percentage = new Intl.NumberFormat("en-US", {style: "percent", maximumFractionDigits: 1});
let dataset;
let job;
let trainingAvailable = false;
let running = false;
let previewReady = false;
let suggestedDates;
let trainingPreviewTimer;
let trainingPreviewRequest;
let trainingPreviewVersion = 0;
let uploadVersion = 0;
let previewVersion = 0;
let chartView;
const seriesPlot = byId("series-chart");
const heightControl = byId("series-height");

bindChartHeight(heightControl, () => {
  if (seriesPlot._fullLayout) Plotly.relayout(seriesPlot, {height: heightControl.valueAsNumber});
});
for (const button of document.querySelectorAll('[data-zoom-chart="series-chart"]')) {
  button.addEventListener("click", () => {
    if (!chartView?.fullRange) return;
    const action = button.dataset.zoom;
    if (button.dataset.zoomAxis !== "value") return zoomChart(seriesPlot, action, chartView.fullRange);
    if (action !== "fit") return zoomChartValues(seriesPlot, action);
    const options = fitValueOptions(seriesPlot);
    if (options["yaxis.range"]) return Plotly.relayout(seriesPlot, options);
  });
}

async function api(path, options) {
  const response = await fetch("/api/research/" + path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "The request failed.");
  return result;
}

function send(path, query, signal) {
  return api(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(query), signal});
}

function message(text, error = false) {
  const status = byId("series-status");
  status.textContent = text;
  status.classList.toggle("error", error);
}

function updateControls() {
  byId("series-fields").disabled = byId("series-settings").disabled = !dataset || running;
  byId("series-file").disabled = running;
  const canRun = trainingPage ? trainingAvailable : selectedModels().length > 0;
  byId("run-series").disabled = !dataset || !canRun || !previewReady || running;
}

function syncMode() {
  if (trainingPage) {
    for (const key of ["test_start", "test_end"]) {
      const enabled = field("link_backtest").checked;
      field(key).parentElement.hidden = !enabled;
      field(key).disabled = !enabled;
      field(key).required = enabled;
    }
    byId("run-series").textContent = field("link_backtest").checked ? "Fine-tune and backtest" : "Start fine-tuning";
  }
  if (!forecastPage) return;
  const replay = field("mode").value === "replay";
  byId("series-cutoff").hidden = !replay;
  field("cutoff").disabled = !replay;
  field("cutoff").required = replay;
}

function table(id, columns, rows) {
  const element = document.createElement("table");
  const heading = element.createTHead().insertRow();
  for (const title of columns) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = title;
    heading.append(cell);
  }
  const body = element.createTBody();
  for (const cells of rows) {
    const row = body.insertRow();
    for (const value of cells) row.insertCell().textContent = value;
  }
  byId(id).replaceChildren(element);
}

function useDataset(value) {
  dataset = value;
  for (const name of ["timestamp_column", "value_column"]) {
    field(name).replaceChildren(...value.columns.map(key => new Option(key, key)));
  }
  field("timestamp_column").value = value.columns.find(key => /^(timestamp|date|time|datetime)$/i.test(key)) || value.columns[0];
  field("value_column").value = value.columns.find(key => key !== field("timestamp_column").value);
  table("series-preview-table", value.columns, value.preview);
  byId("series-preview").hidden = false;
  updateControls();
}

function selection() {
  return {dataset_id: dataset.dataset_id, timestamp_column: field("timestamp_column").value,
    value_column: field("value_column").value, cadence: field("cadence").value, missing: field("missing").value};
}

function applyRequest(request) {
  for (const [key, value] of Object.entries(request)) {
    if (!field(key) || value == null || key === "model_key" || key === "model_keys") continue;
    field(key).value = dateFields.includes(key) ? new Date(value).toISOString().slice(0, 19) : value;
  }
  if (trainingPage) field("link_backtest").checked = Boolean(request.test_start);
  syncMode();
}

function selectedModels() {
  const selected = Array.from(modelPicker.selectedOptions).filter(option => !option.disabled).map(option => option.value);
  if (!forecastPage || !selected.length) return selected;
  return [...selected, ...Array.from(extraModels.querySelectorAll("input:checked:enabled"), input => input.value)];
}

function syncForecastModels() {
  const inputs = Array.from(extraModels.querySelectorAll("input"));
  for (const input of inputs) {
    input.parentElement.hidden = input.value === modelPicker.value;
    if (input.parentElement.hidden || input.dataset.unavailable) input.checked = false;
    input.disabled = Boolean(input.dataset.unavailable);
  }
  const count = selectedModels().length;
  for (const input of inputs) input.disabled ||= !input.checked && count >= maxForecastModels;
  byId("series-model-selection").textContent = inputs.filter(input => !input.dataset.unavailable).length > 1
    ? `${count} of ${maxForecastModels} models selected`
    : "Enable another compatible model to compare forecasts.";
  updateControls();
}

function setModels(models, savedModels) {
  const requested = savedModels || selectedModels();
  const selectable = models.filter(model => !model.unavailable);
  const selected = requested.filter(key => selectable.some(model => model.key === key));
  if (!selected.length && !savedModels && selectable.length) selected.push(selectable[0].key);
  const name = model => model.name + (model.runtime ? " · " + model.runtime.toUpperCase() : "")
    + (model.horizon ? ` · up to ${model.horizon} steps` : "");
  modelPicker.replaceChildren(...models.map(model => {
    const option = new Option(name(model) + (model.unavailable ? " · unavailable" : ""), model.key, false,
      forecastPage ? model.key === selected[0] : selected.includes(model.key));
    option.disabled = Boolean(model.unavailable);
    option.title = model.unavailable || "";
    return option;
  }));
  if (!selected.length) modelPicker.selectedIndex = -1;
  const reasons = [...new Set(models.map(model => model.unavailable).filter(Boolean))];
  byId("timesfm-availability").textContent = reasons.join(" ");
  if (!forecastPage) return;
  extraModels.replaceChildren(...models.map(model => {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = model.key;
    input.checked = selected.slice(1).includes(model.key);
    if (model.unavailable) {
      input.dataset.unavailable = "true";
      label.title = model.unavailable;
    }
    label.append(input, name(model));
    return label;
  }));
  if (selected.length > 1) byId("series-compare").open = true;
  syncForecastModels();
}

if (forecastPage) {
  modelPicker.addEventListener("change", syncForecastModels);
  extraModels.addEventListener("change", syncForecastModels);
} else if (modelPicker) {
  modelPicker.addEventListener("change", updateControls);
}

function queryFromForm() {
  const query = selection();
  for (const key of numericFields) {
    const input = field(key);
    if (input && input.value !== "") query[key] = input.valueAsNumber;
  }
  for (const key of dateFields) {
    const input = field(key);
    if (input && !input.disabled && input.value) query[key] = new Date(input.value + "Z").toISOString();
  }
  if (forecastPage) {
    const models = selectedModels();
    Object.assign(query, {mode: field("mode").value, model_key: models[0]});
    if (models.length > 1) query.model_keys = models;
  }
  else if (trainingPage) Object.assign(query, {name: field("name").value, source_path: field("source_path").value || null});
  else query.model_keys = selectedModels();
  return query;
}

function setSuggestedDates() {
  for (const [key, date] of Object.entries(suggestedDates || {})) {
    if (field(key)) field(key).value = date.slice(0, 19);
  }
}

function trainingPreviewMessage(text, error = false) {
  const details = byId("series-training-preview");
  details.textContent = text;
  details.classList.toggle("error", error);
}

function showTrainingCounts(counts) {
  const shown = (used, total) => used === total ? number.format(used) : `${number.format(used)} of ${number.format(total)}`;
  const parts = [`${shown(counts.train_windows, counts.available_train_windows)} training windows`,
    `${shown(counts.validation_windows, counts.available_validation_windows)} validation windows`];
  if (counts.test_windows != null) parts.push(`${number.format(counts.test_windows)} held-out windows`);
  if (!counts.ready) parts.push(counts.issue);
  trainingPreviewMessage(parts.join(" · "), !counts.ready);
}

async function refreshTrainingPreview() {
  if (!trainingPage || !dataset || !previewReady || running) return;
  const version = ++trainingPreviewVersion;
  trainingPreviewRequest?.abort();
  if (!form.checkValidity()) {
    trainingPreviewMessage("Complete the training settings to check usable windows.");
    return;
  }
  trainingPreviewMessage("Checking training windows…");
  trainingPreviewRequest = new AbortController();
  try {
    const counts = await send("series/training-preview", queryFromForm(), trainingPreviewRequest.signal);
    if (version === trainingPreviewVersion && !running) showTrainingCounts(counts);
  } catch (error) {
    if (version === trainingPreviewVersion && !running && error.name !== "AbortError") {
      trainingPreviewMessage(error.message, true);
    }
  }
}

async function refreshPreview(suggestDates = true, savedModels) {
  if (!dataset) return;
  const version = ++previewVersion;
  ++trainingPreviewVersion;
  previewReady = false;
  updateControls();
  const details = byId("series-coverage");
  details.textContent = "Checking cadence…";
  try {
    const settings = selection();
    const [value, models] = await Promise.all([send("series/preview", settings),
      modelPicker ? send("series/models", settings) : Promise.resolve(null)]);
    if (version !== previewVersion) return;
    sessionStorage.setItem(datasetStorage, JSON.stringify(settings));
    details.textContent = `${value.name} · Cadence ${value.cadence} · ${number.format(value.rows)} time steps · ${number.format(value.missing)} missing`;
    suggestedDates = {cutoff: value.suggested_cutoff, start: value.suggested_test_start, end: value.end,
      train_start: value.start, train_end: value.suggested_train_end, validation_end: value.suggested_cutoff,
      test_start: value.suggested_test_start, test_end: value.end};
    if (suggestDates) setSuggestedDates();
    if (models) setModels(models, savedModels);
    previewReady = true;
    await refreshTrainingPreview();
  } catch (error) {
    if (version === previewVersion) details.textContent = error.message;
  } finally {
    if (version === previewVersion) updateControls();
  }
}

byId("series-file").addEventListener("change", async event => {
  const file = event.target.files[0];
  if (!file) return;
  const version = ++uploadVersion;
  ++previewVersion;
  ++trainingPreviewVersion;
  previewReady = false;
  dataset = null;
  updateControls();
  message("Reading CSV…");
  const body = new FormData();
  body.append("file", file);
  try {
    const value = await api("series/datasets", {method: "POST", body});
    if (uploadVersion !== version) return;
    useDataset(value);
    message("");
    await refreshPreview();
  } catch (error) {
    if (uploadVersion === version) message(error.message, true);
  }
});

for (const name of ["timestamp_column", "value_column", "cadence", "missing"]) {
  field(name).addEventListener("change", () => refreshPreview());
}
field("mode")?.addEventListener("change", syncMode);
if (trainingPage) {
  byId("series-settings").addEventListener("change", event => {
    if (event.target.name === "link_backtest") syncMode();
    clearTimeout(trainingPreviewTimer);
    trainingPreviewRequest?.abort();
    trainingPreviewTimer = setTimeout(refreshTrainingPreview, 250);
  });
  byId("series-reset-dates").addEventListener("click", () => {
    const status = byId("series-status");
    if (status.classList.contains("error")) message("");
    setSuggestedDates();
    clearTimeout(trainingPreviewTimer);
    refreshTrainingPreview();
  });
}

function trace(name, points, value, color, dash = "solid") {
  return {name, x: points.map(point => point.timestamp), y: points.map(point => point[value]),
    type: "scatter", mode: "lines", line: {color, dash}};
}

const colors = ["#c3b5ff", "#86d7ff", "#ef9cb6", "#f7ae6a", "#93dcad", "#ffdee0"];
const format = x => x == null ? "—" : number.format(x);
const formatCoverage = x => x == null ? "—" : percentage.format(x);

function addBand(traces, points, color, label = "P10–P90", group) {
  const lower = trace("P10", points, "p10", "transparent");
  const upper = trace(label, points, "p90", "transparent");
  traces.push({...lower, hoverinfo: "skip", showlegend: false, legendgroup: group},
    {...upper, fill: "tonexty", fillcolor: color, hoverinfo: "skip", showlegend: !group, legendgroup: group});
}

function chart(result) {
  let traces;
  let xTitle = "Time (UTC)";
  let yTitle = result.target;
  if (trainingPage) {
    const curve = result.training_curve.map(row => ({...row, timestamp: row.epoch}));
    traces = [trace("Training", curve, "train_loss", colors[0]), trace("Validation", curve, "validation_loss", "#ffd18e")];
    xTitle = "Epoch";
    yTitle = "Normalized pinball loss";
  } else if (forecastPage) {
    const models = result.models || [result];
    const points = models[0].forecast;
    traces = [trace("History", result.history, "value", "#65dfa7"), trace("Last-value baseline", points, "baseline", "#a4b3c3", "dot")];
    if (models[0].metrics.scored) traces.push(trace("Observed after cutoff", points, "actual", "#ffd18e"));
    for (const [i, model] of models.entries()) {
      const label = model.model_name || "TimesFM median";
      const group = models.length > 1 ? model.model : undefined;
      if (byId("prediction-band").checked) {
        const color = colors[i].slice(1).match(/../g).map(value => parseInt(value, 16));
        addBand(traces, model.forecast, `rgba(${color.join(",")},.16)`, label + " P10–P90", group);
      }
      const line = trace(label, [result.history.at(-1), ...model.forecast], "value", colors[i], "dash");
      traces.push({...line, legendgroup: group});
    }
  } else {
    const lead = Number(byId("series-lead").value);
    const leadPoints = model => model.predictions.filter(point => point.lead === lead);
    const points = leadPoints(result.models[0]);
    traces = [trace("Observed", points, "actual", "#ffd18e"), trace("Last-value baseline", points, "baseline", "#a4b3c3", "dot")];
    if (points.some(point => point.seasonal != null)) traces.push(trace("Seasonal baseline", points, "seasonal", "#65dfa7", "dot"));
    for (const [i, model] of result.models.entries()) {
      const predictions = leadPoints(model);
      if (byId("prediction-band").checked) addBand(traces, predictions, colors[i] + "26", model.name + " P10–P90");
      traces.push(trace(model.name, predictions, "forecast", colors[i]));
    }
  }
  const theme = getComputedStyle(document.documentElement);
  if (chartView?.id !== job.id) chartView = {id: job.id, fullRange: null};
  const view = chartView;
  seriesPlot.replayRender = Plotly.react(seriesPlot, traces, {
    height: heightControl.valueAsNumber, paper_bgcolor: theme.getPropertyValue("--surface"),
    plot_bgcolor: theme.getPropertyValue("--surface"),
    font: {color: theme.getPropertyValue("--text")}, margin: {l: 68, r: 18, t: 32, b: 55},
    xaxis: {type: trainingPage ? "linear" : "date", title: {text: xTitle}}, yaxis: {title: {text: yTitle}},
    legend: {orientation: "h"}, hovermode: "x unified", uirevision: job.id,
  }, {responsive: true, displaylogo: false, scrollZoom: true}).then(() => {
    if (chartView === view && !view.fullRange) view.fullRange = seriesPlot._fullLayout.xaxis.range.slice();
  });
}

function statEntries(entries) {
  byId("series-metrics").replaceChildren(...entries.map(([label, text]) => {
    const entry = document.createElement("div");
    const term = document.createElement("dt");
    term.textContent = label;
    const value = document.createElement("dd");
    value.textContent = text;
    entry.append(term, value);
    return entry;
  }));
}

function seriesModelLinks(model) {
  const params = new URLSearchParams({from: model.revision, model: model.key});
  return [
    ["Open training run", "/research/time-series/finetune/" + encodeURIComponent(model.revision)],
    ...(model.published ? [
      ["Forecast", "/research/time-series?" + params],
      ["Backtest", "/research/time-series/backtest?" + params],
    ] : []),
  ];
}

function showRegisteredModel() {
  const model = registry.get(job?.result?.model_key);
  const manage = byId("series-tuned-manage");
  manage.hidden = !model;
  manage.onclick = () => registry.reveal(model.key);
  const forecast = byId("series-tuned-forecast");
  forecast.hidden = !model?.published;
  if (model?.published) forecast.href = seriesModelLinks(model)[1][1];
}

const registry = trainingPage ? modelRegistry(api, "series/models", seriesModelLinks, showRegisteredModel) : null;

function showResult(value) {
  const result = value.result;
  if (!result || (!trainingPage && value.state !== "completed")) return;
  byId("series-result").hidden = false;
  byId("series-result-title").textContent = (trainingPage && result.model_name) || (result.dataset ? result.target + " · " + result.dataset : "Training progress");
  byId("series-saved").href = pageURL + "/" + value.id;
  if (trainingPage) {
    const curve = result.training_curve;
    const best = curve.reduce((a, b) => a.validation_loss <= b.validation_loss ? a : b);
    const entries = [["Epochs completed", `${curve.at(-1).epoch} of ${value.request.epochs}`],
      ["Lowest validation loss", format(best.validation_loss)], ["Best epoch", best.epoch]];
    if (result.windows) entries.push(["Training windows", result.windows.train_windows],
      ["Validation windows", result.windows.validation_windows]);
    statEntries(entries);
    table("series-values", ["Epoch", "Training loss", "Validation loss"],
      curve.map(row => [row.epoch, format(row.train_loss), format(row.validation_loss)]));
    showRegisteredModel();
    const childLink = byId("series-linked-backtest");
    childLink.hidden = !result.backtest_id;
    if (result.backtest_id) childLink.href = "/research/time-series/backtest/" + result.backtest_id;
  } else {
    const download = byId("series-download");
    download.href = "/api/research/jobs/" + encodeURIComponent(value.id) + "/predictions.csv";
    download.hidden = false;
    if (forecastPage) {
      const historyDownload = byId("series-download-history");
      historyDownload.href = download.href + "?include_history=1";
      historyDownload.hidden = false;
      const models = result.models || [result];
      const comparison = models.length > 1;
      const wideDownload = byId("series-download-wide");
      wideDownload.href = download.href + "?layout=wide";
      wideDownload.hidden = !comparison;
      const summaryDownload = byId("series-download-summary");
      const replay = value.request.mode === "replay";
      const path = "jobs/" + encodeURIComponent(value.id);
      summaryDownload.href = "/api/research/" + path + "/summary.csv";
      summaryDownload.hidden = !replay;
      showReplaySummary(api, replay ? path : null, format, {includeCoverage: true, mainChart: seriesPlot});
      const shared = models[0];
      const entries = [["Forecast steps", shared.forecast.length]];
      if (comparison) entries.push(["Models", models.length]);
      if (replay && shared.metrics.scored) entries.push(["Baseline MAE", format(shared.metrics.baseline_mae)]);
      statEntries(entries);
      table("series-values", [...(comparison ? ["Model"] : []), "Time (UTC)", "Forecast", "P10", "P90", "Observed"],
        models.flatMap(model => model.forecast.map(point => [...(comparison ? [model.model_name] : []),
          point.timestamp, format(point.value), format(point.p10), format(point.p90), format(point.actual)])));
    } else {
      byId("series-report").href = "/api/research/jobs/" + value.id + "/report.json";
      byId("series-lead").replaceChildren(...Array.from({length: value.request.horizon}, (_, i) => new Option(i + 1)));
      statEntries([["Rolling windows", result.windows], ["Models", result.models.length]]);
      const seasonal = value.request.seasonal_period != null;
      const columns = ["Scored", "MAE", "RMSE", "Bias", "Last-value MAE", "Last-value RMSE", "P10–P90 coverage", "Interval width"];
      if (seasonal) columns.push("Seasonal scored", "Seasonal MAE", "Seasonal RMSE", "Model MAE (seasonal rows)", "Model RMSE (seasonal rows)");
      function cells(row) {
        const stats = [row.scored, format(row.mae), format(row.rmse), format(row.bias), format(row.baseline_mae),
          format(row.baseline_rmse), formatCoverage(row.coverage), format(row.interval_width)];
        if (seasonal) stats.push(row.seasonal_scored ?? 0, format(row.seasonal_mae), format(row.seasonal_rmse),
          format(row.seasonal_model_mae), format(row.seasonal_model_rmse));
        return stats;
      }
      byId("series-summary").hidden = false;
      table("series-summary", ["Model", ...columns], result.models.map(model => [model.name, ...cells(model.summary)]));
      table("series-values", ["Model", "Lead", ...columns], result.models.flatMap(model =>
        model.metrics.map(row => [model.name, row.lead, ...cells(row)])));
    }
  }
  chart(result);
}

byId("prediction-band")?.addEventListener("change", () => { if (job?.result) chart(job.result); });
byId("series-lead")?.addEventListener("change", () => { if (job?.result) chart(job.result); });
byId("cancel-series").addEventListener("click", async () => {
  if (!job) return;
  try { await send("jobs/" + job.id + "/cancel", {}); }
  catch (error) { message(error.message, true); }
});

async function follow(value) {
  for (;;) {
    job = value;
    const pending = ["queued", "running"].includes(value.state);
    running = pending;
    updateControls();
    byId("series-progress").hidden = byId("cancel-series").hidden = !pending;
    const bar = byId("series-progress");
    const progress = value.progress;
    let progressMessage = progress?.message || section + " queued…";
    if (progress?.total > 0) {
      bar.max = progress.total;
      bar.value = progress.done;
      if (progress.unit) progressMessage += ` · ${number.format(progress.done)} of ${number.format(progress.total)} ${progress.unit}`;
    } else {
      bar.removeAttribute("value");
    }
    bar.setAttribute("aria-valuetext", progressMessage);
    message(value.error || (pending ? progressMessage
      : value.state === "completed" ? section + " complete" : section + " cancelled."), value.state === "failed");
    if (trainingPage && value.state === "completed") await registry.refresh();
    showResult(value);
    if (!pending) return;
    await new Promise(resolve => setTimeout(resolve, 850));
    value = await api("jobs/" + value.id);
  }
}

async function refreshRecent() {
  const recent = await api("jobs?kind=" + kind);
  byId("series-recent").replaceChildren(new Option("Choose a run", ""), ...recent.map(item =>
    new Option([item.request.name || item.request.value_column, item.request.mode, item.state].filter(Boolean).join(" · "), item.id)));
}

byId("series-recent").addEventListener("change", event => {
  if (event.target.value) location.assign(pageURL + "/" + encodeURIComponent(event.target.value));
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (!dataset || !previewReady || running || (trainingPage ? !trainingAvailable : !selectedModels().length)) return;
  const query = queryFromForm();
  running = true;
  updateControls();
  byId("series-result").hidden = true;
  if (forecastPage) {
    showReplaySummary(api, null, format);
    for (const id of ["series-download", "series-download-history", "series-download-wide", "series-download-summary"]) {
      byId(id).hidden = true;
    }
  }
  try {
    if (trainingPage) {
      clearTimeout(trainingPreviewTimer);
      trainingPreviewRequest?.abort();
      message("Checking training settings…");
      const counts = await send("series/training-preview", query);
      showTrainingCounts(counts);
      if (!counts.ready) throw new Error(counts.issue);
    }
    message("Submitting " + section.toLowerCase() + "…");
    const submitted = await send("jobs/" + kind, query);
    if (trainingPage || forecastPage) history.replaceState(null, "", pageURL + "/" + submitted.id);
    await follow(submitted);
    await refreshRecent();
  } catch (error) {
    message(error.message, true);
  } finally {
    running = false;
    byId("series-progress").hidden = byId("cancel-series").hidden = true;
    updateControls();
  }
});

(async () => {
  try {
    if (trainingPage) {
      const config = await api("config");
      trainingAvailable = !config.timesfm_status;
      byId("timesfm-availability").textContent = config.timesfm_status || "Google TimesFM 3.0 · local research";
    }
    registry?.refresh();
    await refreshRecent();
    const source = pageParams.get("from");
    if (jobId || source) {
      const saved = await api("jobs/" + encodeURIComponent(jobId || source));
      if (jobId && saved.kind !== kind) throw new Error("This job belongs to another time-series screen.");
      if (source && !jobId && saved.kind !== "series-finetune") throw new Error("Select a time-series training run.");
      useDataset(await api("series/datasets/" + saved.request.dataset_id));
      applyRequest(saved.request);
      const requested = pageParams.get("model");
      const models = saved.request.model_keys || [saved.request.model_key || requested || baseModel];
      if (!forecastPage && !jobId) models.push(baseModel);
      await refreshPreview(!jobId, models);
      if (source && !jobId && requested && !selectedModels().includes(requested)) {
        throw new Error("This model is unavailable. Check its runtime or publication status.");
      }
      if (!forecastPage && source && !jobId) {
        const afterValidation = new Date(Date.parse(saved.request.validation_end) + 1000).toISOString().slice(0, 19);
        field("start").value = saved.request.test_start?.slice(0, 19) || [field("start").value, afterValidation].sort().at(-1);
        if (saved.request.test_end) field("end").value = saved.request.test_end.slice(0, 19);
      }
      if (jobId) await follow(saved);
    } else {
      const previous = JSON.parse(sessionStorage.getItem(datasetStorage) || "null");
      if (previous) {
        useDataset(await api("series/datasets/" + previous.dataset_id));
        applyRequest(previous);
        await refreshPreview();
      }
    }
    syncMode();
  } catch (error) {
    message(error.message, true);
  }
})();
