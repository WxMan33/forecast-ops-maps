#!/usr/bin/env python3
"""Offline checks for pipeline/shared_hrrr.py (one HRRR download for the Pages and R2 builds). Synthetic data; no network."""
import os, sys, tempfile, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hrrr, conus, spotcheck_conus, shared_hrrr as S  # noqa: E402

n = 0


def ok(cond, msg):
    global n
    if not cond: raise SystemExit(f"not ok - {msg}")
    n += 1


B = hrrr.BUCKET
U1 = f"{B}/hrrr.20261228/conus/hrrr.t18z.wrfsfcf06.grib2"
U2 = f"{B}/hrrr.20261229/conus/hrrr.t00z.wrfsfcf06.grib2"
FILE = bytes(range(256)) * 400


class Fake:
    """Stands in for hrrr.http: serves FILE for any URL, counts calls, can be slow, short, long or failing."""
    def __init__(self): self.calls, self.mode, self.delay, self.lock = [], "ok", 0, threading.Lock()
    def __call__(self, url, rng=None, *a, **k):
        with self.lock: self.calls.append((url, rng))
        time.sleep(self.delay)
        if self.mode == "fail": raise IOError("503 after retries")
        if url.endswith(".idx"): return b"1:0:d=2026122818:TMP:2 m above ground:6 hour fcst:\n"
        if not rng: return b"<ListBucketResult/>"
        s, e = rng; b = FILE[s:] if e is None else FILE[s:e + 1]
        return b[:-1] if self.mode == "short" else (FILE if self.mode == "whole" else b)


def fresh(cap=S.CAP_BYTES):
    f = Fake(); saved = hrrr.http
    cache, _ = S.install(cap, raw=f)
    return f, cache, saved


# 1. one download per message, even when several threads ask at once; later requests and sub-ranges come from the cache
f, c, saved = fresh(); f.delay = 0.2
out = []
ts = [threading.Thread(target=lambda: out.append(hrrr.http(U1, (100, 1099)))) for _ in range(6)]
[t.start() for t in ts]; [t.join() for t in ts]
ok(len(f.calls) == 1 and all(x == FILE[100:1100] for x in out), f"concurrent requests for one message: one download ({len(f.calls)})")
f.delay = 0
ok(hrrr.http(U1, (200, 299)) == FILE[200:300] and len(f.calls) == 1, "a range inside a downloaded message is sliced from it")
ok(hrrr.http(U1, (50, 150)) == FILE[50:151] and len(f.calls) == 2, "a range not inside a downloaded one is downloaded")
ok(c.n["grib_downloaded"] == 2 and c.n["grib_hits"] == 6 and c.n["grib_hit_bytes"] == 5 * 1000 + 100, f"GRIB counters {c.n}")

# 2. .idx files: once per URL, counted apart from GRIB messages; listings, open ranges and other hosts are never cached
hrrr.http(U1 + ".idx"); hrrr.http(U1 + ".idx")
ok(c.n["idx_downloaded"] == 1 and c.n["idx_hits"] == 1 and c.n["grib_downloaded"] == 2, f".idx counted separately {c.n}")
k = len(f.calls)
hrrr.http(f"{B}/?list-type=2&prefix=hrrr.20261228/conus/"); hrrr.http(f"{B}/?list-type=2&prefix=hrrr.20261228/conus/")
hrrr.http(U1, (10, None)); hrrr.http(U1, (10, None))
hrrr.http("https://pub-x.r2.dev/data/conus/index.json"); hrrr.http("https://pub-x.r2.dev/data/conus/index.json")
hrrr.http("https://example.org/hrrr.20261228/conus/hrrr.t18z.wrfsfcf06.grib2", (0, 9)); hrrr.http("https://example.org/hrrr.20261228/conus/hrrr.t18z.wrfsfcf06.grib2", (0, 9))
ok(len(f.calls) == k + 8, "listings, open-ended ranges, published files and other hosts always go to the network")

# 3. replies are checked: a short or whole-file reply to a closed range fails and is not cached; a failure is not cached
for mode in ("short", "whole", "fail"):
    f.mode = mode; k = len(f.calls)
    try: hrrr.http(U2, (0, 99)); raise RuntimeError("accepted")
    except (S.RangeError, IOError) as e: ok(not isinstance(e, RuntimeError), f"{mode} reply refused")
    f.mode = "ok"
    ok(hrrr.http(U2, (0, 99)) == FILE[:100] and len(f.calls) == k + 2, f"after a {mode} reply the next request downloads again")
    c.drop(); f.calls.clear()
hrrr.http = saved

# 4. memory bound: past the cap the oldest cycle is dropped (and re-downloaded if asked again); drop() empties
f, c, saved = fresh(cap=2500)
hrrr.http(U1, (0, 999)); hrrr.http(U1, (1000, 1999)); hrrr.http(U2, (0, 999))
ok(c.size == 1000 and c.order == ["2026122900"] and c.n["dropped_cycles"] == 1 and c.n["peak_bytes"] == 3000, f"oldest cycle dropped past the cap ({c.size}, {c.order})")
k = len(f.calls); hrrr.http(U1, (0, 999))
ok(len(f.calls) == k + 1, "a dropped message is downloaded again")
c.drop(); ok(c.size == 0 and not c.ranges and not c.files and not c.order, "drop() forgets everything")
hrrr.http = saved

# 5. the two builds use conus.py's globals as their own jobs did; failures are per output and never stop the other
S.set_mode(True); conus.CARRY_STATS["http"] = 7
ok(conus.PACK and conus.PRODUCT == "conus-v1-packed", "pack mode")
S.set_mode(False); ok(not conus.PACK and conus.PRODUCT == "conus-v1" and conus.CARRY_STATS == {"local": 0, "http": 0}, "Pages mode and counters reset")
ok(S.call(lambda: None, ["x"]) == (True, ""), "a normal return is success")
ok(S.call(lambda: sys.exit(0), ["x"])[0] and not S.call(lambda: sys.exit(1), ["x"])[0], "exit 0 is success, exit 1 is failure")
ok(not S.call(lambda: 1 / 0, ["x"])[0], "an exception is a failure, not a crash")

saved_main, saved_check, saved_install = conus.main, spotcheck_conus.main, S.install
for pages_fails, r2_check_fails in ((True, False), (False, True), (False, False)):
    seen = []
    def fake_conus():
        seen.append(("build", conus.PACK, list(sys.argv)))
        if pages_fails and not conus.PACK: raise RuntimeError("Pages build failed")
    def fake_check():
        seen.append(("check", list(sys.argv)))
        if r2_check_fails and "r2site" in sys.argv: sys.exit(1)
    conus.main, spotcheck_conus.main = fake_conus, fake_check
    S.install = lambda: (S.SharedCache(lambda u, r: b""), None)
    st = tempfile.mktemp()
    sys.argv = ["shared_hrrr.py", "--pages-site", "pagesite", "--pages-prev", "pp", "--pages-published", "https://pages",
                "--r2-site", "r2site", "--r2-prev", "rp", "--r2-published", "https://r2", "--status", st, "--changed-output", "co"]
    rc = S.main()
    status = dict(l.split("=", 1) for l in open(st).read().splitlines())
    builds = [s for s in seen if s[0] == "build"]
    ok(len(builds) == 2 and builds[0][1] is False and builds[1][1] is True, "the Pages build runs first, then the packed R2 build")
    ok("--changed-output" in builds[0][2] and "--changed-output" not in builds[1][2] and "--pack" in builds[1][2]
       and builds[0][2][builds[0][2].index("--prev") + 1] == "pp" and builds[1][2][builds[1][2].index("--prev") + 1] == "rp",
       "each build gets its own job's arguments")
    ok(status["pages_ok"] == ("false" if pages_fails else "true") and status["r2_ok"] == ("false" if r2_check_fails else "true"),
       f"per-output status {status} (Pages fails {pages_fails}, R2 check fails {r2_check_fails})")
    ok(any(s[0] == "check" and "r2site" in s[1] for s in seen), "the R2 output is built and checked even when the Pages build fails")
    ok(rc == (1 if pages_fails or r2_check_fails else 0) and not conus.PACK, "exit code, and Pages mode restored")
conus.main, spotcheck_conus.main, S.install = saved_main, saved_check, saved_install
print(f"ok - {n} shared HRRR download checks passed")
