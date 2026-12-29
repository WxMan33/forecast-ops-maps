#!/usr/bin/env node
/* CVG model-trend archive from our own point files (trend-archive-v1 layout, source "direct-points").
   Replaces the Open-Meteo collector (archive/trends.js, paused by owner decision, heads-up#84 8189447422) with the
   point files WxMan33/forecast-ops publishes (feeds/points/<model>-sites.json: NOAA GRIB2, public domain; ECMWF open
   data, CC BY 4.0). Rows are made with the SAME code the commercial Model Blend runs (vendored, vendor-points/VENDOR.json):
   PointSources.assemble -> ModelTrends.capture.

   Run identity:
     confirmed-run  every model, ensembles included: the file's cycle is the GRIB files' own initialisation, which the
                    collector checks (endStep and valid time of every message) before publishing
     snapshot       NWS only (api.weather.gov forecast grid, public domain): timestamped by its own update time
   Where the files come from: the published file at the forecast-ops Pages site, and, for a qualifying cycle it no longer
   holds, the same path at earlier forecast-ops commits (GitHub's public API and raw.githubusercontent.com). Nothing
   else is requested; no Open-Meteo host is ever contacted (--deny-hosts in the self-test proves it).
   Retention: the five most recent 00Z/12Z cycles per model, five NWS snapshots. Archived files are immutable and
   carried forward from the live site with SHA-256 checks. An index without source "direct-points" (the old Open-Meteo
   archive) is never carried: its files are dropped. */
"use strict";
const fs = require("fs"), path = require("path"), crypto = require("crypto");
const V = path.join(__dirname, "vendor-points");
global.window = undefined;
const C = require(path.join(V, "ops-core.js")), D = require(path.join(V, "ops-data.js")), MT = require(path.join(V, "model-trends.js")),
  TA = require(path.join(V, "trend-archive-core.js")), P = require(path.join(V, "ops-point.js")), PS = require(path.join(V, "point-sources.js"));
const arg = (k, d) => { const i = process.argv.indexOf("--" + k); return i > 0 ? process.argv[i + 1] : d; };
const SITE = path.resolve(arg("site", "_site")), PUBLISHED = arg("published", "https://wxman33.github.io/forecast-ops-maps"),
  POINTS = arg("points", "https://wxman33.github.io/forecast-ops/feeds/points/"), REPO = arg("repo", "WxMan33/forecast-ops"),
  API = arg("api", "https://api.github.com"), RAW = arg("raw", "https://raw.githubusercontent.com"),
  NOW = arg("now") ? Date.parse(arg("now")) : Date.now();
const LOC = { id: "CVG", name: "CVG airport, Cincinnati/Northern Kentucky", lat: 39.04456, lon: -84.67229 };
const SOURCE = "direct-points", KEEP = 5, H = 3600e3, TZ = "America/New_York";
/* a cycle not found in the history this long after it is recorded as unavailable and not searched again */
const SEARCH_H = 36, MAX_BACKFILL = 6;
const rel = (p) => `data/trends/${LOC.id}/${p}`;
const sha = (b) => crypto.createHash("sha256").update(b).digest("hex");
const iso = (ms) => new Date(ms).toISOString();

async function http(url, asJSON = true) {
  const headers = { "User-Agent": "forecast-ops trend archive (github.com/WxMan33/forecast-ops-maps)" };
  if (process.env.GITHUB_TOKEN && url.startsWith(API)) headers.Authorization = `Bearer ${process.env.GITHUB_TOKEN}`;
  const r = await fetch(url, { signal: AbortSignal.timeout(60000), headers });
  if (!r.ok) { const e = new Error(`HTTP ${r.status} for ${url}`); e.status = r.status; throw e; }
  return asJSON ? r.json() : Buffer.from(await r.arrayBuffer());
}
function write(p, obj) { const full = path.join(SITE, rel(p)), buf = Buffer.from(JSON.stringify(obj)); fs.mkdirSync(path.dirname(full), { recursive: true }); fs.writeFileSync(full, buf); return { file: p, sha256: sha(buf), bytes: buf.length }; }

/* One point file -> one model's archived rows, through the commercial page's own code path. Returns {snap} or {error}. */
function capture(doc, k, loc = LOC) {
  const s = PS.SOURCES[k], cyc = Date.parse(doc && doc.cycle);
  if (!Number.isFinite(cyc)) return { error: "file has no cycle" };
  const last = Date.parse(String((doc.times || []).at(-1) || "").replace(/Z?$/, "Z"));
  if (!Number.isFinite(last) || last <= cyc) return { error: "file has no forecast times" };
  const ms = []; for (let m = cyc; m <= last; m += H) ms.push(m);
  const times = ms.map((m) => C.time.toLocal(m, TZ));
  const B = D.withAxis({ times, dtimes: [...new Set(times.map((t) => t.slice(0, 10)))], tz: TZ, offset: C.time.offsetMin(cyc, TZ) * 60, models: {}, status: {}, problems: [], failures: {}, commercial: true });
  /* judged fresh as of when the collector published it: an archived run is old by design */
  const now = Math.max(cyc, Date.parse(doc.generatedAt) || cyc);
  const got = PS.assemble(B, { files: PS.SOURCES.map((_, j) => (j === k ? doc : null)), where: loc, params: C.config.blend.params, P, now });
  const md = B.models[s.id];
  if (!md) { const m = got.missing.find((x) => x.id === s.id); return { error: (m && m.why) || "not usable" }; }
  const snap = MT.capture(C, { ...B, models: { [s.id]: md } }, loc, cyc), m = snap.models[s.id];
  if (!m || !Object.keys(m.rows).length) return { error: "no complete local days in this run" };
  const site = PS.siteNear(doc, loc);
  return { snap: { version: snap.version, method: snap.method, at: snap.at, tz: snap.tz, loc: snap.loc, kind: m.kind, rows: m.rows,
    identity: { type: "confirmed-run", cycle: iso(cyc), how: `our point file feeds/points/${s.file}-sites.json; the cycle is the GRIB files' own initialisation, checked by the collector`,
      generatedAt: doc.generatedAt || null, source: doc.source || null, attribution: doc.attribution || null, license: doc.license || null,
      site: site ? site.id : null, gridKm: site && site.grid ? site.grid.dist_km : null, members: md.n || null } } };
}

/* forecast-ops commits that changed one point file in (from, to], newest first */
async function commitsFor(file, from, to) {
  const q = `${API}/repos/${REPO}/commits?path=${encodeURIComponent(`feeds/points/${file}-sites.json`)}&since=${iso(from)}&until=${iso(to)}&per_page=100`;
  return (await http(q)).map((c) => c.sha).filter((x) => /^[0-9a-f]{40}$/.test(x));
}

async function main() {
  fs.mkdirSync(path.join(SITE, rel("")), { recursive: true });
  let prev = { cycles: [], snapshots: [] };
  try { prev = await http(`${PUBLISHED}/${rel("index.json")}`); } catch (e) { console.log("no published trend index yet:", e.message); }
  const legacy = prev.source !== SOURCE;
  if (legacy) { console.log(`published index is not ${SOURCE} (${prev.source || "Open-Meteo collector"}): none of its files are carried`); prev = { cycles: [], snapshots: [] }; }
  const keep = TA.cycles(NOW, KEEP);
  const index = { schema: 1, version: TA.VERSION, source: SOURCE, loc: LOC, generatedAt: iso(NOW),
    retention: `${KEEP} most recent 00Z/12Z cycles per model; ${KEEP} NWS snapshots`,
    sources: Object.fromEntries(PS.SOURCES.map((s) => [s.id, { name: s.name, file: `feeds/points/${s.file}-sites.json`, kind: s.kind }])),
    historyStart: prev.historyStart || null, cycles: [], snapshots: [], notes: [] };
  const carried = new Set(); let added = 0;
  async function carry(entry) { const b = await http(`${PUBLISHED}/${rel(entry.file)}`, false); if (sha(b) !== entry.sha256) throw new Error(`hash mismatch ${entry.file}`); const full = path.join(SITE, rel(entry.file)); fs.mkdirSync(path.dirname(full), { recursive: true }); fs.writeFileSync(full, b); carried.add(entry.file); }

  /* the current published file of each model */
  const current = await Promise.all(PS.SOURCES.map((s) => http(`${POINTS}${s.file}-sites.json`).catch((e) => ({ error: e.message }))));
  /* history: one commit listing per model, fetched only when a qualifying cycle is missing */
  const listing = {}, fetched = {};
  async function fromHistory(k, cyc) {
    const s = PS.SOURCES[k];
    if (!listing[s.file]) listing[s.file] = commitsFor(s.file, keep.at(-1), NOW).catch((e) => { index.notes.push(`${s.file}: history listing failed (${e.message})`); return null; });
    const shas = await listing[s.file];
    if (!shas) return { failed: true };
    /* the commit that published this cycle is the oldest one whose file has it; walk oldest-first after the cycle */
    for (const c of shas.slice().reverse()) {
      if ((fetched[s.file] = fetched[s.file] || new Map()).size >= MAX_BACKFILL * 3 && !fetched[s.file].has(c)) break;
      let doc = fetched[s.file].get(c);
      if (doc === undefined) { doc = await http(`${RAW}/${REPO}/${c}/feeds/points/${s.file}-sites.json`).catch(() => null); fetched[s.file].set(c, doc); }
      if (doc && Date.parse(doc.cycle) === cyc) return { doc, commit: c };
      if (doc && Date.parse(doc.cycle) > cyc) break;
    }
    return null;
  }

  for (const cyc of keep) {
    const cid = TA.cycleId(cyc), old = (prev.cycles || []).find((c) => c.id === cid), entry = { id: cid, cycle: iso(cyc), sources: {} };
    for (let k = 0; k < PS.SOURCES.length; k++) {
      const s = PS.SOURCES[k], o = old && old.sources[s.id];
      if (o && o.identity === "confirmed-run") { try { await carry(o); entry.sources[s.id] = o; continue; } catch (e) { index.notes.push(`${cid} ${s.id}: carry failed (${e.message}); rebuilding`); } }
      if (o && o.identity === "unavailable" && o.final) { entry.sources[s.id] = o; continue; }
      let found = null; const cur = current[k];
      if (cur && !cur.error && Date.parse(cur.cycle) === cyc) found = { doc: cur, commit: null };
      else if (cur && !cur.error && Date.parse(cur.cycle) < cyc) { entry.sources[s.id] = { identity: "pending", why: "the collector has not published this run yet" }; continue; }
      else found = await fromHistory(k, cyc).catch(() => null);
      if (!found || found.failed) {
        /* a history that couldn't be read says nothing about the run: it stays pending and is searched again next time */
        const final = !found && NOW - cyc > SEARCH_H * H;
        entry.sources[s.id] = { identity: final ? "unavailable" : "pending", why: final ? "no point file for this run in forecast-ops history" : found ? "forecast-ops history unavailable this time" : "not found yet", ...(final ? { final: true } : {}) };
        continue;
      }
      const r = capture(found.doc, k);
      if (r.error) { entry.sources[s.id] = { identity: "unavailable", why: r.error, final: true }; continue; }
      r.snap.identity.commit = found.commit;
      entry.sources[s.id] = { identity: "confirmed-run", retrievedAt: r.snap.identity.generatedAt, ...write(`runs/${cid}/${s.id}.json`, r.snap) }; added++;
      if (!index.historyStart || cyc < Date.parse(index.historyStart)) index.historyStart = iso(cyc);
    }
    index.cycles.push(entry);
  }

  /* NWS: a timestamped snapshot when its grid update time changes (at most one per 6 h), kept apart from the runs */
  const prevSnaps = (prev.snapshots || []).filter((s) => Date.parse(s.retrievedAt) > NOW - 3 * 86400e3);
  for (const sn of prevSnaps.slice(0, KEEP)) { try { for (const x of Object.values(sn.sources)) await carry(x); index.snapshots.push(sn); } catch (e) { index.notes.push(`snapshot ${sn.retrievedAt}: carry failed (${e.message})`); } }
  const newest = index.snapshots[0], recent = newest && NOW - Date.parse(newest.retrievedAt) < 6 * H;
  if (!recent && !process.argv.includes("--no-nws")) {
    try {
      const nws = await D.loadNWS({ lat: LOC.lat, lon: LOC.lon });
      const g = nws && nws.ok && nws.status && nws.status.updated ? new Date(nws.status.updated.grid).getTime() : NaN, upd = Number.isFinite(g) ? iso(g) : null;
      if (nws && nws.ok && !(newest && newest.sources.nws && newest.sources.nws.nwsUpdated === upd)) {
        const B = D.nwsAxis(nws, 8, NOW);
        if (!B.empty) {
          C.blend.addSources(B, { empty: true }, C.nws.onAxis(nws, B.ms));
          const snap = MT.capture(C, B, LOC, NOW), m = snap.models.nws;
          if (m && Object.keys(m.rows).length) {
            const sid = iso(NOW).slice(0, 16).replace(/[-:T]/g, ""), at = iso(NOW);
            const body = { version: snap.version, method: snap.method, at: snap.at, tz: snap.tz, loc: snap.loc, kind: m.kind, rows: m.rows, identity: { type: "snapshot", nwsUpdated: upd, note: "NWS forecast issuance, not a model run" } };
            index.snapshots.unshift({ id: sid, retrievedAt: at, sources: { nws: { identity: "snapshot", reportedCycle: null, nwsUpdated: upd, retrievedAt: at, ...write(`snapshots/${sid}/nws.json`, body) } } }); added++;
          }
        }
      }
    } catch (e) { index.notes.push("NWS snapshot failed: " + String(e.message || e).slice(0, 200)); }
  }
  index.snapshots = index.snapshots.slice(0, KEEP);
  /* coverage per model, for the page's labels: how many of the kept cycles are archived */
  index.coverage = Object.fromEntries(PS.SOURCES.map((s) => [s.id, index.cycles.filter((c) => c.sources[s.id] && c.sources[s.id].identity === "confirmed-run").length]));
  const okRuns = Object.values(index.coverage).reduce((a, b) => a + b, 0);
  if (!okRuns && !(prev.cycles || []).length) throw new Error("no runs archived from the point files and nothing published before");
  write("index.json", index);
  const changed = added > 0 || legacy || JSON.stringify((prev.cycles || []).map((c) => c.id)) !== JSON.stringify(index.cycles.map((c) => c.id));
  const out = arg("changed-output"); if (out) fs.appendFileSync(out, `trends_changed=${changed}\n`);
  console.log(`trends ${LOC.id} (${SOURCE}): ${okRuns} confirmed model runs in ${index.cycles.length} cycles (${added} new, ${carried.size} carried), ${index.snapshots.length} NWS snapshots; ${changed ? "changed" : "unchanged"}`);
  index.cycles.forEach((c) => console.log(" ", c.id, Object.entries(c.sources).map(([id, s]) => `${id}:${s.identity === "confirmed-run" ? "ok" : s.identity}`).join(" ")));
  if (index.notes.length) console.log("notes:", index.notes.join(" | "));
}
/* --carry-only: republish the previous point-file archive unchanged when a build fails, so a failed update never removes
   it from the deployed site. An Open-Meteo archive is never republished: with no point-file archive there is none. */
async function carryOnly() {
  const prev = await http(`${PUBLISHED}/${rel("index.json")}`);
  if (prev.source !== SOURCE) { console.log(`trends: the published archive is not ${SOURCE}; nothing republished`); return; }
  const files = [...(prev.cycles || []).flatMap((c) => Object.values(c.sources).filter((x) => x.file)), ...(prev.snapshots || []).flatMap((s) => Object.values(s.sources))];
  for (const f of files) { const b = await http(`${PUBLISHED}/${rel(f.file)}`, false); if (sha(b) !== f.sha256) throw new Error(`hash mismatch ${f.file}`); const full = path.join(SITE, rel(f.file)); fs.mkdirSync(path.dirname(full), { recursive: true }); fs.writeFileSync(full, b); }
  write("index.json", { ...prev, notes: [...(prev.notes || []).filter((n) => !/; previous archive republished unchanged$/.test(n)), `update failed at ${iso(NOW)}; previous archive republished unchanged`] });
  console.log(`trends: previous point-file archive republished (${files.length} files)`);
}
if (require.main === module) (process.argv.includes("--carry-only") ? carryOnly() : main()).catch((e) => { console.error(e); process.exit(1); });
module.exports = { capture, SOURCE };
