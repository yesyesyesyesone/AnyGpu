// The Borrow side: talks straight to the pairing relay, then hands messages to the chat and jobs panels.
import { $, h, toast, banner, store, money, speed, plain, flushed } from "./dom.js";
import * as nav from "./nav.js";
import * as chat from "./chat.js";
import * as jobs from "./jobs.js";
import { myCode } from "./lend.js";

let relayUrl = "", socket = null, rig = null, lockTimer = 0;

// Finished files are handed to whoever holds this id, so it has to be hard to guess.
const clientId = store.get("anygpu_client_id") || crypto.randomUUID();
store.set("anygpu_client_id", clientId);

export function start(relay) {
  relayUrl = relay;
  const { hostname } = new URL(relay);
  $("relay-badge").textContent = ["localhost", "127.0.0.1", "[::1]"].includes(hostname) ? "Local Relay" : "Remote Relay";
  $("relay-badge").title = relay;
}

const send = (msg) => {
  if (!rig || socket?.readyState !== WebSocket.OPEN) return false;
  socket.send(JSON.stringify(msg));
  return true;
};
chat.setSender(send);
jobs.setSender(send);

// ---- connecting

function say(text, tone, waiting = false) {
  banner($("borrow-banner"), text, tone);
  $("borrow-cancel").hidden = !waiting;
  $("connect").disabled = waiting || lockTimer > 0;
}

function connect(code, name) {
  leave();
  say("Connecting to the relay", "", true);
  const mine = socket = new WebSocket(relayUrl);
  mine.onopen = () => mine.send(JSON.stringify({ type: "connect", code, name }));
  mine.onmessage = ({ data }) => { if (mine === socket) receive(JSON.parse(data)); };
  mine.onclose = () => { // only when we didn't hang up ourselves
    if (mine !== socket) return;
    if (rig) leave(`The connection to ${rig.name} dropped. Ask for a new code to get back in.`, "amber");
    else leave(`Can’t reach the relay at ${relayUrl}. Check that it’s running.`, "bad");
  };
}

/** Hang up if connected, go back Home, and say why. */
function leave(why = "", tone = "") {
  const old = socket;
  socket = null;
  old?.close();
  if (rig) {
    rig = null;
    chat.disconnected();
    jobs.disconnected();
    nav.closeRig();
    if (why) toast(why);
  }
  say(why, tone);
}

function lock(seconds) {
  const ends = Date.now() + seconds * 1000;
  clearInterval(lockTimer);
  const show = () => {
    const left = Math.ceil((ends - Date.now()) / 1000);
    if (left <= 0) { clearInterval(lockTimer); lockTimer = 0; say(""); return; }
    say(`Too many wrong codes. Try again in ${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}.`, "bad");
  };
  lockTimer = setInterval(show, 1000);
  show();
}

const DENIED = { host_denied: "Your friend said no.", timeout: "Nobody answered within a minute. Ask for a new code.", host_offline: "Your friend’s rig went offline." };

function receive(msg) {
  switch (msg.type) {
    case "waiting_approval": return say(`Waiting for ${msg.host_name} to click Allow`, "", true);
    case "paired": return paired(msg.peer_name);
    case "denied": return leave(DENIED[msg.reason] ?? "The request was turned down.", "bad");
    case "kicked": return leave(`${rig?.name ?? "Your friend"} used Panic Kick. Your work there was stopped and deleted.`, "bad");
    case "peer_disconnected": return leave(`${rig?.name ?? "The rig"} went offline.`, "amber");
    case "error": return failed(msg);
    case "hardware_stats": return hardware(msg);
    case "live_stats": return stats(msg);
    case "auto_pause": return pause(msg);
    case "llm_token": case "llm_done": case "llm_error": return chat.receive(msg);
    case "jobs": case "job_status": case "job_log": case "job_output": case "job_output_done": return jobs.receive(msg);
  }
}

function failed({ reason, strikes_left: left, retry_in: wait, id }) {
  if (reason === "no_such_output") return jobs.outputGone(id);
  if (rig) return toast(`Your friend’s rig couldn’t do that (${reason}).`);
  if (reason === "locked") { leave(); return lock(wait); }
  if (reason === "invalid_code") {
    leave(`That code is wrong or has expired. ${left} ${left === 1 ? "try" : "tries"} left.`, "bad");
    return fill("");
  }
  leave(`The relay refused the connection (${reason}).`, "bad");
}

function paired(name) {
  rig = { name };
  say("");
  fill("", false);
  $("rig-name").textContent = name;
  $("rig-specs").replaceChildren();
  pause({ state: "resumed" }, true);
  chat.connected(name);
  jobs.connected();
  nav.openRig(name);
  send({ type: "hello", client_id: clientId });
}

function hardware(hw) {
  const { gpu } = hw;
  const facts = [`${gpu.name} · ${gpu.backend}`, gpu.vram_gb && `${gpu.vram_gb} GB VRAM`, `${hw.cpu_cores} cores · ${hw.ram_gb} GB RAM`,
    hw.gpu_temp_c != null && `${Math.round(hw.gpu_temp_c)}°C`, hw.os];
  $("rig-specs").replaceChildren(...facts.filter(Boolean).map((text) => h("span", { className: "badge", textContent: text })));
  chat.setModels(hw.ollama);
  stats(hw.stats);
}

function stats({ last_tps: tps, saved_usd: saved }) {
  $("rig-tps").textContent = `${speed(tps)} tok/s`;
  $("rig-saved").textContent = `${money(saved)} saved`;
}

function pause({ state, reason, flush_ms: ms }, quiet = false) {
  const paused = state === "paused";
  $("tab-rig-dot").className = `dot ${paused ? "paused" : ""}`;
  banner($("rig-pause"), paused && `Auto-Paused: ${plain(reason)}${flushed(ms)}. Work continues when they’re done.`, "amber");
  chat.setPaused(paused);
  if (!quiet) toast(paused ? `${rig.name} paused: ${plain(reason)}${flushed(ms)}` : `${rig.name} is ready again`);
}

// ---- the code boxes

const boxes = [...$("otp").querySelectorAll("input")];
const typed = () => boxes.map((box) => box.value).join("");

function fill(text, focus = true) {
  const digits = text.replace(/\D/g, "").slice(0, 6);
  boxes.forEach((box, i) => { box.value = digits[i] ?? ""; });
  if (focus) boxes[Math.min(digits.length, 5)].focus();
}

boxes.forEach((box, i) => {
  box.addEventListener("focus", () => box.select());
  box.addEventListener("input", () => {
    const digits = box.value.replace(/\D/g, "");
    if (digits.length > 2) return fill(digits); // autofill puts the whole code in one box
    box.value = digits.slice(-1); // typing over a digit replaces it
    if (box.value) boxes[i + 1]?.focus();
  });
  box.addEventListener("keydown", (event) => {
    if (event.key === "Backspace" && !box.value && i) { boxes[i - 1].value = ""; boxes[i - 1].focus(); event.preventDefault(); }
    if (event.key === "ArrowLeft" && i) { boxes[i - 1].focus(); event.preventDefault(); }
    if (event.key === "ArrowRight" && i < 5) { boxes[i + 1].focus(); event.preventDefault(); }
  });
  box.addEventListener("paste", (event) => { event.preventDefault(); fill(event.clipboardData.getData("text")); });
});

const nameField = $("my-name");
nameField.value = store.get("anygpu_name") ?? "";

$("borrow").addEventListener("submit", (event) => {
  event.preventDefault();
  if (typed().length < 6) { say("Type all 6 digits of your friend’s code.", "bad"); boxes.find((box) => !box.value).focus(); return; }
  const name = nameField.value.trim();
  store.set("anygpu_name", name);
  connect(typed(), name || "A friend");
});
$("use-mine").addEventListener("click", () => {
  const code = myCode();
  if (!code) return toast("Your rig has no code to use right now.");
  fill(code, false);
  $("connect").focus();
});
$("borrow-cancel").addEventListener("click", () => leave());
$("disconnect").addEventListener("click", () => leave());
$("tab-rig-close").addEventListener("click", () => leave());

// ---- the Local AI / Compute Jobs switch

const subs = [["sub-ai", "panel-ai"], ["sub-jobs", "panel-jobs"]];
function pick(id) {
  for (const [tab, panel] of subs) {
    $(tab).setAttribute("aria-selected", String(tab === id));
    $(tab).tabIndex = tab === id ? 0 : -1;
    $(panel).hidden = tab !== id;
  }
}
for (const [tab] of subs) {
  $(tab).addEventListener("click", () => pick(tab));
  $(tab).addEventListener("keydown", (event) => {
    if (!["ArrowLeft", "ArrowRight"].includes(event.key)) return;
    const other = subs.find(([id]) => id !== tab)[0];
    pick(other);
    $(other).focus();
  });
}
