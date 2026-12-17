"use strict";

const byId = id => document.getElementById(id);
const page = "/research/time-series/benchmarks";
const apiRoot = "/api/research/";
const form = byId("benchmark-form");
const choices = byId("benchmark-choices");
const suites = [...document.querySelectorAll(".benchmark-suites button")];
const progress = byId("benchmark-progress");
const examplePicker = byId("benchmark-example");
const plot = byId("benchmark-chart");
const height = byId("benchmark-height");
const format = new Intl.NumberFormat("en-US", {maximumFractionDigits: 5});
let catalog;
let suiteKey = "gift-eval";
let job;
let busy = false;
let fullRange;
let drawnTask;
let drawRevision = 0;

async function api(path, data) {
  const response = await fetch(apiRoot + path, data === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.error || "Could not complete the request.");
  return payload;
}

function cell(value) {
  return value == null || value === "" ? "—" : typeof value === "number" ? format.format(value) : value;
}

function table(id, headings, rows) {
  const result = document.createElement("table");
  const head = result.createTHead().insertRow();
  for (const label of headings) {
    const column = document.createElement("th");
    column.textContent = label;
    column.scope = "col";
    head.append(column);
  }
  const body = result.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) row.insertCell().textContent = cell(value);
  }
  byId(id).replaceChildren(result);
}

function setOptions(id, rows, field) {
  const select = byId(id);
  const values = [...new Set(rows.map(row => row[field]).filter(value => value != null && value !== ""))].sort(
    (left, right) => String(left).localeCompare(String(right), undefined, {numeric: true})
  );
  select.replaceChildren(new Option("All", ""), ...values.map(value => new Option(value)));
  select.closest("label").hidden = values.length === 0;
}

function renderScoreChart(rows, metric, metricLabel, revision) {
  const panel = byId("benchmark-score-panel");
  const chart = byId("benchmark-score-chart");
  const scores = rows.filter(row => Number.isFinite(row.metrics[metric]));
  if (!scores.length) {
    panel.hidden = true;
    if (chart.data) Plotly.purge(chart);
    return;
  }

  panel.hidden = false;
  byId("benchmark-score-title").textContent = `${metricLabel} by task`;
  const missing = rows.length - scores.length;
  byId("benchmark-score-note").textContent = "Lower scores are better within this suite."
    + (missing ? ` ${missing} of ${rows.length} displayed tasks have no ${metricLabel} score.` : "");
  const theme = getComputedStyle(document.documentElement);
  const color = name => theme.getPropertyValue("--" + name).trim();
  Plotly.react(chart, [{
    type: "scatter", mode: "markers",
    x: scores.map((_, index) => index + 1),
    y: scores.map(row => row.metrics[metric]),
    customdata: scores.map(row => [row.task, row.model,
      [row.frequency && `Frequency ${row.frequency}`, row.horizon != null && `Horizon ${row.horizon}`]
        .filter(Boolean).join(" · ")]),
    marker: {size: 9, color: color("accent"), opacity: .85},
    hovertemplate: `<b>%{customdata[0]}</b><br>%{customdata[1]}<br>${metricLabel} %{y:.6~g}<br>%{customdata[2]}<extra></extra>`,
  }], {
    autosize: true, height: 320, uirevision: revision, hovermode: "closest",
    paper_bgcolor: color("surface"), plot_bgcolor: color("surface"),
    font: {color: color("text")}, margin: {l: 66, r: 22, t: 16, b: 61},
    xaxis: {title: {text: "Rank among displayed tasks"}, tickformat: "d", dtick: scores.length <= 12 ? 1 : undefined,
      range: [.5, scores.length + .5], gridcolor: color("line")},
    yaxis: {title: {text: metricLabel}, automargin: true, gridcolor: color("line")},
  }, {responsive: true, displaylogo: false});
}

function renderPublished() {
  const suite = catalog.suites[suiteKey];
  const chosen = byId("benchmark-metric").value;
  const text = byId("benchmark-search").value.trim().toLowerCase();
  const frequency = byId("benchmark-frequency").value;
  const horizon = byId("benchmark-horizon").value;
  const rows = (suite.results || []).filter(row => row.task.toLowerCase().includes(text)
    && (!frequency || String(row.frequency) === frequency) && (!horizon || String(row.horizon) === horizon));
  const chartMetric = chosen || "mase";
  rows.sort((a, b) => (a.metrics[chartMetric] ?? Infinity) - (b.metrics[chartMetric] ?? Infinity));
  renderScoreChart(rows, chartMetric, suite.metrics[chartMetric],
    JSON.stringify([suiteKey, chartMetric, text, frequency, horizon]));
  const columns = chosen ? [chosen] : Object.keys(suite.metrics);
  const showFrequency = !byId("frequency-label").hidden;
  const showHorizon = !byId("horizon-label").hidden;
  byId("benchmark-published-count").textContent = suite.results?.length
    ? `${rows.length} of ${suite.results.length} published results`
    : "View published results on the official leaderboard.";
  if (!rows.length) {
    byId("benchmark-published-table").replaceChildren();
    return;
  }
  table("benchmark-published-table", ["Task", "Model", ...(showFrequency ? ["Frequency"] : []),
    ...(showHorizon ? ["Horizon"] : []), ...columns.map(key => suite.metrics[key])], rows.map(row => [
    row.task, row.model, ...(showFrequency ? [row.frequency] : []), ...(showHorizon ? [row.horizon] : []),
    ...columns.map(key => row.metrics[key]),
  ]));
}

const leaderboardLayouts = {
  "gift-eval": {
    scores: {mase: "MASE", crps: "CRPS", mase_rank: "Avg. MASE task rank", crps_rank: "Avg. CRPS task rank"},
    summary: {mase: "MASE", crps: "CRPS"},
    note: "Positions use Salesforce’s rounded scores across all listed models. The test leakage and average task rank columns come from GIFT-Eval.",
  },
  "fev-bench": {
    scores: {win_rate: "Win rate (%)", skill_score: "Skill score (%)", num_failures: "Failed tasks (%)"},
    summary: {win_rate: "Win rate", skill_score: "Skill score"},
    higher: ["win_rate", "skill_score"],
    note: "Full 100-task suite, all public model types. Positions use AutoGluon’s scorer. Higher win rate and skill score are better.",
  },
  time: {
    scores: {mase: "MASE (norm.)", crps: "CRPS (norm.)", mase_rank: "Avg. MASE task rank", crps_rank: "Avg. CRPS task rank"},
    summary: {mase: "MASE", crps: "CRPS"},
    note: "Positions use the rounded scores in TIME’s public export. Average task ranks come from TIME’s per-task rankings.",
  },
};

function configureLeaderboard(suite) {
  const snapshot = suite.leaderboard_snapshot;
  byId("benchmark-leaderboard-panel").hidden = !snapshot;
  if (!snapshot) return;
  const layout = leaderboardLayouts[suiteKey];
  byId("benchmark-leaderboard-title").textContent = `Compare with the ${suite.name} leaderboard`;
  byId("benchmark-leaderboard-method").textContent = layout.note;
  byId("benchmark-leaderboard-search").value = "";
  const view = byId("benchmark-leaderboard-view");
  view.closest("label").hidden = !snapshot.views;
  if (snapshot.views) {
    view.replaceChildren(...Object.keys(snapshot.views).map(metric => new Option(metric)));
    view.value = "SQL";
  }
  byId("benchmark-leaderboard-metric").replaceChildren(
    ...Object.entries(layout.scores).map(([key, label]) => new Option(label, key)));
  renderLeaderboard();
}

function renderLeaderboard() {
  const snapshot = catalog.suites[suiteKey].leaderboard_snapshot;
  const layout = leaderboardLayouts[suiteKey];
  const view = byId("benchmark-leaderboard-view").value;
  const source = snapshot.views ? snapshot.views[view] : snapshot.rows;
  const reference = source.find(row => row.model === snapshot.reference_model);

  const scoreOrder = (a, b, field) => {
    if (!Number.isFinite(a)) return Number.isFinite(b) ? 1 : 0;
    if (!Number.isFinite(b)) return -1;
    return layout.higher?.includes(field) ? b - a : a - b;
  };
  const positions = Object.entries(layout.summary).map(([field, label]) => {
    const scores = source.map(row => row[field]).filter(Number.isFinite);
    if (!Number.isFinite(reference?.[field])) return `${label} —`;
    const ahead = scores.filter(score => scoreOrder(score, reference[field], field) < 0).length;
    const tied = scores.filter(score => score === reference[field]).length > 1;
    return `${label} ${tied ? "tied " : ""}#${ahead + 1} of ${scores.length}`;
  });
  byId("benchmark-leaderboard-summary").textContent =
    [`Published ${snapshot.reference_model}`, ...(snapshot.views ? [view] : []), ...positions,
      `Snapshot ${snapshot.retrieved_on}`].join(" · ");

  const metric = byId("benchmark-leaderboard-metric").value;
  const search = byId("benchmark-leaderboard-search").value.trim().toLowerCase();
  const rows = source.filter(row => `${row.model} ${row.organization}`.toLowerCase().includes(search))
    .sort((a, b) => scoreOrder(a[metric], b[metric], metric) || a.model.localeCompare(b.model));
  const columns = {model: "Model", organization: "Organization", tags: "Tags",
    ...(suiteKey === "gift-eval" ? {test_leakage: "Test leakage"} : {}), ...layout.scores};
  const percent = new Intl.NumberFormat("en-US", {maximumFractionDigits: 2});
  table("benchmark-leaderboard-table", Object.values(columns), rows.map(row => Object.keys(columns).map(field =>
    suiteKey === "fev-bench" && Number.isFinite(row[field]) ? percent.format(row[field]) : row[field])));
  const highlights = byId("benchmark-leaderboard-table").querySelectorAll("tbody tr");
  rows.forEach((row, index) => {
    if (row.model === snapshot.reference_model) highlights[index].classList.add("benchmark-reference");
  });
}

for (const id of ["benchmark-leaderboard-search", "benchmark-leaderboard-metric", "benchmark-leaderboard-view"]) {
  byId(id).addEventListener("input", renderLeaderboard);
}

function showSuite(key) {
  suiteKey = key;
  const suite = catalog.suites[key];
  for (const button of suites) button.setAttribute("aria-pressed", String(button.value === key));
  byId("benchmark-description").textContent = `${suite.description} · ${suite.count} ${suite.unit}`;
  byId("benchmark-leaderboard").href = suite.leaderboard;
  byId("benchmark-source").href = suite.source;
  byId("benchmark-provenance").textContent = [suite.mode, suite.revision && `Source revision ${suite.revision.slice(0, 12)}`]
    .filter(Boolean).join(" · ");
  byId("benchmark-search").value = "";
  byId("benchmark-metric").replaceChildren(new Option("All metrics (MASE chart)", ""), ...Object.entries(suite.metrics)
    .map(([key, value]) => new Option(value, key)));
  setOptions("benchmark-frequency", suite.results || [], "frequency");
  setOptions("benchmark-horizon", suite.results || [], "horizon");
  byId("benchmark-filters").hidden = !suite.results?.length;
  byId("benchmark-published").hidden = byId("benchmark-local").hidden = false;
  byId("benchmark-availability").textContent = suite.local_unavailable ||
    "Run selected tasks on this machine. The first run downloads the datasets and model weights.";
  form.hidden = byId("benchmark-recent-label").hidden = !suite.local;
  const sameSuite = job?.request.suite === key;
  byId("benchmark-result").hidden = !sameSuite || !job.result;
  configureLeaderboard(suite);
  renderPublished();
  taskOptions(suite.local_tasks);
  const previousMode = form.elements.mode.value;
  form.elements.mode.replaceChildren(...suite.local_modes.map(mode => new Option(
    mode === "univariate" ? "Univariate" : "Multivariate", mode)));
  if (suite.local_modes.includes(previousMode)) form.elements.mode.value = previousMode;
  updateButtons();
  if (sameSuite) updateRun(job);
  else {
    progress.hidden = byId("benchmark-cancel").hidden = byId("benchmark-resume").hidden = byId("benchmark-log").hidden = true;
    status("");
  }
}

for (const button of suites) button.addEventListener("click", () => { if (catalog) showSuite(button.value); });
for (const id of ["benchmark-search", "benchmark-frequency", "benchmark-horizon", "benchmark-metric"]) {
  byId(id).addEventListener("input", renderPublished);
}

function selectedTasks() {
  return [...byId("benchmark-tasks").querySelectorAll("input:checked")].map(input => input.value);
}

function selectedModels() {
  return [...byId("benchmark-models").querySelectorAll("input:checked")].map(input => input.value);
}

function updateScope() {
  const full = form.elements.scope.value === "full";
  const scopeNote = byId("benchmark-scope-note");
  const count = catalog.suites[suiteKey].full_task_count;
  byId("benchmark-tasks").hidden = byId("benchmark-mode-label").hidden = full;
  scopeNote.hidden = !full;
  scopeNote.textContent = `Run all ${count} official tasks per model using historical targets. ` +
    "Large datasets and rolling test windows can take hours or longer. Stop and resume from completed tasks.";
  byId("benchmark-submit").textContent = full ? "Run full suite" : "Run selected tasks";
}

function updateButtons() {
  updateScope();
  const unavailable = Boolean(catalog.suites[suiteKey].local_unavailable);
  choices.disabled = busy || unavailable;
  for (const button of suites) button.disabled = busy;
  byId("benchmark-submit").disabled = choices.disabled || !selectedModels().length ||
    (form.elements.scope.value !== "full" && !selectedTasks().length);
  byId("benchmark-resume").disabled = choices.disabled || (job?.request.models || catalog.model_order.slice(0, 1))
    .some(key => catalog.models[key]?.unavailable);
}

function status(message, error = false) {
  const label = byId("benchmark-status");
  label.textContent = message;
  label.classList.toggle("error", error);
}

function modelOptions() {
  const preferred = catalog.model_order;
  const first = preferred.find(key => !catalog.models[key].unavailable);
  byId("benchmark-models").replaceChildren(...preferred.map(key => {
    const model = catalog.models[key];
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = key;
    input.disabled = Boolean(model.unavailable);
    input.checked = key === first;
    label.append(input, model.name + (model.unavailable ? " · " + model.unavailable : ""));
    return label;
  }));
}

function taskOptions(tasks) {
  byId("benchmark-tasks").replaceChildren(...Object.entries(tasks).map(([key, task], index) => {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = key;
    input.checked = index === 0;
    label.append(input, `${task.name} · ${task.frequency} · ${task.horizon} steps`);
    return label;
  }));
}

function setRunOptions(request) {
  form.elements.scope.value = request.scope || "selected";
  form.elements.mode.value = request.mode;
  const models = request.models || catalog.model_order.slice(0, 1);
  for (const input of byId("benchmark-tasks").querySelectorAll("input")) input.checked = request.tasks.includes(input.value);
  for (const input of byId("benchmark-models").querySelectorAll("input")) {
    input.checked = !input.disabled && models.includes(input.value);
  }
}

async function recent() {
  const runs = await api("jobs?kind=series-benchmark");
  const pick = byId("benchmark-recent");
  pick.replaceChildren(new Option("Choose a run", ""), ...runs.map(run => new Option(
    `${catalog.suites[run.request.suite]?.name || "GIFT-Eval"} · ${run.request.mode} · ${run.request.scope === "full" ? "Full suite" : `${run.request.tasks.length} task(s)`} · ${run.state}`, run.id)));
  if (job?.id) pick.value = job.id;
}

function trace(name, x, y, color) {
  return {name, x, y, type: "scatter", mode: "lines", line: {color}};
}

function benchmarkRuns(result) {
  return result.runs || [result];
}

function drawExample() {
  const key = examplePicker.value;
  const runs = benchmarkRuns(job.result);
  const samples = runs.map(run => ({name: run.model_name || run.manifest.model,
    example: run.tasks.find(task => task.key === key)?.example})).filter(item => item.example);
  if (!samples.length) return;
  const sample = samples[0].example;
  const id = job.id + key;
  if (drawnTask !== id) fullRange = null;
  drawnTask = id;
  const revision = ++drawRevision;
  const future = sample.timestamps.slice(sample.history.length);
  const traces = [
    trace("History", sample.timestamps.slice(0, sample.history.length), sample.history, "#65dfa7"),
    trace("Observed", future, sample.actual, "#ffd18e"),
  ];
  const colors = [["#c3b5ff", "rgba(195,181,255,.16)"], ["#89d5ff", "rgba(137,213,255,.16)"],
    ["#f6a8d0", "rgba(246,168,208,.16)"]];
  for (const [index, item] of samples.entries()) {
    const [color, fill] = colors[index];
    traces.push(
      {...trace("P10", future, item.example.p10, "transparent"), legendgroup: item.name, showlegend: false, hoverinfo: "skip"},
      {...trace("P10–P90", future, item.example.p90, "transparent"), legendgroup: item.name, showlegend: false,
        fill: "tonexty", fillcolor: fill, hoverinfo: "skip"},
      {...trace(item.name, future, item.example.median, color), legendgroup: item.name},
    );
  }
  const theme = getComputedStyle(document.documentElement);
  Plotly.react(plot, traces, {
    height: height.valueAsNumber, uirevision: id, hovermode: "x unified",
    paper_bgcolor: theme.getPropertyValue("--surface"), plot_bgcolor: theme.getPropertyValue("--surface"),
    font: {color: theme.getPropertyValue("--text")}, legend: {orientation: "h"},
    margin: {t: 18, b: 55, l: 70, r: 18}, xaxis: {type: "date"},
  }, {responsive: true, displaylogo: false, scrollZoom: true}).then(() => {
    if (revision === drawRevision && !fullRange) fullRange = plot._fullLayout.xaxis.range.slice();
  });
}

bindChartHeight(height, () => {
  if (plot._fullLayout) Plotly.relayout(plot, {height: height.valueAsNumber});
});
for (const button of document.querySelectorAll('[data-zoom-chart="benchmark-chart"]')) {
  button.addEventListener("click", () => {
    if (!fullRange) return;
    const action = button.dataset.zoom;
    if (button.dataset.zoomAxis !== "value") return zoomChart(plot, action, fullRange);
    if (action !== "fit") return zoomChartValues(plot, action);
    const options = fitValueOptions(plot);
    if (options["yaxis.range"]) return Plotly.relayout(plot, options);
  });
}
examplePicker.addEventListener("change", drawExample);

function renderFullComparison(run) {
  const comparison = run.result.leaderboard;
  byId("benchmark-full-ranking").hidden = !comparison;
  byId("benchmark-result-title").textContent = comparison ? "Full-suite results" : "Selected task results";
  if (!comparison) return;
  const fev = run.request.suite === "fev-bench";
  const metrics = fev ? {win_rate: "SQL win rate (%)", skill_score: "SQL skill score (%)"}
    : {mase: "Normalized MASE", crps: "Normalized CRPS"};
  const revision = comparison.snapshot_revision.slice(0, 12);
  byId("benchmark-full-note").textContent = `Snapshot ${comparison.snapshot_date} · ${revision} · ${comparison.task_count} official tasks. ` +
    (fev ? "Win rates use the published SQL peer pool. Skill is relative to Seasonal Naive. "
      : "Scores are geometric means relative to Seasonal Naive. ") +
    "Positions are estimates against published scores. Local runs forecast targets independently and use no external covariates.";
  const headings = Object.values(metrics).flatMap(label => [label, "Position in snapshot"]);
  const scorePosition = score => score.position == null ? `Scored ${score.coverage}/${comparison.task_count}`
    : `${score.position} of ${score.peers + 1}${score.ties ? " (tie)" : ""}`;
  table("benchmark-full-table", ["Model", ...headings], comparison.rows.map(row => [
    row.model, ...Object.keys(metrics).flatMap(metric => [row.scores[metric].score, scorePosition(row.scores[metric])]),
  ]));
}

function renderRun(run) {
  renderFullComparison(run);
  const runs = benchmarkRuns(run.result);
  const {manifest, tasks} = runs[0];
  byId("benchmark-download").href = apiRoot + `benchmarks/${run.id}/metrics.csv`;
  byId("benchmark-saved").href = `${page}/${run.id}`;
  const metrics = catalog.suites[run.request.suite].local_metrics;
  table("benchmark-local-table", ["Task", "Model", "Forecast windows", "Horizon", ...Object.values(metrics), "Seconds"],
    tasks.flatMap(task => runs.map(result => {
      const row = result.tasks.find(candidate => candidate.key === task.key);
      return [task.name, result.model_name || result.manifest.model, row.windows, row.horizon,
        ...Object.keys(metrics).map(key => row.metrics[key]), row.seconds];
    })));
  const manifestList = byId("benchmark-manifest");
  const keys = {
    mode: "Mode", machine: "Machine",
    dataset: "Dataset", dataset_revision: "Dataset revision", gift_evaluator_revision: "GIFT-Eval revision",
    fev_evaluator_revision: "FEV evaluator revision", fev: "FEV version", fev_datasets: "FEV Datasets version",
    time_evaluator_revision: "TIME evaluator revision", timebench: "TIME version",
    leaderboard_revision: "Reference revision", inputs: "Forecast inputs",
    gluonts: "GluonTS version", datasets: "Datasets version",
  };
  const details = Object.entries(keys).filter(([key]) => manifest[key] != null).map(([key, label]) => [label, manifest[key]]);
  for (const result of runs) {
    const info = result.manifest;
    details.push([result.model_name || info.model,
      [info.model_revision, info.device, info.timesfm && "TimesFM " + info.timesfm,
        info.chronos && "Chronos " + info.chronos, info.torch && "PyTorch " + info.torch,
        info.google_protocol_revision && "Google protocol " + info.google_protocol_revision].filter(Boolean).join(" · ")]);
  }
  manifestList.replaceChildren(...details.flatMap(([label, text]) => {
    const term = document.createElement("dt");
    const value = document.createElement("dd");
    term.textContent = label;
    value.textContent = cell(text);
    return [term, value];
  }));
  examplePicker.replaceChildren(...tasks.map(task => new Option(task.name, task.key)));
  if (catalog.suites[suiteKey].local) {
    byId("benchmark-result").hidden = false;
    drawExample();
  }
}

function updateRun(run) {
  progress.hidden = byId("benchmark-cancel").hidden = !busy;
  byId("benchmark-resume").hidden = !["cancelled", "failed"].includes(run.state);
  byId("benchmark-log").hidden = run.state === "queued";
  byId("benchmark-log").href = apiRoot + `benchmarks/${run.id}/log`;
  const update = run.progress;
  if (update?.total) {
    progress.max = update.total;
    progress.value = update.done;
  } else progress.removeAttribute("value");
  const message = busy ? update?.message || "Queued…" : run.state === "completed" ? (run.request.scope === "full" ? "Full suite complete." : "Selected tasks complete.") : `Run ${run.state}.`;
  status(run.error || message, run.state === "failed");
  if (run.result) renderRun(run);
}

async function follow(run) {
  for (;;) {
    job = run;
    busy = ["queued", "running"].includes(run.state);
    updateButtons();
    updateRun(run);
    if (!busy) {
      await recent();
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 800));
    run = await api("jobs/" + run.id);
  }
}

async function start(request) {
  if (busy) return;
  busy = true;
  updateButtons();
  byId("benchmark-result").hidden = true;
  status("Submitting benchmark…");
  try {
    const run = await api("jobs/series-benchmark", request);
    history.replaceState(null, "", page + "/" + run.id);
    await follow(run);
  } catch (error) {
    status(error.message, true);
  } finally {
    busy = false;
    progress.hidden = byId("benchmark-cancel").hidden = true;
    updateButtons();
  }
}

form.addEventListener("change", updateButtons);
form.addEventListener("submit", event => {
  event.preventDefault();
  const scope = form.elements.scope.value;
  const full = scope === "full";
  start({suite: suiteKey, scope, mode: full ? "univariate" : form.elements.mode.value,
    tasks: full ? [] : selectedTasks(), models: selectedModels()});
});
byId("benchmark-resume").addEventListener("click", () => {
  const stopped = job;
  setRunOptions(stopped.request);
  start({...stopped.request, resume_from: stopped.id});
});
byId("benchmark-cancel").addEventListener("click", async () => {
  try {
    await api(`jobs/${job.id}/cancel`, {});
  } catch (error) {
    status(error.message, true);
  }
});
byId("benchmark-recent").addEventListener("change", event => {
  if (event.target.value) location.assign(page + "/" + encodeURIComponent(event.target.value));
});

(async () => {
  try {
    catalog = await api("benchmarks");
    byId("benchmark-loading").hidden = true;
    modelOptions();
    showSuite(suiteKey);
    updateButtons();
    await recent();
    const id = document.body.dataset.jobId;
    if (id) {
      const run = await api("jobs/" + encodeURIComponent(id));
      if (run.kind !== "series-benchmark") throw new Error("This saved run belongs to a different screen.");
      showSuite(run.request.suite);
      setRunOptions(run.request);
      await follow(run);
    }
  } catch (error) {
    if (catalog) status(error.message, true);
    else byId("benchmark-loading").textContent = error.message;
  }
})();
