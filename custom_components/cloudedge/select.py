"""Select entities for CloudEdge cameras."""
from __future__ import annotations

from typing import Any

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import CloudEdgeCoordinator
from .const import DOMAIN, SENSITIVITY_CODE
from .entity import (
    CloudEdgeEntityMixin,
    CloudEdgeSettingEntity,
    async_add_new_entities,
    capability,
    is_camera_device,
    parameter,
)
from .stream_bridge import (
    STREAM_PROFILE_AUTO,
    STREAM_PROFILE_OPTIONS,
    normalize_stream_profile,
)

# The parameter and the options of each kind of night vision ("dnm").
NIGHT_VISION = {
    1: ("113", {"auto": 0, "day": 1, "night": 2}),
    2: ("209", {"smart": 0, "full_color": 1, "black_white": 2}),
    3: ("209", {"smart": 0, "full_color": 1, "black_white": 2, "color_no_light": 3}),
    5: ("209", {"full_color": 1, "color_no_light": 5}),
}


def night_vision(device_info: dict[str, Any]) -> tuple[str, dict[str, int]] | None:
    """Return the parameter and the options of the night vision, like the app."""
    kind, flags = capability(device_info, "dnm"), capability(device_info, "dnm2")
    for flag, flagged_kind in ((1, 1), (2, 2), (4, 3), (16, 5)):
        if flags & flag:
            kind = flagged_kind
    if kind not in NIGHT_VISION:
        return None
    code, options = NIGHT_VISION[kind]
    return code, {**options, "schedule": 4} if flags & 8 else options


def sensitivity(device_info: dict[str, Any]) -> tuple[str, dict[str, int]] | None:
    """Return the named levels of a camera without a scale, like the app."""
    pir = capability(device_info, "pir")
    if (
        capability(device_info, "plv") > 0  # number.py has the scale
        or pir in (0, 2, 7)
        or capability(device_info, "flt") == 1
    ):
        return None
    levels = {"low": 0, "medium": 1, "high": 2}
    if pir in (4, 5, 6):
        del levels["medium"]
    return SENSITIVITY_CODE, levels


SETTINGS = {"night_vision": night_vision, "motion_sensitivity": sensitivity}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the stream profile and the settings of each camera."""
    coordinator: CloudEdgeCoordinator = hass.data[DOMAIN][config_entry.entry_id]

    def _build() -> list[SelectEntity]:
        selects: list[SelectEntity] = []
        for serial_number, device_info in (coordinator.data or {}).items():
            if is_camera_device(device_info):
                selects.append(CloudEdgeStreamProfileSelect(
                    coordinator, serial_number, device_info
                ))
            for key, choose in SETTINGS.items():
                setting = choose(device_info)
                if setting and parameter(device_info, setting[0]) is not None:
                    selects.append(CloudEdgeSettingSelect(
                        coordinator, serial_number, device_info, key, *setting
                    ))
        return selects

    async_add_new_entities(coordinator, config_entry, async_add_entities, _build)


class CloudEdgeSettingSelect(CloudEdgeSettingEntity, SelectEntity):
    """A setting with named options."""

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
        key: str,
        code: str,
        options: dict[str, int],
    ) -> None:
        super().__init__(coordinator, serial_number, device_info, key, code)
        self._values = options
        self._attr_options = list(options)

    @property
    def current_option(self) -> str | None:
        """Return the option that the camera reports."""
        return next((name for name, value in self._values.items() if value == self._setting), None)

    async def async_select_option(self, option: str) -> None:
        """Change the setting."""
        await self._async_change(self._values[option])


class CloudEdgeStreamProfileSelect(
    CloudEdgeEntityMixin,
    CoordinatorEntity[CloudEdgeCoordinator],
    SelectEntity,
    RestoreEntity,
):
    """Choose the native stream profile for one camera."""

    _attr_has_entity_name = True
    _attr_name = "Stream profile"
    _attr_icon = "mdi:video-switch"
    _attr_options = list(STREAM_PROFILE_OPTIONS)

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._serial_number = serial_number
        self._device_info = device_info
        self._attr_unique_id = f"{DOMAIN}_{serial_number}_stream_profile"

    @property
    def current_option(self) -> str:
        """Return the currently requested profile."""
        return self.coordinator.get_stream_profile(self._serial_number)

    async def async_added_to_hass(self) -> None:
        """Restore the per-camera selection across HA restarts."""
        await super().async_added_to_hass()
        previous = await self.async_get_last_state()
        try:
            profile = normalize_stream_profile(previous.state) if previous else STREAM_PROFILE_AUTO
        except ValueError:
            profile = STREAM_PROFILE_AUTO
        await self.hass.async_add_executor_job(
            self.coordinator.set_stream_profile, self._serial_number, profile
        )

    async def async_select_option(self, option: str) -> None:
        """Apply a new stream profile."""
        await self.hass.async_add_executor_job(
            self.coordinator.set_stream_profile, self._serial_number, option
        )
        self.async_write_ha_state()
