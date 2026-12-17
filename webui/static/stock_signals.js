"use strict";

const signalPercent = new Intl.NumberFormat("en-US", {
  style: "percent", signDisplay: "exceptZero", minimumFractionDigits: 2, maximumFractionDigits: 2,
});
const signalDate = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", dateStyle: "medium", timeStyle: "long",
});
const stockSignalStyles = {
  Buy: {symbol: "triangle-up", color: "#65dfa7"},
  Sell: {symbol: "triangle-down", color: "#ff838f"},
  Hold: {symbol: "diamond", color: "#ffd18e"},
};

function stockSignalTraces(model, signals, labelMarker = false) {
  const safeName = model.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
  return Object.entries(stockSignalStyles).flatMap(([side, marker]) => {
    const points = signals.filter(signal => signal.side === side);
    if (!points.length) return [];
    return [{
      name: side + " signal", type: "scatter", mode: labelMarker ? "markers+text" : "markers",
      x: points.map(point => point.cutoff), y: points.map(point => point.baseline),
      marker: {...marker, size: 13, line: {color: "#0c121b", width: 1.5}},
      ...(labelMarker ? {text: [side], textposition: "top center", textfont: {color: marker.color}} : {}),
      customdata: points.map(point => [
        safeName, signalDate.format(new Date(point.cutoff)), signalDate.format(new Date(point.target)),
        point.horizon, point.forecast, signalPercent.format(point.predicted_return),
        point.buy_threshold_bps, point.sell_threshold_bps,
      ]),
      hovertemplate: `<b>${side} signal · %{customdata[0]}</b><br>Cutoff %{customdata[1]}<br>` +
        "Cutoff close %{y:$,.2f}<br>Target %{customdata[2]} · %{customdata[3]} bars ahead" +
        "<br>Predicted close %{customdata[4]:$,.2f}<br>Predicted move %{customdata[5]}" +
        "<br>Buy threshold %{customdata[6]} bps · Sell threshold %{customdata[7]} bps<extra></extra>",
    }];
  });
}
