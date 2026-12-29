/* Self-test of archive/trends-points.js on trimmed copies of real point files (archive/test/points, built by
   make-points-fixtures.js from WxMan33/forecast-ops commits of Dec 27-29 2026). The mock network refuses every host but
   the fixtures', so a pass also proves no Open-Meteo (or any other) request is made. */
"use strict";
const assert = require("assert"), cp = require("child_process"), fs = require("fs"), os = require("os"), path = require("path"), zlib = require("zlib");
global.window = undefined;
const V = path.join(__dirname, "..", "vendor-points"), TA = require(path.join(V, "trend-archive-core.js")), C = require(path.join(V, "ops-core.js"));
const root = fs.mkdtempSync(path.join(os.tmpdir(), "trends-points-")), script = path.join(__dirname, "..", "trends-points.js"), mock = path.join(__dirname, "mock-points.js");
const NET = ["--points", "http://points.test/", "--api", "http://api.test", "--raw", "http://raw.test", "--published", "https://published.test", "--no-nws"];
function run(site, now, env = {}) {
  const log = path.join(root, `log-${path.basename(site)}`); fs.writeFileSync(log, "");
  let out, ok = true;
  try { out = cp.execFileSync("node", ["-r", mock, script, "--site", site, "--now", now, ...NET], { env: { ...process.env, MOCK_NOW: now, MOCK_LOG: log, ...env }, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }); }
  catch (e) { ok = false; out = (e.stdout || "") + (e.stderr || ""); }
  return { ok, out, net: fs.readFileSync(log, "utf8").split("\n").filter(Boolean) };
}
const dir = (s) => path.join(s, "data/trends/CVG");
const idx = (s) => JSON.parse(fs.readFileSync(path.join(dir(s), "index.json"), "utf8"));
const file = (s, f) => JSON.parse(fs.readFileSync(path.join(dir(s), f), "utf8"));
const cyc = (i, id) => i.cycles.find((c) => c.id === id);
let n = 0; const ok = (c, m) => { assert(c, m); n++; };
try {
  /* 1. first build, nothing published: current files plus history */
  const s1 = path.join(root, "s1"), r1 = run(s1, "2026-12-29T19:00:00Z");
  ok(r1.ok, r1.out);
  ok(!r1.net.some((x) => x.startsWith("REFUSED")), `no request outside the point files and their history: ${r1.net.filter((x) => x.startsWith("REFUSED"))}`);
  const i1 = idx(s1);
  ok(i1.source === "direct-points" && i1.version === TA.VERSION && i1.cycles.length === 5 && i1.cycles[0].id === "2026122912", "five 00/12Z cycles, newest 12Z, source direct-points");
  const want = { "2026122912": ["ncep_nbm_conus", "gfs_seamless", "gefs"], "2026122900": ["ncep_nbm_conus", "gfs_seamless", "gefs", "ecmwf_ifs025", "ecmwf_ens", "ecmwf_aifs025_single"],
    "2026122812": ["ncep_nbm_conus", "gfs_seamless", "gefs", "ecmwf_ifs025", "ecmwf_ens", "ecmwf_aifs025_single"], "2026122800": ["gfs_seamless", "gefs"] };
  for (const [id, ids] of Object.entries(want)) ok(ids.every((m) => cyc(i1, id).sources[m].identity === "confirmed-run"), `${id}: ${ids.join(", ")} archived as confirmed runs (${JSON.stringify(cyc(i1, id).sources)})`);
  ok(["ecmwf_ifs025", "ecmwf_ens", "ecmwf_aifs025_single"].every((m) => cyc(i1, "2026122912").sources[m].identity === "pending"), "ECMWF 12Z not published yet: pending, not unavailable");
  ok(cyc(i1, "2026122800").sources.ncep_nbm_conus.identity === "unavailable" && cyc(i1, "2026122800").sources.ncep_nbm_conus.final, "a run missing from the history more than 36 h on is unavailable, final");
  ok(i1.coverage.gfs_seamless === 4 && i1.coverage.ecmwf_ens === 2 && i1.historyStart === "2026-12-28T00:00:00.000Z", `coverage per model and history start (${JSON.stringify(i1.coverage)} ${i1.historyStart})`);
  /* the run file: identity from the GRIB cycle, the commit that published it, rows made by the commercial code path */
  const g = file(s1, cyc(i1, "2026122812").sources.gfs_seamless.file);
  ok(g.identity.type === "confirmed-run" && g.identity.cycle === "2026-12-28T12:00:00.000Z" && g.identity.commit === "802901048016053c0d807ae04672c83faa7f2a90" && g.identity.site === "cvg", "run file: confirmed identity, cycle, publishing commit, site");
  ok(/NOAA/.test(g.identity.attribution || g.identity.source || "") && !/open-meteo/i.test(JSON.stringify(g)), "provenance is NOAA's, no Open-Meteo anywhere");
  /* independent check of one value: GFS 12Z Dec 28, high on Wed Dec 30 (local) = max of its own hourly 2 m temperature in °F */
  const raw = JSON.parse(zlib.gunzipSync(fs.readFileSync(path.join(__dirname, "points", "gfs-802901048016053c0d807ae04672c83faa7f2a90.json.gz"))).toString());
  const t = raw.points[0].members.deterministic.hourly.temperature_2m, s = C.time.toUtc("2026-12-30T00:00", "America/New_York");
  const day = raw.times.map((x, i) => ({ m: Date.parse(x), v: t[i] })).filter((x) => x.m >= s && x.m < s + 86400e3);
  ok(day.length === 24 && Math.abs(g.rows["2026-12-30"].hi - Math.max(...day.map((x) => x.v * 9 / 5 + 32))) < 0.01, `GFS high Dec 30 equals its hourly maximum (${g.rows["2026-12-30"] && g.rows["2026-12-30"].hi})`);
  const e = file(s1, cyc(i1, "2026122900").sources.ecmwf_ens.file);
  ok(e.kind === "ens" && e.identity.members === 5 && Object.keys(e.rows).length > 0, "ensemble archived as a confirmed run with its members");
  /* the panel's own comparison works on this index */
  const files = {}; i1.cycles.forEach((c) => Object.values(c.sources).forEach((x) => { if (x.file) files[x.file] = file(s1, x.file); }));
  const t12 = TA.trend(i1, files, 12), t24 = TA.trend(i1, files, 24);
  ok(t24.perSource.some((p) => p.id === "gfs_seamless") && t12.perSource.length >= 3, `the panel compares runs (12 h: ${t12.perSource.length}, 24 h: ${t24.perSource.length})`);

  /* 2. the next run carries every archived file and fetches no history for them */
  const s2 = path.join(root, "s2"), r2 = run(s2, "2026-12-29T19:30:00Z", { MOCK_PUBLISHED: s1 });
  const i2 = idx(s2);
  ok(r2.ok && /6 new|0 new/.test(r2.out) && /carried/.test(r2.out), r2.out);
  ok(!r2.net.some((x) => x.startsWith("raw ")), `archived runs are carried, not refetched (${r2.net.filter((x) => x.startsWith("raw ")).length} raw fetches)`);
  ok(JSON.stringify(i2.coverage) === JSON.stringify(i1.coverage), "carried archive keeps its coverage");

  /* 3. a legacy (Open-Meteo) published index is never carried */
  const s3p = path.join(root, "legacy"); fs.mkdirSync(dir(s3p), { recursive: true });
  fs.writeFileSync(path.join(dir(s3p), "index.json"), JSON.stringify({ schema: 1, version: TA.VERSION, cycles: [{ id: "2026122912", cycle: "2026-12-29T12:00:00.000Z", sources: { icon_seamless: { identity: "confirmed-run", file: "runs/2026122912/icon_seamless.json", sha256: "x" } } }], snapshots: [] }));
  const s3 = path.join(root, "s3"), r3 = run(s3, "2026-12-29T19:00:00Z", { MOCK_PUBLISHED: s3p });
  ok(r3.ok && /none of its files are carried/.test(r3.out) && !JSON.stringify(idx(s3)).includes("icon_seamless") && /changed$/m.test(r3.out.split("\n").find((l) => /^trends/.test(l))), "an Open-Meteo index is dropped and the archive marked changed");

  /* 4. history that can't be read leaves runs pending, never final */
  const s4 = path.join(root, "s4"), r4 = run(s4, "2026-12-29T19:00:00Z", { MOCK_API_FAIL: "1" });
  const i4 = idx(s4);
  ok(r4.ok && cyc(i4, "2026122812").sources.gfs_seamless.identity === "pending" && !cyc(i4, "2026122712").sources.gfs_seamless.final, "unreadable history: pending, searched again next time");
  ok(cyc(i4, "2026122912").sources.gfs_seamless.identity === "confirmed-run", "the current published file is still archived");

  /* 5. carry-only republishes a point-file archive unchanged, and never an Open-Meteo one */
  const cr = (site, pub) => { try { return cp.execFileSync("node", ["-r", mock, script, "--carry-only", "--site", site, "--published", "https://published.test"], { env: { ...process.env, MOCK_PUBLISHED: pub, MOCK_LOG: path.join(root, "log-c") }, encoding: "utf8" }); } catch (e) { return "ERR " + e.stdout + e.stderr; } };
  const s5 = path.join(root, "s5"), r5 = cr(s5, s1);
  ok(/republished \(\d+ files\)/.test(r5) && idx(s5).cycles.length === 5 && /republished unchanged$/.test(idx(s5).notes.at(-1)), r5);
  const s6 = path.join(root, "s6"), r6 = cr(s6, s3p);
  ok(/nothing republished/.test(r6) && !fs.existsSync(path.join(dir(s6), "index.json")), "carry-only never republishes an Open-Meteo archive");
} finally { fs.rmSync(root, { recursive: true, force: true }); }
console.log(`ok - ${n} point-file trend-archive builder checks passed (trimmed real point files)`);
