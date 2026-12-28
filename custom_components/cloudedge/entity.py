"""Shared helpers for CloudEdge entity platforms."""
from __future__ import annotations

from typing import Any

from .const import BATTERY_PARAMETER_CODE, DOMAIN, PTZ2_CODES, PTZ_CODES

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


class CloudEdgeEntityMixin:
    """Device-registry metadata shared by every CloudEdge entity."""

    _serial_number: str
    _device_info: dict[str, Any]

    @property
    def device_info(self) -> dict[str, Any]:
        """Return device information."""
        return {
            "identifiers": {(DOMAIN, self._serial_number)},
            "name": self._device_info.get("name", f"Camera {self._serial_number}"),
            "manufacturer": "CloudEdge",
            "model": self._device_info.get("type", "SmartEye Camera"),
            "serial_number": self._serial_number,
            "sw_version": self._device_info.get("firmware_version"),
        }
