"""Shared helpers for CloudEdge entity platforms."""
from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.helpers.entity import Entity, EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import BATTERY_PARAMETER_CODE, DOMAIN, PTZ2_CODES, PTZ_CODES

if TYPE_CHECKING:
    from . import CloudEdgeCoordinator

# Device type_ids that expose camera/live-stream capabilities. Devices
# without a matching type_id (chimes, sensors, ...) must never become
# camera entities.
CAMERA_TYPE_IDS = (1, 2, 3, 4, 5)


def is_camera_device(device_info: dict[str, Any] | None) -> bool:
    """Return True for devices that support camera/live-stream entities."""
    return bool(device_info) and device_info.get("type_id") in CAMERA_TYPE_IDS


def ptz_codes(device_info: dict[str, Any] | None) -> tuple[str, str] | None:
    """Return the start and stop codes of a camera's motor, None without one.

    Reads the capabilities that the CloudEdge app reads, and picks the codes
    the way it does.
    """
    capabilities = (device_info or {}).get("capabilities") or {}
    try:
        ptz, ptz2 = (int(capabilities.get(key) or 0) > 0 for key in ("ptz", "ptz2"))
    except ValueError:
        return None
    if not (ptz or ptz2):
        return None
    return PTZ2_CODES if capabilities.get("msc") or not ptz else PTZ_CODES


def uses_ppcs(device_info: dict[str, Any] | None) -> bool:
    """Return True for an older camera, which pycloudedge reaches over PPCS.

    It streams live video, but does not play the recordings on its SD card.
    """
    return str((device_info or {}).get("device_p2p") or "").lower() == "ppcs"


def is_battery_device(device_info: dict[str, Any] | None) -> bool:
    """Return True for a device that runs on a battery: it reports its level.

    Older cameras report nothing. Most have a battery, so they all count:
    better a live view that pauses than an empty battery.
    """
    if uses_ppcs(device_info):
        return True
    configuration = (device_info or {}).get("configuration")
    return isinstance(configuration, dict) and BATTERY_PARAMETER_CODE in configuration


def capability(device_info: dict[str, Any] | None, key: str) -> int:
    """Return the level of a capability of the device, 0 without it."""
    try:
        return int(((device_info or {}).get("capabilities") or {}).get(key) or 0)
    except (TypeError, ValueError):
        return 0


def parameter(device_info: dict[str, Any] | None, code: str) -> Any:
    """Return the value of a parameter, None if the device does not report it."""
    configuration = (device_info or {}).get("configuration") or {}
    return (configuration.get(code) or {}).get("value")


def firmware(device_info: dict[str, Any] | None) -> tuple[str | None, str | None]:
    """Return the hardware platform and the version of the firmware.

    CloudEdge writes both in one text: ``vendor-platform-model-version``.
    """
    code = str(parameter(device_info, "51") or (device_info or {}).get("firmware_code") or "")
    parts = code.split("-")
    return (parts[1], parts[-1]) if len(parts) > 2 else (None, code or None)


@callback
def async_add_new_entities(
    coordinator: CloudEdgeCoordinator,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    build: Callable[[], Iterable[Entity]],
) -> None:
    """Add the entities of ``build``, also those that a later update brings."""
    added: set[str] = set()

    @callback
    def _async_add_missing() -> None:
        entities = [entity for entity in build() if entity.unique_id not in added]
        if entities:
            added.update(entity.unique_id for entity in entities)
            async_add_entities(entities)

    config_entry.async_on_unload(coordinator.async_add_listener(_async_add_missing))
    _async_add_missing()


class CloudEdgeEntityMixin:
    """Device-registry metadata shared by every CloudEdge entity."""

    _serial_number: str
    _device_info: dict[str, Any]

    @property
    def device_info(self) -> dict[str, Any]:
        """Return device information."""
        platform, version = firmware(self._device_info)
        model = parameter(self._device_info, "63")
        return {
            "identifiers": {(DOMAIN, self._serial_number)},
            "name": self._device_info.get("name", f"Camera {self._serial_number}"),
            "manufacturer": "CloudEdge",
            "model": self._device_info.get("type", "SmartEye Camera"),
            "model_id": str(model) if model else None,
            "serial_number": self._serial_number,
            "hw_version": platform,
            "sw_version": version,
        }


class CloudEdgeSettingEntity(CloudEdgeEntityMixin, CoordinatorEntity):
    """A numeric setting of the device that the user can change."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
        key: str,
        code: str,
    ) -> None:
        super().__init__(coordinator)
        self._serial_number = serial_number
        self._device_info = device_info
        self._code = code
        self._attr_translation_key = key
        self._attr_unique_id = f"{DOMAIN}_{serial_number}_{key}"

    @property
    def available(self) -> bool:
        """Return True while the device reports the setting."""
        return super().available and self._setting is not None

    @property
    def _setting(self) -> int | None:
        """Return the value that the device reports."""
        device_info = (self.coordinator.data or {}).get(self._serial_number)
        try:
            return int(parameter(device_info, self._code))
        except (TypeError, ValueError):
            return None

    async def _async_change(self, value: int) -> None:
        """Send a new value to the device."""
        await self.coordinator.async_set_device_parameter(
            self._serial_number, self._code, value
        )
