"""Group and store vehicle counts. No network."""
import pandas as pd

from conftest import eng

ONE, TWO, GROUP = "store-one.test", "store-two.test", "group-site.test"
VIN_A = "1FTFW1E50NFA00001"
VIN_B = "1HGCV1F30NA000002"
LID = "LID:0a1b2c3d4e5f"


def test_stores_count_their_own_site_and_the_group_counts_once():
    pages = [
        [ONE, VIN_A, "S", "U", "Model A", 5],
        [TWO, VIN_A, "S", "U", "Model A", 3],      # the same car on the sister store
        [ONE, LID, "S", "U", "Model B", 2],
        [TWO, LID, "A", "U", "Model B", 1],        # still listed there: not sold anywhere
        [TWO, VIN_B, "A", "N", "Model C", 4],
        [ONE, "", "S", "U", "Model D", 1],         # no key: its own vehicle
        [ONE, "", "E", "N", "Model D", 1],
    ]
    out = eng.count_vehicles(pages, {ONE: "one", TWO: "two"})
    assert (out["group"]["viewed"], out["group"]["sold"]) == (5, 2)
    assert (out["stores"]["one"]["viewed"], out["stores"]["one"]["sold"]) == (4, 2)
    assert (out["stores"]["two"]["viewed"], out["stores"]["two"]["sold"]) == (3, 1)
    assert out["store_sum"] == {"viewed": 7, "sold": 3}
    assert out["stores_exceed_group"] is True
    assert out["group"]["no_vin"] == 3 and out["group"]["unread"] == 1


def test_no_shared_cars_means_store_rows_add_up():
    pages = [[ONE, VIN_A, "S", "U", "", 5], [TWO, VIN_B, "A", "N", "", 4]]
    out = eng.count_vehicles(pages, {ONE: "one", TWO: "two"})
    assert out["store_sum"] == {"viewed": 2, "sold": 1}
    assert out["stores_exceed_group"] is False


def test_group_site_shows_views_only_and_can_keep_a_car_listed():
    pages = [[ONE, VIN_A, "S", "U", "Model A", 5], [GROUP, VIN_A, "A", "U", "Model A", 9],
             [GROUP, VIN_B, "S", "N", "Model C", 1]]
    out = eng.count_vehicles(pages, {ONE: "one"}, group_sites=[GROUP])
    assert (out["group"]["viewed"], out["group"]["sold"]) == (1, 0)
    assert out["group_sites"][GROUP]["viewed"] == 2
    assert "sold" not in out["group_sites"][GROUP]


def test_failed_site_rule_is_opt_in():
    pages = [[ONE, f"LID:{i:012x}", "S", "U", "", 1] for i in range(10)] + [[TWO, VIN_B, "A", "N", "", 1]]
    sites = {ONE: "one", TWO: "two"}
    assert eng.count_vehicles(pages, sites)["group"]["sold"] == 10
    out = eng.count_vehicles(pages, sites, failed_min_pages=10)
    assert out["failed"] == [ONE] and "one" not in out["stores"] and out["group"]["sold"] == 0


def test_vehicle_pages_reads_every_copy_of_a_deduplicated_frame():
    df = pd.DataFrame({
        "Page Url": [f"https://www.{ONE}/used/2023-make-model-0a1b2c3d4e5f",
                     f"https://www.{TWO}/cpo/2023-make-model-0a1b2c3d4e5f",
                     f"https://www.{TWO}/new/2025-make-model-cccccccccccc",
                     f"https://www.{ONE}/"],
        "Attributed Unique Visitors": [5, 3, 2, 40],
        "Category": ["Used VDP", "Used VDP", "New VDP", "Homepage"],
        "Dealer": ["One", "Two", "Two", "One"],
        "Sold_Status": ["SOLD (404 Error)", "SOLD (404 Error)", "Available", None],
        "VIN": [None, None, VIN_B, None]})
    df["Is Sold"] = df["Sold_Status"].astype(str).str.startswith("SOLD")
    deduped = eng.dedupe_vehicles_by_vin(df)
    assert (deduped["Category"].str.contains("VDP")).sum() == 2
    pages = eng.vehicle_pages(deduped)
    assert [p[:3] for p in pages] == [[ONE, LID, "S"], [TWO, LID, "S"], [TWO, VIN_B, "A"]]
    assert [p[3] for p in pages] == ["U", "U", "N"] and [p[5] for p in pages] == [5, 3, 2]
    out = eng.count_vehicles(pages, {ONE: "one", TWO: "two"})
    assert (out["group"]["viewed"], out["group"]["sold"]) == (2, 1)
    assert out["stores"]["one"]["sold"] == 1 and out["stores"]["two"]["sold"] == 1
