// Gaming PC on the home page. It faces forward and stays put; drag, flick, or use the arrow keys to spin it, and it turns back to the front.
// Scrolling down, zooming out, or clicking the words under it opens it: five parts come to the front, each over its own words,
// and everything else slides off the sides of the screen.
// The model is web/gaming-pc.glb.gz, made by models/gaming-pc/web.py from models/gaming-pc/gaming-pc.blend (1 unit = 100 mm).
// Until the canvas is .ready the page shows a still picture of the PC, so any failure in here leaves that up.
// The page's CSS says where the PC sits, by where it puts that picture, and where the five parts go (the <i> in each .part).
import * as THREE from "./three-0.180.0/three.module.min.js";
import { GLTFLoader } from "./three-0.180.0/GLTFLoader.js";

const REST = { tilt: 0.1, yaw: 0 };        // facing forward, seen from slightly above, radians (gaming-pc.webp shows the same)
const FRAME = { width: 6.2, height: 6.1 }; // the least scene that must stay in view: the PC is 5.1 wide, 4.9 tall, 3.1 deep
const LOOK = { light: { exposure: 1.15, env: 0.9, open: 1.15 }, dark: { exposure: 1.15, env: 0.9, open: 2.1 } }; // open: the exposure for the parts on their own, black on black in dark mode
const MAX_DPR = 2, MAX_STEP = 0.05, FRICTION = 1.9, FAN_SPEED = 3.2, KEY_TURN = 0.2, MAX_FLICK = 9;
const BACK_AFTER = 0.8, BACK_SPEED = 2.5;  // seconds after letting go until it turns back to the front, and how briskly
const SLOW_FRAME = 0.045, SLOW_LIMIT = 40; // under 22 fps for this many frames, draw fewer pixels
// The model was built with RGB lights in these parts. They are switched off here: color, metal, roughness.
const UNLIT = { rgb: [0.2, 0, 0.45], rgb_soft: [0.2, 0, 0.45], rgb_blade: [0.09, 0, 0.35], coolant: [0.55, 0, 0.15] };

// Opening it. after: when a part starts to move, so what sits in front goes first. lift: how far it comes towards the visitor to clear the case,
// or, below 0, how far it backs away. Those that stay have a turn: how they are held up to be seen (tilt, yaw, roll).
// The others have a side to leave by, -1 left or 1 right. The memory leaves on its board, and the power supply in the case.
const PARTS = {
  Card: { turn: [-0.7, 0.3, 0], after: 0.08, lift: 4 },
  SSD: { turn: [-0.5, 0.3, 0], after: 0.2, lift: 3.5 },
  Radiator: { turn: [-0.75, -0.3, 0], after: 0, lift: 4 },
  Pump: { side: 1, after: 0.03, lift: 2.6 },
  Cooler: { side: -1, after: 0.1, lift: 2.6 },
  Fans: { turn: [0.12, -0.4, Math.PI / 2], after: 0.14, lift: 3 },
  Motherboard: { turn: [0.12, 0.4, 0], after: 0.24, lift: 3.5 },
  Case: { side: 1, after: 0.32, lift: -4 },
};
const SSD_HOME = [-0.385, -0.175, 0];      // from the middle of the motherboard: under its metal cover, where nobody sees it until it comes out
const CABLES = { after: 0.3, depth: 1.7 }; // the loose cables pull back through the case wall, done by this share of the move
const HOT = 76, COOL = 70, WARM_UP = 1.3, COOL_DOWN = 1; // °C, and °C per second: host/daemon.py stops work over 75 and starts it again at 70
const FLIGHT = 0.6;                        // the share of the whole move that one part's own trip takes
const OPEN_OVER = 1.1;                     // screens of scrolling from together to open
const FOLLOW = 7, MAX_GROW = 4, PINCH = 4; // how tightly parts follow the scroll; the most a small part is enlarged; pixels scrolled per pinch step

const canvas = document.getElementById("gpu"), stillPicture = document.getElementById("still");
const motion = matchMedia("(prefers-reduced-motion: reduce)"), root = document.documentElement;
const resting = () => motion.matches || "paused" in root.dataset; // less motion asked for, here or in the system settings
const show = document.querySelector(".show"), hero = document.querySelector(".hero"), list = document.getElementById("features");
const X = new THREE.Vector3(1, 0, 0), Y = new THREE.Vector3(0, 1, 0);

const giveUp = (error) => { root.dataset.flat = ""; throw error; }; // no 3D here: the page keeps the picture and drops the extra scrolling
let renderer;
try { renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true }); } catch (error) { giveUp(error); }
renderer.toneMapping = THREE.NeutralToneMapping;
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(26, 1, 0.1, 200);

// Photo-studio softboxes for the metal to reflect, one of them low, so the underside is not black.
function studio() {
  const room = new THREE.Scene();
  const panel = (color, power, [w, h], at) => {
    const box = new THREE.Mesh(new THREE.PlaneGeometry(w, h),
      new THREE.MeshBasicMaterial({ color: new THREE.Color(color).multiplyScalar(power), side: THREE.DoubleSide }));
    box.position.set(...at);
    box.lookAt(0, 0, 0);
    room.add(box);
  };
  room.background = new THREE.Color("#8A8D93").multiplyScalar(1.1);
  panel("#FFFFFF", 9, [10, 4], [-2, 8, 5]);     // overhead key
  panel("#FFFFFF", 1.6, [12, 5], [2, 6, -7]);   // overhead back, keeps the top edge gunmetal
  panel("#F4F7FF", 4.5, [3, 9], [-9, 1, 4]);      // left strip
  panel("#FFF6EC", 4, [2.5, 9], [9, 2, 0]);     // right strip
  panel("#FFFFFF", 1.9, [8, 6], [7, -5, 4]);    // low fill, lands on the fan side at rest
  panel("#FFFFFF", 3.2, [9, 5], [-3, 5, 9]);    // from the room in front, to light the parts inside
  panel("#FFFFFF", 1.2, [10, 3], [-3, -8, 1]);  // from the floor
  const maker = new THREE.PMREMGenerator(renderer);
  scene.environment = maker.fromScene(room, 0.03).texture;
  maker.dispose();
}

// ---- how the PC is painted
// One shader does every solid part: each corner of the model carries a palette row and how open it is to the room,
// both with the PC together (a) and with its part out on its own (r).
let pc = null;
const shared = { palette: { value: [] }, apart: { value: 0 } };
const VERTEX = `
attribute vec4 color; attribute float _row;
uniform vec4 palette[ROWS * 2]; uniform float apart;
varying vec3 vPaint, vSpot, vFace; varying vec4 vKind; varying float vOpen;
`;
const FRAGMENT = `
varying vec3 vPaint, vSpot, vFace; varying vec4 vKind; varying float vOpen;
float grain(vec2 p) { vec2 i = floor(p), f = fract(p); // brushed metal: long thin streaks
  #define DOT(q) fract(sin(dot(q, vec2(127.1, 311.7))) * 43758.5453)
  return mix(mix(DOT(i), DOT(i + vec2(1, 0)), f.x), mix(DOT(i + vec2(0, 1)), DOT(i + vec2(1, 1)), f.x), f.y);
}
`;
function solid(map, screen, rows) {
  const material = new THREE.MeshStandardMaterial({ map });
  material.onBeforeCompile = (shader) => {
    Object.assign(shader.uniforms, shared);
    const edit = (kind, pairs) => { for (const [from, to] of pairs) shader[kind] = shader[kind].replace(from, to); };
    edit("vertexShader", [["void main() {", VERTEX.replace("ROWS", rows) + `void main() {
      int row = int(_row + 0.5) * 2; vPaint = palette[row].rgb; vKind = palette[row + 1]; vOpen = mix(color.a, color.r, apart);
      vSpot = position; vFace = normal;`]]);
    edit("fragmentShader", [
      ["void main() {", FRAGMENT + "void main() {"],
      ["#include <color_fragment>", `
        ${screen ? "vec3 picture = diffuseColor.rgb; diffuseColor.rgb = vec3(0.0);" : "vec3 picture = vPaint; diffuseColor.rgb *= vPaint;"}
        if (vKind.z > 3.5 && vKind.z < 4.5) totalEmissiveRadiance = vec3(dot(picture, vec3(0.2126, 0.7152, 0.0722))) * vKind.w; // the small screen and the card's name, in white`],
      ["#include <roughnessmap_fragment>", `float roughnessFactor = vKind.y;
        if (vKind.z > 4.5) { vec3 f = abs(vFace), p = vSpot * 0.0004;
          vec2 q = f.x > f.y && f.x > f.z ? vec2(p.z, p.y) : f.y > f.z ? vec2(p.x, p.z) : vec2(p.x, p.y);
          float fade = clamp(1.5 - fwidth(q.y) * 110.0, 0.0, 1.0), s = (grain(q * vec2(1.6, 110.0)) + grain(q * vec2(3.1, 47.0)) - 1.0) * fade;
          roughnessFactor += s * 0.16; diffuseColor.rgb *= 1.0 + s * 0.3; }`],
      ["#include <metalnessmap_fragment>", "float metalnessFactor = vKind.x;"],
      ["#include <aomap_fragment>", `
        float open = pow(vOpen, 1.15);
        reflectedLight.indirectDiffuse = reflectedLight.indirectDiffuse * open;
        reflectedLight.indirectSpecular = reflectedLight.indirectSpecular * open;`],
    ]);
  };
  material.customProgramCacheKey = () => `pc${screen}`;
  return material;
}
function clear(tint, shine, goes) { // glass and clear plastic: a little tint, and what the room reflects in it. The case's glass goes away when the PC comes apart
  const material = new THREE.MeshStandardMaterial({ color: 0, roughness: 0.05, transparent: true, depthWrite: false,
    blending: THREE.CustomBlending, blendSrc: THREE.OneFactor, blendDst: THREE.OneMinusSrcAlphaFactor });
  material.onBeforeCompile = (shader) => {
    shader.uniforms.apart = shared.apart;
    shader.fragmentShader = shader.fragmentShader.replace("void main() {", "uniform float apart;\nvoid main() {").replace("#include <opaque_fragment>",
      `gl_FragColor = vec4(totalSpecular * ${shine.toFixed(2)}, min(1.0, ${tint.toFixed(3)} + max(totalSpecular.r, totalSpecular.b) * 0.5)) * ${goes ? "(1.0 - apart)" : "1.0"};`);
  };
  material.customProgramCacheKey = () => `clear${tint}`;
  return material;
}
const paints = {};
function dress(part, rows) {
  const { name, map } = part.material;
  part.material = paints[name] ??= name === "glass" ? clear(0.06, 0.7, true) : name === "acrylic" ? clear(0.02, 0.5, false) : solid(map, name === "lcd", rows);
  part.renderOrder = { acrylic: 1, glass: 2 }[name] ?? 0;
}

function draw() {
  if (!pc) return;
  place();
  renderer.render(scene, camera);
}

function applyTheme() {
  const look = LOOK[root.dataset.theme] ?? LOOK.light;
  scene.environmentIntensity = look.env;
  wake();
}

// ---- opening it
let cables = null, cablesHome = 0;
const parts = [];                          // { name, node, home, grip, ...PARTS[name] }, and for those that stay { slot, held, up, at, grow, pick }
const stage = { near: null, far: null };   // the camera's distance and the box it frames, in canvas pixels: together, and open
let apart = 0, grabbed = null;             // 0 together, 1 open; and which part the visitor is turning, null for all
const smooth = (x) => { x = THREE.MathUtils.clamp(x, 0, 1); return x * x * x * (x * (x * 6 - 15) + 10); };
const mix = THREE.MathUtils.lerp, away = (tall) => tall / 2 / Math.tan(THREE.MathUtils.degToRad(camera.fov / 2));
const scrolled = () => -show.getBoundingClientRect().top / innerHeight, longest = () => (show.offsetHeight - hero.offsetHeight) / innerHeight; // both in screens

function measure(view, box) { // reads the page's layout: where the PC goes, and where the parts go
  const tall = Math.max(FRAME.height, (FRAME.width * box.height) / box.width);
  stage.near = { x: box.left - view.left, y: box.top - view.top, w: box.width, h: box.height, z: away(tall) };
  if (!parts.length) return;
  const spots = parts.filter((part) => part.slot).map((part) => {
    const slot = part.slot.getBoundingClientRect();
    return { part, x: (slot.left + slot.right - view.left - view.right) / 2, y: (view.top + view.bottom - slot.top - slot.bottom) / 2, w: slot.width, h: slot.height };
  });
  const { part: card, w, h } = spots[0], unit = Math.max(card.held.x / w, card.held.y / h); // how much of the scene one pixel shows, with the card at its real size
  stage.far = { x: 0, y: 0, w: view.width, h: view.height, z: away(view.height * unit) };
  for (const { part, x, y, w, h } of spots) {
    part.at.set(x * unit, y * unit, 0);
    part.grow = Math.min((w * unit) / part.held.x, (h * unit) / part.held.y, MAX_GROW);
  }
  const before = tall / box.height, middle = stage.near.x + box.width / 2; // the same for the closed PC, and where it stands
  for (const part of parts) if (part.side) { // far enough to be off the screen, wherever the camera is by then
    part.exit = part.side * (Math.max((part.side < 0 ? middle : view.width - middle) * before, (view.width / 2) * unit) + part.wide);
  }
}
const user = new THREE.Quaternion(), own = new THREE.Quaternion(), unturned = new THREE.Quaternion(), spare = new THREE.Vector3();
function place() { // puts the camera and every part where the scroll says
  const { near, far } = stage, back = smooth(apart);
  if (!near || !far) return;
  const [x, y, w, h, z] = ["x", "y", "w", "h", "z"].map((key) => mix(near[key], far[key], back));
  camera.position.z = z;
  camera.aspect = w / h;
  camera.setViewOffset(w, h, -x, -y, far.w, far.h); // frame that box, but draw the whole canvas around it, so a flicked PC is never cut off
  shared.apart.value = back;
  const look = LOOK[root.dataset.theme] ?? LOOK.light;
  renderer.toneMappingExposure = mix(look.exposure, look.open, back);
  const pulled = smooth(apart / CABLES.after);
  cables.position.z = cablesHome - pulled * CABLES.depth / cables.parent.userData.unit;
  cables.visible = pulled < 1;
  user.copy(front).invert().premultiply(held); // what the visitor's own turning adds
  for (const { name, node, home, after, lift, side, exit, up, at, grow, pick } of parts) {
    const trip = THREE.MathUtils.clamp((apart - after) / FLIGHT, 0, 1), across = smooth((trip - 0.12) / 0.88);
    node.position.copy(home).applyQuaternion(held);
    if (side) {
      node.position.x += exit * across;
      node.position.z += smooth(trip * 1.8) * lift;
      node.quaternion.copy(held);
      node.visible = trip < 1;
      continue;
    }
    node.position.lerp(at, across);
    node.position.z += Math.sin(Math.PI * smooth(trip)) * lift;
    own.copy(unturned).slerp(user, mix(1, pick, across)); // once open, only the one being turned follows the visitor's hand
    node.quaternion.copy(front).slerp(up, across).premultiply(own);
    node.scale.setScalar(node.userData.unit * mix(1, grow, across));
    node.visible = name !== "SSD" || trip > 0;
  }
}
function follow(step, still) { // moves everything towards where the page is scrolled to
  if (!parts.length) return;
  const target = THREE.MathUtils.clamp(scrolled() / Math.min(OPEN_OVER, longest()), 0, 1);
  apart = motion.matches ? Math.round(target) : still ? target : mix(target, apart, Math.exp(-step * FOLLOW));
  if (Math.abs(apart - target) < 0.0005) apart = target;
  hero.classList.toggle("apart", apart > 0.05);
  hero.classList.toggle("open", apart > 0.85);
  for (const part of parts) {
    const goal = !grabbed || grabbed === part ? 1 : 0;
    part.pick = still ? goal : mix(goal, part.pick, Math.exp(-step * FOLLOW));
  }
}
addEventListener("scroll", () => wake(), { passive: true });

// Pinching out on a trackpad scrolls through the same move, and pinching in goes back. A touch screen's own zoom is left alone.
let ctrl = false, pinch = 1;
for (const type of ["keydown", "keyup"]) addEventListener(type, (e) => { ctrl = e.ctrlKey; });
addEventListener("blur", () => { ctrl = false; });
function squeeze(e, amount) { // amount: above 0 when zooming out
  const at = scrolled(), end = Math.min(OPEN_OVER, longest());
  if (!parts.length || (visualViewport?.scale ?? 1) > 1.01 || at < -0.01 || at > longest() || (amount < 0 && at <= 0.001)) return;
  e.preventDefault();
  const to = amount > 0 ? Math.max(at, Math.min(end, at + amount)) : Math.max(0, at + amount);
  scrollBy({ top: (to - at) * innerHeight, behavior: "instant" });
}
show.addEventListener("wheel", (e) => { if (e.ctrlKey && !ctrl) squeeze(e, (e.deltaY * PINCH) / innerHeight); }, { passive: false });
if (matchMedia("(pointer: fine)").matches) { // Safari reports a trackpad pinch this way
  show.addEventListener("gesturestart", (e) => { pinch = 1; if (scrolled() > 0.001) e.preventDefault(); });
  show.addEventListener("gesturechange", (e) => { squeeze(e, (pinch - e.scale) * 1.6); pinch = e.scale; });
}

// The words under the PC open it in one go. So does the browser's own zoom out (Ctrl or Cmd with -, Ctrl with a mouse wheel), which still zooms the page too.
// Both go as far as the start of the feature list where it runs beside the parts, and otherwise to the last of the open PC.
const open = () => scrollBy({ top: Math.min((longest() - scrolled()) * innerHeight, list.getBoundingClientRect().top), behavior: motion.matches ? "instant" : "smooth" });
document.querySelector(".cue").addEventListener("click", open);
const measureWindow = () => ({ w: innerWidth, h: innerHeight, outer: outerWidth, real: innerWidth * devicePixelRatio });
let was = measureWindow();
addEventListener("resize", () => {
  const now = measureWindow(), wider = now.w / was.w, same = Math.abs(now.outer - was.outer) < 2 || Math.abs(now.real / was.real - 1) < 0.01;
  // Zooming out makes the page wider and taller by the same share in a window that has not changed. Resizing it, or moving it to another monitor, does not.
  const zoomedOut = same && wider > 1.03 && Math.abs(wider / (now.h / was.h) - 1) < 0.03;
  was = now;
  if (zoomedOut && parts.length && matchMedia("(pointer: fine)").matches && scrolled() > -0.01 && scrolled() < OPEN_OVER) open();
});

let sharpness = MAX_DPR, slow = 0;
function resize() {
  const view = canvas.getBoundingClientRect(), box = stillPicture.getBoundingClientRect();
  if (!view.height || !box.width || !box.height) return; // no room for the PC
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, sharpness));
  renderer.setSize(view.width, view.height, false);
  measure(view, box);
  wake();
}

// ---- turning the PC
const spin = { x: 0, y: 0 };                 // radians per second
const drag = { id: null, x: 0, y: 0, at: 0, live: false };
const step3 = new THREE.Quaternion(), front = new THREE.Quaternion().setFromAxisAngle(X, REST.tilt).multiply(step3.setFromAxisAngle(Y, REST.yaw));
const held = front.clone();                  // how the PC is turned right now
let idle = 0, fans = [];

function turn(x, y) { // about the screen's axes, so the PC always follows the hand. Once open, each part turns on its own spot
  held.premultiply(step3.setFromAxisAngle(X, x)).premultiply(step3.setFromAxisAngle(Y, y)).normalize();
}
const perPixel = () => Math.PI / THREE.MathUtils.clamp(innerWidth * 0.55, 260, 800);

const ray = new THREE.Raycaster(), spot = new THREE.Vector2();
function onCard(e) { // the part under the pointer
  if (!parts.length) return null;
  const view = canvas.getBoundingClientRect();
  spot.set(((e.clientX - view.left) / view.width) * 2 - 1, 1 - ((e.clientY - view.top) / view.height) * 2);
  ray.setFromCamera(spot, camera);
  const hit = ray.intersectObjects(parts.map((part) => part.grip), false)[0];
  return hit ? parts.find((part) => part.grip === hit.object) : null;
}
canvas.addEventListener("pointerdown", (e) => {
  const part = drag.id === null && e.button === 0 && onCard(e);
  if (!part) return;
  grabbed = apart > 0.85 ? part : null;
  Object.assign(drag, { id: e.pointerId, x: e.clientX, y: e.clientY, at: e.timeStamp, live: e.pointerType !== "touch" });
  Object.assign(spin, { x: 0, y: 0 });
  canvas.setPointerCapture(e.pointerId);
  canvas.style.cursor = "grabbing";
  wake();
});
canvas.addEventListener("pointermove", (e) => {
  if (e.pointerId !== drag.id) {
    if (drag.id === null) canvas.style.cursor = onCard(e) ? "grab" : "";
    return;
  }
  const across = e.clientX - drag.x, down = e.clientY - drag.y;
  drag.live ||= Math.abs(across) > Math.abs(down); // a thumb going up or down is scrolling the page, not turning the card
  if (!drag.live) return;
  canvas.classList.add("spun"); // the hint has done its job
  const x = down * perPixel(), y = across * perPixel();
  const dt = Math.max(1, e.timeStamp - drag.at) / 1000, mix = 1 - Math.exp(-dt * 25);
  spin.x += (x / dt - spin.x) * mix;
  spin.y += (y / dt - spin.y) * mix;
  turn(x, y);
  Object.assign(drag, { x: e.clientX, y: e.clientY, at: e.timeStamp });
  wake();
});
function release(e) {
  if (e.pointerId !== drag.id) return;
  if (resting() || e.type === "pointercancel" || e.timeStamp - drag.at > 80) Object.assign(spin, { x: 0, y: 0 });
  for (const axis of ["x", "y"]) spin[axis] = THREE.MathUtils.clamp(spin[axis], -MAX_FLICK, MAX_FLICK);
  drag.id = null;
  idle = 0;
  canvas.style.cursor = onCard(e) ? "grab" : "";
}
canvas.addEventListener("pointerup", release);
canvas.addEventListener("pointercancel", release);
canvas.addEventListener("keydown", (e) => {
  const [x, y] = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[e.key] ?? [0, 0];
  if (!x && !y) return;
  e.preventDefault();
  grabbed = null;
  if (resting()) turn(x * KEY_TURN, y * KEY_TURN);
  else { spin.x += x * KEY_TURN * FRICTION * 2; spin.y += y * KEY_TURN * FRICTION * 2; }
  idle = 0;
  wake();
});

// ---- the heat limit, shown by the fans: the card warms up, borrowed work stops, the fans slow down while it cools, and work starts again
const heat = document.querySelector(".heat"), [degrees, bar, doing] = ["b", "s", "em"].map((part) => heat.querySelector(part));
let temp = COOL, working = true, blow = 1; // blow: how fast the fans turn, 0 to 1
function warm(step) {
  if (apart < 0.85) [temp, working] = [COOL, true]; // starts over each time the PC is opened
  else temp += step * (working ? WARM_UP : -COOL_DOWN);
  if (temp >= HOT) working = false;
  else if (temp <= COOL) working = true;
  blow = mix(working ? 1 : 0, blow, Math.exp(-step * (working ? 2 : 0.8)));
  const words = [`${Math.floor(temp)}°C`, working ? "Working" : "Work stopped"];
  if (degrees.textContent !== words[0]) degrees.textContent = words[0];
  if (doing.textContent !== words[1]) doing.textContent = words[1];
  bar.style.transform = `scaleX(${THREE.MathUtils.clamp((temp - 40) / (HOT - 40), 0, 1)})`;
}

// ---- frame loop
let frame = 0, last = 0, lost = false, onScreen = true;
function tick(now) {
  frame = 0;
  const gap = last ? (now - last) / 1000 : 0, step = Math.min(gap, MAX_STEP);
  const gripped = drag.id !== null, still = resting();
  follow(step, still);
  if (gripped) idle = 0;
  else {
    turn(spin.x * step, spin.y * step);
    const slowing = Math.exp(-step * FRICTION);
    spin.x *= slowing;
    spin.y *= slowing;
    idle += step;
  }
  if (!gripped && !still && idle >= BACK_AFTER) held.slerp(front, 1 - Math.exp(-step * BACK_SPEED));
  if (!still) {
    warm(step);
    for (const [fan, way] of fans) fan.rotateY(step * FAN_SPEED * blow * way);
  }
  slow = Math.max(0, slow + (gap > SLOW_FRAME && gap < 0.25 ? 1 : -1));
  if (slow > SLOW_LIMIT && sharpness > 1) {
    sharpness -= 0.5;
    slow = 0;
    resize();
  }
  draw();
  canvas.classList.toggle("ready", !lost && !!pc);
  const running = onScreen && !document.hidden && (!still || gripped);
  last = running ? now : 0;
  if (running) wake();
}
function wake() { frame ||= requestAnimationFrame(tick); }

// The browser can take the graphics away (sleep, app switching, driver reset). three.js reloads the model itself.
canvas.addEventListener("webglcontextlost", () => { lost = true; canvas.classList.remove("ready"); });
canvas.addEventListener("webglcontextrestored", () => { lost = false; studio(); wake(); });

async function load(url, tries = 4) {
  for (let wait = 1000; ; wait *= 2) {
    try {
      const file = await fetch(url);
      if (!file.ok) throw new Error(`${url}: ${file.status}`);
      let bytes = await file.arrayBuffer();
      if (new Uint8Array(bytes)[0] === 0x1f) bytes = await new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"))).arrayBuffer();
      return await new GLTFLoader().parseAsync(bytes, "");
    } catch (error) {
      if (!--tries) throw error;
      await new Promise((done) => setTimeout(done, wait));
    }
  }
}
// The SSD is not in the model, so it is built here: an M.2 stick, in millimeters, with its gold contacts on the left.
function makeSSD() {
  const ssd = new THREE.Group(), add = (geometry, material, x, y, z) => { const mesh = new THREE.Mesh(geometry, material); mesh.position.set(x, y, z); ssd.add(mesh); };
  const paint = (color, metalness, roughness, map = null) => new THREE.MeshStandardMaterial({ color, metalness, roughness, map });
  const black = paint("#17181A", 0.1, 0.5), chip = paint("#2A2B2E", 0.1, 0.38), gold = paint("#CFC3A6", 1, 0.32), silver = paint("#B9BCC0", 1, 0.35);
  const extrude = (shape, thick, edge) => new THREE.ExtrudeGeometry(shape, { depth: thick - edge * 2, bevelSize: edge, bevelThickness: edge, bevelOffset: -edge, bevelSegments: 2, curveSegments: 16 });
  const block = (w, h, thick, r = 0.4, edge = 0.12) => {
    const shape = new THREE.Shape(), a = w / 2 - r, b = h / 2 - r;
    shape.absarc(a, b, r, 0, Math.PI / 2).absarc(-a, b, r, Math.PI / 2, Math.PI).absarc(-a, -b, r, Math.PI, Math.PI * 1.5).absarc(a, -b, r, Math.PI * 1.5, Math.PI * 2);
    return extrude(shape.closePath(), thick, edge).translate(0, 0, edge);
  };
  const row = (w, h, thick, material, spots) => { // many small ones, drawn in one go
    const mesh = new THREE.InstancedMesh(new THREE.BoxGeometry(w, h, thick), material, spots.length), at = new THREE.Matrix4();
    spots.forEach(([x, y, z], i) => mesh.setMatrixAt(i, at.makeTranslation(x, y, z)));
    ssd.add(mesh);
  };
  // the board: a narrower end with a key cut for the slot, and half a hole for the screw
  const board = new THREE.Shape();
  board.moveTo(40, 11).lineTo(-36, 11).lineTo(-36, 9.9).lineTo(-40, 9.9).lineTo(-40, 6.7).lineTo(-36.5, 6.7).lineTo(-36.5, 5.5).lineTo(-40, 5.5).lineTo(-40, -9.9).lineTo(-36, -9.9).lineTo(-36, -11).lineTo(40, -11).lineTo(40, -1.8);
  board.absarc(40, 0, 1.8, Math.PI * 1.5, Math.PI / 2, true).lineTo(40, 11);
  add(extrude(board, 0.9, 0.1), black, 0, 0, -0.35);
  const ring = new THREE.Shape();
  ring.absarc(40, 0, 3, Math.PI * 1.5, Math.PI / 2, true).lineTo(40, 1.8).absarc(40, 0, 1.8, Math.PI / 2, Math.PI * 1.5, false).closePath();
  add(new THREE.ShapeGeometry(ring, 24), gold, 0, 0, 0.47);
  row(2.9, 0.34, 0.06, gold, Array.from({ length: 38 }, (_, i) => [-38.3, 9.4 - i * 0.5, 0.46]).filter(([, y]) => y > 6.9 || y < 5.3));
  // the chips, and the little parts around them
  add(block(12, 12, 1.3), silver, -21, 0, 0.45);
  add(block(8, 13, 1.2), chip, -8, 0, 0.45);
  for (const x of [8, 26]) add(block(15, 18, 1.4), chip, x, 0, 0.45);
  row(1.5, 0.8, 0.7, silver, [...Array(6).keys()].flatMap((i) => [[-32.5, 7.5 - i * 3, 0.8], [-24.5 + i * 1.9 * 1.2, 8.6, 0.8], [-24.5 + i * 1.9 * 1.2, -8.6, 0.8]]));
  row(0.9, 0.7, 0.75, chip, [...Array(6).keys()].flatMap((i) => [[-32.5, 7.5 - i * 3, 0.8], [-24.5 + i * 1.9 * 1.2, 8.6, 0.8], [-24.5 + i * 1.9 * 1.2, -8.6, 0.8]]));
  row(2.4, 2.4, 1, chip, [[-29.6, 6, 0.95], [-29.6, 1.5, 0.95], [-29.6, -5.5, 0.95]]);
  // the sticker
  const paper = document.createElement("canvas"), pen = paper.getContext("2d");
  Object.assign(paper, { width: 1024, height: 512 });
  pen.fillStyle = "#F4F4F4";
  pen.fillRect(0, 0, 1024, 512);
  pen.fillStyle = "#0A0A0A";
  pen.font = "700 230px system-ui, sans-serif";
  pen.fillText("SSD", 60, 262);
  pen.font = "600 84px system-ui, sans-serif";
  pen.fillText("2 TB", 66, 420);
  pen.font = "500 44px system-ui, sans-serif";
  pen.fillText("NVMe M.2", 300, 418);
  for (let i = 0, x = 690; x < 950; i++) { const w = [5, 9, 4, 13, 6][(i * 7) % 5]; pen.fillRect(x, 90, w, 172); x += w + [6, 10, 5][i % 3]; } // a barcode
  const print = new THREE.CanvasTexture(paper);
  print.colorSpace = THREE.SRGBColorSpace;
  print.anisotropy = 8;
  add(new THREE.PlaneGeometry(35, 17.5), paint("#FFFFFF", 0, 0.6, print), 17, 0, 1.9);
  ssd.name = "SSD";
  ssd.scale.setScalar(0.01);
  return ssd;
}
const { scene: model } = await load("gaming-pc.glb.gz?v=8").catch(giveUp);
pc = model.getObjectByName("PC");
const { palette, names } = pc.userData;
shared.palette.value = palette.flatMap((row, i) => {
  const [shade, metal, roughness] = UNLIT[names[i]] ?? [];
  const [r, g, b, ...rest] = UNLIT[names[i]] ? [shade, shade, shade, metal, roughness, 0, 0] : row;
  return [new THREE.Vector4(r, g, b, 0), new THREE.Vector4(...rest)];
});
model.traverse((part) => {
  if (part.isMesh) dress(part, palette.length);
  // Side and bottom fans pull air in, the others push it out; the card's own two turn against each other.
  if (/^(FanRotor|CardFan)/.test(part.name)) fans.push([part, /Side|Bottom|Right/.test(part.name) ? 1 : -1]);
});
scene.add(model);
model.updateMatrixWorld(true);
const drive = makeSSD();
drive.position.fromArray(SSD_HOME).add(pc.getObjectByName("Motherboard").position);
pc.add(drive);
pc.updateMatrixWorld(true);
pc.getObjectByName("Motherboard").attach(pc.getObjectByName("Memory"));
pc.getObjectByName("Case").attach(pc.getObjectByName("Power"));
for (const [name, { turn: angles, ...how }] of Object.entries(PARTS)) {
  const node = pc.getObjectByName(name), unit = node.scale.x, size = new THREE.Box3().setFromObject(node).getSize(new THREE.Vector3());
  const grip = new THREE.Mesh(new THREE.BoxGeometry(...size.clone().divideScalar(unit).toArray()));
  grip.visible = false; // only there to be grabbed
  node.userData.unit = unit;
  node.add(grip);
  const part = { name, node, home: node.position.clone(), grip, wide: size.x, pick: 1, ...how };
  if (angles) {
    const up = new THREE.Quaternion().setFromEuler(new THREE.Euler(...angles));
    const held = new THREE.Box3().setFromCenterAndSize(spare.set(0, 0, 0), size).applyMatrix4(new THREE.Matrix4().makeRotationFromQuaternion(up)).getSize(new THREE.Vector3()); // its size as it is held up
    Object.assign(part, { up, held, at: new THREE.Vector3(), grow: 1, slot: document.querySelector(`[data-part="${name}"] > i`) });
  }
  parts.push(part);
}
cables = pc.getObjectByName("Wires");
pc.getObjectByName("Case").attach(cables);
cablesHome = cables.position.z;

studio();
applyTheme();
resize();
new MutationObserver(applyTheme).observe(root, { attributeFilter: ["data-theme", "data-paused"] });
const sizes = new ResizeObserver(() => { resize(); draw(); }); // draw now: a resized canvas starts out blank
sizes.observe(canvas);
sizes.observe(stillPicture);
new IntersectionObserver((seen) => { onScreen = seen.at(-1).isIntersecting; wake(); }).observe(canvas); // rest once scrolled away
motion.addEventListener("change", wake);
document.addEventListener("visibilitychange", wake);
