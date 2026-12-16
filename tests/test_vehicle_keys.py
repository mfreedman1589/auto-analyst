"""Listing-ID vehicle keys and joined-address rows. No network."""
import pandas as pd

from conftest import eng

VIN_A = "1FTFW1E50NFA00001"
VIN_B = "1HGCV1F30NA000002"


def frame(rows):
    df = pd.DataFrame(rows, columns=["Page Url", "Attributed Unique Visitors", "Category",
                                     "Dealer", "Sold_Status", "VIN"])
    df["Is Sold"] = df["Sold_Status"].astype(str).str.startswith("SOLD")
    return df


def vdp(df):
    return df[df["Category"].astype(str).str.contains("VDP", na=False)]


def test_listing_id_only_for_the_exact_shape():
    lid = eng.listing_id
    assert lid("https://www.store-one.test/used/2023-make-model-trim-0a1b2c3d4e5f") == "0a1b2c3d4e5f"
    assert lid("https://www.store-one.test/cpo/2023-make-model-0A1B2C3D4E5F/") == "0a1b2c3d4e5f"
    assert lid("https://www.store-one.test/new/2025-make-model-0a1b2c3d4e5f?x=1") == "0a1b2c3d4e5f"
    for other in (
            "https://www.store-one.test/used/make-model-0a1b2c3d4e5f",              # no model year
            "https://www.store-one.test/inventory/2023-make-model-0a1b2c3d4e5f",    # other prefix
            "https://www.store-one.test/used/2023-make-model-0a1b2c3d4e5",          # 11 characters
            "https://www.store-one.test/used/2023-make-model-0a1b2c3d4e5f6",        # 13 characters
            "https://www.store-one.test/used/2023-make-model-0a1b2c3d4e5g",         # not hex
            "https://www.store-one.test/used/2023-make-model-0a1b2c3d4e5f/cta",     # a deeper page
            "https://www.store-one.test/used/2023-make-model-0b4e4a42ac184abdfb3c758d6119b630.htm"):
        assert lid(other) is None, other


def test_a_vin_always_wins_and_other_links_keep_no_key():
    df = frame([
        ["https://www.store-one.test/used/2023-make-model-0a1b2c3d4e5f", 5, "Used VDP", "One", "Available", VIN_A],
        ["https://www.store-one.test/cpo/2023-make-model-0a1b2c3d4e5f", 2, "Used VDP", "One", "SOLD (404 Error)", None],
        ["https://www.store-one.test/used/2022-make-model-aaaaaaaaaaaa", 1, "Used VDP", "One", "SOLD (404 Error)", None],
        ["https://www.store-one.test/inventory/used-2022-make-model/123/", 1, "Used VDP", "One", "SOLD (404 Error)", None],
    ])
    keys = list(eng.vehicle_keys(df))
    assert keys[:3] == [VIN_A, VIN_A, "LID:aaaaaaaaaaaa"] and pd.isna(keys[3])


def test_one_car_across_prefixes_on_one_site():
    df = frame([
        ["https://www.store-one.test/used/2023-make-model-0a1b2c3d4e5f", 5, "Used VDP", "One", "SOLD (404 Error)", None],
        ["https://www.store-one.test/cpo/2023-make-model-0a1b2c3d4e5f", 2, "Used VDP", "One", "Available", None],
        ["https://www.store-one.test/used/2022-make-model-bbbbbbbbbbbb", 1, "Used VDP", "One", "SOLD (404 Error)", None],
    ])
    out = eng.dedupe_vehicles_by_vin(df)
    cars = vdp(out)
    assert len(cars) == 2
    assert int(cars["Is Sold"].sum()) == 1                 # the /cpo copy is still listed
    assert out["Attributed Unique Visitors"].sum() == 8    # visits never change
    assert list(out["Traffic Category"]) == ["Used VDP"] * 3


def test_one_car_across_sites_in_a_group():
    df = frame([
        ["https://www.store-one.test/used/2023-make-model-0a1b2c3d4e5f", 5, "Used VDP", "One", "SOLD (404 Error)", None],
        ["https://www.store-two.test/used/2023-make-model-0a1b2c3d4e5f", 3, "Used VDP", "Two", "SOLD (404 Error)", None],
        ["https://www.store-two.test/new/2025-make-model-cccccccccccc", 1, "New VDP", "Two", "Available", VIN_B],
    ])
    cars = vdp(eng.dedupe_vehicles_by_vin(df))
    assert len(cars) == 2 and int(cars["Is Sold"].sum()) == 1


def test_no_listing_ids_means_nothing_changes():
    df = frame([
        ["https://www.store-one.test/inventory/used-2022-make-model/123/", 4, "Used VDP", "One", "SOLD (404 Error)", None],
        ["https://www.store-one.test/inventory/used-2022-make-model/456/", 2, "Used VDP", "One", "SOLD (404 Error)", None],
        ["https://www.store-one.test/inventory/new-2025-make-model/789/", 1, "New VDP", "One", "Available", VIN_A],
    ])
    out = eng.dedupe_vehicles_by_vin(df)
    pd.testing.assert_frame_equal(out, df)


def test_joined_addresses_become_their_own_rows():
    a = "https://www.store-one.test/used/2023-make-model-0a1b2c3d4e5f"
    b = "https://www.store-one.test/used/2022-make-model-bbbbbbbbbbbb"
    c = "https://www.store-one.test/new/2025-make-model-cccccccccccc"
    df = pd.DataFrame({"Page Url": [a, a + "%0Ahttps:/www.store-one.test/used/2022-make-model-bbbbbbbbbbbb"
                                    + "%0D%0A" + c, "https://www.store-one.test/"],
                       "Attributed Unique Visitors": [4, 2, 9]})
    out, n = eng.split_joined_urls(df)
    assert n == 1
    assert dict(zip(out["Page Url"], out["Attributed Unique Visitors"])) == {
        a: 6, b: 2, c: 2, "https://www.store-one.test/": 9}
    same, none = eng.split_joined_urls(out)
    assert none == 0 and same is out


def test_prepare_splits_before_categorizing():
    a = "https://www.store-one.test/used/2023-make-model-0a1b2c3d4e5f"
    b = "https://www.store-one.test/used/2022-make-model-bbbbbbbbbbbb"
    prep = eng.prepare_page_visits(pd.DataFrame({
        "Page Url": [a + "%0A" + b, "https://www.store-one.test/"],
        "Attributed Unique Visitors": ["3", "1,200"]}))
    assert prep.joined_rows_split == 1
    assert set(prep.rows["Page Url"]) == {a, b, "https://www.store-one.test/"}
    assert not prep.rows["Page Url"].str.contains("%0A", case=False).any()
    assert prep.rows["Category"].notna().all()
