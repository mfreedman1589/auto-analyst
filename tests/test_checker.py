"""The page checker's main branches, on synthetic recorded HTML."""
from conftest import FakeSession, MOTORS, eng, fixture, vdp, vin
from auto_analyst_engine.checker import check_universal_status, scan_url


def test_available_page_reads_the_dealer_name():
    url = vdp(MOTORS, 1)
    s = FakeSession({url: (200, fixture("available.html", VIN=vin(1)))})
    assert check_universal_status(url, s) == "Available"
    assert eng.HARVESTED_DEALER_NAMES[MOTORS] == "QA-TEST Motors"


def test_removed_page_404_is_sold():
    assert check_universal_status(vdp(MOTORS, 2), FakeSession()) == "SOLD (404 Error)"


def test_redirect_to_listing_is_sold():
    url = vdp(MOTORS, 3)
    s = FakeSession({url: (200, fixture("listing.html"), f"https://www.{MOTORS}/new-inventory/")})
    assert check_universal_status(url, s) == "SOLD (HTTP Redirect)"


def test_firewall_403_is_an_error_not_a_sale():
    s = FakeSession(blocked={MOTORS})
    assert check_universal_status(vdp(MOTORS, 4), s) == "ERROR (Website Firewall Blocked Scan: 403)"


def test_sold_overlay_on_a_live_page():
    url = vdp(MOTORS, 5, year=2023, cond="used", model="honda-civic")
    s = FakeSession({url: (200, fixture("sold_overlay.html"))})
    assert check_universal_status(url, s) == "SOLD (Out of Stock Overlay)"


def test_listing_title_without_the_year_is_a_soft_redirect():
    url = vdp(MOTORS, 6)
    s = FakeSession({url: (200, fixture("listing.html"))})
    assert check_universal_status(url, s) == "SOLD (Soft Redirect)"


def test_vin_is_read_off_a_page_whose_link_has_only_a_page_id():
    url = f"https://www.{MOTORS}/inventory/2025-ford-f-150-0b4e4a42ac184abdfb3c758d6119b630.htm"
    s = FakeSession({url: (200, fixture("available.html", VIN=vin(7)))})
    assert eng.extract_vin(url) == "N/A"
    assert check_universal_status(url, s) == "Available"
    assert vin(7) in eng.HARVESTED_VINS.values()


def test_scan_url_uses_prepass_answers_and_never_needs_a_vault():
    url = vdp(MOTORS, 8)
    pre = {MOTORS: {vin(8): "SOLD (Not in Dealer Database)"}}
    s = FakeSession()
    assert scan_url(url, s, vin_status=pre) == "SOLD (Not in Dealer Database)"
    assert s.fetched == []                        # answered without a request
    assert scan_url(vdp(MOTORS, 9), s, vin_status=pre) == "SOLD (404 Error)"   # not covered -> page


def test_categorize_and_ids():
    assert eng.categorize(vdp(MOTORS, 1)) == "VDP"
    assert eng.categorize(f"https://www.{MOTORS}/service/schedule") == "Service"
    assert eng.categorize(f"https://www.{MOTORS}/blog/2025-f-150-vs-2025-silverado") == "Other"
    assert eng.extract_vin(vdp(MOTORS, 1)) == vin(1)
    assert eng.is_plausible_vin("0b4e4a42ac184abdf".upper()) is False
    assert eng.url_key(f"https://{MOTORS}/x/2024-a-b-0b4e4a42ac184abdfb3c758d6119b630.htm") \
        == "0b4e4a42ac184abdfb3c758d6119b630"
