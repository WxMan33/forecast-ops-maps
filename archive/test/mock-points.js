/* Mock network for archive/trends-points.js self-test (node -r). Serves the trimmed real point files in archive/test/points:
     http://points.test/<model>-sites.json        the newest fixture published at or before MOCK_NOW
     http://api.test/repos/<repo>/commits?path=…   the fixtures' commits in (since, until], newest first
     http://raw.test/<repo>/<sha>/feeds/points/…   one fixture
     https://published.test/…                      files under MOCK_PUBLISHED, else 404
   Every other request (Open-Meteo, NWS, anything) is refused and logged to MOCK_LOG, so the test can prove none is made. */
"use strict";
const fs = require("fs"), path = require("path"), zlib = require("zlib");
const DIR = path.join(__dirname, "points"), M = JSON.parse(fs.readFileSync(path.join(DIR, "manifest.json"), "utf8"));
const NOW = Date.parse(process.env.MOCK_NOW || "2026-12-29T19:00:00Z"), LOG = process.env.MOCK_LOG;
const log = (s) => { if (LOG) fs.appendFileSync(LOG, s + "\n"); };
const fix = (m, sha) => JSON.parse(zlib.gunzipSync(fs.readFileSync(path.join(DIR, `${m}-${sha}.json.gz`))).toString());
const res = (status, body) => ({ ok: status >= 200 && status < 300, status, json: async () => JSON.parse(body), arrayBuffer: async () => Buffer.from(body) });
global.fetch = async (url) => {
  const u = new URL(String(url));
  if (u.host === "points.test") {
    const m = u.pathname.slice(1).replace(/-sites\.json$/, ""), list = (M[m] || []).filter((c) => Date.parse(c.date) <= NOW);
    log(`points ${m}`); if (!list.length) return res(404, "");
    return res(200, JSON.stringify(fix(m, list.at(-1).sha)));
  }
  if (u.host === "api.test") {
    if (process.env.MOCK_API_FAIL) { log("api fail"); return res(401, "{}"); }
    const m = /feeds\/points\/(\w+)-sites\.json/.exec(u.searchParams.get("path"))[1], s = Date.parse(u.searchParams.get("since")), e = Date.parse(u.searchParams.get("until"));
    log(`api ${m}`);
    return res(200, JSON.stringify((M[m] || []).filter((c) => Date.parse(c.date) > s && Date.parse(c.date) <= e).reverse().map((c) => ({ sha: c.sha }))));
  }
  if (u.host === "raw.test") {
    const [, sha, m] = /\/([0-9a-f]{40})\/feeds\/points\/(\w+)-sites\.json$/.exec(u.pathname) || [];
    log(`raw ${m} ${sha}`);
    return sha && fs.existsSync(path.join(DIR, `${m}-${sha}.json.gz`)) ? res(200, JSON.stringify(fix(m, sha))) : res(404, "");
  }
  if (u.host === "published.test") {
    const f = process.env.MOCK_PUBLISHED && path.join(process.env.MOCK_PUBLISHED, u.pathname);
    return f && fs.existsSync(f) ? res(200, fs.readFileSync(f)) : res(404, "");
  }
  log(`REFUSED ${u.host}`); throw new Error(`source request refused: ${u.host}`);
};
