// Parallel, resumable render: node render4k.mjs [workers] [scale]
//   scale 2 (default): 3840x2160 at 60 fps -> out/video-4k.mp4 (chunks in out/chunks)
//   scale 1:           1920x1080 at 30 fps -> out/video-1080p.mp4 (chunks in out/chunks-1080p), the preview
// Frames are rendered in chunks; finished chunks are skipped on rerun. A stuck frame relaunches that worker's browser
// and redoes only its chunk. Adapted from the Kavach film.
import { chromium } from "playwright";
import { spawn, execFileSync } from "node:child_process";
import { existsSync, mkdirSync, renameSync, writeFileSync, rmSync } from "node:fs";
import path from "node:path";

const dir = path.dirname(new URL(import.meta.url).pathname);
const WORKERS = +(process.argv[2] || 5), SCALE = +(process.argv[3] || 2), FPS = SCALE === 1 ? 30 : 60, CHUNK = FPS * 5;
const TAG = SCALE === 1 ? "1080p" : "4k";
const cdir = path.join(dir, "out", SCALE === 1 ? "chunks-1080p" : "chunks"); mkdirSync(cdir, { recursive: true });

async function openPage() {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: SCALE });
  await page.goto("file://" + path.join(dir, "film.html"));
  await page.evaluate(() => window.READY);
  await page.waitForTimeout(300);
  const cdp = await page.context().newCDPSession(page);
  return { browser, page, cdp };
}

const probe = await openPage();
const total = await probe.page.evaluate(() => window.TIMELINE.total);
await probe.browser.close();
const frames = Math.ceil(total * FPS), nChunks = Math.ceil(frames / CHUNK);
const queue = [...Array(nChunks).keys()].filter((c) => !existsSync(path.join(cdir, `c${String(c).padStart(3, "0")}.mp4`)));
console.log(`frames ${frames}, chunks ${nChunks}, to do ${queue.length}, workers ${WORKERS}`);
const t0 = Date.now(); let done = nChunks - queue.length;

async function renderChunk(ctx, c) {
  const name = path.join(cdir, `c${String(c).padStart(3, "0")}.mp4`), tmp = name + ".part.mp4";
  const ff = spawn("ffmpeg", ["-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", String(FPS), "-c:v", "png", "-i", "-",
    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-preset", "medium", "-profile:v", "high", "-level", "5.2", "-r", String(FPS), tmp], { stdio: ["pipe", "inherit", "inherit"] });
  const closed = new Promise((r) => ff.on("close", r));
  try {
    for (let i = c * CHUNK; i < Math.min(frames, (c + 1) * CHUNK); i++) {
      // paint first, then grab the compositor surface directly (Playwright's screenshot can wait forever for a frame)
      let buf;
      for (let k = 1; ; k++) {
        try {
          const timeout = (ms, what) => new Promise((_, j) => setTimeout(() => j(new Error(`${what} timeout at frame ${i}`)), ms));
          await Promise.race([ctx.page.evaluate((t) => new Promise((r) => { window.seek(t); requestAnimationFrame(() => requestAnimationFrame(r)); }), i / FPS), timeout(20000, "seek")]);
          const shot = await Promise.race([ctx.cdp.send("Page.captureScreenshot", { format: "png", fromSurface: true, optimizeForSpeed: true, clip: { x: 0, y: 0, width: 1920, height: 1080, scale: SCALE } }), timeout(20000, "capture")]);
          buf = Buffer.from(shot.data, "base64"); break;
        } catch (e) {
          console.log(`frame ${i} retry ${k}: ${e.message}`);
          if (k >= 5) throw e;
          try { await ctx.browser.close(); } catch {}
          Object.assign(ctx, await openPage());       // fresh browser, same frame, chunk keeps going
        }
      }
      if (!ff.stdin.write(buf)) await new Promise((r) => ff.stdin.once("drain", r));
    }
    ff.stdin.end(); const code = await closed;
    if (code !== 0) throw new Error("ffmpeg exit " + code);
    renameSync(tmp, name);
  } catch (e) { try { ff.kill("SIGKILL"); } catch {} rmSync(tmp, { force: true }); throw e; }
}

async function worker(w) {
  let ctx = await openPage();
  while (queue.length) {
    const c = queue.shift();
    for (let attempt = 1; ; attempt++) {
      try { await renderChunk(ctx, c); break; }
      catch (e) {
        console.log(`worker ${w} chunk ${c} attempt ${attempt} failed: ${e.message.split("\n")[0]}`);
        try { await ctx.browser.close(); } catch {}
        if (attempt >= 4) throw e;
        ctx = await openPage();
      }
    }
    done++; const el = (Date.now() - t0) / 1000;
    console.log(`chunk ${c} done (${done}/${nChunks}) ${el.toFixed(0)}s`);
  }
  await ctx.browser.close();
}
await Promise.all([...Array(WORKERS).keys()].map(worker));

const list = path.join(cdir, "list.txt");
writeFileSync(list, [...Array(nChunks).keys()].map((c) => `file 'c${String(c).padStart(3, "0")}.mp4'`).join("\n") + "\n");
execFileSync("ffmpeg", ["-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", list, "-c", "copy", "-movflags", "+faststart", path.join(dir, "out", `video-${TAG}.mp4`)], { stdio: "inherit" });
console.log("video done", path.join(dir, "out", `video-${TAG}.mp4`), ((Date.now() - t0) / 60000).toFixed(1), "min");
