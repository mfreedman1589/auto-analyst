"""Shared test helpers. No test here touches the network: pages are served by
FakeSession from synthetic fixtures and MarketCheck is the deterministic fake
from proof/. Dealer names, domains and VINs are all made up."""
import os
import sys

import pytest
import requests

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "proof"))

import auto_analyst_engine as eng                      # noqa: E402
from fake_marketcheck import FakeMarketCheck           # noqa: E402

MOTORS = "qatestmotors.test"      # answers normally
FORD = "qatestford.test"          # firewall-blocked


def vin(n):
    """A synthetic, plausible-looking VIN (never a real one)."""
    return f"1HGTESTVH{n:08d}"


def vdp(domain, n, year=2025, cond="new", model="ford-f-150"):
    return f"https://www.{domain}/inventory/{cond}-{year}-{model}-{vin(n)}/"


def fixture(name, **repl):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        text = f.read()
    for k, v in repl.items():
        text = text.replace(f"__{k}__", v)
    return text


class FakeResponse:
    def __init__(self, status, text="", url=""):
        self.status_code, self.text, self.url = status, text, url


class FakeSession:
    """pages: {url: (status, html)} or {url: (status, html, final_url)};
    anything else answers 404. A domain in `blocked` answers 403 for every page.
    MarketCheck requests go to the fake."""

    def __init__(self, pages=None, blocked=(), marketcheck=None):
        self.pages = dict(pages or {})
        self.blocked = set(blocked)
        self.marketcheck = marketcheck
        self.fetched = []

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
        if "api.marketcheck.com" in url:
            req = requests.Request("GET", url, params=params).prepare()
            return self.marketcheck.handle(req)
        self.fetched.append(url)
        host = url.split("/")[2].replace("www.", "")
        if host in self.blocked:
            return FakeResponse(403, fixture("firewall.html"), url)
        entry = self.pages.get(url)
        if entry is None:
            return FakeResponse(404, fixture("not_found.html"), url)
        status, text = entry[0], entry[1]
        return FakeResponse(status, text, entry[2] if len(entry) > 2 else url)

    def mount(self, *a, **k):
        pass


def rows_for(urls, visits=3):
    import pandas as pd
    df = pd.DataFrame({"Page Url": list(urls),
                       "Attributed Unique Visitors": [visits] * len(urls)})
    return eng.prepare_page_visits(df).rows


@pytest.fixture(autouse=True)
def fresh_engine(monkeypatch):
    """Each test gets its own engine state, and time.sleep is a no-op (the
    governor paces every MarketCheck call by 0.22s)."""
    eng.new_state()
    monkeypatch.setattr("auto_analyst_engine.marketcheck.time.sleep", lambda s: None)
    yield


def mc_config(**kw):
    base = dict(marketcheck_key="test-key", per_domain_min_gap_seconds=0.0)
    base.update(kw)
    return eng.EngineConfig(**base)
