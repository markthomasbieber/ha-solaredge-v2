"""Offline logic tests with stub modules (HA/aiohttp not installable here)."""

import asyncio
import importlib.util
import sys
import types
from datetime import datetime, timedelta, timezone

ROOT = __file__.rsplit("/tests/", 1)[0] + "/custom_components/solaredge_v2"


def stub(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


# ---- aiohttp stubs
class ClientError(Exception): ...
class ClientResponseError(ClientError):
    def __init__(self, status=0, msg=""):
        super().__init__(msg); self.status = status
stub("aiohttp", ClientError=ClientError, ClientResponseError=ClientResponseError,
     ClientResponse=object, ClientSession=object)

# ---- homeassistant stubs (only what coordinator/api need)
NOW = [datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)]
SUN = [True]
class DataUpdateCoordinator:
    def __class_getitem__(cls, item): return cls
    def __init__(self, hass, logger, config_entry=None, name=None, update_interval=None):
        self.hass = hass; self.config_entry = config_entry
class UpdateFailed(Exception): ...
class ConfigEntryAuthFailed(Exception): ...
class Store:
    def __class_getitem__(cls, item): return cls
    def __init__(self, *a, **k): self.saved = None
    async def async_load(self): return None
    def async_delay_save(self, fn, delay): self.saved = fn()
stub("homeassistant"); stub("homeassistant.config_entries", ConfigEntry=object)
stub("homeassistant.core", HomeAssistant=object)
stub("homeassistant.exceptions", ConfigEntryAuthFailed=ConfigEntryAuthFailed)
stub("homeassistant.helpers"); stub("homeassistant.helpers.storage", Store=Store)
stub("homeassistant.helpers.sun", is_up=lambda hass: SUN[0])
stub("homeassistant.helpers.update_coordinator", DataUpdateCoordinator=DataUpdateCoordinator, UpdateFailed=UpdateFailed)
stub("homeassistant.util"); stub("homeassistant.util.dt", now=lambda: NOW[0])
sys.modules["homeassistant.util"].dt = sys.modules["homeassistant.util.dt"]

# load package modules
pkg = types.ModuleType("solaredge_v2"); pkg.__path__ = [ROOT]; sys.modules["solaredge_v2"] = pkg
def load(name):
    spec = importlib.util.spec_from_file_location(f"solaredge_v2.{name}", f"{ROOT}/{name}.py")
    m = importlib.util.module_from_spec(spec); sys.modules[spec.name] = m; spec.loader.exec_module(m); return m
const = load("const"); api = load("api"); coord = load("coordinator")


class FakeResp:
    def __init__(self, status, body=None, headers=None):
        self.status = status; self._body = body or {}; self.headers = headers or {}
    async def json(self, content_type=None): return self._body
    async def text(self): return str(self._body)


def run(coro): return asyncio.run(coro)


def test_units():
    assert api.energy_to_wh(2, "KWH") == 2000
    assert api.energy_to_wh(1.5, "mwh") == 1_500_000
    assert api.power_to_w(1.2, "KW") == 1200
    assert api.energy_to_wh(None, "WH") is None


def test_error_mapping():
    cases = [
        (FakeResp(401), api.SolarEdgeV2AuthError),
        (FakeResp(403), api.SolarEdgeV2Forbidden),
        (FakeResp(404), api.SolarEdgeV2NotFound),
        (FakeResp(429, headers={"x-ratelimit-remaining-minute": "0", "retry-after": "12"}), api.SolarEdgeV2RateLimited),
        (FakeResp(429, headers={"x-ratelimit-remaining-minute": "7"}), api.SolarEdgeV2CreditsExhausted),
        (FakeResp(500), api.SolarEdgeV2Error),
    ]
    for resp, exc in cases:
        async def req(*a, resp=resp, **k): return resp
        try:
            run(api.SolarEdgeV2Api(req).overview(1)); raise AssertionError("no raise")
        except exc:
            pass
    # refresh rejected by token endpoint -> auth error
    async def bad(*a, **k): raise ClientResponseError(400, "invalid_grant")
    try:
        run(api.SolarEdgeV2Api(bad).overview(1)); raise AssertionError
    except api.SolarEdgeV2AuthError:
        pass


def test_latest_power_skips_nulls_and_sends_utc():
    seen = {}
    async def req(method, url, params=None, headers=None):
        seen.update(params)
        return FakeResp(200, {"unit": "KW", "values": [
            {"timestamp": "t1", "value": 1.0}, {"timestamp": "t2", "value": 2.5},
            {"timestamp": "t3", "value": None}]})
    w, ts = run(api.SolarEdgeV2Api(req).latest_power(1, NOW[0]))
    assert (w, ts) == (2500.0, "t2"), (w, ts)
    assert seen["from"].endswith("Z") and seen["resolution"] == "QUARTER_HOUR"


def test_latest_power_skips_unfinished_interval():
    cst = timezone(timedelta(hours=-6))
    async def req(*a, **k):
        return FakeResp(200, {"unit": "W", "values": [
            {"timestamp": "2026-12-30T10:30:00-06:00", "value": 8600.0},
            {"timestamp": "2026-12-30T10:45:00-06:00", "value": 9100.0},
            {"timestamp": "2026-12-30T11:00:00-06:00", "value": 4354.9}]})
    client = api.SolarEdgeV2Api(req)
    # One minute into the 11:00 interval: use the finished 10:45 one.
    now = datetime(2026, 12, 30, 11, 0, 58, tzinfo=cst)
    assert run(client.latest_power(1, now)) == (9100.0, "2026-12-30T10:45:00-06:00")
    # Same instant expressed in UTC.
    assert run(client.latest_power(1, now.astimezone(timezone.utc)))[0] == 9100.0
    # The 11:00 interval counts as soon as it has ended.
    now = datetime(2026, 12, 30, 11, 15, tzinfo=cst)
    assert run(client.latest_power(1, now)) == (4354.9, "2026-12-30T11:00:00-06:00")
    # Only an unfinished interval available: no reading rather than a wrong one.
    async def only(*a, **k):
        return FakeResp(200, {"unit": "W", "values": [
            {"timestamp": "2026-12-30T11:00:00-06:00", "value": 4354.9}]})
    now = datetime(2026, 12, 30, 11, 0, 58, tzinfo=cst)
    assert run(api.SolarEdgeV2Api(only).latest_power(1, now)) == (None, None)


def make_coordinator(options=None):
    calls = []
    class FakeApi:
        async def lifetime_energy_wh(self, s): calls.append("lifetime"); return 1000.0 + len(calls), "x"
        async def latest_power(self, s, now): calls.append("power"); return 1500.0, "b"
        async def overview(self, s): calls.append("overview"); return {"production": {"total": 5, "unit": "KWH"}}
    entry = types.SimpleNamespace(options=options or {}, entry_id="e1")
    c = coord.SolarEdgeV2Coordinator(object(), entry, FakeApi(), 4275606)
    run(c.async_load_usage())
    return c, calls


def tick(c, minutes):
    NOW[0] = NOW[0] + timedelta(minutes=minutes)
    return run(c._async_update_data())


def test_daylight_schedule_and_night_sweep():
    NOW[0] = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc); SUN[0] = True
    c, calls = make_coordinator()
    tick(c, 0)
    assert calls == ["lifetime", "power", "overview"]
    for _ in range(12):  # one hour in 5-min ticks
        tick(c, 5)
    # after 60 min: power twice more (30, 60), lifetime once more (60)
    assert calls.count("power") == 3 and calls.count("lifetime") == 2 and calls.count("overview") == 1, calls
    SUN[0] = False
    n = len(calls)
    d = tick(c, 5)
    assert calls[n:] == ["lifetime", "overview"] and d.power_w == 0.0
    for _ in range(24):
        tick(c, 5)
    assert len(calls) == n + 2, "no polling at night after the sweep"
    SUN[0] = True
    tick(c, 5)
    assert calls[-3:] == ["lifetime", "power", "overview"]


def test_budget_economy_and_exhausted():
    NOW[0] = datetime(2026, 6, 2, 12, 0, tzinfo=timezone.utc); SUN[0] = True
    c, calls = make_coordinator({"monthly_budget": 100})
    c._usage["calls"] = 40  # 40% used on day 2 -> ahead of pace -> economy
    d = tick(c, 0)
    assert d.budget_mode == "economy", d.budget_mode
    c._usage["calls"] = 100
    n = len(calls)
    d = tick(c, 60)
    assert d.budget_mode == "exhausted" and len(calls) == n
    # new month resets
    NOW[0] = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
    d = tick(c, 0)
    assert d.calls_this_month == 3 and d.budget_mode == "normal"


def test_lifetime_never_decreases():
    NOW[0] = datetime(2026, 6, 3, 12, 0, tzinfo=timezone.utc); SUN[0] = True
    c, calls = make_coordinator()
    tick(c, 0)
    first = c.data if hasattr(c, "data") else c._state
    c._state.lifetime_wh = 10_000_000
    tick(c, 65)
    assert c._state.lifetime_wh == 10_000_000


def test_credit_limit_429_pauses_month():
    NOW[0] = datetime(2026, 6, 4, 12, 0, tzinfo=timezone.utc); SUN[0] = True
    c, calls = make_coordinator()
    async def boom(s): raise api.SolarEdgeV2CreditsExhausted("Monthly credit limit reached.")
    c.api.lifetime_energy_wh = boom
    d = tick(c, 0)
    assert d.budget_mode == "exhausted"


def test_parse_callback():
    full = "https://my.home-assistant.io/redirect/oauth/?code=abc123&site_id=4275606"
    assert api.parse_callback(full) == ("abc123", 4275606)
    assert api.parse_callback("code=xyz&site_id=12") == ("xyz", 12)
    assert api.parse_callback("  justacode  ") == ("justacode", None)
    assert api.parse_callback("https://my.home-assistant.io/redirect/oauth/") == (None, None)
    assert api.parse_callback("") == (None, None)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
