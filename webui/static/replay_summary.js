"use strict";

const replayImprovementFields = {mae: "mae_improvement_pct", rmse: "rmse_improvement_pct", mape_pct: "mape_improvement_pct"};

function beatsReplayBaseline(model, metric, baseline) {
  return !model.is_baseline && Number.isFinite(model[metric]) &&
    Number.isFinite(baseline?.[metric]) && model[metric] < baseline[metric];
}

function replaySummaryTable(models, formatValue, includeCoverage) {
  const number = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2});
  const percentage = value => value == null ? "—" : number.format(value) + "%";
  const errors = ["mae", "rmse", "mape_pct"];
  const signedNumber = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2, signDisplay: "exceptZero"});
  const columns = [
    ["model_name", "Model", value => value],
    ["mae", "MAE", formatValue],
    ["rmse", "RMSE", formatValue],
    ["mape_pct", "MAPE", percentage],
    ["scored_rows", "Scored rows", number.format],
    ["mape_scored_rows", "MAPE scored rows", number.format],
  ];
  if (includeCoverage) {
    columns.push(["coverage", "P10–P90 coverage", value => percentage(value == null ? null : 100 * value)]);
  }
  const lowest = Object.fromEntries(errors.map(key => [
    key, Math.min(...models.map(model => model[key]).filter(Number.isFinite)),
  ]));

  const table = document.createElement("table");
  table.createCaption().textContent = "Historical replay summary";
  const header = table.createTHead().insertRow();
  const body = table.createTBody();
  const rows = models.map(model => {
    const row = body.insertRow();
    row.classList.toggle("replay-baseline", Boolean(model.is_baseline));
    for (const [key, , format] of columns) {
      const cell = row.insertCell();
      cell.textContent = format(model[key]);
      if (Number.isFinite(model[key]) && model[key] === lowest[key]) {
        cell.classList.add("replay-best-error");
        const label = document.createElement("span");
        label.className = "sr-only";
        label.textContent = " (lowest error)";
        cell.append(label);
      }
      const improvement = model[replayImprovementFields[key]];
      if (Number.isFinite(improvement)) {
        const difference = document.createElement("span");
        difference.className = improvement > 0 ? "replay-baseline-badge" : "replay-baseline-difference";
        difference.textContent = signedNumber.format(improvement) + "% vs baseline";
        cell.append(difference);
      }
    }
    return {model, row};
  });

  const sortHeaders = new Map();
  let sortKey;
  let direction;
  for (const [key, title] of columns) {
    const cell = document.createElement("th");
    cell.scope = "col";
    header.append(cell);
    if (!errors.includes(key) && key !== "scored_rows") {
      cell.textContent = title;
      continue;
    }
    const button = document.createElement("button");
    button.type = "button";
    button.className = "replay-sort";
    button.textContent = title + " ";
    const arrow = document.createElement("span");
    arrow.setAttribute("aria-hidden", "true");
    arrow.textContent = "↕";
    button.append(arrow);
    cell.append(button);
    sortHeaders.set(key, {cell, arrow});
    button.addEventListener("click", () => {
      direction = sortKey === key ? -direction : key === "scored_rows" ? -1 : 1;
      sortKey = key;
      for (const [column, indicator] of sortHeaders) {
        if (column === key) indicator.cell.setAttribute("aria-sort", direction === 1 ? "ascending" : "descending");
        else indicator.cell.removeAttribute("aria-sort");
        indicator.arrow.textContent = column !== key ? "↕" : direction === 1 ? "↑" : "↓";
      }
      const sorted = [...rows].sort(({model: left}, {model: right}) => {
        const a = left[key];
        const b = right[key];
        if (!Number.isFinite(a)) return Number.isFinite(b) ? 1 : 0;
        if (!Number.isFinite(b)) return -1;
        return direction * (a - b);
      });
      body.append(...sorted.map(({row}) => row));
    });
  }
  return table;
}

function replayBaselineBadge() {
  const badge = document.createElement("span");
  badge.className = "replay-baseline-badge";
  badge.textContent = "Beats baseline";
  return badge;
}

async function replayChartPng(bars, metric, view, emptyMessage = "") {
  const improvement = view === "improvement";
  const rows = [...bars.children];
  const theme = getComputedStyle(bars);
  const muted = theme.getPropertyValue("--muted");
  const accent = theme.getPropertyValue("--accent");
  const width = 1000;
  const padding = 30;
  const rowHeight = 54;
  const height = 112 + Math.max(1, rows.length) * rowHeight;
  const trackStart = 350;
  const trackWidth = 480;
  const canvas = document.createElement("canvas");
  canvas.width = width * 2;
  canvas.height = height * 2;
  const ctx = canvas.getContext("2d");
  ctx.scale(2, 2);
  ctx.fillStyle = theme.getPropertyValue("--surface");
  ctx.fillRect(0, 0, width, height);
  ctx.fillStyle = theme.color;
  ctx.font = "bold 24px system-ui";
  ctx.fillText(`Historical replay · ${metric}`, padding, 38);
  ctx.fillStyle = muted;
  ctx.font = "15px system-ui";
  ctx.fillText(improvement ? "Improvement vs last-value baseline (%)" : "Raw error", padding, 64);
  if (rows.length) {
    ctx.textAlign = "center";
    ctx.fillText(improvement ? "0% baseline" : "0", trackStart + (improvement ? trackWidth / 2 : 0), 90);
    ctx.textAlign = "left";
  } else {
    ctx.fillText(emptyMessage, padding, 110);
  }

  for (const [index, row] of rows.entries()) {
    const [name, track, score] = row.children;
    const bar = track.firstElementChild;
    const y = 113 + index * rowHeight;
    ctx.fillStyle = theme.color;
    ctx.font = row.classList.contains("replay-baseline") ? "bold 16px system-ui" : "16px system-ui";
    ctx.fillText(name.firstChild.textContent, padding, y + 3, trackStart - padding - 16);
    if (name.lastElementChild) {
      ctx.fillStyle = accent;
      ctx.font = "13px system-ui";
      ctx.fillText(name.lastElementChild.textContent, padding, y + 21);
    }
    ctx.fillStyle = getComputedStyle(track).backgroundColor;
    ctx.fillRect(trackStart, y - 8, trackWidth, 14);
    const left = Number.parseFloat(bar.style.left || "0") / 100;
    const extent = Number.parseFloat(bar.style.width) / 100;
    ctx.fillStyle = getComputedStyle(bar).backgroundColor;
    ctx.fillRect(trackStart + left * trackWidth, y - 8, extent * trackWidth, 14);
    if (improvement) {
      ctx.fillStyle = muted;
      ctx.fillRect(trackStart + trackWidth / 2, y - 11, 1, 20);
    }
    ctx.fillStyle = theme.color;
    ctx.font = "16px system-ui";
    ctx.fillText(score.textContent, trackStart + trackWidth + 18, y + 3, width - trackStart - trackWidth - 36);
  }

  const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
  if (!blob) throw new Error("PNG encoding failed.");
  return blob;
}

function downloadReplayFile(blob, filename) {
  const url = URL.createObjectURL(blob);
  const download = document.createElement("a");
  download.href = url;
  download.download = filename;
  document.body.append(download);
  download.click();
  download.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function replayPngFilename(metric, view) {
  return `historical-replay-${metric.toLowerCase()}-${view}.png`;
}

// Store ZIP entries without recompressing the PNGs.
async function replayChartsZip(files) {
  const entries = [];
  const directory = [];
  let offset = 0;
  let directorySize = 0;
  for (const {name, blob} of files) {
    const filename = new TextEncoder().encode(name);
    const bytes = new Uint8Array(await blob.arrayBuffer());
    let crc = 0xffffffff;
    for (const byte of bytes) {
      crc ^= byte;
      for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ ((crc & 1) ? 0xedb88320 : 0);
    }
    crc = (crc ^ 0xffffffff) >>> 0;

    const local = new DataView(new ArrayBuffer(30));
    local.setUint32(0, 0x04034b50, true);
    local.setUint16(4, 20, true);
    local.setUint16(12, 0x21, true);
    local.setUint32(14, crc, true);
    local.setUint32(18, bytes.length, true);
    local.setUint32(22, bytes.length, true);
    local.setUint16(26, filename.length, true);
    entries.push(local.buffer, filename, bytes);

    const central = new DataView(new ArrayBuffer(46));
    central.setUint32(0, 0x02014b50, true);
    central.setUint16(4, 20, true);
    central.setUint16(6, 20, true);
    central.setUint16(14, 0x21, true);
    central.setUint32(16, crc, true);
    central.setUint32(20, bytes.length, true);
    central.setUint32(24, bytes.length, true);
    central.setUint16(28, filename.length, true);
    central.setUint32(42, offset, true);
    directory.push(central.buffer, filename);
    directorySize += central.byteLength + filename.length;
    offset += local.byteLength + filename.length + bytes.length;
  }

  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true);
  end.setUint16(8, files.length, true);
  end.setUint16(10, files.length, true);
  end.setUint32(12, directorySize, true);
  end.setUint32(16, offset, true);
  return new Blob([...entries, ...directory, end.buffer], {type: "application/zip"});
}

function replaySummaryChart(models, formatValue, path, mainChart, chartPanels) {
  const metrics = [["mae", "MAE"], ["rmse", "RMSE"], ["mape_pct", "MAPE"]];
  const baseline = models.find(model => model.is_baseline);
  const percentage = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2});
  const signedPercentage = new Intl.NumberFormat(undefined, {maximumFractionDigits: 2, signDisplay: "exceptZero"});
  const section = document.createElement("section");
  section.className = "replay-chart";
  const controls = document.createElement("div");
  controls.className = "replay-chart-controls";
  const label = document.createElement("label");
  const picker = document.createElement("select");
  picker.replaceChildren(...metrics.map(([key, name]) => new Option(name, key)));
  label.append("Chart metric", picker);
  const viewLabel = document.createElement("label");
  const viewPicker = document.createElement("select");
  viewPicker.replaceChildren(new Option("Raw error", "raw"), new Option("Improvement vs baseline (%)", "improvement"));
  viewLabel.append("Chart view", viewPicker);
  const downloadButton = document.createElement("button");
  downloadButton.type = "button";
  downloadButton.textContent = "Download chart PNG";
  downloadButton.addEventListener("click", async () => {
    try {
      const metric = picker.selectedOptions[0].textContent;
      const view = viewPicker.value;
      downloadReplayFile(await replayChartPng(bars, metric, view), replayPngFilename(metric, view));
    } catch {
      empty.textContent = "Could not download the chart PNG.";
      empty.hidden = false;
    }
  });
  const downloadAll = document.createElement("button");
  downloadAll.type = "button";
  downloadAll.textContent = "Download all charts (ZIP)";
  controls.append(label, viewLabel, downloadButton, downloadAll);
  const bars = document.createElement("ul");
  bars.className = "replay-chart-bars";
  const empty = document.createElement("p");
  empty.className = "model-context";
  empty.setAttribute("role", "status");
  section.append(controls, bars, empty);

  function renderBars(target, metric, title, view) {
    const improvement = view === "improvement";
    const field = improvement ? replayImprovementFields[metric] : metric;
    const scored = models.map(model => ({model, value: model[field]}))
      .filter(({value}) => Number.isFinite(value));
    if (improvement && scored.length && baseline) scored.push({model: baseline, value: 0});
    scored.sort((a, b) => improvement ? b.value - a.value : a.value - b.value);
    target.classList.toggle("replay-chart-improvement", improvement);
    target.setAttribute("aria-label", improvement ? `${title} improvement vs baseline by model` : `${title} by model`);
    const scale = Math.max(0, ...scored.map(({value}) => Math.abs(value)));
    const lowest = scored[0]?.value;
    target.replaceChildren(...scored.map(({model, value}) => {
      const row = document.createElement("li");
      row.classList.toggle("replay-baseline", Boolean(model.is_baseline));
      const name = document.createElement("span");
      name.textContent = model.model_name;
      if (!improvement && beatsReplayBaseline(model, metric, baseline)) name.append(replayBaselineBadge());
      const track = document.createElement("span");
      track.className = "replay-chart-track";
      track.setAttribute("aria-hidden", "true");
      const bar = document.createElement("span");
      bar.className = "replay-chart-bar";
      if (improvement) {
        const extent = scale > 0 ? 50 * Math.abs(value) / scale : 0;
        bar.style.width = `${extent}%`;
        bar.style.left = `${value < 0 ? 50 - extent : 50}%`;
        bar.classList.toggle("replay-chart-gain", value > 0);
        bar.classList.toggle("replay-chart-loss", value < 0);
      } else {
        bar.style.width = scale > 0 ? `${100 * value / scale}%` : "0%";
        bar.classList.toggle("replay-chart-lowest", value === lowest);
      }
      track.append(bar);
      const score = document.createElement("span");
      score.className = "replay-chart-score";
      if (improvement) score.textContent = signedPercentage.format(value) + "%";
      else score.textContent = metric === "mape_pct" ? percentage.format(value) + "%" : formatValue(value);
      row.append(name, track, score);
      return row;
    }));
    if (scored.length) return "";
    return improvement ? `No ${title} improvements available for this replay.` : `No ${title} scores for this replay.`;
  }

  function renderChart() {
    const title = picker.selectedOptions[0].textContent;
    const message = renderBars(bars, picker.value, title, viewPicker.value);
    empty.textContent = message;
    empty.hidden = !message;
    bars.hidden = Boolean(message);
    downloadButton.disabled = Boolean(message);
  }

  downloadAll.addEventListener("click", async () => {
    downloadAll.disabled = true;
    const exportBars = document.createElement("ul");
    exportBars.className = bars.className;
    exportBars.hidden = true;
    section.append(exportBars);
    try {
      const charts = [
        {name: "historical-replay-history-and-forecast.png", graph: mainChart},
        ...chartPanels.filter(({panel}) => !panel.hidden),
      ];
      const chartFiles = await Promise.all(charts.map(async ({name, graph}) => {
        await graph.replayRender;
        const image = await Plotly.toImage(graph, {format: "png", scale: 2});
        return {name, blob: await fetch(image).then(response => response.blob())};
      }));
      const exports = [
        ["historical-replay-summary.csv", "summary.csv"],
        ["historical-replay-side-by-side.csv", "predictions.csv?layout=wide"],
        ["historical-replay-run-settings.json", "settings.json"],
      ];
      const files = await Promise.all(exports.map(async ([name, endpoint]) => {
        const response = await fetch("/api/research/" + path + "/" + endpoint);
        if (!response.ok) throw new Error("Could not load " + name + ".");
        return {name, blob: await response.blob()};
      }));
      files.push(...chartFiles);
      for (const [metric, title] of metrics) {
        for (const view of ["raw", "improvement"]) {
          const message = renderBars(exportBars, metric, title, view);
          files.push({name: replayPngFilename(title, view), blob: await replayChartPng(exportBars, title, view, message)});
        }
      }
      downloadReplayFile(await replayChartsZip(files), "historical-replay-charts.zip");
    } catch {
      empty.textContent = "Could not download the chart ZIP.";
      empty.hidden = false;
    } finally {
      exportBars.remove();
      downloadAll.disabled = false;
    }
  });

  picker.addEventListener("change", renderChart);
  viewPicker.addEventListener("change", renderChart);
  renderChart();
  return section;
}

async function showReplaySummary(load, path, formatValue, {includeCoverage = false, mainChart, chartPanels = []} = {}) {
  const view = document.getElementById("replay-summary");
  // Each refresh owns its own token, including retries of the same saved run.
  const token = Symbol();
  view.replayRequest = token;
  view.hidden = true;
  if (!path) return;
  try {
    const models = await load(path + "/summary.json");
    if (view.replayRequest !== token) return;
    const table = document.createElement("div");
    table.className = "result-table";
    table.append(replaySummaryTable(models, formatValue, includeCoverage));
    view.replaceChildren(table, replaySummaryChart(models, formatValue, path, mainChart, chartPanels));
  } catch (error) {
    if (view.replayRequest !== token) return;
    view.textContent = "Could not load the replay summary. " + error.message;
  }
  view.hidden = false;
}
