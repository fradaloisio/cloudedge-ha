"""Camera platform for CloudEdge integration."""
from __future__ import annotations

import dataclasses
import io
import logging
import time
from functools import lru_cache
from typing import Any

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.camera.const import DATA_CAMERA_PREFS
from homeassistant.components.image import infer_image_type
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import CloudEdgeCoordinator
from .const import DOMAIN
from .entity import (
    CloudEdgeEntityMixin,
    is_battery_device,
    is_camera_device,
    uses_ppcs,
)

_LOGGER = logging.getLogger(__name__)

ALARM_IMAGE_MAX_AGE = 3600  # show alarm snapshot for up to 1 hour
# Repair issue: Home Assistant's "Preload camera stream" keeps a stream open
# with no viewer, which keeps waking a battery camera.
PRELOAD_ISSUE = "preload_battery_camera"
_CONNECTING_STREAM_STATES = {"starting", "waking", "connecting", "reconnecting"}


@lru_cache(maxsize=1)
def _render_stream_loading_gif() -> bytes:
    """Render a language-neutral animated loading indicator."""
    import math

    from PIL import Image, ImageDraw

    frames = []
    width, height = 640, 360
    center_x, center_y = width // 2, height // 2
    colors = (
        "#38bdf8",
        "#259fd4",
        "#1786bd",
        "#0e749f",
        "#075985",
        "#164e63",
        "#1f4656",
        "#263f4b",
        "#2b3941",
        "#30353a",
        "#2b3941",
        "#263f4b",
    )
    for frame_index in range(len(colors)):
        frame = Image.new("RGB", (width, height), "#111827")
        draw = ImageDraw.Draw(frame)
        for dot_index in range(len(colors)):
            angle = (2 * math.pi * dot_index / len(colors)) - (math.pi / 2)
            x = center_x + int(math.cos(angle) * 48)
            y = center_y + int(math.sin(angle) * 48)
            color = colors[(dot_index - frame_index) % len(colors)]
            radius = 7
            draw.ellipse(
                (x - radius, y - radius, x + radius, y + radius),
                fill=color,
            )
        frames.append(frame)

    output = io.BytesIO()
    frames[0].save(
        output,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=80,
        loop=0,
        optimize=True,
    )
    return output.getvalue()


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up CloudEdge camera platform."""
    coordinator: CloudEdgeCoordinator = hass.data[DOMAIN][config_entry.entry_id]

    if not coordinator.data:
        _LOGGER.warning("No device data available yet, camera entities will be added when data is available")

    added: set[str] = set()

    def _build_cameras() -> list[CloudEdgeCamera]:
        return [
            CloudEdgeCamera(coordinator, serial_number, device_info)
            for serial_number, device_info in (coordinator.data or {}).items()
            # Only add camera devices
            if is_camera_device(device_info)
        ]

    # Listener must be a sync @callback: async_add_listener invokes
    # listeners synchronously, so an async def would never be awaited.
    # It re-evaluates the inventory on every update, so cameras discovered
    # later (sleeping devices, newly paired) get entities without a reload.
    @callback
    def _async_add_missing() -> None:
        cameras = [camera for camera in _build_cameras() if camera.unique_id not in added]
        if cameras:
            added.update(camera.unique_id for camera in cameras)
            _LOGGER.info("Adding %d newly discovered camera entities", len(cameras))
            async_add_entities(cameras)

    config_entry.async_on_unload(coordinator.async_add_listener(_async_add_missing))
    _async_add_missing()


class CloudEdgeCamera(
    CloudEdgeEntityMixin, CoordinatorEntity[CloudEdgeCoordinator], Camera
):
    """Representation of a CloudEdge camera."""

    _attr_has_entity_name = True
    _attr_supported_features = CameraEntityFeature.ON_OFF | CameraEntityFeature.STREAM

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
    ) -> None:
        """Initialize the camera."""
        super().__init__(coordinator)
        Camera.__init__(self)

        self._serial_number = serial_number
        self._device_info = device_info
        self._attr_unique_id = f"{DOMAIN}_{serial_number}_camera"
        self._attr_name = device_info.get("name", f"Camera {serial_number}")
        self._icon: tuple[str, str, bytes] | None = None
        self._icon_failure: tuple[str, float] | None = None
        self._stream_settings = None
        self._preload_flagged: bool | None = None

    async def async_added_to_hass(self) -> None:
        """Reopen the decoder before the bridge closes an obsolete format."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_stream_source_listener(
                self._serial_number, self._async_stream_source_changed
            )
        )
        # Home Assistant changes this object in place when the user switches
        # "Preload camera stream", and announces nothing.
        if (preferences := self.hass.data.get(DATA_CAMERA_PREFS)) is not None:
            self._stream_settings = await preferences.get_dynamic_stream_settings(
                self.entity_id
            )
        self._async_check_preload()

    @callback
    def _async_check_preload(self) -> None:
        """Keep a repair issue while a battery camera's stream is preloaded."""
        device_data = (self.coordinator.data or {}).get(self._serial_number)
        flagged = bool(
            self._stream_settings is not None
            and self._stream_settings.preload_stream
            and is_battery_device(device_data)
        )
        if flagged == self._preload_flagged:
            return
        self._preload_flagged = flagged
        issue_id = f"{PRELOAD_ISSUE}_{self._serial_number}"
        if not flagged:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        name = device_data.get("name") or self._serial_number
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=True,
            severity=ir.IssueSeverity.WARNING,
            translation_key=PRELOAD_ISSUE,
            translation_placeholders={"camera": name},
            data={
                "entity_id": self.entity_id,
                "camera": name,
                "entry_id": self.coordinator.config_entry.entry_id,
            },
        )

    @callback
    def _async_back_after_removal(self) -> bool:
        """Return True when the entity is only unloaded, as by an entry reload.

        Its repair issue must then stay: created again, it would forget that
        the user chose to ignore it. A removed config entry deletes its
        issues in async_remove_entry.
        """
        registry_entry = er.async_get(self.hass).async_get(self.entity_id)
        return (
            registry_entry is not None
            and registry_entry.disabled_by is None
            and self.coordinator.config_entry.disabled_by is None
        )

    async def async_will_remove_from_hass(self) -> None:
        """Stop this entity's HA Stream: HA core does not do it on removal."""
        if self._preload_flagged and not self._async_back_after_removal():
            ir.async_delete_issue(
                self.hass, DOMAIN, f"{PRELOAD_ISSUE}_{self._serial_number}"
            )
        self._preload_flagged = None
        stream, self.stream = self.stream, None
        if stream is not None:
            # Stream.stop() keeps a preloaded worker running, so clear the
            # flag on a copy: HA shares one settings object per entity_id
            # with the camera preferences and the entity's next Stream, and
            # clearing it in place turned "Preload stream" off until restart.
            # Run stop() in the background: the worker join can last until
            # the bridge ends the worker's connection to its source.
            stream.dynamic_stream_settings = dataclasses.replace(
                stream.dynamic_stream_settings, preload_stream=False
            )
            self.hass.async_create_background_task(
                stream.stop(), f"{DOMAIN} stop stream {self._serial_number}"
            )
        await super().async_will_remove_from_hass()

    @callback
    def _async_stream_source_changed(self) -> None:
        # Fast-restart only a worker that is serving a viewer. During HA's
        # retry backoff (available is False), or once stop() has removed the
        # outputs, update_source() would end the worker loop or leave
        # _fast_restart_once latched, turning a later stop() into a restart
        # that never finishes. Ending the old source alone is safe there.
        stream = self.stream
        if stream is not None and stream.available and stream.outputs():
            stream.update_source(stream.source)

    @property
    def available(self) -> bool:
        """Return if camera is available."""
        # Always available if coordinator has data, don't check device online status
        return self.coordinator.last_update_success and bool(self.coordinator.data)

    @property
    def is_on(self) -> bool:
        """Return true if camera is on.

        Always True so HA keeps polling async_camera_image even when the
        device is in dormancy — the alarm snapshot is still valid.
        """
        return True

    @property
    def is_streaming(self) -> bool:
        """Return True if the live stream bridge is active."""
        return self.coordinator.is_device_streaming(self._serial_number)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes."""
        device_data = self.coordinator.data.get(self._serial_number)
        if not device_data:
            return {}

        attributes = {
            "serial_number": self._serial_number,
            "device_id": device_data.get("device_id"),
            "device_type": device_data.get("type"),
            "last_seen": device_data.get("last_seen"),
        }
        if uses_ppcs(device_data):
            attributes["stream_transport"] = "ppcs"  # an older camera

        # Add configuration parameters if available
        if config := device_data.get("configuration"):
            # Configuration is keyed by numeric IoT code; match on the name.
            for param_info in config.values():
                param_name = (param_info or {}).get("name")
                if param_name in (
                    "DEVICE_RESOLUTION",
                    "WIFI_STRENGTH",
                    "BATTERY_PERCENT",
                    "MOTION_DET_ENABLE",
                    "FRONT_LIGHT_SWITCH",
                    "LED_ENABLE",
                ):
                    attributes[param_name.lower()] = param_info.get("formatted", param_info.get("value"))

        alarm_ts = device_data.get("last_alarm_time")
        if alarm_ts:
            import datetime as dt
            attributes["last_alarm_snapshot"] = (
                dt.datetime.fromtimestamp(alarm_ts, tz=dt.timezone.utc).isoformat()
            )
            alarm_img = device_data.get("last_alarm_image")
            if alarm_img:
                attributes["alarm_snapshot_size"] = len(alarm_img)

        attributes.update(self.coordinator.get_stream_diagnostics(self._serial_number))

        return attributes

    async def stream_source(self) -> str | None:
        """Return the bridge's local MPEG-TS source: an HTTP URL with a secret.

        Home Assistant's stream worker and go2rtc open it; any other request
        to the bridge's loopback port is refused.
        """
        return await self.coordinator.async_get_stream_source(self._serial_number)

    async def async_turn_on(self) -> None:
        """Enable motion detection on this camera."""
        from cloudedge.iot_parameters import get_parameter_code_by_name

        await self.coordinator.async_set_device_parameter(
            self._serial_number, get_parameter_code_by_name("MOTION_DET_ENABLE"), 1
        )

    async def async_turn_off(self) -> None:
        """Disable motion detection on this camera."""
        from cloudedge.iot_parameters import get_parameter_code_by_name

        await self.coordinator.async_set_device_parameter(
            self._serial_number, get_parameter_code_by_name("MOTION_DET_ENABLE"), 0
        )

    def _get_device_icon_url(self) -> str | None:
        """Return the product icon URL stored in coordinator data."""
        data = (
            self.coordinator.data.get(self._serial_number)
            if self.coordinator.data
            else None
        )
        info = data or self._device_info
        url = info.get("device_icon_url")
        return url if isinstance(url, str) and url.startswith("http") else None

    def _handle_coordinator_update(self) -> None:
        """Recheck preload settings when device information changes."""
        super()._handle_coordinator_update()
        self._async_check_preload()

    def _latest_picture(self) -> bytes | None:
        """Return the last snapshot, or for a while the photo of a later alarm."""
        taken_at, snapshot = self.coordinator.snapshots.get(
            self._serial_number, (0, None)
        )
        data = (self.coordinator.data or {}).get(self._serial_number, {})
        alarm_at = data.get("last_alarm_time", 0)
        if alarm_at > taken_at and time.time() - alarm_at < ALARM_IMAGE_MAX_AGE:
            return data.get("last_alarm_image") or snapshot
        return snapshot

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return still image bytes served through the HA camera proxy.

        Prefers the latest picture: a snapshot taken on request or an alarm
        photo (decrypted jpgx3). Without one it returns the device icon.
        """
        stream_state = self.coordinator.get_stream_diagnostics(
            self._serial_number
        ).get("stream_state")
        if stream_state in _CONNECTING_STREAM_STATES:
            try:
                indicator = _render_stream_loading_gif()
            except Exception as err:
                _LOGGER.debug("Loading indicator unavailable, using still image: %s", err)
            else:
                self.content_type = "image/gif"
                return indicator

        self.content_type = "image/jpeg"

        # While a live session is already running, use HA's keyframe
        # converter. Never start or restart a stream from here:
        # Stream.async_get_image() calls start(), and a dashboard poll would
        # then wake a sleeping battery camera every few seconds.
        stream = self.stream
        if (
            stream is not None
            and stream_state == "streaming"
            and self.coordinator.is_device_streaming(self._serial_number)
            and stream.outputs()
        ):
            try:
                live = await stream.async_get_image(width=width, height=height)
            except Exception as err:  # noqa: BLE001 - fall back to stills
                _LOGGER.debug("Live still failed for %s: %s", self._attr_name, err)
                live = None
            if live:
                return live

        await self.coordinator.async_wait_for_alarm_image(self._serial_number)
        if picture := self._latest_picture():
            return picture

        url = self._get_device_icon_url()
        if not url:
            return None
        if self._icon and self._icon[0] == url:
            _, self.content_type, data = self._icon
            return data

        if (self._icon_failure and self._icon_failure[0] == url
                and time.monotonic() < self._icon_failure[1]):
            return None

        try:
            session = async_get_clientsession(self.hass)
            async with session.get(
                url,
                timeout=15,
                headers={"User-Agent": "Mozilla/5.0"},
            ) as resp:
                resp.raise_for_status()
                data = await resp.read()
                response_type = infer_image_type(data)
                if response_type == "image/webp" and data[8:12] != b"WEBP":
                    response_type = None
                if picture := self._latest_picture():
                    return picture
                if not response_type:
                    self._icon_failure = (url, time.monotonic() + 120)
                    return None
                self._icon_failure = None
                self.content_type = response_type
                self._icon = (url, response_type, data)
                return data
        except Exception as err:
            self._icon_failure = (url, time.monotonic() + 120)
            _LOGGER.debug("Could not fetch device icon for %s: %s", self._attr_name, type(err).__name__)
            return None
