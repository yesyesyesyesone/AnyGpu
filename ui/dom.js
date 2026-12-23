// Small helpers shared by every part of the app.

export const $ = (id) => document.getElementById(id);

/** Make an element. Text goes in as text, never as HTML: names and logs come from other people. */
export function h(tag, props = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...kids.filter((kid) => kid != null));
  return node;
}

/** Keep a list in step with `items` (each has an id) without rebuilding rows, so focus and open logs survive. */
export function sync(parent, items, make, update) {
  const rows = new Map([...parent.children].map((row) => [row.dataset.key, row]));
  const wanted = new Set(items.map((item) => String(item.id)));
  for (const [key, row] of rows) if (!wanted.has(key)) row.remove();
  items.forEach((item, i) => {
    const key = String(item.id);
    let row = rows.get(key);
    if (!row) { row = make(item); row.dataset.key = key; }
    if (parent.children[i] !== row) parent.insertBefore(row, parent.children[i] ?? null);
    update(row, item);
  });
  parent.hidden = !items.length;
}

export function toast(text, action) {
  const box = h("div", { className: "toast" }, h("span", { textContent: text }));
  const close = () => { box.classList.add("gone"); setTimeout(() => box.remove(), 220); };
  if (action) box.append(h("button", { type: "button", textContent: action.label, onclick: () => { close(); action.run(); } }));
  $("toasts").append(box);
  while ($("toasts").children.length > 4) $("toasts").firstChild.remove();
  setTimeout(close, action ? 9000 : 4500);
  return close;
}

/** Show a colored message strip, or hide it when there's no text. */
export function banner(node, text, tone = "") {
  node.hidden = !text;
  node.className = `banner ${tone}`;
  (node.querySelector("span") ?? node).textContent = text || "";
}

export const store = {
  get(key) { try { return localStorage.getItem(key); } catch { return null; } },
  set(key, value) { try { localStorage.setItem(key, value); } catch {} }, // storage can be blocked
};

/** crypto.randomUUID only exists on https and localhost, and friends on your Wi-Fi open this page over plain http. */
export const uuid = () => crypto.randomUUID?.() ?? [...crypto.getRandomValues(new Uint8Array(16))].map((byte) => byte.toString(16).padStart(2, "0")).join("");

export const money = (usd = 0) => (usd > 0 && usd < 0.01 ? "<$0.01" : `$${Number(usd).toFixed(2)}`);
export const speed = (tps = 0) => Number(tps).toFixed(1);
export const size = (bytes = 0) =>
  bytes < 1000 ? `${bytes} B` : bytes < 1e6 ? `${Math.round(bytes / 1000)} KB` : `${(bytes / 1e6).toFixed(1)} MB`;
export const duration = (seconds) => {
  const [amount, unit] = seconds < 120 ? [seconds, "second"] : seconds < 7200 ? [seconds / 60, "minute"] : [seconds / 3600, "hour"];
  return `${Math.round(amount)} ${unit}${Math.round(amount) === 1 ? "" : "s"}`;
};

/** The daemon's reasons, in plain words. */
export const plain = (reason = "") => String(reason)
  .replace("gaming (simulated)", "simulated game")
  .replace("owner active", "mouse or keyboard in use")
  .replace(/gaming: ([^;)]+)/, "playing $1");

export const flushed = (ms) => (ms == null ? "" : ` · VRAM flushed in ${Math.max(1, Math.round(ms))} ms`);

const STATES = {
  awaiting_approval: ["Waiting for approval", "amber"], queued: ["Queued", ""], running: ["Running", "green"],
  requeued: ["Paused, will start over", "amber"], done: ["Done", "green"], failed: ["Failed", "bad"], timeout: ["Timed out", "bad"],
  denied: ["Denied", "bad"], rejected: ["Not accepted", "bad"], cancelled: ["Cancelled", ""],
};
export function stateBadge(node, state) {
  const [label, tone] = STATES[state] ?? [state, ""];
  node.className = `badge ${tone}`;
  node.textContent = label;
}

/** "Blender · frames 1–24 · 3.2 MB" */
export function describe(job) {
  const { frame_start: from, frame_end: to } = job.params ?? {};
  return [
    job.kind === "blender" ? "Blender" : job.kind === "python" ? "Python" : null,
    from == null ? null : from === to ? `frame ${from}` : `frames ${from}–${to}`,
    job.size ? size(job.size) : null,
  ].filter(Boolean).join(" · ");
}
