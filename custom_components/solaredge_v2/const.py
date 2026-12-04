"""Constants for the SolarEdge V2 integration."""

from __future__ import annotations

from datetime import timedelta
import logging

DOMAIN = "solaredge_v2"
LOGGER = logging.getLogger(__package__)

API_BASE = "https://monitoringapi.solaredge.com/v2"
AUTHORIZE_URL = "https://connect.solaredge.com/authorize"
TOKEN_URL = f"{API_BASE}/oauth2/token"

# Only site-level data is needed; DEVICE_DATA is not requested.
OAUTH_SCOPE = "SITE_DATA"
# Registered as the app's redirect URL. SolarEdge Connect does not echo the OAuth
# "state", so the browser lands here with ?code=...&site_id=... and the user
# pastes that address back into the config flow.
REDIRECT_URI = "https://my.home-assistant.io/redirect/oauth"

CONF_SITE_ID = "site_id"
CONF_SITE_NAME = "site_name"

# Options
CONF_POWER_INTERVAL = "power_interval"
CONF_LIFETIME_INTERVAL = "lifetime_interval"
CONF_OVERVIEW_INTERVAL = "overview_interval"
CONF_MONTHLY_BUDGET = "monthly_budget"

# Defaults sized for the SolarEdge Free tier (2,000 credits / month, 1 credit
# per successful call). Polling only happens while the sun is up, plus one
# sweep after sunset. Worst case (≈17 h of daylight in an Edmonton June):
#   power 34 + lifetime 18 + overview 10 ≈ 62 calls/day ≈ 1,860/month.
DEFAULT_POWER_INTERVAL = 30  # minutes
DEFAULT_LIFETIME_INTERVAL = 60  # minutes
DEFAULT_OVERVIEW_INTERVAL = 120  # minutes
DEFAULT_MONTHLY_BUDGET = 1900  # credits; keeps ~5% headroom under 2,000

MIN_INTERVAL = 15  # API minimum useful resolution
MAX_BUDGET = 2000

# How often the coordinator wakes up to decide whether anything is due.
TICK_INTERVAL = timedelta(minutes=5)

# When usage runs ahead of the month's pace by this much, intervals double.
ECONOMY_MARGIN = 0.10

BUDGET_NORMAL = "normal"
BUDGET_ECONOMY = "economy"
BUDGET_EXHAUSTED = "exhausted"

STORAGE_VERSION = 1
