"""The /used <-> /cpo recheck of a listing-ID page that is not found."""
from conftest import FakeSession, MOTORS, eng, fixture, rows_for, vdp, vin
from auto_analyst_engine.checker import check_universal_status


def used(n):
    return f"https://www.{MOTORS}/used/2025-ford-f-150-xlt-{n:012x}"


def cpo(n):
    return f"https://www.{MOTORS}/cpo/2025-ford-f-150-xlt-{n:012x}"


def live(n):
    return (200, fixture("available.html", VIN=vin(n)))


def state_with(recheck_pages, limit=300):
    state = eng.new_state(config=eng.EngineConfig(recheck_limit=limit))
    state.recheck_session = FakeSession(recheck_pages)
    return state


def test_swaps_only_listing_id_pages():
    assert eng.pages.listing_prefix_swaps(used(1) + "?x=1#top") == [cpo(1)]
    assert eng.pages.listing_prefix_swaps(cpo(1)) == [used(1)]
    assert eng.pages.listing_prefix_swaps(f"https://www.{MOTORS}/new/2025-ford-f-150-{1:012x}") == []
    assert eng.pages.listing_prefix_swaps(vdp(MOTORS, 1)) == []


def test_not_found_but_listed_under_the_other_prefix_is_available():
    state = state_with({cpo(1): live(1)})
    main = FakeSession()
    assert check_universal_status(used(1), main) == "Available"
    assert state.recheck == {"used": 1, "flipped": 1, "refused": 0, "over_limit": 0}
    assert state.recheck_session.fetched == [cpo(1)]      # one try, on its own session
    assert main.fetched == [used(1)]
    assert eng.HARVESTED_VINS[eng.pages._vin_key(used(1))] == vin(1)


def test_not_found_under_both_prefixes_is_sold_and_checked_once():
    state = state_with({})
    assert check_universal_status(cpo(2), FakeSession()) == "SOLD (404 Error)"
    assert state.recheck["used"] == 1 and state.recheck["flipped"] == 0
    assert state.recheck_session.fetched == [used(2)]     # the recheck never rechecks


def test_blocked_recheck_keeps_the_old_result():
    state = eng.new_state()
    state.recheck_session = FakeSession(blocked={MOTORS})
    assert check_universal_status(used(3), FakeSession()) == "SOLD (404 Error)"
    assert state.recheck["refused"] == 1


def test_other_pages_are_never_rechecked():
    state = state_with({})
    assert check_universal_status(vdp(MOTORS, 4), FakeSession()) == "SOLD (404 Error)"
    assert check_universal_status(f"https://www.{MOTORS}/new/2025-ford-f-150-{4:012x}",
                                  FakeSession()) == "SOLD (404 Error)"
    assert state.recheck["used"] == 0 and state.recheck_session.fetched == []


def test_past_the_limit_keeps_sold_and_counts_what_was_not_rechecked():
    state = state_with({cpo(n): live(n) for n in range(1, 6)}, limit=2)
    results = [check_universal_status(used(n), FakeSession()) for n in range(1, 6)]
    assert results == ["Available", "Available"] + ["SOLD (404 Error)"] * 3
    assert state.recheck == {"used": 2, "flipped": 2, "refused": 0, "over_limit": 3}


def test_limit_zero_turns_it_off():
    state = state_with({cpo(1): live(1)}, limit=0)
    assert check_universal_status(used(1), FakeSession()) == "SOLD (404 Error)"
    assert state.recheck["used"] == 0 and state.recheck["over_limit"] == 0


def test_run_scan_reports_the_counts_and_one_dict_spans_a_report():
    urls = [used(n) for n in range(1, 5)]
    rows = eng.prepare_page_visits(rows_for(urls)).rows
    counts, cache = {}, {}
    alt = {cpo(1): live(1), cpo(2): live(2), cpo(3): live(3)}
    eng.new_state()
    first = eng.run_scan(rows, config=eng.EngineConfig(recheck_limit=3), page_cache=cache,
                         session_factory=FakeSession, recheck=counts,
                         recheck_session_factory=lambda: FakeSession(alt))
    assert first.summary.recheck["used"] + first.summary.recheck["over_limit"] == 4
    assert first.summary.recheck["limit"] == 3
    assert sorted(first.page_results.values()).count("SOLD (404 Error)") == 1 + (3 - first.summary.recheck["flipped"])
    eng.new_state()
    again = eng.run_scan(rows, config=eng.EngineConfig(recheck_limit=3), page_cache=cache,
                         session_factory=FakeSession, recheck=counts,
                         recheck_session_factory=lambda: FakeSession(alt))
    assert again.summary.recheck == first.summary.recheck      # nothing fetched twice
