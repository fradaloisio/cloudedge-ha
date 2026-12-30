"""Volume and sensitivity of CloudEdge cameras."""
from __future__ import annotations

from typing import Any

from homeassistant.components.number import NumberEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import CloudEdgeCoordinator
from .const import DOMAIN, SENSITIVITY_CODE, SPEAKER_VOLUME_CODE
from .entity import (
    CloudEdgeSettingEntity,
    async_add_new_entities,
    capability,
    parameter,
)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the volume and the sensitivity that each camera reports."""
    coordinator: CloudEdgeCoordinator = hass.data[DOMAIN][config_entry.entry_id]

    def _build() -> list[CloudEdgeNumber]:
        numbers = []
        for serial_number, device_info in (coordinator.data or {}).items():
            if parameter(device_info, SPEAKER_VOLUME_CODE) is not None:
                numbers.append(CloudEdgeNumber(
                    coordinator, serial_number, device_info,
                    "speaker_volume", SPEAKER_VOLUME_CODE, 0, 100, PERCENTAGE,
                ))
            # Cameras without a scale have named levels instead (select.py).
            levels = capability(device_info, "plv")
            if levels > 0 and parameter(device_info, SENSITIVITY_CODE) is not None:
                numbers.append(CloudEdgeNumber(
                    coordinator, serial_number, device_info,
                    "motion_sensitivity", SENSITIVITY_CODE, 1, levels,
                ))
        return numbers

    async_add_new_entities(coordinator, config_entry, async_add_entities, _build)


class CloudEdgeNumber(CloudEdgeSettingEntity, NumberEntity):
    """A setting with a scale."""

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
        key: str,
        code: str,
        minimum: int,
        maximum: int,
        unit: str | None = None,
    ) -> None:
        super().__init__(coordinator, serial_number, device_info, key, code)
        self._attr_native_min_value = minimum
        self._attr_native_max_value = maximum
        self._attr_native_unit_of_measurement = unit

    @property
    def native_value(self) -> int | None:
        """Return the value that the camera reports."""
        return self._setting

    async def async_set_native_value(self, value: float) -> None:
        """Change the setting."""
        await self._async_change(int(value))
