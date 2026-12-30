"""RGB light of CloudEdge cameras."""
from __future__ import annotations

import json
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_EFFECT,
    ATTR_RGB_COLOR,
    EFFECT_OFF,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import CloudEdgeCoordinator
from .const import DOMAIN
from .entity import (
    CloudEdgeEntityMixin,
    async_add_new_entities,
    capability,
    parameter,
)

SWITCH_CODE = "197"
COLOR_CODE = "198"  # the text "[red,green,blue]", dimmed values included
EFFECT_CODE = "200"
STATUS_CODE = "1014"  # some cameras report only this, not the switch
EFFECTS = [EFFECT_OFF, "marquee", "breathing"]  # in the order of their values


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the light of each camera that has one."""
    coordinator: CloudEdgeCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    async_add_new_entities(
        coordinator, config_entry, async_add_entities,
        lambda: [
            CloudEdgeRgbLight(coordinator, serial_number, device_info)
            for serial_number, device_info in (coordinator.data or {}).items()
            if capability(device_info, "rgb") > 0
            or parameter(device_info, SWITCH_CODE) is not None
            or parameter(device_info, COLOR_CODE) is not None
        ],
    )


class CloudEdgeRgbLight(
    CloudEdgeEntityMixin, CoordinatorEntity[CloudEdgeCoordinator], LightEntity
):
    """A coloured light with two moving effects."""

    _attr_has_entity_name = True
    _attr_translation_key = "rgb_light"
    _attr_color_mode = ColorMode.RGB
    _attr_supported_color_modes = {ColorMode.RGB}
    _attr_supported_features = LightEntityFeature.EFFECT
    _attr_effect_list = EFFECTS

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
    ) -> None:
        super().__init__(coordinator)
        self._serial_number = serial_number
        self._device_info = device_info
        self._attr_unique_id = f"{DOMAIN}_{serial_number}_rgb_light"

    def _reported(self, code: str) -> Any:
        return parameter((self.coordinator.data or {}).get(self._serial_number), code)

    @property
    def is_on(self) -> bool | None:
        """Return True while the light is on."""
        state = self._reported(SWITCH_CODE)
        if state is None:
            state = self._reported(STATUS_CODE)
        return None if state is None else str(state) == "1"

    @property
    def _color(self) -> list[int] | None:
        value = self._reported(COLOR_CODE)
        try:
            color = [int(part) for part in (json.loads(value) if isinstance(value, str) else value)]
        except (TypeError, ValueError):
            return None
        return color if len(color) == 3 else None

    @property
    def brightness(self) -> int | None:
        """Return the brightness: the camera has it in the colour itself."""
        return max(self._color) if self._color else None

    @property
    def rgb_color(self) -> tuple[int, ...] | None:
        """Return the colour at full brightness."""
        if not (color := self._color):
            return None
        peak = max(color)
        return tuple(round(part * 255 / peak) for part in color) if peak else (255, 255, 255)

    @property
    def effect(self) -> str | None:
        """Return the running effect."""
        try:
            return EFFECTS[int(self._reported(EFFECT_CODE))]
        except (IndexError, TypeError, ValueError):
            return None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the light on, with a new colour or effect if one is given."""
        if ATTR_RGB_COLOR in kwargs or ATTR_BRIGHTNESS in kwargs:
            color = kwargs.get(ATTR_RGB_COLOR) or self.rgb_color or (255, 255, 255)
            brightness = kwargs.get(ATTR_BRIGHTNESS) or self.brightness or 255
            dimmed = [round(part * brightness / 255) for part in color]
            await self._async_change(COLOR_CODE, json.dumps(dimmed, separators=(",", ":")))
        if ATTR_EFFECT in kwargs:
            await self._async_change(EFFECT_CODE, EFFECTS.index(kwargs[ATTR_EFFECT]))
        await self._async_change(SWITCH_CODE, 1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the light off."""
        await self._async_change(SWITCH_CODE, 0)

    async def _async_change(self, code: str, value: int | str) -> None:
        await self.coordinator.async_set_device_parameter(self._serial_number, code, value)
