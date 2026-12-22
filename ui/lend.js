// The Lend side: mirrors this computer's HostDaemon over /ws/host and sends it the owner's choices.
import { $, h, sync, toast, banner, money, speed, minutes, plain, flushed, stateBadge, describe } from "./dom.js";
import * as nav from "./nav.js";

const CODE_SECONDS = 60;
let socket = null, state = null, codeEnds = 0, relayUrl = "";

const send = (msg) => { if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(msg)); };
const usable = () => Boolean(state?.connected && state.code && !state.peer && !state.pending_pair);
/** The live invite code, or null while it can't be used. */
export const myCode = () => (usable() ? state.code : null);

export function start(relay) {
  relayUrl = relay;
  socket = new WebSocket(`ws://${location.host}/ws/host`);
  socket.onmessage = ({ data }) => receive(JSON.parse(data));
  socket.onclose = () => {
    state = null;
    setStatus("off", "App not running");
    renderCode();
    setTimeout(() => start(relay), 1500);
  };
}

function receive(msg) {
  if (msg.type === "state") {
    if (msg.state.code !== state?.code) codeEnds = Date.now() + (msg.state.code_expires_in ?? 0) * 1000;
    state = msg.state;
    render();
  } else if (msg.type === "hardware") {
    renderHardware(msg.hardware);
  } else if (msg.type === "notice") {
    toast(plain(msg.text));
  } else if (msg.type === "pair_request") {
    ring(`${msg.borrower_name} wants to use your rig`);
  } else if (msg.type === "job_request") {
    ring(`${msg.job.owner_name} wants to run ${msg.job.filename}`);
  }
}

const ring = (text) => toast(text, nav.current() === "home" ? null : { label: "Review", run: () => nav.show("home") });

// ---- rendering

function setStatus(tone, text) {
  $("status-dot").className = `dot ${tone}`;
  if ($("status-text").textContent !== text) $("status-text").textContent = text;
  $("status").title = text;
}

function render() {
  if (!state.connected) setStatus("off", "Relay offline");
  else if (state.status === "paused") setStatus("paused", "Paused");
  else if (state.peer || state.status === "working") setStatus("busy", "Lending · Active");
  else setStatus("", "Idle & Ready");

  $("host-name").textContent = state.name;
  $("panic").hidden = !(state.peer || state.pending_pair);
  $("simulate").setAttribute("aria-pressed", String(state.simulating));
  banner($("host-pause"), state.pause_reason && `Auto-Paused: ${plain(state.pause_reason)}${flushed(state.last_flush_ms)}`, "amber");

  renderCode();
  renderApprovals();
  renderActivity();
  renderSettings(state.settings);
}

function renderCode() {
  const code = $("code"), { peer, pending_pair: asking } = state ?? {};
  code.className = peer ? "code person" : usable() ? "code" : "code empty";
  code.textContent = peer ? peer.name : usable() ? state.code_display : "--- ---";
  code.title = peer?.name ?? "";
  $("copy").hidden = Boolean(peer);
  $("copy").disabled = !usable();
  $("ttl").hidden = !usable();
  if (!state) $("code-note").textContent = "Start AnyGPU again to get a code. This page reconnects by itself.";
  else if (!state.connected) $("code-note").textContent = `Can’t reach the relay at ${relayUrl}. Trying again.`;
  else if (peer) $("code-note").textContent = "is connected. You get a new code when they leave.";
  else if (asking) $("code-note").textContent = "Your code was used. Allow or deny the request above.";
  else if (!usable()) $("code-note").textContent = "Getting a code";
  else tick();
}

function tick() {
  if (!usable()) return;
  const left = Math.max(0, codeEnds - Date.now()) / 1000;
  $("code-note").textContent = `Rotates in ${Math.ceil(left)}s · single-use`;
  $("ttl-fill").style.transform = `scaleX(${Math.min(1, left / CODE_SECONDS)})`;
}
setInterval(tick, 250);

function card(title, text, answer) {
  const button = (label, className, allow) =>
    h("button", { type: "button", className, textContent: label, onclick: () => answer(allow) });
  return h("section", { className: "card ask-card" }, h("h2", { textContent: title }), h("p", { textContent: text }),
    h("div", { className: "actions" }, button("Allow", "btn main", true), button("Deny", "btn", false)));
}

function renderApprovals() {
  const waiting = state.jobs.filter((job) => job.state === "awaiting_approval").map((job) => ({ id: `job-${job.id}`, job }));
  const { pending_pair: friend } = state;
  if (friend) waiting.unshift({ id: `pair-${friend.borrower_id}`, friend });
  sync($("approvals"), waiting, ({ friend, job }) => {
    if (friend) {
      return card(`${friend.borrower_name} wants to use your rig`,
        "They can chat with your AI models right away. Each render or script asks you again.",
        (allow) => send({ type: "answer_pair", allow }));
    }
    const risk = job.kind === "python"
      ? " A script can read the files on this computer, so only allow it if you trust them."
      : "";
    return card(`${job.owner_name || "Your friend"} wants to run ${job.filename}`,
      `${describe(job)} · stops after ${minutes(job.timeout)}.${risk}`,
      (allow) => send({ type: "approve_job", job_id: job.id, allow }));
  }, () => {});
  nav.setWaiting(waiting.length);
}

function renderActivity() {
  const { stats } = state;
  $("stat-tps").textContent = speed(stats.last_tps);
  $("stat-jobs").textContent = stats.jobs_done;
  $("stat-saved").textContent = money(stats.saved_usd);
  $("host-saved").textContent = `${money(stats.saved_usd)} saved`;
  sync($("host-jobs"), state.jobs.toReversed(),
    () => h("li", {}, h("div", {}, h("strong"), h("span", { className: "fine" })), h("span")),
    (row, job) => {
      row.querySelector("strong").textContent = job.filename;
      row.querySelector(".fine").textContent = [describe(job), job.owner_name && `from ${job.owner_name}`].filter(Boolean).join(" · ");
      stateBadge(row.lastChild, job.state);
    });
}

function renderHardware(hw) {
  const { gpu } = hw;
  $("backend").textContent = gpu.backend;
  $("backend").hidden = false;
  $("hw-gpu").textContent = [gpu.name, gpu.vram_gb && `${gpu.vram_gb} GB`].filter(Boolean).join(" · ");
  $("hw-cpu").textContent = `${hw.cpu_cores} cores · ${hw.ram_gb} GB`;
  $("hw-temp").textContent = `${hw.gpu_temp_c == null ? "No sensor" : `${Math.round(hw.gpu_temp_c)}°C`} · ${Math.round(hw.cpu_pct)}%`;
  $("temp-note").hidden = hw.gpu_temp_c != null;
  const models = hw.ollama?.map((m) => ({ id: m.name, text: m.name }));
  sync($("models"), models?.length ? models : [{ id: "none", text: hw.ollama ? "Ollama has no models yet" : "Ollama isn’t running" }],
    () => h("span", { className: "badge" }), (row, model) => { row.textContent = model.text; });
}

// ---- the owner's controls

const sliders = { "max-temp": ["max_gpu_temp_c", (v) => `${v}°C`], "max-disk": ["max_disk_gb", (v) => `${v} GB`] };
const dragging = new Set();

function paintSlider(id, value) {
  const input = $(id);
  if (value != null) input.value = value;
  $(`${id}-value`).textContent = sliders[id][1](Number(input.value));
  input.style.setProperty("--at", `${((input.value - input.min) / (input.max - input.min)) * 100}%`);
}

function renderSettings(s) {
  for (const id in sliders) if (!dragging.has(id)) paintSlider(id, s[sliders[id][0]]);
  $("pause-input").checked = s.pause_on_input;
  $("quiet").checked = s.quiet_hours_enabled;
  $("quiet-times").hidden = !s.quiet_hours_enabled;
  if (document.activeElement !== $("quiet-start")) $("quiet-start").value = s.quiet_start;
  if (document.activeElement !== $("quiet-end")) $("quiet-end").value = s.quiet_end;
}

const change = (settings) => send({ type: "update_settings", settings });
for (const id in sliders) {
  $(id).addEventListener("input", () => { dragging.add(id); paintSlider(id); });
  $(id).addEventListener("change", () => { dragging.delete(id); change({ [sliders[id][0]]: Number($(id).value) }); });
  paintSlider(id);
}
$("pause-input").addEventListener("change", (e) => change({ pause_on_input: e.target.checked }));
$("quiet").addEventListener("change", (e) => change({ quiet_hours_enabled: e.target.checked }));
$("quiet-start").addEventListener("change", (e) => e.target.value && change({ quiet_start: e.target.value }));
$("quiet-end").addEventListener("change", (e) => e.target.value && change({ quiet_end: e.target.value }));
$("simulate").addEventListener("click", () => send({ type: "simulate_gaming", on: !state?.simulating }));
$("panic").addEventListener("click", () => send({ type: "panic_kick" }));

let copied;
$("copy").addEventListener("click", async () => {
  const code = myCode();
  if (!code) return;
  try { await navigator.clipboard.writeText(code); } catch { toast("Couldn’t copy. Click the code to select it instead."); return; }
  $("copy").classList.add("done");
  $("copy-label").textContent = "Copied";
  toast("Code copied. Send it to your friend.");
  clearTimeout(copied);
  copied = setTimeout(() => { $("copy").classList.remove("done"); $("copy-label").textContent = "Copy Code"; }, 1800);
});
