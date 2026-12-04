"""Data coordinator for SolarEdge V2: daylight-aware polling on a credit budget."""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.sun import is_up
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    SolarEdgeV2Api,
    SolarEdgeV2AuthError,
    SolarEdgeV2CreditsExhausted,
    SolarEdgeV2Error,
    SolarEdgeV2RateLimited,
)
from .const import (
    BUDGET_ECONOMY,
    BUDGET_EXHAUSTED,
    BUDGET_NORMAL,
    CONF_LIFETIME_INTERVAL,
    CONF_MONTHLY_BUDGET,
    CONF_OVERVIEW_INTERVAL,
    CONF_POWER_INTERVAL,
    DEFAULT_LIFETIME_INTERVAL,
    DEFAULT_MONTHLY_BUDGET,
    DEFAULT_OVERVIEW_INTERVAL,
    DEFAULT_POWER_INTERVAL,
    DOMAIN,
    ECONOMY_MARGIN,
    LOGGER,
    STORAGE_VERSION,
    TICK_INTERVAL,
)


@dataclass
class SolarEdgeData:
    """Latest values plus bookkeeping exposed to entities."""

    overview: dict[str, Any] | None = None
    overview_updated: datetime | None = None
    power_w: float | None = None
    power_bucket: str | None = None
    power_updated: datetime | None = None
    lifetime_wh: float | None = None
    lifetime_reported: str | None = None
    lifetime_updated: datetime | None = None
    calls_this_month: int = 0
    budget_mode: str = BUDGET_NORMAL
    daylight: bool = True
    last_error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class SolarEdgeV2Coordinator(DataUpdateCoordinator[SolarEdgeData]):
    """Decides every tick which endpoints are due, within the monthly budget."""

    config_entry: ConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, api: SolarEdgeV2Api, site_id: int
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{site_id}",
            update_interval=TICK_INTERVAL,
        )
        self.api = api
        self.site_id = site_id
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.usage"
        )
        self._usage: dict[str, Any] = {"month": "", "calls": 0}
        # True once we've polled in daylight since the last after-dark sweep.
        self._sweep_pending = False
        self._exhausted_month: str | None = None
        self._state = SolarEdgeData()

    # ----------------------------------------------------------------- budget
    async def async_load_usage(self) -> None:
        """Load the persisted monthly call counter."""
        stored = await self._store.async_load()
        if stored:
            self._usage = {"month": stored.get("month", ""), "calls": int(stored.get("calls", 0))}
            self._exhausted_month = stored.get("exhausted_month")
        self._roll_month(dt_util.now())

    def _roll_month(self, now: datetime) -> None:
        month = now.strftime("%Y-%m")
        if self._usage.get("month") != month:
            self._usage = {"month": month, "calls": 0}
            self._exhausted_month = None
            self._save_usage()

    def _save_usage(self) -> None:
        self._store.async_delay_save(
            lambda: {**self._usage, "exhausted_month": self._exhausted_month}, 30
        )

    def _count_call(self) -> None:
        self._usage["calls"] = int(self._usage.get("calls", 0)) + 1
        self._save_usage()

    def _budget_mode(self, now: datetime) -> str:
        budget = int(self.config_entry.options.get(CONF_MONTHLY_BUDGET, DEFAULT_MONTHLY_BUDGET))
        calls = int(self._usage.get("calls", 0))
        if self._exhausted_month == self._usage.get("month") or calls >= budget:
            return BUDGET_EXHAUSTED
        days = calendar.monthrange(now.year, now.month)[1]
        elapsed = ((now.day - 1) + now.hour / 24 + now.minute / 1440) / days
        if calls / budget > elapsed + ECONOMY_MARGIN:
            return BUDGET_ECONOMY
        return BUDGET_NORMAL

    def _interval(self, key: str, default: int, mode: str) -> timedelta:
        minutes = int(self.config_entry.options.get(key, default))
        if mode == BUDGET_ECONOMY:
            minutes *= 2
        return timedelta(minutes=minutes)

    @staticmethod
    def _due(last: datetime | None, interval: timedelta, now: datetime) -> bool:
        # Small grace so a 30-min interval isn't pushed to 35 min by tick drift.
        return last is None or now - last >= interval - timedelta(seconds=90)

    # ----------------------------------------------------------------- update
    async def _async_update_data(self) -> SolarEdgeData:
        now = dt_util.now()
        self._roll_month(now)
        data = self._state
        daylight = is_up(self.hass)
        data.daylight = daylight
        mode = self._budget_mode(now)

        wanted: list[str] = []
        if mode != BUDGET_EXHAUSTED:
            if daylight:
                self._sweep_pending = True
                if self._due(data.lifetime_updated, self._interval(CONF_LIFETIME_INTERVAL, DEFAULT_LIFETIME_INTERVAL, mode), now):
                    wanted.append("lifetime")
                if self._due(data.power_updated, self._interval(CONF_POWER_INTERVAL, DEFAULT_POWER_INTERVAL, mode), now):
                    wanted.append("power")
                if self._due(data.overview_updated, self._interval(CONF_OVERVIEW_INTERVAL, DEFAULT_OVERVIEW_INTERVAL, mode), now):
                    wanted.append("overview")
            elif self._sweep_pending or data.lifetime_updated is None:
                # One sweep after dark (or at startup) to capture the day's totals.
                wanted.extend(["lifetime", "overview"])
                self._sweep_pending = False

        if not daylight:
            # Nothing is produced at night; report a true zero instead of a
            # stale afternoon reading.
            data.power_w = 0.0

        errors: list[str] = []
        for what in wanted:
            try:
                await self._fetch(what, now)
            except SolarEdgeV2AuthError as err:
                raise ConfigEntryAuthFailed(f"SolarEdge rejected the token: {err}") from err
            except SolarEdgeV2RateLimited as err:
                LOGGER.debug("Rate limited by SolarEdge: %s", err)
                break
            except SolarEdgeV2CreditsExhausted:
                LOGGER.warning(
                    "SolarEdge monthly credit limit reached; pausing until next month"
                )
                self._exhausted_month = self._usage.get("month")
                self._save_usage()
                break
            except SolarEdgeV2Error as err:
                errors.append(f"{what}: {err}")

        data.calls_this_month = int(self._usage.get("calls", 0))
        data.budget_mode = self._budget_mode(now)
        data.last_error = "; ".join(errors) or None

        if errors and data.lifetime_wh is None and data.overview is None:
            raise UpdateFailed("; ".join(errors))
        for msg in errors:
            LOGGER.warning("SolarEdge update failed for %s", msg)
        return data

    async def _fetch(self, what: str, now: datetime) -> None:
        data = self._state
        if what == "lifetime":
            wh, reported = await self.api.lifetime_energy_wh(self.site_id)
            self._count_call()
            # Never let the counter go backwards (would corrupt energy stats).
            if wh is not None and (data.lifetime_wh is None or wh >= data.lifetime_wh):
                data.lifetime_wh = wh
                data.lifetime_reported = reported
            data.lifetime_updated = now
        elif what == "power":
            watts, bucket = await self.api.latest_power(self.site_id, now)
            self._count_call()
            data.power_w = watts if watts is not None else data.power_w
            data.power_bucket = bucket
            data.power_updated = now
        elif what == "overview":
            data.overview = await self.api.overview(self.site_id)
            self._count_call()
            data.overview_updated = now
