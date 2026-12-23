// The Lend side: mirrors this computer's HostDaemon over /ws/host and sends it the owner's choices.
import { $, h, sync, toast, banner, money, speed, duration, plain, flushed, stateBadge, describe } from "./dom.js";
import * as nav from "./nav.js";
import * as borrow from "./borrow.js";
import { yieldGpu } from "./backdrop.js";

let socket = null, state = null, codeEnds = 0;

const send = (msg) => { if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(msg)); };
const usable = () => Boolean(state?.connected && state.code);
const oneFriend = () => state.settings.seats === 1 && !state.settings.standing_code;
/** The live invite code, or null while it can't be used. */
export const myCode = () => (usable() ? state.code : null);

export function start() {
  socket = new WebSocket(`ws://${location.host}/ws/host`);
  socket.onmessage = ({ data }) => receive(JSON.parse(data));
  socket.onclose = () => {
    state = null;
    setStatus("off", "App not running");
    yieldGpu(false);
    renderCode();
    setTimeout(start, 1500);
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

const ringing = []; // closes each "wants to…" toast once everything is answered
const ring = (text) => ringing.push(toast(text, nav.current() === "home" ? null : { label: "Review", run: () => nav.show("home") }));

// ---- rendering

function setStatus(tone, text) {
  $("status-dot").className = `dot ${tone}`;
  if ($("status-text").textContent !== text) $("status-text").textContent = text;
  $("status").title = text;
}

function render() {
  if (!state.connected) setStatus("off", "Relay offline");
  else if (state.status === "paused") setStatus("paused", "Paused");
  else if (state.peers.length > 1) setStatus("busy", `Lending to ${state.peers.length} people`);
  else if (state.peers.length || state.status === "working") setStatus("busy", "Lending · Active");
  else setStatus("", "Idle & Ready");

  yieldGpu(state.status === "working" || /gaming|°C/.test(state.pause_reason ?? "")); // not for "owner active": that's them using this app
  $("host-name").textContent = state.name;
  $("panic").hidden = !(state.peers.length || state.pending.length);
  $("simulate").setAttribute("aria-pressed", String(state.simulating));
  banner($("host-pause"), state.pause_reason && `Auto-Paused: ${plain(state.pause_reason)}${flushed(state.last_flush_ms)}`, "amber");

  borrow.start(state.relay_url);
  renderCode();
  renderDoor();
  renderApprovals();
  renderActivity();
  renderSettings(state.settings);
}

function renderCode() {
  const code = $("code"), peer = state && oneFriend() ? state.peers[0] : null, asking = state?.pending.length;
  code.className = `code ${peer ? "person" : !usable() ? "empty" : state.code.length > 6 ? "long" : ""}`;
  code.textContent = peer ? peer.name : usable() ? state.code_display : "--- ---";
  code.title = peer?.name ?? "";
  $("copy").hidden = Boolean(peer);
  $("copy").disabled = !usable();
  $("ttl").hidden = !usable() || !state.code_ttl;
  if (!state) $("code-note").textContent = "Start AnyGPU again to get a code. This page reconnects by itself.";
  else if (!state.connected) $("code-note").textContent = `Can’t reach the relay at ${state.relay_url}. Trying again.`;
  else if (peer) $("code-note").textContent = "is connected. You get a new code when they leave.";
  else if (asking) $("code-note").textContent = "Your code was used. Allow or deny the request above.";
  else if (!usable()) $("code-note").textContent = "Getting a code";
  else tick();
}

function tick() {
  if (!usable()) return;
  if (!state.code_ttl) {
    $("code-note").textContent = `This code stays the same, for up to ${state.settings.seats} people at once. ${
      state.settings.door === "anyone" ? "Anyone who has it gets in." : state.settings.door === "remember" ? "You allow each person once." : "You allow each person every time."}`;
    return;
  }
  const left = Math.ceil(Math.max(0, codeEnds - Date.now()) / 1000);
  $("code-note").textContent = `Works once · new code in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
  $("ttl-fill").style.transform = `scaleX(${Math.min(1, left / state.code_ttl)})`;
}

/** How people get here, and who is here now. */
function renderDoor() {
  const { settings: s, preset, peers, own_relay: own, join_url: link } = state;
  for (const input of $("presets").querySelectorAll("input")) input.checked = input.value === preset;
  $("preset-custom").hidden = preset !== "custom";
  $("lid-note").hidden = !s.keep_awake;
  $("wifi").checked = s.wifi;
  $("wifi-row").hidden = !own;
  $("link-row").hidden = !link;
  if (link) { $("link").href = link; $("link").textContent = link.replace(/^https?:\/\//, ""); }
  $("change-code").hidden = !s.standing_code;
  $("people-box").hidden = oneFriend() || !peers.length;
  $("people-count").textContent = `${peers.length} of ${s.seats} connected`;
  $("people-waiting").textContent = state.chats_waiting ? `${state.chats_waiting} waiting for a turn` : "";
  sync($("people"), peers,
    ({ id }) => h("li", {}, h("div", {}, h("strong"), h("span", { className: "fine" })),
      h("button", { type: "button", className: "btn small", textContent: "Kick", onclick: () => send({ type: "kick", peer_id: id }) })),
    (row, peer) => {
      row.querySelector("strong").textContent = peer.name;
      row.querySelector(".fine").textContent = peer.chatting ? "Chatting" : "";
    });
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
  waiting.unshift(...state.pending.map((friend) => ({ id: `pair-${friend.id}`, friend })));
  sync($("approvals"), waiting, ({ friend, job }) => {
    if (friend) {
      return card(`${friend.name} wants to use your rig`,
        `They can chat with your AI models right away. ${state.settings.accept_jobs ? "Each render or script asks you again." : "They can’t send renders or scripts."}`,
        (allow) => send({ type: "answer_pair", borrower_id: friend.id, allow }));
    }
    const risk = state.sandbox ? " It runs in a sandbox, so it can’t read your files or go online."
      : job.kind === "python" ? " This computer has no sandbox, so a script can read your files. Only allow it if you trust them." : "";
    return card(`${job.owner_name || "Your friend"} wants to run ${job.filename}`,
      `${describe(job)} · ${job.timeout ? `stops after ${duration(job.timeout)}` : "runs until it’s finished"}.${risk}`,
      (allow) => send({ type: "approve_job", job_id: job.id, allow }));
  }, () => {});
  nav.setWaiting(waiting.length);
  if (!waiting.length) for (const close of ringing.splice(0)) close();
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
  const { sandbox } = state;
  $("sandbox-badge").textContent = sandbox ? "On" : "Not available";
  $("sandbox-badge").className = `badge ${sandbox ? "green" : "amber"}`;
  $("sandbox-note").textContent = sandbox ? "Renders and scripts can’t read your files, go online or touch your other apps."
    : "Windows has none that fits, and on Linux you need to install bubblewrap. Scripts are refused until then.";
  $("need-sandbox-row").hidden = Boolean(sandbox);
  for (const [id, key] of Object.entries(switches)) $(id).checked = s[key];
  $("job-limit").value = s.job_timeout_s;
  if (document.activeElement !== $("relay")) $("relay").value = s.relay_url.replace(/^wss:\/\/|\/ws$/g, "");
  $("quiet-times").hidden = !s.quiet_hours_enabled;
  if (document.activeElement !== $("quiet-start")) $("quiet-start").value = s.quiet_start;
  if (document.activeElement !== $("quiet-end")) $("quiet-end").value = s.quiet_end;
}

const switches = { "pause-input": "pause_on_input", quiet: "quiet_hours_enabled", wifi: "wifi", "accept-jobs": "accept_jobs", "keep-awake": "keep_awake", "need-sandbox": "need_sandbox" };
const change = (settings) => send({ type: "update_settings", settings });
for (const id in sliders) {
  $(id).addEventListener("input", () => { dragging.add(id); paintSlider(id); });
  $(id).addEventListener("change", () => { dragging.delete(id); change({ [sliders[id][0]]: Number($(id).value) }); });
  paintSlider(id);
}
for (const [id, key] of Object.entries(switches)) $(id).addEventListener("change", (e) => change({ [key]: e.target.checked }));
$("job-limit").addEventListener("change", (e) => change({ job_timeout_s: Number(e.target.value) }));
$("presets").addEventListener("change", (e) => send({ type: "use_preset", preset: e.target.value }));
$("change-code").addEventListener("click", () => send({ type: "change_code" }));
$("relay").addEventListener("keydown", (e) => { if (e.key === "Enter") e.target.blur(); });
$("relay").addEventListener("change", (e) => {
  const address = e.target.value.trim();
  if (address && !/^((wss?|https?):\/\/)?[a-z0-9.-]+(:\d+)?(\/(ws\/?)?)?$/i.test(address)) return toast("That doesn’t look like an address. Try something like my-relay.onrender.com.");
  change({ relay_url: address });
});
$("quiet-start").addEventListener("change", (e) => e.target.value && change({ quiet_start: e.target.value }));
$("quiet-end").addEventListener("change", (e) => e.target.value && change({ quiet_end: e.target.value }));
$("simulate").addEventListener("click", () => send({ type: "simulate_gaming", on: !state?.simulating }));
$("panic").addEventListener("click", () => send({ type: "panic_kick" }));

async function copy(text, fallback) {
  try { await navigator.clipboard.writeText(text); return true; } catch { toast(fallback); return false; }
}
$("copy-link").addEventListener("click", async () => {
  if (state?.join_url && await copy(state.join_url, "Couldn’t copy. Select the link instead.")) toast("Link copied. It opens in any browser.");
});

let copied;
$("copy").addEventListener("click", async () => {
  const code = myCode();
  if (!code || !await copy(code, "Couldn’t copy. Click the code to select it instead.")) return;
  $("copy").classList.add("done");
  $("copy-label").textContent = "Copied";
  toast("Code copied. Send it to your friend.");
  clearTimeout(copied);
  copied = setTimeout(() => { $("copy").classList.remove("done"); $("copy-label").textContent = "Copy Code"; }, 1800);
});
