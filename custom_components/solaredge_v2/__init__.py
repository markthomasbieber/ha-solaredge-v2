"""SolarEdge V2: Monitoring API V2 (OAuth) integration for Home Assistant."""

from __future__ import annotations

from typing import Any

from aiohttp import ClientResponse, ClientResponseError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_entry_oauth2_flow

from .api import SolarEdgeV2Api, SolarEdgeV2AuthError, SolarEdgeV2Error
from .const import CONF_SITE_ID
from .coordinator import SolarEdgeV2Coordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]

type SolarEdgeV2ConfigEntry = ConfigEntry[SolarEdgeV2Coordinator]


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
