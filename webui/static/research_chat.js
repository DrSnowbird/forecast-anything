"use strict";

const form = document.querySelector("#chat-form");
const input = document.querySelector("#chat-message");
const status = document.querySelector("#chat-status");
const conversation = document.querySelector("#conversation");
const messages = [];

function addMessage(role, content) {
  const paragraph = document.createElement("p");
  paragraph.dataset.role = role;
  paragraph.textContent = content;
  conversation.append(paragraph);
  messages.push({role, content: content.slice(0, 4000)});
}

function handleEvent(event) {
  if (event.type === "answer") {
    status.textContent = "";
    addMessage("assistant", event.message);
  } else if (event.type === "run") {
    const link = document.createElement("a");
    link.href = "/research/runs/" + encodeURIComponent(event.run_id);
    link.textContent = "Open replay and track progress";
    conversation.append(link);
  } else {
    status.textContent = event.message;
    status.classList.toggle("error", event.type === "error");
  }
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  const text = input.value.trim();
  if (!text) return;
  addMessage("user", text);
  input.value = "";
  const send = form.querySelector("button");
  send.disabled = true;
  try {
    const response = await fetch("/api/research/chat", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({messages: messages.slice(-8)}),
    });
    if (!response.ok) throw new Error((await response.json()).error || "Chat is unavailable.");
    const stream = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let pending = "";
    for (;;) {
      const item = await stream.read();
      if (item.done) break;
      pending += item.value;
      const parts = pending.split("\n");
      pending = parts.pop();
      for (const line of parts) if (line) handleEvent(JSON.parse(line));
    }
    if (pending.trim()) handleEvent(JSON.parse(pending));
  } catch (error) {
    handleEvent({type: "error", message: error.message});
  } finally {
    send.disabled = false;
    input.focus();
  }
});
