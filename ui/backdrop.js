// The map lines behind the app are the website's own (web/topography-bg.js). They hold still while <html> has data-paused.
import { $, store } from "./dom.js";

const root = document.documentElement, button = $("motion");
let chosen = store.get("motion") === "paused", needed = false;

function apply() {
  root.toggleAttribute("data-paused", chosen || needed);
  button.classList.toggle("stopped", chosen);
  button.title = chosen ? "Play the background" : "Pause the background";
  button.setAttribute("aria-label", button.title);
}

/** Hold the lines still while this computer's GPU has real work: a friend's job, or the owner's game. */
export function yieldGpu(busy) {
  if (busy === needed) return;
  needed = busy;
  apply();
}

button.addEventListener("click", () => {
  chosen = !chosen;
  store.set("motion", chosen ? "paused" : "playing");
  apply();
});
apply();
