"""The MarketCheck call governor: per-run budget, monthly cap, refusals."""
import pytest

from auto_analyst_engine.marketcheck import _MCGovernor, _MCStop


class Resp:
    def __init__(self, status=200, text=""):
        self.status_code, self.text = status, text


class Sess:
    def __init__(self, answers=None):
        self.answers = list(answers or [])
        self.n = 0

    def get(self, *a, **k):
        self.n += 1
        ans = self.answers.pop(0) if self.answers else Resp()
        if isinstance(ans, Exception):
            raise ans
        return ans


def test_budget_is_a_hard_ceiling():
    s = Sess()
    gov = _MCGovernor(s, budget=3)
    for _ in range(3):
        gov.get("u")
    with pytest.raises(_MCStop) as e:
        gov.get("u")
    assert e.value.reason == "budget" and s.n == 3 and gov.count == 3
    with pytest.raises(_MCStop):          # and it stays stopped
        gov.get("u")
    assert s.n == 3


def test_monthly_cap_counts_what_the_month_already_used():
    s = Sess()
    gov = _MCGovernor(s, budget=75, month_used=448, month_cap=450)
    gov.get("u")
    gov.get("u")
    with pytest.raises(_MCStop) as e:
        gov.get("u")
    assert e.value.reason == "monthly" and s.n == 2


def test_month_already_at_cap_spends_nothing():
    s = Sess()
    gov = _MCGovernor(s, budget=75, month_used=450, month_cap=450)
    with pytest.raises(_MCStop):
        gov.get("u")
    assert s.n == 0


def test_cap_zero_means_no_monthly_limit():
    s = Sess()
    gov = _MCGovernor(s, budget=5, month_used=10_000, month_cap=0)
    gov.get("u")
    assert s.n == 1


@pytest.mark.parametrize("status", [401, 403, 429])
def test_refusal_stops_the_phase_at_once(status):
    gov = _MCGovernor(Sess([Resp(status)]), budget=75)
    with pytest.raises(_MCStop) as e:
        gov.get("u")
    assert e.value.reason == "limit"


def test_three_failures_in_a_row_stop_the_phase_and_redact_the_key():
    gov = _MCGovernor(Sess([Resp(500, "boom api_key=SECRETSECRET"), Resp(502), Resp(503)]), budget=75)
    gov.get("u")
    gov.get("u")
    with pytest.raises(_MCStop) as e:
        gov.get("u")
    assert e.value.reason == "errors"
    gov2 = _MCGovernor(Sess([Resp(500, "boom api_key=SECRETSECRET")]), budget=75)
    gov2.get("u")
    assert "SECRETSECRET" not in gov2.last_error
