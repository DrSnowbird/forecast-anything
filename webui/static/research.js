"use strict";

const byId = id => document.getElementById(id);
const historyForm = byId("history-form");
const forecastForm = byId("forecast-form");
const autoAdjustCutoff = byId("forecast-auto-adjust-cutoff");
const indicatorForm = byId("indicator-form");
const compareForm = byId("compare-form");
const compareChoice = byId("compare-symbol");
const newCompareSymbol = byId("new-compare-symbol");
const compareTicker = byId("compare-ticker");
const field = (form, name) => form.elements.namedItem(name);
const stockSymbol = /^[A-Z][A-Z0-9.-]{0,14}$/;
const defaultComparison = "SPY";
const layers = ["volume", "macd", "bands", "events", "compare"];
const money = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
const quantity = new Intl.NumberFormat("en-US", {notation: "compact"});
const eastern = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", month: "short", day: "numeric", year: "numeric",
  hour: "numeric", minute: "2-digit", timeZoneName: "short",
});
const formatTime = time => eastern.format(new Date(time));
const shortDate = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", month: "short", day: "numeric", year: "numeric",
});
const shortDateTime = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
});
const dateParts = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit",
});
function sessionDate(time) {
  const parts = Object.fromEntries(dateParts.formatToParts(new Date(time)).map(part => [part.type, part.value]));
  return [parts.year, parts.month, parts.day].join("-");
}
const theme = getComputedStyle(document.documentElement);
const color = name => theme.getPropertyValue("--" + name).trim();
const plotOptions = {responsive: true, displaylogo: false, scrollZoom: true};
const studyPanes = ["main-chart", "volume-chart", "macd-chart", "benchmark"];
const cursorPanes = studyPanes.map(id => {
  const graph = byId(id);
  return {graph, line: graph.parentElement.querySelector(".chart-cursor-vertical"), panel: byId(id + "-panel")};
});
const priceCursor = byId("price-cursor-horizontal");
const linkedTimeZoom = byId("link-time-zoom");
const linkedValueZoom = byId("link-value-zoom");
const autoFitValues = byId("auto-fit-values");
let studyView = {revision: "", axis: null, fullRange: null, ranges: {}};
let syncingZoom = false;
const observedPanes = new WeakSet();
const previousValueRanges = new WeakMap();
const fitContexts = new WeakMap();
const pendingFits = new Set();
let fitFrame = 0;
let cursorPointer;
let cursorFrame = 0;
let config;
let history;
let indicatorValues;
let indicatorRequest;
let run;
let comparison;
let comparisonSort = { column: null, direction: "asc" };
let upload;
let historyRequest;
let rangeRequest;
let availabilityRequest;
let availabilityTimer;
let cutoffAdjustment;
let manualHistoryStart = false;
let manualHistoryEnd = false;
let benchmarkRequest;
let benchmarkData;
let comparisonSymbol = comparisonHistory()[0] || defaultComparison;
let pollVersion = 0;

async function api(path, options) {
  const response = await fetch("/api/research/" + path, options);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || "Kronos could not complete the request.");
  return body;
}

function message(id, text, error = false) {
  byId(id).textContent = text;
  byId(id).classList.toggle("error", error);
}

function facts(id, values) {
  byId(id).replaceChildren(...values.map(([label, value]) => {
    const wrapper = document.createElement("div");
    const term = document.createElement("dt");
    const detail = document.createElement("dd");
    term.textContent = label;
    detail.textContent = value;
    wrapper.append(term, detail);
    return wrapper;
  }));
}

function readPreference(key, fallback) {
  try { return JSON.parse(localStorage.getItem("kronos." + key)) ?? fallback; }
  catch { return fallback; }
}

function remember(key, value) {
  localStorage.setItem("kronos." + key, JSON.stringify(value));
}

const indicatorInputs = [...indicatorForm.querySelectorAll("input")];
const indicatorDefaults = Object.fromEntries(indicatorInputs.map(input => [input.name, Number(input.defaultValue)]));
let indicatorSettings = {...indicatorDefaults, ...readPreference("indicators", {})};
for (const input of indicatorInputs) input.value = indicatorSettings[input.name];

async function updateIndicators(redraw = true) {
  indicatorRequest?.abort();
  message("indicator-status", "");
  if (!history) {
    message("indicator-status", "Settings saved. Load history to display the indicators.");
    return;
  }
  const settings = indicatorSettings;
  const useDefaults = Object.entries(indicatorDefaults).every(([name, value]) => settings[name] === value);
  if (history.indicators && (!redraw || useDefaults)) {
    indicatorValues = {...history.indicators, bollingerPeriod: indicatorDefaults.bollinger_period};
  }
  if (useDefaults && history.indicators) {
    if (redraw) {
      draw();
      message("indicator-status", "Settings applied.");
    }
    return;
  }

  const controller = new AbortController();
  indicatorRequest = controller;
  message("indicator-status", "Calculating indicators…");
  try {
    const values = await api("indicators", {
      method: "POST", headers: {"Content-Type": "application/json"}, signal: controller.signal,
      body: JSON.stringify({settings, closes: history.bars.map(bar => bar.close), warmup: history.indicator_warmup || []}),
    });
    if (controller.signal.aborted) return;
    indicatorValues = {...values, bollingerPeriod: settings.bollinger_period};
    const missing = [["Bollinger Bands", values.middle], ["MACD", values.signal]]
      .filter(([, series]) => series.every(value => value === null))
      .map(([name]) => name);
    message("indicator-status", missing.length
      ? `Load more bars for ${missing.join(" and ")} with these periods.`
      : redraw ? "Settings applied." : "");
    draw();
  } catch (error) {
    if (!controller.signal.aborted) message("indicator-status", error.message, true);
  }
}

indicatorForm.addEventListener("submit", event => {
  event.preventDefault();
  const settings = Object.fromEntries(indicatorInputs.map(input => [input.name, input.valueAsNumber]));
  if (settings.macd_fast >= settings.macd_slow) {
    message("indicator-status", "MACD slow period must be greater than the fast period.", true);
    field(indicatorForm, "macd_slow").focus();
    return;
  }
  indicatorSettings = settings;
  remember("indicators", settings);
  updateIndicators();
});

indicatorForm.addEventListener("reset", event => {
  event.preventDefault();
  for (const input of indicatorInputs) input.value = input.defaultValue;
  indicatorForm.requestSubmit();
});

function shift(day, days) {
  const date = new Date(day + "T00:00:00Z");
  date.setUTCDate(date.getUTCDate() + days);
  return date.toISOString().slice(0, 10);
}

function cancelRangeSuggestion() {
  if (!rangeRequest) return;
  rangeRequest.abort();
  rangeRequest = null;
  historyForm.querySelector('button[type="submit"]').disabled = false;
  message("history-status", "");
}

async function suggestRange(resetEnd = false) {
  cancelRangeSuggestion();
  manualHistoryStart = false;
  if (resetEnd) manualHistoryEnd = false;
  const source = field(historyForm, "source").value;
  const start = field(historyForm, "start");
  const end = field(historyForm, "end");
  const interval = field(historyForm, "interval").value;
  const total = field(historyForm, "total_intervals");
  byId("csv-label").hidden = source !== "csv";
  field(historyForm, "adjustment").disabled = source === "csv";
  if (!config || !total.validity.valid) return false;
  start.min = end.min = source === "alpaca" ? config.alpaca_history_start : "";
  end.max = source === "alpaca" ? config.today : "";
  if (source === "csv") return true;
  if (resetEnd || !end.value) end.value = source === "demo" ? config.demo_end : config.today;
  if (source === "demo" && !total.value) {
    const days = {"1m": 5, "5m": 15, "15m": 30, "1h": 45, "1d": 180}[interval];
    start.value = shift(end.value, -days);
    return true;
  }
  if (!end.validity.valid) return false;

  const controller = new AbortController();
  const button = historyForm.querySelector('button[type="submit"]');
  rangeRequest = controller;
  button.disabled = true;
  message("history-status", "Calculating start date…");
  try {
    const params = new URLSearchParams({source, interval, end: end.value});
    if (total.value) params.set("total_intervals", total.value);
    const range = await api("history-range?" + params, {signal: controller.signal});
    if (controller.signal.aborted) return false;
    start.value = range.start;
    message("history-status", "");
    return true;
  } catch (error) {
    if (!controller.signal.aborted) message("history-status", error.message, true);
    return false;
  } finally {
    if (rangeRequest === controller) {
      rangeRequest = null;
      button.disabled = false;
    }
  }
}

function syncWatchlist() {
  const symbols = readPreference("watchlist", []);
  const active = symbols.includes(byId("symbol").value.trim().toUpperCase());
  byId("watch-symbol").textContent = active ? "Remove from watchlist" : "Watch symbol";
  byId("watch-symbol").setAttribute("aria-pressed", String(active));
  byId("watchlist").replaceChildren(new Option("Watchlist", ""), ...symbols.map(ticker => new Option(ticker, ticker)));
}

function recentSymbols() {
  return readPreference("recent-symbols", []);
}

function showRecentSymbols() {
  const symbols = recentSymbols();
  const field = byId("recent-symbols");
  field.replaceChildren(new Option("Recent symbols", ""), ...symbols.map(symbol => new Option(symbol, symbol)));
  field.hidden = !symbols.length;
}

function layout() {
  return {
    paper_bgcolor: color("surface"), plot_bgcolor: color("surface"),
    font: {color: color("muted"), family: "system-ui, sans-serif", size: 12},
    margin: {l: 17, r: 65, t: 36, b: 45}, hovermode: "x unified",
    legend: {orientation: "h", y: 1.02, yanchor: "bottom", font: {size: 11}}, dragmode: "pan",
  };
}

function hexToRgba(hex, alpha) {
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return `rgba(${r},${g},${b},${alpha})`;
}

function line(name, x, y, ink, settings = {}) {
  return {name, x, y, type: "scatter", mode: "lines", line: {color: color(ink), width: 1.7},
    hovertemplate: "%{y:.2f}<extra>%{fullData.name}</extra>", ...settings};
}

function displayTraces(traces) {
  if (!byId("smooth-lines").checked) return traces;
  // Curve the paths between points while preserving their data and hover values.
  return traces.map(trace => trace.type === "scatter" && trace.mode.includes("lines")
    ? {...trace, line: {...trace.line, shape: "spline", smoothing: 0.45}}
    : trace);
}

function chartTimeAxis(traces, interval) {
  const base = {gridcolor: color("line"), rangeslider: {visible: false}};
  if (byId("time-axis").value === "elapsed") {
    return {...base, type: "date", hoverformat: "%b %d %Y, %H:%M UTC",
      title: {text: "Bar close · UTC", font: {size: 11}}};
  }
  // Keep the actual ISO timestamps in every trace and only change their spacing.
  const ordered = [...new Set(traces.flatMap(trace => trace.x))].sort();
  const formatter = interval === "1d" ? shortDate : shortDateTime;
  const aliases = Object.fromEntries(ordered.map(time => [time, formatter.format(new Date(time))]));
  return {...base, type: "category", categoryorder: "array", categoryarray: ordered,
    labelalias: aliases, nticks: 7, title: {text: "Trading bars · Eastern time", font: {size: 11}}};
}

function heikinAshiBars(bars) {
  let previous;
  return bars.map(bar => {
    const close = (bar.open + bar.high + bar.low + bar.close) / 4;
    const open = previous ? (previous.open + previous.close) / 2 : (bar.open + bar.close) / 2;
    previous = {open, close, high: Math.max(bar.high, open, close), low: Math.min(bar.low, open, close)};
    return previous;
  });
}

function rollingCloseAverage(bars) {
  // Saved runs also work when they were created without the history indicators payload.
  const window = 20;
  let sum = 0;
  return bars.map((bar, i) => {
    sum += bar.close;
    if (i >= window) sum -= bars[i - window].close;
    return i >= window - 1 ? sum / window : null;
  });
}

function panelHeight(name) {
  return byId(name + "-height").valueAsNumber;
}

function timeRange(axis, traces, interval) {
  if (axis.type === "category") return [-0.65, axis.categoryarray.length - 0.35];
  const edges = traces.flatMap(trace => trace.x?.length ? [trace.x[0], trace.x.at(-1)] : []).map(Date.parse);
  const minutes = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "1d": 1440}[interval];
  const pad = minutes * 30_000;
  return [new Date(Math.min(...edges) - pad).toISOString(), new Date(Math.max(...edges) + pad).toISOString()];
}

function cursorPosition() {
  if (!cursorPointer) return null;
  const {graph, clientX, clientY} = cursorPointer;
  const view = graph._fullLayout;
  if (!view?.xaxis || !view.yaxis) return null;
  const rect = graph.getBoundingClientRect();
  const x = clientX - rect.left - view.xaxis._offset;
  const y = clientY - rect.top - view.yaxis._offset;
  if (x < 0 || x > view.xaxis._length || y < 0 || y > view.yaxis._length) return null;
  const coordinate = view.xaxis.p2c(x);
  const timestamp = view.xaxis.type === "category" ? view.xaxis._categories[Math.round(coordinate)] : coordinate;
  return {timestamp, y, view};
}

function updateCursor() {
  cursorFrame = 0;
  const position = cursorPosition();
  const timestamp = position?.timestamp;
  priceCursor.hidden = !position || cursorPointer.graph.id !== "main-chart";
  if (!priceCursor.hidden) {
    const {view, y} = position;
    priceCursor.style.left = view.xaxis._offset + "px";
    priceCursor.style.top = view.yaxis._offset + y + "px";
    priceCursor.style.width = view.xaxis._length + "px";
  }
  for (const {graph, line, panel} of cursorPanes) {
    const view = graph._fullLayout;
    if (timestamp == null || panel.hidden || !view?.xaxis || !view.yaxis) {
      line.hidden = true;
      continue;
    }
    const axis = view.xaxis;
    const coordinate = axis.type === "category" ? axis._categories.indexOf(timestamp) : timestamp;
    const pixel = axis.type === "category" && coordinate < 0 ? NaN : axis.c2p(coordinate);
    line.hidden = !Number.isFinite(pixel) || pixel < 0 || pixel > axis._length;
    if (!line.hidden) {
      line.style.left = axis._offset + pixel + "px";
      line.style.top = view.yaxis._offset + "px";
      line.style.height = view.yaxis._length + "px";
    }
  }
}

function scheduleCursor() {
  if (!cursorFrame) cursorFrame = requestAnimationFrame(updateCursor);
}

function visiblePanes() {
  return cursorPanes
    .filter(({graph, panel}) => !panel.hidden && graph._fullLayout?.uirevision === studyView.revision)
    .map(({graph}) => graph);
}

function applyLinkedZoom(updates) {
  if (!updates.length) return;
  syncingZoom = true;
  return Promise.all(updates.map(([pane, layout]) => Plotly.relayout(pane, layout)))
    .finally(() => { syncingZoom = false; });
}

function trackPaneZoom(graph, event) {
  if (cursorPointer) scheduleCursor();
  const current = graph._fullLayout.yaxis.range.map(Number);
  const previous = previousValueRanges.get(graph);
  previousValueRanges.set(graph, current);
  if (syncingZoom || graph._fullLayout.uirevision !== studyView.revision) return;

  const changed = Object.keys(event);
  const timeChanged = changed.some(key => key.startsWith("xaxis.range") || key === "xaxis.autorange");
  const valueChanged = changed.some(key => key.startsWith("yaxis.range") || key === "yaxis.autorange");
  const syncTime = linkedTimeZoom.checked && timeChanged;
  const fitTime = autoFitValues.checked && timeChanged;
  const syncValue = linkedValueZoom.checked && valueChanged && !fitTime;
  const resetTime = event["xaxis.autorange"] && syncTime;
  const time = resetTime ? studyView.fullRange : graph._fullLayout.xaxis.range.slice();
  if (timeChanged) studyView.ranges[graph.id] = time;
  if (syncTime) {
    for (const id of studyPanes) studyView.ranges[id] = time;
  }
  if (!syncTime && !syncValue && !fitTime) return;

  const span = previous ? previous[1] - previous[0] : 0;
  const relative = span > 0 ? current.map(value => (value - previous[0]) / span) : null;
  const updates = [];
  for (const pane of visiblePanes()) {
    const options = {};
    if (syncTime && (pane !== graph || resetTime)) options["xaxis.range"] = time;
    if (fitTime && (pane === graph || syncTime)) {
      Object.assign(options, fitValueOptions(pane, time));
    } else if (syncValue && pane !== graph) {
      if (event["yaxis.autorange"]) {
        options["yaxis.autorange"] = true;
      } else if (relative?.every(Number.isFinite)) {
        const [low, high] = pane._fullLayout.yaxis.range.map(Number);
        const range = relative.map(value => low + value * (high - low));
        if (range.every(Number.isFinite) && range[0] < range[1]) options["yaxis.range"] = range;
      }
    }
    if (Object.keys(options).length) updates.push([pane, options]);
  }
  applyLinkedZoom(updates);
}

function drawStudyPane(id, traces, view, size, valueAxis, newlyVisible = false) {
  const graph = byId(id);
  const range = studyView.ranges[id] || studyView.fullRange;
  const context = {history, revision: studyView.revision,
    indicators: id === "main-chart" || id === "macd-chart" ? indicatorValues : null,
    traces: traces.map(trace => [trace.type, trace.name]).join("|")};
  const previous = fitContexts.get(graph);
  fitContexts.set(graph, context);
  graph.replayRender = Plotly.react(graph, displayTraces(traces), {
    ...view, height: panelHeight(size), uirevision: studyView.revision,
    xaxis: {...studyView.axis, range},
    yaxis: {
      side: "right", gridcolor: color("line"), zeroline: false, ...valueAxis,
    },
  }, plotOptions).then(() => {
    if (cursorPointer) scheduleCursor();
    previousValueRanges.set(graph, graph._fullLayout.yaxis.range.map(Number));
    if (newlyVisible || !previous || previous.history !== context.history
        || previous.revision !== context.revision || previous.traces !== context.traces
        || previous.indicators !== context.indicators) {
      scheduleAutoFit(graph);
    }
    if (observedPanes.has(graph)) return;
    observedPanes.add(graph);
    graph.on("plotly_relayout", event => trackPaneZoom(graph, event));
  });
}

function fitPanes(panes) {
  return applyLinkedZoom(panes.flatMap(pane => {
    const options = fitValueOptions(pane);
    return options["yaxis.range"] ? [[pane, options]] : [];
  }));
}

function scheduleAutoFit(graph) {
  if (!autoFitValues.checked) return;
  pendingFits.add(graph);
  if (!fitFrame) {
    fitFrame = requestAnimationFrame(() => {
      fitFrame = 0;
      const panes = visiblePanes().filter(pane => pendingFits.has(pane));
      pendingFits.clear();
      if (autoFitValues.checked) fitPanes(panes);
    });
  }
}

function draw() {
  if (!history?.bars.length) return;
  const bars = history.bars;
  const values = key => bars.map(bar => bar[key]);
  const x = values("timestamp");
  const volume = byId("volume").checked;
  const macd = byId("macd").checked && indicatorValues;
  const priceView = byId("price-view").value;
  const showAverage = priceView === "average";
  const showBands = byId("bands").checked && indicatorValues;
  const combineCenter = showAverage && showBands && indicatorValues.bollingerPeriod === 20;
  const heikinAshi = priceView === "heikin-ashi";
  const candles = heikinAshi ? heikinAshiBars(bars) : bars;
  const price = priceView === "candles" || heikinAshi ? {
    type: "candlestick", name: heikinAshi ? history.symbol + " Heikin Ashi" : history.symbol, x,
    open: candles.map(bar => bar.open), high: candles.map(bar => bar.high),
    low: candles.map(bar => bar.low), close: candles.map(bar => bar.close),
    increasing: {line: {color: color("up")}}, decreasing: {line: {color: color("down")}},
  } : line(history.symbol + " close", x, values("close"), "accent");
  const traces = [price];
  const volumeTraces = [];
  const macdTraces = [];
  if (showAverage) {
    traces.push(line("20-bar moving average", x, history.indicators?.middle || rollingCloseAverage(bars),
      combineCenter ? "bollinger-center" : "actual"));
  }
  if (showBands) {
    for (const key of combineCenter ? ["upper", "lower"] : ["upper", "middle", "lower"]) {
      traces.push(line("Bollinger " + key, x, indicatorValues[key], key === "middle" ? "bollinger-center" : "forecast"));
    }
  }
  if (byId("events").checked && history.events?.length) {
    const firstBar = new Map();
    for (const bar of bars) {
      const day = sessionDate(bar.timestamp);
      if (!firstBar.has(day)) firstBar.set(day, bar);
    }
    const markers = history.events.filter(event => firstBar.has(event.date));
    const labels = {earnings: "E", dividend: "D", split: "S"};
    traces.push({
      type: "scatter", mode: "markers+text", name: "Company events",
      x: markers.map(event => firstBar.get(event.date).timestamp),
      y: markers.map(event => firstBar.get(event.date).high * 1.006),
      text: markers.map(event => labels[event.type]), textposition: "top center",
      marker: {color: color("actual"), size: 7},
      customdata: markers.map(event => event.type + " · " + event.date),
      hovertemplate: "%{customdata}<extra>Event calendar</extra>",
    });
  }
  if (volume) {
    const hovertemplate = "%{y:,.0f} shares<extra>Volume</extra>";
    volumeTraces.push(byId("volume-view").value === "line"
      ? line("Volume", x, values("volume"), "up", {showlegend: false, hovertemplate})
      : {x, y: values("volume"), type: "bar", name: "Volume", showlegend: false,
      marker: {color: bars.map(bar => color(bar.close >= bar.open ? "up" : "down")), opacity: .65},
      hovertemplate});
  }
  if (macd) {
    macdTraces.push(
      {x, y: indicatorValues.histogram, name: "MACD histogram", type: "bar",
        marker: {color: color("accent"), opacity: .5}, showlegend: false},
      line("MACD", x, indicatorValues.macd, "forecast"),
      line("Signal", x, indicatorValues.signal, "actual"),
    );
  }
  const view = layout();
  if (run?.result) {
    const result = run.result;
    const points = result.forecast;
    const dates = points.map(point => point.timestamp);
    const path = [result.cutoff, ...dates];
    const baseline = points[0].baseline;
    const name = run.request.model_key === "timesfm-3.0" ? result.model_name : "Forecast";
    const forecasts = comparison ? comparison.result.models : [{name, result}];
    const inks = ["#c3b5ff", "#5ad5b8", "#ff9f1c", "#7bbcff", "#f58a96", "#f6e174"];
    const dashes = ["dash", "solid", "dashdot", "longdash", "longdashdot", "dot"];
    forecasts.forEach((entry, index) => {
      if (!entry.result) return;
      const points = entry.result.forecast;
      const closes = [baseline, ...points.map(point => point.close)];
      traces.push(line(entry.name, path, closes, "forecast",
        {line: {color: inks[index], width: 2.5, dash: dashes[index]}}));
      // Monte Carlo confidence band (p10–p90) when quantiles are available
      if (points.every(p => p.p10 != null && p.p90 != null)) {
        const ink = inks[index];
        const p10s = [baseline, ...points.map(point => point.p10)];
        const p90s = [baseline, ...points.map(point => point.p90)];
        traces.push(line(entry.name + " p90", path, p90s, "forecast",
          {line: {color: ink, width: 0}, showlegend: false, hoverinfo: "skip"}));
        traces.push(line(entry.name + " p10", path, p10s, "forecast",
          {fill: "tonexty", fillcolor: hexToRgba(ink, 0.15), line: {color: ink, width: 0},
            showlegend: false, hoverinfo: "skip"}));
      }
    });
    // Volume forecast on volume chart
    if (volume && volumeTraces.length) {
      const volInk = inks[0];
      const volPoints = points.map(point => point.volume ?? null);
      if (byId("volume-view").value === "line") {
        volumeTraces.push(line("Forecast Volume", dates, volPoints, "forecast",
          {line: {color: volInk, width: 2, dash: "dot"}}));
      } else {
        volumeTraces.push({
          type: "bar", name: "Forecast Volume", x: dates, y: volPoints,
          marker: {color: hexToRgba(volInk, 0.35)}, opacity: 0.5,
          hovertemplate: "%{y:,.0f} shares<extra>Forecast Volume</extra>",
        });
      }
    }
    // MACD forecast on MACD chart
    if (macd && macdTraces.length) {
      const macdInk = inks[0];
      macdTraces.push(line("Forecast MACD", dates, points.map(point => point.macd ?? null), "forecast",
        {line: {color: macdInk, width: 2, dash: "dot"}}));
      macdTraces.push(line("Forecast Signal", dates, points.map(point => point.macd_signal ?? null), "forecast",
        {line: {color: hexToRgba(macdInk, 0.6), width: 2, dash: "dot"}}));
      macdTraces.push({
        type: "bar", name: "Forecast MACD Histogram", x: dates,
        y: points.map(point => point.macd_histogram ?? null),
        marker: {color: hexToRgba(macdInk, 0.3)}, opacity: 0.4,
        hovertemplate: "%{y:.4f}<extra>Forecast MACD Histogram</extra>",
      });
    }
    traces.push(line("Last-close baseline", path, path.map(() => baseline), "muted",
        {line: {color: color("muted"), width: 1, dash: "dot"}}),
    );
    if (result.score.comparable_bars) {
      traces.push(line("Replay actuals", dates, points.map(point => point.actual), "actual", {mode: "lines+markers"}));
    }
    const selected = selectedForecastSignal();
    if (selected) traces.push(...stockSignalTraces(selected.name, [selected.signal], true));
    view.shapes = [{type: "line", x0: result.cutoff, x1: result.cutoff, y0: 0, y1: 1, yref: "paper",
      line: {color: color("muted"), width: 1, dash: "dot"}}];
  }
  const axis = chartTimeAxis(traces, history.interval);
  const revision = [history.source, history.dataset_id, history.symbol, history.interval, x[0], x.at(-1), run?.id, byId("time-axis").value].join("|");
  if (studyView.revision !== revision) {
    studyView = {revision, axis, fullRange: timeRange(axis, traces, history.interval), ranges: {}};
  }
  const volumeWasHidden = byId("volume-chart-panel").hidden;
  const macdWasHidden = byId("macd-chart-panel").hidden;
  byId("volume-chart-panel").hidden = !volume;
  byId("macd-chart-panel").hidden = !macd;
  const axisTitle = text => ({title: {text, font: {size: 11}}});
  drawStudyPane("main-chart", traces, view, "price", axisTitle("USD"));
  if (volume) drawStudyPane("volume-chart", volumeTraces, {...layout(), margin: {...view.margin, t: 10}}, "volume", axisTitle("Shares"), volumeWasHidden);
  if (macd) drawStudyPane("macd-chart", macdTraces, layout(), "macd", axisTitle("MACD"), macdWasHidden);
  drawBenchmark();
}

function renderHistory(data) {
  history = data;
  byId("download-history").disabled = !data.bars.length;
  indicatorValues = undefined;
  updateIndicators(false);
  clearForecastCutoffAdjustment();
  syncForecastCutoff();
  byId("chart-title").textContent = data.symbol + " price history";
  byId("coverage").textContent = data.source_label + " · Last complete bar " + formatTime(data.last_bar);
  byId("chart-subtitle").textContent = [formatTime(data.first_bar), formatTime(data.last_bar), data.interval].join(" · ");
  const s = data.stats;
  facts("statistics", s ? [["Last close", money.format(s.last_close)], ["Range return", s.return_pct.toFixed(2) + "%"],
    ["Range high", money.format(s.high)], ["Range low", money.format(s.low)],
    ["Average volume", quantity.format(s.average_volume)], ["Bars", s.bar_count.toLocaleString()]] : []);
  const notes = [];
  if (config?.alpaca_error) notes.push(config.alpaca_error);
  if (s?.partial_bars) notes.push(s.partial_bars + " shortened or sparsely traded bars");
  if (s?.missing_bars) notes.push(s.missing_bars + " missing bars within coverage");
  if (data.total_intervals > s?.bar_count) {
    notes.push(`Found ${s.bar_count.toLocaleString()} of ${data.total_intervals.toLocaleString()} requested bars.`);
  }
  if (data.event_error) notes.push(data.event_error);
  if (data.requested_end && sessionDate(data.last_bar) < data.requested_end) {
    notes.push("Last available session is before the requested end date.");
  }
  message("history-status", notes.join(" · "));
  draw();
}

byId("download-history").addEventListener("click", () => {
  if (!history?.bars.length) return;
  const fields = ["timestamp", "open", "high", "low", "close", "volume", "partial"];
  const csv = [fields.join(","), ...history.bars.map(bar => fields.map(key => bar[key]).join(","))].join("\r\n");
  const url = URL.createObjectURL(new Blob([csv + "\r\n"], {type: "text/csv;charset=utf-8"}));
  const download = document.createElement("a");
  download.href = url;
  download.download = [history.symbol, history.interval, sessionDate(history.first_bar), sessionDate(history.last_bar)]
    .join("_") + ".csv";
  document.body.append(download);
  download.click();
  download.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});

function comparisonHistory() {
  return readPreference("comparison-history", []);
}

function showComparisonChoices() {
  const choices = [...new Set([...comparisonHistory(), comparisonSymbol, defaultComparison])];
  compareChoice.replaceChildren(...choices.map(symbol => new Option(symbol, symbol)), new Option("Add a symbol…", ""));
  compareChoice.value = newCompareSymbol.hidden ? comparisonSymbol : "";
}

async function compareBenchmark() {
  benchmarkRequest?.abort();
  benchmarkData = null;
  byId("benchmark-panel").hidden = true;
  compareForm.hidden = !byId("compare").checked;
  message("compare-status", "");
  if (compareForm.hidden) return;
  if (!history?.requested_start) {
    message("compare-status", "Load a history range to compare symbols.");
    return;
  }
  const symbol = comparisonSymbol;
  if (history.symbol === symbol) {
    message("compare-status", "Choose a comparison symbol different from " + history.symbol + ".", true);
    return;
  }
  if (history.source === "csv") {
    message("compare-status", "Symbol comparison is available with Alpaca and Demo history.");
    return;
  }
  const active = history;
  const controller = new AbortController();
  benchmarkRequest = controller;
  const params = new URLSearchParams({
    symbol, interval: active.interval, source: active.source, adjustment: active.adjustment,
    start: active.requested_start, end: active.requested_end,
  });
  message("compare-status", "Loading " + symbol + " history…");
  try {
    const reference = await api("history?" + params, {signal: controller.signal});
    if (controller.signal.aborted || active !== history || !byId("compare").checked) return;
    const index = new Map(reference.bars.map(bar => [bar.timestamp, bar.close]));
    const common = active.bars.filter(bar => index.has(bar.timestamp));
    if (!common.length) throw new Error("No matching " + symbol + " bars in this range.");
    const x = common.map(bar => bar.timestamp);
    const normalize = values => values.map(value => 100 * (value / values[0] - 1));
    const traces = [
      line(active.symbol, x, normalize(common.map(bar => bar.close)), "accent"),
      line(reference.symbol, x, normalize(x.map(timestamp => index.get(timestamp))), "forecast"),
    ];
    benchmarkData = {history: active, symbol: reference.symbol, traces};
    byId("benchmark-title").textContent = active.symbol + " vs " + reference.symbol;
    remember("comparison-history", [symbol, ...comparisonHistory().filter(ticker => ticker !== symbol)].slice(0, 15));
    showComparisonChoices();
    message("compare-status", "");
    drawBenchmark();
  } catch (error) {
    if (!controller.signal.aborted) message("compare-status", error.message, true);
  }
}

function drawBenchmark() {
  if (benchmarkData?.history !== history || !studyView.axis) return;
  const wasHidden = byId("benchmark-panel").hidden;
  byId("benchmark-panel").hidden = false;
  drawStudyPane("benchmark", benchmarkData.traces, layout(), "benchmark",
    {ticksuffix: "%", uirevision: benchmarkData.symbol}, wasHidden);
}

async function loadHistory(event) {
  event?.preventDefault();
  if (rangeRequest) return;
  historyRequest?.abort();
  const controller = new AbortController();
  historyRequest = controller;
  const query = Object.fromEntries(new FormData(historyForm));
  const keepCsvEnd = query.total_intervals && manualHistoryEnd;
  if (!query.total_intervals) delete query.total_intervals;
  query.include_indicator_warmup = "true";
  query.adjustment ||= "raw";
  message("history-status", "Loading historical bars…");
  try {
    if (query.source === "csv") {
      const file = byId("csv-file").files[0];
      if (!upload || upload.file !== file || upload.symbol !== query.symbol.toUpperCase() || upload.interval !== query.interval) {
        if (!file) throw new Error("Choose a CSV file.");
        const payload = new FormData();
        payload.append("file", file);
        payload.append("symbol", query.symbol);
        payload.append("interval", query.interval);
        upload = {...await api("uploads", {method: "POST", body: payload, signal: controller.signal}), file};
        query.start = field(historyForm, "start").value = upload.start;
        if (!keepCsvEnd) query.end = field(historyForm, "end").value = upload.end;
      }
      query.dataset_id = upload.dataset_id;
      if (query.total_intervals) query.start = upload.start;
    }
    const result = await api("history?" + new URLSearchParams(query), {signal: controller.signal});
    if (controller.signal.aborted) return;
    ++pollVersion;
    run = null;
    clearForecastResult();
    setForecastStatus("");
    if (query.total_intervals && field(historyForm, "total_intervals").value === query.total_intervals
        && field(historyForm, "end").value === query.end && field(historyForm, "interval").value === query.interval
        && field(historyForm, "source").value === query.source) {
      field(historyForm, "start").value = result.requested_start;
    }
    field(forecastForm, "cutoff").value = sessionDate(result.last_bar);
    renderHistory({...result, dataset_id: query.dataset_id});
    remember("recent-symbols", [result.symbol, ...recentSymbols().filter(symbol => symbol !== result.symbol)].slice(0, 10));
    showRecentSymbols();
    remember("chart", {interval: query.interval, source: query.source, adjustment: query.adjustment});
    syncWatchlist();
    compareBenchmark();
  } catch (error) {
    if (error.name !== "AbortError") message("history-status", error.message, true);
  }
}

function setForecastStatus(text, {pending = false, error = false} = {}) {
  message("forecast-status", text, error);
  byId("forecast-progress").hidden = !pending;
  byId("show-forecast-chart").classList.toggle("pending", pending);
}

function clearForecastResult() {
  comparison = null;
  for (const id of ["run-link", "forecast-facts", "forecast-scoring", "forecast-values",
    "comparison-results", "retry-comparison", "forecast-signals"]) {
    byId(id).hidden = true;
  }
  byId("forecast-signal-model").replaceChildren();
  setForecastDownload(null);
  byId("forecast-values").open = false;
  byId("show-forecast-chart").disabled = true;
}

function setForecastDownload(path, sideBySide = false, replay = false) {
  showReplaySummary(api, replay ? path : null, value => value == null ? "—" : money.format(value), {
    mainChart: byId("main-chart"),
    chartPanels: ["volume", "macd"].map(study => ({
      name: `historical-replay-${study}.png`,
      graph: byId(study + "-chart"),
      panel: byId(study + "-chart-panel"),
    })),
  });
  const options = [
    ["download-forecast", "predictions.csv", Boolean(path)],
    ["download-forecast-history", "predictions.csv?include_history=1", Boolean(path)],
    ["download-forecast-wide", "predictions.csv?layout=wide", Boolean(path) && sideBySide],
    ["download-forecast-summary", "summary.csv", Boolean(path) && replay],
  ];
  for (const [id, suffix, available] of options) {
    const link = byId(id);
    link.hidden = !available;
    if (available) link.href = "/api/research/" + path + "/" + suffix;
    else link.removeAttribute("href");
  }
}

function forecastInputCount(result, request) {
  const used = result.history.length;
  return ["Input bars used", used === request.lookback ? String(used) : `${used} of ${request.lookback} requested`];
}

function formatCutoff(cutoff) {
  if (!cutoff) return "—";
  return cutoff.length === 10 ? shortDate.format(new Date(cutoff + "T12:00:00Z")) : formatTime(cutoff);
}

function forecastCutoffFacts(request, result) {
  const adjustment = request.cutoff_adjustment;
  const tracked = Object.hasOwn(request, "cutoff_adjustment");
  const original = adjustment?.original_cutoff ?? request.cutoff ?? request.as_of ?? result?.cutoff;
  return [
    ...(result ? [["Effective cutoff", formatTime(result.cutoff)]] : []),
    ["Original cutoff", tracked ? formatCutoff(original) : "Unavailable"],
    ["Adjusted cutoff", tracked ? formatCutoff(adjustment ? request.cutoff : null) : "Unavailable"],
    ["Auto-adjust applied", tracked ? (adjustment?.automatic ? "Yes" : "No") : "Unknown"],
  ];
}

function forecastSignals() {
  if (comparison) {
    return (comparison.result?.models || []).filter(entry => entry.result?.signal).map(entry => ({
      key: entry.key, name: entry.name, signal: entry.result.signal,
    }));
  }
  return run?.result?.signal ? [{
    key: run.request.model_key, name: run.result.model_name || run.request.model_key, signal: run.result.signal,
  }] : [];
}

function selectedForecastSignal() {
  const signals = forecastSignals();
  return signals.find(entry => entry.key === byId("forecast-signal-model").value);
}

function updateForecastSignal() {
  const signals = forecastSignals();
  const picker = byId("forecast-signal-model");
  const preferred = picker.value || run?.request.model_key;
  picker.replaceChildren(...signals.map(({key, name}) => new Option(name, key)));
  if (signals.some(entry => entry.key === preferred)) picker.value = preferred;
  byId("forecast-signal-picker").hidden = signals.length < 2;
  byId("forecast-signals").hidden = !signals.length;
  const selected = selectedForecastSignal();
  if (!selected) {
    byId("forecast-signal-badge").hidden = true;
    return;
  }
  const {name, signal} = selected;
  const side = signal.side.toLowerCase();
  const badge = byId("forecast-signal-badge");
  badge.className = `signal-badge ${side}`;
  badge.hidden = false;
  badge.innerHTML = `
    <span class="signal-icon">${side === "buy" ? "▲" : side === "sell" ? "▼" : "◆"}</span>
    <span class="signal-text">${signal.side}</span>
    <span class="signal-detail">${name} · ${signalPercent.format(signal.predicted_return)} over ${signal.horizon} ${signal.horizon === 1 ? "bar" : "bars"}</span>
  `;
}

byId("forecast-signal-model").addEventListener("change", () => {
  updateForecastSignal();
  draw();
});

function renderRun(value, pending) {
  run = value;
  const link = byId("run-link");
  link.href = "/research/runs/" + encodeURIComponent(run.id);
  link.hidden = false;
  const result = run.result;
  const details = forecastCutoffFacts(run.request, result);
  byId("forecast-facts").hidden = false;
  setForecastDownload(value.state === "completed" && result?.forecast.length
    ? "forecasts/" + encodeURIComponent(value.id) : null, false, value.request.mode === "replay");
  if (!result) {
    facts("forecast-facts", details);
    setForecastStatus(run.error || ({queued: "Forecast queued…", running: "Kronos is running…"}[run.state] ?? run.state),
      {pending, error: run.state === "failed"});
    return;
  }
  const {forecast, score} = result;
  const count = forecast.length;
  const metric = value => value === null ? "—" : money.format(value);
  setForecastStatus(`Forecast complete · ${count} ${count === 1 ? "bar" : "bars"} generated`);
  details.push(forecastInputCount(result, run.request), ["Model", result.model_name || result.model.split("/").at(-1)]);
  const scoring = byId("forecast-scoring");
  if (run.request.mode === "replay") {
    if (score.comparable_bars) {
      details.push(["Baseline MAE", metric(score.baseline_mae)]);
    }
    scoring.textContent = score.comparable_bars
      ? "Scoring uses observed prices for matching bars after the cutoff."
      : "No observed bars match this replay’s forecast window.";
    scoring.hidden = score.comparable_bars === count;
  } else {
    scoring.textContent = "Use Historical replay with an earlier cutoff to score predictions against observed prices.";
    scoring.hidden = false;
  }
  facts("forecast-facts", details);
  byId("forecast-facts").hidden = false;
  const values = byId("forecast-values");
  values.querySelector("tbody").replaceChildren(...forecast.map(point => {
    const row = document.createElement("tr");
    row.insertCell().textContent = formatTime(point.timestamp);
    row.insertCell().textContent = money.format(point.close);
    return row;
  }));
  values.hidden = false;
  updateForecastSignal();
  if (!history) {
    renderHistory({...run.request, bars: result.history, source_label: result.source_label,
      first_bar: result.history[0].timestamp, last_bar: result.cutoff});
  } else draw();
  byId("show-forecast-chart").disabled = count === 0;
}

byId("show-forecast-chart").addEventListener("click", () => {
  const chart = byId("main-chart");
  const axis = chart._fullLayout?.xaxis;
  const result = run?.result;
  if (!axis || !result) return;
  const cutoffIndex = history.bars.findLastIndex(bar => bar.timestamp <= result.cutoff);
  const start = history.bars[Math.max(0, cutoffIndex - 9)]?.timestamp || result.cutoff;
  const end = result.forecast.at(-1).timestamp;
  const range = axis.type === "category"
    ? [axis.d2c(start) - 0.65, axis.d2c(end) + 0.65]
    : timeRange(axis, [{x: [start, end]}], history.interval);
  Plotly.relayout(chart, {"xaxis.range": range});
  byId("main-chart-panel").scrollIntoView({block: "start"});
});

async function followRun(value, version) {
  try {
    while (version === pollVersion) {
      const pending = value.state === "queued" || value.state === "running";
      renderRun(value, pending);
      if (!pending) return;
      await new Promise(resolve => setTimeout(resolve, 850));
      if (version === pollVersion) value = await api("forecasts/" + value.id);
    }
  } catch (error) {
    if (version === pollVersion) setForecastStatus(error.message, {error: true});
  }
}

function sortComparisonEntries(entries) {
  if (!comparisonSort.column) return;
  const dir = comparisonSort.direction === "asc" ? 1 : -1;
  entries.sort((a, b) => {
    if (comparisonSort.column === "Model") {
      const aa = (a.name || "").toLowerCase();
      const bb = (b.name || "").toLowerCase();
      return aa < bb ? -dir : aa > bb ? dir : 0;
    }
    if (comparisonSort.column === "Final predicted close") {
      const va = a.result ? a.result.forecast.at(-1).close : null;
      const vb = b.result ? b.result.forecast.at(-1).close : null;
      if (va == null && vb == null) return 0;
      if (va == null) return dir;  // nulls last
      if (vb == null) return -dir;
      return va < vb ? -dir : va > vb ? dir : 0;
    }
    return 0;
  });
}

function renderComparison(value) {
  comparison = value;
  const entries = value.result?.models || value.request.model_keys.map(key => ({
    name: config.models[key]?.name || key, state: "queued",
  }));
  const result = entries.find(entry => entry.result)?.result;
  const pending = ["queued", "running"].includes(value.state);
  const completed = entries.filter(entry => entry.state === "completed").length;
  setForecastDownload(value.state === "completed" && completed ? "jobs/" + encodeURIComponent(value.id) : null,
    completed > 1, value.request.mode === "replay");
  const failed = entries.filter(entry => entry.state === "failed").length;
  setForecastStatus(value.error || (pending ? value.progress?.message || "Comparison queued…"
    : `${completed} of ${value.request.model_keys.length} models completed`),
  {pending, error: value.state === "failed" || (!pending && !completed)});
  const link = byId("run-link");
  link.href = "/research/comparisons/" + encodeURIComponent(value.id);
  link.hidden = false;
  byId("retry-comparison").hidden = pending || !failed || value.state === "cancelled";

  // Apply current sort state
  sortComparisonEntries(entries);

  const view = byId("comparison-results");
  view.hidden = !entries.length;
  const table = document.createElement("table");
  const headings = ["Model", "Status", "Final predicted close"];
  const sortableColumns = new Set(["Model", "Final predicted close"]);
  const replay = value.request.mode === "replay";
  const head = table.createTHead().insertRow();
  for (const heading of headings) {
    const cell = document.createElement("th");
    cell.scope = "col";
    if (sortableColumns.has(heading)) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "replay-sort";
      button.textContent = heading;
      if (comparisonSort.column === heading) {
        button.setAttribute("aria-sort", comparisonSort.direction === "asc" ? "ascending" : "descending");
        button.append(document.createTextNode(" "));
        button.append(document.createTextNode(comparisonSort.direction === "asc" ? "▲" : "▼"));
      }
      button.addEventListener("click", () => {
        if (comparisonSort.column === heading) {
          comparisonSort.direction = comparisonSort.direction === "asc" ? "desc" : "asc";
        } else {
          comparisonSort.column = heading;
          comparisonSort.direction = "asc";
        }
        renderComparison(value);
      });
      cell.append(button);
    } else {
      cell.textContent = heading;
    }
    head.append(cell);
  }
  const body = table.createTBody();
  for (const entry of entries) {
    const close = entry.result ? entry.result.forecast.at(-1).close : null;
    const cells = [entry.name, entry.error || entry.state,
      close != null ? money.format(close) : "—"];
    const row = body.insertRow();
    for (const cell of cells) row.insertCell().textContent = cell;
  }
  view.replaceChildren(table);

  // Bar chart of final predicted close by model with mean line
  const barPanel = byId("comparison-bar-chart");
  const barGraph = byId("comparison-bar-chart-graph");
  const completedEntries = entries.filter(e => e.result && e.result.forecast?.length);
  if (completedEntries.length) {
    barPanel.hidden = false;
    const labels = completedEntries.map(e => e.name);
    const values = completedEntries.map(e => e.result.forecast.at(-1).close);
    const mean = values.reduce((a, b) => a + b, 0) / values.length;
    const minVal = Math.min(...values);
    const maxVal = Math.max(...values);
    const pad = (maxVal - minVal) * 0.15 || Math.abs(maxVal) * 0.1 || 1;
    const barColors = ["#4f46e5", "#10b981", "#f59e0b", "#ef4444", "#8b5cf6", "#06b6d4", "#ec4899", "#84cc16"];
    Plotly.newPlot(barGraph, [{
      type: "bar",
      x: labels,
      y: values,
      marker: { color: barColors.slice(0, labels.length) },
      hovertemplate: "%{x}<br>Close: $%{y:.2f}<extra></extra>",
      text: values.map(v => v.toFixed(2)),
      textposition: "outside",
      textfont: { size: 10 },
    }, {
      type: "scatter",
      x: labels,
      y: values.map(() => mean),
      mode: "lines",
      line: { color: "#ef4444", width: 2, dash: "dash" },
      name: "Mean",
      hovertemplate: "Mean: $%{y:.2f}<extra></extra>",
      showlegend: false,
    }], {
      margin: { t: 8, b: 50, l: 45, r: 110 },
      yaxis: { title: "Close", range: [Math.max(0, minVal - pad), maxVal + pad], tickformat: "$,.2f" },
      xaxis: { tickangle: -30, automargin: true },
      showlegend: false,
      hovermode: "closest",
      dragselect: false,
      annotations: [{
        x: 1,
        xref: "paper",
        y: mean,
        yref: "y",
        text: `Mean: $${mean.toFixed(2)}`,
        showarrow: false,
        xanchor: "left",
        xshift: 8,
        font: { color: "#ef4444", size: 11, family: "monospace" },
        bgcolor: "rgba(255,255,255,0.85)",
        bordercolor: "#ef4444",
        borderwidth: 1,
        borderpad: 3,
      }],
    }, { responsive: true });
  } else {
    barPanel.hidden = true;
    Plotly.purge(barGraph);
  }

  const scope = forecastCutoffFacts(value.request, result);
  if (result) {
    scope.push(forecastInputCount(result, value.request));
    if (replay && result.score.baseline_mae !== null) scope.push(["Baseline MAE", money.format(result.score.baseline_mae)]);
  }
  facts("forecast-facts", scope);
  byId("forecast-facts").hidden = false;
  if (!result) return;
  run = {...value, result};
  updateForecastSignal();
  byId("show-forecast-chart").disabled = false;
  if (!history) {
    renderHistory({...value.request, bars: result.history, source_label: result.source_label,
      first_bar: result.history[0].timestamp, last_bar: result.cutoff});
  } else draw();
}

async function followComparison(value, version) {
  while (version === pollVersion) {
    renderComparison(value);
    if (!["queued", "running"].includes(value.state)) return;
    await new Promise(resolve => setTimeout(resolve, 850));
    if (version === pollVersion) value = await api("jobs/" + value.id);
  }
}

byId("retry-comparison").addEventListener("click", async () => {
  const button = byId("retry-comparison");
  button.disabled = true;
  const version = ++pollVersion;
  try {
    const value = await api("jobs/" + comparison.id + "/retry", {method: "POST"});
    await followComparison(value, version);
    await refreshRuns();
  } catch (error) {
    if (version === pollVersion) setForecastStatus(error.message, {error: true});
  } finally { button.disabled = false; }
});

async function refreshRuns() {
  const [runs, groups] = await Promise.all([api("forecasts"), api("jobs?kind=comparison")]);
  const options = runs.map(({id, request, state}) => new Option(
    [request.symbol, request.interval, request.model_key, request.cutoff || "Latest", state].join(" · "),
    "/research/runs/" + encodeURIComponent(id),
  ));
  for (const {id, request, state} of groups) options.push(new Option(
    [request.symbol, request.interval, request.model_keys.length + " models", state].join(" · "),
    "/research/comparisons/" + encodeURIComponent(id),
  ));
  byId("recent-runs").replaceChildren(new Option("Choose a run", ""), ...options);
}

byId("recent-runs").addEventListener("change", event => {
  if (event.target.value) location.assign(event.target.value);
});

historyForm.addEventListener("submit", loadHistory);
field(historyForm, "source").addEventListener("change", () => suggestRange(true));
field(historyForm, "interval").addEventListener("change", () => suggestRange());
field(historyForm, "total_intervals").addEventListener("input", () => suggestRange());
field(historyForm, "end").addEventListener("change", () => {
  manualHistoryEnd = true;
  if (!manualHistoryStart) suggestRange();
});
field(historyForm, "start").addEventListener("input", () => {
  cancelRangeSuggestion();
  field(historyForm, "total_intervals").value = "";
  manualHistoryStart = true;
});
byId("symbol").addEventListener("input", syncWatchlist);
byId("watch-symbol").addEventListener("click", () => {
  const ticker = byId("symbol").value.trim().toUpperCase();
  if (!stockSymbol.test(ticker)) return;
  const current = readPreference("watchlist", []);
  remember("watchlist", current.includes(ticker) ? current.filter(item => item !== ticker) : [...current, ticker]);
  syncWatchlist();
});
byId("watchlist").addEventListener("change", event => {
  if (event.target.value) { byId("symbol").value = event.target.value; loadHistory(); }
});
byId("recent-symbols").addEventListener("change", event => {
  if (!event.target.value) return;
  byId("symbol").value = event.target.value;
  event.target.value = "";
  loadHistory();
});
for (const name of layers) {
  byId(name).checked = readPreference(name, byId(name).checked);
  byId(name).addEventListener("change", () => {
    remember(name, byId(name).checked);
    if (name === "compare") compareBenchmark();
    else draw();
  });
}
showComparisonChoices();
compareForm.hidden = !byId("compare").checked;
compareChoice.addEventListener("change", () => {
  const adding = !compareChoice.value;
  newCompareSymbol.hidden = !adding;
  compareTicker.required = adding;
  if (adding) {
    compareTicker.value = "";
    compareTicker.focus();
    return;
  }
  comparisonSymbol = compareChoice.value;
  compareBenchmark();
});
compareForm.addEventListener("submit", event => {
  event.preventDefault();
  if (newCompareSymbol.hidden) return;
  const symbol = compareTicker.value.trim().toUpperCase();
  if (!stockSymbol.test(symbol)) {
    message("compare-status", "Enter a valid US equity ticker.", true);
    return;
  }
  comparisonSymbol = symbol;
  newCompareSymbol.hidden = true;
  compareTicker.required = false;
  showComparisonChoices();
  compareBenchmark();
});
for (const [name, fallback] of [["time-axis", "trading"], ["price-view", "candles"], ["volume-view", "bars"]]) {
  const selector = byId(name);
  const preference = readPreference(name, fallback);
  if ([...selector.options].some(option => option.value === preference)) selector.value = preference;
  selector.addEventListener("change", () => {
    remember(name, selector.value);
    draw();
  });
}
const smoothLines = byId("smooth-lines");
smoothLines.checked = readPreference("smooth-lines", true);
smoothLines.addEventListener("change", () => {
  remember("smooth-lines", smoothLines.checked);
  draw();
});
for (const name of ["price", "volume", "macd", "benchmark"]) {
  bindChartHeight(byId(name + "-height"), name === "benchmark" ? drawBenchmark : draw);
}
for (const button of document.querySelectorAll("[data-zoom-chart]")) {
  button.addEventListener("click", () => {
    const chart = byId(button.dataset.zoomChart);
    if (!chart._fullLayout) return;
    const action = button.dataset.zoom;
    if (button.dataset.zoomAxis !== "value") return zoomChart(chart, action, studyView.fullRange);
    if (action === "fit") return fitPanes(linkedValueZoom.checked ? visiblePanes() : [chart]);
    return zoomChartValues(chart, action);
  });
}
const expandCharts = byId("expand-charts");
function showWideCharts(wide) {
  byId("research-workspace").classList.toggle("charts-wide", wide);
  expandCharts.setAttribute("aria-pressed", String(wide));
  expandCharts.textContent = wide ? "Restore layout" : "Expand charts";
}
showWideCharts(readPreference("charts-wide", false));
expandCharts.addEventListener("click", () => {
  const wide = expandCharts.getAttribute("aria-pressed") === "false";
  showWideCharts(wide);
  remember("charts-wide", wide);
  requestAnimationFrame(() => {
    for (const {graph, panel} of cursorPanes) {
      if (!panel.hidden && graph._fullLayout) Plotly.Plots.resize(graph);
    }
  });
});
for (const {graph} of cursorPanes) {
  graph.addEventListener("pointermove", ({clientX, clientY}) => {
    cursorPointer = {graph, clientX, clientY};
    scheduleCursor();
  });
  graph.addEventListener("pointerleave", () => {
    if (cursorPointer?.graph === graph) {
      cursorPointer = null;
      scheduleCursor();
    }
  });
}
linkedTimeZoom.checked = readPreference("link-time-zoom", true);
linkedValueZoom.checked = readPreference("link-value-zoom", false);
autoFitValues.checked = readPreference("auto-fit-values", true);
linkedTimeZoom.addEventListener("change", () => {
  remember("link-time-zoom", linkedTimeZoom.checked);
  if (linkedTimeZoom.checked && studyView.fullRange) {
    const range = studyView.ranges["main-chart"] || studyView.fullRange;
    for (const id of studyPanes) studyView.ranges[id] = range;
    applyLinkedZoom(visiblePanes().filter(pane => pane.id !== "main-chart")
      .map(pane => [pane, {"xaxis.range": range, ...(autoFitValues.checked ? fitValueOptions(pane, range) : {})}]));
  }
});
linkedValueZoom.addEventListener("change", () => remember("link-value-zoom", linkedValueZoom.checked));
autoFitValues.addEventListener("change", () => {
  remember("auto-fit-values", autoFitValues.checked);
  if (autoFitValues.checked) fitPanes(visiblePanes());
});
function syncForecastCutoff() {
  const replay = field(forecastForm, "mode").value === "replay";
  const cutoff = field(forecastForm, "cutoff");
  byId("cutoff-label").hidden = !replay;
  cutoff.required = replay;
  cutoff.disabled = !replay;
  const lastBar = history?.last_bar;
  byId("latest-cutoff").hidden = replay || !lastBar;
  if (lastBar) {
    if (!cutoff.value) cutoff.value = sessionDate(lastBar);
    const time = byId("latest-cutoff-time");
    time.dateTime = lastBar;
    time.textContent = formatTime(lastBar);
  }
  scheduleForecastAvailability();
}
function clearForecastCutoffAdjustment() {
  cutoffAdjustment = null;
  byId("forecast-cutoff-adjustment").hidden = true;
}

field(forecastForm, "mode").addEventListener("change", () => {
  clearForecastCutoffAdjustment();
  syncForecastCutoff();
});
field(forecastForm, "cutoff").addEventListener("input", () => {
  clearForecastCutoffAdjustment();
  scheduleForecastAvailability();
});

autoAdjustCutoff.addEventListener("change", () => {
  if (!autoAdjustCutoff.checked && cutoffAdjustment?.automatic) {
    const {mode, cutoff, allowShort} = cutoffAdjustment;
    field(forecastForm, "mode").value = mode;
    field(forecastForm, "cutoff").value = cutoff;
    field(forecastForm, "allow_short_lookback").checked = allowShort;
    clearForecastCutoffAdjustment();
    syncForecastCutoff();
  } else {
    scheduleForecastAvailability();
  }
});

function syncModel() {
  const key = field(forecastForm, "model_key").value;
  const model = config.models[key];
  for (const option of byId("additional-models").querySelectorAll("input")) {
    option.disabled = option.value === key;
    if (option.disabled) option.checked = false;
  }
  const lookback = field(forecastForm, "lookback");
  const keys = forecastModels();
  const limit = Math.min(...keys.map(value => config.models[value].context_length));
  lookback.max = limit;
  if (keys.length === 1 && Number(lookback.value) > limit) lookback.value = limit;
  byId("model-context").textContent = "Up to " + limit.toLocaleString() + " input bars" +
    (model.base_model ? ` · ${model.symbol} · ${model.interval} · trained through ${model.train_end}`
      : model.provider === "timesfm" ? " · Close only" : "");
  byId("model-comparison").querySelector("summary").textContent =
    keys.length > 1 ? `Compare models (${keys.length})` : "Compare models";
  updateAllModelsCheckbox();
  scheduleForecastAvailability();
}

function forecastModels() {
  return [field(forecastForm, "model_key").value,
    ...[...byId("additional-models").querySelectorAll("input:checked")].map(input => input.value)];
}

byId("additional-models").addEventListener("change", () => {
  updateAllModelsCheckbox();
  syncModel();
});

byId("compare-all-models").addEventListener("change", event => {
  toggleAllModels(event.target.checked);
  syncModel();
});

function toggleAllModels(checked) {
  const inputs = byId("additional-models").querySelectorAll("input");
  for (const input of inputs) {
    if (!input.disabled) input.checked = checked;
  }
}

function updateAllModelsCheckbox() {
  const inputs = byId("additional-models").querySelectorAll("input:not(:disabled)");
  const allChecked = inputs.length > 0 && [...inputs].every(input => input.checked);
  byId("compare-all-models").checked = allChecked;
}

field(forecastForm, "model_key").addEventListener("change", event => {
  if (!config) return;
  remember("model", event.target.value);
  syncModel();
});

forecastForm.addEventListener("invalid", () => {
  byId("forecast-settings").open = true;
}, true);

function forecastPayload() {
  const inputs = Object.fromEntries(new FormData(forecastForm));
  const query = {...inputs, symbol: history.symbol, source: history.source, interval: history.interval,
    adjustment: history.adjustment, lookback: Number(inputs.lookback), horizon: Number(inputs.horizon),
    sample_count: Number(inputs.sample_count),
    buy_threshold_bps: Number(inputs.buy_threshold_bps), sell_threshold_bps: Number(inputs.sell_threshold_bps),
    cutoff: inputs.mode === "replay" ? inputs.cutoff : null,
    allow_short_lookback: field(forecastForm, "allow_short_lookback").checked};
  if (inputs.mode === "latest") query.as_of = history.last_bar;
  if (query.source === "csv") query.dataset_id = history.dataset_id;
  return query;
}

function applyForecastCutoff(query, cutoff, adjustedDate, automatic) {
  const cutoffField = field(forecastForm, "cutoff");
  cutoffAdjustment = {
    mode: query.mode, cutoff: cutoffField.value, allowShort: query.allow_short_lookback,
    originalCutoff: query.as_of || query.cutoff, automatic,
  };
  const originalDate = query.mode === "latest" ? formatTime(query.as_of)
    : shortDate.format(new Date(query.cutoff + "T12:00:00Z"));
  field(forecastForm, "mode").value = "replay";
  cutoffField.value = cutoff;
  field(forecastForm, "allow_short_lookback").checked = true;
  byId("forecast-settings").open = true;
  const notice = byId("forecast-cutoff-adjustment");
  const method = automatic ? "Auto-adjusted replay cutoff" : "Adjusted replay cutoff";
  notice.textContent = `Original cutoff ${originalDate} · ${method} ${adjustedDate}. Use available bars is enabled.`;
  notice.hidden = false;
  syncForecastCutoff();
}

function scheduleForecastAvailability() {
  clearTimeout(availabilityTimer);
  availabilityRequest?.abort();
  availabilityRequest = null;
  const status = byId("forecast-availability-status");
  const move = byId("forecast-move-cutoff");
  move.hidden = true;
  if (!history?.last_bar || !forecastForm.matches(":valid")) {
    status.textContent = "";
    return;
  }
  const query = forecastPayload();
  const controller = new AbortController();
  availabilityRequest = controller;
  status.textContent = "Checking available input bars…";
  availabilityTimer = setTimeout(async () => {
    try {
      const data = await api("forecasts/availability", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(query), signal: controller.signal,
      });
      if (controller.signal.aborted) return;
      const count = data.available_bars;
      const requested = query.lookback;
      let detail = count < data.minimum_bars ? ` · At least ${data.minimum_bars} required` : "";
      if (count >= data.minimum_bars && count < requested) {
        detail = query.allow_short_lookback ? ` · Forecast will use ${count.toLocaleString()} bars`
          : " · Enable Use available bars to run with this history";
      }
      status.textContent = `${count.toLocaleString()} available · ${requested.toLocaleString()} requested${detail}`;
      if (data.suggested_cutoff) {
        const date = shortDate.format(new Date(data.suggested_cutoff + "T12:00:00Z"));
        if (autoAdjustCutoff.checked && !cutoffAdjustment?.automatic) {
          applyForecastCutoff(query, data.suggested_cutoff, date, true);
          return;
        }
        move.textContent = `Use ${date} as replay cutoff`;
        move.hidden = false;
        move.onclick = () => applyForecastCutoff(query, data.suggested_cutoff, date, false);
      } else if (count < data.minimum_bars) {
        status.textContent += " · Try a later cutoff or a source with more history.";
      }
    } catch (error) {
      if (!controller.signal.aborted) status.textContent = "Could not check available input bars. " + error.message;
    } finally {
      if (availabilityRequest === controller) availabilityRequest = null;
    }
  }, 250);
}

for (const name of ["lookback", "horizon", "allow_short_lookback", "buy_threshold_bps", "sell_threshold_bps"]) {
  field(forecastForm, name).addEventListener("input", scheduleForecastAvailability);
}

forecastForm.addEventListener("submit", async event => {
  event.preventDefault();
  if (!history) return setForecastStatus("Load historical bars before running a forecast.", {error: true});
  if (autoAdjustCutoff.checked && availabilityRequest) {
    return setForecastStatus("Wait for the input-bar check to finish, then review the cutoff.");
  }
  const keys = forecastModels();
  if (keys.length > 6) return setForecastStatus("Choose up to six models for one comparison.", {error: true});
  const button = forecastForm.querySelector("button[type=submit]");
  button.disabled = true;
  const version = ++pollVersion;
  const query = forecastPayload();
  query.cutoff_adjustment = cutoffAdjustment ? {
    original_cutoff: cutoffAdjustment.originalCutoff, automatic: cutoffAdjustment.automatic,
  } : null;
  const previousRun = run;
  run = null;
  if (previousRun?.result) draw();
  clearForecastResult();
  setForecastStatus("Submitting forecast…", {pending: true});
  try {
    const isComparison = keys.length > 1;
    const value = await api(isComparison ? "jobs/comparison" : "forecasts", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(isComparison ? {...query, model_keys: keys} : query),
    });
    if (version === pollVersion) {
      if (isComparison) await followComparison(value, version);
      else await followRun(value, version);
      await refreshRuns();
    }
  } catch (error) {
    if (version === pollVersion) setForecastStatus(error.message, {error: true});
  } finally { button.disabled = false; }
});

async function initialize() {
  try {
    const [settings, suggestions] = await Promise.all([api("config"), api("symbols"), refreshRuns()]);
    config = settings;
    const selector = field(forecastForm, "model_key");
    const modelKeys = [config.default_model, ...Object.keys(config.models).filter(key => key !== config.default_model)];
    const groups = ["Built-in models", "Fine-tuned models"].map(label => Object.assign(document.createElement("optgroup"), {label}));
    for (const key of modelKeys) {
      const model = config.models[key];
      groups[model.base_model ? 1 : 0].append(new Option(model.name + " · " + model.params, key));
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      input.value = key;
      label.append(input, model.name);
      byId("additional-models").append(label);
    }
    updateAllModelsCheckbox();
    selector.replaceChildren(...groups.filter(group => group.children.length));
    const preferredModel = new URLSearchParams(location.search).get("model") || readPreference("model", config.default_model);
    selector.value = Object.hasOwn(config.models, preferredModel) ? preferredModel : config.default_model;
    const preferences = readPreference("chart", {});
    if (preferences.interval) field(historyForm, "interval").value = preferences.interval;
    const source = field(historyForm, "source");
    source.querySelector('[value="alpaca"]').disabled = !config.alpaca_ready;
    source.value = preferences.source === "demo" || (preferences.source === "alpaca" && config.alpaca_ready)
      ? preferences.source : config.default_source;
    if (preferences.adjustment) field(historyForm, "adjustment").value = preferences.adjustment;
    byId("symbol-options").replaceChildren(...suggestions.map(item => new Option(item.name, item.symbol)));
    showRecentSymbols();
    const key = document.body.dataset.runId;
    const comparisonId = document.body.dataset.comparisonId;
    if (key || comparisonId) {
      const value = await api(key ? "forecasts/" + encodeURIComponent(key) : "jobs/" + encodeURIComponent(comparisonId));
      const request = value.request;
      byId("symbol").value = request.symbol;
      for (const name of ["source", "interval", "adjustment"]) field(historyForm, name).value = request[name];
      await suggestRange(true);
      for (const name of ["mode", "lookback", "horizon", "cutoff"]) field(forecastForm, name).value = request[name] ?? "";
      field(forecastForm, "allow_short_lookback").checked = Boolean(request.allow_short_lookback);
      for (const name of ["buy_threshold_bps", "sell_threshold_bps"]) {
        if (request[name] != null) field(forecastForm, name).value = request[name];
      }
      if (Object.hasOwn(config.models, request.model_key)) selector.value = request.model_key;
      if (comparisonId) {
        for (const option of byId("additional-models").querySelectorAll("input")) {
          option.checked = request.model_keys.includes(option.value) && option.value !== request.model_key;
        }
      }
      syncModel();
      field(forecastForm, "mode").dispatchEvent(new Event("change"));
      syncWatchlist();
      if (comparisonId) await followComparison(value, ++pollVersion);
      else await followRun(value, ++pollVersion);
    } else {
      const linked = new URLSearchParams(location.search).get("model");
      const trained = config.models[linked];
      if (linked && !trained) {
        message("history-status", "This model is unavailable. Check its publication status in Stock Fine-tune.", true);
        return;
      }
      const lastSymbol = trained?.symbol || recentSymbols()[0];
      if (lastSymbol) byId("symbol").value = lastSymbol;
      if (trained?.interval) field(historyForm, "interval").value = trained.interval;
      if (trained?.source && !(trained.source === "alpaca" && !config.alpaca_ready)) source.value = trained.source;
      if (trained?.adjustment) field(historyForm, "adjustment").value = trained.adjustment;
      if (trained?.lookback) field(forecastForm, "lookback").value = trained.lookback;
      if (trained?.horizon) field(forecastForm, "horizon").value = trained.horizon;
      if (source.value === "csv" && trained?.dataset_id && trained.dataset_start) {
        upload = {dataset_id: trained.dataset_id, symbol: trained.symbol, interval: trained.interval, start: trained.dataset_start};
        field(historyForm, "start").value = trained.dataset_start;
        field(historyForm, "end").value = trained.dataset_end;
      }
      syncModel();
      syncWatchlist();
      if (await suggestRange(true)) await loadHistory();
    }
  } catch (error) { message("history-status", error.message, true); }
}

initialize();
