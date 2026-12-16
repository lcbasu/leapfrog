// Leapfrog film. Every frame is a pure function of t (seconds): window.seek(t) sets the whole stage.
// Product footage is the recorded fake-provider run (capture/, see prep.py): the terminal lines appear at their
// recorded times, and the web view frames are real screenshots of `leapfrog serve --replay` on that run.
// Beats are timed from vo/durations.js and vo/words.js: estimated by estimate_vo.py until the real voice exists.
// window.TIMELINE and window.EVENTS (sound cues) drive audio.py and mix.py. Adapted from the Peek film.
(function () {
  const $ = (id) => document.getElementById(id);
  const clamp = (x, a = 0, b = 1) => Math.max(a, Math.min(b, x));
  const ease = (x) => { x = clamp(x); return x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2; };
  const out = (x) => 1 - Math.pow(1 - clamp(x), 3);
  const seg = (u, a, b) => ease((u - a) / (b - a));
  const segO = (u, a, b) => out((u - a) / (b - a));
  const lerp = (a, b, p) => a + (b - a) * p;
  const css = (el, o) => { for (const k in o) el.style[k] = o[k]; };
  const show = (el, p, dy = 18) => css(el, { opacity: p, transform: `translateY(${(1 - p) * dy}px)` });
  const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;");

  // ---------- timeline ----------
  const W = window.WORDS, D = window.DUR, DATA = window.DATA;
  const ORDER = ["hook", "codemod", "brand", "swarm", "verify", "result", "real", "rules", "close"];
  const GAP = 0.7, LEAD = 0.35;
  const TAIL = { hook: 0.8, codemod: 1.4, brand: 0.6, swarm: 1.6, verify: 1.0, result: 1.6, real: 1.4, rules: 1.0, close: 3.6 };
  const T = {}; let acc = 0.3;
  for (const id of ORDER) { const len = D[id] + GAP + (TAIL[id] || 0); T[id] = { start: acc, voice: acc + LEAD, len }; acc += len; }
  const TOTAL = +acc.toFixed(3);
  const EVENTS = [];
  const ev = (t, type, o = {}) => EVENTS.push({ t: +t.toFixed(3), type, ...o });
  const w = (id, k, end = false) => { const ws = W[id]; const x = ws[k < 0 ? ws.length + k : k]; return T[id].voice + (end ? x[2] : x[1]); };
  const wf = (id, word) => { const k = W[id].findIndex((x) => x[0].toLowerCase().startsWith(word)); return w(id, Math.max(0, k)); };

  window.TIMELINE = { order: ORDER, beats: ORDER, T, total: TOTAL, duck: [] };
  window.EVENTS = EVENTS; window.DIEGETIC = [];

  const FADE = 0.55, WIN = {};
  ORDER.forEach((id, i) => { WIN["s-" + id] = [i ? T[id].start : -1, i < ORDER.length - 1 ? T[ORDER[i + 1]].start + FADE + 0.05 : TOTAL + 2]; });
  for (const id in WIN) if (id !== "s-hook") ev(WIN[id][0] - 0.05, "whoosh", { v: 0.4 });

  // 1 · hook: the ticket's sprint label keeps moving
  const HK = { a: T.hook.start + 0.8, b: wf("hook", "pydantic") };
  function hook(t) {
    const u = t - T.hook.start;
    show($("tk"), segO(u, 0, 0.6), 24);
    const n = Math.floor(14 + 17 * seg(t, HK.a, HK.b + 1.2));
    $("tk-sp").textContent = "Sprint " + n;
    $("tk-mv").textContent = n > 14 ? `moved ${n - 14}×` : "";
  }
  for (let k = 1; k <= 17; k++) ev(lerp(HK.a, HK.b + 1.2, 0.5 - 0.5 * Math.cos(Math.PI * k / 17)), "tick");

  // 2 · codemod: the recorded terminal, lines at their recorded times (scaled into the beat)
  const cut = DATA.lines.findIndex((l) => /^codemod:/.test(l.s));
  const L = DATA.lines.slice(0, cut + 1).filter((l) => l.t !== null);
  const CM = { a: T.codemod.start + 0.5, b: w("codemod", -3) };
  const lineAt = (l) => lerp(CM.a, CM.b, l.t / 5.2);
  const paint = (s) => {
    if (/^ok\b|: 10\/10/.test(s)) return `<span class="ok">${esc(s)}</span>`;
    if (/^fail|: 0\/10/.test(s)) return `<span class="bad">${esc(s)}</span>`;
    if (s.startsWith("==")) return `<span class="dim">${esc(s)}</span>`;
    return esc(s);
  };
  const stamp = (l) => `<span class="dim">[${l.t.toFixed(1).padStart(5)}s]</span> ${paint(l.s)}`;
  L.forEach((l) => ev(lineAt(l), /0\/10/.test(l.s) ? "thud" : "tick"));
  function codemod(t) {
    const u = t - T.codemod.start;
    show($("tm"), segO(u, 0, 0.6), 24);
    const rows = [`<span class="cmd">$ leapfrog run tests/fixtures/tinyshop</span>`];
    for (const l of L) if (t >= lineAt(l)) rows.push(stamp(l));
    $("tm-pre").innerHTML = rows.join("\n");
    show($("tm-pill"), seg(u, 0.8, 1.3), 10);
  }

  // 3 · brand
  ev(T.brand.start + 0.15, "chime");
  function brand(t) {
    const u = t - T.brand.start;
    const m = segO(u, 0.1, 0.9); css($("br-wm"), { opacity: m, transform: `translateY(${(1 - m) * 30}px)` });
    show($("br-tag"), seg(t, wf("brand", "it") - 0.2, wf("brand", "it") + 0.4), 16);
    $("br-hl").style.setProperty("--hl-w", `${100 * seg(t, wf("brand", "where"), wf("brand", "where") + 0.8)}%`);
  }

  // 4 · swarm: the real web view frames, replay time mapped onto the beat
  const vp = $("sw-vp");
  vp.innerHTML = DATA.web.map((s) => `<img data-k="${s.k}" src="capture/web/${s.k}.png">`).join("");
  const IM = [...vp.children];
  const SW = { a: T.swarm.start + 0.6, b: T.swarm.start + T.swarm.len - 1.0 };
  ev(SW.a + 0.2, "pop", { v: 0.4 });
  function swarm(t) {
    const u = t - T.swarm.start;
    show($("sw-txt"), seg(u, 0.1, 0.7), 18);
    $("sw-hl").style.setProperty("--hl-w", `${100 * seg(t, wf("swarm", "open-weight"), wf("swarm", "open-weight") + 0.7)}%`);
    css($("sw-br"), { opacity: segO(u, 0.2, 0.8), transform: `translateY(${(1 - segO(u, 0.2, 0.8)) * 30}px)` });
    const rt = lerp(3.6, 7.0, seg(t, SW.a, SW.b));
    let k = 0; DATA.web.forEach((s, i) => { if (s.t <= rt) k = i; });
    IM.forEach((im, i) => (im.style.opacity = i === k ? 1 : 0));
    show($("sw-pill"), seg(u, 1.0, 1.5), 10);
  }

  // 5 · verify: four gates light in turn
  const GT = [0.25, 0.42, 0.6, 0.78].map((p) => T.verify.voice + p * D.verify);
  GT.forEach((x, i) => ev(x, "check", { k: i }));
  function verify(t) {
    $("vf-hl").style.setProperty("--hl-w", `${100 * seg(t, wf("verify", "tests"), wf("verify", "tests") + 0.6)}%`);
    [...$("vf-g").children].forEach((li, i) => { li.classList.toggle("on", t >= GT[i]); show(li, seg(t - T.verify.start, 0.15 + i * 0.12, 0.6 + i * 0.12), 20); });
  }

  // 6 · result: 0/10 to 10/10, then the real patch
  const RS = { up: wf("result", "ten"), patch: wf("result", "patch") };
  $("rs-diff").innerHTML = DATA.patch.map((l) => `<span class="${l[0] === "+" ? "a" : "d"}">${esc(l.length > 58 ? l.slice(0, 57) + "…" : l)}</span>`).join("");
  ev(RS.up, "pop", { v: 0.6 }); ev(RS.patch, "chime");
  function result(t) {
    const u = t - T.result.start;
    const n = Math.round(10 * seg(t, RS.up - 0.6, RS.up + 0.4));
    $("rs-a").textContent = n; $("rs-a").style.color = n === 10 ? "var(--good)" : "";
    $("rs-cap").textContent = n === 10 ? "after Leapfrog · 2 rounds · 3 of 3 files kept" : "codemod alone";
    show($("rs-pill"), seg(u, 0.4, 0.9), 10);
    show($("rs-diff"), seg(t, RS.up, RS.up + 0.6), 24);
    show($("rs-patch"), seg(t, RS.patch - 0.1, RS.patch + 0.4), 10);
  }

  // 7 · real run: results/20261216T101409Z/bench.json (GLM-5.3 on Fireworks, 16 Dec 2026)
  const REAL = [["pydantic-sqlalchemy", 4, "0.0%", "100.0%", "0.4", "$0.02", true], ["fastapi-utils", 62, "88.7%", "100.0%", "0.4", "$0.03", true], ["geojson-pydantic", 127, "0.0%", "100.0%", "1.1", "$0.08", true], ["pydantic-cli", 33, "0.0%", "81.8%", "2.3", "$0.25", false], ["openapi-schema-pydantic", 20, "0.0%", "75.0%", "2.2", "$0.20", false]];
  const rr = $("rr");
  for (const [repo, n, cm, lf, min, usd, green] of REAL) rr.insertAdjacentHTML("beforeend",
    `<tr><td class="r">${repo}</td><td>${n}</td><td>${cm}</td><td style="color:${green ? "var(--good)" : "var(--ink)"};font-weight:700">${lf}${green ? "" : " · patch withheld"}</td><td>${min}</td><td>${usd}</td></tr>`);
  const RR = [...rr.querySelectorAll("tr")].slice(1);
  function real(t) {
    const u = t - T.real.start;
    RR.forEach((tr, i) => show(tr, seg(u, 0.4 + i * 0.18, 0.8 + i * 0.18), 14));
    show($("rr-pill"), seg(u, 0.6, 1.1), 10);
  }

  // 8 · rules
  const RU = [T.rules.voice, wf("rules", "hard")];
  RU.forEach((x, i) => ev(x, "check", { k: i }));
  function rules(t) { RU.forEach((x, i) => show($("ru" + i), seg(t, x - 0.2, x + 0.4), 22)); }

  // 9 · close
  ev(T.close.start + 0.15, "chime"); ev(wf("close", "finishes"), "final");
  function close(t) {
    const u = t - T.close.start;
    const m = segO(u, 0.1, 0.9); css($("cl-wm"), { opacity: m, transform: `translateY(${(1 - m) * 30}px)` });
    show($("cl-line"), seg(t, T.close.voice + 0.6, T.close.voice + 1.2), 16);
    $("cl-hl").style.setProperty("--hl-w", `${100 * seg(t, wf("close", "finishes"), wf("close", "finishes") + 0.9)}%`);
    show($("cl-small"), seg(t, wf("close", "finishes") + 0.8, wf("close", "finishes") + 1.4), 10);
  }

  const RUN = { "s-hook": hook, "s-codemod": codemod, "s-brand": brand, "s-swarm": swarm, "s-verify": verify, "s-result": result, "s-real": real, "s-rules": rules, "s-close": close };
  window.seek = function (t) {
    for (const id in WIN) {
      const [a, b] = WIN[id], el = $(id);
      const on = t > a - 0.01 && t < b + 0.01;
      el.style.visibility = on ? "visible" : "hidden";
      if (!on) { el.style.opacity = 0; continue; }
      el.style.opacity = id === "s-hook" ? 1 : seg(t, a, a + FADE);
      const u = t - a, s = 1.015 - 0.015 * segO(u, 0, 1.4) + 0.008 * clamp(u / 14);
      css(el, { transformOrigin: "960px 540px", transform: `scale(${s})` });
      RUN[id](t);
    }
  };
  EVENTS.sort((a, b) => a.t - b.t);
  window.READY = Promise.all([document.fonts.ready, ...[...document.images].map((i) => (i.complete ? 1 : new Promise((r) => (i.onload = i.onerror = r))))]).then(() => window.seek(0));
})();
