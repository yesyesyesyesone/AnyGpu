// Flowing smoke background: a plain-JS port of the ShaderArt React component.
const SETTINGS = { speed: 1, scale: 1, intensity: 0.85 };
// calm: how much of the glow is held back behind the logo, 0 to 1.
const THEMES = {
  light: { base: "#FFFFFF", accent: "#5FA000", ink: "#0B0B0B", calm: 0 },
  dark: { base: "#0B0B0B", accent: "#76B900", ink: "#FFFFFF", calm: 0.8 },
};
const MAX_DPR = 2, MAX_PIXELS = 2_000_000, MAX_STEP = 0.1, PULL_EASE = 3;

const VERTEX = `attribute vec2 position;
void main() { gl_Position = vec4(position, 0.0, 1.0); }`;
// Gradient noise (fbm) warped through itself twice; the crests glow with the accent.
const FRAGMENT = `precision highp float;
uniform vec3 base, accent, ink;
uniform vec2 corner; // canvas pixels per CSS pixel, calm
uniform vec4 view, field; // view: size, pointer; field: time, scale, intensity, pull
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
void main() {
  vec2 uv = (gl_FragCoord.xy - 0.5 * view.xy) / min(view.x, view.y), d = uv - view.zw;
  float near = field.w * exp(-dot(d, d) * 5.0), t = field.x * 0.04;
  vec2 p = (uv - d * near * 0.5) * 0.85 / field.y;
  vec2 q = vec2(fbm(p + vec2(0.0, t)), fbm(p + vec2(5.2, 1.3) - t));
  vec2 r = vec2(fbm(p + 3.0 * q + vec2(1.7, 9.2) + 0.6 * t), fbm(p + 3.0 * q + vec2(8.3, 2.8) - 0.5 * t));
  float v = clamp(0.5 + 1.8 * fbm(p + 2.4 * r), 0.0, 1.0), lift = v + 0.9 * (length(r) - 0.15);
  float light = smoothstep(0.35, 0.7, dot(base, vec3(0.2126, 0.7152, 0.0722)));
  vec3 shade = mix(base * 0.7, mix(base, ink, 0.035), light);
  vec3 color = mix(shade, mix(base, accent, mix(0.12, 0.08, light)), smoothstep(0.2, 0.8, v));
  float halo = pow(smoothstep(0.3, 1.0, lift), 2.0), core = pow(smoothstep(0.7, 1.05, lift), 2.0);
  float glow = (halo + core) * 0.75 * mix(1.0, 0.7, light) + near * 0.3;
  vec2 logo = vec2(gl_FragCoord.x, view.y - gl_FragCoord.y) / corner.x - vec2(125.0, 37.0);
  glow *= 1.0 - corner.y * (1.0 - smoothstep(90.0, 340.0, length(logo * vec2(0.8, 1.6))));
  color = mix(color, accent, clamp(glow * field.z, 0.0, 1.0));
  float sheen = exp(-abs(q.x - q.y) * 18.0) * smoothstep(0.3, 0.8, v) * mix(0.1, 0.05, light);
  color = mix(color, ink, core * core * mix(0.4, 0.0, light) * field.z + sheen);
  color = mix(color, shade, smoothstep(0.35, 1.25, length(uv)) * 0.5);
  gl_FragColor = vec4(color + hash(gl_FragCoord.xy + fract(field.x) * 61.0).x / 170.0, 1.0);
}`;

const canvas = document.getElementById("bg");
const gl = canvas.getContext("webgl", { antialias: false, depth: false });
const motion = matchMedia("(prefers-reduced-motion: reduce)"), root = document.documentElement;
const resting = () => motion.matches || "paused" in root.dataset; // less motion asked for, here or in the system settings
const pointer = { over: false, pull: 0, x: 0, y: 0 };
let at = null, frame = 0, last = 0, time = 80, onScreen = true;

const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);

function build() {
  const program = gl.createProgram();
  for (const [kind, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]]) {
    const shader = gl.createShader(kind);
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
  }
  gl.bindAttribLocation(program, 0, "position");
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    console.error("Background shader failed:", gl.getProgramInfoLog(program));
    return null;
  }
  gl.useProgram(program);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
  gl.enableVertexAttribArray(0);
  gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
  const names = ["base", "accent", "ink", "view", "field", "corner"];
  return Object.fromEntries(names.map((name) => [name, gl.getUniformLocation(program, name)]));
}

function draw(step) {
  const goal = pointer.over && !resting() ? 1 : 0;
  pointer.pull += (goal - pointer.pull) * (1 - Math.exp(-step * PULL_EASE));
  time += step * SETTINGS.speed;
  const ratio = Math.min(devicePixelRatio || 1, MAX_DPR);
  const fit = ratio * Math.min(1, Math.sqrt(MAX_PIXELS / Math.max(1, innerWidth * innerHeight * ratio ** 2)));
  const [w, h] = [innerWidth, innerHeight].map((side) => Math.max(1, Math.floor(side * fit)));
  if (canvas.width !== w || canvas.height !== h) Object.assign(canvas, { width: w, height: h });
  gl.viewport(0, 0, w, h);
  const theme = THEMES[root.dataset.theme] ?? THEMES.light;
  for (const name of ["base", "accent", "ink"]) gl.uniform3fv(at[name], rgb(theme[name]));
  gl.uniform2f(at.corner, w / innerWidth, theme.calm);
  gl.uniform4f(at.view, w, h, pointer.x, pointer.y);
  gl.uniform4f(at.field, time, SETTINGS.scale, SETTINGS.intensity, pointer.pull);
  gl.drawArrays(gl.TRIANGLES, 0, 3);
}

function tick(now) {
  frame = 0;
  if (!at) return;
  const running = onScreen && !resting() && !document.hidden;
  draw(running && last ? Math.min((now - last) / 1000, MAX_STEP) : 0);
  last = running ? now : 0;
  if (running) wake();
}
function wake() { frame ||= requestAnimationFrame(tick); }

if (gl) { // without WebGL the page simply stays white
  at = build();
  document.getElementById("motion").hidden = false; // now there is something to pause
  addEventListener("resize", wake);
  new MutationObserver(wake).observe(root, { attributeFilter: ["data-theme", "data-paused"] });
  new IntersectionObserver((seen) => { onScreen = seen.at(-1).isIntersecting; wake(); }).observe(document.querySelector(".hero"));
  motion.addEventListener("change", wake);
  document.addEventListener("visibilitychange", wake);
  addEventListener("pointermove", (e) => {
    const side = Math.max(1, Math.min(innerWidth, innerHeight));
    Object.assign(pointer, { over: true, x: (e.clientX - innerWidth / 2) / side, y: (innerHeight / 2 - e.clientY) / side });
  });
  root.addEventListener("pointerleave", () => { pointer.over = false; });
  canvas.addEventListener("webglcontextlost", (e) => { e.preventDefault(); at = null; });
  canvas.addEventListener("webglcontextrestored", () => { at = build(); wake(); });
  wake();
}
