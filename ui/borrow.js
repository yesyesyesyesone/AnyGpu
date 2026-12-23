// The Borrow side: talks straight to the pairing relay, then hands messages to the chat and jobs panels.
import { $, h, toast, banner, store, money, speed, plain, flushed, uuid } from "./dom.js";
import * as nav from "./nav.js";
import * as chat from "./chat.js";
import * as jobs from "./jobs.js";
import { myCode } from "./lend.js";

let relayUrl = "", socket = null, rig = null, lockTimer = 0;

// Finished files are handed to whoever holds this id, so it has to be hard to guess.
const clientId = store.get("anygpu_client_id") || uuid();
store.set("anygpu_client_id", clientId);

export function start(relay) {
  if (relay === relayUrl) return;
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
  mine.onopen = () => mine.send(JSON.stringify({ type: "connect", code, name, client_id: clientId }));
  mine.onmessage = ({ data }) => { if (mine === socket) receive(JSON.parse(data)); };
  mine.onclose = () => { // only when we didn't hang up ourselves
    if (mine !== socket) return;
    if (rig) leave(`The connection to ${rig.name} dropped. Ask for a new code to get back in.`);
    else leave(`Can’t reach the relay at ${relayUrl}. Check that it’s running.`, "bad");
  };
}

/** Hang up if connected, go back to Borrow, and say why. */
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

const DENIED = { host_denied: "Your friend said no.", closed: "They aren’t lending right now. Try again later.", timeout: "Nobody answered. Ask them to look at AnyGPU, then try again.", host_offline: "Your friend’s rig went offline." };

function receive(msg) {
  switch (msg.type) {
    case "waiting_approval": return say(`Waiting for ${msg.host_name} to click Allow`, "", true);
    case "paired": return paired(msg.peer_name);
    case "denied": return leave(DENIED[msg.reason] ?? "The request was turned down.", "bad");
    case "kicked": return leave(`${rig?.name ?? "Your friend"} used Panic Kick. Your work there was stopped and deleted.`, "bad");
    case "peer_disconnected": return leave(`${rig?.name ?? "The rig"} went offline.`);
    case "error": return failed(msg);
    case "hardware_stats": return hardware(msg);
    case "live_stats": return stats(msg);
    case "auto_pause": return pause(msg);
    case "llm_queued": case "llm_token": case "llm_done": case "llm_error": return chat.receive(msg);
    case "jobs": case "job_status": case "job_log": case "job_output": case "job_output_done": return jobs.receive(msg);
  }
}

function failed({ reason, strikes_left: left, retry_in: wait, id }) {
  if (reason === "no_such_output") return jobs.outputGone(id);
  if (rig) return toast(`Your friend’s rig couldn’t do that (${reason}).`);
  if (reason === "full") return leave("That computer is full right now. Try again in a few minutes.");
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
  const facts = [["GPU", gpu.name], ["Runs On", gpu.backend], ["VRAM", gpu.vram_gb && `${gpu.vram_gb} GB`], ["CPU & RAM", `${hw.cpu_cores} cores · ${hw.ram_gb} GB`],
    ["GPU Temp", hw.gpu_temp_c != null && `${Math.round(hw.gpu_temp_c)}°C`], ["System", hw.os]];
  $("rig-specs").replaceChildren(...facts.filter(([, value]) => value).map(([name, value]) =>
    h("div", {}, h("dt", { textContent: name }), h("dd", { textContent: value }))));
  chat.setModels(hw.ollama);
  jobs.setRig(hw);
  $("sub-jobs").parentElement.hidden = hw.accept_jobs === false; // an AI server only takes chats, so there's nothing to switch between
  if (hw.accept_jobs === false && $("sub-jobs").getAttribute("aria-selected") === "true") pick("sub-ai");
  stats(hw.stats);
}

function stats({ last_tps: tps, saved_usd: saved }) {
  $("rig-tps").textContent = tps ? `${speed(tps)} tok/s` : "–";
  $("rig-saved").textContent = money(saved);
}

function pause({ state, reason, flush_ms: ms }, quiet = false) {
  const paused = state === "paused";
  $("tab-rig-dot").className = `dot ${paused ? "paused" : ""}`;
  banner($("rig-pause"), paused && `Auto-Paused: ${plain(reason)}${flushed(ms)}. Work continues when they’re done.`);
  chat.setPaused(paused);
  if (!quiet) toast(paused ? `${rig.name} paused: ${plain(reason)}${flushed(ms)}` : `${rig.name} is ready again`);
}

// ---- the code boxes

const boxes = [...$("otp").querySelectorAll("input")];
const typed = () => boxes.map((box) => box.value).join("");
let long = false; // a one-time code has 6 digits, one that stays the same has 9
const count = () => (long ? 9 : 6);

function lengthen(on) {
  long = on;
  for (const part of $("otp").querySelectorAll(".more")) part.hidden = !on;
  $("otp").classList.toggle("nine", on);
  $("digits").textContent = on ? "My code has 6 digits" : "My code has 9 digits";
  if (!on) for (const box of boxes.slice(6)) box.value = "";
}
$("digits").addEventListener("click", () => { lengthen(!long); boxes.find((box) => !box.value)?.focus(); });

function fill(text, focus = true) {
  const digits = text.replace(/\D/g, "").slice(0, 9);
  if (digits.length > 6) lengthen(true);
  boxes.forEach((box, i) => { box.value = digits[i] ?? ""; });
  if (focus) boxes[Math.min(digits.length, count() - 1)].focus();
}

/** A friend's link ends in #482910337. */
export function fromLink(hash) {
  const digits = hash.replace(/\D/g, "");
  if (![6, 9].includes(digits.length)) return;
  fill(digits, false);
  (nameField.value ? $("connect") : nameField).focus();
}

boxes.forEach((box, i) => {
  box.addEventListener("focus", () => box.select());
  box.addEventListener("input", () => {
    const digits = box.value.replace(/\D/g, "");
    if (digits.length > 2) return fill(digits); // autofill puts the whole code in one box
    if (digits.length === 2 && i === 5 && !long) return fill(typed()); // a seventh digit: it's a long code
    box.value = digits.slice(-1); // typing over a digit replaces it
    if (box.value) boxes[i + 1]?.focus();
  });
  box.addEventListener("keydown", (event) => {
    if (event.key === "Backspace" && !box.value && i) { boxes[i - 1].value = ""; boxes[i - 1].focus(); event.preventDefault(); }
    if (event.key === "ArrowLeft" && i) { boxes[i - 1].focus(); event.preventDefault(); }
    if (event.key === "ArrowRight" && i < count() - 1) { boxes[i + 1].focus(); event.preventDefault(); }
  });
  box.addEventListener("paste", (event) => {
    event.preventDefault();
    const text = event.clipboardData.getData("text").trim();
    if (/^https?:\/\/\S+#\d{6,9}$/.test(text)) return void window.open(text, "_blank", "noopener"); // a whole link works by itself
    fill(text);
  });
});

const nameField = $("my-name");
nameField.value = store.get("anygpu_name") ?? "";

$("borrow").addEventListener("submit", (event) => {
  event.preventDefault();
  if (typed().length < count()) { say(`Type all ${count()} digits of your friend’s code.`, "bad"); boxes.find((box) => !box.value).focus(); return; }
  const name = nameField.value.trim();
  store.set("anygpu_name", name);
  connect(typed(), name || "A friend");
});
$("use-mine").addEventListener("click", () => {
  const code = myCode();
  if (!code) return toast("Your rig has no code to use right now.");
  if (code.length === 6) lengthen(false);
  fill(code, false);
  $("connect").focus();
});
$("borrow-cancel").addEventListener("click", () => leave());
$("disconnect").addEventListener("click", () => leave());

// ---- the AI Chat / Renders and Scripts switch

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
