// The moving map lines behind the page. They rise into a hill under the pointer, and a click sends a ripple through them.
// A plain-JS port of the TopographyBackground React component. The colors are #bg's own, in the page's CSS.
const SETTINGS = { levels: 16, speed: 1, scale: 1, peak: 1 };
const FEATURE = 280, RANGE = 0.95, HILL_RADIUS = 90, RIPPLE_WIDTH = 60; // CSS pixels, except RANGE: the heights that get lines
const RISE = 1.8, RIPPLE = 2.6, MAX_RIPPLES = 4;                        // seconds
const MAX_DPR = 2, MAX_PIXELS = 4_000_000, MAX_STEP = 0.064;

const VERTEX = `attribute vec2 position;
void main() { gl_Position = vec4(position, 0.0, 1.0); }`;
// Perlin noise makes the land; each pixel then works out how close it is to the nearest line. Every fifth line is heavier.
const FRAGMENT = `#extension GL_OES_standard_derivatives : enable
precision highp float;
uniform sampler2D permutation;
uniform vec2 size, hill;
uniform float dpr, feature, z, gap, range, amount, lift, hillRadius, reach, rippleWidth;
uniform vec4 ripples[${MAX_RIPPLES}]; // x, y, progress, in use
uniform vec3 color;
float perm(float i) { return floor(texture2D(permutation, vec2((mod(i, 256.0) + 0.5) / 256.0, 0.5)).r * 255.0 + 0.5); }
float fade(float t) { return t * t * t * (t * (t * 6.0 - 15.0) + 10.0); }
float grad(float hash, float x, float y, float z) {
  float h = mod(hash, 16.0), u = h < 8.0 ? x : y, v = h < 4.0 ? y : (h == 12.0 || h == 14.0 ? x : z);
  return (mod(h, 2.0) == 0.0 ? u : -u) + (mod(floor(h / 2.0), 2.0) == 0.0 ? v : -v);
}
float noise(vec3 p) {
  vec3 cell = mod(floor(p), 256.0), f = p - floor(p);
  float u = fade(f.x), v = fade(f.y), w = fade(f.z);
  float A = perm(cell.x) + cell.y, AA = perm(A) + cell.z, AB = perm(A + 1.0) + cell.z;
  float B = perm(cell.x + 1.0) + cell.y, BA = perm(B) + cell.z, BB = perm(B + 1.0) + cell.z;
  return mix(
    mix(mix(grad(perm(AA), f.x, f.y, f.z), grad(perm(BA), f.x - 1.0, f.y, f.z), u),
      mix(grad(perm(AB), f.x, f.y - 1.0, f.z), grad(perm(BB), f.x - 1.0, f.y - 1.0, f.z), u), v),
    mix(mix(grad(perm(AA + 1.0), f.x, f.y, f.z - 1.0), grad(perm(BA + 1.0), f.x - 1.0, f.y, f.z - 1.0), u),
      mix(grad(perm(AB + 1.0), f.x, f.y - 1.0, f.z - 1.0), grad(perm(BB + 1.0), f.x - 1.0, f.y - 1.0, f.z - 1.0), u), v), w);
}
void main() {
  vec2 point = vec2(gl_FragCoord.x, size.y - gl_FragCoord.y) / dpr, n = point / feature;
  float value = noise(vec3(n, z)) * 1.1 + noise(vec3(n * 2.1, z * 1.7)) * 0.45;
  value += lift * exp(-length(point - hill) / hillRadius);
  for (int i = 0; i < ${MAX_RIPPLES}; i++) {
    vec4 ripple = ripples[i];
    if (ripple.w < 0.5) continue;
    float d = length(point - ripple.xy) - ripple.z * reach;
    value += 0.9 * (1.0 - ripple.z) * cos(d / rippleWidth * 1.8) * exp(-(d * d) / (2.0 * rippleWidth * rippleWidth));
  }
  float level = (value * amount + range) / gap, nearest = floor(level + 0.5);
  float slope = length(vec2(dFdx(level), dFdy(level))), pixels = abs(level - nearest) / max(slope, 1e-6);
  bool major = mod(nearest, 5.0) == 0.0;
  float width = (major ? 1.5 : 1.0) * dpr;
  float alpha = slope > 1e-6 ? clamp(width * 0.5 + 0.5 - pixels, 0.0, 1.0) * (major ? 0.85 : 0.4) : 0.0;
  gl_FragColor = vec4(color * alpha, alpha);
}`;

// The numbers 0 to 255 shuffled, always the same way, so the land looks the same on every visit.
const PERMUTATION = Uint8Array.from({ length: 256 }, (_, i) => i);
for (let i = 255, seed = 1013; i > 0; i--) {
  seed = (seed * 16807) % 2147483647;
  const j = seed % (i + 1);
  [PERMUTATION[i], PERMUTATION[j]] = [PERMUTATION[j], PERMUTATION[i]];
}

const canvas = document.getElementById("bg"), root = document.documentElement;
const motion = matchMedia("(prefers-reduced-motion: reduce)");
const resting = () => motion.matches || "paused" in root.dataset; // less motion asked for, here or in the system settings
const gl = canvas.getContext("webgl", { antialias: false, depth: false });
let at = null, frame = 0, last = 0, time = 0, age = resting() ? RISE : 0, onScreen = true, ripples = [];

const spring = (stiffness, damping, value) => ({ stiffness, damping, value, goal: value, speed: 0 });
const hill = { x: spring(120, 20, innerWidth / 2), y: spring(120, 20, innerHeight / 2), up: spring(80, 18, 0) };
function settle(s, step) {
  for (let left = step; left > 0; left -= 1 / 120) {
    const dt = Math.min(left, 1 / 120);
    s.speed += ((s.goal - s.value) * s.stiffness - s.speed * s.damping) * dt;
    s.value += s.speed * dt;
  }
}
const ease = (x1, y1, x2, y2) => (x) => { // the same curve as CSS cubic-bezier()
  if (x <= 0 || x >= 1) return Math.min(1, Math.max(0, x));
  const curve = (a, b, t) => 3 * a * t * (1 - t) ** 2 + 3 * b * t * t * (1 - t) + t ** 3;
  let low = 0, high = 1;
  for (let i = 0; i < 20; i++) { const t = (low + high) / 2; if (curve(x1, x2, t) < x) low = t; else high = t; }
  return curve(y1, y2, low);
};
const riseEase = ease(0.16, 1, 0.3, 1), rippleEase = ease(0.25, 0.4, 0.45, 1);

function build() {
  if (!gl.getExtension("OES_standard_derivatives")) return null;
  const program = gl.createProgram();
  for (const [kind, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]]) {
    const shader = gl.createShader(kind);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return null;
  gl.useProgram(program);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW); // one triangle over everything
  const position = gl.getAttribLocation(program, "position");
  gl.enableVertexAttribArray(position);
  gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
  gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
  gl.pixelStorei(gl.UNPACK_ALIGNMENT, 1);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.LUMINANCE, 256, 1, 0, gl.LUMINANCE, gl.UNSIGNED_BYTE, PERMUTATION);
  for (const name of [gl.TEXTURE_MIN_FILTER, gl.TEXTURE_MAG_FILTER]) gl.texParameteri(gl.TEXTURE_2D, name, gl.NEAREST);
  for (const name of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D, name, gl.CLAMP_TO_EDGE);
  const spots = {};
  for (const name of ["size", "hill", "dpr", "feature", "z", "gap", "range", "amount", "lift", "hillRadius", "reach", "rippleWidth", "ripples", "color"])
    spots[name] = gl.getUniformLocation(program, name);
  gl.uniform1f(spots.range, RANGE);
  gl.uniform1f(spots.hillRadius, HILL_RADIUS);
  gl.uniform1f(spots.rippleWidth, RIPPLE_WIDTH);
  return spots;
}

function draw(step) {
  if (!at) return;
  time += step * SETTINGS.speed;
  age += step;
  for (const part of Object.values(hill)) settle(part, step);
  for (const ripple of ripples) ripple.age += step;
  ripples = ripples.filter((ripple) => ripple.age < RIPPLE);

  const [wide, tall] = [canvas.clientWidth, canvas.clientHeight];
  const sharp = Math.min(devicePixelRatio || 1, MAX_DPR), dpr = sharp * Math.min(1, Math.sqrt(MAX_PIXELS / Math.max(1, wide * tall * sharp ** 2)));
  const [w, h] = [wide, tall].map((side) => Math.max(1, Math.round(side * dpr)));
  if (canvas.width !== w || canvas.height !== h) Object.assign(canvas, { width: w, height: h });
  gl.viewport(0, 0, w, h);
  gl.uniform2f(at.size, w, h);
  gl.uniform1f(at.dpr, dpr);
  gl.uniform1f(at.feature, FEATURE * SETTINGS.scale);
  gl.uniform1f(at.z, time * 0.05);
  gl.uniform1f(at.gap, (2 * RANGE) / SETTINGS.levels);
  gl.uniform1f(at.amount, resting() ? 1 : riseEase(age / RISE));
  gl.uniform1f(at.lift, hill.up.value * SETTINGS.peak * 1.5);
  gl.uniform2f(at.hill, hill.x.value, hill.y.value);
  gl.uniform4fv(at.ripples, packed());
  gl.uniform1f(at.reach, Math.hypot(wide, tall) * 0.8);
  gl.uniform3fv(at.color, getComputedStyle(canvas).color.match(/[\d.]+/g).slice(0, 3).map((part) => part / 255));
  gl.drawArrays(gl.TRIANGLES, 0, 3);
}
function packed() {
  const all = new Float32Array(MAX_RIPPLES * 4);
  ripples.forEach(({ x, y, age }, i) => all.set([x, y, rippleEase(age / RIPPLE), 1], i * 4));
  return all;
}

function tick(now) {
  frame = 0;
  const running = onScreen && !resting() && !document.hidden;
  draw(running && last ? Math.min((now - last) / 1000, MAX_STEP) : 0);
  last = running ? now : 0;
  if (running) wake();
}
function wake() { frame ||= requestAnimationFrame(tick); }

if (gl) at = build();
if (at) { // without WebGL the page keeps its plain background
  canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); at = null; });
  canvas.addEventListener("webglcontextrestored", () => { at = build(); wake(); });
  new ResizeObserver(wake).observe(canvas);
  new MutationObserver(wake).observe(root, { attributeFilter: ["data-theme", "data-paused"] });
  new IntersectionObserver((seen) => { onScreen = seen.at(-1).isIntersecting; wake(); }).observe(document.querySelector(".hero"));
  motion.addEventListener("change", wake);
  document.addEventListener("visibilitychange", wake);
  const follow = (e) => {
    if (resting()) return;
    if (hill.up.value < 0.01) Object.assign(hill.x, { value: e.clientX, speed: 0 }), Object.assign(hill.y, { value: e.clientY, speed: 0 }); // rise right here, not on the way over
    hill.x.goal = e.clientX;
    hill.y.goal = e.clientY;
    hill.up.goal = 1;
  };
  const lower = () => { hill.up.goal = 0; };
  addEventListener("pointermove", follow);
  addEventListener("pointerdown", (e) => {
    if (resting()) return;
    follow(e);
    ripples = [...ripples.slice(1 - MAX_RIPPLES), { x: e.clientX, y: e.clientY, age: 0 }];
  });
  for (const end of ["pointerup", "pointercancel"]) addEventListener(end, (e) => { if (e.pointerType === "touch") lower(); });
  root.addEventListener("pointerleave", lower);
  wake();
}
