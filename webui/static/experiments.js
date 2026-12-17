"use strict";

const byId = id => document.getElementById(id);
const kind = document.body.dataset.kind;
const tuning = kind === "finetune";
const form = byId("experiment-form");
const field = name => form.elements.namedItem(name);
const submit = byId("submit-experiment");
const cancel = byId("cancel-experiment");
const progress = byId("experiment-progress");
const money = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
const percent = new Intl.NumberFormat("en-US", {style: "percent", maximumFractionDigits: 2});
const sharesFormat = new Intl.NumberFormat("en-US", {maximumFractionDigits: 4});
const tradeTime = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", dateStyle: "medium", timeStyle: "short",
});
const inks = ["#c3b5ff", "#5ad5b8", "#ff9f1c", "#7bbcff", "#f58a96", "#f6e174"];
let config;
let upload;
let job;
let testRangeVersion = 0;
const priceChart = tuning ? null : byId("experiment-plot");
const timeCharts = tuning ? [] : [priceChart, byId("strategy-plot")];
const priceHeight = byId("backtest-price-height");
const priceCursor = priceChart?.parentElement.querySelector(".chart-cursor-horizontal");
const priceReadout = priceChart?.parentElement.querySelector(".chart-price-readout");
let chartTimeView;
let chartPointer;
let chartCursorFrame = 0;
let linkingTime = false;
const linkedTimeCharts = new WeakSet();

function updateChartCursors() {
  chartCursorFrame = 0;
  let timestamp;
  let priceY;
  if (chartTimeView && chartPointer) {
    const {chart, clientX, clientY} = chartPointer;
    const axes = chart._fullLayout;
    if (axes) {
      const rect = chart.getBoundingClientRect();
      const x = clientX - rect.left - axes.xaxis._offset;
      const y = clientY - rect.top - axes.yaxis._offset;
      if (x >= 0 && x <= axes.xaxis._length && y >= 0 && y <= axes.yaxis._length) {
        timestamp = axes.xaxis.p2c(x);
        if (chart === priceChart) priceY = y;
      }
    }
  }
  if (priceCursor) {
    const axes = priceChart._fullLayout;
    const showPrice = Number.isFinite(priceY) && Number.isFinite(timestamp);
    priceCursor.hidden = priceReadout.hidden = !showPrice;
    if (showPrice) {
      priceCursor.style.left = axes.xaxis._offset + "px";
      priceCursor.style.width = axes.xaxis._length + "px";
      priceCursor.style.top = axes.yaxis._offset + priceY + "px";
      priceReadout.textContent = `${tradeTime.format(timestamp)} ET · ${money.format(axes.yaxis.p2c(priceY))}`;
    }
  }
  for (const chart of timeCharts) {
    const line = chart.parentElement.querySelector(".chart-cursor-vertical");
    const axes = chart._fullLayout;
    const x = axes?.xaxis.c2p(timestamp);
    line.hidden = !Number.isFinite(timestamp) || !Number.isFinite(x) || !chart.getClientRects().length
      || x < 0 || x > axes.xaxis._length;
    if (!line.hidden) {
      line.style.left = axes.xaxis._offset + x + "px";
      line.style.top = axes.yaxis._offset + "px";
      line.style.height = axes.yaxis._length + "px";
    }
  }
}

function scheduleChartCursors() {
  if (!chartCursorFrame) chartCursorFrame = requestAnimationFrame(updateChartCursors);
}

for (const chart of timeCharts) {
  chart.addEventListener("pointermove", ({clientX, clientY}) => {
    chartPointer = {chart, clientX, clientY};
    scheduleChartCursors();
  });
  chart.addEventListener("pointerleave", () => {
    if (chartPointer?.chart !== chart) return;
    chartPointer = null;
    scheduleChartCursors();
  });
}

if (priceChart) {
  bindChartHeight(priceHeight, () => {
    if (priceChart._fullLayout) Plotly.relayout(priceChart, {height: priceHeight.valueAsNumber});
  });
  for (const button of document.querySelectorAll('[data-zoom-chart="experiment-plot"]')) {
    button.addEventListener("click", () => {
      if (!chartTimeView || !priceChart._fullLayout) return;
      const action = button.dataset.zoom;
      if (button.dataset.zoomAxis !== "value") return zoomChart(priceChart, action, chartTimeView.fullRange);
      if (action !== "fit") return zoomChartValues(priceChart, action);
      const options = fitValueOptions(priceChart);
      if (options["yaxis.range"]) return Plotly.relayout(priceChart, options);
    });
  }
}

async function api(path, options) {
  const response = await fetch("/api/research/" + path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Could not complete the request.");
  return data;
}

const post = (path, data) => api(path, {
  method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
});

function status(text, error = false) {
  const message = byId("experiment-status");
  message.textContent = text;
  message.classList.toggle("error", error);
}

function shift(value, days) {
  const time = new Date(value + "T00:00:00Z");
  time.setUTCDate(time.getUTCDate() + days);
  return time.toISOString().slice(0, 10);
}

function updateSource(setDates = true) {
  const source = field("source").value;
  byId("experiment-csv").hidden = source !== "csv";
  field("adjustment").disabled = source === "csv";
  if (!setDates || source === "csv") return;
  const end = source === "demo" ? config.demo_end : config.today;
  field("start").value = shift(end, tuning ? -700 : -75);
  if (tuning) {
    field("train_end").value = shift(end, -175);
    field("validation_end").value = shift(end, -75);
  } else field("end").value = end;
}

function configureToggle(toggleId, fieldsId) {
  const toggle = byId(toggleId);
  const fields = byId(fieldsId);
  const update = () => { fields.disabled = fields.hidden = !toggle.checked; };
  toggle.addEventListener("change", update);
  return update;
}

const updateOptions = tuning ? configureToggle("chain-backtest", "chain-fields")
  : configureToggle("enable-strategy", "strategy-fields");

function configureModels(preserve = false) {
  const keys = Object.keys(config.models);
  if (tuning) {
    const base = field("model_key");
    for (const key of keys.filter(key => !config.models[key].base_model && config.models[key].provider !== "timesfm")) {
      base.add(new Option(config.models[key].name, key));
    }
    base.value = config.default_model;
    return;
  }
  const target = byId("backtest-models");
  const selected = preserve ? [...target.querySelectorAll("input:checked")].map(option => option.value) : [config.default_model];
  target.replaceChildren();
  for (const key of keys) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = key;
    input.checked = selected.includes(key);
    const model = config.models[key];
    const words = document.createElement("span");
    const reason = document.createElement("small");
    words.textContent = model.name + (model.base_model ? ` · ${model.symbol} · ${model.interval}` : "");
    words.append(reason);
    label.append(input, words);
    target.append(label);
  }
  const requested = new URLSearchParams(location.search).get("model");
  if (!preserve && requested && config.models[requested]) {
    const model = config.models[requested];
    for (const input of target.querySelectorAll("input")) {
      input.checked = [requested, model.base_model].includes(input.value);
    }
    if (model.interval) field("interval").value = model.interval;
    if (model.symbol) field("symbol").value = model.symbol;
    if (model.source && !field("source").querySelector(`[value="${model.source}"]`).disabled) {
      field("source").value = model.source;
      updateSource();
    }
    if (model.adjustment) field("adjustment").value = model.adjustment;
    if (model.dataset_id) {
      upload = {dataset_id: model.dataset_id, symbol: model.symbol, interval: model.interval};
    }
    if (model.lookback) field("lookback").value = model.lookback;
    if (model.horizon) field("horizon").value = model.horizon;
    if (model.validation_end) {
      field("start").value = shift(model.validation_end, 1);
      if (field("end").value < field("start").value) field("end").value = config.today;
    }
    if (model.training?.test_start) field("start").value = model.training.test_start;
    if (model.training?.test_end) field("end").value = model.training.test_end;
    else if (model.dataset_end) field("end").value = model.dataset_end;
  }
  updateBacktestEligibility();
}

function updateBacktestEligibility() {
  if (!config || tuning) return;
  const interval = field("interval").value;
  const start = field("start").value;
  const lookback = field("lookback").valueAsNumber;
  for (const input of byId("backtest-models").querySelectorAll("input")) {
    const model = config.models[input.value];
    const reason = model.interval && model.interval !== interval ? `Trained for ${model.interval}`
      : start && model.validation_end && start <= model.validation_end ? `Test must start after ${model.validation_end}`
        : lookback > model.context_length ? `Up to ${model.context_length} input bars` : "";
    input.disabled = !!reason;
    input.parentElement.querySelector("small").textContent = reason;
  }
  byId("select-all-models").disabled = !byId("backtest-models").querySelector("input:enabled");
}

const registry = modelRegistry(api, "models", model => [
  ["Open training run", "/research/finetune/" + encodeURIComponent(model.revision)],
  ...(model.published ? [
    ["Forecast", "/?model=" + encodeURIComponent(model.key)],
    ["Backtest", "/research/backtest?model=" + encodeURIComponent(model.key)],
  ] : []),
], entries => {
  if (!config) return;
  for (const [key, model] of Object.entries(config.models)) {
    if (model.base_model) delete config.models[key];
  }
  for (const model of entries.filter(model => model.published)) {
    config.models[model.key] = {...model, base_model: model.base_model.key};
  }
  if (!tuning) configureModels(true);
  else if (job?.result) renderResult(job);
});

async function queryFromForm() {
  const query = Object.fromEntries(new FormData(form));
  for (const input of form.querySelectorAll("input[type=number]:enabled")) {
    query[input.name] = input.valueAsNumber;
  }
  if (query.source === "csv") {
    query.dataset_id = await csvDataset(query, status);
  }
  if (!tuning) {
    query.model_keys = [...byId("backtest-models").querySelectorAll("input:checked:enabled")].map(input => input.value);
    if (query.model_keys.length === 0) throw new Error("Choose at least one compatible model.");
    const strategy = {};
    for (const key of ["capital", "fee_bps", "slippage_bps"]) {
      if (key in query) strategy[key] = query[key];
      delete query[key];
    }
    if (byId("enable-strategy").checked) query.strategy = strategy;
  }
  return query;
}

async function csvDataset({symbol, interval}, notify) {
  const file = byId("experiment-csv").querySelector("input").files[0];
  const matches = () => upload?.symbol === symbol.trim().toUpperCase() && upload?.interval === interval;
  if (file && (!matches() || upload.file !== file)) {
    notify("Uploading historical bars…");
    const body = new FormData();
    body.append("file", file);
    body.append("symbol", symbol);
    body.append("interval", interval);
    upload = {...await api("uploads", {method: "POST", body}), file};
  }
  if (!matches()) throw new Error("Choose a CSV file for this symbol and interval.");
  return upload.dataset_id;
}

function testRangeStatus(text) {
  const line = byId("test-range-status");
  line.textContent = text;
  line.hidden = !text;
}

async function suggestTestDates() {
  const version = ++testRangeVersion;
  const start = field("test_start");
  const end = field("test_end");
  const validation = field("validation_end").value;
  start.value = end.value = "";
  testRangeStatus("");
  if (!byId("chain-backtest").checked || !validation || !field("horizon").validity.valid) return;
  const query = {
    source: field("source").value, symbol: field("symbol").value, interval: field("interval").value,
    validation_end: validation, horizon: field("horizon").value,
  };
  if (!query.symbol.trim()) return;
  testRangeStatus("Finding available test dates…");
  try {
    if (query.source === "csv") query.dataset_id = await csvDataset(query, testRangeStatus);
    if (version !== testRangeVersion) return;
    const dates = await api("finetune-test-range?" + new URLSearchParams(query));
    if (version !== testRangeVersion) return;
    start.value = dates.start;
    end.value = dates.end;
    testRangeStatus("");
  } catch (error) {
    if (version === testRangeVersion) testRangeStatus(error.message);
  }
}

function restoreForm(request) {
  for (const [name, value] of Object.entries(request.strategy ? {...request, ...request.strategy} : request)) {
    if (field(name) && value != null) field(name).value = value;
  }
  if (request.dataset_id) upload = {dataset_id: request.dataset_id, symbol: request.symbol, interval: request.interval};
  if (tuning) byId("chain-backtest").checked = !!request.test_start;
  else {
    byId("enable-strategy").checked = !!request.strategy;
    for (const name of ["buy_threshold_bps", "sell_threshold_bps"]) {
      field(name).value = request[name] ?? request.strategy?.threshold_bps ?? field(name).defaultValue;
    }
    for (const input of byId("backtest-models").querySelectorAll("input")) {
      input.checked = request.model_keys.includes(input.value);
    }
  }
  updateSource(false);
  updateOptions();
  updateBacktestEligibility();
}

function table(id, columns, rows) {
  const element = document.createElement("table");
  const heading = element.createTHead().insertRow();
  for (const label of columns) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = label;
    heading.append(cell);
  }
  const body = element.createTBody();
  for (const entries of rows) {
    const row = body.insertRow();
    for (const entry of entries) {
      const cell = row.insertCell();
      if (entry instanceof Node) cell.append(entry);
      else cell.textContent = entry;
    }
  }
  byId(id).replaceChildren(element);
}

function link(label, href) {
  const element = document.createElement("a");
  element.textContent = label;
  element.href = href;
  return element;
}

function plot(id, traces, yLabel, xLabel, options = {}) {
  const theme = getComputedStyle(document.documentElement);
  const surface = theme.getPropertyValue("--surface");
  const grid = theme.getPropertyValue("--line");
  return Plotly.react(byId(id), traces, {
    height: options.height ?? 345, uirevision: options.revision, paper_bgcolor: surface, plot_bgcolor: surface,
    font: {color: theme.getPropertyValue("--text")}, hovermode: "x unified", barmode: options.barmode,
    margin: {l: 68, r: 22, t: 45, b: 55}, legend: {orientation: "h"},
    xaxis: {title: {text: xLabel}, gridcolor: grid, ...options.x},
    yaxis: {title: {text: yLabel}, gridcolor: grid, ...options.y},
  }, {responsive: true, displaylogo: false, scrollZoom: options.scrollZoom ?? false});
}

function plotTimeChart(id, traces, yLabel, xLabel) {
  const chart = byId(id);
  const x = chartTimeView ? {type: "date", range: chartTimeView.range} : {type: "date"};
  const options = {x, revision: job.id};
  if (chart === priceChart) Object.assign(options, {height: priceHeight.valueAsNumber, scrollZoom: true});
  return plot(id, traces, yLabel, xLabel, options).then(() => {
    scheduleChartCursors();
    if (linkedTimeCharts.has(chart)) return;
    linkedTimeCharts.add(chart);
    chart.on("plotly_afterplot", scheduleChartCursors);
    chart.on("plotly_relayout", event => {
      scheduleChartCursors();
      if (!chartTimeView || linkingTime || !Object.keys(event).some(key => key.startsWith("xaxis.range")
          || key === "xaxis.autorange")) return;
      const reset = event["xaxis.autorange"] === true;
      const range = reset ? chartTimeView.fullRange : chart._fullLayout.xaxis.range.slice();
      chartTimeView.range = range;
      linkingTime = true;
      Promise.all(timeCharts.filter(pane => pane._fullLayout && (reset || pane !== chart))
        .map(pane => Plotly.relayout(pane, {"xaxis.range": range})))
        .finally(() => {
          linkingTime = false;
          scheduleChartCursors();
        });
    });
  });
}

function initializeTimeView(result) {
  chartPointer = null;
  chartTimeView = null;
  scheduleChartCursors();
  const edges = [];
  for (const model of result.models) {
    const predictions = model.predictions;
    if (predictions.length) edges.push(predictions[0].cutoff, predictions[0].timestamp, predictions.at(-1).timestamp);
    const equity = model.strategy?.equity;
    if (!equity?.length) continue;
    edges.push(equity[0].timestamp, equity.at(-1).timestamp);
    const firstTrade = model.strategy.trades[0];
    if (firstTrade?.entry_time) edges.push(firstTrade.entry_time);
  }
  if (!edges.length) return;
  const times = edges.map(Date.parse);
  const first = Math.min(...times);
  const last = Math.max(...times);
  const padding = Math.max((last - first) * .025, 1000);
  const fullRange = [new Date(first - padding).toISOString(), new Date(last + padding).toISOString()];
  chartTimeView = {fullRange, range: fullRange};
}

function trace(name, x, y, color, dash = "solid") {
  return {name, x, y, type: "scatter", mode: "lines", line: {color, width: 2, dash}};
}

const modelColor = index => inks[index] || `hsl(${Math.round(index * 137.508) % 360} 64% 67%)`;
const metricSpecs = {
  rmse: {label: "Root mean squared error (USD)", format: money},
  mae: {label: "Mean absolute error (USD)", format: money},
  mape: {label: "Mean absolute percentage error", format: percent},
  bias: {label: "Mean signed error (USD)", format: money},
  direction_accuracy: {label: "Directional accuracy", format: percent},
};
const displayMetric = (format, value) => value == null ? "—" : format.format(value);

function tradeMarkers(model) {
  const trades = model.strategy?.trades;
  if (!trades?.length) return [];
  const name = model.name.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
  return [
    {side: "Buy", stamp: "entry", color: "#65dfa7", symbol: "triangle-up",
      detail: "Forecast move %{customdata[3]}"},
    {side: "Sell", stamp: "exit", color: "#ff838f", symbol: "triangle-down",
      detail: "Net P&L %{customdata[4]} (%{customdata[5]})"},
  ].map(({side, stamp, color, symbol, detail}) => ({
    name: side + " fill · " + name,
    x: trades.map(trade => trade[stamp + "_time"] || trade[stamp]),
    y: trades.map(trade => trade[stamp + "_price"]),
    type: "scatter", mode: "markers",
    marker: {symbol, size: 13, color, line: {color: "#0c121b", width: 1}},
    customdata: trades.map(trade => {
      const time = trade[stamp + "_time"] || trade[stamp];
      const label = stamp === "entry" && !trade.entry_time ? "Entry bar closes " : "";
      return [label + tradeTime.format(new Date(time)) + " ET",
        sharesFormat.format((trade.entry_cash - trade.entry_fee) / trade.entry_price),
        money.format(trade[stamp + "_fee"]), percent.format(trade.predicted_return),
        money.format(trade.entry_cash * trade.return), percent.format(trade.return), trade.exit_reason || "Forecast horizon"];
    }),
    hovertemplate: `<b>${side} fill · ${name}</b><br>%{customdata[0]}<br>Fill %{y:$,.2f}<br>` +
      `Shares %{customdata[1]}<br>Fee %{customdata[2]}<br>${detail}` +
      (stamp === "exit" ? "<br>%{customdata[6]}" : "") + "<extra></extra>",
  }));
}

function backtestPlot(result, lead) {
  const points = result.models[0].predictions.filter(row => row.lead === lead);
  const traces = [trace("Observed", points.map(row => row.timestamp), points.map(row => row.actual), "#ffd18e"),
    trace("Last close", points.map(row => row.timestamp), points.map(row => row.baseline), "#99a9ba", "dot")];
  result.models.forEach((model, index) => {
    const series = model.predictions.filter(row => row.lead === lead);
    traces.push(trace(model.name, series.map(row => row.timestamp), series.map(row => row.forecast), modelColor(index)));
  });
  const marks = result.models.flatMap(tradeMarkers);
  const selected = result.models.find(model => model.key === byId("backtest-signal-model").value);
  const signal = selected?.signals?.[0];
  const signalMarks = signal ? stockSignalTraces(selected.name, selected.signals) : [];
  byId("backtest-signal-scope").textContent = signal
    ? `Signals at cutoff · ${signal.horizon}-bar forecast · Buy ${signal.buy_threshold_bps} bps · Sell ${signal.sell_threshold_bps} bps`
    : "";
  return plotTimeChart("experiment-plot", [...traces, ...marks, ...signalMarks], marks.length ? "Price (USD)" : "Close (USD)",
    marks.length || signalMarks.length ? "Time (UTC)" : "Target timestamp");
}

function renderMetrics(value) {
  const result = value.result;
  const lead = Number(byId("lead").value);
  const metric = byId("metric").value;
  const spec = metricSpecs[metric];
  const models = result.models.map((model, index) => {
    const name = result.models.some(other => other !== model && other.name === model.name)
      ? `${model.name} · ${model.key.slice(-8)}` : model.name;
    return {...model, name, color: modelColor(index), selected: model.metrics.find(entry => entry.lead === lead)};
  });
  const hasStrategy = models.some(model => model.strategy);
  const financialColumns = hasStrategy ? ["Net P/L", "Final equity"] : [];
  const hasCoverage = models.some(model => model.metrics.some(entry => entry.interval_coverage != null));
  const intervalColumns = hasCoverage ? ["P10–P90 coverage"] : [];
  table("experiment-metrics", ["Model", ...financialColumns, "Scored / eligible", "MAE", "RMSE", "MAPE",
    "Mean error", "Directional accuracy", "Baseline MAE", "Baseline RMSE", ...intervalColumns], models.map(model => {
    const detail = model.selected;
    const finalEquity = model.strategy?.equity.at(-1)?.value;
    const startingCapital = value.request.strategy?.capital;
    const netProfit = finalEquity != null && startingCapital != null ? finalEquity - startingCapital : null;
    const financialValues = hasStrategy ? [displayMetric(money, netProfit), displayMetric(money, finalEquity)] : [];
    return [model.name, ...financialValues, (detail?.bars || 0) + " / " + result.windows, displayMetric(money, detail?.mae),
      displayMetric(money, detail?.rmse), displayMetric(percent, detail?.mape), displayMetric(money, detail?.bias),
      displayMetric(percent, detail?.direction_accuracy), displayMetric(money, detail?.baseline_mae),
      displayMetric(money, detail?.baseline_rmse),
      ...(hasCoverage ? [displayMetric(percent, detail?.interval_coverage)] : [])];
  }));
  const y = {tickformat: spec.format === percent ? ".0%" : "$,.2f"};
  plot("metric-comparison", [{
    type: "bar", x: models.map(model => model.name), y: models.map(model => model.selected?.[metric] ?? null),
    marker: {color: models.map(model => model.color)}, showlegend: false,
  }], spec.label, `Models at horizon ${lead}`, {x: {type: "category", automargin: true}, y});
  plot("metric-horizons", models.map(model => ({
    ...trace(model.name, model.metrics.map(entry => entry.lead),
      model.metrics.map(entry => entry[metric]), model.color), mode: "lines+markers",
  })), spec.label, "Forecast horizon (bars)", {x: {tickformat: "d"}, y});
  backtestPlot({...result, models}, lead);
}

async function renderSignalSummary(models, jobId) {
  const names = models.map(model => models.some(other => other !== model && other.name === model.name)
    ? `${model.name} · ${model.key.slice(-8)}` : model.name);
  table("signal-summary", ["Model", "Signal", "Count", "Scored", "Matched", "Match rate"],
    models.flatMap((model, index) => model.signal_summary.map(row => [
      names[index], row.signal, row.count, row.scored, row.matched, displayMetric(percent, row.match_rate),
    ])));
  const traces = Object.entries(stockSignalStyles).map(([name, {color}]) => {
    const rows = models.map(model => model.signal_summary.find(row => row.signal === name));
    return {
      type: "bar", name, x: names, y: rows.map(row => row.match_rate),
      marker: {color},
      text: rows.map(row => row.match_rate === 0 ? "0%" : ""),
      textposition: "outside",
      customdata: rows.map(row => [displayMetric(percent, row.match_rate), row.matched, row.scored]),
      hovertemplate: "%{customdata[0]} (%{customdata[1]} of %{customdata[2]} scored)<extra>%{fullData.name}</extra>",
    };
  });
  const button = byId("signal-chart-download");
  const message = byId("signal-chart-status");
  button.disabled = true;
  message.hidden = true;
  try {
    await plot("signal-match-chart", traces, "Match rate", "", {
      barmode: "group", x: {type: "category", automargin: true},
      y: {range: [0, 1], tickformat: ".0%", dtick: .25, fixedrange: true},
    });
  } catch {
    message.textContent = "Could not display the signal match-rate chart.";
    message.hidden = false;
    return;
  }
  if (job?.id !== jobId) return;
  button.disabled = false;
  button.onclick = async () => {
    button.disabled = true;
    message.hidden = true;
    try {
      await Plotly.downloadImage(byId("signal-match-chart"), {
        format: "png", scale: 2, filename: `backtest-${jobId}-signal-match-rates`,
      });
    } catch {
      message.textContent = "Could not download the chart PNG.";
      message.hidden = false;
    } finally {
      if (job?.id === jobId) button.disabled = false;
    }
  };
}

function renderResult(value) {
  const result = value.result;
  if (!result) return;
  byId("experiment-result").hidden = false;
  const links = byId("experiment-result-links");
  links.replaceChildren(link("Open saved job", `/research/${kind}/${value.id}`));
  if (tuning) {
    if (result.model?.name) links.append(document.createTextNode(result.model.name));
    if (registry.get(result.model_key)) {
      const manage = document.createElement("button");
      manage.type = "button";
      manage.textContent = "Manage model";
      manage.onclick = () => registry.reveal(result.model_key);
      links.append(manage);
    }
    if (result.model_key && config.models[result.model_key]) {
      links.append(link("Use in Forecast", "/?model=" + encodeURIComponent(result.model_key)),
        link("Backtest this model", "/research/backtest?model=" + encodeURIComponent(result.model_key)));
    }
    if (result.backtest_id) links.append(link("Open linked backtest", "/research/backtest/" + result.backtest_id));
    if (result.device) links.append(document.createTextNode("Training device " + result.device));
    const losses = result.losses || [];
    table("experiment-metrics", ["Epoch", "Training loss", "Validation loss"],
      losses.map(row => [row.epoch, row.train.toFixed(4), row.validation.toFixed(4)]));
    plot("experiment-plot", [trace("Training", losses.map(row => row.epoch), losses.map(row => row.train), inks[0]),
      trace("Validation", losses.map(row => row.epoch), losses.map(row => row.validation), inks[1])], "Loss", "Epoch");
    return;
  }

  links.append(link("Download predictions CSV", `/api/research/jobs/${value.id}/predictions.csv`),
    link("Download report JSON", `/api/research/jobs/${value.id}/report.json`));
  byId("signal-summary-download").href = `/api/research/jobs/${value.id}/signal-summary.csv`;
  renderSignalSummary(result.models, value.id);
  byId("backtest-scope").textContent =
    `${value.request.symbol} · ${value.request.interval} · ${value.request.start} to ${value.request.end} · shared test data`;
  const picker = byId("lead");
  byId("lead-picker").hidden = false;
  picker.replaceChildren(...Array.from({length: value.request.horizon}, (_, index) => new Option(index + 1, index + 1)));
  picker.value = value.request.horizon;
  picker.onchange = byId("metric").onchange = () => renderMetrics(value);
  const modelPicker = byId("backtest-signal-model");
  modelPicker.replaceChildren(...result.models.filter(model => model.signals?.length).map(model => new Option(
    result.models.some(other => other !== model && other.name === model.name)
      ? `${model.name} · ${model.key.slice(-8)}` : model.name, model.key,
  )), new Option("Hide signals", ""));
  modelPicker.onchange = () => renderMetrics(value);
  initializeTimeView(result);
  renderMetrics(value);

  const simulated = result.models.filter(model => model.strategy);
  byId("strategy-summary").hidden = byId("strategy-chart").hidden = !simulated.length;
  if (!simulated.length) return;
  table("strategy-summary", ["Model", "Strategy return", "Buy and hold", "Max drawdown", "Trades", "Fees"],
    simulated.map(({name, strategy}) => [name, strategy.equity.length ? percent.format(strategy.return) : "—",
      strategy.benchmark.length ? percent.format(strategy.benchmark_return) : "—",
      strategy.equity.length ? percent.format(strategy.drawdown) : "—", strategy.trades.length,
      money.format(strategy.trades.reduce((sum, trade) => sum + trade.entry_fee + trade.exit_fee, 0))]));
  const equity = simulated.map(({name, strategy}, index) => trace(name, strategy.equity.map(row => row.timestamp),
    strategy.equity.map(row => row.value), modelColor(index)));
  const benchmark = simulated[0].strategy.benchmark;
  equity.push(trace("Buy and hold", benchmark.map(row => row.timestamp), benchmark.map(row => row.value), "#ffd18e", "dash"));
  plotTimeChart("strategy-plot", equity, "Equity (USD)", "Bar timestamp");
}

async function refreshRecent() {
  const jobs = await api("jobs?kind=" + kind);
  byId("recent-experiments").replaceChildren(new Option("Choose a job", ""), ...jobs.map(item =>
    new Option([item.request.name || item.request.symbol, item.request.interval, item.state].join(" · "), item.id)));
}

async function follow(value) {
  for (;;) {
    job = value;
    const pending = ["queued", "running"].includes(value.state);
    status(value.error || (pending ? value.progress?.message || "Job queued…" :
      value.state === "completed" ? "Job complete" : "Job " + value.state), value.state === "failed");
    cancel.hidden = progress.hidden = !pending;
    submit.disabled = pending;
    if (value.progress?.total) {
      progress.max = value.progress.total;
      progress.value = value.progress.done;
    } else progress.removeAttribute("value");
    if (tuning && value.state === "completed" && value.result?.model_key) {
      await registry.refresh();
    }
    renderResult(value);
    if (!pending) break;
    await new Promise(resolve => setTimeout(resolve, 1000));
    value = await api("jobs/" + value.id);
  }
  await refreshRecent();
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  submit.disabled = true;
  byId("experiment-result").hidden = true;
  byId("training-preview").hidden = true;
  if (!tuning) byId("lead-picker").hidden = true;
  status("Submitting job…");
  try {
    await follow(await post("jobs/" + kind, await queryFromForm()));
  } catch (error) {
    status(error.message, true);
  } finally {
    submit.disabled = false;
    progress.hidden = cancel.hidden = true;
  }
});

cancel.addEventListener("click", async () => {
  cancel.disabled = true;
  try { await post("jobs/" + job.id + "/cancel", {}); }
  catch (error) { status(error.message, true); }
  finally { cancel.disabled = false; }
});

if (tuning) byId("preview-training").addEventListener("click", async event => {
  if (!form.reportValidity()) return;
  const button = event.currentTarget;
  button.disabled = true;
  status("Checking data coverage…");
  try {
    const result = await post("finetune-preview", await queryFromForm());
    const preview = byId("training-preview");
    preview.textContent = `Training ${result.train_bars} bars and ${result.train_windows} windows · Validation ${result.validation_bars} bars and ${result.validation_windows} windows`;
    preview.hidden = false;
    status(result.train_windows && result.validation_windows ? "" : "Extend the date range or reduce the window to continue.");
  } catch (error) { status(error.message, true); }
  finally { button.disabled = false; }
});

byId("recent-experiments").addEventListener("change", event => {
  if (event.target.value) location.assign(`/research/${kind}/${encodeURIComponent(event.target.value)}`);
});
field("source").addEventListener("change", () => {
  updateSource();
  if (tuning) suggestTestDates();
  else updateBacktestEligibility();
});
if (tuning) {
  byId("chain-backtest").addEventListener("change", () => {
    if (byId("chain-backtest").checked && (!field("test_start").value || !field("test_end").value)) suggestTestDates();
    else ++testRangeVersion;
  });
  for (const name of ["validation_end", "interval"]) field(name).addEventListener("change", suggestTestDates);
  field("horizon").addEventListener("change", () => {
    if (!field("test_start").value) suggestTestDates();
  });
  byId("experiment-csv").querySelector("input").addEventListener("change", suggestTestDates);
  field("symbol").addEventListener("change", () => {
    if (field("source").value === "csv") suggestTestDates();
  });
  for (const name of ["test_start", "test_end"]) field(name).addEventListener("input", () => {
    ++testRangeVersion;
    testRangeStatus("");
  });
} else {
  for (const name of ["start", "interval", "lookback"]) field(name).addEventListener("change", updateBacktestEligibility);
  byId("select-all-models").addEventListener("click", () => {
    for (const option of byId("backtest-models").querySelectorAll("input")) option.checked = !option.disabled;
  });
}

(async () => {
  try {
    config = await api("config");
    field("source").querySelector('[value="alpaca"]').disabled = !config.alpaca_ready;
    updateSource();
    configureModels();
    registry.refresh();
    await refreshRecent();
    if (document.body.dataset.jobId) {
      const value = await api("jobs/" + encodeURIComponent(document.body.dataset.jobId));
      if (value.kind !== kind) throw new Error("This job belongs to a different research screen.");
      restoreForm(value.request);
      await follow(value);
    }
  } catch (error) {
    status(error.message, true);
    submit.disabled = false;
    progress.hidden = cancel.hidden = true;
  }
})();
