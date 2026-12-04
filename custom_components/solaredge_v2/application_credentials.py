"""Application credentials platform for SolarEdge V2.

SolarEdge's token endpoint expects a JSON body, while Home Assistant's stock
LocalOAuth2Implementation posts form-encoded data. This module swaps in an
implementation that sends JSON and otherwise behaves identically, so Home
Assistant still stores and refreshes tokens in its encrypted store.
"""

from __future__ import annotations

from typing import Any, cast

from homeassistant.components.application_credentials import (
    AuthImplementation,
    AuthorizationServer,
    ClientCredential,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import AUTHORIZE_URL, LOGGER, TOKEN_URL


class SolarEdgeOAuth2Implementation(AuthImplementation):
    """OAuth2 implementation that talks JSON to the SolarEdge token endpoint."""

    async def _token_request(self, data: dict) -> dict:
        """Make a token request (authorization_code or refresh_token)."""
        session = async_get_clientsession(self.hass)
        payload: dict[str, Any] = dict(data)
        payload["client_id"] = self.client_id
        if self.client_secret is not None:
            payload["client_secret"] = self.client_secret

        resp = await session.post(
            self.token_url,
            json=payload,
            headers={"Accept": "application/json"},
        )
        if resp.status >= 400:
            try:
                err = await resp.json(content_type=None)
                LOGGER.error(
                    "SolarEdge token request failed (%s): %s - %s",
                    resp.status,
                    err.get("error"),
                    err.get("error_description"),
                )
            except ValueError:
                LOGGER.error("SolarEdge token request failed (%s)", resp.status)
        resp.raise_for_status()
        return cast(dict, await resp.json(content_type=None))


async def async_get_auth_implementation(
    hass: HomeAssistant, auth_domain: str, credential: ClientCredential
) -> AuthImplementation:
    """Return the SolarEdge OAuth implementation."""
    return SolarEdgeOAuth2Implementation(
        hass,
        auth_domain,
        credential,
        AuthorizationServer(authorize_url=AUTHORIZE_URL, token_url=TOKEN_URL),
    )


async def async_get_description_placeholders(hass: HomeAssistant) -> dict[str, str]:
    """Placeholders shown on the Application Credentials dialog."""
    return {
        "developer_console": "https://developer.solaredge.com",
        "redirect_url": "https://my.home-assistant.io/redirect/oauth",
    }
