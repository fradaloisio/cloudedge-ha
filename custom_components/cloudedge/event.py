"""Doorbell events of CloudEdge devices."""
from __future__ import annotations

from typing import Any

from homeassistant.components.event import (
    DoorbellEventType,
    EventDeviceClass,
    EventEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import CloudEdgeCoordinator
from .const import DOMAIN
from .entity import CloudEdgeEntityMixin, async_add_new_entities

DOORBELL_TYPE_ID = 4
# Seconds. One press can send the same message twice, about a second apart.
RING_INTERVAL = 5


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up a doorbell event for each device with a button."""
    coordinator: CloudEdgeCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    registry = er.async_get(hass)

    def _has_button(serial_number: str, device_info: dict[str, Any]) -> bool:
        # The cloud may not mark every doorbell: the first ring tells, too.
        return bool(
            device_info.get("type_id") == DOORBELL_TYPE_ID
            or device_info.get("type") == "Doorbell"
            or device_info.get("last_ring_time")
            or registry.async_get_entity_id(
                "event", DOMAIN, f"{DOMAIN}_{serial_number}_doorbell"
            )
        )

    async_add_new_entities(
        coordinator, config_entry, async_add_entities,
        lambda: [
            CloudEdgeDoorbell(coordinator, serial_number, device_info)
            for serial_number, device_info in (coordinator.data or {}).items()
            if _has_button(serial_number, device_info)
        ],
    )


class CloudEdgeDoorbell(
    CloudEdgeEntityMixin, CoordinatorEntity[CloudEdgeCoordinator], EventEntity
):
    """The button of a doorbell. Home Assistant names it in its own language."""

    _attr_has_entity_name = True
    _attr_device_class = EventDeviceClass.DOORBELL
    _attr_event_types = [DoorbellEventType.RING]

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._serial_number = serial_number
        self._device_info = device_info
        self._attr_unique_id = f"{DOMAIN}_{serial_number}_doorbell"
        self._last_ring = 0.0

    @property
    def available(self) -> bool:
        """Return True: rings arrive by push, also while updates fail."""
        return True

    async def async_added_to_hass(self) -> None:
        """Report the ring that revealed this doorbell."""
        await super().async_added_to_hass()
        self._report_ring()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Write a state only for a ring."""
        if self._report_ring():
            self.async_write_ha_state()

    def _report_ring(self) -> bool:
        """Trigger the event of a new ring."""
        device_info = (self.coordinator.data or {}).get(self._serial_number) or {}
        ring = device_info.get("last_ring_time") or 0.0
        if ring - self._last_ring < RING_INTERVAL:
            return False
        self._last_ring = ring
        self._trigger_event(DoorbellEventType.RING)
        return True
