# SolarEdge V2 for Home Assistant

Custom integration for the **SolarEdge Monitoring API V2** (SolarEdge ONE for Developers). The V1 API that Home Assistant's built-in SolarEdge integration uses was shut down on November 3, 2026.

- **Sign-in:** OAuth through Home Assistant's Application Credentials. Tokens are stored encrypted and refreshed automatically. SolarEdge's token endpoint expects JSON, so the integration includes a small adapter for that.
- **Free tier:** sized for 2,000 credits a month, where each successful call costs 1 credit.
  - It polls only while the sun is up, plus one sweep after dark.
  - It has a monthly credit guard. If usage runs ahead of the month's pace, polling slows to half speed; at the budget cap it pauses until the next month.
- **Same entity IDs as the old integration:** `sensor.solaredge_current_power` and `sensor.solaredge_lifetime_energy`, so the Energy dashboard and long-term statistics continue.

## Sensors

| Sensor | Source | Default cadence |
|---|---|---|
| Current power (W) | `/sites/{id}/power`, latest 15-min interval | 30 min, daylight |
| Lifetime energy (Wh) | `/sites/{id}/lifetime-energy`, inverter counter | 60 min, daylight + after dark |
| Production / self-consumed / exported / battery / consumption / imported **today** (kWh) | `/sites/{id}/overview` | 120 min, daylight + after dark |
| API credits used this month, API budget mode | internal | every poll |

The "today" sensors are only created if your site reports those fields. For example, consumption sensors need a consumption meter.

## Setup

1. **SolarEdge developer console.** Sign in at <https://developer.solaredge.com> with your homeowner SolarEdge login, then complete the developer profile ("Other / Hobbyist", "Low – personal project").
2. **Create Application.**
   - Service: Monitoring API
   - Access type: **Site Access**
   - Origin URL: `https://my.home-assistant.io`
   - Redirect URI: `https://my.home-assistant.io/redirect/oauth`
   - Scope: **SITE_DATA**
   - Copy the **Client ID** and **Client Secret**. The secret is shown only once.
3. **Install this integration** by adding this repository from the Marketplace with *Add from link*, or by copying `custom_components/solaredge_v2` into `/config/custom_components/`. Then restart Home Assistant.
4. **Application Credentials.** In Home Assistant, go to **Settings → Devices & services → ⋮ → Application credentials → Add**, choose SolarEdge V2, and paste the Client ID and Secret.
5. **Add integration.** Go to **Add integration → SolarEdge V2** and open the SolarEdge sign-in link it shows. Click **Approve**.
6. **Paste the address back.** SolarEdge Connect sends you to `https://my.home-assistant.io/redirect/oauth/?code=…&site_id=…`. That page says *"This link has invalid parameters"*, which is expected. SolarEdge does not return the OAuth `state` that Home Assistant's automatic callback needs. Copy that full address into the integration's box within a few minutes. The integration reads the code and your Site ID from it, then exchanges the code for tokens. After that, tokens refresh automatically.

> **Keeping your history:** to reuse `sensor.solaredge_current_power` / `sensor.solaredge_lifetime_energy`, delete the old (V1) SolarEdge integration entry **before** step 5. Statistics are kept by entity ID, so history continues.

## Options

You can change the polling intervals (15 minutes minimum) and the monthly credit budget (default 1,900 of the free 2,000). Worst-case daylight in June is about 62 calls a day, which comes to roughly 1,860 a month.

## Errors

| Error | What the integration does |
|---|---|
| `401` | Starts reauthentication. Refresh tokens expire after 14 days without use. |
| `429` with `x-ratelimit-remaining-minute: 0` | Rate limit: skips this tick. |
| `429` with credits left on the minute counter | Monthly credit limit: pauses until the next month. |
| Errors in general | Free. Only `200` responses cost credits. |
