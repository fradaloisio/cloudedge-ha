"""Sensor platform for CloudEdge integration."""
from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from typing import Any

from homeassistant.components.sensor import (
    SensorEntity,
    SensorDeviceClass,
    SensorStateClass,
)

# Valid states for the connection status sensor
_CONNECTION_STATUS_OPTIONS = ["online", "dormancy", "offline", "unknown"]
# States of the live view sensor. Any other stream state is the reason that a
# finished view leaves behind (worker_exit, idle_timeout, ...): no view is open.
LIVE_VIEW_STATES = [
    "idle",
    "starting",
    "waking",
    "connecting",
    "reconnecting",
    "streaming",
    "no_video",
    "retry_cooldown",
    "live_limit",
]
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfTemperature
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import CloudEdgeCoordinator
from .const import (
    DOMAIN,
    SENSOR_PARAMETERS,
    ENABLED_BY_DEFAULT_SENSOR_PARAMS,
)
from .entity import CloudEdgeEntityMixin, is_camera_device
from cloudedge.iot_parameters import (
    IOT_PARAMETERS,
    BOOLEAN_PARAMETERS,
    PERCENTAGE_PARAMETERS,
    SECRET_PARAMETER_CODES,
    format_parameter_value,
)

_LOGGER = logging.getLogger(__name__)

TIMESTAMP_PARAMETERS = {"LAST_CHECK_TIME", "DEVICE_ONLINE_TIME"}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up CloudEdge sensor platform."""
    coordinator: CloudEdgeCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    registry = er.async_get(hass)
    curated_names = {code: name for name, code in SENSOR_PARAMETERS.items()}

    # Parameter 197 had a wrong name until 1.10. Keep the sensor of those who use it.
    for serial_number in coordinator.data or {}:
        old_id, new_id = (
            f"{DOMAIN}_{serial_number}_{name}"
            for name in ("abnormal_noise_detection", "rgb_light_switch")
        )
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, old_id)
        if entity_id and not registry.async_get_entity_id("sensor", DOMAIN, new_id):
            registry.async_update_entity(entity_id, new_unique_id=new_id)

    def _build_sensors() -> list[SensorEntity]:
        sensors = []
        for serial_number, device_info in (coordinator.data or {}).items():
            # Connection status sensor is added for every device
            sensors.append(CloudEdgeConnectionStatusSensor(
                coordinator, serial_number, device_info
            ))
            if is_camera_device(device_info):
                sensors.append(CloudEdgeLiveViewSensor(
                    coordinator, serial_number, device_info
                ))

            # Device secrets never become sensors: every user can read a state,
            # and the recorder keeps it.
            config = {
                code: info
                for code, info in (device_info.get("configuration") or {}).items()
                if code not in SECRET_PARAMETER_CODES
            }
            # Restore known identities even if the cloud is unavailable at
            # startup. Their availability still depends on actual data.
            for code, info in IOT_PARAMETERS.items():
                if code in SECRET_PARAMETER_CODES:
                    continue  # never restore a device-secret sensor
                name = curated_names.get(code, info["name"].lower())
                unique_id = f"{DOMAIN}_{serial_number}_{name}"
                if registry.async_get_entity_id("sensor", DOMAIN, unique_id):
                    config.setdefault(code, {})
            if config:
                device_name = device_info.get("name", serial_number)
                _LOGGER.debug("Device %s has %d parameters", device_name, len(config))

                # Log which enabled-by-default parameters are present
                enabled_params_present = [code for code in ENABLED_BY_DEFAULT_SENSOR_PARAMS if code in config]
                _LOGGER.debug("Device %s - Enabled-by-default params present: %s",
                            device_name, enabled_params_present if enabled_params_present else "None")

                for param_name, param_key in SENSOR_PARAMETERS.items():
                    if param_key in config:
                        enabled = param_key in ENABLED_BY_DEFAULT_SENSOR_PARAMS
                        _LOGGER.debug("Creating CloudEdgeConfigSensor %s (code %s) - enabled by default: %s",
                                    param_name, param_key, enabled)
                        sensors.append(CloudEdgeConfigSensor(
                            coordinator, serial_number, device_info, param_name, param_key
                        ))

                for param_code, param_info in config.items():
                    if param_code not in SENSOR_PARAMETERS.values():
                        iot_param_info = IOT_PARAMETERS.get(param_code)
                        if iot_param_info:
                            param_name = iot_param_info["name"].lower()
                        else:
                            param_name = f"param_{param_code}"
                        enabled = param_code in ENABLED_BY_DEFAULT_SENSOR_PARAMS
                        if enabled:
                            _LOGGER.debug("Creating enabled-by-default sensor: %s (code %s)", param_name, param_code)
                        sensors.append(CloudEdgeGenericSensor(
                            coordinator, serial_number, device_info, param_name, param_code, param_info
                        ))
            else:
                sensors.append(CloudEdgeDeviceStatusSensor(
                    coordinator, serial_number, device_info
                ))
        return sensors

    added: set[str] = set()
    built_for: list[frozenset | None] = [None]

    @callback
    def _async_add_missing() -> None:
        # A sleeping camera may expose its parameters only on a later refresh.
        # Keep existing entity IDs and add each newly discovered sensor once.
        # Most updates, stream state changes included, bring no new device or
        # parameter: building every candidate sensor again (and looking each
        # known parameter up in the registry) is then skipped.
        layout = frozenset(
            (serial_number, frozenset(device_info.get("configuration") or ()))
            for serial_number, device_info in (coordinator.data or {}).items()
        )
        if layout == built_for[0]:
            return
        built_for[0] = layout
        sensors = [entity for entity in _build_sensors() if entity.unique_id not in added]
        if sensors:
            added.update(entity.unique_id for entity in sensors)
            _LOGGER.info("Adding %d newly discovered sensor entities", len(sensors))
            async_add_entities(sensors)

    config_entry.async_on_unload(coordinator.async_add_listener(_async_add_missing))
    _async_add_missing()


class CloudEdgeBaseSensor(
    CloudEdgeEntityMixin, CoordinatorEntity[CloudEdgeCoordinator], SensorEntity
):
    """Base class for CloudEdge sensors."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._serial_number = serial_number
        self._device_info = device_info

    @property
    def available(self) -> bool:
        """Return if sensor is available."""
        if not self.coordinator.last_update_success:
            return False
        device_data = self.coordinator.data.get(self._serial_number)
        if device_data is None:
            return False
        param_key = getattr(self, "_param_key", None)
        return param_key is None or bool(device_data.get("configuration", {}).get(param_key))


class CloudEdgeConfigSensor(CloudEdgeBaseSensor):
    """Sensor for device configuration parameters."""

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
        param_name: str,
        param_key: str,
    ) -> None:
        """Initialize the config sensor."""
        super().__init__(coordinator, serial_number, device_info)
        self._param_name = param_name
        self._param_key = param_key
        self._attr_unique_id = f"{DOMAIN}_{serial_number}_{param_name}"
        self._attr_name = param_name.replace("_", " ").title()
        
        # Enable by default if in the enabled list
        self._attr_entity_registry_enabled_default = param_key in ENABLED_BY_DEFAULT_SENSOR_PARAMS
        
        if param_name == "battery_level":
            self._attr_device_class = SensorDeviceClass.BATTERY
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
        elif param_name == "wifi_strength":
            # Don't use SIGNAL_STRENGTH device class since device reports percentage, not dB/dBm
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
            self._attr_icon = "mdi:wifi"
        elif param_name == "device_temperature":
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
            self._attr_state_class = SensorStateClass.MEASUREMENT
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
        elif param_name in ["motion_sensitivity", "speaker_volume", "microphone_volume"]:
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_state_class = SensorStateClass.MEASUREMENT
            # Read-only settings: Home Assistant refuses a sensor in the
            # config category as soon as it is enabled.
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
        else:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> int | float | str | None:
        """Return the value of the sensor."""
        device_data = self.coordinator.data.get(self._serial_number)
        if not device_data:
            return None
        config = device_data.get("configuration", {})
        param_info = config.get(self._param_key)
        if not param_info:
            return None
        value = param_info.get("value")
        if self._param_name in ["battery_level", "wifi_strength", "motion_sensitivity", "speaker_volume", "microphone_volume"]:
            try:
                return int(value) if value is not None else None
            except (ValueError, TypeError):
                return None
        elif self._param_name == "device_temperature":
            try:
                return float(value) if value is not None else None
            except (ValueError, TypeError):
                return None
        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes."""
        device_data = self.coordinator.data.get(self._serial_number)
        if not device_data:
            return {}
        config = device_data.get("configuration", {})
        param_info = config.get(self._param_key)
        if not param_info:
            return {}
        return {
            "parameter_code": self._param_key,
            "raw_value": param_info.get("value"),
            "formatted_value": param_info.get("formatted"),
        }


class CloudEdgeGenericSensor(CloudEdgeBaseSensor):
    """Sensor for device parameter (disabled by default except for important ones)."""

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
        param_name: str,
        param_key: str,
        param_info: dict[str, Any],
    ) -> None:
        """Initialize the generic sensor."""
        super().__init__(coordinator, serial_number, device_info)
        self._param_name = param_name
        self._param_key = param_key
        self._param_info = param_info
        self._attr_unique_id = f"{DOMAIN}_{serial_number}_{param_name}"
        
        # Enable by default for important parameters
        self._attr_entity_registry_enabled_default = param_key in ENABLED_BY_DEFAULT_SENSOR_PARAMS
        
        iot_param_info = IOT_PARAMETERS.get(param_key)
        if iot_param_info:
            self._attr_name = iot_param_info["description"]
            self._iot_param_name = iot_param_info["name"]
        else:
            self._attr_name = f"Parameter {param_key}"
            self._iot_param_name = f"PARAM_{param_key}"
        
        # All generic sensors are diagnostic entities
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        
        if self._iot_param_name in PERCENTAGE_PARAMETERS:
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_state_class = SensorStateClass.MEASUREMENT
            if "BATTERY" in self._iot_param_name:
                self._attr_device_class = SensorDeviceClass.BATTERY
        elif "TEMPERATURE" in self._iot_param_name:
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
            self._attr_state_class = SensorStateClass.MEASUREMENT
            if param_key == "1008":
                self._ambient_millidegrees = False
                self._attr_suggested_display_precision = 2
        elif "HUMIDITY" in self._iot_param_name:
            self._attr_device_class = SensorDeviceClass.HUMIDITY
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif self._iot_param_name in TIMESTAMP_PARAMETERS:
            self._attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> int | float | str | datetime | None:
        """Return the value of the sensor."""
        device_data = self.coordinator.data.get(self._serial_number)
        if not device_data:
            return None
        config = device_data.get("configuration", {})
        param_info = config.get(self._param_key)
        if not param_info:
            return None
        value = param_info.get("value")

        if self._iot_param_name in TIMESTAMP_PARAMETERS:
            try:
                return datetime.fromtimestamp(int(value), tz=timezone.utc)
            except (ValueError, TypeError, OSError):
                return None
        elif self._iot_param_name in BOOLEAN_PARAMETERS:
            try:
                return int(value) if value is not None else None
            except (ValueError, TypeError):
                return None
        elif self._iot_param_name in PERCENTAGE_PARAMETERS:
            try:
                return int(value) if value is not None else None
            except (ValueError, TypeError):
                return None
        elif "TEMPERATURE" in self._iot_param_name:
            try:
                temperature = float(value)
            except (ValueError, TypeError, OverflowError):
                return None
            if isinstance(value, bool) or not math.isfinite(temperature):
                return None
            # Some models send ambient °C directly, including whole degrees.
            # Once the sensor shows millidegrees, keep that scale through
            # freezing. Otherwise 101 → 100 would appear as 0.101 → 100 °C.
            if self._param_key == "1008":
                if abs(temperature) > 100:
                    self._ambient_millidegrees = True
                if self._ambient_millidegrees:
                    return temperature / 1000
            return temperature
        else:
            if isinstance(value, (int, float)):
                return value
            elif isinstance(value, str):
                if len(str(value)) > 200:
                    return f"Text ({len(value)} chars)"
                try:
                    if '.' in value:
                        return float(value)
                    else:
                        return int(value)
                except (ValueError, TypeError):
                    return value
        return value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes."""
        device_data = self.coordinator.data.get(self._serial_number)
        if not device_data:
            return {}
        config = device_data.get("configuration", {})
        param_info = config.get(self._param_key)
        if not param_info:
            return {}
        formatted_value = format_parameter_value(self._iot_param_name, param_info.get("value"), debug_mode=False)
        if self._param_key == "1008":
            temperature = self.native_value
            formatted_value = f"{temperature} °C" if temperature is not None else None
        return {
            "parameter_code": self._param_key,
            "raw_value": param_info.get("value"),
            "formatted_value": formatted_value,
            "parameter_name": self._iot_param_name,
        }


class CloudEdgeDeviceStatusSensor(CloudEdgeBaseSensor):
    """Status sensor for devices without configuration parameters."""

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
    ) -> None:
        """Initialize the status sensor."""
        super().__init__(coordinator, serial_number, device_info)
        self._attr_unique_id = f"{DOMAIN}_{serial_number}_status"
        self._attr_name = "Status"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str:
        """Return the status of the device."""
        device_data = self.coordinator.data.get(self._serial_number)
        if not device_data:
            return "unavailable"
        return "online" if device_data.get("online", False) else "offline"

    @property
    def icon(self) -> str:
        """Return the icon."""
        device_data = self.coordinator.data.get(self._serial_number)
        if not device_data:
            return "mdi:help-circle"
        is_online = device_data.get("online", False)
        device_type = device_data.get("type", "").lower()
        if "chime" in device_type or "doorbell" in device_type:
            return "mdi:bell-ring" if is_online else "mdi:bell-off"
        elif "camera" in device_type:
            return "mdi:cctv" if is_online else "mdi:cctv-off"
        else:
            return "mdi:check-circle" if is_online else "mdi:close-circle"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes."""
        device_data = self.coordinator.data.get(self._serial_number)
        if not device_data:
            return {}
        return {
            "serial_number": self._serial_number,
            "device_type": device_data.get("type"),
            "device_id": device_data.get("device_id"),
            # host_key is the camera's P2P/VVP login secret: never publish it
            # in states (readable by every HA user and kept by the recorder).
            "home_id": device_data.get("home_id"),
            "last_seen": device_data.get("last_seen"),
            "online": device_data.get("online", False),
        }


class CloudEdgeConnectionStatusSensor(CloudEdgeBaseSensor):
    """Sensor that exposes the three-state connection status of a camera.

    States:
      online   – camera is awake and reachable
      dormancy – battery camera is asleep (will wake on command)
      offline  – camera is unreachable
      unknown  – status could not be determined
    """

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = _CONNECTION_STATUS_OPTIONS
    _attr_translation_key = "connection_status"
    _attr_entity_registry_enabled_default = True

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
    ) -> None:
        """Initialize the connection status sensor."""
        super().__init__(coordinator, serial_number, device_info)
        self._attr_unique_id = f"{DOMAIN}_{serial_number}_connection_status"
        self._attr_name = "Connection Status"

    @property
    def native_value(self) -> str | None:
        """Return the current connection status."""
        device_data = self.coordinator.data.get(self._serial_number)
        if not device_data:
            return None
        if self.coordinator.is_device_streaming(self._serial_number):
            return "online"
        status = device_data.get("connection_status", "unknown")
        # Guard against unexpected values from the API
        return status if status in _CONNECTION_STATUS_OPTIONS else "unknown"

    @property
    def icon(self) -> str:
        """Return an icon that reflects the current connection state."""
        status = self.native_value
        if status == "online":
            return "mdi:wifi"
        if status == "dormancy":
            return "mdi:sleep"
        if status == "offline":
            return "mdi:wifi-off"
        return "mdi:help-circle-outline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra diagnostic attributes."""
        device_data = self.coordinator.data.get(self._serial_number)
        if not device_data:
            return {}
        attrs: dict[str, Any] = {
            "serial_number": self._serial_number,
            "online_flag": device_data.get("online"),
            "device_type": device_data.get("type"),
            "stream_active": self.coordinator.is_device_streaming(self._serial_number),
            "stream_state": self.coordinator.get_stream_diagnostics(self._serial_number).get("stream_state"),
        }
        mqtt_connected = getattr(
            self.coordinator, "_mqtt_listener", None
        )
        attrs["mqtt_connected"] = (
            mqtt_connected.connected if mqtt_connected else False
        )
        last_event = device_data.get("last_motion_event")
        if last_event:
            attrs["last_event"] = last_event
        last_time = device_data.get("last_motion_time")
        if last_time:
            from datetime import datetime, timezone
            attrs["last_event_time"] = datetime.fromtimestamp(
                last_time, tz=timezone.utc
            ).isoformat()
        return attrs


class CloudEdgeLiveViewSensor(CloudEdgeBaseSensor):
    """Sensor that tells how far the live view of a camera has got.

    The same value is an attribute of the camera, but Home Assistant only
    translates the states of an entity on a dashboard.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = LIVE_VIEW_STATES
    _attr_translation_key = "live_view"
    _attr_icon = "mdi:cctv"

    def __init__(
        self,
        coordinator: CloudEdgeCoordinator,
        serial_number: str,
        device_info: dict[str, Any],
    ) -> None:
        """Initialize the live view sensor."""
        super().__init__(coordinator, serial_number, device_info)
        self._attr_unique_id = f"{DOMAIN}_{serial_number}_live_view"
        self._pause_unsub: CALLBACK_TYPE | None = None

    @property
    def native_value(self) -> str:
        """Return the state of the live view."""
        state = self.coordinator.get_stream_diagnostics(self._serial_number)["stream_state"]
        return state if state in LIVE_VIEW_STATES else "idle"

    @callback
    def _handle_coordinator_update(self) -> None:
        """Write the new state, and again when a pause ends."""
        super()._handle_coordinator_update()
        self._cancel_pause()
        # The stream announces the start of a pause, not its end.
        diagnostics = self.coordinator.get_stream_diagnostics(self._serial_number)
        pause = max(
            diagnostics.get("stream_retry_cooldown", 0),
            diagnostics.get("stream_live_limit_rest", 0),
        )
        if pause:
            self._pause_unsub = async_call_later(self.hass, pause + 0.5, self._pause_ended)

    @callback
    def _pause_ended(self, _now: datetime) -> None:
        """Show that the live view can start again."""
        self._pause_unsub = None
        self.async_write_ha_state()

    @callback
    def _cancel_pause(self) -> None:
        """Forget the end of the pause."""
        if self._pause_unsub is not None:
            self._pause_unsub()
            self._pause_unsub = None

    async def async_will_remove_from_hass(self) -> None:
        """Cancel the pending timer on removal."""
        self._cancel_pause()
        await super().async_will_remove_from_hass()
