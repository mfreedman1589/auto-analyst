"""auto_analyst_engine: the Auto-Sales Analyst scan engine as an importable
package. No Streamlit, no secrets, no Google Sheets; nothing here touches the
network or reads configuration at import time. See README.md in this folder.
"""
from .config import EngineConfig, SEARCH_ENDPOINT, DEALER_INVENTORY_ENDPOINT
from .state import (ScanState, current_state, new_state, set_state, use_state,
                    HARVESTED_VINS, HARVESTED_DEALER_NAMES)
from .store import (MarketCheckStore, InMemoryStore, PostgrestStore, StoreError, shared_memory_store,
                    merge_inventory, inventory_view, empty_record)
from .vehicles import (normalize_model, decode_vehicle_text, canonical_model, split_make_model,
                       display_model_name, estimate_value, get_price_tier, get_year,
                       vin_check_digit_ok, is_plausible_vin, extract_vin, extract_type,
                       clean_name_universal, path_condition, place_tokens,
                       case_vehicle_name, NAME_CASE, UNPRICED_TIER,
                       fallback_priced, FALLBACK_PRICE)
from .dealers import (smart_dealer_name, is_group_site_url, dealer_display_name,
                      harvest_names_for_unnamed, resolve_dealer_names,
                      harvest_dealer_name_from_html, single_make_sites)
from .pages import (categorize, is_ad_tracker_url, is_model_landing_page, model_landing_mask,
                    is_research_page, normalize_report_frame, traffic_category,
                    dedupe_vehicles_by_vin, url_key, normalize_vdp_url, clean_scan_url,
                    listing_id, listing_prefix_swaps, vehicle_keys, split_joined_urls, page_id)
from .facts import priced_tier_counts, has_hybrid_versions, HYBRID_NOTE
from .counting import (count_vehicles, vehicle_pages, page_state, unconfirmed_404_sites,
                       store_frame, LISTING_KEY_PREFIX)
from .checker import scan_url, check_universal_status, harvest_vin_from_html
from .marketcheck import (resolve_dealer_marketcheck, redact_secrets, _MCGovernor, _MCStop,
                          _mc_pull, _mc_resolve_vins, _mc_apply_by_url)
from .facts import (FACTS_SCHEMA_VERSION, APP_BUILD, build_facts_json, facts_filename,
                    high_engagement_stats, _facts_block, _site_data_status)
from .scan import (run_scan, estimate_marketcheck, probe_listing_counts, prepare_page_visits, PreparedRows,
                   VisitsColumnNotFound, ScanResult, ScanSummary, MarketCheckSummary,
                   DomainGate, DictPageCache, default_session)

__version__ = "0.1.0"
