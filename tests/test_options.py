"""Config entry options: defaults, the options form and their effect at setup."""
import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch

import pytest
import voluptuous as vol

pytest.importorskip("homeassistant")

from homeassistant.config_entries import OptionsFlowManager
from homeassistant.core import HomeAssistant

from custom_components.cloudedge import CloudEdgeCoordinator, async_setup_entry
from custom_components.cloudedge.config_flow import ConfigFlow
from custom_components.cloudedge.const import DOMAIN
from custom_components.cloudedge.options import entry_options, stream_options
from custom_components.cloudedge.stream_bridge import StreamOptions

SETUP_DATA = {
    "username": "user@example.test",
    "password": "password",
    "country_code": "IT",
    "phone_code": "+39",
}
CHOSEN = {
    "refresh_interval": 15,
    "battery_max_live_minutes": 3,
    "battery_keepalive": False,
    "stream_audio": False,
}


def make_entry(data=SETUP_DATA, options=None):
    entry = Mock(entry_id="test-entry")
    entry.data = dict(data)
    entry.options = dict(options or {})
    return entry


def open_options(entry):
    flow = ConfigFlow.async_get_options_flow(entry)
    flow.hass = Mock()
    flow.hass.config_entries.async_get_known_entry.return_value = entry
    flow.handler = entry.entry_id
    flow.hass.async_add_executor_job = AsyncMock(
        side_effect=lambda function, *args: function(*args)
    )
    return flow


def test_entry_without_options_protects_battery_cameras_by_default():
    # Entries created before the options existed keep their setup interval.
    entry = make_entry({**SETUP_DATA, "refresh_interval": 7})

    assert entry_options(entry) == {
        "refresh_interval": 7,
        "battery_max_live_minutes": 10,
        "battery_keepalive": True,
        "stream_audio": True,
    }
    assert stream_options(entry) == StreamOptions(
        audio=True, battery_keepalive=True, battery_max_live=600.0
    )
    assert entry_options(make_entry())["refresh_interval"] == 5


def test_chosen_options_replace_the_defaults_and_the_setup_interval():
    entry = make_entry({**SETUP_DATA, "refresh_interval": 7}, CHOSEN)

    assert entry_options(entry) == CHOSEN
    assert stream_options(entry) == StreamOptions(
        audio=False, battery_keepalive=False, battery_max_live=180.0
    )


def test_options_form_shows_the_current_values_and_stores_the_new_ones():
    async def run():
        entry = make_entry({**SETUP_DATA, "refresh_interval": 7})

        menu = await open_options(entry).async_step_init()
        assert (menu["type"], menu["step_id"]) == ("menu", "init")
        assert menu["menu_options"] == ["settings", "recordings", "video_password"]

        form = await open_options(entry).async_step_settings()

        assert (form["type"], form["step_id"]) == ("form", "settings")
        shown = {
            str(field): field.description["suggested_value"]
            for field in form["data_schema"].schema
        }
        assert shown == entry_options(entry)

        saved = await open_options(entry).async_step_settings(dict(CHOSEN))

        assert (saved["type"], saved["data"]) == ("create_entry", CHOSEN)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("stored", "submitted", "reloads"),
    [
        ({}, CHOSEN, 1),
        # An entry from before the options, saved as shown: nothing changes.
        ({}, None, 0),
        (CHOSEN, CHOSEN, 0),
    ],
    ids=["changed", "defaults-kept", "unchanged"],
)
def test_saving_the_options_reloads_the_entry_only_when_they_change(
    stored, submitted, reloads
):
    # Home Assistant's own options flow manager applies the result: a
    # changed option takes effect through a reload, which ends live views.
    async def run():
        entry = make_entry({**SETUP_DATA, "refresh_interval": 7}, stored)
        entry.update_listeners = []
        flow = open_options(entry)

        def update_entry(entry, *, options):
            changed, entry.options = options != entry.options, options
            return changed

        flow.hass.config_entries.async_update_entry = update_entry
        manager = OptionsFlowManager(flow.hass)
        form = await flow.async_step_settings()
        shown = {
            str(field): field.description["suggested_value"]
            for field in form["data_schema"].schema
        }
        result = await flow.async_step_settings(dict(submitted or shown))

        await manager.async_finish_flow(flow, result)

        assert flow.hass.config_entries.async_schedule_reload.call_count == reloads
        assert entry_options(entry) == (submitted or shown)

    asyncio.run(run())


@pytest.mark.parametrize(
    "invalid",
    [
        {"refresh_interval": 0},
        {"refresh_interval": 61},
        {"battery_max_live_minutes": -1},
        {"battery_max_live_minutes": 121},
    ],
    ids=lambda invalid: "-".join(f"{key}={value}" for key, value in invalid.items()),
)
def test_options_form_refuses_values_outside_their_range(invalid):
    async def run():
        form = await open_options(make_entry()).async_step_settings()
        with pytest.raises(vol.Invalid):
            form["data_schema"]({**CHOSEN, **invalid})
        # 0 is the documented way to lift the live view limit.
        assert form["data_schema"]({**CHOSEN, "battery_max_live_minutes": 0})

    asyncio.run(run())


def test_setup_applies_the_options(tmp_path):
    async def run():
        hass = HomeAssistant(str(tmp_path))
        hass.data = {DOMAIN: {}}
        hass.config_entries = Mock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        entry = make_entry(options=CHOSEN)
        entry.async_on_unload = Mock()
        with patch("homeassistant.helpers.frame.report_usage"), \
             patch.object(CloudEdgeCoordinator, "async_validate_authentication", AsyncMock()), \
             patch.object(CloudEdgeCoordinator, "async_safe_first_refresh", AsyncMock()), \
             patch("custom_components.cloudedge.async_setup_services", AsyncMock()):
            assert await async_setup_entry(hass, entry)

        coordinator = hass.data[DOMAIN][entry.entry_id]
        assert coordinator.update_interval == timedelta(minutes=15)
        # Audio is off for every camera of the entry, streaming or not.
        assert coordinator.get_stream_diagnostics("sn")["stream_audio_codec"] is None
        await hass.async_stop(force=True)

    asyncio.run(run())


def test_recording_options_default_to_off_and_are_stored_with_the_others(tmp_path):
    async def run():
        entry = make_entry(options=CHOSEN)
        flow = open_options(entry)
        media = tmp_path / "media"
        media.mkdir()
        flow.hass.config.is_allowed_path = lambda path: path.startswith(str(media))

        form = await flow.async_step_recordings()
        shown = {
            str(field): field.description["suggested_value"]
            for field in form["data_schema"].schema
        }
        assert shown["recordings"] is False
        assert shown["recordings_backfill"] is False

        refused = await flow.async_step_recordings(
            {**shown, "recordings": True, "recordings_path": "/config/clips"}
        )
        assert refused["errors"] == {"recordings_path": "recordings_path_not_allowed"}
        refused = await flow.async_step_recordings(
            {**shown, "recordings": True, "recordings_path": "clips"}
        )
        assert refused["errors"] == {"recordings_path": "recordings_path_not_absolute"}
        (media / "file").write_text("")
        refused = await flow.async_step_recordings(
            {**shown, "recordings": True, "recordings_path": str(media / "file")}
        )
        assert refused["errors"] == {"recordings_path": "recordings_path_not_folder"}
        (media / "locked").mkdir(mode=0o500)
        refused = await flow.async_step_recordings(
            {**shown, "recordings": True, "recordings_path": str(media / "locked" / "clips")}
        )
        assert refused["errors"] == {"recordings_path": "recordings_path_not_writable"}

        saved = await flow.async_step_recordings(
            {**shown, "recordings": True, "recordings_path": f" {media}/cloudedge/ "}
        )
        assert saved["data"] == {
            **CHOSEN,
            **shown,
            "recordings": True,
            "recordings_path": f"{media}/cloudedge",
        }

    asyncio.run(run())


def test_a_video_password_is_stored_per_camera_and_removed_when_empty():
    async def run():
        entry = make_entry(options={**CHOSEN, "video_passwords": {"sn-b": "other"}})
        flow = open_options(entry)
        coordinator = Mock(data={
            "sn-a": {"name": "Garden", "type_id": 1},
            "sn-chime": {"name": "Chime", "type_id": 999},
        })
        flow.hass.data = {DOMAIN: {entry.entry_id: coordinator}}

        form = await flow.async_step_video_password()
        # Names only: which cameras have a password, never the password.
        assert form["description_placeholders"] == {"stored": "-"}
        camera_field = next(
            field for field in form["data_schema"].schema if str(field) == "camera"
        )
        options = form["data_schema"].schema[camera_field].config["options"]
        assert options == [{"value": "sn-a", "label": "Garden"}]

        saved = await flow.async_step_video_password(
            {"camera": "sn-a", "video_password": "secret"}
        )
        assert saved["data"]["video_passwords"] == {"sn-b": "other", "sn-a": "secret"}
        assert saved["data"]["refresh_interval"] == CHOSEN["refresh_interval"]

        removed = await open_options(entry).async_step_video_password({"camera": "sn-b"})
        assert removed["data"]["video_passwords"] == {}

    asyncio.run(run())


def test_setup_with_recordings_on_starts_them(tmp_path):
    async def run():
        hass = HomeAssistant(str(tmp_path))
        hass.data = {DOMAIN: {}}
        hass.config_entries = Mock()
        hass.config_entries.async_forward_entry_setups = AsyncMock()
        entry = make_entry(options={
            **CHOSEN,
            "recordings": True,
            "recordings_path": str(tmp_path / "clips"),
            "recordings_max_size_gb": 1.0,
        })
        entry.async_on_unload = Mock()
        with patch("homeassistant.helpers.frame.report_usage"), \
             patch.object(CloudEdgeCoordinator, "async_validate_authentication", AsyncMock()), \
             patch.object(CloudEdgeCoordinator, "async_safe_first_refresh", AsyncMock()), \
             patch("custom_components.cloudedge.async_setup_services", AsyncMock()), \
             patch("custom_components.cloudedge.recordings.ir"):
            assert await async_setup_entry(hass, entry)
            await hass.async_block_till_done()

            coordinator = hass.data[DOMAIN][entry.entry_id]
            assert coordinator.recordings.options.enabled
            assert coordinator.recordings.options.max_bytes == 1024**3
            await coordinator.async_stop_recordings()
        await hass.async_stop(force=True)

    asyncio.run(run())
