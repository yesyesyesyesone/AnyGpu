// Floating RTX 5090 on the home page. It turns by itself; drag, flick, or use the arrow keys to spin it any way round.
// The model is web/rtx-5090.glb, exported from models/rtx-5090.blend (1 unit = 100 mm).
// Until the canvas is .ready the page shows a still picture of the card, so any failure in here leaves that up.
// The page's CSS says where the card sits, by where it puts that picture.
import * as THREE from "./three-0.180.0/three.module.min.js";
import { GLTFLoader } from "./three-0.180.0/GLTFLoader.js";

const REST = { tilt: 0.42, yaw: 0.5 };      // three-quarter view it starts from, radians (rtx-5090.webp shows the same)
const FRAME = { width: 3.75, height: 3.3 }; // the least scene that must stay in view, card is 3.04 wide
const LIFT = 0.2;                           // sits this far up, so the bracket clears the bottom edge as it comes round
const LOOK = { light: { exposure: 1.25, env: 1.2 }, dark: { exposure: 1.15, env: 1.25 } };
const MAX_DPR = 2, MAX_STEP = 0.05, FRICTION = 1.9, FAN_SPEED = 1.8, KEY_TURN = 0.2, MAX_FLICK = 9;
const TURN_SPEED = 0.35, TURN_AFTER = 1.2; // turning by itself: radians per second (18 s a lap), seconds after letting go
const SLOW_FRAME = 0.045, SLOW_LIMIT = 40; // under 22 fps for this many frames, draw fewer pixels

const canvas = document.getElementById("gpu"), stillPicture = document.getElementById("still");
const motion = matchMedia("(prefers-reduced-motion: reduce)"), root = document.documentElement;
const resting = () => motion.matches || "paused" in root.dataset; // less motion asked for, here or in the system settings
const X = new THREE.Vector3(1, 0, 0), Y = new THREE.Vector3(0, 1, 0);

const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
renderer.toneMapping = THREE.ACESFilmicToneMapping;
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(26, 1, 0.1, 50);
const float = new THREE.Group(), card = new THREE.Group(); // float: idle drift, card: what the visitor turns
float.add(card);
scene.add(float);

// Photo-studio softboxes for the metal to reflect, with a little of the page's green from below.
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
  panel("#76B900", 1.5, [10, 3], [-3, -8, 1]);  // the page's glow
  const maker = new THREE.PMREMGenerator(renderer);
  scene.environment = maker.fromScene(room, 0.03).texture;
  maker.dispose();
}

function applyTheme() {
  const look = LOOK[root.dataset.theme] ?? LOOK.light;
  renderer.toneMappingExposure = look.exposure;
  scene.environmentIntensity = look.env;
  wake();
}

let sharpness = MAX_DPR, slow = 0;
function resize() {
  const view = canvas.getBoundingClientRect(), box = stillPicture.getBoundingClientRect();
  if (!view.height || !box.width || !box.height) return; // no room for the card
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, sharpness));
  renderer.setSize(view.width, view.height, false);
  camera.aspect = box.width / box.height;
  const tall = Math.max(FRAME.height, FRAME.width / camera.aspect);
  camera.position.z = tall / 2 / Math.tan(THREE.MathUtils.degToRad(camera.fov / 2));
  // Aim at the still picture's box, but draw the whole canvas around it, so a flicked card is never cut off.
  camera.setViewOffset(box.width, box.height, view.left - box.left, view.top - box.top, view.width, view.height);
  wake();
}

// ---- turning the card
const spin = { x: 0, y: 0 };                 // radians per second
const drag = { id: null, x: 0, y: 0, at: 0, live: false };
const step3 = new THREE.Quaternion(), upright = new THREE.Quaternion();
let idle = 0, turning = false, yaw = REST.yaw, way = 1, drift = 1, clock = 0, fans = [], grip = null;

function turn(x, y) { // about the screen's axes, so the card always follows the hand
  card.quaternion.premultiply(step3.setFromAxisAngle(X, x)).premultiply(step3.setFromAxisAngle(Y, y)).normalize();
}
function pose(yaw, out) { return out.setFromAxisAngle(X, REST.tilt).multiply(step3.setFromAxisAngle(Y, yaw)); }
function facing() { // the yaw that keeps whichever side was left facing us
  const [face, side] = [new THREE.Vector3(0, 0, 1), new THREE.Vector3(1, 0, 0)]
    .map((v) => v.applyQuaternion(card.quaternion).applyAxisAngle(X, -REST.tilt));
  return Math.hypot(face.x, face.z) > 0.35 ? Math.atan2(face.x, face.z) : Math.atan2(-side.z, side.x);
}
const perPixel = () => Math.PI / THREE.MathUtils.clamp(innerWidth * 0.55, 260, 800);

const ray = new THREE.Raycaster(), spot = new THREE.Vector2();
function onCard(e) {
  if (!grip) return false;
  const view = canvas.getBoundingClientRect();
  spot.set(((e.clientX - view.left) / view.width) * 2 - 1, 1 - ((e.clientY - view.top) / view.height) * 2);
  ray.setFromCamera(spot, camera);
  return ray.intersectObject(grip).length > 0;
}
canvas.addEventListener("pointerdown", (e) => {
  if (drag.id !== null || e.button !== 0 || !onCard(e)) return;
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
  way = Math.sign(spin.y) || way; // carry on the way it was flicked
  canvas.style.cursor = onCard(e) ? "grab" : "";
}
canvas.addEventListener("pointerup", release);
canvas.addEventListener("pointercancel", release);
canvas.addEventListener("keydown", (e) => {
  const [x, y] = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[e.key] ?? [0, 0];
  if (!x && !y) return;
  e.preventDefault();
  if (resting()) turn(x * KEY_TURN, y * KEY_TURN);
  else { spin.x += x * KEY_TURN * FRICTION * 2; spin.y += y * KEY_TURN * FRICTION * 2; }
  idle = 0;
  way = y || way;
  wake();
});

// ---- frame loop
let frame = 0, last = 0, lost = false, onScreen = true;
function tick(now) {
  frame = 0;
  const gap = last ? (now - last) / 1000 : 0, step = Math.min(gap, MAX_STEP);
  const held = drag.id !== null, still = resting();
  if (held) idle = 0;
  else {
    turn(spin.x * step, spin.y * step);
    const slowing = Math.exp(-step * FRICTION);
    spin.x *= slowing;
    spin.y *= slowing;
    idle += step;
  }
  const free = !held && !still && idle >= TURN_AFTER && Math.hypot(spin.x, spin.y) < TURN_SPEED;
  if (free) {
    if (!turning) yaw = facing();
    yaw += way * TURN_SPEED * step;
    card.quaternion.slerp(pose(yaw, upright), 1 - Math.exp(-step * 1.4));
  }
  turning = free;
  if (!still) {
    clock += step;
    for (const fan of fans) fan.rotateY(step * FAN_SPEED);
  }
  drift += ((held || still ? 0 : 1) - drift) * (1 - Math.exp(-step * 3));
  float.position.y = LIFT + Math.sin(clock * 0.9) * 0.07 * drift;
  float.rotation.set(Math.sin(clock * 0.6) * 0.035 * drift, Math.sin(clock * 0.42) * 0.11 * drift, Math.sin(clock * 0.5) * 0.015 * drift);
  slow = Math.max(0, slow + (gap > SLOW_FRAME && gap < 0.25 ? 1 : -1));
  if (slow > SLOW_LIMIT && sharpness > 1) {
    sharpness -= 0.5;
    slow = 0;
    resize();
  }
  renderer.render(scene, camera);
  canvas.classList.toggle("ready", !lost && !!grip);
  const running = onScreen && !document.hidden && (!still || held);
  last = running ? now : 0;
  if (running) wake();
}
function wake() { frame ||= requestAnimationFrame(tick); }

// The browser can take the graphics away (sleep, app switching, driver reset). three.js reloads the model itself.
canvas.addEventListener("webglcontextlost", () => { lost = true; canvas.classList.remove("ready"); });
canvas.addEventListener("webglcontextrestored", () => { lost = false; studio(); wake(); });

async function load(url, tries = 4) {
  for (let wait = 1000; ; wait *= 2) {
    try { return await new GLTFLoader().loadAsync(url); } catch (error) {
      if (!--tries) throw error;
      await new Promise((done) => setTimeout(done, wait));
    }
  }
}
const { scene: model } = await load("rtx-5090.glb?v=5");
fans = ["FanLeft", "FanRight"].map((name) => model.getObjectByName(name));
model.traverse((part) => {
  if (part.material?.name === "gpu_hub") part.material.anisotropyRotation = Math.PI / 2; // spun-metal shine
});
const size = new THREE.Box3().setFromObject(model);
grip = new THREE.Mesh(new THREE.BoxGeometry(...size.getSize(new THREE.Vector3()).toArray()));
size.getCenter(grip.position);
grip.visible = false; // only there to be grabbed
card.add(model, grip);
pose(REST.yaw, card.quaternion);

const key = new THREE.DirectionalLight("#FFFFFF", 2.2), rim = new THREE.DirectionalLight("#DCE8FF", 1.4);
key.position.set(-3, 5, 6);
rim.position.set(4, 3, -5);
scene.add(key, rim);

studio();
applyTheme();
resize();
new MutationObserver(applyTheme).observe(root, { attributeFilter: ["data-theme", "data-paused"] });
const sizes = new ResizeObserver(() => { resize(); renderer.render(scene, camera); }); // draw now: a resized canvas starts out blank
sizes.observe(canvas);
sizes.observe(stillPicture);
new IntersectionObserver((seen) => { onScreen = seen.at(-1).isIntersecting; wake(); }).observe(canvas); // rest once scrolled away
motion.addEventListener("change", wake);
document.addEventListener("visibilitychange", wake);
