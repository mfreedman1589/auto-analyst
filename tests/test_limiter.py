"""Per-domain concurrency, spacing and the blocked-domain breaker."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from conftest import FakeSession, FORD, MOTORS, eng, fixture, rows_for, vdp, vin
from auto_analyst_engine.scan import DomainGate

BLOCK = "ERROR (Website Firewall Blocked Scan: 403)"


def vdp_fetches(session):
    """Vehicle-page requests (a nameless dealer's homepage is also read once)."""
    return [u for u in session.fetched if "/inventory/" in u]


def test_concurrency_is_capped_per_domain_not_overall():
    gate = DomainGate(concurrency=2)
    lock = threading.Lock()
    live, peak = {"a": 0, "b": 0}, {"a": 0, "b": 0, "all": 0}

    def work(dom):
        def fn():
            with lock:
                live[dom] += 1
                peak[dom] = max(peak[dom], live[dom])
                peak["all"] = max(peak["all"], live["a"] + live["b"])
            threading.Event().wait(0.02)     # (time.sleep is patched out in tests)
            with lock:
                live[dom] -= 1
            return "Available"
        return gate.run(dom, fn)

    with ThreadPoolExecutor(12) as ex:
        list(ex.map(work, ["a", "b"] * 12))
    assert peak["a"] <= 2 and peak["b"] <= 2
    assert peak["all"] > 2            # the two domains ran side by side


def test_min_gap_between_request_starts():
    now = [100.0]
    slept = []

    def sleep(s):
        slept.append(round(s, 3))
        now[0] += s

    gate = DomainGate(concurrency=1, min_gap=0.15, sleep=sleep, monotonic=lambda: now[0])
    for _ in range(3):
        gate.run("a", lambda: "Available")
    gate.run("b", lambda: "Available")           # another domain never waits
    assert slept == [0.15, 0.15]


def test_gap_is_off_when_concurrency_is_unlimited():
    gate = DomainGate(concurrency=None, min_gap=0.15, sleep=lambda s: 1 / 0)
    assert gate.run("a", lambda: "Available") == ("Available", True)


def test_breaker_trips_after_consecutive_blocks_only():
    gate = DomainGate(breaker=3)
    seq = [BLOCK, BLOCK, "Available", BLOCK, BLOCK, BLOCK]
    out = [gate.run("a", lambda s=s: s) for s in seq]
    assert all(fetched for _s, fetched in out)        # a success resets the streak
    assert gate.run("a", lambda: 1 / 0) == (BLOCK, False)     # tripped: not requested
    assert gate.run("b", lambda: "Available") == ("Available", True)
    assert gate.tripped() == ["a"] and gate.skipped() == {"a": 1}


def _two_sites(n=20):
    urls = [vdp(MOTORS, i) for i in range(n)] + [vdp(FORD, 100 + i) for i in range(n)]
    pages = {vdp(MOTORS, i): (200, fixture("available.html", VIN=vin(i))) for i in range(n)}
    return urls, pages


def test_run_scan_stops_requesting_a_blocked_domain():
    urls, pages = _two_sites()
    s = FakeSession(pages, blocked={FORD})
    r = eng.run_scan(rows_for(urls), config=eng.EngineConfig(per_domain_min_gap_seconds=0),
                     session_factory=lambda: s)
    ford_fetches = [u for u in vdp_fetches(s) if FORD in u]
    assert 8 <= len(ford_fetches) <= 8 + 4            # the breaker, plus requests already in flight
    assert r.summary.breaker_tripped == [FORD]
    assert r.summary.pages_skipped == 20 - len(ford_fetches)
    # Skipped pages read as firewall-blocked, so the domain is still eligible for MarketCheck.
    assert all(r.page_results[vdp(FORD, 100 + i)] == BLOCK for i in range(20))
    assert r.summary.blocked_domains == {FORD: 20}
    assert all(r.page_results[vdp(MOTORS, i)] == "Available" for i in range(20))


def test_unlimited_settings_request_every_page():
    urls, pages = _two_sites()
    s = FakeSession(pages, blocked={FORD})
    cfg = eng.EngineConfig(per_domain_concurrency=None, blocked_domain_breaker=None)
    r = eng.run_scan(rows_for(urls), config=cfg, session_factory=lambda: s)
    assert len(vdp_fetches(s)) == 40 and r.summary.pages_skipped == 0
    assert all(r.page_results[vdp(FORD, 100 + i)] == BLOCK for i in range(20))


def test_page_cache_means_a_page_is_never_fetched_twice():
    urls, pages = _two_sites(12)
    cache = {}
    cfg = eng.EngineConfig(per_domain_min_gap_seconds=0, blocked_domain_breaker=None)
    s1 = FakeSession(pages, blocked={FORD})
    eng.run_scan(rows_for(urls), config=cfg, session_factory=lambda: s1, page_cache=cache)
    assert len(vdp_fetches(s1)) == 24 and len(cache) == 24
    s2 = FakeSession(pages, blocked={FORD})
    r2 = eng.run_scan(rows_for(urls), config=cfg, session_factory=lambda: s2, page_cache=cache)
    assert vdp_fetches(s2) == [] and r2.summary.pages_from_cache == 24


def test_should_stop_ends_the_scan_and_keeps_finished_pages():
    urls, pages = _two_sites(15)
    cache = {}
    calls = [0]

    def should_stop():
        calls[0] += 1
        return calls[0] > 10

    s = FakeSession(pages, blocked={FORD})
    r = eng.run_scan(rows_for(urls), config=eng.EngineConfig(per_domain_min_gap_seconds=0),
                     session_factory=lambda: s, page_cache=cache, should_stop=should_stop)
    assert r.summary.stopped and r.df is None
    assert 0 < len(cache) < 30
