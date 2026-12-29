/* Shared point payload "fo-point/1": one forecast source at one point, in canonical SI units, so every product reads
   native agency data the same way and the engine never sees provider JSON. Adapters turn a source into a payload
   (NWS forecast grid here; the native NOAA model points plug in the same way); toModel puts a payload on a page's
   hourly axis in the units that page's spec asks for, in the shape the blend already reads ({h, iv, provenance}).

   Payload:
     { schema: "fo-point/1",
       point: { lat, lon, elev_m? },
       source: { id, provider, product, url?, license },     license: "public-domain" | "CC-BY-4.0" | ... (never "non-commercial")
       run: ISO,            model initialisation; for the NWS grid its updateTime
       generatedAt: ISO,    when the payload was built
       step: 3600, times: [ISO UTC, hourly, no gaps],
       fields: { <name>: { units, values: [...] }               hourly values (null = missing hour), or
                 <name>: { units, intervals: [{ s, e, v }] } }   accumulations given over their own intervals (ISO s/e)
       members?: { <name>: [[...], ...] },                      ensembles only: hourly, same units as fields
       notes?: [string] }
   Rules: names are the engine's names; a field the source lacks is absent, never zero-filled; accumulations are totals
   over the hour ending at the valid time (or over their stated interval); probabilities are for that hour. */
(function (root) {
  "use strict";
  const SCHEMA = "fo-point/1", H = 3600e3;
  /* the canonical unit of every field the payload may carry */
  const FIELDS = {
    temperature_2m: "degC", dew_point_2m: "degC", apparent_temperature: "degC",
    precipitation_probability: "%", thunder_probability: "%", cloud_cover: "%",
    precipitation: "mm", ice_accumulation: "mm", snowfall: "cm",
    wind_speed_10m: "m/s", wind_gusts_10m: "m/s", wind_direction_10m: "deg",
    visibility: "m", cape: "J/kg", convective_inhibition: "J/kg", lifted_index: "K", ptype: "category",
    surface_pressure: "hPa", // for wet bulb (Snowmaking); passed through in hPa
    /* the NBM's chance of each type falling in the hour, unconditional (they need not sum to 100) */
    ptype_probability_rain: "%", ptype_probability_freezing_rain: "%", ptype_probability_snow: "%", ptype_probability_ice_pellets: "%",
  };
  /* NBM snow odds (ws2's collector, heads-up#84 8162342267): the chance of more than N inches of NBM's own snowfall in each
     published 6 h window ending 00/06/12/18Z, through f054. Window probabilities: never added across windows or split into hours */
  const SNOW_ODDS = [["0p1in", 0.1], ["1in", 1], ["2in", 2], ["4in", 4], ["6in", 6], ["8in", 8], ["10in", 10], ["12in", 12]].map(([t, inches]) => ({ key: `snowfall_probability_gt_${t}`, inches }));
  SNOW_ODDS.forEach((o) => { FIELDS[o.key] = "%"; });
  const ACCUM = new Set(["precipitation", "snowfall", "ice_accumulation"]);
  /* window probabilities: a value under intervals is the chance at any time in the window; never split, summed or averaged
     into hours. Hourly values of these fields are the chance in the hour ending then */
  const WINDOWED = new Set(["thunder_probability", ...SNOW_ODDS.map((o) => o.key)]);
  const ivOk = (k) => ACCUM.has(k) || WINDOWED.has(k);
  const PTYPES = new Set(["rain", "snow", "sleet", "freezing_rain", "mix"]);
  /* licences a commercial page may show; anything else is refused by validate(…, {commercial: true}) */
  const COMMERCIAL_OK = new Set(["public-domain", "CC-BY-4.0"]);
  const fin = (x) => typeof x === "number" && Number.isFinite(x);

  /* problems with a payload, [] when valid */
  const badIv = (a) => a.some((x) => !x || isNaN(Date.parse(x.s)) || isNaN(Date.parse(x.e)) || Date.parse(x.e) <= Date.parse(x.s) || (x.v != null && !fin(x.v)));
  function validate(p, { commercial = false } = {}) {
    const out = [];
    if (!p || typeof p !== "object") return ["not an object"];
    if (p.schema !== SCHEMA) out.push(`schema is ${JSON.stringify(p.schema)}, expected ${SCHEMA}`);
    if (!p.point || !fin(p.point.lat) || !fin(p.point.lon)) out.push("point.lat/lon missing");
    if (!p.source || !p.source.id || !p.source.provider || !p.source.license) out.push("source.id/provider/license missing");
    else if (commercial && !COMMERCIAL_OK.has(p.source.license)) out.push(`source licence ${p.source.license} is not cleared for commercial use`);
    else if (/^CC-BY/.test(p.source.license) && !p.source.attribution) out.push("a CC BY source needs source.attribution");
    if (isNaN(Date.parse(p.run))) out.push("run is not a time");
    if (p.step !== 3600) out.push("step must be 3600");
    const t = Array.isArray(p.times) ? p.times.map(Date.parse) : null;
    if (!t || !t.length || t.some(isNaN)) out.push("times missing or not times");
    else if (t.some((m, i) => i && m - t[i - 1] !== H)) out.push("times must be hourly with no gaps");
    Object.entries(p.fields || {}).forEach(([k, f]) => {
      if (!(k in FIELDS)) { out.push(`unknown field ${k}`); return; }
      if (!f || f.units !== FIELDS[k]) out.push(`${k}: units ${f && f.units}, expected ${FIELDS[k]}`);
      if (f && f.values) {
        if (t && f.values.length !== t.length) out.push(`${k}: ${f.values.length} values for ${t.length} times`);
        if (k === "ptype" ? f.values.some((v) => v != null && !PTYPES.has(v)) : f.values.some((v) => v != null && !fin(v))) out.push(`${k}: a value is not a number or null`);
      }
      /* an accumulation may carry hour-ending values and longer windows together (the source guarantees they don't overlap) */
      if (f && f.intervals) { if (!ivOk(k)) out.push(`${k}: only accumulations and window probabilities may use intervals`); else badIv(f.intervals) && out.push(`${k}: a bad interval`); }
      if (f && !f.values && !f.intervals) out.push(`${k}: neither values nor intervals`);
    });
    Object.entries(p.members || {}).forEach(([k, ms]) => {
      if (!(k in FIELDS) || k === "ptype") out.push(`members: unknown field ${k}`);
      else if (!Array.isArray(ms) || ms.some((m) => !Array.isArray(m) || (t && m.length !== t.length))) out.push(`members.${k}: each member needs one value per time`);
    });
    Object.entries(p.memberIntervals || {}).forEach(([k, ms]) => {
      if (!ivOk(k)) out.push(`memberIntervals: ${k} is not an accumulation or a window probability`);
      else if (!Array.isArray(ms) || ms.some((m) => !Array.isArray(m) || badIv(m))) out.push(`memberIntervals.${k}: a bad interval`);
    });
    return out;
  }

  /* ---- canonical SI -> the units a spec asks for (its Open-Meteo-style params, the engine's established contract) ---- */
  function converter(field, params = {}) {
    const imperial = params.precipitation_unit === "inch";
    switch (FIELDS[field]) {
      case "degC": return params.temperature_unit === "fahrenheit" ? (v) => v * 9 / 5 + 32 : (v) => v;
      case "m/s": return { mph: (v) => v * 2.236936, kn: (v) => v * 1.943844, kmh: (v) => v * 3.6, ms: (v) => v }[params.wind_speed_unit || "kmh"];
      case "mm": return imperial ? (v) => v / 25.4 : (v) => v;
      case "cm": return imperial ? (v) => v / 2.54 : (v) => v;
      default: return (v) => v; // %, deg, m (the engine keeps visibility in metres), J/kg, K, hPa, category
    }
  }
  /* a payload on an hourly axis of instants (ms), in the spec's units: { h, iv, members?, provenance, ... } */
  function toModel(p, ms, params = {}) {
    const at = new Map(p.times.map((t, i) => [Date.parse(t), i])), h = {}, iv = {};
    Object.entries(p.fields || {}).forEach(([k, f]) => {
      const c = converter(k, params);
      if (f.values) h[k] = ms.map((m) => { const i = at.get(m), v = i == null ? null : f.values[i]; return v == null ? null : k === "ptype" ? v : c(v); });
      if (f.intervals) iv[k] = toIv(f.intervals, c);
    });
    const out = { kind: p.members ? "ens" : "point", h, iv, provenance: { cycle: p.run, provider: p.source.product || p.source.provider, license: p.source.license, source: p.source.id, ...(p.source.attribution ? { attribution: p.source.attribution } : {}) },
      retrievedAt: p.retrievedAt || p.generatedAt || null, fromCache: !!p.fromCache, schema: SCHEMA };
    if (p.members) out.members = Object.entries(p.members).reduce((acc, [k, mm]) => { const c = converter(k, params); mm.forEach((a, j) => { (acc[j] = acc[j] || { h: {} }).h[k] = ms.map((m) => { const i = at.get(m), v = i == null ? null : a[i]; return v == null ? null : c(v); }); }); return acc; }, []);
    if (p.memberIntervals) Object.entries(p.memberIntervals).forEach(([k, mm]) => { const c = converter(k, params); out.members = out.members || []; mm.forEach((a, j) => { const m = (out.members[j] = out.members[j] || { h: {} }); (m.iv = m.iv || {})[k] = toIv(a, c); }); });
    return out;
  }
  const toIv = (a, c) => a.map((x) => ({ s: Date.parse(x.s), e: Date.parse(x.e), v: x.v == null ? null : c(x.v) }));

  /* ---- adapter: NWS forecast grid (api.weather.gov /gridpoints/…; public domain) ---- */
  const NWS_UNIT = { "degC": (v) => v, "degF": (v) => (v - 32) * 5 / 9, "km_h-1": (v) => v / 3.6, "m_s-1": (v) => v, "percent": (v) => v, "degree_(angle)": (v) => v, "mm": (v) => v, "m": (v) => v, "km": (v) => v * 1000 };
  const NWS_FIELDS = { temperature_2m: "temperature", dew_point_2m: "dewpoint", apparent_temperature: "apparentTemperature", precipitation_probability: "probabilityOfPrecipitation",
    thunder_probability: "probabilityOfThunder", cloud_cover: "skyCover", wind_speed_10m: "windSpeed", wind_gusts_10m: "windGust", wind_direction_10m: "windDirection", visibility: "visibility" };
  const NWS_ACCUM = { precipitation: ["quantitativePrecipitation", 1], snowfall: ["snowfallAmount", 0.1], ice_accumulation: ["iceAccumulation", 1] }; // snow mm -> cm
  const durMs = (d) => { const m = /^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?$/.exec(d || ""); return m ? ((+m[1] || 0) * 24 + (+m[2] || 0)) * H + (+m[3] || 0) * 60e3 : null; };
  const span = (vt) => { const [a, d] = String(vt).split("/"), s = Date.parse(a), n = durMs(d); return isNaN(s) || n == null ? null : { s, e: s + n }; };
  /* a grid property's converter to SI; a percentage the grid sends with no unit (probabilityOfThunder) is taken as % */
  const siOf = (prop, k) => { const u = String((prop && prop.uom) || "").replace(/^(wmoUnit|unit):/, ""); return NWS_UNIT[u] || (!u && FIELDS[k] === "%" ? (v) => v : null); };
  /* NWS weather wording -> ptype (sleet and freezing rain are NWS-only; models don't report them) */
  function nwsPtype(conds) {
    if (!conds || !conds.length) return null;
    const t = new Set(conds.filter((c) => c && c.weather).map((c) => c.weather)), has = (...k) => k.some((x) => t.has(x));
    const kinds = [has("freezing_rain", "freezing_drizzle") && "freezing_rain", has("sleet") && "sleet", has("snow", "snow_showers", "blowing_snow", "snow_grains") && "snow", has("rain", "rain_showers", "drizzle", "thunderstorms") && "rain"].filter(Boolean);
    return kinds.length > 1 ? "mix" : kinds[0] || null;
  }
  /* grid: the /gridpoints JSON; hours: how many hours from `from` (default: the grid's valid start, on the hour) */
  function fromNwsGrid(grid, { lat, lon, url = null, from = null, hours = null, now = Date.now() } = {}) {
    const g = grid && grid.properties; if (!g) return null;
    const vt = span(g.validTimes), start = Math.ceil((from != null ? from : vt ? vt.s : now) / H) * H, end = vt ? vt.e : start + 7 * 24 * H;
    const n = Math.max(0, Math.min(hours != null ? hours : Infinity, Math.floor((end - start) / H)));
    const ms = Array.from({ length: n }, (_, i) => start + i * H), fields = {};
    Object.entries(NWS_FIELDS).forEach(([k, src]) => {
      const prop = g[src], c = siOf(prop, k); if (!prop || !c || !(prop.values || []).length) return;
      const iv = prop.values.map((x) => { const r = span(x.validTime); return r && { ...r, v: x.value == null || !fin(x.value) ? null : c(x.value) }; }).filter(Boolean);
      fields[k] = { units: FIELDS[k], values: ms.map((m) => { const x = iv.find((y) => m >= y.s && m < y.e); return x ? x.v : null; }) };
    });
    Object.entries(NWS_ACCUM).forEach(([k, [src, k2]]) => {
      const prop = g[src], c = siOf(prop, k); if (!prop || !c || !(prop.values || []).length) return;
      fields[k] = { units: FIELDS[k], intervals: prop.values.map((x) => { const r = span(x.validTime); return r && { s: new Date(r.s).toISOString(), e: new Date(r.e).toISOString(), v: x.value == null || !fin(x.value) ? null : c(x.value) * k2 }; }).filter(Boolean) };
    });
    if (g.weather && g.weather.values) {
      const iv = g.weather.values.map((x) => { const r = span(x.validTime); return r && { ...r, v: nwsPtype(x.value) }; }).filter(Boolean);
      fields.ptype = { units: "category", values: ms.map((m) => { const x = iv.find((y) => m >= y.s && m < y.e); return x ? x.v : null; }) };
    }
    const elev = g.elevation && fin(g.elevation.value) ? g.elevation.value : undefined;
    return { schema: SCHEMA, point: { lat, lon, ...(elev != null ? { elev_m: elev } : {}) },
      source: { id: "nws_grid", provider: "NOAA/NWS", product: "NWS forecast grid", url, license: "public-domain" },
      run: g.updateTime || null, generatedAt: new Date(now).toISOString(), retrievedAt: grid.__retrievedAt || null, fromCache: !!grid.__fromCache,
      step: 3600, times: ms.map((m) => new Date(m).toISOString()), fields,
      notes: ["state fields sampled at each hour from the grid's own intervals; rain, snow and ice kept on the grid's 6-h intervals"] };
  }

  /* ---- adapter: our NOAA point files (public domain, derived from NOAA/NCEP data) ----
     schema 1: feeds/rrfs-cvg.json (one point; times from the cycle, one per hour from f000)
     schema 2: ws2's collector files (tools/noaa-points.py: many points; a times array that is hourly, then 3- or 6-hourly;
       units declared per file; hour-ending values plus longer windows under each member's "intervals"; licence and attribution)
     The times become one hourly axis; an instant between two steps stays null, never interpolated. Accumulations keep both
     their hour-ending values and their longer windows (the collector guarantees they don't overlap).
     kind "deterministic" reads the deterministic block; kind "ensemble" reads the control (first) and member01.., each with its
     own windows, and fields are the member mean. Provider: ECMWF for ifs/ens, NOAA/NWS for the NBM, else NOAA/NCEP. */
  const FILE_UNIT = { "°C": ["degC", (v) => v], "K": ["K", (v) => v], "kn": ["m/s", (v) => v / 1.943844], "m/s": ["m/s", (v) => v], "mm": ["mm", (v) => v], "cm": ["cm", (v) => v],
    "m": ["m", (v) => v], "%": ["%", (v) => v], "°": ["deg", (v) => v], "J/kg": ["J/kg", (v) => v], "Pa": ["hPa", (v) => v / 100], "hPa": ["hPa", (v) => v] };
  const PROVIDERS = { ifs: "ECMWF", ens: "ECMWF", nbm: "NOAA/NWS" };
  const isoH = (m) => new Date(m).toISOString();
  function fromNoaaPoints(file, { point = null, kind = "deterministic", now = Date.now() } = {}) {
    if (!file || (file.schema !== 1 && file.schema !== 2)) return { error: "not a NOAA point file (schema 1 or 2)" };
    const pts = file.schema === 1 ? [{ id: "cvg", ...(file.point || {}), members: file.members }] : file.points || [];
    const pt = point == null ? pts[0] : pts.find((x) => x.id === point);
    if (!pt) return { error: `point ${point} not in the file` };
    /* members: the control first (GEFS), then member01.. in order; the deterministic block on its own */
    const keys = Object.keys(pt.members || {}), memberKeys = [...keys.filter((k) => k === "control"), ...keys.filter((k) => /^member\d+$/.test(k)).sort()];
    const blocks = kind === "ensemble" ? memberKeys.map((k) => pt.members[k]) : [pt.members && pt.members.deterministic].filter(Boolean);
    if (!blocks.length) return { error: `no ${kind} data for ${pt.id || "the point"}` };
    /* the file's valid times (hourly, then 3- or 6-hourly) -> one hourly axis; an instant between two steps stays null, never interpolated */
    const n = (blocks[0].hourly && blocks[0].hourly.temperature_2m || []).length, init = Date.parse(file.cycle);
    const src = file.schema === 2 && Array.isArray(file.times) ? file.times.map((t) => Date.parse(t)) : Array.from({ length: n }, (_, i) => init + i * H);
    if (!src.length || src.some((m, i) => isNaN(m) || (i && m <= src[i - 1]) || m % H)) return { error: "times are not increasing whole hours" };
    const times = Array.from({ length: (src[src.length - 1] - src[0]) / H + 1 }, (_, i) => isoH(src[0] + i * H)), slot = src.map((m) => (m - src[0]) / H);
    const spread = (arr) => { const out = new Array(times.length).fill(null); arr.forEach((v, i) => { out[slot[i]] = v; }); return out; };
    const fields = {}, members = {}, memberIntervals = {}, problems = [], unitOf = (k) => FILE_UNIT[(file.units || {})[k]];
    const ivOf = (b, k, u) => (b.intervals && b.intervals[k] || []).map((x) => ({ s: isoH(Date.parse(x.s)), e: isoH(Date.parse(x.e)), v: x.v == null || !fin(x.v) ? null : u[1](x.v) }));
    const names = new Set(blocks.flatMap((b) => [...Object.keys(b.hourly || {}), ...Object.keys(b.intervals || {})]));
    names.forEach((k) => {
      if (!(k in FIELDS)) return;
      /* a window probability (thunder, snow odds) is never averaged over ensemble members: the mean of members' chances is not a
         chance anyone published, so an ensemble file's window probabilities are left out (ws3, #84) */
      if (kind === "ensemble" && WINDOWED.has(k)) return;
      if (k === "ptype") { if (kind !== "ensemble") fields.ptype = { units: "category", values: spread(blocks[0].hourly.ptype.map((v) => (PTYPES.has(v) ? v : null))) }; return; }
      const u = unitOf(k);
      if (!u || u[0] !== FIELDS[k]) { problems.push(`${k}: unit ${JSON.stringify((file.units || {})[k])} not accepted`); return; }
      if (blocks.some((b) => b.intervals && b.intervals[k]) && !ivOk(k)) { problems.push(`${k}: intervals on a field that is not an accumulation or a window probability`); return; }
      const hasVals = blocks.some((b) => b.hourly && b.hourly[k]);
      const rows = hasVals ? blocks.map((b) => (b.hourly[k] || []).map((v) => (v == null || !fin(v) ? null : u[1](v)))) : null;
      if (rows && rows.some((r) => r.length !== src.length)) { problems.push(`${k}: values don't match the times`); return; }
      const ivs = ivOk(k) ? blocks.map((b) => ivOf(b, k, u)) : null, anyIv = ivs && ivs.some((x) => x.length);
      if (kind === "ensemble") {
        const f = (fields[k] = { units: FIELDS[k] });
        if (rows) { members[k] = rows.map(spread); f.values = times.map((_, i) => { const xs = members[k].map((r) => r[i]).filter((v) => v != null); return xs.length ? xs.reduce((a, c) => a + c, 0) / xs.length : null; }); }
        if (anyIv) { memberIntervals[k] = ivs;
          /* the mean over members of each window every member has */
          const by = new Map(); ivs.forEach((a) => a.forEach((x) => { const key = x.s + "|" + x.e; if (x.v != null) (by.get(key) || by.set(key, []).get(key)).push(x.v); }));
          f.intervals = [...by].filter(([, v]) => v.length === ivs.length).map(([key, v]) => { const [s0, e0] = key.split("|"); return { s: s0, e: e0, v: v.reduce((a, c) => a + c, 0) / v.length }; }); }
      } else {
        const f = (fields[k] = { units: FIELDS[k] });
        if (rows) f.values = spread(rows[0]);
        if (anyIv) f.intervals = ivs[0];
      }
    });
    const model = file.schema === 1 ? (kind === "ensemble" ? "rrfs_ens" : "rrfs") : file.model;
    const notes = [file.snowMethod, file.visibilityMethod, ...Object.values(file.derived || {})].filter(Boolean);
    const provider = PROVIDERS[model] || (/ECMWF/.test(file.attribution || "") ? "ECMWF" : "NOAA/NCEP");
    return { schema: SCHEMA, point: { lat: pt.lat, lon: pt.lon, ...(pt.grid && fin(pt.grid.elev_m) ? { elev_m: pt.grid.elev_m } : {}) },
      source: { id: model, provider, product: `${String(model).toUpperCase()} (Forecast Ops point file)`, url: file.source || null,
        license: file.license || (file.schema === 1 ? "public-domain" : null), ...(file.attribution ? { attribution: file.attribution } : {}) },
      run: file.cycle, generatedAt: file.generatedAt, step: 3600, times, fields,
      ...(kind === "ensemble" && Object.keys(members).length ? { members } : {}), ...(kind === "ensemble" && Object.keys(memberIntervals).length ? { memberIntervals } : {}),
      ...(kind === "ensemble" ? { memberNames: memberKeys } : {}),
      notes, missing: file.missing || {}, unavailableHours: file.unavailableHours || {}, ...(problems.length ? { problems } : {}) };
  }

  /* ---- adapter: Open-Meteo (DORMANT) ----
     The personal profile only. Open-Meteo's free API is non-commercial, so its licence is "non-commercial" and
     validate(…, {commercial: true}) refuses its payloads: a commercial page can't show one even if it gets one. */
  const OM_UNIT = { "°C": (v) => v, "°F": (v) => (v - 32) * 5 / 9, "km/h": (v) => v / 3.6, "m/s": (v) => v, "mp/h": (v) => v / 2.236936, "mph": (v) => v / 2.236936, "kn": (v) => v / 1.943844,
    "mm": (v) => v, "inch": (v) => v * 25.4, "cm": (v) => v, "%": (v) => v, "°": (v) => v, "m": (v) => v, "ft": (v) => v * 0.3048, "J/kg": (v) => v, "K": (v) => v, "": (v) => v };
  function fromOpenMeteo(j, { model, lat, lon, now = Date.now() } = {}) {
    if (!j || !j.hourly || !Array.isArray(j.hourly.time)) return null;
    const u = j.hourly_units || {}, times = j.hourly.time.map((t) => new Date(typeof t === "number" ? t * 1000 : Date.parse(/Z|[+-]\d\d:?\d\d$/.test(t) ? t : t + "Z") - (j.utc_offset_seconds || 0) * 1000).toISOString()), fields = {};
    Object.keys(FIELDS).forEach((k) => {
      const a = j.hourly[k]; if (!Array.isArray(a) || k === "ptype") return;
      const unit = u[k] === "inch" && k === "snowfall" ? "inch" : u[k], c = OM_UNIT[unit == null ? "" : unit]; if (!c) return;
      const toCm = k === "snowfall" ? (unit === "inch" ? (v) => v * 2.54 : (v) => v) : null;
      fields[k] = { units: FIELDS[k], values: a.map((v) => (v == null || !fin(v) ? null : toCm ? toCm(v) : c(v))) };
    });
    return { schema: SCHEMA, point: { lat: lat != null ? lat : j.latitude, lon: lon != null ? lon : j.longitude, ...(fin(j.elevation) ? { elev_m: j.elevation } : {}) },
      source: { id: model || "open-meteo", provider: "Open-Meteo", product: `Open-Meteo ${model || ""}`.trim(), license: "non-commercial" },
      run: j.__run || new Date(now).toISOString(), generatedAt: new Date(now).toISOString(), step: 3600, times, fields };
  }

  /* the NBM snow odds for a time span [s, e] (ms), one row per 6 h window ending 00/06/12/18Z that overlaps it, each exactly as
     published: { s, e, v: { key: % } } or { s, e, v: null } where the file has no such window (past f054, or a gap). The odds
     are never added, averaged or split: a row is one window's own values. null when the model carries no snow odds at all */
  function snowOdds(iv, s, e) {
    const have = SNOW_ODDS.filter((o) => iv && Array.isArray(iv[o.key]) && iv[o.key].length);
    if (!have.length || !(e > s)) return null;
    const W = 6 * H, rows = [];
    for (let ws = Math.floor(s / W) * W; ws < e; ws += W) {
      const vals = {}; let any = false;
      /* exactly one record for the window, or it is not available: a duplicate never picks one of its values (ws3, #84) */
      have.forEach((o) => { const xs = iv[o.key].filter((w) => w.s === ws && w.e === ws + W); if (xs.length === 1 && fin(xs[0].v)) { vals[o.key] = xs[0].v; any = true; } });
      rows.push({ s: ws, e: ws + W, v: any ? vals : null });
    }
    return { keys: have, rows };
  }
  const OpsPoint = { SCHEMA, FIELDS, ACCUM, WINDOWED, COMMERCIAL_OK, SNOW_ODDS, snowOdds, validate, converter, toModel, fromNwsGrid, fromNoaaPoints, fromOpenMeteo, nwsPtype };
  if (typeof module !== "undefined" && module.exports) module.exports = OpsPoint;
  root.OpsPoint = OpsPoint;
})(typeof self !== "undefined" ? self : globalThis);
