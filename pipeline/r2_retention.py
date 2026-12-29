#!/usr/bin/env python3
"""R2 retention safeguards (no lifecycle rule is applied by anything in this repository).

Layout rule: a bucket lifecycle rule may only ever cover data/runs/. Everything else is permanent from a lifecycle
rule's point of view: the indexes, every manifest, the last-known-good copies (data/keep/), and today's whole
data/conus/ tree. Old runs under data/conus/ are removed only by r2_sync.py, which deletes only runs that a fresh,
complete index no longer lists (so it can never remove what the site is showing).

A lifecycle rule selects objects by key prefix and age only. It cannot tell "the newest run" or "an index" from any
other object under the same prefix, and if the pipeline stops for longer than the rule's age it would expire the very
files the site still points at. So the only safe rule is one whose prefix holds nothing the site needs to stay up.
Today nothing lives under data/runs/, so an accepted rule is a no-op until a later layout change moves expiring files
there (see docs/R2-RETENTION.md).

  python pipeline/r2_retention.py --check rules.json    exit 1 and list the problems if any rule is unsafe

Both rule forms are read: Cloudflare's ({"rules": [{"id", "enabled", "conditions": {"prefix"}, ...}]}) and S3's
({"Rules": [{"ID", "Status", "Filter": {"Prefix"} | {"And": {"Prefix"}}} | "Prefix"]}). A rule with no prefix covers
the whole bucket. Disabled rules are checked too: enabling one later must not be the moment it becomes unsafe.
"""
import argparse, json, sys

RUNS = "data/runs/"   # the only prefix a lifecycle rule may cover


def rule_prefixes(doc):
    """[(rule id, prefix)] for every rule in a Cloudflare or S3 lifecycle document; no prefix means the whole bucket.
    Accepts the Cloudflare API envelope {"result": {"rules": [...]}}. An empty rules list is a bucket with no rules."""
    if not isinstance(doc, dict):
        raise ValueError("lifecycle document must be a JSON object")
    if isinstance(doc.get("result"), dict):
        if "rules" in doc or "Rules" in doc:
            raise ValueError("ambiguous lifecycle document: rules both inside 'result' and at the top level")
        doc = doc["result"]
    if not doc:
        return []
    if "rules" not in doc and "Rules" not in doc:
        raise ValueError("no lifecycle rules found: expected a Cloudflare 'rules' or an S3 'Rules' list")
    out = []
    for r in doc.get("rules") or []:
        out.append((r.get("id", "?"), ((r.get("conditions") or {}).get("prefix")) or ""))
    for r in doc.get("Rules") or []:
        f = r.get("Filter") or {}
        p = f.get("Prefix") if "Prefix" in f else (f.get("And") or {}).get("Prefix") if "And" in f else r.get("Prefix")
        out.append((r.get("ID", "?"), p or ""))
    for rid, p in out:
        if not isinstance(p, str):
            raise ValueError(f"rule '{rid}' has a prefix that is not a string: {p!r}")
    return out


def check_rules(doc):
    """Problems (empty list = safe): any rule whose prefix is not inside data/runs/."""
    return [f"rule '{rid}' covers '{p or '(whole bucket)'}': lifecycle rules must be limited to {RUNS}"
            for rid, p in rule_prefixes(doc) if not p.startswith(RUNS)]


def protected(key):
    """True for anything a lifecycle rule must never reach: everything outside data/runs/."""
    return not key.startswith(RUNS)


def eligible(key, doc):
    """True if any rule in the document (enabled or not) could expire this key."""
    return any(key.startswith(p) for _, p in rule_prefixes(doc))


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--check", required=True, metavar="RULES_JSON"); a = ap.parse_args()
    with open(a.check) as f: doc = json.load(f)
    problems = check_rules(doc)
    for p in problems: print("UNSAFE:", p)
    if problems: sys.exit(1)
    print(f"ok - {len(rule_prefixes(doc))} lifecycle rule(s), all inside {RUNS}")


if __name__ == "__main__":
    main()
