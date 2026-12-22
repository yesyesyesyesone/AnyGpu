// The two views (Home and the connected rig) and the tabs that switch between them.
import { $ } from "./dom.js";

let view = "home";
export const current = () => view;

function placePill() {
  const group = view === "home" ? $("tab-home") : $("tab-rig"), pill = $("tab-pill");
  pill.style.left = `${group.offsetLeft}px`;
  pill.style.width = `${group.offsetWidth}px`;
  $("tabs").scrollLeft = view === "home" ? 0 : group.offsetLeft; // on a phone only one tab may fit
}

export function show(name) {
  view = name === "rig" && !$("tab-rig").hidden ? "rig" : "home";
  for (const [id, tab] of [["home", "tab-home"], ["rig", "tab-rig-open"]]) {
    $(`view-${id}`).hidden = id !== view;
    if (id === view) $(tab).setAttribute("aria-current", "page"); else $(tab).removeAttribute("aria-current");
  }
  placePill();
  scrollTo(0, 0);
}

export function openRig(name) {
  $("tab-rig-name").textContent = name;
  $("tab-rig-open").title = name;
  $("tab-rig-close").setAttribute("aria-label", `Disconnect from ${name}`);
  $("tab-rig").hidden = false;
  show("rig");
}

export function closeRig() {
  $("tab-rig").hidden = true;
  show("home");
}

/** How many requests are waiting on Home, so they're noticed from the other tab too. */
export function setWaiting(count) {
  const badge = $("home-count");
  if (badge.textContent === String(count || "")) return;
  badge.textContent = count || "";
  badge.hidden = !count;
  document.title = count ? `(${count}) AnyGPU` : "AnyGPU";
  placePill();
}

$("tab-home").addEventListener("click", () => show("home"));
$("tab-rig-open").addEventListener("click", () => show("rig"));
$("brand").addEventListener("click", (event) => { event.preventDefault(); show("home"); });
new ResizeObserver(placePill).observe($("tabs"));
document.fonts?.ready.then(placePill);
