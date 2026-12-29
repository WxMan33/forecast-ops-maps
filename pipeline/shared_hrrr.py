#!/usr/bin/env python3
"""HRRR full-CONUS tiles for GitHub Pages AND the packed tiles for R2, from one download.

Until now hrrr.yml (Pages, conus-v1) and r2-pilot.yml (R2, conus-v1-packed) each downloaded every new HRRR hour
separately, and each spot check downloaded the f06 messages again. This runs, in one process and in this order:
  1. pipeline/conus.py for the Pages site (unchanged code, same arguments as hrrr.yml's CONUS step);
  2. pipeline/conus.py --pack for the R2 site (same arguments as r2-pilot.yml's HRRR step);
  3. pipeline/spotcheck_conus.py on each site (auto 6), as both workflows did;
with every NOAA HRRR byte range and .idx file going through one cache (SharedCache), so each GRIB message is downloaded
once and decoded from the same bytes by every step. Each output is built exactly as its own job built it; only the
downloading is shared.

Outputs stay independent: a failure of one output (build or spot check) is reported for that output only and never
stops the other. With --status, writes pages_ok=true|false and r2_ok=true|false for the workflow, which then republishes
the previous Pages data (carry-only) or skips the R2 upload for a failed output, the same fallbacks as before.

Downloads: pipeline/hrrr.py's http (the 429/503 Retry-After back-off and retries every HRRR job uses), plus checks on
every ranged reply: a closed range must come back with exactly end-start+1 bytes, else the request fails (a server that
ignores Range sends the whole file). Bucket listings, published manifests and tiles (Pages, R2) are never cached.

Usage:
  python pipeline/shared_hrrr.py --pages-site _site --pages-prev _conus_prev --pages-published URL
         --r2-site _r2h --r2-prev _r2h_prev --r2-published URL
         [--pages-spotcheck-json F] [--changed-output F] [--status F] [--now ISO] [--max-hours N]
"""
import argparse, datetime as dt, json, os, re, sys, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hrrr, conus, spotcheck_conus, severe_pack  # noqa: E402

CYCLE_RE = re.compile(r"/hrrr\.(\d{8})/conus/hrrr\.t(\d{2})z\.")
CAP_BYTES = 3_000_000_000   # memory bound: past this, the oldest cycle's messages are dropped (re-downloaded if needed again)


class RangeError(IOError):
    pass


def checked(raw):
    """hrrr.http plus a length check on closed ranges."""
    def get(url, rng=None, *a, **k):
        b = raw(url, rng, *a, **k)
        if rng and rng[1] is not None and len(b) != rng[1] - rng[0] + 1:
            raise RangeError(f"{url} bytes {rng[0]}-{rng[1]}: got {len(b)} bytes, expected {rng[1] - rng[0] + 1}")
        return b
    return get


class SharedCache:
    """NOAA HRRR GRIB byte ranges and .idx files, each downloaded once per process; thread-safe, with in-flight dedupe
    (a request for something already being downloaded waits for that download). Counted separately: GRIB messages and
    .idx files, downloaded and served from the cache. Entries are grouped by cycle; drop() forgets a cycle (or all)."""

    def __init__(self, download, cap=CAP_BYTES):
        self.download, self.cap, self.lock = download, cap, threading.Lock()
        self.ranges = {}     # url -> [(start, end, bytes)]
        self.files = {}      # url -> bytes (.idx)
        self.pending = {}    # key -> Event
        self.order = []      # cycles, oldest first, for the memory bound
        self.size = 0
        self.n = {"grib_downloaded": 0, "grib_bytes": 0, "grib_hits": 0, "grib_hit_bytes": 0,
                  "idx_downloaded": 0, "idx_bytes": 0, "idx_hits": 0, "dropped_cycles": 0, "peak_bytes": 0}

    @staticmethod
    def cycle_of(url):
        m = CYCLE_RE.search(url)
        return m.group(1) + m.group(2) if m else None

    def _once(self, key, find, fetch, store):
        while True:
            with self.lock:
                got = find()
                if got is not None: return got, True
                ev = self.pending.get(key)
                mine = ev is None
                if mine: ev = self.pending[key] = threading.Event()
            if not mine:
                ev.wait(); continue
            try:
                b = fetch()
                with self.lock: store(b)
                return b, False
            finally:
                with self.lock: self.pending.pop(key, None)
                ev.set()

    def _account(self, url, nbytes):   # caller holds the lock
        c = self.cycle_of(url)
        if c not in self.order: self.order.append(c)
        self.size += nbytes; self.n["peak_bytes"] = max(self.n["peak_bytes"], self.size)
        while self.size > self.cap and len(self.order) > 1:
            self._drop(self.order[0])

    def _drop(self, cycle):   # caller holds the lock
        for d in (self.ranges, self.files):
            for u in [u for u in d if cycle is None or self.cycle_of(u) == cycle]:
                v = d.pop(u); self.size -= sum(len(x[2]) for x in v) if isinstance(v, list) else len(v)
        self.order = [] if cycle is None else [c for c in self.order if c != cycle]
        self.n["dropped_cycles"] += 1

    def drop(self, cycle=None):
        with self.lock: self._drop(cycle)

    def grib(self, url, s, e):
        def find():
            for a, b, blob in self.ranges.get(url, ()):
                if a <= s and e <= b: return blob[s - a:e - a + 1]
            return None
        def store(b):
            self.ranges.setdefault(url, []).append((s, e, b)); self.n["grib_downloaded"] += 1; self.n["grib_bytes"] += len(b)
            self._account(url, len(b))
        b, hit = self._once(("r", url, s, e), find, lambda: self.download(url, (s, e)), store)
        if hit:
            with self.lock: self.n["grib_hits"] += 1; self.n["grib_hit_bytes"] += len(b)
        return b

    def idx(self, url, fetch):
        def store(b):
            self.files[url] = b; self.n["idx_downloaded"] += 1; self.n["idx_bytes"] += len(b); self._account(url, len(b))
        b, hit = self._once(("f", url), lambda: self.files.get(url), fetch, store)
        if hit:
            with self.lock: self.n["idx_hits"] += 1
        return b


def install(cache_cap=CAP_BYTES, raw=None):
    """Route hrrr.http through one SharedCache: NOAA HRRR closed byte ranges and .idx files are shared; everything else
    (bucket listings, open-ended ranges, published manifests and tiles) goes straight to the checked downloader."""
    raw = raw or hrrr.http
    get = checked(raw)
    cache = SharedCache(get, cache_cap)
    def http(url, rng=None, *a, **k):
        noaa = url.startswith(hrrr.BUCKET + "/") and cache.cycle_of(url)
        if noaa and rng and rng[1] is not None: return cache.grib(url, rng[0], rng[1])
        if noaa and not rng and url.endswith(".idx"): return cache.idx(url, lambda: get(url, None, *a, **k))
        return get(url, rng, *a, **k)
    hrrr.http = http
    return cache, raw


def call(main, argv):
    """Run a pipeline main() with this argv; (ok, message). SystemExit 0/None is success."""
    saved = sys.argv
    sys.argv = argv
    try:
        main(); return True, ""
    except SystemExit as e:
        return (e.code in (0, None)), f"exit {e.code}"
    except Exception as e:   # a failed output never stops the other
        return False, f"{type(e).__name__}: {str(e)[:300]}"
    finally:
        sys.argv = saved


def set_mode(pack):
    """conus.py keeps its product in module globals (set by --pack, never reset): put them back between the two builds."""
    conus.PACK, conus.PRODUCT = (True, "conus-v1-packed") if pack else (False, "conus-v1")
    for k in conus.CARRY_STATS: conus.CARRY_STATS[k] = 0


def build_severe(a):
    """The severe packs into the R2 site, from the same download cache, then their spot check against the GRIB. A failure
    removes the folder from the site, so the R2 sync neither uploads nor prunes it (the bucket keeps its previous packs,
    which the pages call stale once they are 12 h old). Never affects the Pages or CONUS R2 outputs."""
    root = os.path.join(a.r2_site, severe_pack.ROOT)
    try:
        now = dt.datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else None
        severe_pack.build(a.r2_site, a.r2_prev, now, a.max_hours)
        severe_pack.spotcheck(a.r2_site)
        return {"ok": True}
    except Exception as e:
        import shutil
        shutil.rmtree(root, ignore_errors=True)
        return {"ok": False, "why": f"{type(e).__name__}: {str(e)[:300]}"}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for side in ("pages", "r2"):
        ap.add_argument(f"--{side}-site", required=True); ap.add_argument(f"--{side}-prev"); ap.add_argument(f"--{side}-published", required=True)
    ap.add_argument("--pages-spotcheck-json"); ap.add_argument("--changed-output"); ap.add_argument("--status")
    ap.add_argument("--now"); ap.add_argument("--max-hours", type=int)
    ap.add_argument("--severe", action="store_true", help="also build the severe ingredient packs (pipeline/severe_pack.py) into the R2 site")
    a = ap.parse_args()
    cache, _ = install()
    common = (["--now", a.now] if a.now else []) + (["--max-hours", str(a.max_hours)] if a.max_hours else [])
    t0, res = time.time(), {}
    for side, pack in (("pages", False), ("r2", True)):
        set_mode(pack)
        argv = ["conus.py", "--site", getattr(a, f"{side}_site"), "--published", getattr(a, f"{side}_published")] + common
        if getattr(a, f"{side}_prev"): argv += ["--prev", getattr(a, f"{side}_prev")]
        if pack: argv.append("--pack")
        elif a.changed_output: argv += ["--changed-output", a.changed_output]
        ok, why = call(conus.main, argv)
        if ok:
            check = ["spotcheck_conus.py", getattr(a, f"{side}_site"), "auto", "6"]
            if side == "pages" and a.pages_spotcheck_json: check += ["--json", a.pages_spotcheck_json]
            ok, why = call(spotcheck_conus.main, check)
            why = why and f"spot check: {why}"
        res[side] = {"ok": ok, **({"why": why} if not ok else {})}
    set_mode(False)
    if a.severe: res["severe"] = build_severe(a)
    cache.drop()   # this poll's cycles are done: nothing is kept past the process
    report = {"outputs": res, "seconds": round(time.time() - t0, 1), "downloads": cache.n}
    print("shared HRRR:", json.dumps(report))
    if a.status:
        with open(a.status, "a") as fp:
            fp.write(f"pages_ok={'true' if res['pages']['ok'] else 'false'}\nr2_ok={'true' if res['r2']['ok'] else 'false'}\n")
            if "severe" in res: fp.write(f"severe_ok={'true' if res['severe']['ok'] else 'false'}\n")
            n = cache.n
            fp.write(f"summary=HRRR one download: {n['grib_downloaded']} GRIB messages ({n['grib_bytes'] / 1e6:.0f} MB) fetched, "
                     f"{n['grib_hits']} served again from the cache ({n['grib_hit_bytes'] / 1e6:.0f} MB not re-downloaded); "
                     f".idx {n['idx_downloaded']} fetched, {n['idx_hits']} reused\n")
    return 0 if all(r["ok"] for k, r in res.items() if k != "severe") else 1   # severe has its own status line


if __name__ == "__main__":
    sys.exit(main())
