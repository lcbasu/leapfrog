// Screenshots of the real web view replaying the recorded fake run (capture/events.jsonl).
//   node capture/capture-web.mjs   (from film/; starts `leapfrog serve --replay` itself)
import { chromium } from "playwright";
import { spawn } from "node:child_process";
import path from "node:path";
const dir = path.dirname(new URL(import.meta.url).pathname);
const repo = path.resolve(dir, "..", "..");
const PORT = 8799;
const srv = spawn("uv", ["run", "python", "-u", "-m", "leapfrog.cli", "serve", "--replay", "film/capture/events.jsonl", "--port", String(PORT)], { cwd: repo, stdio: ["ignore", "pipe", "inherit"] });
await new Promise((r) => srv.stdout.on("data", (d) => String(d).includes("live at") && r()));
const b = await chromium.launch({ channel: "chrome", headless: true });
const p = await b.newPage({ viewport: { width: 1600, height: 1000 }, deviceScaleFactor: 2 });
const t0 = Date.now();
await p.goto(`http://127.0.0.1:${PORT}/`);
for (let i = 0; i < 20; i++) {
  await p.screenshot({ path: path.join(dir, "web", `w${String(i).padStart(2, "0")}.png`) });
  console.log(i, ((Date.now() - t0) / 1000).toFixed(2));
  await p.waitForTimeout(450);
}
await b.close(); srv.kill();
