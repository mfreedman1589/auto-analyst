"""Engine settings. Everything the Streamlit script used to read from
st.secrets at import time is a field here, so the engine never reads
configuration on its own."""
from dataclasses import dataclass
from typing import Optional

# The Inventory Search API. Requests to this endpoint are shaped differently
# (rows capped at 50, year lists instead of year_range) and a store pull on it
# falls back to per-vehicle lookups; see marketcheck._mc_request.
SEARCH_ENDPOINT = "https://api.marketcheck.com/v2/search/car/active"
DEALER_INVENTORY_ENDPOINT = "https://api.marketcheck.com/v2/dealerships/inventory"


@dataclass
class EngineConfig:
    # --- MarketCheck (None key = MarketCheck off) ---
    marketcheck_key: Optional[str] = None
    marketcheck_endpoint: str = DEALER_INVENTORY_ENDPOINT
    page_size: int = 10            # listings per call
    page_cap: int = 500            # pagination ceiling per inventory slice
    budget: int = 75               # calls per budget pass
    monthly_cap: int = 450         # month-wide ceiling across all runs; 0 = off
    cache_days: int = 7            # how long an ACTIVE answer / complete pull is trusted; 0 = cache off
    auto_continue: int = 1         # 1 = up to 4 budget passes per run, 0 = one pass
    min_unresolved: int = 10       # a domain routes to MarketCheck at this many unchecked pages
    # Endpoint for the per-vehicle route (vin= lookups). None = marketcheck_endpoint.
    vehicle_lookup_endpoint: Optional[str] = None

    # --- Page scan politeness ---
    max_workers: int = 30
    per_domain_concurrency: Optional[int] = 4        # None = unlimited
    per_domain_min_gap_seconds: float = 0.15         # between request starts on one domain
    blocked_domain_breaker: Optional[int] = 8        # consecutive firewall blocks; None = off

    # --- /used <-> /cpo recheck of a listing-ID page that is not found ---
    recheck_limit: int = 300                         # extra page checks per report; 0 = off
    recheck_timeout: float = 4                       # seconds; one try, no retries

    def vehicle_endpoint(self):
        return self.vehicle_lookup_endpoint or self.marketcheck_endpoint

    def auto_passes(self):
        return 4 if self.auto_continue else 1
