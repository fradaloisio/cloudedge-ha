"""
CloudEdge integration for Home Assistant.

This integration provides support for CloudEdge cameras and IoT devices,
allowing you to monitor and control your devices through Home Assistant.
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path
from typing import Dict, Any

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .app_profile import profile_kwargs
from .const import (
    ACCOUNT_ISSUE,
    DOMAIN,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_COUNTRY_CODE,
    CONF_PHONE_CODE,
    CONF_REFRESH_INTERVAL,
    DOORBELL_EVENT,
    LOGIN_ELSEWHERE_EVENT,
    PTZ_CODES,
    PTZ_DIRECTIONS,
    PTZ_STOP_VALUE,
    VIDEO_PASSWORD_SET_CODE,
)
from .entity import is_camera_device, ptz_codes
from .options import entry_options, recording_options, stream_options, video_passwords
from .recordings import RecordingManager
from .services import async_setup_services, async_unload_services
from .stream_bridge import CloudEdgeStreamManager, StreamOptions
from .auth_recovery import refresh_invalid_session

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.IMAGE,
    Platform.LIGHT,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Offer the camera dashboard, once for all the accounts."""
    url = f"/{DOMAIN}/dashboard.js"
    path = Path(__file__).with_name("dashboard.js")
    await hass.http.async_register_static_paths([StaticPathConfig(url, str(path), False)])
    # With the time of the file, no browser keeps the copy of an older version.
    add_extra_js_url(hass, f"{url}?{int(path.stat().st_mtime)}")
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up CloudEdge from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    # Get configuration
    username = entry.data[CONF_USERNAME]
    password = entry.data[CONF_PASSWORD]
    country_code = entry.data[CONF_COUNTRY_CODE]
    phone_code = entry.data[CONF_PHONE_CODE]

    # Create coordinator. A change of options reloads the entry.
    coordinator = CloudEdgeCoordinator(
        hass, username, password, country_code, phone_code,
        entry_options(entry)[CONF_REFRESH_INTERVAL], entry, stream_options(entry),
    )

    # Validate authentication before first refresh.
    # AuthenticationError -> reauth flow; anything else -> HA retry backoff.
    from cloudedge.exceptions import AuthenticationError

    try:
        try:
            await coordinator.async_validate_authentication()
        except AuthenticationError as err:
            raise ConfigEntryAuthFailed(f"CloudEdge authentication failed: {err}") from err
        except Exception as err:
            raise ConfigEntryNotReady(f"CloudEdge not reachable: {err}") from err

        # A failed first refresh raises ConfigEntryNotReady, so Home Assistant
        # retries the setup with its own backoff instead of loading an entry
        # without entities until the next refresh interval.
        await coordinator.async_safe_first_refresh()

        hass.data[DOMAIN][entry.entry_id] = coordinator
        coordinator.recordings = RecordingManager(
            hass, coordinator, recording_options(entry)
        )
        entry.async_on_unload(
            coordinator.async_add_listener(coordinator.async_check_video_passwords)
        )
        coordinator.async_check_video_passwords()

        # Home Assistant does not unload config entries when it stops, and the
        # bridge and MQTT threads are daemons: without this, FFmpeg, the P2P
        # session, the audio FIFO and the broker connection outlive a stop or
        # restart. Both teardowns block (FFmpeg teardown, bounded worker
        # joins, paho loop join), so keep them off the loop.
        async def _async_stop_transports(_event: Event) -> None:
            await coordinator.async_stop_recordings()
            await hass.async_add_executor_job(coordinator._close_mqtt)
            await hass.async_add_executor_job(coordinator.stop_streams)

        entry.async_on_unload(
            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_transports)
        )

        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

        # Set up services
        await async_setup_services(hass)
        coordinator.recordings.async_start()
    except BaseException:
        # Setup aborted, so async_unload_entry will never run for this
        # entry. Stop the transports started during validation, otherwise
        # the MQTT thread and stream bridges outlive the coordinator.
        hass.data[DOMAIN].pop(entry.entry_id, None)
        with contextlib.suppress(Exception):
            await coordinator.async_stop_recordings()
        with contextlib.suppress(Exception):
            await hass.async_add_executor_job(coordinator._close_mqtt)
        with contextlib.suppress(Exception):
            await hass.async_add_executor_job(coordinator.stop_streams)
        raise

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    # Stop background workers. Do NOT delete the session cache here:
    # unload also runs on every reload, and CloudEdge allows one active
    # session per account — wiping the cache forces a fresh login that
    # logs out the vendor app. Cache removal lives in async_remove_entry.
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        coordinator = hass.data[DOMAIN].pop(entry.entry_id, None)
        if coordinator is not None:
            await coordinator.async_stop_recordings()
            # Close, not just stop: a poll still running in the executor
            # must not restart MQTT on this dismissed coordinator.
            await hass.async_add_executor_job(coordinator._close_mqtt)
            await hass.async_add_executor_job(coordinator.stop_streams)
        # Services are domain-wide: remove them only with the last entry
        if not hass.data[DOMAIN]:
            await async_unload_services(hass)

    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove a config entry and clean up associated files."""
    _LOGGER.info("Removing CloudEdge integration and cleaning up cache files")

    # The cameras keep their repair issues while unloaded: drop them now.
    for (domain, issue_id), issue in list(ir.async_get(hass).issues.items()):
        if domain == DOMAIN and (issue.data or {}).get("entry_id") == entry.entry_id:
            ir.async_delete_issue(hass, DOMAIN, issue_id)

    def _remove_cache_files() -> None:
        # Per-entry cache plus legacy shared variants
        cache_names = [
            f"cloudedge_session_cache_{entry.entry_id}",
            ".cloudedge_session_cache",
            "cloudedge_session_cache",
        ]
        for cache_name in cache_names:
            cache_path = os.path.join(hass.config.config_dir, cache_name)
            try:
                os.remove(cache_path)
                _LOGGER.info("Removed CloudEdge session cache: %s", cache_path)
            except FileNotFoundError:
                pass
            except OSError as e:
                _LOGGER.warning("Failed to remove cache file %s: %s", cache_path, e)

    await hass.async_add_executor_job(_remove_cache_files)



class CloudEdgeCoordinator(DataUpdateCoordinator):
    """Class to manage fetching data from CloudEdge API."""

    # A camera that was just awake counts as online for this long. Then the
    # cloud is asked: a battery camera sleeps again after about 20 seconds.
    _STATUS_CHECK_DELAY = 30
    _RUNTIME_DEVICE_KEYS = (
        "last_motion_event",
        "last_motion_time",
        "last_ring_time",
        "last_alarm_image",
        "last_alarm_time",
    )

    def __init__(
        self,
        hass: HomeAssistant,
        username: str,
        password: str,
        country_code: str,
        phone_code: str,
        refresh_interval: int,
        config_entry: ConfigEntry,
        stream_options: StreamOptions | None = None,
    ) -> None:
        """Initialize."""
        self.username = username
        self.password = password
        self.country_code = country_code
        self.phone_code = phone_code
        self.config_entry = config_entry
        self.client = None
        self._authenticated = False
        self._force_auth_refresh = False
        self._setup_complete = False
        self._last_updated_device = None  # Track which device was last updated
        self._last_update_time: datetime | None = None
        self._mqtt_listener = None
        # Serializes MQTT listener start/stop. Once closed (unload, failed
        # setup, HA stop) MQTT never starts again: a poll still running in
        # the executor would otherwise restart it on a dismissed coordinator,
        # stealing the broker session (same client id) from the new entry.
        self._mqtt_lock = threading.Lock()
        self._mqtt_closed = False
        self._alarm_tasks: dict[str, dict[int, asyncio.Task[None]]] = {}
        self._alarm_sequence = 0
        self._published_alarm: dict[str, int] = {}
        self._alarm_downloads = asyncio.Semaphore(3)
        # Pending status checks, by serial number.
        self._status_checks: dict[str, CALLBACK_TYPE] = {}
        # Guards _fetch_data: a coordinator-level timeout abandons the
        # executor thread but cannot cancel it, so a slow fetch must never
        # overlap the next attempt and race on client/session state.
        self._fetch_lock = threading.Lock()
        self._stream_manager = CloudEdgeStreamManager(self, stream_options)
        # Saves SD card recordings; set by async_setup_entry.
        self.recordings: RecordingManager | None = None
        self._stream_source_listeners: dict[str, set[Callable[[], None]]] = {}
        self._ptz_locks: dict[str, asyncio.Lock] = {}
        # Pictures taken on request: time and JPEG, by serial number.
        self.snapshots: dict[str, tuple[float, bytes]] = {}
        # When a device's parameters were last read on request.
        self.refreshed_at: dict[str, datetime] = {}
        
        _LOGGER.info(
            "Initializing CloudEdge coordinator with %d minute refresh interval",
            refresh_interval,
        )

        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=refresh_interval),
        )

        # DataUpdateCoordinator.__init__ resets data to None; force empty dict
        # so thread callbacks (MQTT) can safely iterate before first refresh.
        self.data: Dict[str, Any] = {}

    def _session_cache_path(self) -> str:
        """Return the per-config-entry pycloudedge session cache path."""
        return os.path.join(
            self.hass.config.config_dir,
            f"cloudedge_session_cache_{self.config_entry.entry_id}",
        )

    async def async_validate_authentication(self):
        """Validate authentication during coordinator setup."""
        _LOGGER.debug("Validating CloudEdge authentication")
        try:
            # Import here to avoid import issues during startup
            from cloudedge import CloudEdgeClient
            from cloudedge.exceptions import AuthenticationError

            if self.client is None:
                _LOGGER.debug("Initializing CloudEdge client for validation")
                self.client = CloudEdgeClient(
                    username=self.username,
                    password=self.password,
                    country_code=self.country_code,
                    phone_code=self.phone_code,
                    debug=False,  # pycloudedge debug dumps raw API traffic (tokens) to logs
                    session_cache_file=self._session_cache_path(),
                    **profile_kwargs(self.config_entry.data),
                    # The OpenAPI state drives Connection Status, so a LAN
                    # ping adds nothing: a sleeping camera rarely answers
                    # (pycloudedge <= 0.1.11 then overrides the cloud's
                    # online flag), and every poll and stream start pays a
                    # config read and a ping per device.
                    enable_network_ping=False,
                )

            # Check if we have valid session data
            if self.client.session_data:
                session_time = self.client.session_data.get('loginTime', 0)
                current_time = int(time.time())
                session_age = current_time - session_time
                
                if session_age < 86400:  # Less than 24 hours
                    _LOGGER.debug("Found valid cached session (%d hours old)", session_age // 3600)
                    self._authenticated = True
                    await self.hass.async_add_executor_job(self._start_mqtt)
                    return
                else:
                    _LOGGER.debug("Cached session expired (%d hours old), will re-authenticate", session_age // 3600)

            # Perform initial authentication
            _LOGGER.debug("Performing initial authentication")
            success = await self.hass.async_add_executor_job(self.client.authenticate)
            if success:
                self._authenticated = True
                _LOGGER.info("Initial CloudEdge authentication successful")
                # Start MQTT listener for real-time push events
                await self.hass.async_add_executor_job(self._start_mqtt)
            else:
                self._authenticated = False
                raise AuthenticationError("Initial authentication failed")
                
        except AuthenticationError:
            self._authenticated = False
            raise
        except Exception as auth_error:
            _LOGGER.error("Initial authentication validation failed: %s", auth_error)
            self._authenticated = False
            raise

    async def _async_update_data(self) -> Dict[str, Any]:
        """Update data via library."""
        from cloudedge.exceptions import AuthenticationError

        _LOGGER.debug("Starting data update cycle")
        try:
            # Add timeout to prevent hanging during Home Assistant startup/shutdown
            result = await asyncio.wait_for(
                self.hass.async_add_executor_job(self._fetch_data),
                timeout=60.0  # 60 second timeout
            )
            # MQTT and streaming callbacks may have arrived during blocking I/O.
            # Merge their latest state on the event loop just before publishing.
            for serial_number, device_info in result.items():
                self._merge_runtime_device_state(serial_number, device_info)
            self._last_update_time = datetime.now(timezone.utc)
            _LOGGER.debug("Data update cycle completed successfully")
            return result
        except asyncio.CancelledError:
            _LOGGER.warning("Data update was cancelled (Home Assistant shutting down?)")
            # Re-raise CancelledError to properly handle shutdown
            raise
        except asyncio.TimeoutError:
            _LOGGER.error("Data update timed out after 60 seconds")
            raise UpdateFailed("CloudEdge API timeout - check network connectivity")
        except AuthenticationError as exception:
            # ConfigEntryAuthFailed tells Home Assistant to start the reauth
            # flow and surface it as an attention item in Settings. Keep
            # connectivity/API failures as UpdateFailed so transient outages do
            # not incorrectly ask the user to replace valid credentials.
            _LOGGER.error("CloudEdge authentication failed: %s", exception)
            self._authenticated = False
            raise ConfigEntryAuthFailed(
                "CloudEdge authentication failed; reauthentication is required"
            ) from exception
        except UpdateFailed:
            # Already a coordinator failure with a specific message raised
            # by _fetch_data: pass it through instead of re-wrapping it.
            raise
        except Exception as exception:
            _LOGGER.error("Data update failed: %s", exception)
            # Reset authentication on certain errors to force re-auth on next update
            if "authentication" in str(exception).lower():
                self._authenticated = False
            raise UpdateFailed(f"Error communicating with API: {exception}") from exception

    def _start_mqtt(self) -> None:
        """Start the MQTT listener for real-time push events."""
        # Held across start(), which is non-blocking (connect_async): a
        # concurrent close then waits for the listener and stops it, instead
        # of missing one that is assigned just after.
        with self._mqtt_lock:
            if self._mqtt_closed:
                _LOGGER.debug("_start_mqtt: coordinator closed, MQTT stays stopped")
                return
            self._start_mqtt_locked()

    def _start_mqtt_locked(self) -> None:
        """Start the MQTT listener; the caller holds _mqtt_lock."""
        _LOGGER.info("_start_mqtt called (listener=%s)", self._mqtt_listener is not None)
        if self._mqtt_listener is not None:
            return
        if self.client is None:
            _LOGGER.warning("_start_mqtt: client is None")
            return

        try:
            from cloudedge.mqtt import CloudEdgeMqttListener
        except ImportError:
            _LOGGER.warning("cloudedge.mqtt not importable — MQTT push disabled")
            return

        mqtt_cfg = self.client.get_mqtt_config()
        _LOGGER.info("_start_mqtt: get_mqtt_config returned %s", bool(mqtt_cfg))
        if not mqtt_cfg or not mqtt_cfg.get("mqtt_host"):
            _LOGGER.warning("No MQTT config available from pycloudedge (mqtt key in session_data: %s)",
                          "mqtt" in (self.client.session_data or {}))
            return

        def _on_event(device_id: str, evt_name: str, evt_type: int, is_motion: bool, extra: dict | None = None) -> None:
            # Runs in the paho thread: do no work here. Coordinator data
            # must only be read/replaced from the event loop, and blocking
            # I/O here stalls the MQTT keepalive loop.
            extra = extra or {}
            _LOGGER.info(
                "MQTT push event: %s  device_id=%s  motion=%s  url=%s",
                evt_name, device_id, is_motion, bool(extra.get("url")),
            )
            if self.hass.loop.is_closed():
                return
            self.hass.loop.call_soon_threadsafe(
                self._async_handle_push_event,
                device_id,
                evt_name,
                evt_type,
                is_motion,
                extra.get("url", ""),
                extra.get("licenseID"),
                extra.get("msgid"),
            )

        def _on_connect() -> None:
            _LOGGER.info("CloudEdge MQTT connected — receiving push events")

        def _on_disconnect() -> None:
            _LOGGER.debug("CloudEdge MQTT disconnected — will reconnect")

        try:
            listener = CloudEdgeMqttListener(
                self.client,
                on_event=_on_event,
                on_connect=_on_connect,
                on_disconnect=_on_disconnect,
            )
            if listener.start():
                self._mqtt_listener = listener
                _LOGGER.info("CloudEdge MQTT listener started: %s", listener.topic)
            else:
                _LOGGER.warning("CloudEdge MQTT listener failed to start")
        except Exception as exc:
            _LOGGER.warning("CloudEdge MQTT setup error: %s", exc)

    @callback
    def _async_handle_push_event(
        self,
        device_id: str,
        evt_name: str,
        evt_type: int,
        is_motion: bool,
        alarm_url: str,
        licence_id: str | None = None,
        message_id: str | None = None,
    ) -> None:
        """Apply an MQTT push event to coordinator data (event loop only)."""
        if self._mqtt_closed:
            return
        if evt_name == LOGIN_ELSEWHERE_EVENT:
            # Never for Home Assistant's own logins: they stop MQTT first.
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                f"{ACCOUNT_ISSUE}_{self.config_entry.entry_id}",
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ACCOUNT_ISSUE,
                translation_placeholders={"account": self.config_entry.title},
                data={"entry_id": self.config_entry.entry_id},
            )
        matched_sn: str | None = None
        matched_name: str | None = None

        new_data = dict(self.data or {})
        for sn, dev_data in new_data.items():
            if str(dev_data.get("device_id")) == device_id:
                # Copy the device dict so entities never observe a
                # half-applied mutation of shared state.
                updated = dict(dev_data)
                updated["connection_status"] = "online"
                if is_motion:
                    updated["last_motion_event"] = evt_name
                    updated["last_motion_time"] = time.time()
                elif evt_name == DOORBELL_EVENT:
                    updated["last_ring_time"] = time.time()
                new_data[sn] = updated
                matched_sn = sn
                matched_name = updated.get("name", sn)
                break

        event = {
            "device_id": device_id,
            "serial_number": matched_sn or "",
            "device_name": matched_name or "",
            "event_type": evt_name,
            "event_code": evt_type,
            "message_id": message_id,
            "is_motion": is_motion,
        }
        # Keep older downloads alive until a newer valid JPEG is available.
        if matched_sn is not None:
            if alarm_url:
                self._alarm_sequence += 1
                sequence = self._alarm_sequence
                pending = self._alarm_tasks.setdefault(matched_sn, {})
                task = self.hass.async_create_task(
                    self._async_fetch_alarm_image(
                        alarm_url, matched_sn, event, sequence, licence_id
                    ),
                    eager_start=False,
                )
                pending[sequence] = task

                def _finished(done: asyncio.Task) -> None:
                    pending.pop(sequence, None)
                    if not pending:
                        self._alarm_tasks.pop(matched_sn, None)

                task.add_done_callback(_finished)
            self._async_plan_status_check(matched_sn)
            self._async_set_runtime_data(new_data)

        self.hass.bus.async_fire(
            f"{DOMAIN}_event", {**event, "alarm_image_url": alarm_url}
        )
        if is_motion and matched_sn is not None and self.recordings is not None:
            self.recordings.async_on_push(matched_sn)

    async def async_stop_recordings(self) -> None:
        """End recording downloads and their P2P sessions."""
        if self.recordings is not None:
            await self.recordings.async_stop()

    def video_password(self, serial_number: str) -> str | None:
        """Return the camera's video password, if one was entered."""
        return video_passwords(self.config_entry).get(serial_number) or None

    def release_recording_session(self, serial_number: str) -> None:
        """Live view is about to start: end a recording's own session."""
        if self.recordings is not None:
            self.recordings.release_session(serial_number)

    def recording_live_streamer(self, serial_number: str, on_frame: Callable) -> Any:
        """Lend a logged-in live session to a recording download, or None."""
        return self._stream_manager.recording_streamer(serial_number, on_frame)

    def recording_lends(self, serial_number: str, streamer: Any) -> bool:
        """Whether live view still lends ``streamer`` to recordings."""
        return self._stream_manager.recording_lends(serial_number, streamer)

    def recording_end_loan(self, serial_number: str, on_frame: Callable) -> None:
        """Stop sending live view's frames to a recording download."""
        self._stream_manager.recording_end_loan(serial_number, on_frame)

    @callback
    def async_check_video_passwords(self) -> None:
        """Raise a repair issue for a camera whose video password is missing.

        Without it the camera ignores the P2P login: no live view and no
        recordings. The cloud only says that a password is set (IoT 216).
        """
        passwords = video_passwords(self.config_entry)
        prefix = "video_password_missing_"
        for (domain, issue_id), issue in list(ir.async_get(self.hass).issues.items()):
            if (
                domain == DOMAIN
                and issue_id.startswith(prefix)
                and (issue.data or {}).get("entry_id") == self.config_entry.entry_id
                and issue_id[len(prefix):] not in (self.data or {})
            ):
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        for serial, device in (self.data or {}).items():
            if not is_camera_device(device):
                continue
            configuration = device.get("configuration") or {}
            flag = (configuration.get(VIDEO_PASSWORD_SET_CODE) or {}).get("value")
            issue_id = f"{prefix}{serial}"
            if str(flag) == "1" and serial not in passwords:
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    issue_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key="video_password_missing",
                    translation_placeholders={"camera": device.get("name") or serial},
                    data={"entry_id": self.config_entry.entry_id},
                )
            else:
                ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    async def async_wait_for_alarm_image(self, serial: str) -> None:
        """Give a pending download a head start without cancelling it on timeout."""
        deadline = self.hass.loop.time() + 3
        while (remaining := deadline - self.hass.loop.time()) > 0:
            published = self._published_alarm.get(serial, 0)
            pending = [
                task for seq, task in self._alarm_tasks.get(serial, {}).items()
                if seq > published and not task.done()
            ]
            if not pending:
                return
            await asyncio.wait(pending, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)

    async def _async_fetch_alarm_image(
        self, alarm_url: str, matched_sn: str, event: dict[str, Any],
        sequence: int, licence_id: str | None = None,
    ) -> None:
        """Publish only a decodable JPEG, before signaling automations."""
        def _download() -> bytes | None:
            from PIL import Image
            from cloudedge.image_decrypt import decrypt_jpgx3_from_url, verify_licence_for_url

            # Intercoms may send a licence distinct from the inventory serial.
            # Only change the key when the signed photo name confirms it.
            candidates = [licence_id]
            if len(matched_sn) == 9:
                candidates.append(matched_sn.zfill(20))

            # Try up to three photos in a burst. Preserve signed query commas.
            for url in re.split(r",\s*(?=https?://)", alarm_url, maxsplit=3)[:3]:
                try:
                    key = next(
                        (value for value in candidates
                         if value and verify_licence_for_url(url, value)),
                        matched_sn,
                    )
                    data = decrypt_jpgx3_from_url(url, key)
                except Exception as exc:
                    # Download exceptions can contain signed URLs.
                    _LOGGER.debug("Alarm download failed (%s)", type(exc).__name__)
                    continue
                if not data:
                    continue
                try:
                    with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
                        image.load()
                except Exception as exc:
                    _LOGGER.debug(
                        "Invalid alarm JPEG (%d bytes, %s)", len(data), type(exc).__name__
                    )
                    continue
                return data
            return None

        # Limit the executor load during bursts. Check ordering again on
        # completion, since downloads may finish in any order.
        async with self._alarm_downloads:
            if self._mqtt_closed or sequence <= self._published_alarm.get(matched_sn, 0):
                return
            jpeg = await self.hass.async_add_executor_job(_download)
        if not jpeg or self._mqtt_closed or sequence <= self._published_alarm.get(matched_sn, 0):
            return

        new_data = dict(self.data or {})
        dev_data = new_data.get(matched_sn)
        if not dev_data:
            return
        self._published_alarm[matched_sn] = sequence
        new_data[matched_sn] = {
            **dev_data, "last_alarm_image": jpeg, "last_alarm_time": time.time()
        }
        self._async_set_runtime_data(new_data)
        self.hass.bus.async_fire(f"{DOMAIN}_alarm_image_ready", event)

    def _stop_mqtt(self) -> None:
        """Stop the MQTT listener; a later _start_mqtt may start a new one."""
        with self._mqtt_lock:
            listener, self._mqtt_listener = self._mqtt_listener, None
        if listener is not None:
            # Outside the lock: stop() joins the paho thread.
            listener.stop()
            _LOGGER.debug("CloudEdge MQTT listener stopped")

    def _close_mqtt(self) -> None:
        """Stop MQTT for good (unload, failed setup, Home Assistant stop)."""
        with self._mqtt_lock:
            self._mqtt_closed = True
        if not self.hass.loop.is_closed():
            self.hass.loop.call_soon_threadsafe(self._cancel_pending)
        self._stop_mqtt()

    @callback
    def _cancel_pending(self) -> None:
        """Cancel the alarm downloads and the status checks."""
        for pending in self._alarm_tasks.values():
            for task in pending.values():
                task.cancel()
        self._alarm_tasks.clear()
        for cancel in self._status_checks.values():
            cancel()
        self._status_checks.clear()

    def _authenticate_client(self, *, force_refresh: bool = False) -> bool:
        """Authenticate and keep MQTT credentials aligned with the session."""
        if self.client is None:
            return False

        self._authenticated = False
        if force_refresh:
            success = refresh_invalid_session(
                self.client,
                stop_transport=self._stop_mqtt,
                start_transport=self._start_mqtt,
            )
        else:
            self._stop_mqtt()
            success = bool(self.client.authenticate())
            if success:
                self._start_mqtt()

        if success:
            self._authenticated = True
            self._force_auth_refresh = False
        return success

    def _is_awake(self, serial_number: str) -> bool:
        """Return True for a camera that streams or was awake a moment ago."""
        return self.is_device_streaming(serial_number) or serial_number in self._status_checks

    @callback
    def _async_plan_status_check(self, serial_number: str) -> None:
        """Count a camera as online for now; ask the cloud a little later."""
        if self._mqtt_closed:
            return
        if serial_number in self._status_checks:
            self._status_checks[serial_number]()
        self._status_checks[serial_number] = async_call_later(
            self.hass, self._STATUS_CHECK_DELAY, partial(self._async_check_status, serial_number)
        )

    async def _async_check_status(self, serial_number: str, _now: datetime) -> None:
        """Publish what the cloud says about a camera that was just awake."""
        if (
            self.is_device_streaming(serial_number)
            or (self.recordings is not None and self.recordings.is_busy(serial_number))
            or self._fetch_lock.locked()  # its answer could be older than this one
        ):
            self._async_plan_status_check(serial_number)
            return
        del self._status_checks[serial_number]
        status = await self.hass.async_add_executor_job(self._cloud_status, serial_number)
        # Without an answer the next poll asks. A push meanwhile is newer.
        if status and serial_number not in self._status_checks:
            self._async_set_runtime_connection_status(serial_number, status)

    def _merge_runtime_device_state(
        self,
        serial_number: str,
        target: dict[str, Any],
    ) -> None:
        """Preserve transient runtime fields across full API refreshes."""
        existing = (self.data or {}).get(serial_number)
        if not existing:
            return

        for key in self._RUNTIME_DEVICE_KEYS:
            if key in existing:
                target[key] = existing[key]

        if self._is_awake(serial_number):
            target["connection_status"] = "online"

    def _publish_runtime_update(self) -> None:
        """Push an in-memory device-state update to entities."""
        if self.hass.loop.is_closed():
            return
        self.hass.loop.call_soon_threadsafe(
            self._async_publish_runtime_update,
        )

    @callback
    def _async_set_runtime_data(self, data: Dict[str, Any]) -> None:
        """Publish runtime state (MQTT push, alarm image, stream status).

        Not async_set_updated_data: that reschedules the poll a full interval
        later and marks the last poll successful. Frequent pushes would then
        postpone polling indefinitely, revive entities after a failed poll,
        and restart polling (a login retry) after an authentication failure.
        """
        self.data = data
        self.async_update_listeners()

    @callback
    def _async_publish_runtime_update(self) -> None:
        """Notify entities on the loop; stream state lives outside data."""
        self.async_update_listeners()

    def set_runtime_connection_status(self, serial_number: str, status: str) -> None:
        """Schedule stream status updates on the Home Assistant event loop."""
        if not self.hass.loop.is_closed():
            self.hass.loop.call_soon_threadsafe(
                self._async_set_runtime_connection_status, serial_number, status
            )
            if status == "online":
                self.hass.loop.call_soon_threadsafe(
                    self._async_plan_status_check, serial_number
                )

    @callback
    def _async_set_runtime_connection_status(self, serial_number: str, status: str) -> None:
        """Update the in-memory connection status for a single device."""
        device_data = (self.data or {}).get(serial_number)
        if not device_data:
            return
        if device_data.get("connection_status") == status:
            return
        self._async_set_runtime_data({
            **self.data,
            serial_number: {**device_data, "connection_status": status},
        })

    def _get_device_connection_status(self, serial_number: str) -> str:
        """Return the connection status of a device.

        1. ``"online"`` while it streams or if it was awake a moment ago.
        2. Otherwise what the cloud says.
        3. Without an answer, the ``online`` flag from the device list.
        """
        if self._is_awake(serial_number):
            return "online"
        if status := self._cloud_status(serial_number):
            return status
        if (self.data or {}).get(serial_number, {}).get("online") is False:
            return "offline"
        return "dormancy"

    def _cloud_status(self, serial_number: str) -> str | None:
        """Ask the cloud if a device is online, asleep or offline.

        This state is authoritative. The ``online`` flag of the device list
        comes from getDeviceOnLine.action, which reports False for every
        sleeping camera.
        """
        try:
            status = self.client.get_device_online_status(serial_number)
        except Exception as exc:
            _LOGGER.debug("connection_status API fetch failed for %s: %s", serial_number, exc)
            return None
        return status if status in ("online", "offline", "dormancy") else None

    def _fetch_data(self) -> Dict[str, Any]:
        """Fetch data from CloudEdge API (one attempt at a time)."""
        if not self._fetch_lock.acquire(blocking=False):
            # A previous fetch timed out at the coordinator level but its
            # executor thread kept running. Two overlapping fetches would
            # race on client/session state.
            raise UpdateFailed(
                "Previous CloudEdge data fetch is still in progress; "
                "skipping this update"
            )
        try:
            return self._fetch_data_locked()
        finally:
            self._fetch_lock.release()

    def _fetch_data_locked(self) -> Dict[str, Any]:
        """Fetch data from CloudEdge API."""
        start_time = time.time()
        _LOGGER.debug("Starting CloudEdge API data fetch")
        
        # Clear last updated device flag on full refresh
        self._last_updated_device = None
        
        # Import here to avoid import issues during startup
        from cloudedge import CloudEdgeClient
        from cloudedge.exceptions import AuthenticationError, CloudEdgeError

        try:
            if self.client is None:
                _LOGGER.debug("Initializing CloudEdge client")
                self.client = CloudEdgeClient(
                    username=self.username,
                    password=self.password,
                    country_code=self.country_code,
                    phone_code=self.phone_code,
                    debug=False,  # pycloudedge debug dumps raw API traffic (tokens) to logs
                    session_cache_file=self._session_cache_path(),
                    **profile_kwargs(self.config_entry.data),
                    enable_network_ping=False,  # see async_validate_authentication
                )

            # Always validate and authenticate before making API calls
            auth_needed = False
            
            if not self._authenticated:
                _LOGGER.debug("No existing authentication, will authenticate")
                auth_needed = True
            else:
                # Check if existing session is still valid
                _LOGGER.debug("Checking existing session validity")
                if not self.client.session_data:
                    _LOGGER.debug("No session data found, re-authentication needed")
                    auth_needed = True
                    self._authenticated = False
                else:
                    # Check session expiration (24 hours)
                    session_time = self.client.session_data.get('loginTime', 0)
                    current_time = int(time.time())
                    session_age = current_time - session_time
                    
                    if session_age > 86400:  # 24 hours
                        _LOGGER.debug("Session expired (%d hours old), re-authentication needed", session_age // 3600)
                        auth_needed = True
                        self._authenticated = False
                    else:
                        _LOGGER.debug("Session is valid (%d hours old)", session_age // 3600)

            # Authenticate if needed
            if auth_needed:
                _LOGGER.debug("Authenticating with CloudEdge API")
                try:
                    success = self._authenticate_client(
                        force_refresh=self._force_auth_refresh
                    )
                    if not success:
                        raise AuthenticationError("Authentication failed")
                    _LOGGER.info("Successfully authenticated with CloudEdge API")
                except AuthenticationError:
                    # Credentials rejected by the server: only this case may
                    # reach the coordinator as ConfigEntryAuthFailed.
                    _LOGGER.error("CloudEdge authentication failed")
                    self._authenticated = False
                    raise
                except Exception as auth_error:
                    # Login failed for a transient reason (network outage,
                    # API error): report it as UpdateFailed so polling
                    # continues and the user is NOT asked to replace valid
                    # credentials.
                    _LOGGER.warning(
                        "CloudEdge login attempt failed (transient): %s", auth_error
                    )
                    self._authenticated = False
                    raise UpdateFailed(
                        f"CloudEdge login failed: {auth_error}"
                    ) from auth_error

            # Get all devices from all homes
            _LOGGER.debug("Fetching device data from CloudEdge API")
            try:
                devices = self.client.get_all_devices()
                _LOGGER.debug("Fetched %d devices from API", len(devices) if devices else 0)
            except AuthenticationError as auth_error:
                _LOGGER.warning("Authentication error during device fetch, retrying with fresh auth: %s", auth_error)
                # The server rejected this token. Do not allow the next
                # attempt to reload the same valid-looking cache entry.
                self._authenticated = False
                self._force_auth_refresh = True

                success = self._authenticate_client(force_refresh=True)
                if not success:
                    raise AuthenticationError("Re-authentication failed")
                _LOGGER.info("Re-authenticated successfully, retrying device fetch")
                
                # Retry device fetch
                devices = self.client.get_all_devices()
            except Exception as device_error:
                _LOGGER.error("Failed to get device list: %s", device_error)
                raise CloudEdgeError(f"Failed to get device list: {device_error}")
            
            # Get detailed information for each device
            device_data = {}
            for device in devices:
                try:
                    _LOGGER.debug("Fetching detailed info for device: %s (SN: %s)", 
                                device.get("name"), device.get("serial_number"))
                    
                    # Names are not unique. Reuse the discovered identity instead
                    # of rediscovering the entire inventory by name for each device.
                    device_info = dict(device)
                    # A status endpoint failure must not skip the separate
                    # configuration request and remove battery/switch data.
                    try:
                        status = self.client.get_device_status(device["device_id"])
                        if status:
                            device_info.update(status)
                    except Exception as status_error:
                        _LOGGER.debug("Could not get device status: %s", status_error)
                    
                    if device_info:
                        serial_number = device["serial_number"]
                        
                        # Now get configuration separately with better error handling
                        try:
                            config_response = self.client.get_device_config(serial_number)
                            if config_response:
                                # Try different response structures
                                iot_data = None
                                
                                if 'result' in config_response and 'iot' in config_response['result']:
                                    iot_data = config_response['result']['iot']
                                elif 'iot' in config_response:
                                    iot_data = config_response['iot']
                                elif isinstance(config_response, dict) and any(key.isdigit() for key in config_response.keys()):
                                    iot_data = config_response
                                
                                if iot_data and isinstance(iot_data, dict):
                                    # Process IoT parameters
                                    from cloudedge.iot_parameters import get_parameter_name, format_parameter_value
                                    
                                    processed_config = {}
                                    for param_code, value in iot_data.items():
                                        param_name = get_parameter_name(param_code)
                                        formatted_value = format_parameter_value(param_name, value)
                                        processed_config[param_code] = {
                                            'name': param_name,
                                            'code': param_code,
                                            'value': value,
                                            'formatted': formatted_value
                                        }
                                    
                                    device_info['configuration'] = processed_config
                                    _LOGGER.info("Device %s has %d parameters", device["name"], len(processed_config))
                                else:
                                    device_info['configuration'] = {}
                                    _LOGGER.debug("Device %s has no IoT data in config response", device["name"])
                            else:
                                device_info['configuration'] = {}
                                _LOGGER.debug("Device %s config response was empty", device["name"])
                        except Exception as config_error:
                            if isinstance(config_error, AuthenticationError):
                                _LOGGER.warning(
                                    "CloudEdge rejected IoT authorization for %s; "
                                    "configuration entities cannot be refreshed", device["name"]
                                )
                            else:
                                _LOGGER.debug("Could not get config for device %s: %s", device["name"], type(config_error).__name__)
                            device_info['configuration'] = {}
                        
                        # Fetch dormancy-aware connection status
                        self._merge_runtime_device_state(serial_number, device_info)
                        device_info["connection_status"] = (
                            self._get_device_connection_status(serial_number)
                        )

                        device_data[serial_number] = device_info
                        
                        # Debug: Log configuration data structure
                        config = device_info.get("configuration", {})
                        if config:
                            _LOGGER.debug(
                                "Device %s has %d configuration parameters: %s",
                                device["name"],
                                len(config),
                                list(config.keys())[:10] if config else "None"  # Show first 10 parameter codes
                            )
                        else:
                            # Some devices (like chimes, doorbells) don't have configuration parameters
                            # This is normal, so just log at debug level
                            device_type = device_info.get("type", "Unknown")
                            _LOGGER.debug(
                                "Device %s (%s) has no configuration parameters (this is normal for some device types)",
                                device["name"],
                                device_type
                            )
                        
                        _LOGGER.debug(
                            "Retrieved data for device %s (%s)",
                            device["name"],
                            device["serial_number"],
                        )
                except Exception as e:
                    _LOGGER.warning(
                        "Failed to get detailed info for device %s: %s",
                        device["name"],
                        e,
                    )
                    # Add basic device info even if detailed info fails
                    serial_number = device["serial_number"]
                    fallback_device = dict(device)
                    self._merge_runtime_device_state(serial_number, fallback_device)
                    fallback_device["connection_status"] = (
                        self._get_device_connection_status(serial_number)
                    )
                    device_data[serial_number] = fallback_device

            for serial_number, device_info in device_data.items():
                if not device_info.get("configuration"):
                    previous_config = (self.data or {}).get(serial_number, {}).get("configuration")
                    if previous_config:
                        device_info["configuration"] = dict(previous_config)
                self._merge_runtime_device_state(serial_number, device_info)

            self._stream_manager.remove_missing(set(device_data))

            # Recover a failed login-time IoT fetch before retrying MQTT.
            # The library owns refresh throttling and credential locking;
            # older releases can only retry with their cached configuration.
            # A poll that outlives an unload (in flight or abandoned by the
            # update timeout) must not restart MQTT on the closed coordinator.
            if (
                self._mqtt_listener is None
                and self.client is not None
                and not self._mqtt_closed
            ):
                try:
                    refresh_mqtt = getattr(self.client, "refresh_mqtt_config", None)
                    mqtt_config = (
                        refresh_mqtt()
                        if callable(refresh_mqtt)
                        else self.client.get_mqtt_config()
                    )
                    if mqtt_config:
                        self._start_mqtt()
                except Exception as exc:
                    _LOGGER.debug("Deferred MQTT start failed: %s", exc)

            fetch_time = time.time() - start_time
            _LOGGER.info(
                "Successfully fetched data for %d devices in %.2f seconds",
                len(device_data),
                fetch_time,
            )
            return device_data

        except AuthenticationError as e:
            _LOGGER.error("Authentication failed: %s", e)
            self._authenticated = False
            self._force_auth_refresh = True
            # Preserve the exception type across the executor boundary. The
            # async coordinator converts it to ConfigEntryAuthFailed, which is
            # the Home Assistant signal that creates a reauthentication alert.
            raise
        except UpdateFailed:
            # Raised directly by this fetch (e.g. transient login failure):
            # pass through with its specific message.
            raise
        except CloudEdgeError as e:
            _LOGGER.error("CloudEdge API error: %s", e)
            raise UpdateFailed(f"CloudEdge API error: {e}")
        except Exception as e:
            _LOGGER.error("Unexpected error: %s", e)
            raise UpdateFailed(f"Unexpected error: {e}")

    @property
    def refresh_interval_minutes(self) -> int:
        """Return the refresh interval in minutes."""
        return int(self.update_interval.total_seconds() / 60) if self.update_interval else 0

    async def async_refresh_device_config(
        self, device_name: str, *, serial_number: str | None = None
    ) -> bool:
        """
        Refresh configuration for a specific device without affecting other devices.
        
        Args:
            device_name (str): Name of the device to refresh
            
        Returns:
            bool: True if successful, False otherwise
        """
        _LOGGER.debug("Refreshing configuration for device: %s", device_name)
        
        try:
            # Find the device in coordinator data
            device = None
            device_sn = None
            
            for sn, device_data in self.data.items():
                if (sn == serial_number if serial_number is not None
                        else device_data.get('name') == device_name):
                    device = device_data
                    device_sn = sn
                    break
            
            if not device or not device_sn:
                _LOGGER.error("Device %s not found in coordinator data", device_name)
                return False
            
            # Get fresh device configuration from API
            try:
                config = await self.hass.async_add_executor_job(
                    self.client.get_device_config, device_sn
                )
                _LOGGER.info("get_device_config returned for %s: %s", 
                           device_name, "data" if config else "None")
            except Exception as e:
                _LOGGER.error("get_device_config failed for %s: %s (type: %s)", 
                            device_name, str(e), type(e).__name__)
                config = None
            
            if config:
                # Try different response structures
                iot_data = None
                
                if 'result' in config and 'iot' in config['result']:
                    iot_data = config['result']['iot']
                elif 'iot' in config:
                    iot_data = config['iot']
                elif isinstance(config, dict) and any(key.isdigit() for key in config.keys()):
                    iot_data = config
                
                # Battery devices can acknowledge a read without returning
                # parameters. Keep the last known values, as polling does.
                if iot_data == {}:
                    return True
                if isinstance(iot_data, dict):
                    # Process IoT parameters for display
                    from cloudedge.iot_parameters import get_parameter_name, format_parameter_value
                    
                    processed_config = {}
                    for param_code, value in iot_data.items():
                        param_name = get_parameter_name(param_code)
                        formatted_value = format_parameter_value(param_name, value)
                        # Use parameter CODE as key, not parameter name
                        processed_config[param_code] = {
                            'name': param_name,
                            'code': param_code,
                            'value': value,
                            'formatted': formatted_value
                        }
                    
                    # Update only this device's configuration
                    self.data[device_sn]['configuration'] = processed_config
                    
                    _LOGGER.info("Successfully refreshed %d parameters for device %s", 
                               len(processed_config), device_name)
                    
                    # Notify existing entities about the update
                    self.refreshed_at[device_sn] = datetime.now(timezone.utc)
                    self.async_update_listeners()
                    
                    return True
                else:
                    _LOGGER.warning("No valid IoT data found for device %s", device_name)
                    return False
            else:
                _LOGGER.warning("No configuration data received for device %s", device_name)
                return False
                
        except Exception as e:
            _LOGGER.error("Error refreshing device %s configuration: %s", device_name, e)
            return False

    def get_coordinator_info(self) -> Dict[str, Any]:
        """Get coordinator diagnostic information."""
        return {
            "refresh_interval_minutes": self.refresh_interval_minutes,
            "last_update_success": self.last_update_success,
            "last_update_time": self._last_update_time,
            "authenticated": self._authenticated,
            "device_count": len(self.data) if self.data else 0,
            "active_streams": sum(
                1 for serial_number in (self.data or {}) if self.is_device_streaming(serial_number)
            ),
            "update_interval_seconds": self.update_interval.total_seconds() if self.update_interval else None,
        }

    def get_device_for_stream(self, serial_number: str) -> Dict[str, Any] | None:
        """Return the latest known device dict for live streaming."""
        device = (self.data or {}).get(serial_number)
        if device:
            return device

        if self.client and self.client.session_data:
            try:
                devices = self.client.get_all_devices()
                for candidate in devices:
                    if candidate.get("serial_number") == serial_number:
                        return candidate
            except Exception as err:
                _LOGGER.debug("Failed to refresh stream device %s: %s", serial_number, err)
        return None

    async def async_set_device_parameter(
        self,
        serial_number: str,
        parameter_code: str,
        value: int | float | str | bool | dict[str, Any],
        *,
        device: dict[str, Any] | None = None,
        direct: bool = False,
    ) -> None:
        """Control the entity's exact device, including accounts with duplicate names.

        ``direct`` forwards an 800-series action code to the device itself
        (omitting ``target=server``) instead of only storing it server-side;
        pet-feeder actions such as ``PET_FEED`` (845) need this form. It is
        opt-in so existing writes, including PTZ, keep their current path.
        """
        if self.client is None:
            raise HomeAssistantError(f"Device {serial_number} is not available")
        if device is None:
            device = (self.data or {}).get(serial_number)
        if device is None:
            # The caller resolved this device outside coordinator data (or
            # the device has not been polled in yet): look it up in the live
            # inventory rather than failing the write.
            device = await self.hass.async_add_executor_job(
                self.get_device_for_stream, serial_number
            )
        if device is None:
            raise HomeAssistantError(f"Device {serial_number} is not available")
        try:
            # Preserve the existing call for ordinary writes, including PTZ.
            write_kwargs: dict[str, Any] = {"device_id": device.get("device_id")}
            if direct:
                write_kwargs["direct"] = True
            success = await self.hass.async_add_executor_job(partial(
                self.client.set_device_config,
                serial_number,
                {parameter_code: value},
                **write_kwargs,
            ))
        except Exception as err:
            raise HomeAssistantError(f"Failed to set parameter {parameter_code}: {err}") from err
        if not success:
            raise HomeAssistantError(f"Failed to set parameter {parameter_code}: API returned false")
        await self.async_refresh_device_config(
            device.get("name", serial_number), serial_number=serial_number
        )

    async def async_move_ptz(
        self, serial_number: str, direction: str, duration: float
    ) -> None:
        """Turn a camera for ``duration`` seconds, then stop it."""
        device = (self.data or {}).get(serial_number)
        if self.client is None or device is None:
            raise HomeAssistantError(f"Device {serial_number} is not available")
        # Queue repeated presses: overlapping moves would stop each other.
        lock = self._ptz_locks.setdefault(serial_number, asyncio.Lock())
        await lock.acquire()
        move = self.hass.async_add_executor_job(
            self._move_ptz,
            serial_number,
            device.get("device_id"),
            ptz_codes(device) or PTZ_CODES,
            PTZ_DIRECTIONS[direction],
            duration,
        )
        # The job outlives a cancelled caller, such as a restarted script:
        # only its end lets the next move start.
        move.add_done_callback(lambda _: lock.release())
        try:
            await asyncio.shield(move)
        except Exception as err:
            raise HomeAssistantError(f"Failed to move the camera: {err}") from err

    def _move_ptz(
        self,
        serial_number: str,
        device_id: Any,
        codes: tuple[str, str],
        speeds: str,
        duration: float,
    ) -> None:
        """Start, wait and stop in one executor job, which cannot be cancelled.

        async_set_device_parameter is not used here: it reads the whole
        configuration back after each write, which would delay the stop.
        """
        start_code, stop_code = codes
        try:
            # Wakes a dormant battery camera first. Direct, as in the app: a
            # camera that just woke can ignore the default form.
            if not self.client.set_device_config(
                serial_number, {start_code: speeds}, device_id=device_id, direct=True
            ):
                raise HomeAssistantError("the start command was not accepted")
            time.sleep(duration)
        except Exception:
            # The start may have arrived even when its reply did not.
            with contextlib.suppress(Exception):
                self._stop_ptz(serial_number, device_id, stop_code)
            raise
        self._stop_ptz(serial_number, device_id, stop_code)

    def _stop_ptz(self, serial_number: str, device_id: Any, stop_code: str) -> None:
        """Stop the motor, without a status check that would delay it.

        The library sends a direct command only once, and a lost stop leaves
        the camera turning: try again before giving up.
        """
        for attempt in range(3):
            if attempt:
                time.sleep(0.5)
            try:
                if self.client.set_device_config(
                    serial_number,
                    {stop_code: PTZ_STOP_VALUE},
                    auto_wake=False,
                    device_id=device_id,
                    direct=True,
                ):
                    return
                error: Exception = HomeAssistantError("the stop command was not accepted")
            except Exception as err:
                error = err
        raise error

    async def async_get_stream_source(self, serial_number: str) -> str | None:
        """Return a local stream source URL for the requested device."""
        bridge = self._stream_manager.get_bridge(serial_number)
        return await self.hass.async_add_executor_job(bridge.ensure_started)

    async def async_take_snapshot(self, serial_number: str) -> None:
        """Update a camera's preview and parameters; wakes the camera."""
        name = self.data[serial_number].get("name", serial_number)
        bridge = self._stream_manager.get_bridge(serial_number)
        picture = await self.hass.async_add_executor_job(bridge.take_snapshot)
        if picture is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="no_snapshot",
                translation_placeholders={"camera": name},
            )
        self.snapshots[serial_number] = time.time(), picture
        await self.async_refresh_device_config(name, serial_number=serial_number)

    def is_device_streaming(self, serial_number: str) -> bool:
        """Return True if the bridge for the device is active."""
        return self._stream_manager.is_streaming(serial_number)

    def get_stream_profile(self, serial_number: str) -> str:
        """Return the requested live stream profile."""
        return self._stream_manager.get_profile(serial_number)

    def set_stream_profile(self, serial_number: str, profile: str) -> None:
        """Set the requested live stream profile."""
        self._stream_manager.set_profile(serial_number, profile)

    def get_stream_diagnostics(self, serial_number: str) -> Dict[str, object]:
        """Return runtime streaming diagnostics."""
        return self._stream_manager.diagnostics(serial_number)

    def notify_stream_state_changed(self) -> None:
        """Tell entity listeners that live stream state changed."""
        self._publish_runtime_update()

    @callback
    def async_add_stream_source_listener(
        self, serial_number: str, listener: Callable[[], None]
    ) -> Callable[[], None]:
        """Listen for format changes that require the HA decoder to reopen."""
        self._stream_source_listeners.setdefault(serial_number, set()).add(listener)

        @callback
        def remove_listener() -> None:
            listeners = self._stream_source_listeners.get(serial_number)
            if listeners is not None:
                listeners.discard(listener)
                if not listeners:
                    self._stream_source_listeners.pop(serial_number, None)

        return remove_listener

    def notify_stream_source_changed(
        self, serial_number: str, close_consumers: Callable[[], None]
    ) -> bool:
        """From a media thread, arm HA's fast restart before sending TCP EOF.

        A normal state notification is asynchronous: EOF could reach HA first
        and put it into retry backoff. Keep these two operations ordered on the
        event loop and wait before allowing a different format onto the stream.
        ``close_consumers`` must only close old sockets, without waiting for a
        worker or acquiring a lock held by the calling thread.
        """
        result: Future[bool] = Future()

        @callback
        def change_source() -> None:
            if not result.set_running_or_notify_cancel():
                return
            try:
                for listener in tuple(
                    self._stream_source_listeners.get(serial_number, ())
                ):
                    listener()
                close_consumers()
            except Exception as err:
                result.set_exception(err)
            else:
                result.set_result(True)

        try:
            self.hass.loop.call_soon_threadsafe(change_source)
            return result.result(timeout=5)
        except Exception as err:
            # Cancel a callback still waiting on a stopped/busy event loop;
            # it must not later close consumers belonging to another attempt.
            result.cancel()
            _LOGGER.warning("Could not reopen stream for %s: %s", serial_number, err)
            return False

    def stop_streams(self) -> None:
        """Stop every live stream bridge owned by this coordinator."""
        self._stream_manager.stop_all()
    
    def cleanup_cache(self) -> None:
        """Clean up session cache file."""
        if self.client and hasattr(self.client, 'session_cache_file'):
            cache_file = self.client.session_cache_file
            if os.path.exists(cache_file):
                try:
                    os.remove(cache_file)
                    _LOGGER.info("Cleaned up CloudEdge session cache: %s", cache_file)
                except OSError as e:
                    _LOGGER.warning("Failed to remove cache file %s: %s", cache_file, e)

    async def async_safe_first_refresh(self) -> None:
        """Perform the first refresh; failures go back to Home Assistant.

        A failed refresh raises ConfigEntryNotReady (ConfigEntryAuthFailed
        when the credentials are rejected), so Home Assistant retries the
        setup with its own backoff (5 s, 10 s, 20 s, ...). Swallowing it
        loaded an entry without entities until the next poll, up to 60 min
        later. The authentication check that precedes this can pass offline
        with a cached session, so this is often the first network failure.
        """
        _LOGGER.info("Performing initial CloudEdge data fetch...")
        try:
            # Give a bit more time for initial setup
            await asyncio.wait_for(
                self.async_config_entry_first_refresh(),
                timeout=90.0  # 90 seconds for initial setup
            )
        except asyncio.TimeoutError as err:
            raise ConfigEntryNotReady(
                "Initial CloudEdge data fetch timed out"
            ) from err
        _LOGGER.info("Initial CloudEdge setup completed successfully")
