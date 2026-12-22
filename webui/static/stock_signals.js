"use strict";

const signalPercent = new Intl.NumberFormat("en-US", {
  style: "percent", signDisplay: "exceptZero", minimumFractionDigits: 2, maximumFractionDigits: 2,
});
const signalDate = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", dateStyle: "medium", timeStyle: "long",
});

const stockSignalStyles = {
  Buy: {symbol: "triangle-up", color: "#00cc96"},
  Sell: {symbol: "triangle-down", color: "#ef553b"},
  Hold: {symbol: "diamond", color: "#ffa15a"},
};

// Offset signals above/below the price bar so they never overlap the bars.
function signalOffset(side, baseline, predicted, offsetPct = 0.06) {
  const span = Math.abs(predicted - baseline);
  const pad = Math.max(span * 0.1, baseline * offsetPct);
  if (side === "Buy")  return baseline + pad;   // above
  if (side === "Sell") return baseline - pad;   // below
  return baseline;                               // Hold on the bar
}

function stockSignalTraces(model, signals, labelMarker = true) {
  const safeName = model.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
  return Object.entries(stockSignalStyles).flatMap(([side, marker]) => {
    const points = signals.filter(signal => signal.side === side);
    if (!points.length) return [];
    return [{
      name: side + " signal", type: "scatter", mode: labelMarker ? "markers+text" : "markers",
      x: points.map(point => point.cutoff),
      y: points.map((point, i) => signalOffset(side, point.baseline, point.forecast)),
      marker: {...marker, size: 30, line: {color: "#0c121b", width: 2.5}},
      ...(labelMarker ? {
        text: points.map(point => side + " · " + signalPercent.format(point.predicted_return)),
        textposition: "top center",
        textfont: {color: marker.color, size: 16, family: "system-ui, sans-serif", weight: "bold"},
        texttemplate: "%{text}",
      } : {}),
      customdata: points.map(point => [
        safeName, signalDate.format(new Date(point.cutoff)), signalDate.format(new Date(point.target)),
        point.horizon, point.forecast, signalPercent.format(point.predicted_return),
        point.buy_threshold_bps, point.sell_threshold_bps,
      ]),
      hovertemplate: `<b style="color:${marker.color}">${side} signal · %{customdata[0]}</b><br>` +
        "Cutoff %{customdata[1]}<br>" +
        "Cutoff close %{y:$,.2f}<br>Target %{customdata[2]} · %{customdata[3]} bars ahead<br>" +
        "Predicted close %{customdata[4]:$,.2f}<br>Predicted move %{customdata[5]}<br>" +
        "Buy threshold %{customdata[6]} bps · Sell threshold %{customdata[7]} bps<extra></extra>",
    }];
  });
}
