"use strict";

function modelRegistry(api, endpoint, linksFor, onRefresh) {
  const list = document.getElementById("registry-models");
  const status = document.getElementById("registry-status");
  const timestamp = new Intl.DateTimeFormat("en-US", {dateStyle: "medium", timeStyle: "long"});
  let entries = [];
  let revision = 0;

  function showStatus(text, error = false) {
    status.textContent = text;
    status.classList.toggle("error", error);
  }

  function action(label, apply) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.addEventListener("click", apply);
    return button;
  }

  function modelRow(model) {
    const row = document.createElement("details");
    row.className = "registry-model";
    row.dataset.modelKey = model.key;
    const heading = document.createElement("summary");
    const name = document.createElement("strong");
    name.textContent = model.name;
    const state = document.createElement("span");
    state.textContent = model.published ? "Published" : "Unpublished";
    state.className = "model-context";
    heading.append(name, state);
    if (model.created_at) {
      const created = document.createElement("time");
      created.dateTime = model.created_at;
      created.textContent = timestamp.format(new Date(model.created_at));
      created.className = "model-context";
      heading.append(created);
    }
    const entries = document.createElement("dl");
    const train = model.training || {};
    const windows = model.windows || {};
    const values = [
      ["Base model", model.base_model?.name], ["Base revision", model.base_model?.revision],
      ["Created", model.created_at ? timestamp.format(new Date(model.created_at)) : "Unavailable for this checkpoint"],
      ["Training source", model.dataset_name], ["Source path", model.source_path],
      ["Dataset ID", model.dataset_id], ["Dataset short name", model.dataset_short_name],
      ["Symbol", model.symbol], ["Timestamp column", model.timestamp_column], ["Target", model.value_column],
      ["Cadence", model.cadence || model.interval], ["Missing values", model.missing], ["Price basis", model.adjustment],
      ["Train start", train.train_start || train.start], ["Train end", train.train_end], ["Validation end", train.validation_end],
      ["Held-out start", train.test_start], ["Held-out end", train.test_end],
      ["Input steps", model.lookback], ["Forecast steps", model.horizon],
      ["Training windows", windows.train_windows], ["Validation windows", windows.validation_windows],
      ["Epochs", train.epochs], ["Best epoch", model.best_epoch], ["Validation loss", model.validation_loss],
      ["Batch size", train.batch_size], ["Learning rate", train.learning_rate], ["Seed", train.seed], ["Stride", train.stride],
      ["Runtime", model.runtime], ["Checkpoint version", model.version],
      ["Model revision", model.revision], ["Training snapshot SHA-256", model.snapshot_sha256],
    ];
    for (const [label, value] of values) {
      if (value == null || value === "") continue;
      const term = document.createElement("dt");
      term.textContent = label;
      const definition = document.createElement("dd");
      definition.textContent = value;
      entries.append(term, definition);
    }
    const actions = document.createElement("div");
    actions.className = "experiment-actions";
    for (const [label, href] of linksFor(model)) {
      const link = document.createElement("a");
      link.textContent = label;
      link.href = href;
      actions.append(link);
    }
    async function mutate(options, success) {
      for (const button of actions.querySelectorAll("button")) button.disabled = true;
      showStatus("");
      try {
        const result = await api(endpoint + "/" + encodeURIComponent(model.key), options);
        showStatus(result.storage_removed === false ? "Model removed from the registry. Check the server log for checkpoint cleanup." : success);
        await refresh();
      } catch (error) {
        showStatus(error.message, true);
      } finally {
        for (const button of actions.querySelectorAll("button")) button.disabled = false;
      }
    }

    const publish = action(model.published ? "Unpublish" : "Publish", () => mutate({
      method: "PATCH", headers: {"Content-Type": "application/json"}, body: JSON.stringify({published: !model.published}),
    }, model.published ? "Model unpublished." : "Model published for Forecast and Backtest."));
    const remove = action("Delete model", () => {
      if (window.confirm(`Permanently delete “${model.name}” and its checkpoint? Saved results will still be available.`)) {
        mutate({method: "DELETE"}, "Model deleted.");
      }
    });
    remove.className = "danger";
    actions.append(publish, remove);
    row.append(heading, entries, actions);
    return row;
  }

  async function refresh() {
    const request = ++revision;
    try {
      const models = await api(endpoint);
      if (request !== revision) return;
      entries = models;
      const open = new Set([...list.querySelectorAll("details[open]")].map(row => row.dataset.modelKey));
      list.replaceChildren(...entries.map(model => {
        const row = modelRow(model);
        row.open = open.has(model.key);
        return row;
      }));
      if (!entries.length) list.textContent = "Fine-tuned models appear here after training.";
      onRefresh?.(entries);
    } catch (error) {
      if (request === revision) showStatus(error.message, true);
    }
  }

  function reveal(key) {
    document.getElementById("model-registry").open = true;
    const row = [...list.children].find(element => element.dataset.modelKey === key);
    if (row) {
      row.open = true;
      row.scrollIntoView({block: "nearest"});
    }
  }

  return {refresh, reveal, get: key => entries.find(model => model.key === key)};
}
