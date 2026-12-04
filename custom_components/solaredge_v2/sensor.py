"""Sensors for SolarEdge V2."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import SolarEdgeV2ConfigEntry
from .api import energy_to_wh
from .const import (
    BUDGET_ECONOMY,
    BUDGET_EXHAUSTED,
    BUDGET_NORMAL,
    CONF_SITE_NAME,
    DOMAIN,
)
from .coordinator import SolarEdgeData, SolarEdgeV2Coordinator


def _overview_kwh(section: str, key: str) -> Callable[[SolarEdgeData], float | None]:
    """Value function for a 'today' figure from Site Overview, in kWh."""

    def _value(data: SolarEdgeData) -> float | None:
        if data.overview is None or data.overview_updated is None:
            return None
        # Overview covers midnight-to-now; after local midnight the cached
        # figures belong to yesterday until the first poll of the new day.
        if dt_util.as_local(data.overview_updated).date() != dt_util.now().date():
            return 0.0
        block = data.overview.get(section) or {}
        wh = energy_to_wh(block.get(key), block.get("unit"))
        return None if wh is None else round(wh / 1000, 3)

    return _value


@dataclass(frozen=True, kw_only=True)
class SolarEdgeSensorDescription(SensorEntityDescription):
    """Sensor description with a value function."""

    value_fn: Callable[[SolarEdgeData], Any]
    attrs_fn: Callable[[SolarEdgeData], dict[str, Any]] | None = None
    # Overview fields are only created when the site actually reports them.
    overview_field: tuple[str, str] | None = None


SENSORS: tuple[SolarEdgeSensorDescription, ...] = (
    # Names chosen so entity IDs become sensor.solaredge_current_power and
    # sensor.solaredge_lifetime_energy (device name "SolarEdge"), continuing
    # the statistics of the retired V1 integration.
    SolarEdgeSensorDescription(
        key="current_power",
        name="Current power",
        native_unit_of_measurement=UnitOfPower.WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda d: d.power_w,
        attrs_fn=lambda d: {
            "interval_start": d.power_bucket,
            "note": "Average of the latest 15-minute interval reported by SolarEdge",
        },
    ),
    SolarEdgeSensorDescription(
        key="lifetime_energy",
        name="Lifetime energy",
        native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        value_fn=lambda d: d.lifetime_wh,
        attrs_fn=lambda d: {"reported_by_inverter": d.lifetime_reported},
    ),
    SolarEdgeSensorDescription(
        key="production_today",
        name="Production today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=_overview_kwh("production", "total"),
        overview_field=("production", "total"),
    ),
    SolarEdgeSensorDescription(
        key="self_consumption_today",
        name="Self-consumed today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=_overview_kwh("production", "toSelfConsumption"),
        overview_field=("production", "toSelfConsumption"),
    ),
    SolarEdgeSensorDescription(
        key="exported_today",
        name="Exported to grid today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=_overview_kwh("production", "toGrid"),
        overview_field=("production", "toGrid"),
    ),
    SolarEdgeSensorDescription(
        key="to_storage_today",
        name="To battery today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=_overview_kwh("production", "toStorage"),
        overview_field=("production", "toStorage"),
    ),
    SolarEdgeSensorDescription(
        key="consumption_today",
        name="Consumption today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=_overview_kwh("consumption", "total"),
        overview_field=("consumption", "total"),
    ),
    SolarEdgeSensorDescription(
        key="imported_today",
        name="Imported from grid today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=_overview_kwh("consumption", "fromGrid"),
        overview_field=("consumption", "fromGrid"),
    ),
    SolarEdgeSensorDescription(
        key="api_calls_this_month",
        name="API credits used this month",
        icon="mdi:counter",
        native_unit_of_measurement="credits",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.calls_this_month,
        attrs_fn=lambda d: {"last_error": d.last_error, "daylight_polling": d.daylight},
    ),
    SolarEdgeSensorDescription(
        key="budget_mode",
        name="API budget mode",
        icon="mdi:speedometer",
        device_class=SensorDeviceClass.ENUM,
        options=[BUDGET_NORMAL, BUDGET_ECONOMY, BUDGET_EXHAUSTED],
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.budget_mode,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SolarEdgeV2ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create sensors, skipping overview fields the site does not report."""
    coordinator = entry.runtime_data
    overview = coordinator.data.overview or {}
    entities = []
    for desc in SENSORS:
        if desc.overview_field and overview:
            section, key = desc.overview_field
            if (overview.get(section) or {}).get(key) is None:
                continue
        entities.append(SolarEdgeV2Sensor(coordinator, entry, desc))
    async_add_entities(entities)


class SolarEdgeV2Sensor(CoordinatorEntity[SolarEdgeV2Coordinator], SensorEntity):
    """A SolarEdge V2 sensor."""

    _attr_has_entity_name = True
    entity_description: SolarEdgeSensorDescription

    def __init__(
        self,
        coordinator: SolarEdgeV2Coordinator,
        entry: SolarEdgeV2ConfigEntry,
        description: SolarEdgeSensorDescription,
    ) -> None:
        """Initialise."""
        super().__init__(coordinator)
        self.entity_description = description
        site_id = coordinator.site_id
        self._attr_unique_id = f"{site_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(site_id))},
            # Device name drives entity IDs (sensor.solaredge_*).
            name="SolarEdge",
            manufacturer="SolarEdge",
            model=f"Site {site_id} ({entry.data.get(CONF_SITE_NAME, '')})".replace(" ()", ""),
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://monitoring.solaredge.com/",
        )

    @property
    def native_value(self) -> Any:
        """Return the state."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes."""
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
