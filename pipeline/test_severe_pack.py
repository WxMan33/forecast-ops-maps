#!/usr/bin/env python3
"""Offline checks for pipeline/severe_pack.py (no network): tile coding, quantizing, GRIB identity checks, run planning,
the build on synthetic hours, carrying a run with SHA-256 checks, and the R2 sync's pruning of the new folder."""
import datetime as dt, gzip, json, os, shutil, sys, tempfile
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import severe_pack as sp, r2_sync  # noqa: E402

UTC = dt.timezone.utc
n_ok = 0
def ok(c, m):
    global n_ok
    if not c: raise AssertionError(m)
    n_ok += 1

# --- tile coding: exact round trip, including the missing sentinel, extremes and large jumps
rng = np.random.default_rng(7)
for shape in ((32, 32), (9, 32), (32, 2), (1, 1)):
    a = rng.integers(-32768, 32768, size=shape, dtype=np.int64).astype(np.int16); a.flat[0] = sp.MISS; a.flat[-1] = 32767
    ok(np.array_equal(sp.decode_block(sp.encode_block(a), *shape), a), f"tile coding round trip {shape}")
ok(sp.encode_block(np.zeros((2, 3), np.int16)) == bytes(12), "a flat block codes to zeros")
# the same bytes the browser decoder expects: first value 5 -> zigzag 10; next -1 relative -> zigzag of -6 = 11
ok(sp.encode_block(np.array([[5, -1]], np.int16)) == bytes([10, 11, 0, 0]), "conus-v1 zigzag row differences")

# --- quantize: scale, rounding, NaN -> missing, clipping (never wraps)
q = sp.quantize(np.array([1.04, 1.06, np.nan, 1e9, -1e9]), 0.1)
ok(q.tolist() == [10, 11, sp.MISS, 32767, -32767], f"quantize {q.tolist()}")

# --- GRIB identity: the real keys of HRRR wrfsfc messages pass, near misses fail
def keys(tri, tol, units, first=None, second=None, t1="sfc", t2=255, fh=6, step="instant"):
    return {"discipline": tri[0], "parameterCategory": tri[1], "parameterNumber": tri[2], "typeOfLevel": tol, "units": units, "stepType": step,
            "stepUnits": 1, "startStep": fh, "endStep": fh, "typeOfFirstFixedSurface": t1, "scaledValueOfFirstFixedSurface": first, "scaleFactorOfFirstFixedSurface": 0,
            "typeOfSecondFixedSurface": t2, "scaledValueOfSecondFixedSurface": second, "scaleFactorOfSecondFixedSurface": 0}
hl3 = keys((0, 7, 8), "heightAboveGroundLayer", "m**2 s**-2", 3000, 0, t2=103)      # NCEP writes this layer top first
ok(sp.identity("hlcy3", 6)(hl3), "HLCY 3000-0 m accepted")
ok(not sp.identity("hlcy1", 6)(hl3), "HLCY 3000-0 m is not the 0-1 km field")
ok(not sp.identity("hlcy3", 7)(hl3), "a different forecast hour is refused")
ok(sp.identity("ush6", 6)(keys((0, 2, 15), "heightAboveGroundLayer", "s**-1", 0, 6000, t2=103)), "VUCSH 0-6000 m accepted")
ok(sp.identity("lftx", 6)(keys((0, 7, 10), "isobaricLayer", "K", 50000, 100000, t1="pl", t2=100)), "LFTX 500-1000 mb accepted")
ok(sp.identity("u850", 6)(keys((0, 2, 2), "isobaricInhPa", "m s**-1", 85000, None, t1="pl")), "UGRD 850 mb accepted")
ok(not sp.identity("u850", 6)(keys((0, 2, 2), "isobaricInhPa", "m s**-1", 70000, None, t1="pl")), "UGRD 700 mb is not 850 mb")
ok(not sp.identity("cape", 6)(keys((0, 7, 6), "surface", "J kg**-1", step="avg")), "a non-instant message is refused")
ok(not sp.identity("t2m", 6)(keys((0, 0, 0), "heightAboveGround", "degC", 2, None)), "other units are refused")
ok(sp.identity("frz", 0)(keys((0, 3, 5), "isothermZero", "gpm", 0, None, t1="4", fh=0)), "0C isotherm height at f00 accepted")
ok(len(sp.ORDER) == len(set(sp.ORDER)) and all(u in sp.SPEC and v in sp.SPEC for u, v in sp.WINDS), "field list and wind pairs are consistent")

# --- planning: newest complete run, plus the newest complete 48 h run
c = lambda h, d=29: dt.datetime(2026, 12, d, h, tzinfo=UTC)
full = lambda n: set(range(0, n + 1))
p = sp.plan({c(17): full(18), c(18): full(10), c(12): full(48), c(16): full(18), c(6): full(48)})
ok([(x[0].hour, x[1], x[2]) for x in p] == [(17, 18, "latest"), (12, 48, "extended")], f"plan {p}")
p = sp.plan({c(18): full(48), c(17): full(18)})
ok([(x[0].hour, x[2]) for x in p] == [(18, "latest+extended")], f"a fresh 48 h run is both {p}")
p = sp.plan({c(17): full(18), c(12): full(47)})
ok([x[0].hour for x in p] == [17], "an incomplete 48 h run is not published")
ok(sp.plan({c(17): full(17)}) == [], "no complete run, nothing published")
ok([x[1] for x in sp.plan({c(12): full(3)}, max_hours=3)] == [3], "max-hours limits the run")

# --- build on synthetic hours (read_hour replaced): manifest, tile layout and values, missing field-hours
GRID = {"gridType": "lambert", "Nx": 70, "Ny": 41, "LaDInDegrees": 38.5, "LoVInDegrees": 262.5, "Latin1InDegrees": 38.5, "Latin2InDegrees": 38.5,
        "latitudeOfFirstGridPointInDegrees": 37.0, "longitudeOfFirstGridPointInDegrees": 274.0, "DxInMetres": 3000.0, "DyInMetres": 3000.0,
        "iScansNegatively": 0, "jScansPositively": 1, "jPointsAreConsecutive": 0, "radius": 6371229}
NY, NX = -(-41 // sp.EVERY), -(-70 // sp.EVERY)
def fake_read(cycle, fh):
    out = {}
    for f, name in enumerate(sp.ORDER):
        if name == "cape" and fh == 1: continue            # absent from the index
        a = (np.arange(NY * NX).reshape(NY, NX) + 100 * f + 7 * fh).astype(np.int16); out[name] = a
    return out, dict(GRID), [], (["cape"] if fh == 1 else [])
real_read = sp.read_hour; sp.read_hour = fake_read
tmp = tempfile.mkdtemp()
try:
    idx = sp.build(os.path.join(tmp, "a"), avail={c(12): full(2), c(13): full(2)}, max_hours=2, now=c(14), log=lambda *_: None)
    ok([r["id"] for r in idx["runs"]] == ["2026122913", "2026122912"], f"index runs {[r['id'] for r in idx['runs']]}")
    run = idx["runs"][1]; d = os.path.join(tmp, "a", run["path"]); man = json.load(open(os.path.join(d, "manifest.json")))
    ok(man["product"] == "severe-pack-v1" and man["nx"] == NX and man["ny"] == NY and man["tilesX"] == -(-NX // sp.TILE) and man["tilesY"] == -(-NY // sp.TILE), "manifest grid and tiles")
    ok(man["missing"] == {"cape": [1]}, f"missing field-hours listed {man['missing']}")
    ok(run["path"].startswith("data/conus/severe-hrrr/") and run["status"] == "complete", "published under data/conus/severe-hrrr/")
    tx, ty = 0, 0; nx, ny = min(sp.TILE, NX), min(sp.TILE, NY); raw = gzip.decompress(open(os.path.join(d, "t_0_0.bin.gz"), "rb").read())
    nh = len(man["hours"]); nb = 2 * nx * ny
    ok(len(raw) == len(sp.ORDER) * nh * nb, "tile holds every field x hour block")
    f = sp.ORDER.index("hlcy3"); blk = sp.decode_block(raw[(f * nh + 2) * nb:(f * nh + 3) * nb], ny, nx)
    ok(int(blk[3, 5]) == 3 * NX + 5 + 100 * f + 14, "field hlcy3, hour 2, cell (5,3) decodes to its value")
    f = sp.ORDER.index("cape"); blk = sp.decode_block(raw[(f * nh + 1) * nb:(f * nh + 2) * nb], ny, nx)
    ok(bool((blk == sp.MISS).all()), "a missing field-hour is all missing, never zero")
    ok(man["grid"]["x0"] is not None and man["windsGridRelative"] is True and ["u850", "v850"] in man["winds"], "grid origin and wind pairs recorded")

    # carry: an unchanged run is copied; a tampered tile forces a rebuild
    calls = []
    def counting(cycle, fh): calls.append(fh); return fake_read(cycle, fh)
    sp.read_hour = counting
    sp.build(os.path.join(tmp, "b"), prev=os.path.join(tmp, "a"), avail={c(12): full(2), c(13): full(2)}, max_hours=2, now=c(14), log=lambda *_: None)
    ok(calls == [], "both runs carried from the previous build, nothing downloaded")
    with open(os.path.join(tmp, "b", run["path"], "t_0_0.bin.gz"), "r+b") as fp: fp.seek(20); fp.write(b"\x00\x01")
    sp.build(os.path.join(tmp, "c"), prev=os.path.join(tmp, "b"), avail={c(12): full(2), c(13): full(2)}, max_hours=2, now=c(14), log=lambda *_: None)
    ok(sorted(calls) == [0, 1, 2], f"a tile that fails its SHA-256 is rebuilt, the other run carried ({calls})")

    # every hour missing every field: refused, nothing published
    sp.read_hour = lambda cycle, fh: ({}, dict(GRID), [], list(sp.ORDER))
    try:
        sp.build(os.path.join(tmp, "d"), avail={c(12): full(1)}, max_hours=1, now=c(14), log=lambda *_: None); ok(False, "empty run published")
    except RuntimeError as e:
        ok("no field present" in str(e), "an empty run is refused")

    # R2 sync: the new folder is pruned only of runs the fresh index drops, and its index is never deleted
    site = os.path.join(tmp, "a")
    existing = {"data/conus/severe-hrrr/2026122906/severe-pack-v1/t_0_0.bin.gz": 10, "data/conus/severe-hrrr/index.json": (5, "x"),
                f"{run['path']}/t_0_0.bin.gz": os.path.getsize(os.path.join(d, "t_0_0.bin.gz")), "data/conus/hrrr/2026122900/conus-v1/x.bin.gz": 3}
    up, de, ke = r2_sync.plan(site, existing)
    ok(de == ["data/conus/severe-hrrr/2026122906/severe-pack-v1/t_0_0.bin.gz"], f"only the dropped severe run is deleted ({de})")
    ok(f"{run['path']}/t_0_0.bin.gz" in ke, "an unchanged tile is not uploaded again")
    ok(any(u[0] == "data/conus/severe-hrrr/index.json" and u[3] == "no-cache" for u in up), "the index is uploaded no-cache")
    shutil.rmtree(os.path.join(site, "data", "conus", "severe-hrrr"))
    up, de, ke = r2_sync.plan(site, {k: v for k, v in existing.items() if not k.endswith("/index.json")})   # without the index key, so the delete guard is not what saves it
    ok(not any(k.startswith("data/conus/severe-hrrr/") for k in de), "a failed build (no index) prunes nothing")
    # inside the shared HRRR job: a failed severe build or spot check removes its folder and reports severe_ok=false only
    import shared_hrrr, types
    real_build, real_spot = sp.build, sp.spotcheck
    a = types.SimpleNamespace(r2_site=os.path.join(tmp, "e"), r2_prev=None, now="2026-12-29T14:00:00Z", max_hours=2)
    def half_build(site, *args, **kw): os.makedirs(os.path.join(site, sp.ROOT, "x"), exist_ok=True); raise RuntimeError("boom")
    sp.build = half_build
    r = shared_hrrr.build_severe(a)
    ok(r["ok"] is False and "boom" in r["why"] and not os.path.exists(os.path.join(tmp, "e", sp.ROOT)), "a failed build leaves no severe folder to upload")
    sp.build = lambda site, *args, **kw: os.makedirs(os.path.join(site, sp.ROOT), exist_ok=True)
    def bad_spot(site): raise RuntimeError("spot check CVG cape: packed 1 vs GRIB 900")
    sp.spotcheck = bad_spot
    r = shared_hrrr.build_severe(a)
    ok(r["ok"] is False and not os.path.exists(os.path.join(tmp, "e", sp.ROOT)), "a failed spot check leaves no severe folder to upload")
    sp.spotcheck = lambda site: 18
    ok(shared_hrrr.build_severe(a) == {"ok": True}, "build plus spot check: severe_ok")
    sp.build, sp.spotcheck = real_build, real_spot
finally:
    sp.read_hour = real_read; shutil.rmtree(tmp, ignore_errors=True)

# --- hrrr.yml: a failing severe self-test skips only the severe packs; the HRRR build still runs (the real step script,
# with `python` replaced by a stub that records each call)
import re, subprocess
def conus_step():
    lines = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".github", "workflows", "hrrr.yml")).read().splitlines()
    k = next(i for i, l in enumerate(lines) if l.strip() == "id: conus")
    k = next(i for i in range(k, len(lines)) if lines[i].strip() == "run: |")
    ind = len(lines[k]) - len(lines[k].lstrip()); body = []
    for l in lines[k + 1:]:
        if l.strip() and len(l) - len(l.lstrip()) <= ind: break
        body.append(l[ind + 2:])
    return "\n".join(body)
step = conus_step()
for severe_fails in (False, True):
    d = tempfile.mkdtemp()
    try:
        os.makedirs(os.path.join(d, "bin"))
        with open(os.path.join(d, "bin", "python"), "w") as fp:
            fp.write('#!/bin/bash\necho "$*" >> "$CALLS"\n'
                     'case "$1" in *test_severe_pack.py) exit $SEVERE_FAILS;; *shared_hrrr.py) echo pages_ok=true >> "$GITHUB_OUTPUT"; echo r2_ok=true >> "$GITHUB_OUTPUT";; esac\nexit 0\n')
        os.chmod(os.path.join(d, "bin", "python"), 0o755)
        env = {**os.environ, "PATH": os.path.join(d, "bin") + ":" + os.environ["PATH"], "CALLS": os.path.join(d, "calls"), "GITHUB_OUTPUT": os.path.join(d, "out"),
               "GITHUB_STEP_SUMMARY": os.path.join(d, "sum"), "R2_PUBLIC_URL": "https://r2.example", "SEVERE_FAILS": "1" if severe_fails else "0"}
        r = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step], cwd=d, env=env, capture_output=True, text=True)
        calls = open(os.path.join(d, "calls")).read().splitlines(); out = open(os.path.join(d, "out")).read()
        shared = [c for c in calls if c.split()[0].endswith("/shared_hrrr.py")]
        ok(r.returncode == 0 and len(shared) == 1, f"the HRRR build runs (severe test fails: {severe_fails}): rc {r.returncode} {calls} {r.stdout[-300:]} {r.stderr[-300:]}")
        ok(("--severe" in shared[0].split()) == (not severe_fails), f"--severe only when its self-test passed ({severe_fails})")
        ok(("severe_ok=false" in out) == severe_fails, "a failed severe self-test reports severe_ok=false")
    finally:
        shutil.rmtree(d, ignore_errors=True)

print(f"ok - {n_ok} severe pack checks passed")
