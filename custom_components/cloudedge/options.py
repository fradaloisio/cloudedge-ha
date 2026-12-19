"""Config entry options: polling, live-stream and recording settings."""
from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry

from .const import (
    CONF_BATTERY_KEEPALIVE,
    CONF_BATTERY_MAX_LIVE_MINUTES,
    CONF_RECORDINGS,
    CONF_RECORDINGS_AUDIO,
    CONF_RECORDINGS_BACKFILL,
    CONF_RECORDINGS_BACKFILL_HOURS,
    CONF_RECORDINGS_MAX_SIZE_GB,
    CONF_RECORDINGS_MIN_FREE_MB,
    CONF_RECORDINGS_PATH,
    CONF_RECORDINGS_RETENTION_DAYS,
    CONF_REFRESH_INTERVAL,
    CONF_STREAM_AUDIO,
    CONF_VIDEO_PASSWORDS,
    DEFAULT_BATTERY_KEEPALIVE,
    DEFAULT_BATTERY_MAX_LIVE_MINUTES,
    DEFAULT_RECORDINGS,
    DEFAULT_RECORDINGS_AUDIO,
    DEFAULT_RECORDINGS_BACKFILL,
    DEFAULT_RECORDINGS_BACKFILL_HOURS,
    DEFAULT_RECORDINGS_MAX_SIZE_GB,
    DEFAULT_RECORDINGS_MIN_FREE_MB,
    DEFAULT_RECORDINGS_PATH,
    DEFAULT_RECORDINGS_RETENTION_DAYS,
    DEFAULT_REFRESH_INTERVAL,
    DEFAULT_STREAM_AUDIO,
)
from .recordings import RecordingOptions
from .stream_bridge import StreamOptions

RECORDING_DEFAULTS: dict[str, Any] = {
    CONF_RECORDINGS: DEFAULT_RECORDINGS,
    CONF_RECORDINGS_PATH: DEFAULT_RECORDINGS_PATH,
    CONF_RECORDINGS_RETENTION_DAYS: DEFAULT_RECORDINGS_RETENTION_DAYS,
    CONF_RECORDINGS_MAX_SIZE_GB: DEFAULT_RECORDINGS_MAX_SIZE_GB,
    CONF_RECORDINGS_MIN_FREE_MB: DEFAULT_RECORDINGS_MIN_FREE_MB,
    CONF_RECORDINGS_BACKFILL: DEFAULT_RECORDINGS_BACKFILL,
    CONF_RECORDINGS_BACKFILL_HOURS: DEFAULT_RECORDINGS_BACKFILL_HOURS,
    CONF_RECORDINGS_AUDIO: DEFAULT_RECORDINGS_AUDIO,
}


def entry_options(entry: ConfigEntry) -> dict[str, Any]:
    """Return the polling and live-stream options, with their defaults."""
    options = entry.options
    return {
        # Before the options existed, the interval was chosen at setup.
        CONF_REFRESH_INTERVAL: options.get(
            CONF_REFRESH_INTERVAL,
            entry.data.get(CONF_REFRESH_INTERVAL, DEFAULT_REFRESH_INTERVAL),
        ),
        CONF_BATTERY_MAX_LIVE_MINUTES: options.get(
            CONF_BATTERY_MAX_LIVE_MINUTES, DEFAULT_BATTERY_MAX_LIVE_MINUTES
        ),
        CONF_BATTERY_KEEPALIVE: options.get(
            CONF_BATTERY_KEEPALIVE, DEFAULT_BATTERY_KEEPALIVE
        ),
        CONF_STREAM_AUDIO: options.get(CONF_STREAM_AUDIO, DEFAULT_STREAM_AUDIO),
    }


def recording_entry_options(entry: ConfigEntry) -> dict[str, Any]:
    """Return the recording options, with their defaults."""
    return {
        key: entry.options.get(key, default)
        for key, default in RECORDING_DEFAULTS.items()
    }


def video_passwords(entry: ConfigEntry) -> dict[str, str]:
    """Return the video passwords by serial number."""
    return dict(entry.options.get(CONF_VIDEO_PASSWORDS) or {})


def stream_options(entry: ConfigEntry) -> StreamOptions:
    """Return the entry's live-stream settings."""
    options = entry_options(entry)
    return StreamOptions(
        audio=options[CONF_STREAM_AUDIO],
        battery_keepalive=options[CONF_BATTERY_KEEPALIVE],
        battery_max_live=60.0 * options[CONF_BATTERY_MAX_LIVE_MINUTES],
    )


def recording_options(entry: ConfigEntry) -> RecordingOptions:
    """Return the entry's settings for saving SD card recordings."""
    options = recording_entry_options(entry)
    return RecordingOptions(
        enabled=options[CONF_RECORDINGS],
        path=options[CONF_RECORDINGS_PATH],
        retention_days=options[CONF_RECORDINGS_RETENTION_DAYS],
        max_size_gb=options[CONF_RECORDINGS_MAX_SIZE_GB],
        min_free_mb=options[CONF_RECORDINGS_MIN_FREE_MB],
        backfill=options[CONF_RECORDINGS_BACKFILL],
        backfill_interval_hours=options[CONF_RECORDINGS_BACKFILL_HOURS],
        audio=options[CONF_RECORDINGS_AUDIO],
    )
