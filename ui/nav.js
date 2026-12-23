// The views (Share, Borrow, Settings, and the connected rig) and the tabs that switch between them.
import { $ } from "./dom.js";

const VIEWS = ["share", "borrow", "settings", "rig"];
const first = "join" in document.documentElement.dataset ? "borrow" : "share"; // a friend's browser has no Share side
let view = first;
export const current = () => view;

export function show(name = first) {
  view = $(`tab-${name}`).hidden ? first : name;
  for (const id of VIEWS) {
    $(`view-${id}`).hidden = id !== view;
    if (id === view) $(`tab-${id}`).setAttribute("aria-current", "page"); else $(`tab-${id}`).removeAttribute("aria-current");
  }
  $(`tab-${view}`).scrollIntoView({ block: "nearest", inline: "nearest" }); // on a phone the tabs may not all fit
  scrollTo(0, 0);
}

export function openRig(name) {
  $("tab-rig-name").textContent = name;
  $("tab-rig").title = name;
  $("tab-rig").hidden = false;
  show("rig");
}

export function closeRig() {
  $("tab-rig").hidden = true;
  if (view === "rig") show("borrow"); // it says there why the visit ended
}

/** How many requests are waiting on Share, so they're noticed from the other tabs too. */
export function setWaiting(count) {
  const badge = $("share-count");
  if (badge.textContent === String(count || "")) return;
  badge.textContent = count || "";
  badge.hidden = !count;
  document.title = count ? `(${count}) AnyGPU` : "AnyGPU";
}

for (const id of VIEWS) $(`tab-${id}`).addEventListener("click", () => show(id));
$("brand").addEventListener("click", (event) => { event.preventDefault(); show(); });
