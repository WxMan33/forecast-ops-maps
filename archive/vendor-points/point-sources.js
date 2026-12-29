/* Commercial point sources (preview, ?data=commercial): our own point files instead of Open-Meteo, for pages that blend.
   Each file is ws2's collector output (feeds/points/<file>-sites.json: NOAA GRIB2 or ECMWF open data, public domain or
   CC BY 4.0), read through the shared point payload (fo-point/1): adapter -> licence check -> the page's units and axis.
   A source is used only when one of its sites is within 3 km of the point and its run is recent. Every source that is
   not used is returned with the reason, so a page can say what it left out; nothing falls back to another provider.
   The ids are the Model Blend's own (assets/ops-core.js config.blend), so a source takes the slot, name and default
   weight it already has there: native GFS takes the GFS slot (Blend (a), heads-up#84). HRRR is not blended here, as on
   the Event Manager's commercial profile. ECMWF files appear once their schedule is approved; until then they are listed
   as "not published yet". */
(function (root) {
  "use strict";
  const SOURCES = [
    { file: "nbm", id: "ncep_nbm_conus", kind: "deterministic", name: "NBM", maxAgeH: 18 },
    { file: "gfs", id: "gfs_seamless", kind: "deterministic", name: "GFS", maxAgeH: 30 },
    { file: "gefs", id: "gefs", kind: "ensemble", name: "GEFS", maxAgeH: 30 },
    /* ECMWF open data: IFS and ENS from the 00/12Z runs, AIFS from every run; ages allow for ECMWF's posting delay */
    { file: "ifs", id: "ecmwf_ifs025", kind: "deterministic", name: "ECMWF IFS", maxAgeH: 24 },
    { file: "ens", id: "ecmwf_ens", kind: "ensemble", name: "ECMWF ENS", maxAgeH: 24 },
    { file: "aifs", id: "ecmwf_aifs025_single", kind: "deterministic", name: "ECMWF AIFS", maxAgeH: 14 },
  ];
  /* our native RRFS point feed (one point, CVG) */
  const RRFS_PT = { lat: 39.04456, lon: -84.67229 };
  const km = (a, b) => Math.hypot((a.lat - b.lat) * 111.2, (a.lon - b.lon) * 111.2 * Math.cos((a.lat * Math.PI) / 180));
  const nearRrfs = (w) => km(w, RRFS_PT) <= 3;
  const siteNear = (f, w) => (f && f.points || []).find((p) => km(w, p) <= 3) || null;
  const runFresh = (f, maxH, now) => { const i = Date.parse(f && f.cycle), g = Date.parse(f && f.generatedAt); return Number.isFinite(i) && Number.isFinite(g) && now - i <= maxH * 3600e3 && i <= now && g <= now + 5 * 60e3; };
  const rrfsFresh = (f, now) => { const i = Date.parse(f && f.cycle), g = Date.parse(f && f.generatedAt); return Number.isFinite(i) && Number.isFinite(g) && now - i <= 16 * 3600e3 && now - g <= 8 * 3600e3 && i <= now && g <= now + 5 * 60e3; };

  /* B: the page's axis ({ms, models, ...}); files: one per SOURCES entry (null = not fetched or no answer); RF: the RRFS feed
     or null. Adds B.models[id] for each source used; returns { used: [{id, name, cycle, members}], missing: [{id, name, why}] }. */
  function assemble(B, { files = [], RF = null, where, params, P = root.OpsPoint, now = Date.now() }) {
    const used = [], missing = [], add = (id, name, md, extra) => { B.models[id] = md; used.push({ id, name, ...extra }); };
    const model = (pay, kind, f) => { const M = P.toModel(pay, B.ms, params), { ptype, ...h } = M.h;
      return { ...M, h, ptype, kind: kind === "ensemble" ? "ens" : "model", n: M.members ? M.members.length : undefined, retrievedAt: (f && f.__retrievedAt) || null, payload: pay }; };
    const reaches = (md) => Object.values(md.h).some((a) => a.some((v) => v != null)) || Object.values(md.iv || {}).some((a) => a && a.length);
    files.forEach((f, k) => {
      const s = SOURCES[k], miss = (why) => missing.push({ id: s.id, name: s.name, why });
      if (!f) return miss("not available");
      if (f.error) return miss(f.httpStatus === 404 ? "not published yet" : "unavailable");
      if (!Array.isArray(f.points)) return miss("unreadable");
      const site = siteNear(f, where);
      if (!site) return miss("no site within 3 km");
      if (f.sample) return miss("sample run, not current");
      if (!runFresh(f, s.maxAgeH, now)) return miss("older than allowed");
      const pay = P.fromNoaaPoints(f, { point: site.id, kind: s.kind, now }), bad = pay.error ? [pay.error] : [...(pay.problems || []), ...P.validate(pay, { commercial: true })];
      if (bad.length) return miss(bad[0]);
      const md = model(pay, s.kind, f);
      if (!reaches(md)) return miss("this run doesn't reach these hours");
      add(s.id, s.name, md, { cycle: f.cycle, members: md.n || 0, site: site.id, attribution: pay.source.attribution || null });
    });
    /* RRFS at CVG only: the deterministic run and its five members */
    const rrfsMiss = (why) => missing.push({ id: "ncep_rrfs_conus", name: "RRFS", why }, { id: "rrfs_ens", name: "RRFS ensemble", why });
    if (!nearRrfs(where)) rrfsMiss("only at CVG");
    else if (!RF || RF.error) rrfsMiss("not available");
    else if (!rrfsFresh(RF, now)) rrfsMiss("older than allowed");
    else [["ncep_rrfs_conus", "deterministic", "RRFS"], ["rrfs_ens", "ensemble", "RRFS ensemble"]].forEach(([id, kind, name]) => {
      const pay = P.fromNoaaPoints(RF, { kind, now }), bad = pay.error ? [pay.error] : P.validate(pay, { commercial: true });
      if (bad.length) { missing.push({ id, name, why: bad[0] }); return; }
      const md = model(pay, kind, RF);
      if (!reaches(md)) { missing.push({ id, name, why: "this run doesn't reach these hours" }); return; }
      add(id, name, md, { cycle: RF.cycle, members: md.n || 0 });
    });
    return { used, missing };
  }

  /* Airport visibility (a diagnostic, never blended): HRRR visibility from our own hrrr-sites file at the point and at the
     airports AirportVisibility.nearby() names (Lunken, Butler County, Middletown around CVG; tools/points/points.json lists
     them for HRRR only). Each site is read on the page's own axis B.ms, as the personal profile's Open-Meteo series are.
     ECMWF IFS visibility is not in ECMWF open data, so it is named as not used. Returns { point, sites, missing }: point is
     { gfs_hrrr: model } or {}, sites are AirportVisibility-shaped ({ id, name, lat, lon, tz, ms, models }). */
  const HRRR_MAX_AGE_H = 10; // HRRR files come 6-hourly, about 2 h 20 min after the cycle (as on the Event Manager)
  function airports(B, { file = null, where, params, P = root.OpsPoint, AV = root.AirportVisibility, now = Date.now() }) {
    const near = (AV && AV.nearby(where)) || [], ours = siteNear(file, where) || near.length;
    // only where the cue has something to check: a site in the HRRR file or an airport nearby (Cincinnati); elsewhere, silent
    if (!ours) return { point: {}, sites: [], missing: [] };
    const missing = [{ id: "ecmwf_ifs", name: "ECMWF IFS 9 km visibility", why: "not in ECMWF open data" }], out = { point: {}, sites: [], missing };
    const miss = (why) => { missing.push({ id: "gfs_hrrr", name: "HRRR visibility", why }); return out; };
    if (!file) return miss("not available");
    if (file.error) return miss(file.httpStatus === 404 ? "not published yet" : "unavailable");
    if (!Array.isArray(file.points)) return miss("unreadable");
    if (file.sample) return miss("sample run, not current");
    if (!runFresh(file, HRRR_MAX_AGE_H, now)) return miss("older than allowed");
    const read = (site) => { const pay = P.fromNoaaPoints(file, { point: site.id, kind: "deterministic", now }), bad = pay.error ? [pay.error] : [...(pay.problems || []), ...P.validate(pay, { commercial: true })];
      if (bad.length) return { why: bad[0] };
      const M = P.toModel(pay, B.ms, params), { ptype, ...h } = M.h;
      return (h.visibility || []).some((v) => v != null) ? { model: { ...M, h, kind: "point", retrievedAt: file.__retrievedAt || null, cycle: file.cycle } } : { why: "no visibility in these hours" }; };
    const here = siteNear(file, where);
    if (here) { const r = read(here); if (r.model) out.point.gfs_hrrr = r.model; else missing.push({ id: "gfs_hrrr", name: "HRRR visibility here", why: r.why }); }
    near.forEach((a) => {
      const site = siteNear(file, a);
      if (!site) { missing.push({ id: "gfs_hrrr", name: `HRRR visibility at ${a.id}`, why: "not in the file" }); return; }
      const r = read(site);
      if (!r.model) { missing.push({ id: "gfs_hrrr", name: `HRRR visibility at ${a.id}`, why: r.why }); return; }
      out.sites.push({ ...a, tz: B.tz, ms: B.ms, models: { gfs_hrrr: r.model }, cycle: file.cycle });
    });
    return out;
  }

  /* the one-line source note: what was used (with runs and members), what was left out and why */
  function summary({ used, missing }, nwsOk) {
    const utc = (c) => (c ? ` ${String(c).slice(5, 10).replace("-", "/")} ${String(c).slice(11, 13)}Z` : "");
    const u = [...(nwsOk ? ["NWS forecast grid"] : []), ...used.map((x) => `${x.name}${utc(x.cycle)}${x.members ? ` (${x.members} members)` : ""}`)];
    /* outside every point site (Brad's Dec 29 line, item 3): said first, in plain words */
    const notCovered = !used.length && missing.some((m) => m.why === "no site within 3 km");
    return (notCovered ? `Not covered: no point site near this location, so this is the NWS forecast only · ` : "") +
      `Commercial profile (preview): NWS, NOAA and ECMWF open data only, no Open-Meteo · used: ${u.join(", ") || "none"}` +
      (missing.length ? ` · not used: ${missing.map((m) => `${m.name} (${m.why})`).join(", ")}` : "");
  }

  const PointSources = { SOURCES, assemble, airports, summary, siteNear, runFresh, nearRrfs, HRRR_MAX_AGE_H };
  if (typeof module !== "undefined" && module.exports) module.exports = PointSources;
  else root.PointSources = PointSources;
})(typeof window !== "undefined" ? window : globalThis);
