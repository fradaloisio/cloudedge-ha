"""Last successfully decoded alarm image for each CloudEdge camera."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from homeassistant.components.image import ImageEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import CloudEdgeCoordinator
from .const import DOMAIN
from .entity import CloudEdgeEntityMixin, is_camera_device


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Discover cameras even if the first poll has an empty inventory."""
    coordinator: CloudEdgeCoordinator = hass.data[DOMAIN][entry.entry_id]
    added: set[str] = set()

    @callback
    def _add_missing() -> None:
        images = []
        for serial, info in (coordinator.data or {}).items():
            if serial not in added and is_camera_device(info):
                images.append(CloudEdgeAlarmImage(coordinator, serial, info))
                added.add(serial)
        if images:
            async_add_entities(images)

    entry.async_on_unload(coordinator.async_add_listener(_add_missing))
    _add_missing()


class CloudEdgeAlarmImage(
    CloudEdgeEntityMixin, CoordinatorEntity[CloudEdgeCoordinator], ImageEntity
):
    """Expose the last alarm JPEG without waking the device or returning an icon."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_alarm"
    _attr_content_type = "image/jpeg"

    def __init__(
        self, coordinator: CloudEdgeCoordinator, serial: str, info: dict[str, Any]
    ) -> None:
        super().__init__(coordinator)
        ImageEntity.__init__(self, coordinator.hass)
        self._serial_number = serial
        self._device_info = info
        self._attr_unique_id = f"{DOMAIN}_{serial}_last_alarm"

    @property
    def image_last_updated(self) -> datetime | None:
        """Timestamp of the JPEG, independent of later motion without a photo."""
        data = (self.coordinator.data or {}).get(self._serial_number, {})
        timestamp = data.get("last_alarm_time")
        return datetime.fromtimestamp(timestamp, timezone.utc) if timestamp else None

    async def async_image(self) -> bytes | None:
        """Return the image from memory only."""
        data = (self.coordinator.data or {}).get(self._serial_number, {})
        return data.get("last_alarm_image")
