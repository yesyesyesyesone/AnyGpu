// Flowing smoke, soft behind the whole page and thick inside the word "Borrow".
// The background is a plain-JS port of the ShaderArt React component.
const SETTINGS = { speed: 1, scale: 1, intensity: 0.85 };
// calm: how much of the glow is held back behind the logo, 0 to 1. word: the dark, middle and bright green in the letters.
const THEMES = {
  light: { base: "#FFFFFF", accent: "#5FA000", ink: "#0B0B0B", calm: 0, word: ["#1B3F00", "#4A8200", "#5B9A00"] },
  dark: { base: "#0B0B0B", accent: "#76B900", ink: "#FFFFFF", calm: 0.8, word: ["#427E00", "#76B900", "#D2FF62"] },
};
const MAX_DPR = 2, MAX_PIXELS = 2_000_000, MAX_STEP = 0.1, PULL_EASE = 3, EDGE = 2; // EDGE: spare pixels around the letters

const VERTEX = `attribute vec2 position;
void main() { gl_Position = vec4(position, 0.0, 1.0); }`;
// Gradient noise (fbm) warped through itself twice.
const SMOKE = `precision highp float;
vec2 hash(vec2 p) {
  vec3 q = fract(p.xyx * vec3(0.1031, 0.103, 0.0973)); q += dot(q, q.yzx + 33.33);
  return fract((q.xx + q.yz) * q.zy) * 2.0 - 1.0;
}
float noise(vec2 p) {
  vec2 i = floor(p), f = fract(p), u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0), e = vec2(1, 0);
  return mix(mix(dot(hash(i), f), dot(hash(i + e), f - e), u.x),
    mix(dot(hash(i + e.yx), f - e.yx), dot(hash(i + 1.0), f - 1.0), u.x), u.y);
}
float fbm(vec2 p) {
  float sum = 0.0;
  for (int i = 0; i < 4; i++) {
    sum += 0.5 * pow(0.45, float(i)) * noise(p);
    p = mat2(1.6, 1.2, -1.2, 1.6) * p + vec2(3.1, 1.7);
  }
  return sum;
}
vec3 smoke(vec2 p, float t) { // how thick it is here, how close to a crest, how far from a crease
  vec2 q = vec2(fbm(p + vec2(0.0, t)), fbm(p + vec2(5.2, 1.3) - t));
  vec2 r = vec2(fbm(p + 3.0 * q + vec2(1.7, 9.2) + 0.6 * t), fbm(p + 3.0 * q + vec2(8.3, 2.8) - 0.5 * t));
  float v = clamp(0.5 + 1.8 * fbm(p + 2.4 * r), 0.0, 1.0);
  return vec3(v, v + 0.9 * (length(r) - 0.15), abs(q.x - q.y));
}`;
// The crests glow with the accent.
const BACKGROUND = `uniform vec3 base, accent, ink;
uniform vec2 corner; // canvas pixels per CSS pixel, calm
uniform vec4 view, field; // view: size, pointer; field: time, scale, intensity, pull
void main() {
  vec2 uv = (gl_FragCoord.xy - 0.5 * view.xy) / min(view.x, view.y), d = uv - view.zw;
  float near = field.w * exp(-dot(d, d) * 5.0), t = field.x * 0.04;
  vec2 p = (uv - d * near * 0.5) * 0.85 / field.y;
  vec3 here = smoke(p, t);
  float v = here.x, lift = here.y;
  float light = smoothstep(0.35, 0.7, dot(base, vec3(0.2126, 0.7152, 0.0722)));
  vec3 shade = mix(base * 0.7, mix(base, ink, 0.035), light);
  vec3 color = mix(shade, mix(base, accent, mix(0.12, 0.08, light)), smoothstep(0.2, 0.8, v));
  float halo = pow(smoothstep(0.3, 1.0, lift), 2.0), core = pow(smoothstep(0.7, 1.05, lift), 2.0);
  float glow = (halo + core) * 0.75 * mix(1.0, 0.7, light) + near * 0.3;
  vec2 logo = vec2(gl_FragCoord.x, view.y - gl_FragCoord.y) / corner.x - vec2(125.0, 37.0);
  glow *= 1.0 - corner.y * (1.0 - smoothstep(90.0, 340.0, length(logo * vec2(0.8, 1.6))));
  color = mix(color, accent, clamp(glow * field.z, 0.0, 1.0));
  float sheen = exp(-here.z * 18.0) * smoothstep(0.3, 0.8, v) * mix(0.1, 0.05, light);
  color = mix(color, ink, core * core * mix(0.4, 0.0, light) * field.z + sheen);
  color = mix(color, shade, smoothstep(0.35, 1.25, length(uv)) * 0.5);
  gl_FragColor = vec4(color + hash(gl_FragCoord.xy + fract(field.x) * 61.0).x / 170.0, 1.0);
}`;
const WORD = `uniform sampler2D letters;
uniform vec3 deep, middle, bright, view; // view: size, time
void main() {
  vec3 here = smoke(gl_FragCoord.xy / view.y * 0.7 - vec2(0.22, 0.08) * view.z, view.z * 0.12); // drifts to the right
  vec3 color = mix(deep, middle, smoothstep(0.2, 0.6, here.x));
  color = mix(color, bright, smoothstep(0.5, 1.0, here.y));
  gl_FragColor = vec4(color, 1.0) * texture2D(letters, gl_FragCoord.xy / view.xy).a;
}`;

const word = document.querySelector(".hero h1 b"), pen = document.createElement("canvas").getContext("2d");
const motion = matchMedia("(prefers-reduced-motion: reduce)"), root = document.documentElement;
const resting = () => motion.matches || "paused" in root.dataset; // less motion asked for, here or in the system settings
const pointer = { over: false, pull: 0, x: 0, y: 0 };
let frame = 0, last = 0, time = 80, onScreen = true, uncut = true;

const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);

// One canvas running one shader. `at` is where the shader's inputs go, or null while it can't draw.
function surface(canvas, main) {
  const gl = canvas.getContext("webgl", { antialias: false, depth: false });
  if (!gl) return null;
  const made = { canvas, gl, at: build(gl, main) };
  canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); made.at = null; wake(); });
  canvas.addEventListener("webglcontextrestored", () => { made.at = build(gl, main); uncut = true; wake(); });
  return made;
}

function build(gl, main) {
  const program = gl.createProgram();
  for (const [kind, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, SMOKE + main]]) {
    const shader = gl.createShader(kind);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
  }
  gl.bindAttribLocation(program, 0, "position");
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    console.error("Smoke shader failed:", gl.getProgramInfoLog(program));
    return null;
  }
  gl.useProgram(program);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0);
  gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  gl.bindTexture(gl.TEXTURE_2D, gl.createTexture()); // only the word uses it, for its letters
  for (const edge of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T]) gl.texParameteri(gl.TEXTURE_2D, edge, gl.CLAMP_TO_EDGE);
  gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
  gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, true);
  const inputs = Array.from({ length: gl.getProgramParameter(program, gl.ACTIVE_UNIFORMS) }, (_, i) => gl.getActiveUniform(program, i).name);
  return Object.fromEntries(inputs.map((name) => [name, gl.getUniformLocation(program, name)]));
}

// Cuts the letters out of the page's own font. The canvas starts on a whole screen pixel, so they stay sharp.
function cut({ gl, canvas }) {
  const ratio = devicePixelRatio || 1, box = word.getBoundingClientRect(), css = getComputedStyle(word);
  const [left, top] = [box.left, box.top].map((edge) => Math.floor((edge - EDGE) * ratio) / ratio);
  const [w, h] = [box.right - left, box.bottom - top].map((side) => Math.ceil((side + EDGE) * ratio));
  for (const it of [canvas, pen.canvas]) Object.assign(it, { width: w, height: h });
  Object.assign(canvas.style, { left: `${left - box.left}px`, top: `${top - box.top}px`, width: `${w / ratio}px`, height: `${h / ratio}px` });
  pen.scale(ratio, ratio);
  pen.font = `${css.fontWeight} ${css.fontSize} ${css.fontFamily}`;
  const line = document.createRange();
  line.selectNodeContents(word.firstChild); // right where the browser puts its own letters
  const text = line.getBoundingClientRect(), up = pen.measureText(word.textContent).fontBoundingBoxAscent;
  pen.fillText(word.textContent, text.left - left, text.top - top + up);
  gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, pen.canvas);
}

function drawWord({ gl, canvas, at }, theme) {
  gl.viewport(0, 0, canvas.width, canvas.height);
  ["deep", "middle", "bright"].forEach((name, i) => gl.uniform3fv(at[name], rgb(theme.word[i])));
  gl.uniform3f(at.view, canvas.width, canvas.height, time);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
}

function drawBackground({ gl, canvas, at }, theme) {
  const ratio = Math.min(devicePixelRatio || 1, MAX_DPR);
  const fit = ratio * Math.min(1, Math.sqrt(MAX_PIXELS / Math.max(1, innerWidth * innerHeight * ratio ** 2)));
  const [w, h] = [innerWidth, innerHeight].map((side) => Math.max(1, Math.floor(side * fit)));
  if (canvas.width !== w || canvas.height !== h) Object.assign(canvas, { width: w, height: h });
  gl.viewport(0, 0, w, h);
  for (const name of ["base", "accent", "ink"]) gl.uniform3fv(at[name], rgb(theme[name]));
  gl.uniform2f(at.corner, w / innerWidth, theme.calm);
  gl.uniform4f(at.view, w, h, pointer.x, pointer.y);
  gl.uniform4f(at.field, time, SETTINGS.scale, SETTINGS.intensity, pointer.pull);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
}

function draw(step) {
  const goal = pointer.over && !resting() ? 1 : 0, theme = THEMES[root.dataset.theme] ?? THEMES.light;
  pointer.pull += (goal - pointer.pull) * (1 - Math.exp(-step * PULL_EASE));
  time += step * SETTINGS.speed;
  if (back.at) drawBackground(back, theme);
  word.classList.toggle("smoky", !!front?.at); // the plain green word is still there if this can't draw
  if (!front?.at) return;
  if (uncut) cut(front);
  uncut = false;
  drawWord(front, theme);
}

function tick(now) {
  frame = 0;
  const running = onScreen && !resting() && !document.hidden;
  draw(running && last ? Math.min((now - last) / 1000, MAX_STEP) : 0);
  last = running ? now : 0;
  if (running) wake();
}
function wake() { frame ||= requestAnimationFrame(tick); }

const back = surface(document.getElementById("bg"), BACKGROUND);
const front = back && surface(word.appendChild(Object.assign(document.createElement("canvas"), { ariaHidden: "true" })), WORD);
if (back) { // without WebGL the page simply stays white
  document.getElementById("motion").hidden = false; // now there is something to pause
  const recut = () => { uncut = true; wake(); };
  addEventListener("resize", recut);
  new ResizeObserver(recut).observe(word);
  new MutationObserver(wake).observe(root, { attributeFilter: ["data-theme", "data-paused"] });
  new IntersectionObserver((seen) => { onScreen = seen.at(-1).isIntersecting; wake(); }).observe(document.querySelector(".hero"));
  motion.addEventListener("change", wake);
  document.addEventListener("visibilitychange", wake);
  addEventListener("pointermove", (e) => {
    const side = Math.max(1, Math.min(innerWidth, innerHeight));
    Object.assign(pointer, { over: true, x: (e.clientX - innerWidth / 2) / side, y: (innerHeight / 2 - e.clientY) / side });
  });
  root.addEventListener("pointerleave", () => { pointer.over = false; });
  wake();
}
