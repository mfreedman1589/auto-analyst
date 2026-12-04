"""Per-scan working state.

The Streamlit script kept this in module globals (HARVESTED_VINS,
HARVESTED_DEALER_NAMES) and in st.session_state (dealer_display_names,
dealer_group_flags). Streamlit re-executes the script on every run, so those
globals were fresh for each run and private to it. An imported package is
loaded once per process, so the same things live in a ScanState held in a
context variable instead: a caller starts a fresh one with new_state() (the
Streamlit app does this at the top of every script run) and run_scan() hands
it to its worker threads.

Code that never calls new_state() shares one process-wide default state.
"""
import contextvars
from collections.abc import MutableMapping
from contextlib import contextmanager
from dataclasses import dataclass, field

from .config import EngineConfig


@dataclass
class ScanState:
    harvested_vins: dict = field(default_factory=dict)          # "<domain>|<page id>" -> VIN
    harvested_dealer_names: dict = field(default_factory=dict)  # domain -> name read off its pages
    dealer_display_names: dict = field(default_factory=dict)    # domain -> name override (caller's)
    dealer_group_flags: dict = field(default_factory=dict)      # domain -> is-group-site override
    config: EngineConfig = field(default_factory=EngineConfig)
    partial_pulls: dict = field(default_factory=dict)           # domain -> VINs seen in an interrupted pull


_DEFAULT_STATE = ScanState()
_CURRENT = contextvars.ContextVar("auto_analyst_engine_state", default=None)


def current_state():
    s = _CURRENT.get()
    return s if s is not None else _DEFAULT_STATE


def set_state(state):
    """Make `state` current for this thread/context. Returns it."""
    _CURRENT.set(state)
    return state


def new_state(dealer_display_names=None, dealer_group_flags=None, config=None):
    """Start a fresh state for this thread/context and return it."""
    return set_state(ScanState(
        dealer_display_names=dict(dealer_display_names or {}),
        dealer_group_flags=dict(dealer_group_flags or {}),
        config=config or EngineConfig()))


@contextmanager
def use_state(state):
    token = _CURRENT.set(state)
    try:
        yield state
    finally:
        _CURRENT.reset(token)


def _cfg():
    return current_state().config


class _StateDict(MutableMapping):
    """A dict that lives on the current ScanState, so moved code can keep
    using the old global names."""
    def __init__(self, attr):
        self._attr = attr

    def _d(self):
        return getattr(current_state(), self._attr)

    def __getitem__(self, k):
        return self._d()[k]

    def __setitem__(self, k, v):
        self._d()[k] = v

    def __delitem__(self, k):
        del self._d()[k]

    def __iter__(self):
        return iter(self._d())

    def __len__(self):
        return len(self._d())

    def __contains__(self, k):
        return k in self._d()

    def __repr__(self):
        return repr(self._d())


# Real VINs discovered during the scan (for dealers whose URLs don't carry one).
HARVESTED_VINS = _StateDict("harvested_vins")
# Dealer names read off the dealers' own pages during the scan (domain -> name).
HARVESTED_DEALER_NAMES = _StateDict("harvested_dealer_names")
