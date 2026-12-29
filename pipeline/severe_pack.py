#!/usr/bin/env python3
"""HRRR severe-weather ingredient packs (severe-pack-v1) for Forecast Ops' Severe and Storm timing pages.

These pages used to take model soundings from Open-Meteo. This publishes the same ingredients from NOAA's own HRRR wrfsfc
files (public domain), for any CONUS venue: every field the old panels used, on a coarse copy of HRRR's own Lambert grid
(every EVERY-th native cell, picked, never averaged or resampled), cut into TILE x TILE-cell regional tiles. One tile file
holds every field and every forecast hour of its region, so a page reads one manifest and one tile per run
(forecast-ops assets/model-pack.js reads it; the format is described there).

Every message is chosen from the .idx by name/level/step, downloaded by byte range and CONFIRMED from its own GRIB keys
(discipline/category/number, level type and surfaces, instant at the forecast hour, units) before a value is used
(fields._get). A message that is absent or does not match leaves that field-hour missing (listed in the manifest); nothing
is filled. Only complete runs are published. Retained: the newest complete run and the newest complete 48 h run.

Output (under --site): data/conus/severe-hrrr/index.json and data/conus/severe-hrrr/<YYYYMMDDHH>/severe-pack-v1/
{manifest.json, t_TX_TY.bin.gz}. Runs already built are copied from --prev after a SHA-256 check of every tile.

Usage: python pipeline/severe_pack.py --site _r2h [--prev _r2h_prev] [--now ISO] [--max-hours N] [--workers 6] [--spotcheck]
"""
import argparse, concurrent.futures as cf, datetime as dt, gzip, hashlib, json, math, os, shutil, sys, time
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hrrr, conus  # noqa: E402
import fields as FX  # noqa: E402

PRODUCT, SLUG = "severe-pack-v1", "severe-hrrr"
EVERY, TILE, MISS = 4, 32, hrrr.MISS16
ROOT = os.path.join("data", "conus", SLUG)
ATTRIBUTION = ("NOAA/NCEP HRRR via NOAA Open Data Dissemination (AWS), public domain. Every 4th native grid cell, values unchanged "
               "except for units and rounding. Packed by Forecast Ops. Model guidance, not an official forecast; not endorsed by NOAA.")

K2C = lambda v: v - 273.15
SAME = lambda v: v
# name: (idx var, idx level, (discipline, category, number), typeOfLevel, surfaces (first, second) in metres/Pa or None,
#        GRIB units, convert to stored units, scale (stored integer x scale = value), units shown)
SPEC = {
    "cape":  ("CAPE", "surface", (0, 7, 6), "surface", None, "J kg**-1", SAME, 1, "J/kg"),
    "cin":   ("CIN", "surface", (0, 7, 7), "surface", None, "J kg**-1", SAME, 1, "J/kg"),
    "t2m":   ("TMP", "2 m above ground", (0, 0, 0), "heightAboveGround", (2, None), "K", K2C, 0.1, "degC"),
    "d2m":   ("DPT", "2 m above ground", (0, 0, 6), "heightAboveGround", (2, None), "K", K2C, 0.1, "degC"),
    "u10":   ("UGRD", "10 m above ground", (0, 2, 2), "heightAboveGround", (10, None), "m s**-1", SAME, 0.1, "m/s"),
    "v10":   ("VGRD", "10 m above ground", (0, 2, 3), "heightAboveGround", (10, None), "m s**-1", SAME, 0.1, "m/s"),
    "u80":   ("UGRD", "80 m above ground", (0, 2, 2), "heightAboveGround", (80, None), "m s**-1", SAME, 0.1, "m/s"),
    "v80":   ("VGRD", "80 m above ground", (0, 2, 3), "heightAboveGround", (80, None), "m s**-1", SAME, 0.1, "m/s"),
    "hlcy1": ("HLCY", "1000-0 m above ground", (0, 7, 8), "heightAboveGroundLayer", (0, 1000), "m**2 s**-2", SAME, 1, "m2/s2"),
    "hlcy3": ("HLCY", "3000-0 m above ground", (0, 7, 8), "heightAboveGroundLayer", (0, 3000), "m**2 s**-2", SAME, 1, "m2/s2"),
    # NCEP posts bulk shear (vector wind difference, m/s) as parameters 2/15 and 2/16; eccodes' table names their unit s**-1
    "ush1":  ("VUCSH", "0-1000 m above ground", (0, 2, 15), "heightAboveGroundLayer", (0, 1000), "s**-1", SAME, 0.1, "m/s"),
    "vsh1":  ("VVCSH", "0-1000 m above ground", (0, 2, 16), "heightAboveGroundLayer", (0, 1000), "s**-1", SAME, 0.1, "m/s"),
    "ush6":  ("VUCSH", "0-6000 m above ground", (0, 2, 15), "heightAboveGroundLayer", (0, 6000), "s**-1", SAME, 0.1, "m/s"),
    "vsh6":  ("VVCSH", "0-6000 m above ground", (0, 2, 16), "heightAboveGroundLayer", (0, 6000), "s**-1", SAME, 0.1, "m/s"),
    "ustm":  ("USTM", "0-6000 m above ground", (0, 2, 27), "heightAboveGroundLayer", (0, 6000), "m s**-1", SAME, 0.1, "m/s"),
    "vstm":  ("VSTM", "0-6000 m above ground", (0, 2, 28), "heightAboveGroundLayer", (0, 6000), "m s**-1", SAME, 0.1, "m/s"),
    "frz":   ("HGT", "0C isotherm", (0, 3, 5), "isothermZero", None, "gpm", SAME, 1, "m MSL"),
    "lftx":  ("LFTX", "500-1000 mb", (0, 7, 10), "isobaricLayer", (50000, 100000), "K", SAME, 0.1, "K"),
    "prate": ("PRATE", "surface", (0, 1, 7), "surface", None, "kg m**-2 s**-1", lambda v: v * 3600, 0.01, "mm/h"),
    "orog":  ("HGT", "surface", (0, 3, 5), "surface", None, "m", SAME, 1, "m MSL"),
}
for p in (1000, 925, 850, 700, 500, 300, 250):
    SPEC[f"u{p}"] = ("UGRD", f"{p} mb", (0, 2, 2), "isobaricInhPa", (p * 100, None), "m s**-1", SAME, 0.1, "m/s")
    SPEC[f"v{p}"] = ("VGRD", f"{p} mb", (0, 2, 3), "isobaricInhPa", (p * 100, None), "m s**-1", SAME, 0.1, "m/s")
for p in (1000, 925, 850, 700, 500):
    SPEC[f"t{p}"] = ("TMP", f"{p} mb", (0, 0, 0), "isobaricInhPa", (p * 100, None), "K", K2C, 0.1, "degC")
for p in (1000, 850, 700, 500):
    SPEC[f"z{p}"] = ("HGT", f"{p} mb", (0, 3, 5), "isobaricInhPa", (p * 100, None), "gpm", SAME, 1, "m MSL")
ORDER = list(SPEC)
WINDS = [["u10", "v10"], ["u80", "v80"], ["ush1", "vsh1"], ["ush6", "vsh6"], ["ustm", "vstm"]] + [[f"u{p}", f"v{p}"] for p in (1000, 925, 850, 700, 500, 300, 250)]


def surfaces(k):
    """(first, second) fixed-surface values in SI units, sorted for layers (NCEP writes some layers top first)."""
    def val(n):
        v, f = k.get(f"scaledValueOf{n}FixedSurface"), k.get(f"scaleFactorOf{n}FixedSurface")
        return None if v is None or k.get(f"typeOf{n}FixedSurface") in (255, None) or v < 0 else v / 10 ** (f or 0)
    a, b = val("First"), val("Second")
    return (a, b) if b is None else tuple(sorted((a, b)))


def identity(name, fh):
    """The GRIB-key check for one field at one forecast hour."""
    _, _, tri, tol, surf, units, *_ = SPEC[name]
    def check(k):
        return (FX._param(k, *tri) and k["typeOfLevel"] == tol and FX._instant(k, fh) and k["units"] == units
                and (surf is None or surfaces(k) == tuple(surf)))
    return check


SURF_KEYS = ("typeOfFirstFixedSurface", "scaledValueOfFirstFixedSurface", "scaleFactorOfFirstFixedSurface",
             "typeOfSecondFixedSurface", "scaledValueOfSecondFixedSurface", "scaleFactorOfSecondFixedSurface")


def decode(buf):
    """fields.decode plus the fixed-surface keys this product checks."""
    from eccodes import codes_new_from_message, codes_get, codes_release
    k, v = FX.decode(buf)
    g = codes_new_from_message(buf)
    try:
        for n in SURF_KEYS:
            try: k[n] = codes_get(g, n)
            except Exception: k[n] = None
    finally:
        codes_release(g)
    return k, v


def quantize(v, scale):
    """display values -> int16 stored units; NaN (GRIB missing) -> MISS; out of range is clipped to the largest value."""
    q = np.round(np.asarray(v, dtype=np.float64) / scale)
    out = np.clip(np.nan_to_num(q, nan=0), -32767, 32767).astype(np.int16)
    out[np.isnan(q)] = MISS
    return out


def encode_block(a):
    """conus-v1 tile encoding: row differences mod 2^16 as signed, zigzag, [low bytes][high bytes] (decoded by
    MapsConusCore.decodeTile)."""
    a = np.asarray(a, dtype=np.int16).astype(np.int32)
    d = np.diff(a, axis=1, prepend=0) & 0xFFFF
    d = np.where(d >= 0x8000, d - 0x10000, d)
    z = ((d << 1) ^ (d >> 15)) & 0xFFFF
    z = z.astype(np.uint16).ravel()
    return (z & 0xFF).astype(np.uint8).tobytes() + (z >> 8).astype(np.uint8).tobytes()


def decode_block(b, ny, nx):
    """Inverse of encode_block (for the checks)."""
    n = ny * nx; raw = np.frombuffer(b, dtype=np.uint8)
    z = raw[:n].astype(np.int64) | (raw[n:2 * n].astype(np.int64) << 8)
    d = (z >> 1) ^ -(z & 1)
    return (np.cumsum(d.reshape(ny, nx), axis=1) & 0xFFFF).astype(np.uint16).view(np.int16)


def n_hours(cycle, max_hours=None):
    n = 48 if cycle.hour in hrrr.EXTENDED else 18
    return min(n, max_hours) if max_hours else n


def plan(avail, max_hours=None):
    """[(cycle, n, role)]: the newest complete run, and the newest complete 48 h run when that is another run."""
    ok = sorted((c for c, h in avail.items() if set(range(0, n_hours(c, max_hours) + 1)) <= set(h)), reverse=True)
    if not ok: return []
    out = [(ok[0], n_hours(ok[0], max_hours), "latest")]
    ext = next((c for c in ok if c.hour in hrrr.EXTENDED), None)
    if ext is not None and ext != ok[0]: out.append((ext, n_hours(ext, max_hours), "extended"))
    elif ext == ok[0]: out[0] = (ok[0], out[0][1], "latest+extended")
    return out


def url_of(cycle, fh): return f"{hrrr.BUCKET}/hrrr.{cycle:%Y%m%d}/conus/hrrr.t{cycle:%H}z.wrfsfcf{fh:02d}.grib2"


def read_hour(cycle, fh):
    """{name: coarse int16 [NY, NX]} for one forecast hour, plus the grid keys, sources and missing names."""
    url = url_of(cycle, fh); rows = hrrr.idx_rows(url); step = f"{fh} hour fcst" if fh else "anl"
    out, src, missing, grid = {}, [], [], None
    for name in ORDER:
        var, level, *_ = SPEC[name]; conv, scale = SPEC[name][6], SPEC[name][7]
        cand = [r for r in rows if r["var"] == var and r["level"] == level and r["step"] == step and not r.get("extra")]
        if not cand: missing.append(name); continue
        r = cand[0]; buf = hrrr.http(url, (r["start"], r["end"])); k, v = decode(buf)
        if not identity(name, fh)(k): missing.append(name); continue
        g = {x: k[x] for x in hrrr.GRID_KEYS}
        if grid is None: grid = g
        elif g != grid: raise RuntimeError(f"f{fh:02d} {name}: grid differs within the hour")
        out[name] = quantize(conv(v[::EVERY, ::EVERY]), scale)
        src.append({"fh": fh, "field": name, "idx": f"{var}:{level}:{step}", "range": [r["start"], r["end"]], "sha256": hashlib.sha256(buf).hexdigest()})
    return out, grid, src, missing


def build_run(cycle, n, out_dir, workers=6, log=print):
    """Download, check and pack one complete run; returns its manifest."""
    t0 = time.time(); hours = list(range(0, n + 1)); res = {}
    with cf.ThreadPoolExecutor(workers) as ex:
        for fh, r in zip(hours, ex.map(lambda fh: read_hour(cycle, fh), hours)): res[fh] = r
    grids = {json.dumps(r[1], sort_keys=True) for r in res.values() if r[1]}
    if len(grids) != 1: raise RuntimeError(f"{cycle:%Y%m%d%H}: {len(grids)} different grids in the run")
    gk = json.loads(grids.pop()); grid = conus.grid_of(gk)
    NY, NX = math.ceil(grid["ny"] / EVERY), math.ceil(grid["nx"] / EVERY)
    cube = np.full((len(ORDER), len(hours), NY, NX), MISS, dtype=np.int16); missing = {}
    for h, fh in enumerate(hours):
        got, _, _, miss = res[fh]
        for f, name in enumerate(ORDER):
            if name in got:
                if got[name].shape != (NY, NX): raise RuntimeError(f"f{fh:02d} {name}: shape {got[name].shape} != {(NY, NX)}")
                cube[f, h] = got[name]
        for name in miss: missing.setdefault(name, []).append(fh)
    if all(len(missing.get(nm, [])) == len(hours) for nm in ORDER): raise RuntimeError("no field present in any hour")
    os.makedirs(out_dir, exist_ok=True)
    tx_n, ty_n, tiles = math.ceil(NX / TILE), math.ceil(NY / TILE), {}
    for ty in range(ty_n):
        for tx in range(tx_n):
            blk = cube[:, :, ty * TILE:(ty + 1) * TILE, tx * TILE:(tx + 1) * TILE]
            raw = b"".join(encode_block(blk[f, h]) for f in range(len(ORDER)) for h in range(len(hours)))
            z = gzip.compress(raw, 9, mtime=0); name = f"t_{tx}_{ty}.bin.gz"
            with open(os.path.join(out_dir, name), "wb") as fp: fp.write(z)
            tiles[name] = [len(z), hashlib.sha256(z).hexdigest()]
    man = {"schema": 1, "product": PRODUCT, "model": "HRRR", "cycle": f"{cycle:%Y-%m-%dT%H:00:00Z}", "hours": hours,
           "grid": {"projection": "lambert_conformal_conic (GRIB2 template 3.30)", **grid}, "every": EVERY, "nx": NX, "ny": NY,
           "tile": TILE, "tilesX": tx_n, "tilesY": ty_n, "order": ORDER,
           "fields": {nm: {"scale": SPEC[nm][7], "units": SPEC[nm][8], "grib": f"{SPEC[nm][0]}:{SPEC[nm][1]}"} for nm in ORDER},
           "winds": WINDS, "windsGridRelative": True, "missing": {k: v for k, v in sorted(missing.items())},
           "tiles": tiles, "bytes": sum(v[0] for v in tiles.values()), "builtAt": f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ}",
           "sources": [s for fh in hours for s in res[fh][2]], "attribution": ATTRIBUTION}
    with open(os.path.join(out_dir, "manifest.json"), "w") as fp: json.dump(man, fp, separators=(",", ":"))
    log(f"severe pack {cycle:%Y%m%d%H}: {len(hours)} h, {len(ORDER)} fields, {NX}x{NY} cells, {len(tiles)} tiles, "
        f"{man['bytes'] / 1e6:.1f} MB, missing {sum(len(v) for v in missing.values())} field-hours, {time.time() - t0:.0f} s")
    return man


def carry(prev_dir, out_dir):
    """Copy an already-built run from the previous build if every tile matches its recorded SHA-256; else None."""
    mp = os.path.join(prev_dir, "manifest.json")
    if not os.path.exists(mp): return None
    with open(mp) as fp: man = json.load(fp)
    if man.get("product") != PRODUCT or man.get("order") != ORDER: return None
    for name, (size, sha) in man["tiles"].items():
        p = os.path.join(prev_dir, name)
        if not os.path.exists(p) or os.path.getsize(p) != size: return None
        with open(p, "rb") as fp:
            if hashlib.sha256(fp.read()).hexdigest() != sha: return None
    shutil.copytree(prev_dir, out_dir, dirs_exist_ok=True)
    return man


def build(site, prev=None, now=None, max_hours=None, workers=6, avail=None, log=print):
    """Build the retained runs into site/ROOT and write its index; returns the index."""
    now = now or dt.datetime.now(dt.timezone.utc)
    runs = plan(avail if avail is not None else hrrr.available(now), max_hours)
    if not runs: raise RuntimeError("no complete HRRR run")
    root = os.path.join(site, ROOT); os.makedirs(root, exist_ok=True); out = []
    for cycle, n, role in runs:
        rel = f"{ROOT}/{cycle:%Y%m%d%H}/{PRODUCT}".replace(os.sep, "/"); d = os.path.join(site, rel)
        man = carry(os.path.join(prev, rel), d) if prev else None
        if man is not None and man["hours"] != list(range(0, n + 1)): man = None; shutil.rmtree(d, ignore_errors=True)
        how = "carried"
        if man is None: man = build_run(cycle, n, d, workers, log); how = "built"
        log(f"severe pack {cycle:%Y%m%d%H} {role}: {how}")
        out.append({"id": f"{cycle:%Y%m%d%H}", "cycle": man["cycle"], "role": role, "status": "complete", "hours": man["hours"], "path": rel, "bytes": man["bytes"]})
    idx = {"schema": 1, "product": PRODUCT, "model": "HRRR", "generatedAt": f"{now:%Y-%m-%dT%H:%M:%SZ}", "runs": out, "attribution": ATTRIBUTION}
    with open(os.path.join(root, "index.json"), "w") as fp: json.dump(idx, fp, indent=1)
    return idx


SPOT = [("CVG", 39.0446, -84.6723), ("Denver", 39.7392, -104.9903), ("Phoenix", 33.4484, -112.074)]


def spotcheck(site, fh=6, names=("cape", "hlcy1", "ush6", "t500", "frz", "u850"), log=print):
    """Against the GRIB itself, for the newest run: at each public test point the packed value equals the GRIB value at the
    native cell the coarse cell stands for, and that cell (eccodes' own latitude/longitude) is within half a coarse
    diagonal of the point. Returns the number of comparisons; raises on any mismatch."""
    from eccodes import codes_new_from_message, codes_get, codes_get_array, codes_release
    with open(os.path.join(site, ROOT, "index.json")) as fp: run = json.load(fp)["runs"][0]
    d = os.path.join(site, run["path"])
    with open(os.path.join(d, "manifest.json")) as fp: man = json.load(fp)
    cycle = dt.datetime.strptime(run["id"], "%Y%m%d%H").replace(tzinfo=dt.timezone.utc)
    fh = min(fh, max(man["hours"])); h = man["hours"].index(fh); url = url_of(cycle, fh); rows = hrrr.idx_rows(url); step = f"{fh} hour fcst" if fh else "anl"
    g = man["grid"]; fwd = hrrr.lcc(g); n = 0; tol = EVERY * g["DxInMetres"] / 1000 * math.sqrt(2) / 2 + 0.05
    for label, la, lo in SPOT:
        x, y = fwd(la, lo); ci = int(round((x - g["x0"]) / g["DxInMetres"] / EVERY)); cj = int(round((y - g["y0"]) / g["DyInMetres"] / EVERY))
        tx, ty = ci // TILE, cj // TILE; nx = min(TILE, man["nx"] - tx * TILE); ny = min(TILE, man["ny"] - ty * TILE)
        with open(os.path.join(d, f"t_{tx}_{ty}.bin.gz"), "rb") as fp: raw = gzip.decompress(fp.read())
        nb = 2 * nx * ny
        for name in names:
            f = ORDER.index(name); k0 = (f * len(man["hours"]) + h) * nb
            got = int(decode_block(raw[k0:k0 + nb], ny, nx)[cj - ty * TILE, ci - tx * TILE])
            var, level = SPEC[name][0], SPEC[name][1]
            r = next(r for r in rows if r["var"] == var and r["level"] == level and r["step"] == step and not r.get("extra"))
            buf = hrrr.http(url, (r["start"], r["end"])); k, v = decode(buf)
            if not identity(name, fh)(k): raise RuntimeError(f"spot check {label} {name}: GRIB identity")
            want = float(SPEC[name][6](v[cj * EVERY, ci * EVERY]))
            if got == MISS or abs(got * SPEC[name][7] - want) > SPEC[name][7] / 2 + 1e-6:
                raise RuntimeError(f"spot check {label} {name} f{fh:02d}: packed {got} x {SPEC[name][7]} vs GRIB {want}")
            if name == names[0]:
                gg = codes_new_from_message(buf)
                try:
                    lats = codes_get_array(gg, "latitudes").reshape(codes_get(gg, "Ny"), codes_get(gg, "Nx")); lons = codes_get_array(gg, "longitudes").reshape(lats.shape)
                finally: codes_release(gg)
                cla, clo = float(lats[cj * EVERY, ci * EVERY]), float(((lons[cj * EVERY, ci * EVERY] + 180) % 360) - 180)
                dist = 2 * 6371.229 * math.asin(math.sqrt(math.sin(math.radians(cla - la) / 2) ** 2 + math.cos(math.radians(la)) * math.cos(math.radians(cla)) * math.sin(math.radians(clo - lo) / 2) ** 2))
                if dist > tol: raise RuntimeError(f"spot check {label}: coarse cell is {dist:.1f} km away (limit {tol:.1f})")
            n += 1
    log(f"severe pack spot check: {n} values at {len(SPOT)} points match the GRIB (run {run['id']} f{fh:02d})")
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", required=True); ap.add_argument("--prev"); ap.add_argument("--now"); ap.add_argument("--max-hours", type=int)
    ap.add_argument("--workers", type=int, default=6); ap.add_argument("--spotcheck", action="store_true", help="check the newest run against the GRIB after building")
    a = ap.parse_args()
    now = dt.datetime.fromisoformat(a.now.replace("Z", "+00:00")) if a.now else None
    idx = build(a.site, a.prev, now, a.max_hours, a.workers)
    print("severe pack:", json.dumps({"runs": [(r["id"], r["role"], r["bytes"]) for r in idx["runs"]]}))
    if a.spotcheck: spotcheck(a.site)


if __name__ == "__main__":
    main()
