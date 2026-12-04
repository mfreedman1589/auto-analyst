"""Before/after proof: the ORIGINAL script and the refactored app, on the same
recorded responses, must offer the same facts JSON and put the same text on
the summary deck.

    python proof/run_proof.py --original <original app.py> --refactored <repo>/app.py
        --export <xlsx|csv> --cassette <dir> --workdir <dir> --results <RESULTS.md>
        [--single-domain <domain>] [--parallel] [--keep] [--skip-runs]

Each case is run four times through proof/drive_app.py, in separate processes:
the original twice (to see how much the original varies against itself), the
refactored app with the per-domain limits off, and with the default limits.
Cases: one dealer and the whole group, each with MarketCheck off and with the
deterministic fake; plus one blocked dealer with the fake.

Everything written here (workdir, RESULTS.md) names real domains and belongs
outside the repo.
"""
import argparse
import collections
import datetime
import json
import os
import subprocess
import sys
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

MC_SECRETS = ["MARKETCHECK_ENDPOINT=https://api.marketcheck.com/v2/dealerships/inventory",
              "MARKETCHECK_PAGE_SIZE=10", "MARKETCHECK_PAGE_CAP=500",
              "MARKETCHECK_BUDGET=5000", "MARKETCHECK_MONTHLY_CAP=0"]
UNLIMITED = ["SCAN_PER_DOMAIN_CONCURRENCY=0", "SCAN_BLOCKED_DOMAIN_BREAKER=0"]


def leaves(obj, path=""):
    if isinstance(obj, dict):
        for k in sorted(obj):
            yield from leaves(obj[k], f"{path}.{k}" if path else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from leaves(v, f"{path}[{i}]")
    else:
        yield path, obj


def diff(a, b):
    """Key-by-key differences between two JSON-like values."""
    la, lb = dict(leaves(a)), dict(leaves(b))
    out = []
    for k in sorted(set(la) | set(lb)):
        if la.get(k, "<absent>") != lb.get(k, "<absent>"):
            out.append((k, la.get(k, "<absent>"), lb.get(k, "<absent>")))
    return out


def comparable(result):
    facts = json.loads(json.dumps(result["facts"]))
    if facts:
        facts.get("meta", {}).pop("generated_at", None)      # the only field ignored
    return {"facts": facts, "deck": result["deck"],
            "csv_full": (result["csv"].get("full") or {}).get("sha1"),
            "csv_sold": (result["csv"].get("sold") or {}).get("sha1")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--original", required=True)
    ap.add_argument("--refactored", required=True)
    ap.add_argument("--export", required=True)
    ap.add_argument("--cassette", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--results", required=True)
    ap.add_argument("--single-domain")
    ap.add_argument("--cache-proof", help="cache_proof.json to include")
    ap.add_argument("--skip-runs", action="store_true", help="re-compare existing outputs")
    ap.add_argument("--keep", action="store_true", help="reuse a run's output when it exists")
    ap.add_argument("--parallel", action="store_true",
                    help="run a case's four versions side by side (scan times are then not comparable "
                         "with a sequential run)")
    a = ap.parse_args()
    os.makedirs(a.workdir, exist_ok=True)
    repo = os.path.dirname(os.path.abspath(a.refactored))

    # Which domains answered, which were blocked (from the recording itself).
    from drive_app import load_page_visits
    with open(os.path.join(a.cassette, "index.json"), encoding="utf-8") as f:
        index = json.load(f)
    by_dom = collections.defaultdict(collections.Counter)
    for e in index.values():
        by_dom[urlparse(e["url"]).netloc.replace("www.", "").lower()][str(e.get("status") or e.get("exc"))] += 1
    df = load_page_visits(a.export)
    dom_rows = df["Page Url"].map(lambda u: urlparse(str(u)).netloc.replace("www.", "").lower()).value_counts()
    blocked = sorted(d for d, c in by_dom.items() if c.get("403", 0) >= 10 and c.get("200", 0) == 0)
    normal = sorted(d for d in dom_rows.index if d in by_dom and d not in blocked)
    single = a.single_domain or next(
        (d for d in sorted(normal, key=lambda d: -dom_rows[d]) if 300 <= dom_rows[d] <= 520), normal[0])
    big_blocked = max(blocked, key=lambda d: dom_rows.get(d, 0)) if blocked else None

    cases = [("single dealer, MarketCheck off", single, "off"),
             ("single dealer, MarketCheck faked", single, "fake"),
             ("group, MarketCheck off", None, "off"),
             ("group, MarketCheck faked", None, "fake")]
    if big_blocked:
        cases.append(("single blocked dealer, MarketCheck faked", big_blocked, "fake"))
    versions = [("original (run 1)", a.original, []),
                ("original (run 2)", a.original, []),
                ("refactored, limits off", a.refactored, UNLIMITED),
                ("refactored, default limits", a.refactored, [])]

    report = []
    all_ok = True
    for ci, (case, domain, mc) in enumerate(cases):
        results, procs = [], []
        for vi, (vname, app, extra) in enumerate(versions):
            out = os.path.join(a.workdir, f"case{ci}_v{vi}.json")
            if a.skip_runs or (a.keep and os.path.exists(out)):
                continue
            cmd = [sys.executable, "-W", "ignore", os.path.join(HERE, "drive_app.py"),
                   "--app", app, "--export", a.export, "--cassette", a.cassette,
                   "--mc", mc, "--out", out, "--engine-path", repo]
            if domain:
                cmd += ["--domain", domain]
            if mc == "fake":
                if big_blocked:
                    cmd += ["--mc-big-domain", big_blocked]
                for s in MC_SECRETS:
                    cmd += ["--secret", s]
            for s in extra:
                cmd += ["--secret", s]
            print(f"[{case}] {vname} ...", flush=True)
            procs.append(subprocess.Popen(cmd))
            if not a.parallel:
                procs[-1].wait()
        for p in procs:                      # each version is its own process either way
            if p.wait() != 0:
                raise SystemExit(f"a run failed in case: {case}")
        for vi in range(len(versions)):
            with open(os.path.join(a.workdir, f"case{ci}_v{vi}.json"), encoding="utf-8") as f:
                results.append(json.load(f))
        base = comparable(results[0])
        rows = []
        for (vname, _app, _x), r in zip(versions, results):
            c = comparable(r)
            d_f = diff(base["facts"], c["facts"])
            d_d = diff(base["deck"], c["deck"])
            same = not d_f and not d_d and base["csv_full"] == c["csv_full"] and base["csv_sold"] == c["csv_sold"]
            if vname.startswith("refactored") and not same:
                all_ok = False
            rows.append({"version": vname, "identical": same, "facts_diffs": d_f, "deck_diffs": d_d,
                         "csv_full_same": base["csv_full"] == c["csv_full"],
                         "csv_sold_same": base["csv_sold"] == c["csv_sold"],
                         "scan_seconds": r["scan_seconds"], "mc_calls": r["mc_calls"],
                         "misses": len(r["cassette_misses"]), "hits": r["cassette_hits"],
                         "has_facts": bool(r["facts"]), "has_deck": bool(r["deck"])})
        facts = results[0]["facts"] or {}
        report.append({"case": case, "domain": domain or f"all {len(dom_rows)} domains",
                       "rows": results[0]["rows"],
                       "facts_values": len(dict(leaves(base["facts"]))),
                       "deck_slides": len(base["deck"] or []),
                       "deck_text_runs": sum(len(s) for s in base["deck"] or []),
                       "totals": {k: (facts.get("totals") or {}).get(k) for k in
                                  ("vehicles_shopped", "vehicles_sold", "look_to_book_pct")},
                       "status": (facts.get("totals") or {}).get("shopped_vehicle_status"),
                       "sites": len(facts.get("sites") or []), "versions": rows})

    lines = ["# Before/after proof: original script vs shared-engine refactor", "",
             f"Run {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}. "
             f"Original: `{a.original}`. Refactored: `{a.refactored}`.", "",
             f"Recorded responses: {len(index)} (cassette `{a.cassette}`), replayed with no live network. "
             f"Export rows: {len(df)} over {len(dom_rows)} domains.", "",
             f"Domains that answered normally ({len(normal)}): {', '.join(normal)}", "",
             f"Domains blocked by a firewall, every page 403 ({len(blocked)}): {', '.join(blocked)}", "",
             "Recorded status codes: " + ", ".join(
                 f"{k}: {v}" for k, v in sorted(collections.Counter(
                     str(e.get('status') or e.get('exc')) for e in index.values()).items())), "",
             "Compared for every run: the facts JSON offered for download, key by key "
             "(only `meta.generated_at` ignored); every text run and table row on every slide of "
             "the summary deck; and the SHA-1 of the Full Analysis CSV and Sold List CSV downloads "
             "(every row's status, VIN, value). The baseline in each case is the original's first run.", "",
             "MarketCheck faked = the deterministic fake in `proof/fake_marketcheck.py`, same for "
             "every version, settings: " + ", ".join(MC_SECRETS) + ". The budget is set high so every "
             "blocked dealer is resolved; with a budget that runs out, the original's result depends "
             "on the order its page checks happen to finish, so it is not reproducible even against itself.", "",
             f"**Overall: {'PASS - refactored output identical in every case' if all_ok else 'FAIL - see differences below'}**", ""]
    for c in report:
        lines += [f"## {c['case']}", "",
                  f"Input: {c['domain']}, {c['rows']} rows. Facts values compared: {c['facts_values']}. "
                  f"Deck: {c['deck_slides']} slides, {c['deck_text_runs']} text runs. "
                  f"Sites: {c['sites']}. Totals: {json.dumps(c['totals'])}; "
                  f"viewed-vehicle status: {json.dumps(c['status'])}.", "",
                  "| version | identical to original | facts diffs | deck diffs | full CSV | sold CSV | "
                  "scan s | MarketCheck calls | cassette misses |",
                  "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for v in c["versions"]:
            lines.append(f"| {v['version']} | {'yes' if v['identical'] else 'NO'} | {len(v['facts_diffs'])} | "
                         f"{len(v['deck_diffs'])} | {'same' if v['csv_full_same'] else 'DIFFERENT'} | "
                         f"{'same' if v['csv_sold_same'] else 'DIFFERENT'} | {v['scan_seconds']} | "
                         f"{v['mc_calls']} | {v['misses']} |")
        lines.append("")
        for v in c["versions"]:
            for kind in ("facts_diffs", "deck_diffs"):
                for path, x, y in v[kind][:40]:
                    lines.append(f"- {v['version']} {kind[:-6]} `{path}`: original `{x}` vs `{y}`")
                if len(v[kind]) > 40:
                    lines.append(f"- {v['version']}: {len(v[kind]) - 40} more {kind}")
        lines.append("")
    if a.cache_proof and os.path.exists(a.cache_proof):
        with open(a.cache_proof, encoding="utf-8") as f:
            cp = json.load(f)
        lines += ["## Cache and budget proof (engine, fake MarketCheck, one store)", "",
                  "```json", json.dumps(cp, indent=1), "```", ""]
    with open(a.results, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    with open(os.path.join(a.workdir, "report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    print("PASS" if all_ok else "FAIL", "->", a.results)
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
