"use strict";
// Leapfrog live grid: one tile per file, driven by the run's Server-Sent Events.
(function () {
  var STATES = [
    ["queued", "Queued", "var(--panel)"],
    ["working", "Model writing", "var(--warn-bg)"],
    ["verifying", "Tests running", "var(--info-bg)"],
    ["accepted", "Kept: tests pass", "var(--good-bg)"],
    ["rejected", "Not kept", "var(--bad-bg)"],
    ["skipped", "Skipped", "var(--code)"]
  ];
  var PHASES = { setup: "Building isolated test environments", baseline: "Running the suite on Pydantic v1",
    codemod: "Running the official codemod", swarm: "Swarm: every file at once", done: "Done" };
  var $ = function (id) { return document.getElementById(id); };
  var tiles = {}, startedAt = null, lastAt = 0, finished = false, suite = 0, timer = null, stream = null;

  function pct(passed, total) { return total ? (100 * passed / total).toFixed(1) + "%" : "–"; }
  function text(el, value) { el.textContent = value; }

  function legend() {
    $("legend").innerHTML = "";
    STATES.forEach(function (s) {
      var span = document.createElement("span");
      span.style.setProperty("--sw", s[2]);
      span.textContent = s[1];
      $("legend").appendChild(span);
    });
  }

  function tile(path) {
    if (tiles[path]) return tiles[path];
    var li = document.createElement("li");
    var slash = path.lastIndexOf("/");
    li.className = "tile s-queued";
    li.innerHTML = '<div class="name"></div><div class="dir"></div><div class="why"></div>';
    text(li.querySelector(".name"), path.slice(slash + 1));
    text(li.querySelector(".dir"), slash > 0 ? path.slice(0, slash) : ".");
    $("grid").appendChild(li);
    tiles[path] = li;
    return li;
  }

  function onTile(d) {
    var li = tile(d.path);
    li.className = "tile s-" + d.state;
    var why = d.reason || (d.state === "working" && d.attempt ? "retry " + d.attempt + " · " + (d.model || "") : "");
    text(li.querySelector(".why"), why);
    li.title = d.path + (d.reason ? " · " + d.reason : "");
  }

  function onScore(d) {
    suite = d.total;
    if (d.label === "v1") text($("s-v1"), String(d.passed));
    else if (d.label === "codemod") { text($("s-codemod"), pct(d.passed, d.total)); text($("s-leapfrog"), pct(d.passed, d.total)); }
    else text($("s-leapfrog"), pct(d.passed, d.total));
  }

  function onDone(card) {
    finished = true;
    tick();
    var box = $("result");
    box.hidden = false;
    var minutes = (card.swarm_seconds / 60).toFixed(1);
    box.innerHTML = "<h2></h2><p class='a'></p><p class='b'></p><p class='c'></p>";
    text(box.querySelector("h2"), card.green ? "All " + card.suite + " tests pass. The patch is ready." :
      card.leapfrog_passed + " of " + card.suite + " tests pass. No patch until all do.");
    text(box.querySelector(".a"), "Codemod alone " + pct(card.codemod_passed, card.suite) + " → Leapfrog " +
      pct(card.leapfrog_passed, card.suite) + " in " + card.swarm_seconds.toFixed(1) + " s of swarm time (" + minutes + " min).");
    text(box.querySelector(".b"), card.files_accepted + " of " + card.files_sent + " files kept, " + card.files_escalated +
      " after escalating to " + card.escalate_model + "; " + card.calls + " model calls, $" + card.usd.toFixed(4) + ".");
    text(box.querySelector(".c"), card.patch ? "Patch: " + card.patch : (card.remaining_failures || []).join(", "));
    $("go").disabled = false;
  }

  function onEvent(e) {
    if (startedAt === null || e.at < lastAt) { startedAt = performance.now() - e.at * 1000; }
    lastAt = e.at;
    var d = e.data;
    if (e.kind === "phase") text($("phase"), PHASES[d.name] || d.detail);
    else if (e.kind === "tile") onTile(d);
    else if (e.kind === "score") onScore(d);
    else if (e.kind === "usage") text($("foot"), d.calls + " model calls · " + (d.input_tokens + d.output_tokens).toLocaleString() + " tokens · $" + Number(d.usd).toFixed(4));
    else if (e.kind === "done") onDone(d.scorecard);
    else if (e.kind === "error") { finished = true; notice(d.message); $("go").disabled = false; }
  }

  function tick() {
    if (startedAt === null) return;
    var seconds = finished ? lastAt : (performance.now() - startedAt) / 1000;
    text($("clock"), seconds.toFixed(1));
  }

  function notice(message) {
    var n = $("notice");
    n.hidden = !message;
    text(n, message || "");
  }

  function reset() {
    tiles = {}; startedAt = null; lastAt = 0; finished = false;
    $("grid").innerHTML = ""; $("result").hidden = true; notice("");
    ["s-v1", "s-codemod", "s-leapfrog"].forEach(function (id) { text($(id), "–"); });
    text($("clock"), "0.0");
  }

  function listen() {
    if (stream) stream.close();
    stream = new EventSource("/api/events");
    stream.onmessage = function (m) { onEvent(JSON.parse(m.data)); };
  }

  $("start").addEventListener("submit", function (ev) {
    ev.preventDefault();
    reset();
    $("go").disabled = true;
    fetch("/api/run", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ source: $("source").value }) })
      .then(function (r) { return r.json().then(function (b) { return { ok: r.ok, body: b }; }); })
      .then(function (r) { if (!r.ok) { notice(r.body.error); $("go").disabled = false; } else listen(); })
      .catch(function () { notice("Could not reach the Leapfrog server. Is `leapfrog serve` still running?"); $("go").disabled = false; });
  });

  fetch("/api/state").then(function (r) { return r.json(); }).then(function (s) {
    var where = s.replay ? "replaying " + s.replay : s.provider + " · " + s.model + (s.max_usd ? " · cap $" + s.max_usd : "");
    text($("meta"), where);
    if (s.replay) { $("start").hidden = true; listen(); }
    else if (s.running) listen();
    if (s.provider === "fireworks" && !s.key_present) notice("FIREWORKS_API_KEY is not set: runs will fail. Restart with the key, or use --provider fake.");
  });

  legend();
  timer = setInterval(tick, 100);
})();
