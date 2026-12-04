"""Config flow for SolarEdge V2.

SolarEdge Connect redirects back with ``?code=...&site_id=...`` but does not echo
the OAuth ``state`` parameter. Home Assistant's standard OAuth callback relies on
``state`` to find the flow, so it cannot be used here. Instead this flow shows the
SolarEdge sign-in link, and the user pastes back the address the browser landed on.
The code is exchanged for tokens with the same Application Credentials
implementation, so tokens are stored and refreshed exactly like any OAuth entry.
"""

from __future__ import annotations

from collections.abc import Mapping
import secrets
import time
from typing import Any
from urllib.parse import urlencode

from aiohttp import ClientError, ClientResponseError
import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigFlow,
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
    parse_callback,
    site_name_from_details,
)
from .const import (
    AUTHORIZE_URL,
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
    REDIRECT_URI,
)

CONF_CALLBACK_URL = "callback_url"
CONF_IMPLEMENTATION = "implementation"


class SolarEdgeV2FlowHandler(ConfigFlow, domain=DOMAIN):
    """Sign in with SolarEdge Connect by pasting back the redirect address."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialise."""
        self._impl: config_entry_oauth2_flow.AbstractOAuth2Implementation | None = None
        self._authorize_url: str | None = None

    # ---- entry points -------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the Application Credential to use (skipped when there is one)."""
        impls = await config_entry_oauth2_flow.async_get_implementations(self.hass, DOMAIN)
        if not impls:
            return self.async_abort(reason="missing_credentials")

        if user_input is not None:
            self._impl = impls[user_input[CONF_IMPLEMENTATION]]
            return await self.async_step_auth()
        if len(impls) == 1:
            self._impl = next(iter(impls.values()))
            return await self.async_step_auth()

        return self.async_show_form(
            step_id="pick_implementation",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_IMPLEMENTATION): vol.In(
                        {key: impl.name for key, impl in impls.items()}
                    )
                }
            ),
        )

    async def async_step_pick_implementation(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Credential chosen."""
        return await self.async_step_user(user_input)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start reauth when SolarEdge rejects the stored token."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm reauth, then reuse the entry's credential."""
        if user_input is None:
            return self.async_show_form(step_id="reauth_confirm")
        entry = self._get_reauth_entry()
        impls = await config_entry_oauth2_flow.async_get_implementations(self.hass, DOMAIN)
        self._impl = impls.get(entry.data.get("auth_implementation", ""))
        if self._impl is None:
            return await self.async_step_user()
        return await self.async_step_auth()

    # ---- sign-in ------------------------------------------------------------

    def _build_authorize_url(self) -> str:
        assert self._impl is not None
        client_id = getattr(self._impl, "client_id", "")
        return f"{AUTHORIZE_URL}?" + urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": REDIRECT_URI,
                "scope": OAUTH_SCOPE,
                "state": secrets.token_urlsafe(16),
            }
        )

    async def _exchange_code(self, code: str) -> dict[str, Any]:
        """Swap the authorization code for tokens via the credential's implementation."""
        assert self._impl is not None
        token: dict[str, Any] = await self._impl._token_request(  # noqa: SLF001
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT_URI,
            }
        )
        if "access_token" not in token:
            raise SolarEdgeV2AuthError("No access_token in SolarEdge token response")
        token["expires_in"] = int(token.get("expires_in", 7200))
        token["expires_at"] = time.time() + token["expires_in"]
        return token

    async def async_step_auth(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the sign-in link and accept the pasted redirect address."""
        errors: dict[str, str] = {}
        if self._authorize_url is None:
            self._authorize_url = self._build_authorize_url()

        if user_input is not None:
            code, site_id = parse_callback(user_input.get(CONF_CALLBACK_URL, ""))
            if user_input.get(CONF_SITE_ID):
                site_id = int(user_input[CONF_SITE_ID])
            if self.source == SOURCE_REAUTH and site_id is None:
                site_id = int(self._get_reauth_entry().data[CONF_SITE_ID])

            if not code:
                errors["base"] = "no_code"
            elif site_id is None:
                errors["base"] = "no_site_id"
            else:
                try:
                    token = await self._exchange_code(code)
                except ClientResponseError as err:
                    LOGGER.warning("SolarEdge code exchange failed: HTTP %s", err.status)
                    errors["base"] = "invalid_code"
                except (ClientError, TimeoutError):
                    errors["base"] = "cannot_connect"
                except SolarEdgeV2AuthError:
                    errors["base"] = "invalid_code"
                else:
                    result = await self._async_finish(token, site_id, errors)
                    if result is not None:
                        return result
            # A code is single-use; give the user a fresh link for the retry.
            self._authorize_url = self._build_authorize_url()

        return self.async_show_form(
            step_id="auth",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CALLBACK_URL): str,
                    vol.Optional(CONF_SITE_ID): vol.All(vol.Coerce(int), vol.Range(min=1)),
                }
            ),
            description_placeholders={
                "authorize_url": self._authorize_url,
                "redirect_url": REDIRECT_URI,
            },
            errors=errors,
        )

    async def _async_finish(
        self, token: dict[str, Any], site_id: int, errors: dict[str, str]
    ) -> ConfigFlowResult | None:
        """Verify the site with the new token, then create or update the entry."""
        assert self._impl is not None
        data = {"auth_implementation": self._impl.domain, "token": token}

        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            return self.async_update_reload_and_abort(entry, data={**entry.data, **data})

        await self.async_set_unique_id(str(site_id))
        self._abort_if_unique_id_configured()

        api = SolarEdgeV2Api(
            bearer_request(async_get_clientsession(self.hass), token["access_token"])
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

        if errors or name is None:
            return None
        return self.async_create_entry(
            title=name,
            data={**data, CONF_SITE_ID: site_id, CONF_SITE_NAME: name},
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
