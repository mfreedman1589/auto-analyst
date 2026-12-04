import subprocess
import sys

from conftest import ROOT, eng


def test_import_pulls_in_no_app_dependencies():
    """The engine must import without Streamlit, Sheets, plotting or deck
    libraries, and without touching the network or any settings."""
    code = (
        "import sys, socket\n"
        "def _no_net(*a, **k): raise AssertionError('network at import')\n"
        "socket.socket.connect = _no_net\n"
        "import auto_analyst_engine\n"
        "banned = ('streamlit', 'streamlit_gsheets', 'plotly', 'fpdf', 'matplotlib', 'pptx')\n"
        "print([m for m in sys.modules if m.split('.')[0] in banned])\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


def test_config_defaults():
    c = eng.EngineConfig()
    assert c.marketcheck_key is None
    assert c.marketcheck_endpoint == "https://api.marketcheck.com/v2/dealerships/inventory"
    assert (c.page_size, c.page_cap, c.budget, c.monthly_cap) == (10, 500, 75, 450)
    assert (c.cache_days, c.auto_continue, c.min_unresolved) == (7, 1, 10)
    assert (c.max_workers, c.per_domain_concurrency, c.per_domain_min_gap_seconds,
            c.blocked_domain_breaker) == (30, 4, 0.15, 8)


def test_state_is_fresh_per_new_state():
    eng.HARVESTED_VINS["a|b"] = "X"
    eng.new_state()
    assert "a|b" not in eng.HARVESTED_VINS
