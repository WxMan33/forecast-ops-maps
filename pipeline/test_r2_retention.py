#!/usr/bin/env python3
"""Offline checks for pipeline/r2_retention.py and the delete guard in pipeline/r2_sync.py (no network, no R2)."""
import json, os, subprocess, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import r2_retention as R, r2_sync

n = 0
def ok(c, m):
    global n
    if not c: sys.exit(f"not ok - {m}")
    n += 1

cf = lambda *ps, enabled=True: {"rules": [{"id": f"r{i}", "enabled": enabled, "conditions": ({"prefix": p} if p is not None else {}),
                                            "deleteObjectsTransition": {"condition": {"type": "Age", "maxAge": 604800}}} for i, p in enumerate(ps)]}
s3 = lambda *filters: {"Rules": [{"ID": f"s{i}", "Status": "Enabled", **f, "Expiration": {"Days": 7}} for i, f in enumerate(filters)]}

# --- every object kind the buckets hold today, plus the keep/runs layout of the point files ---
PROTECTED = ["data/conus/index.json", "data/conus/hrrr/2026122900/conus-v1-packed/manifest.json",
             "data/conus/hrrr/2026122900/conus-v1-packed/t2m/f06.pack", "data/conus/nbm/index.json",
             "data/conus/nbm/2026122900/conus-v1-packed/manifest.json", "data/conus/rrfs/index.json",
             "data/conus/ecmwf/index.json", "data/conus/ecmwf/2026122812/conus-v1-packed/gust/f024.pack",
             "data/keep/points/hrrr-sites/latest.json", "data/keep/points/hrrr-sites/last-good-a.json",
             "data/keep/points/index.json", "index.json", "data/index.json"]
RUNS = ["data/runs/points/hrrr-sites/20261229T0000Z.json", "data/runs/conus/hrrr/2026122900/t2m/f06.pack"]

ok(all(R.protected(k) for k in PROTECTED) and not any(R.protected(k) for k in RUNS), "everything outside data/runs/ is protected")

# --- the proof: a rule at ANY prefix of ANY protected key is refused, so no accepted rule can ever reach one ---
prefixes = sorted({k[:i] for k in PROTECTED for i in range(len(k) + 1)})
refused = [p for p in prefixes if R.check_rules(cf(p))]
ok(refused == prefixes, f"every one of the {len(prefixes)} prefixes of a protected key is refused: {sorted(set(prefixes) - set(refused))[:5]}")
ok(all(R.check_rules(s3({"Filter": {"Prefix": p}})) for p in prefixes), "the same in S3 form")

# --- accepted rules reach only data/runs/ ---
SAFE = [cf("data/runs/"), cf("data/runs/points/"), cf("data/runs/conus/hrrr/"), s3({"Filter": {"Prefix": "data/runs/"}}),
        s3({"Filter": {"And": {"Prefix": "data/runs/points/", "Tags": [{"Key": "k", "Value": "v"}]}}}), s3({"Prefix": "data/runs/x/"})]
for d in SAFE:
    ok(R.check_rules(d) == [], f"accepted: {R.rule_prefixes(d)}")
    ok(not any(R.eligible(k, d) for k in PROTECTED), f"{R.rule_prefixes(d)} can reach no protected key")
ok(R.eligible(RUNS[0], cf("data/runs/")), "a data/runs/ rule does reach run files")

# --- refused: the obvious mistakes, in both forms, enabled or not ---
UNSAFE = {"whole bucket (no prefix)": cf(None), "empty prefix": cf(""), "data/": cf("data/"), "data/conus/": cf("data/conus/"),
          "one model": cf("data/conus/hrrr/"), "keep/": cf("data/keep/"), "no trailing slash": cf("data/runs"),
          "a sibling of runs/": cf("data/runs-old/"), "disabled but unsafe": cf("data/conus/", enabled=False),
          "one safe, one unsafe": cf("data/runs/", "data/"), "S3 no filter": s3({}), "S3 tag only": s3({"Filter": {"Tag": {"Key": "k", "Value": "v"}}}),
          "S3 And without prefix": s3({"Filter": {"And": {"ObjectSizeGreaterThan": 1}}}), "S3 legacy prefix": s3({"Prefix": "data/conus/"})}
for why, d in UNSAFE.items():
    ok(R.check_rules(d), f"refused: {why}")
ok(R.check_rules({}) == [], "no rules at all is safe")
try: R.rule_prefixes({"Rulez": []}); ok(False, "an unreadable document is an error")
except ValueError: ok(True, "an unreadable document is an error, not 'safe'")
ok(R.check_rules({"rules": []}) == [] and R.check_rules({"Rules": []}) == [], "an empty rules list (today's bucket) is safe")
ok(R.check_rules({"result": {"rules": []}}) == [], "the Cloudflare API envelope with no rules is safe")
ok(R.check_rules({"result": cf("data/conus/")}) and R.check_rules({"success": True, "result": cf("data/runs/", "data/")}),
   "the Cloudflare API envelope is unwrapped: an unsafe rule inside it is refused")
ok(R.check_rules({"result": cf("data/runs/")}) == [], "the envelope with a data/runs/ rule is safe")
ok(R.check_rules({"rules": [], "Rules": [{"ID": "x", "Filter": {"Prefix": "data/"}}]}), "both lists are read: an unsafe S3 rule beside an empty Cloudflare list is refused")
for bad in ({"result": {"rules": []}, "rules": [{"id": "x", "conditions": {"prefix": "data/"}}]}, {"result": {"rules": []}, "Rules": []},
            {"rules": [{"id": "n", "conditions": {"prefix": 7}}]}, {"Rules": [{"ID": "n", "Filter": {"Prefix": ["data/"]}}]}, ["rules"]):
    try: R.rule_prefixes(bad); ok(False, f"accepted {bad!r}")
    except ValueError: ok(True, f"a malformed document is a clear error, not a traceback: {bad!r}")

# --- the command line ---
with tempfile.TemporaryDirectory() as t:
    for name, d, code in (("safe", cf("data/runs/"), 0), ("unsafe", cf("data/conus/"), 1)):
        p = os.path.join(t, name + ".json"); json.dump(d, open(p, "w"))
        r = subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "r2_retention.py"), "--check", p], capture_output=True, text=True)
        ok(r.returncode == code, f"--check {name} exits {code}: {r.returncode} {r.stdout}")

# --- r2_sync: the delete guard ---
def site(t, runs):
    os.makedirs(os.path.join(t, "data/conus"), exist_ok=True)
    json.dump({"runs": [{"path": f"data/conus/hrrr/{r}/conus-v1-packed"} for r in runs]}, open(os.path.join(t, "data/conus/index.json"), "w"))
    for r in runs:
        d = os.path.join(t, f"data/conus/hrrr/{r}/conus-v1-packed/t2m"); os.makedirs(d, exist_ok=True); open(os.path.join(d, "f00.pack"), "wb").write(b"x")
    return t
with tempfile.TemporaryDirectory() as t:
    bucket = {"data/conus/index.json": 9, "data/conus/hrrr/2026122818/conus-v1-packed/t2m/f00.pack": 1,
              "data/conus/hrrr/2026122900/conus-v1-packed/t2m/f00.pack": 1, "data/conus/nbm/index.json": 9, "data/keep/points/index.json": 9}
    _, de, _ = r2_sync.plan(site(t, ["2026122900"]), bucket)
    ok(de == ["data/conus/hrrr/2026122818/conus-v1-packed/t2m/f00.pack"], f"only the expired HRRR run is deleted: {de}")
    seen, real = [], r2_sync.guard_deletes
    r2_sync.guard_deletes = lambda d, r, p: seen.append(list(d))
    try: r2_sync.plan(t, bucket)
    finally: r2_sync.guard_deletes = real
    ok(seen == [de], f"plan() always passes its deletes through the guard: {seen}")
retained, prunable = {"data/conus/hrrr/2026122900/conus-v1-packed/"}, ["data/conus/hrrr/"]
for k in ("data/conus/index.json", "data/conus/hrrr/index.json", "data/keep/points/index.json", "data/conus/nbm/2026122800/conus-v1-packed/t2m/f00.pack",
          "data/conus/hrrr/2026122900/conus-v1-packed/t2m/f00.pack", "data/conus/hrrr/2026122900/conus-v1-packed/manifest.json"):
    try: r2_sync.guard_deletes([k], retained, prunable); ok(False, f"guard lets {k} through")
    except SystemExit as e: ok("refusing" in str(e), f"guard refuses {k}")
r2_sync.guard_deletes(["data/conus/hrrr/2026122818/conus-v1-packed/t2m/f00.pack"], retained, prunable); ok(True, "an expired run passes the guard")

print(f"ok - {n} R2 retention checks passed")
