#!/usr/bin/env node
/* Builds archive/test/points/ from real point files committed to WxMan33/forecast-ops (feeds/points), trimmed so the
   fixtures stay small: the CVG site only, at most 5 ensemble members. Values, times, cycles and provenance are the real
   runs' own. Usage: node archive/test/make-points-fixtures.js <forecast-ops checkout with history> */
"use strict";
const cp = require("child_process"), fs = require("fs"), path = require("path"), zlib = require("zlib");
const repo = process.argv[2]; if (!repo) throw new Error("usage: make-points-fixtures.js <forecast-ops checkout>");
/* commits that published each run (git log -- feeds/points on forecast-ops main, Dec 27-29 2026) */
const RUNS = {
  nbm: { "2026-12-28T12": "7501f24", "2026-12-29T00": "6b7a8e4", "2026-12-29T12": "8ec6476" },
  gfs: { "2026-12-28T00": "6d57d30", "2026-12-28T12": "8029010", "2026-12-29T00": "4859c5c", "2026-12-29T12": "17682f5" },
  gefs: { "2026-12-28T00": "6d57d30", "2026-12-28T12": "8029010", "2026-12-29T00": "4859c5c", "2026-12-29T12": "17682f5" },
  ifs: { "2026-12-28T12": "ab69d91", "2026-12-29T00": "d0d3c28" },
  ens: { "2026-12-28T12": "ab69d91", "2026-12-29T00": "d0d3c28" },
  aifs: { "2026-12-28T12": "ab69d91", "2026-12-29T00": "d0d3c28" },
};
const git = (...a) => cp.execFileSync("git", ["-C", repo, ...a], { encoding: "utf8", maxBuffer: 1 << 28 });
const out = path.join(__dirname, "points"), manifest = {};
fs.mkdirSync(out, { recursive: true });
for (const [m, runs] of Object.entries(RUNS)) {
  manifest[m] = [];
  for (const [cyc, short] of Object.entries(runs)) {
    const sha = git("rev-parse", short).trim(), date = git("show", "-s", "--format=%cI", sha).trim();
    const d = JSON.parse(git("show", `${sha}:feeds/points/${m}-sites.json`));
    if (!d.cycle.startsWith(cyc)) throw new Error(`${m} ${short}: cycle ${d.cycle}, expected ${cyc}`);
    d.points = d.points.filter((p) => p.id === "cvg");
    d.points.forEach((p) => { const keys = Object.keys(p.members); if (keys.length > 5) keys.slice(5).forEach((k) => delete p.members[k]); });
    if (d.memberCount > 5) d.memberCount = 5;
    d.fixtureNote = "trimmed copy of a real run (CVG site only, at most 5 members) for the archive builder's self-test";
    fs.writeFileSync(path.join(out, `${m}-${sha}.json.gz`), zlib.gzipSync(JSON.stringify(d), { level: 9 }));
    manifest[m].push({ sha, date, cycle: d.cycle });
  }
}
fs.writeFileSync(path.join(out, "manifest.json"), JSON.stringify(manifest, null, 1) + "\n");
console.log("wrote", Object.values(manifest).flat().length, "fixtures");
