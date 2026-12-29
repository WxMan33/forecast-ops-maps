# R2 retention: what a lifecycle rule may touch

**Status:** guard code and tests only. **No lifecycle rule is applied**, and nothing new is deleted. Brad's standing rule: the R2 lifecycle rule is on hold, and any future rule must protect permanent manifests and last-known-good data.

## The rule

A bucket lifecycle rule may cover **only `data/runs/`**. Everything else is permanent from a lifecycle rule's point of view:

| Keys | Today | A lifecycle rule may expire it |
|---|---|---|
| `data/conus/index.json`, `data/conus/<model>/index.json` | the indexes the map pages read | **never** |
| `data/conus/<model>/<run>/…/manifest.json` and packs | every published run, including the one on screen | **never** (old runs are removed by `r2_sync.py` only) |
| `data/keep/…` (point files' last-good copies and pointers) | planned (point-file shadow) | **never** |
| `data/runs/…` | empty today | **yes**, the only place |

**Why not just expire old runs under `data/conus/`:** a rule selects by key prefix and age only. It can't tell the newest run or an index from any other object under the same prefix. And if the pipeline stops for longer than the rule's age, it would expire exactly the files the site still points at. Today old runs go only through `r2_sync.py`. It deletes only runs that a fresh, complete index no longer lists, and only for models whose build succeeded.

## What enforces it

- `pipeline/r2_retention.py --check rules.json` exits 1 if any rule, **enabled or not**, covers anything outside `data/runs/`. That includes no prefix, `data/`, `data/conus/`, one model's folder, `data/keep/`, or `data/runs` without the slash. It reads both Cloudflare and S3 rule forms; tag or size filters don't count as narrowing. Run it on any proposed rule before it goes near the bucket.
- `r2_sync.plan()` passes every delete through `guard_deletes`. That refuses any index, anything under `data/keep/`, anything outside a pruned model's own folder, and anything inside a run the fresh index still lists. `plan()` never produces one; the guard stops a future change from doing so silently.
- `pipeline/test_r2_retention.py` tries a rule at **every prefix of every protected key** (283 prefixes, both forms) and checks that each is refused. It also covers the guard and that `plan()` always calls it.

## If expiry is wanted later

Move only the files that may expire (old hour packs) under `data/runs/`, keep the indexes, manifests and the newest run outside it, update the map loader, and then propose a rule that passes `--check`. That's a separate change and needs its own owner line.
