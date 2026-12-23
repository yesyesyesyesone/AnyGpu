// Starts the app: the theme button, then both sides.
import { $, store } from "./dom.js";
import * as nav from "./nav.js";
import * as lend from "./lend.js";
import * as borrow from "./borrow.js";

const root = document.documentElement;
function labelTheme() {
  $("theme").title = root.dataset.theme === "dark" ? "Switch to light mode" : "Switch to dark mode";
  $("theme").setAttribute("aria-label", $("theme").title);
}
$("theme").addEventListener("click", () => {
  root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark";
  store.set("theme", root.dataset.theme);
  labelTheme();
});
labelTheme();

nav.show("home");
if ("join" in root.dataset) { // a friend's computer serves this page to a plain browser: only the Borrow side
  borrow.start(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  borrow.fromLink(location.hash);
  history.replaceState(null, "", location.pathname); // don't leave the code in the address bar
} else {
  lend.start(); // it tells the Borrow side which relay to use
}
