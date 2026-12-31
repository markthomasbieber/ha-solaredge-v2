"""Minimal async client for the SolarEdge Monitoring API V2."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientError, ClientResponse, ClientResponseError, ClientSession

from .const import API_BASE

RequestFn = Callable[..., Awaitable[ClientResponse]]

# Energy unit -> multiplier to Wh
_ENERGY_TO_WH = {"WH": 1.0, "KWH": 1_000.0, "MWH": 1_000_000.0, "GWH": 1_000_000_000.0}
# Power unit -> multiplier to W
_POWER_TO_W = {"W": 1.0, "KW": 1_000.0, "MW": 1_000_000.0}

_QUARTER_HOUR = timedelta(minutes=15)


class SolarEdgeV2Error(Exception):
    """Generic API error."""


class SolarEdgeV2AuthError(SolarEdgeV2Error):
    """Token missing, expired beyond refresh, or revoked (401)."""


class SolarEdgeV2Forbidden(SolarEdgeV2Error):
    """Site not covered by the grant, missing scope, or tier gate (403)."""


class SolarEdgeV2NotFound(SolarEdgeV2Error):
    """Unknown site (404)."""


class SolarEdgeV2RateLimited(SolarEdgeV2Error):
    """Per-minute call ceiling hit; retry later."""

    def __init__(self, retry_after: int | None) -> None:
        super().__init__(f"Rate limited, retry after {retry_after}s")
        self.retry_after = retry_after


class SolarEdgeV2CreditsExhausted(SolarEdgeV2Error):
    """Monthly credit allowance used up; stop until the next billing cycle."""


def energy_to_wh(value: float | None, unit: str | None) -> float | None:
    """Convert an energy value in a SolarEdge unit to Wh."""
    if value is None:
        return None
    return float(value) * _ENERGY_TO_WH.get((unit or "WH").upper(), 1.0)


def power_to_w(value: float | None, unit: str | None) -> float | None:
    """Convert a power value in a SolarEdge unit to W."""
    if value is None:
        return None
    return float(value) * _POWER_TO_W.get((unit or "W").upper(), 1.0)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _interval_unfinished(start: Any, now: datetime) -> bool:
    """Return True if the quarter-hour interval beginning at start is still running."""
    try:
        begin = datetime.fromisoformat(start)
    except (TypeError, ValueError):
        return False
    if begin.tzinfo is None:
        return False
    return begin + _QUARTER_HOUR > now


class SolarEdgeV2Api:
    """Thin wrapper around the V2 site endpoints used by this integration."""

    def __init__(self, request: RequestFn) -> None:
        """Initialise with a callable that performs authenticated requests."""
        self._request = request

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            resp = await self._request(
                "GET",
                f"{API_BASE}{path}",
                params=params,
                headers={"Accept": "application/json, application/problem+json"},
            )
        except SolarEdgeV2Error:
            raise
        except ClientResponseError as err:
            # Raised by the OAuth session when the token refresh is rejected.
            if err.status in (400, 401):
                raise SolarEdgeV2AuthError(str(err)) from err
            raise SolarEdgeV2Error(str(err)) from err
        except (ClientError, TimeoutError) as err:
            raise SolarEdgeV2Error(f"Connection error: {err}") from err

        status = resp.status
        if status == 200:
            return await resp.json(content_type=None)

        body = (await resp.text())[:300]
        if status == 401:
            raise SolarEdgeV2AuthError(body)
        if status == 403:
            raise SolarEdgeV2Forbidden(body)
        if status == 404:
            raise SolarEdgeV2NotFound(body)
        if status == 429:
            # Per docs: x-ratelimit-remaining-minute == 0 -> CPM limit (retry),
            # > 0 -> monthly credit limit (stop until next cycle).
            remaining = resp.headers.get("x-ratelimit-remaining-minute")
            if remaining is not None and remaining.strip() != "0":
                raise SolarEdgeV2CreditsExhausted(body)
            retry_after = resp.headers.get("retry-after")
            raise SolarEdgeV2RateLimited(
                int(retry_after) if retry_after and retry_after.isdigit() else None
            )
        raise SolarEdgeV2Error(f"HTTP {status}: {body}")

    async def site_details(self, site_id: int) -> dict[str, Any]:
        """GET /sites/{id}."""
        return await self._get(f"/sites/{site_id}")

    async def overview(self, site_id: int) -> dict[str, Any]:
        """GET /sites/{id}/overview (midnight local time until now)."""
        return await self._get(f"/sites/{site_id}/overview")

    async def latest_power(self, site_id: int, now: datetime) -> tuple[float | None, str | None]:
        """Return (watts, bucket_start) for the latest finished quarter-hour bucket.

        Queries the last 90 minutes only (QUARTER_HOUR allows up to 12 h).
        The bucket still in progress is skipped: SolarEdge reports it from
        partial data, so it reads far too low just after a quarter hour starts.
        """
        data = await self._get(
            f"/sites/{site_id}/power",
            {
                "from": _iso_utc(now - timedelta(minutes=90)),
                "to": _iso_utc(now),
                "resolution": "QUARTER_HOUR",
                "unit": "W",
            },
        )
        unit = data.get("unit", "W")
        for sample in reversed(data.get("values") or []):
            if sample.get("value") is None:
                continue
            if _interval_unfinished(sample.get("timestamp"), now):
                continue
            return power_to_w(sample["value"], unit), sample.get("timestamp")
        return None, None

    async def energy(
        self, site_id: int, start: datetime, end: datetime, resolution: str = "DAY"
    ) -> dict[str, Any]:
        """GET /sites/{id}/energy (PV production per bucket, in Wh).

        Range limits: QUARTER_HOUR 12 h, HOUR 24 h, DAY 1 month, WEEK 1 year,
        MONTH 3 years. Each bucket's timestamp is the start of its window.
        """
        return await self._get(
            f"/sites/{site_id}/energy",
            {
                "from": _iso_utc(start),
                "to": _iso_utc(end),
                "resolution": resolution,
                "unit": "WH",
            },
        )

    async def lifetime_energy_wh(self, site_id: int) -> tuple[float | None, str | None]:
        """Return (Wh, lastUpdateTime) from the onboard lifetime counter."""
        data = await self._get(f"/sites/{site_id}/lifetime-energy")
        return energy_to_wh(data.get("energy"), data.get("unit")), data.get("lastUpdateTime")


def bearer_request(session: ClientSession, access_token: str) -> RequestFn:
    """Request function using a fixed bearer token (used during config flow)."""

    async def _request(method: str, url: str, **kwargs: Any) -> ClientResponse:
        headers = dict(kwargs.pop("headers", None) or {})
        headers["Authorization"] = f"Bearer {access_token}"
        return await session.request(method, url, headers=headers, **kwargs)

    return _request


def site_name_from_details(details: dict[str, Any], site_id: int) -> str:
    """Pull a friendly name out of a site details response, whatever its nesting."""
    for candidate in (details, details.get("site") or {}, details.get("details") or {}):
        if isinstance(candidate, dict) and candidate.get("name"):
            return str(candidate["name"])
    return f"SolarEdge {site_id}"


def parse_callback(text: str) -> tuple[str | None, int | None]:
    """Pull (code, site_id) out of the address SolarEdge redirected to.

    Accepts the full URL, just its query string, or a bare authorization code.
    """
    text = (text or "").strip()
    if not text:
        return None, None
    if "=" not in text and "?" not in text and "/" not in text:
        return text, None
    query = urlsplit(text).query if "://" in text else text.lstrip("?")
    params = parse_qs(query)
    code = (params.get("code") or [None])[0]
    raw_site = (params.get("site_id") or params.get("siteId") or [None])[0]
    site_id = int(raw_site) if raw_site and raw_site.isdigit() else None
    return code, site_id
