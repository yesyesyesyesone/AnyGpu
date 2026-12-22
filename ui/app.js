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
const { relay_url: relay } = await (await fetch("/api/config")).json();
borrow.start(relay);
lend.start(relay);
