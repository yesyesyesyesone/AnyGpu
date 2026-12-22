// Gaming PC on the home page. It faces forward and stays put; drag, flick, or use the arrow keys to spin it, and it turns back to the front.
// The model is web/gaming-pc.glb.gz, made by models/gaming-pc/web.py from models/gaming-pc/gaming-pc.blend (1 unit = 100 mm).
// Until the canvas is .ready the page shows a still picture of the PC, so any failure in here leaves that up.
// The page's CSS says where the PC sits, by where it puts that picture.
import * as THREE from "./three-0.180.0/three.module.min.js";
import { GLTFLoader } from "./three-0.180.0/GLTFLoader.js";

const REST = { tilt: 0.1, yaw: 0 };        // facing forward, seen from slightly above, radians (gaming-pc.webp shows the same)
const FRAME = { width: 6.4, height: 6.5 }; // the least scene that must stay in view: the PC is 5.3 wide, 5.5 tall, 3.1 deep
const LOOK = { light: { exposure: 1.15, env: 0.9 }, dark: { exposure: 1.15, env: 0.9 } };
const MAX_DPR = 2, MAX_STEP = 0.05, FRICTION = 1.9, FAN_SPEED = 3.2, KEY_TURN = 0.2, MAX_FLICK = 9;
const BACK_AFTER = 0.8, BACK_SPEED = 2.5;  // seconds after letting go until it turns back to the front, and how briskly
const SLOW_FRAME = 0.045, SLOW_LIMIT = 40; // under 22 fps for this many frames, draw fewer pixels
// The model was built with RGB lights in these parts. They are switched off here: color, metal, roughness.
const UNLIT = { rgb: [0.2, 0, 0.45], rgb_soft: [0.2, 0, 0.45], rgb_blade: [0.09, 0, 0.35], coolant: [0.55, 0, 0.15] };

const canvas = document.getElementById("gpu"), stillPicture = document.getElementById("still");
const motion = matchMedia("(prefers-reduced-motion: reduce)"), root = document.documentElement;
const resting = () => motion.matches || "paused" in root.dataset; // less motion asked for, here or in the system settings
const X = new THREE.Vector3(1, 0, 0), Y = new THREE.Vector3(0, 1, 0);

const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
renderer.toneMapping = THREE.NeutralToneMapping;
const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(26, 1, 0.1, 50);
const card = new THREE.Group(); // the PC, what the visitor turns
scene.add(card);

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
// One shader does every solid part: each corner of the model carries a palette row and how open it is to the room.
let pc = null;
const shared = { palette: { value: [] }, toPc: { value: new THREE.Matrix4() } };
const VERTEX = `
attribute vec4 color; attribute float _row;
uniform vec4 palette[ROWS * 2]; uniform mat4 toPc;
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
      int row = int(_row + 0.5) * 2; vPaint = palette[row].rgb; vKind = palette[row + 1]; vOpen = color.a;
      mat4 home = toPc * modelMatrix; vSpot = (home * vec4(position, 1.0)).xyz; vFace = mat3(home) * normal;`]]);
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
function clear(tint, shine) { // glass and clear plastic: a little tint, and what the room reflects in it
  const material = new THREE.MeshStandardMaterial({ color: 0, roughness: 0.05, transparent: true, depthWrite: false,
    blending: THREE.CustomBlending, blendSrc: THREE.OneFactor, blendDst: THREE.OneMinusSrcAlphaFactor });
  material.onBeforeCompile = (shader) => {
    shader.fragmentShader = shader.fragmentShader.replace("#include <opaque_fragment>",
      `gl_FragColor = vec4(totalSpecular * ${shine.toFixed(2)}, min(1.0, ${tint.toFixed(3)} + max(totalSpecular.r, totalSpecular.b) * 0.5));`);
  };
  material.customProgramCacheKey = () => `clear${tint}`;
  return material;
}
const paints = {};
function dress(part, rows) {
  const { name, map } = part.material;
  part.material = paints[name] ??= name === "glass" ? clear(0.06, 0.7) : name === "acrylic" ? clear(0.02, 0.5) : solid(map, name === "lcd", rows);
  part.renderOrder = { acrylic: 1, glass: 2 }[name] ?? 0;
}

function draw() {
  if (!pc) return;
  scene.updateMatrixWorld();
  shared.toPc.value.copy(pc.matrixWorld).invert();
  renderer.render(scene, camera);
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

// ---- turning the PC
const spin = { x: 0, y: 0 };                 // radians per second
const drag = { id: null, x: 0, y: 0, at: 0, live: false };
const step3 = new THREE.Quaternion(), front = new THREE.Quaternion().setFromAxisAngle(X, REST.tilt).multiply(step3.setFromAxisAngle(Y, REST.yaw));
let idle = 0, fans = [], grip = null;

function turn(x, y) { // about the screen's axes, so the card always follows the hand
  card.quaternion.premultiply(step3.setFromAxisAngle(X, x)).premultiply(step3.setFromAxisAngle(Y, y)).normalize();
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
  if (!held && !still && idle >= BACK_AFTER) card.quaternion.slerp(front, 1 - Math.exp(-step * BACK_SPEED));
  if (!still) for (const [fan, way] of fans) fan.rotateY(step * FAN_SPEED * way);
  slow = Math.max(0, slow + (gap > SLOW_FRAME && gap < 0.25 ? 1 : -1));
  if (slow > SLOW_LIMIT && sharpness > 1) {
    sharpness -= 0.5;
    slow = 0;
    resize();
  }
  draw();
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
const { scene: model } = await load("gaming-pc.glb.gz?v=4");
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
const size = new THREE.Box3().setFromObject(model);
grip = new THREE.Mesh(new THREE.BoxGeometry(...size.getSize(new THREE.Vector3()).toArray()));
size.getCenter(grip.position);
grip.visible = false; // only there to be grabbed
card.add(model, grip);
card.quaternion.copy(front);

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
