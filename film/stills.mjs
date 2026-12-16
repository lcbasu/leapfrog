// Render chosen moments to PNG: node stills.mjs 3.2 10 25.5   (or "beats" for the middle of every beat)
import { chromium } from "playwright";
import path from "node:path";
const dir = path.dirname(new URL(import.meta.url).pathname);
const b = await chromium.launch({ channel: "chrome", headless: true });
const p = await b.newPage({ viewport: { width: 1920, height: 1080 } });
const errs = []; p.on("pageerror", (e) => errs.push(e.message)); p.on("console", (m) => m.type() !== "log" && errs.push(m.text()));
await p.goto("file://" + path.join(dir, "film.html")); await p.evaluate(() => window.READY); await p.waitForTimeout(300);
let ts = process.argv.slice(2).map(Number);
const tl = await p.evaluate(() => window.TIMELINE);
if (process.argv[2] === "beats") ts = tl.beats.map((id) => +(tl.T[id].start + tl.T[id].len * 0.75).toFixed(2));
for (const t of ts) { await p.evaluate((t) => new Promise((r) => { window.seek(t); requestAnimationFrame(() => requestAnimationFrame(r)); }), t); await p.screenshot({ path: path.join(dir, "stills", `t${t.toFixed(2).padStart(6, "0")}.png`) }); }
console.log("total", tl.total.toFixed(2), "beats", tl.beats.map((id) => `${id}@${tl.T[id].start.toFixed(1)}`).join(" "));
if (errs.length) console.log("ERRORS", errs);
await b.close();
