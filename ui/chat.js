// Chat with the Ollama models on the connected rig.
import { $, h, plain, speed, uuid } from "./dom.js";

let send = () => false, answer = null, host = "", paused = false, models = null;
export const setSender = (fn) => { send = fn; };

export function connected(name) {
  if (name !== host) for (const old of $("feed").querySelectorAll(".msg")) old.remove(); // someone else's rig: new chat
  host = name;
  models = null;
  refresh();
}
export function disconnected() { if (answer) finish("Stopped: disconnected", true); }
export function setPaused(value) { paused = value; refresh(); }

export function setModels(list) {
  const names = (list ?? []).map((m) => m.name), select = $("model"), before = select.value;
  if (names.join() !== (models ?? []).map((m) => m.name).join() || !select.options.length) {
    select.replaceChildren(...(list ?? []).map((m) => h("option", { value: m.name, textContent: `${m.name} · ${m.size_gb} GB` })));
    if (names.includes(before)) select.value = before;
  }
  models = list ?? [];
  $("chat-hint").textContent = names.length
    ? `The model runs on ${host}, so you download nothing. Each question starts fresh: it doesn’t remember the last one.`
    : list ? `${host} has Ollama but no models yet. Your friend can add one with “ollama pull llama3.2”.`
      : `Ollama isn’t running on ${host}. Your friend needs to start it first.`;
  refresh();
}

function refresh() {
  const none = !models?.length;
  $("chat-empty").hidden = Boolean($("feed").querySelector(".msg"));
  if (models === null) $("chat-hint").textContent = "Checking which models your friend has";
  $("model").parentElement.hidden = none;
  $("prompt").disabled = none;
  $("send").disabled = none || paused || Boolean(answer);
  $("send").textContent = answer ? "Answering" : paused ? "Paused" : "Send";
}

function grow() {
  const box = $("prompt");
  box.style.height = "auto";
  box.style.height = `${box.scrollHeight}px`;
}

/** Follow the newest text, unless the reader has scrolled up. */
function follow(change, force = false) {
  const feed = $("feed"), atEnd = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 60;
  change();
  if (atEnd || force) feed.scrollTop = feed.scrollHeight;
}

export function receive(msg) {
  if (!answer || msg.id !== answer.id) return;
  if (msg.type === "llm_queued") {
    answer.meta.textContent = `${answer.model} · ${msg.ahead ? `${msg.ahead + 1} answers ahead of yours` : "yours is next"}`;
  } else if (msg.type === "llm_token") {
    follow(() => {
      answer.text.append(msg.token);
      answer.meta.textContent = `${answer.model} · ${speed(msg.tps)} tok/s`;
    });
    $("rig-tps").textContent = `${speed(msg.tps)} tok/s`;
  } else if (msg.type === "llm_done") {
    finish(`${answer.model} · ${speed(msg.tps)} tok/s · ${msg.tokens} tokens in ${msg.seconds}s`);
  } else {
    finish(`Stopped: ${plain(msg.reason).replace("host paused: ", "")}`, true);
  }
}

function finish(text, bad = false) {
  follow(() => { answer.meta.textContent = text; answer.meta.className = bad ? "bad" : ""; });
  answer = null;
  refresh();
}

$("ask").addEventListener("submit", (event) => {
  event.preventDefault();
  const prompt = $("prompt").value.trim(), model = $("model").value, id = uuid();
  if (!prompt || $("send").disabled || !send({ type: "llm_request", id, model, prompt })) return;
  const text = h("div"), meta = h("footer", { textContent: `${model} · thinking` });
  answer = { id, model, text, meta };
  follow(() => $("feed").append(h("div", { className: "msg me", textContent: prompt }), h("div", { className: "msg them" }, text, meta)), true);
  $("prompt").value = "";
  grow();
  refresh();
});
$("prompt").addEventListener("input", grow);
$("prompt").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("ask").requestSubmit(); }
});
