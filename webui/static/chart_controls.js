"use strict";

function zoomChart(chart, action, fullRange) {
  const axis = chart._fullLayout?.xaxis;
  if (!axis || !fullRange) return;
  const resetTime = {"xaxis.range": fullRange};
  if (action === "reset") return Plotly.relayout(chart, {...resetTime, "yaxis.autorange": true});

  const isDate = axis.type === "date";
  const [start, end] = axis.range.map(value => isDate ? axis.d2c(value) : Number(value));
  const span = end - start;
  if (!Number.isFinite(span) || span <= 0) return;
  const factor = 1.5;
  const nextSpan = action === "in" ? span / factor : span * factor;
  if (action === "out") {
    const coordinates = fullRange.map(value => isDate ? axis.d2c(value) : Number(value));
    if (nextSpan >= Math.max(...coordinates) - Math.min(...coordinates)) {
      return Plotly.relayout(chart, resetTime);
    }
  }
  if (nextSpan < (isDate ? 1_000 : 1)) return;
  const center = start + span / 2;
  const range = [center - nextSpan / 2, center + nextSpan / 2];
  Plotly.relayout(chart, {
    "xaxis.range": isDate ? range.map(value => new Date(value).toISOString()) : range,
  });
}

function visibleValueRange(chart, window) {
  const x = chart._fullLayout.xaxis;
  const [start, end] = (window || x.range).map(value => x.type === "date" ? x.d2c(value) : Number(value));
  let low = Infinity;
  let high = -Infinity;
  let hasBars = false;
  for (const trace of chart.data) {
    if (trace.visible === false || trace.visible === "legendonly") continue;
    const series = trace.type === "candlestick" ? [trace.low, trace.high] : [trace.y];
    trace.x.forEach((time, i) => {
      const point = x.d2c(time);
      if (point < start || point > end) return;
      for (const values of series) {
        const value = values[i];
        if (!Number.isFinite(value)) continue;
        low = Math.min(low, value);
        high = Math.max(high, value);
        hasBars ||= trace.type === "bar";
      }
    });
  }
  if (!Number.isFinite(low)) return null;
  if (hasBars) {
    low = Math.min(low, 0);
    high = Math.max(high, 0);
  }
  const pad = (high - low) * .04 || Math.max(Math.abs(low) * .02, .01);
  return [hasBars && low === 0 && high > 0 ? 0 : low - pad,
    hasBars && high === 0 && low < 0 ? 0 : high + pad];
}

function fitValueOptions(pane, window) {
  const range = visibleValueRange(pane, window);
  return range ? {"yaxis.range": range} : {};
}

function zoomChartValues(chart, action) {
  const axis = chart._fullLayout?.yaxis;
  if (!axis) return;
  const [low, high] = axis.range.map(Number);
  const center = low + (high - low) / 2;
  const factor = action === "in" ? 1 / 1.5 : 1.5;
  const half = (high - low) * factor / 2;
  if (Number.isFinite(half) && center - half < center + half) {
    Plotly.relayout(chart, {"yaxis.range": [center - half, center + half]});
  }
}

function bindChartHeight(input, redraw) {
  const key = "kronos." + input.id;
  const amount = document.querySelector('output[for="' + input.id + '"]');
  try {
    input.value = JSON.parse(localStorage.getItem(key)) ?? input.value;
  } catch {}
  const displayHeight = () => {
    amount.value = input.value + " px";
    input.setAttribute("aria-valuetext", input.value + " pixels");
  };
  displayHeight();
  input.addEventListener("input", displayHeight);
  input.addEventListener("change", () => {
    displayHeight();
    try { localStorage.setItem(key, JSON.stringify(input.value)); }
    catch {}
    redraw();
  });
}
