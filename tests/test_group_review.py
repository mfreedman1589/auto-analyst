"""The group-review fixes: page-ID vehicle keys, New/Used from the path, model
names, rooftop detection and unpriced vehicles. Synthetic data, no network."""
import pandas as pd

from conftest import eng

ONE, TWO, GROUP, RARE = "store-one.test", "store-two.test", "qatestgroup.test", "qatestrare.test"


def pid(n):
    return f"{n:032x}"


def page(domain, prefix, slug, n):
    return f"https://www.{domain}/{prefix}/Make/{slug}-{pid(n)}.htm"


def frame(rows):
    """rows: (url, status, visits). Built the way a scan builds its frame."""
    df = pd.DataFrame({"Page Url": [r[0] for r in rows],
                       "Attributed Unique Visitors": [r[2] for r in rows],
                       "Sold_Status": [r[1] for r in rows]})
    df["Dealer"] = df["Page Url"].map(lambda u: u.split("/")[2].replace("www.", ""))
    df["Is Sold"] = df["Sold_Status"].str.startswith("SOLD")
    places = eng.place_tokens(df["Page Url"].tolist())
    df["Vehicle Name"] = df["Page Url"].map(
        lambda u: eng.clean_name_universal(u, places.get(u.split("/")[2].replace("www.", ""), ())))
    df["VIN"] = "N/A"
    df["Type"] = df["Page Url"].map(eng.extract_type)
    df["Category"] = df["Type"] + " VDP"
    df["Est. Value"] = df.apply(eng.estimate_value, axis=1)
    df["Price Tier"] = df["Est. Value"].apply(eng.get_price_tier)
    return df


SOLD, LISTED = "SOLD (404 Error)", "Available"


def group_frame():
    return frame([
        # (a) one car under two paths on one site, one page ID, sold
        (page(ONE, "certified", "2026-Subaru-Forester", 1), SOLD, 4),
        (page(ONE, "used", "2026-Subaru-Forester", 1), SOLD, 1),
        # (b) one car on two store sites, sold
        (page(ONE, "used", "2022-Subaru-Outback", 2), SOLD, 3),
        (page(TWO, "used", "2022-Subaru-Outback", 2), SOLD, 2),
        # a shared car one site still lists is not sold anywhere
        (page(ONE, "used", "2021-Honda-CR-V", 3), SOLD, 2),
        (page(TWO, "used", "2021-Honda-CR-V", 3), LISTED, 1),
        # (c) a current-year certified car
        (page(TWO, "certified", "2026-Subaru-Crosstrek", 4), LISTED, 5),
        (page(TWO, "new", "2026-Subaru-WRX", 5), LISTED, 2),
    ])


def test_one_car_under_two_paths_or_on_two_sites_counts_once():
    df = eng.normalize_report_frame(group_frame())
    vdp = df[df["Category"].str.contains("VDP")]
    assert len(vdp) == 5                                 # five cars, eight pages
    assert int(vdp["Is Sold"].sum()) == 2                # (a) and (b); the CR-V is still listed
    assert int(df["Attributed Unique Visitors"].sum()) == 20   # no visit is lost
    stores = eng.store_frame(df)
    by = stores.groupby("Dealer")["Is Sold"].agg(["size", "sum"])
    assert tuple(by.loc[ONE]) == (3, 2) and tuple(by.loc[TWO]) == (4, 1)
    out = eng.count_vehicles(eng.vehicle_pages(df), {ONE: "one", TWO: "two"})
    assert (out["group"]["viewed"], out["group"]["sold"]) == (5, 2)
    assert out["store_sum"] == {"viewed": 7, "sold": 3} and out["stores_exceed_group"]


def test_a_page_without_a_page_id_is_counted_as_before():
    df = frame([(f"https://www.{ONE}/inventory/used-2022-ford-f-150-xlt/", SOLD, 1),
                (f"https://www.{ONE}/inventory/used-2022-ford-f-150-xlt/?a=1", SOLD, 1)])
    assert eng.vehicle_keys(df).isna().all()
    assert eng.page_id(page(ONE, "used", "2022-Subaru-Outback", 2)) == pid(2)
    assert eng.page_id(f"https://www.{ONE}/used/2023-make-model-0a1b2c3d4e5f") is None


def test_condition_comes_from_the_path_before_the_model_year():
    assert eng.extract_type(page(TWO, "certified", "2026-Subaru-Crosstrek", 4)) == "Used"
    assert eng.extract_type(f"https://www.{ONE}/cpo/2026-make-model-0a1b2c3d4e5f") == "Used"
    for prefix in ("used", "exotic-used", "wholesale-used"):
        assert eng.extract_type(page(ONE, prefix, "2027-Make-Model", 9)) == "Used"
    assert eng.extract_type(page(ONE, "new", "2019-Make-Model", 9)) == "New"
    # no word in the path: the old rules, model year last
    assert eng.extract_type(f"https://www.{ONE}/inventory/2026-ford-f-150/") == "New"
    assert eng.extract_type(f"https://www.{ONE}/inventory/2019-ford-f-150/") == "Used"
    assert eng.extract_type(f"https://www.{ONE}/inventory/used-2026-ford-f-150/") == "Used"


def test_certified_and_bargain_searches_are_used_searches():
    for slug in ("certified-inventory", "bargain-inventory", "wholesale-used-inventory"):
        assert eng.categorize(f"https://www.newtown-motors.test/{slug}/index.htm") == "Used Car Search"
    assert eng.categorize(f"https://www.{ONE}/new-inventory/index.htm") == "New Car Search"
    assert eng.categorize(f"https://www.{ONE}/used-inventory/index.htm") == "Used Car Search"
    assert eng.categorize(f"https://www.{ONE}/all-inventory/index.htm") == "General Search"


def city_site():
    models = ["Subaru-Forester", "Subaru-Outback", "Subaru-Crosstrek", "Subaru-WRX",
              "Toyota-RAV4-Hybrid", "Honda-CR-V", "Mazda-Mazda-CX-30", "Land-Rover-New-Range-Rover",
              "Subaru-BRZ", "Subaru-Forester", "Subaru-Outback", "Hyundai-Ioniq-5"]
    return [page(ONE, "used", f"2024-{m}-spring-field-md", 100 + i) for i, m in enumerate(models)]


def test_city_before_the_page_id_is_not_part_of_the_model():
    urls = city_site()
    places = eng.place_tokens(urls)
    assert places == {ONE: ("spring", "field", "md")}
    names = [eng.display_model_name(eng.clean_name_universal(u, places[ONE])) for u in urls]
    assert names == ["Subaru Forester", "Subaru Outback", "Subaru Crosstrek", "Subaru WRX",
                     "Toyota RAV4", "Honda CR-V", "Mazda CX-30", "Land Rover Range Rover",
                     "Subaru BRZ", "Subaru Forester", "Subaru Outback", "Hyundai IONIQ 5"]
    assert eng.clean_name_universal(urls[5], places[ONE]) == "2024 Honda CR-V"
    assert eng.clean_name_universal(urls[4], places[ONE]) == "2024 Toyota RAV4 Hybrid"


def test_a_one_model_lot_keeps_its_model():
    urls = [page(RARE, "new", "2026-Ineos-Grenadier-Station-Wagon", 200 + i) for i in range(12)]
    assert eng.place_tokens(urls) == {}
    assert eng.display_model_name(eng.clean_name_universal(urls[0])) == "INEOS Grenadier Station Wagon"
    # too few pages, or pages with no page ID, never set a place
    assert eng.place_tokens(city_site()[:5]) == {}
    assert eng.place_tokens([f"https://www.{ONE}/blog/2024-subaru-guide-{i}.htm" for i in range(20)]) == {}


def test_a_make_with_no_reference_price_keeps_the_fallback_and_is_flagged():
    df = frame([(page(ONE, "new", "2026-Zzyzx-Roadster", 300), SOLD, 2),
                (page(ONE, "new", "2026-Subaru-Forester", 301), SOLD, 2),
                (page(RARE, "new", "2026-Ineos-Grenadier", 302), LISTED, 2),
                (page(ONE, "used", "2024-Zzyzx-Roadster", 303), SOLD, 2)])
    values = df["Est. Value"].tolist()
    assert values[:3] == [35000, 32000, 71000]            # the fallback is what it always was
    assert values[3] == int(35000 * 0.85 * 0.90 * 0.90)   # used: depreciated by age (2024 in 2026)
    assert eng.fallback_priced(df).tolist() == [True, False, False, True]
    assert df["Price Tier"].tolist()[0] == "Core ($30k-$60k)"
    # the tier helpers still leave a missing value out, for when the strict rule lands
    assert eng.get_price_tier(None) == eng.UNPRICED_TIER


def test_existing_prices_do_not_move_with_the_new_spelling():
    row = lambda name, kind: {"Vehicle Name": name, "Type": kind}
    assert eng.estimate_value(row("2026 Honda CR-V", "New")) == \
        eng.estimate_value(row("2026 Honda Cr V", "New")) == 35000
    assert eng.estimate_value(row("2026 Ford F 150", "New")) == 60000


def site_rows(domain, makes, n=6):
    return [(page(domain, "new", f"2026-{makes[i % len(makes)]}-Model{i}", 400 + hash(domain) % 50 + i), LISTED, 1)
            for i in range(n)]


def test_a_one_make_site_is_a_rooftop_and_never_the_group_name():
    rows = site_rows(RARE, ["Ineos"]) + site_rows(ONE, ["Subaru"]) + \
        site_rows(GROUP, ["Subaru", "Honda", "Ford"])
    df = frame(rows)
    rooftops = eng.single_make_sites(df)
    assert rooftops == {RARE, ONE}
    # The old guess from the domain calls all three group sites; the data says otherwise.
    assert eng.is_group_site_url(f"https://{RARE}/", True) is True
    assert eng.is_group_site_url(f"https://{RARE}/", True, rooftops) is False
    assert eng.is_group_site_url(f"https://{GROUP}/", True, rooftops) is True
    # A filled-in DealerNames flag still wins.
    eng.new_state(dealer_group_flags={RARE: True})
    assert eng.is_group_site_url(f"https://{RARE}/", True, rooftops) is True


def facts_for(df, **kw):
    vdp = df[df["Category"].str.contains("VDP")]
    sold = vdp[vdp["Is Sold"]]
    return eng.build_facts_json(df, vdp, sold, None, {"min_visitors": 1, "vdp_mode": "off"},
                                "Auto Group (2 Sites)", report_month=(2026, 11), **kw)


def test_facts_group_name_and_store_figures():
    df = eng.normalize_report_frame(group_frame())
    stores = eng.store_frame(df)
    facts = facts_for(df, store_vdp_df=stores, store_sold_df=stores[stores["Is Sold"]])
    assert "group_name" not in facts["meta"]              # no rep name, no single group site
    by_site = facts["by_site"]
    assert (by_site["store-one-test"]["vehicles_shopped"], by_site["store-one-test"]["vehicles_sold"]) == (3, 2)
    assert (by_site["store-two-test"]["vehicles_shopped"], by_site["store-two-test"]["vehicles_sold"]) == (4, 1)
    assert (facts["totals"]["vehicles_shopped"], facts["totals"]["vehicles_sold"]) == (5, 2)
    assert facts_for(df, group_name="QA-TEST Auto Group")["meta"]["group_name"] == "QA-TEST Auto Group"


def test_facts_count_fallback_priced_vehicles_and_keep_them_in_dollars():
    df = frame([(page(ONE, "new", "2026-Zzyzx-Roadster", 300), SOLD, 2),
                (page(ONE, "new", "2026-Subaru-Forester", 301), SOLD, 2)])
    totals = facts_for(df)["totals"]
    assert totals["fallback_priced_vehicles"] == 1 and totals["est_revenue_sold"] == 67000
    assert "unpriced_vehicles" not in totals


def test_facts_name_the_group_only_from_a_real_group_site():
    df = frame(site_rows(RARE, ["Ineos"]) + site_rows(ONE, ["Subaru"])
               + site_rows(GROUP, ["Subaru", "Honda", "Ford"]))
    facts = facts_for(df)
    flags = {s["domain"]: s["is_group_site"] for s in facts["sites"]}
    assert flags == {RARE: False, ONE: False, GROUP: True}
    assert facts["meta"]["group_name"] == GROUP           # the group site's own name
    assert facts["meta"]["report_id"] == "Auto Group (2 Sites)"
