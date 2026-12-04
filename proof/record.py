"""Record the cassette: every vehicle page in the export, fetched once through
the engine with the polite per-domain limits (the breaker is off, so blocked
sites are recorded as the firewall answers they give), plus each dealer's
homepage. Live network; run it once.

    python proof/record.py --export <xlsx|csv> --cassette <dir> [--engine-path <repo>]
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--export", required=True)
    ap.add_argument("--cassette", required=True)
    ap.add_argument("--engine-path", default=os.path.dirname(HERE))
    a = ap.parse_args()
    sys.path.insert(0, a.engine_path)

    from cassette import Cassette
    from drive_app import load_page_visits
    import auto_analyst_engine as eng

    cas = Cassette(a.cassette)
    cas.install("record")
    prep = eng.prepare_page_visits(load_page_visits(a.export))
    config = eng.EngineConfig(blocked_domain_breaker=None)       # polite limits on, breaker off
    t0 = time.monotonic()
    last = [0.0]

    def progress(done, total, message):
        if total and time.monotonic() - last[0] > 20:
            last[0] = time.monotonic()
            print(f"  {done}/{total} pages, {int(time.monotonic() - t0)}s", flush=True)
            cas.save()

    result = eng.run_scan(prep.rows, config=config, progress=progress)
    session = eng.default_session()
    for dom in prep.domains:                 # homepages (read for dealer names)
        try:
            session.get(f"https://{dom}/", timeout=8, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"})
        except Exception:
            pass
    cas.save()
    s = result.summary
    print(f"recorded {len(cas.index)} responses ({cas.new} new) in {int(time.monotonic() - t0)}s; "
          f"{s.total_pages} vehicle pages, {len(s.blocked_domains)} blocked domain(s)")


if __name__ == "__main__":
    main()
