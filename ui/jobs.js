// Blender and Python jobs on the connected rig: send a file, watch its log, get the results back.
import { $, h, sync, toast, describe, size, stateBadge, duration, uuid } from "./dom.js";
import { zip } from "./zip.js";

// The relay carries at most 16 MB per message, and base64 makes a file a third bigger.
const MAX_FILE = 12_000_000, LOG_LINES = 500;
const ACTIVE = ["awaiting_approval", "queued", "running", "requeued"];

let send = () => false, file = null;
const jobs = new Map(); // id -> job from the host, plus our own log, download and saved
export const setSender = (fn) => { send = fn; };

export function connected() { jobs.clear(); render(); }
/** What this rig allows: whether jobs are sealed in, and for how long they may run. */
export function setRig({ sandbox, job_timeout_s: limit }) {
  $("jobs-empty").textContent = `Your friend approves each job before it runs.${sandbox ? " It runs in a sandbox: it can only use the file you send and its own folder, and it can’t go online." : ""}${
    limit ? ` Jobs are stopped after ${duration(limit)}.` : ""} You can close your laptop while it works. Finished files wait a day.`;
}
export function disconnected() { for (const job of jobs.values()) job.download = null; }

export function receive(msg) {
  if (msg.type === "jobs") {
    for (const job of msg.jobs) merge(job);
  } else if (msg.type === "job_status") {
    merge(msg.job);
  } else {
    const job = jobs.get(msg.id);
    if (!job) return;
    if (msg.type === "job_log") { job.log.push(msg.line); if (job.log.length > LOG_LINES) job.log.shift(); }
    else if (msg.type === "job_output") collect(job, msg);
    else deliver(job, msg.files);
  }
  schedule();
}

const merge = (job) => jobs.set(job.id, { log: [], ...jobs.get(job.id), ...job });

export function outputGone(id) {
  const job = jobs.get(id);
  if (!job) return;
  Object.assign(job, { download: null, outputs: [], error: "Your friend’s rig no longer has these files." });
  schedule();
}

// ---- sending

function choose(picked) {
  if (!picked) return;
  const kind = /\.blend$/i.test(picked.name) ? "blender" : /\.py$/i.test(picked.name) ? "python" : null;
  if (!kind) return toast("Only .blend and .py files work here.");
  if (picked.size > MAX_FILE) return toast(`${picked.name} is ${size(picked.size)}. The limit is ${size(MAX_FILE)}.`);
  if (!picked.size) return toast(`${picked.name} is empty.`);
  file = { picked, kind };
  showFile();
}

function showFile() {
  $("drop").classList.toggle("picked", Boolean(file));
  $("drop-title").textContent = file ? file.picked.name : "Drop a .blend or .py file here";
  $("drop-note").textContent = file ? `${size(file.picked.size)} · click to choose another` : "or click to choose one, up to 12 MB";
  $("frames").hidden = file?.kind !== "blender";
  $("submit-job").disabled = !file;
  if (!file) $("job-file").value = "";
}

const readBase64 = (blob) => new Promise((done, fail) => {
  const reader = new FileReader();
  reader.onload = () => done(reader.result.slice(reader.result.indexOf(",") + 1));
  reader.onerror = () => fail(reader.error);
  reader.readAsDataURL(blob);
});

$("job-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!file) return;
  const { picked, kind } = file, params = {};
  if (kind === "blender") {
    params.frame_start = Number($("frame-start").value);
    params.frame_end = Number($("frame-end").value);
    if (params.frame_end < params.frame_start) return toast("The end frame has to come after the start frame.");
  }
  $("submit-job").disabled = true;
  let data;
  try { data = await readBase64(picked); } catch { showFile(); return toast(`Couldn’t read ${picked.name}. Choose it again.`); }
  const id = uuid();
  if (!send({ type: "job_request", id, kind, filename: picked.name.replace(/\.(blend|py)$/i, (end) => end.toLowerCase()), data_b64: data, timeout: Number($("timeout").value), ...params })) return showFile();
  merge({ id, kind, filename: picked.name, state: "awaiting_approval", params, size: picked.size });
  file = null;
  showFile();
  render();
});

$("job-file").addEventListener("change", (event) => choose(event.target.files[0]));
for (const type of ["dragenter", "dragover"]) $("drop").addEventListener(type, (event) => { event.preventDefault(); $("drop").classList.add("over"); });
for (const type of ["dragleave", "drop"]) $("drop").addEventListener(type, () => $("drop").classList.remove("over"));
$("drop").addEventListener("drop", (event) => { event.preventDefault(); choose(event.dataTransfer.files[0]); });
for (const type of ["dragover", "drop"]) $("view-rig").addEventListener(type, (event) => event.preventDefault()); // a near miss shouldn't open the file

// ---- getting the results

function decode(base64) {
  const text = atob(base64), bytes = new Uint8Array(text.length);
  for (let i = 0; i < text.length; i++) bytes[i] = text.charCodeAt(i);
  return bytes;
}

function collect(job, { name, data_b64 }) {
  if (!job.download) return;
  const part = decode(data_b64);
  job.download.files.set(name, [...(job.download.files.get(name) ?? []), part]);
  job.download.bytes += part.length;
}

const length = (parts = []) => parts.reduce((sum, part) => sum + part.length, 0);

function deliver(job, expected) {
  if (!job.download) return;
  const { files } = job.download;
  job.download = null;
  // The host deletes its copy once we confirm, so check that everything arrived first.
  if (expected.some(({ name, size: bytes }) => length(files.get(name)) !== bytes)) return toast(`${job.filename}: some files didn’t arrive. Try the download again.`);
  const all = [...files].map(([name, parts]) => ({ name, parts }));
  job.saved = all.length === 1
    ? { name: all[0].name, blob: new Blob(all[0].parts) }
    : { name: `${job.filename.replace(/\.\w+$/, "")}-output.zip`, blob: zip(all) };
  save(job.saved);
  send({ type: "output_received", id: job.id });
}

function save({ name, blob }) {
  const url = URL.createObjectURL(blob);
  h("a", { href: url, download: name }).click();
  setTimeout(() => URL.revokeObjectURL(url), 60_000);
}

function download(job) {
  if (job.saved) return save(job.saved);
  if (!send({ type: "output_download", id: job.id })) return;
  job.download = { files: new Map(), bytes: 0 };
  render();
}

// ---- the list

let queued = 0;
const schedule = () => { queued ||= requestAnimationFrame(() => { queued = 0; render(); }); }; // logs can arrive very fast

function render() {
  $("jobs-empty").hidden = jobs.size > 0;
  sync($("jobs"), [...jobs.values()].reverse(), makeRow, updateRow);
}

function makeRow({ id }) {
  const act = (className, run) => h("button", { type: "button", className, onclick: () => run(jobs.get(id)) });
  return h("li", {},
    h("div", { className: "job-row" },
      h("div", {}, h("strong"), h("br"), h("span", { className: "fine" })), h("span"),
      act("btn small cancel", () => send({ type: "job_cancel", id })), act("btn small main save", download)),
    h("p", { className: "job-error" }),
    h("details", { open: true }, h("summary", { textContent: "Log" }), h("pre", { tabIndex: 0 })));
}

function updateRow(row, job) {
  const find = (selector) => row.querySelector(selector), total = totalSize(job.outputs);
  find("strong").textContent = job.filename ?? "Job";
  find(".fine").textContent = [describe(job), job.runtime_s ? `ran ${job.runtime_s}s` : null].filter(Boolean).join(" · ");
  stateBadge(find(".job-row > span"), job.state);
  find(".cancel").textContent = "Cancel";
  find(".cancel").hidden = !ACTIVE.includes(job.state);
  const button = find(".save");
  button.hidden = !(job.saved || (job.state === "done" && job.outputs?.length));
  button.disabled = Boolean(job.download);
  button.textContent = job.download ? `Downloading ${total ? Math.floor((job.download.bytes / total) * 100) : 0}%` : job.saved ? "Save Again" : "Download Output";
  const note = job.error || (job.state === "done" && !job.saved && !job.outputs?.length ? "It finished without making any files." : "");
  find(".job-error").textContent = note;
  find(".job-error").classList.toggle("calm", !job.error);
  find(".job-error").hidden = !note;
  const details = find("details"), pre = find("pre"), text = job.log.join("\n");
  details.hidden = !text;
  if (pre.textContent !== text) {
    const atEnd = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
    pre.textContent = text;
    if (atEnd) pre.scrollTop = pre.scrollHeight;
  }
}

const totalSize = (outputs = []) => outputs.reduce((sum, output) => sum + output.size, 0);
