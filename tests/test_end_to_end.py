"""run_scan -> build_facts_json on a synthetic two-site group."""
from conftest import FakeMarketCheck, FakeSession, FORD, MOTORS, eng, fixture, mc_config, rows_for, vdp, vin


def scan_group():
    motors = [vdp(MOTORS, i) for i in range(12)]
    ford = [vdp(FORD, 100 + i, cond="used", year=2022) for i in range(12)]
    other = [f"https://www.{MOTORS}/", f"https://www.{MOTORS}/service/schedule",
             f"https://www.{FORD}/new-inventory/index.htm"]
    pages = {u: (200, fixture("available.html", VIN=vin(i))) for i, u in enumerate(motors[:8])}
    fake = FakeMarketCheck(ford, filler=15)
    session = FakeSession(pages, blocked={FORD}, marketcheck=fake)      # motors[8:] answer 404
    result = eng.run_scan(rows_for(motors + ford + other, visits=6), config=mc_config(),
                          store=eng.InMemoryStore(), session_factory=lambda: session)
    return result, fake


def facts_for(result, report_month):
    df = eng.normalize_report_frame(result.df)
    vdp_df = df[df["Category"].str.contains("VDP", na=False) & (df["Attributed Unique Visitors"] >= 1)]
    sold_df = vdp_df[vdp_df["Is Sold"]]
    metrics = {"min_visitors": 1, "vdp_mode": "highlight", "he_threshold": 5}
    return eng.build_facts_json(df, vdp_df, sold_df, None, metrics, "QA-TEST Auto Group",
                                report_month=report_month)


def test_group_scan_to_facts_v2():
    result, fake = scan_group()
    df = result.df
    assert set(["Sold_Status", "Is Sold", "Vehicle Name", "VIN", "Type", "Est. Value",
                "Price Tier", "Dealer", "Category"]) <= set(df.columns)
    assert result.summary.blocked_domains == {FORD: 12}
    assert result.summary.marketcheck.status == "ran" and fake.calls > 0
    assert not df["Sold_Status"].str.startswith("ERROR").any()

    facts = facts_for(result, (2026, 11))
    assert facts["schema_version"] == 2 == eng.FACTS_SCHEMA_VERSION
    meta = facts["meta"]
    assert meta["is_group"] is True and meta["site_count"] == 2
    assert meta["analysis_period"] == {"start": "2026-11-01", "end": "2026-11-30",
                                       "source": "rep_entered_report_month"}
    sites = {s["domain"]: s for s in facts["sites"]}
    assert set(sites) == {MOTORS, FORD}
    assert sites[MOTORS]["dealer_name"] == "QA-TEST Motors"       # read off its own pages
    assert all(s["data_status"] == "ok" for s in sites.values())

    by_site = facts["by_site"]
    assert set(by_site) == {s["site_id"] for s in facts["sites"]}
    motors = by_site[sites[MOTORS]["site_id"]]
    assert motors["vehicles_shopped"] == 12 and motors["vehicles_sold"] == 4
    assert motors["look_to_book_pct"] == 33.3
    assert motors["shopped_vehicle_status"] == {"available": 8, "sold": 4, "unverified": None}
    ford = by_site[sites[FORD]["site_id"]]
    live = {l["vin"] for l in fake.inventory[FORD]}
    n_live = sum(1 for i in range(12) if vin(100 + i) in live)
    assert ford["vehicles_shopped"] == 12 and ford.get("vehicles_sold", 0) == 12 - n_live
    assert facts["totals"]["vehicles_shopped"] == 24
    assert facts["totals"]["vehicles_sold"] == 4 + 12 - n_live
    assert facts["totals"]["visits_total"] == 27 * 6
    assert any(t["category"] == "SERVICE" for t in facts["totals"]["traffic_mix"])


def test_no_report_month_means_no_facts_file():
    result, _fake = scan_group()
    assert facts_for(result, None) is None
