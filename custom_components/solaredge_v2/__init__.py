"""SolarEdge V2: Monitoring API V2 (OAuth) integration for Home Assistant."""

from __future__ import annotations

from typing import Any

from aiohttp import ClientResponse, ClientResponseError

from datetime import datetime, timedelta

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_entry_oauth2_flow
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .api import SolarEdgeV2Api, SolarEdgeV2AuthError, SolarEdgeV2Error
from .const import CONF_SITE_ID, DOMAIN
from .coordinator import SolarEdgeV2Coordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]

type SolarEdgeV2ConfigEntry = ConfigEntry[SolarEdgeV2Coordinator]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

SERVICE_GET_ENERGY = "get_energy"
RESOLUTION_LIMITS = {
    "QUARTER_HOUR": timedelta(hours=12),
    "HOUR": timedelta(hours=24),
    "DAY": timedelta(days=31),
    "WEEK": timedelta(days=366),
    "MONTH": timedelta(days=3 * 366),
}
GET_ENERGY_SCHEMA = vol.Schema(
    {
        vol.Optional("config_entry_id"): cv.string,
        vol.Required("start"): cv.datetime,
        vol.Optional("end"): cv.datetime,
        vol.Optional("resolution", default="DAY"): vol.In(
            [*RESOLUTION_LIMITS, "YEAR", "TOTAL"]
        ),
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the get_energy service (one API credit per call)."""

    async def _get_energy(call: ServiceCall) -> ServiceResponse:
        entries = [
            e
            for e in hass.config_entries.async_entries(DOMAIN)
            if e.state is ConfigEntryState.LOADED
            and e.entry_id == call.data.get("config_entry_id", e.entry_id)
        ]
        if not entries:
            raise ServiceValidationError("No loaded SolarEdge V2 entry found")
        coordinator: SolarEdgeV2Coordinator = entries[0].runtime_data

        def _aware(value: datetime) -> datetime:
            return value if value.tzinfo else value.replace(tzinfo=dt_util.get_default_time_zone())

        start = _aware(call.data["start"])
        end = _aware(call.data.get("end") or dt_util.now())
        resolution = call.data["resolution"]
        limit = RESOLUTION_LIMITS.get(resolution)
        if end <= start or (limit and end - start > limit):
            raise ServiceValidationError(f"Range too long for {resolution} (max {limit})")
        try:
            data = await coordinator.api.energy(coordinator.site_id, start, end, resolution)
        except SolarEdgeV2Error as err:
            raise HomeAssistantError(f"SolarEdge request failed: {err}") from err
        coordinator._count_call()  # noqa: SLF001 - keep the credit budget honest
        return {
            "unit": "Wh",
            "resolution": resolution,
            "values": [
                {"timestamp": v.get("timestamp"), "value": v.get("value")}
                for v in data.get("values") or []
            ],
        }

    hass.services.async_register(
        DOMAIN,
        SERVICE_GET_ENERGY,
        _get_energy,
        schema=GET_ENERGY_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SolarEdgeV2ConfigEntry) -> bool:
    """Set up SolarEdge V2 from a config entry."""
    implementation = await config_entry_oauth2_flow.async_get_config_entry_implementation(
        hass, entry
    )
    session = config_entry_oauth2_flow.OAuth2Session(hass, entry, implementation)

    async def _request(method: str, url: str, **kwargs: Any) -> ClientResponse:
        # async_request refreshes the access token first when it has expired.
        try:
            return await session.async_request(method, url, **kwargs)
        except ClientResponseError:
            raise  # handled (400/401 -> reauth) in the API client
        except Exception as err:
            # Newer HA versions wrap token-refresh failures in their own types.
            name = type(err).__name__
            if "Reauth" in name:
                raise SolarEdgeV2AuthError(str(err)) from err
            if "TokenRequest" in name:
                raise SolarEdgeV2Error(str(err)) from err
            raise

    coordinator = SolarEdgeV2Coordinator(
        hass, entry, SolarEdgeV2Api(_request), int(entry.data[CONF_SITE_ID])
    )
    await coordinator.async_load_usage()
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: SolarEdgeV2ConfigEntry) -> None:
    """Apply new polling options immediately."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SolarEdgeV2ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
