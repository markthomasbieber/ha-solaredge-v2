"""Config flow for SolarEdge V2 (OAuth2 + site selection)."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import config_entry_oauth2_flow
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    SolarEdgeV2Api,
    SolarEdgeV2AuthError,
    SolarEdgeV2Error,
    SolarEdgeV2Forbidden,
    SolarEdgeV2NotFound,
    bearer_request,
    site_name_from_details,
)
from .const import (
    CONF_LIFETIME_INTERVAL,
    CONF_MONTHLY_BUDGET,
    CONF_OVERVIEW_INTERVAL,
    CONF_POWER_INTERVAL,
    CONF_SITE_ID,
    CONF_SITE_NAME,
    DEFAULT_LIFETIME_INTERVAL,
    DEFAULT_MONTHLY_BUDGET,
    DEFAULT_OVERVIEW_INTERVAL,
    DEFAULT_POWER_INTERVAL,
    DOMAIN,
    LOGGER,
    MAX_BUDGET,
    MIN_INTERVAL,
    OAUTH_SCOPE,
)


class SolarEdgeV2FlowHandler(
    config_entry_oauth2_flow.AbstractOAuth2FlowHandler, domain=DOMAIN
):
    """Handle the OAuth2 flow, then ask which site the grant covers."""

    DOMAIN = DOMAIN
    VERSION = 1

    def __init__(self) -> None:
        """Initialise."""
        super().__init__()
        self._oauth_data: dict[str, Any] | None = None

    @property
    def logger(self) -> logging.Logger:
        """Return logger."""
        return LOGGER

    @property
    def extra_authorize_data(self) -> dict[str, Any]:
        """Scopes requested from SolarEdge Connect."""
        return {"scope": OAUTH_SCOPE}

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start reauth when SolarEdge rejects the stored token."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauth."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        return await self.async_step_user()

    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """OAuth finished. SolarEdge's callback site_id is not passed through, so ask."""
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            return self.async_update_reload_and_abort(entry, data={**entry.data, **data})
        self._oauth_data = data
        return await self.async_step_site()

    async def async_step_site(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for (and verify) the Site ID that was approved on SolarEdge Connect."""
        errors: dict[str, str] = {}
        if user_input is not None and self._oauth_data is not None:
            site_id = int(user_input[CONF_SITE_ID])
            await self.async_set_unique_id(str(site_id))
            self._abort_if_unique_id_configured()

            api = SolarEdgeV2Api(
                bearer_request(
                    async_get_clientsession(self.hass),
                    self._oauth_data["token"]["access_token"],
                )
            )
            name: str | None = None
            try:
                try:
                    name = site_name_from_details(await api.site_details(site_id), site_id)
                except (SolarEdgeV2Forbidden, SolarEdgeV2NotFound):
                    # Details may not be exposed to Site Access; confirm via overview.
                    await api.overview(site_id)
                    name = f"SolarEdge {site_id}"
            except SolarEdgeV2AuthError:
                errors["base"] = "invalid_auth"
            except SolarEdgeV2Forbidden:
                errors["base"] = "site_not_authorized"
            except SolarEdgeV2NotFound:
                errors["base"] = "site_not_found"
            except SolarEdgeV2Error:
                LOGGER.exception("Could not reach SolarEdge")
                errors["base"] = "cannot_connect"

            if not errors and name is not None:
                return self.async_create_entry(
                    title=name,
                    data={**self._oauth_data, CONF_SITE_ID: site_id, CONF_SITE_NAME: name},
                )

        return self.async_show_form(
            step_id="site",
            data_schema=vol.Schema(
                {vol.Required(CONF_SITE_ID): vol.All(vol.Coerce(int), vol.Range(min=1))}
            ),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Polling and budget options."""
        return SolarEdgeV2OptionsFlow()


class SolarEdgeV2OptionsFlow(OptionsFlow):
    """Tune polling intervals and the monthly credit budget."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        opts = self.config_entry.options
        interval = vol.All(vol.Coerce(int), vol.Range(min=MIN_INTERVAL, max=720))
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_POWER_INTERVAL,
                        default=opts.get(CONF_POWER_INTERVAL, DEFAULT_POWER_INTERVAL),
                    ): interval,
                    vol.Required(
                        CONF_LIFETIME_INTERVAL,
                        default=opts.get(CONF_LIFETIME_INTERVAL, DEFAULT_LIFETIME_INTERVAL),
                    ): interval,
                    vol.Required(
                        CONF_OVERVIEW_INTERVAL,
                        default=opts.get(CONF_OVERVIEW_INTERVAL, DEFAULT_OVERVIEW_INTERVAL),
                    ): vol.All(vol.Coerce(int), vol.Range(min=30, max=720)),
                    vol.Required(
                        CONF_MONTHLY_BUDGET,
                        default=opts.get(CONF_MONTHLY_BUDGET, DEFAULT_MONTHLY_BUDGET),
                    ): vol.All(vol.Coerce(int), vol.Range(min=100, max=MAX_BUDGET)),
                }
            ),
        )
