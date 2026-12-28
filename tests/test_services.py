"""Service handlers target devices safely: local-first, duplicate-name safe."""
import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip("homeassistant")

from homeassistant.exceptions import HomeAssistantError

from custom_components.cloudedge import services
from custom_components.cloudedge.const import DOMAIN

from test_coordinator import make_coordinator


def make_hass(coordinator):
    hass = Mock()
    hass.data = {DOMAIN: {"test-entry": coordinator}}
    hass.services = Mock()
    hass.services.has_service = Mock(return_value=False)
    hass.config_entries = Mock()
    hass.config_entries.async_entries.return_value = []
    hass.async_add_executor_job = AsyncMock(
        side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs)
    )
    return hass


async def registered_handlers(hass):
    await services.async_setup_services(hass)
    return {
        call.args[1]: call.args[2]
        for call in hass.services.async_register.call_args_list
    }


def test_set_parameter_targets_device_id_with_duplicate_names(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {"name": "Camera", "device_id": "id-a", "serial_number": "sn-a"},
            "sn-b": {"name": "Camera", "device_id": "id-b", "serial_number": "sn-b"},
        }
        coordinator.async_set_device_parameter = AsyncMock()
        coordinator.async_request_refresh = AsyncMock()
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        await handlers["set_parameter"](Mock(data={
            "device_id": "id-b",
            "parameter_name": "FRONT_LIGHT_SWITCH",
            "value": "1",
        }))

        # The write must target the exact device by serial number, carrying
        # the resolved identity so duplicate names cannot redirect it.
        coordinator.async_set_device_parameter.assert_awaited_once_with(
            "sn-b", "167", "1",
            device={"name": "Camera", "device_id": "id-b", "serial_number": "sn-b"},
            direct=False,
        )
        coordinator.async_request_refresh.assert_awaited_once()
        # Local resolution: no cloud lookup was needed.
        coordinator.client.find_device_by_name.assert_not_called()

    asyncio.run(run())


def test_set_parameter_resolves_local_name_without_cloud_lookup(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {"name": "Front Door", "device_id": "id-a", "serial_number": "sn-a"},
        }
        coordinator.async_set_device_parameter = AsyncMock()
        coordinator.async_request_refresh = AsyncMock()
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        await handlers["set_parameter"](Mock(data={
            "device_name": "Front Door",
            "parameter_name": "MOTION_DET_ENABLE",
            "value": 0,
        }))

        coordinator.async_set_device_parameter.assert_awaited_once_with(
            "sn-a", "150", 0,
            device={"name": "Front Door", "device_id": "id-a", "serial_number": "sn-a"},
            direct=False,
        )
        coordinator.client.find_device_by_name.assert_not_called()

    asyncio.run(run())


def test_set_parameter_direct_action_reaches_client(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {"name": "Pet Camera", "device_id": "id-a", "serial_number": "sn-a"},
        }
        coordinator.client.set_device_config.return_value = True
        coordinator.async_request_refresh = AsyncMock()
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        # PET_FEED is an 800-series action: direct=True must reach the
        # client so the write omits target=server and hits the device.
        await handlers["set_parameter"](Mock(data={
            "device_name": "Pet Camera",
            "parameter_name": "PET_FEED",
            "value": 1,
            "direct": True,
        }))

        coordinator.client.set_device_config.assert_called_once_with(
            "sn-a", {"845": 1}, device_id="id-a", direct=True
        )

    asyncio.run(run())


def test_set_parameter_falls_back_to_cloud_lookup_for_unknown_device(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn-a": {"name": "Front Door", "device_id": "id-a", "serial_number": "sn-a"}}
        coordinator.client.find_device_by_name.return_value = {
            "name": "Garage", "device_id": "id-g", "serial_number": "sn-g"
        }
        coordinator.client.set_device_config.return_value = True
        coordinator.async_request_refresh = AsyncMock()
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        # Real write path (no mocked coordinator method): the device exists
        # in the cloud but not yet in coordinator data.
        await handlers["set_parameter"](Mock(data={
            "device_name": "Garage",
            "parameter_name": "LED_ENABLE",
            "value": 1,
        }))

        # The write still targets the exact resolved identity.
        coordinator.client.set_device_config.assert_called_once_with(
            "sn-g", {"103": 1}, device_id="id-g"
        )

    asyncio.run(run())


def test_get_device_info_returns_the_requested_identity_with_duplicate_names(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {"name": "Camera", "device_id": "id-a", "serial_number": "sn-a"},
            "sn-b": {"name": "Camera", "device_id": "id-b", "serial_number": "sn-b"},
        }
        # The library re-resolves by name and picks the first match.
        coordinator.client.get_device_info.return_value = {
            "name": "Camera", "device_id": "id-a", "serial_number": "sn-a",
        }
        coordinator.client.get_device_status.return_value = {"online": True}
        coordinator.client.get_device_config.return_value = {"iot": {"154": 75}}
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        await handlers["get_device_info"](Mock(data={"device_id": "id-b"}))

        event_name, event_data = hass.bus.async_fire.call_args.args
        assert event_name == "cloudedge_device_info"
        info = event_data["device_info"]
        assert info["device_id"] == "id-b"
        assert info["serial_number"] == "sn-b"
        assert info["online"] is True
        assert info["configuration"]["154"]["value"] == 75
        # Reads went through the exact identity, not the ambiguous name.
        coordinator.client.get_device_status.assert_called_once_with("id-b")
        coordinator.client.get_device_config.assert_called_once_with("sn-b")

    asyncio.run(run())


def test_get_device_info_uses_library_result_when_identity_matches(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {"name": "Front Door", "device_id": "id-a", "serial_number": "sn-a"},
        }
        coordinator.client.get_device_info.return_value = {
            "name": "Front Door", "device_id": "id-a", "serial_number": "sn-a",
            "extra": "rich payload",
        }
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        await handlers["get_device_info"](Mock(data={"device_name": "Front Door"}))

        _, event_data = hass.bus.async_fire.call_args.args
        assert event_data["device_info"]["extra"] == "rich payload"
        coordinator.client.get_device_status.assert_not_called()

    asyncio.run(run())


@pytest.mark.parametrize("value", ["Garage", "00123", "", 1.5, 1])
def test_set_parameter_preserves_value_through_real_write(tmp_path, value):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {"name": "Camera", "device_id": "id-a", "serial_number": "sn-a"},
        }
        coordinator.client.set_device_config.return_value = True
        coordinator.client.get_device_config.return_value = {}
        coordinator.async_request_refresh = AsyncMock()
        handlers = await registered_handlers(make_hass(coordinator))

        await handlers["set_parameter"](Mock(data={
            "device_id": "id-a",
            "parameter_name": "DEVICE_NAME",
            "value": value,
        }))

        coordinator.client.set_device_config.assert_called_once_with(
            "sn-a", {"72": value}, device_id="id-a"
        )
        written = coordinator.client.set_device_config.call_args.args[1]["72"]
        assert type(written) is type(value)

    asyncio.run(run())


def test_set_parameter_accepts_smart_detection_mapping(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {"name": "Camera", "device_id": "id-a", "serial_number": "sn-a"},
        }
        coordinator.client.set_device_config.return_value = True
        coordinator.client.get_device_config.return_value = {}
        coordinator.async_request_refresh = AsyncMock()
        hass = coordinator.hass
        hass.data[DOMAIN] = {"test-entry": coordinator}
        await services.async_setup_services(hass)

        await hass.services.async_call(
            DOMAIN,
            "set_parameter",
            {
                "device_id": "id-a",
                "parameter_name": "SMART_DET",
                "value": {"enable": 1, "type": {"car": 0, "person": 1}},
            },
            blocking=True,
        )

        coordinator.client.set_device_config.assert_called_once_with(
            "sn-a", {"141": {"enable": 1, "type": {"car": 0, "person": 1}}},
            device_id="id-a",
        )

    asyncio.run(run())


@pytest.mark.parametrize(("value", "expected"), [(True, 1), (False, 0)])
def test_set_parameter_normalizes_boolean_switch_values(tmp_path, value, expected):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {"name": "Camera", "device_id": "id-a", "serial_number": "sn-a"},
        }
        coordinator.client.set_device_config.return_value = True
        coordinator.client.get_device_config.return_value = {}
        coordinator.async_request_refresh = AsyncMock()
        handlers = await registered_handlers(make_hass(coordinator))

        await handlers["set_parameter"](Mock(data={
            "device_id": "id-a",
            "parameter_name": "LED_ENABLE",
            "value": value,
        }))

        coordinator.client.set_device_config.assert_called_once_with(
            "sn-a", {"103": expected}, device_id="id-a"
        )
        written = coordinator.client.set_device_config.call_args.args[1]["103"]
        assert type(written) is int

    asyncio.run(run())


def test_set_parameter_rejects_unknown_target_or_parameter(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn-a": {"name": "Front Door", "device_id": "id-a", "serial_number": "sn-a"}}
        coordinator.async_set_device_parameter = AsyncMock()
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        with pytest.raises(HomeAssistantError, match="device_name or device_id"):
            await handlers["set_parameter"](Mock(data={
                "parameter_name": "LED_ENABLE",
                "value": 1,
            }))

        with pytest.raises(HomeAssistantError, match="Unknown parameter"):
            await handlers["set_parameter"](Mock(data={
                "device_name": "Front Door",
                "parameter_name": "NOT_A_REAL_PARAMETER",
                "value": 1,
            }))

        coordinator.async_set_device_parameter.assert_not_called()

    asyncio.run(run())


def test_set_parameter_unknown_device_id_never_falls_back_to_name(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn-a": {"name": "Front Door", "device_id": "id-a", "serial_number": "sn-a"}}
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        with pytest.raises(HomeAssistantError, match="not found"):
            await handlers["set_parameter"](Mock(data={
                "device_id": "id-missing",
                "parameter_name": "LED_ENABLE",
                "value": 1,
            }))
        # A wrong device_id must not silently degrade into a name lookup.
        coordinator.client.find_device_by_name.assert_not_called()

    asyncio.run(run())


def test_refresh_parameters_targets_serial_number(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {"name": "Camera", "device_id": "id-a", "serial_number": "sn-a"},
            "sn-b": {"name": "Camera", "device_id": "id-b", "serial_number": "sn-b"},
        }
        coordinator.async_refresh_device_config = AsyncMock(return_value=True)
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        await handlers["refresh_parameters"](Mock(data={"device_id": "id-b"}))

        coordinator.async_refresh_device_config.assert_awaited_once_with(
            "Camera", serial_number="sn-b"
        )

    asyncio.run(run())


def test_refresh_device_without_target_refreshes_every_coordinator(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.async_request_refresh = AsyncMock()
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        await handlers["refresh_device"](Mock(data={}))

        coordinator.async_request_refresh.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("include_config", [True, False])
def test_get_device_info_reads_no_configuration_the_library_returned(tmp_path, include_config):
    # A library that parses the reply itself (or a call without
    # include_config) needs no second configuration read.
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {"name": "Front Door", "device_id": "id-a", "serial_number": "sn-a"},
        }
        library_info = {"name": "Front Door", "device_id": "id-a", "serial_number": "sn-a"}
        if include_config:
            library_info["configuration"] = {
                "154": {"name": "BATTERY_PERCENT", "code": "154", "value": 80},
            }
        coordinator.client.get_device_info.return_value = library_info
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        await handlers["get_device_info"](Mock(data={
            "device_name": "Front Door", "include_config": include_config,
        }))

        _, event_data = hass.bus.async_fire.call_args.args
        if include_config:
            assert event_data["device_info"]["configuration"]["154"]["value"] == 80
        else:
            assert "configuration" not in event_data["device_info"]
        coordinator.client.get_device_config.assert_not_called()

    asyncio.run(run())


def test_get_device_info_fallback_never_publishes_the_alarm_jpeg(tmp_path):
    # When the library lookup fails (e.g. two devices with the same name in
    # pycloudedge 0.1.11), the fallback copied the coordinator's device dict,
    # alarm JPEG bytes included: the recorder could not serialize the event,
    # dropped it and logged the whole payload.
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {
                "name": "Front Door", "device_id": "id-a", "serial_number": "sn-a",
                "last_alarm_image": b"\xff\xd8\xff\xe0 decrypted alarm snapshot",
                "last_alarm_time": 1700000000.0,
            },
        }
        coordinator.client.get_device_info.side_effect = RuntimeError("ambiguous name")
        coordinator.client.get_device_status.return_value = {"online": True}
        coordinator.client.get_device_config.return_value = {"iot": {"154": 75}}
        hass = make_hass(coordinator)
        handlers = await registered_handlers(hass)

        await handlers["get_device_info"](Mock(data={"device_id": "id-a"}))

        _, event_data = hass.bus.async_fire.call_args.args
        json.dumps(event_data)  # what the recorder has to store
        info = event_data["device_info"]
        assert "last_alarm_image" not in info
        assert info["last_alarm_time"] == 1700000000.0
        assert info["configuration"]["154"]["value"] == 75

    asyncio.run(run())


@pytest.mark.parametrize(
    ("fields", "refusal"),
    [
        ({"type_id": 99}, "Chime is not a camera"),
        ({"type_id": 5, "device_p2p": "ppcs"}, "Chime is an older camera"),
    ],
)
def test_sync_recordings_refuses_a_device_that_plays_none(tmp_path, fields, refusal):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-bell": {"name": "Chime", "device_id": "id-c", "serial_number": "sn-bell",
                        **fields},
        }
        coordinator.recordings = Mock(options=Mock(enabled=True))
        handlers = await registered_handlers(make_hass(coordinator))

        with pytest.raises(HomeAssistantError, match=refusal):
            await handlers["sync_recordings"](Mock(data={"device_id": "id-c", "days": 1}))
        coordinator.recordings.sync.assert_not_called()

    asyncio.run(run())


def test_sync_recordings_says_when_saving_recordings_is_off(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.recordings = Mock(options=Mock(enabled=False))
        handlers = await registered_handlers(make_hass(coordinator))

        with pytest.raises(HomeAssistantError, match="Saving recordings is off"):
            await handlers["sync_recordings"](Mock(data={"days": 1}))
        coordinator.recordings.sync.assert_not_called()

    asyncio.run(run())


def test_sync_recordings_fetches_the_targeted_camera(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {
            "sn-a": {"name": "Garden", "device_id": "id-a", "serial_number": "sn-a",
                     "type_id": 5},
        }
        coordinator.recordings = Mock(options=Mock(enabled=True))
        handlers = await registered_handlers(make_hass(coordinator))

        await handlers["sync_recordings"](Mock(data={"device_id": "id-a", "days": 3}))

        coordinator.recordings.sync.assert_called_once_with(["sn-a"], 3)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("parameter", "value"),
    [
        ("MOTION_DET_ENABLE", 1),
        ("UNKNOWN_ACTION", 1),
        ("PET_FEED", 2),
        ("PET_FEED", True),
        ("PET_FEED_2", 0),
        ("PET_FEED_2", -1),
        ("PET_FEED_2", True),
        ("PET_FEED_2", 1.5),
        ("PET_FEED_2", "2"),
        ("PET_FEED_2", {"parts": 2}),
    ],
)
def test_direct_action_rejects_invalid_writes(tmp_path, parameter, value):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn": {"name": "Camera", "serial_number": "sn"}}
        handlers = await registered_handlers(make_hass(coordinator))
        data = services.SET_PARAMETER_SCHEMA({
            "device_name": "Camera", "direct": True,
            "parameter_name": parameter, "value": value,
        })
        with pytest.raises(HomeAssistantError):
            await handlers["set_parameter"](Mock(data=data))
        coordinator.client.set_device_config.assert_not_called()

    asyncio.run(run())


def test_direct_action_requires_one_exact_loaded_device(tmp_path):
    async def run():
        first = make_coordinator(tmp_path)
        second = make_coordinator(tmp_path)
        for key, coord in (("a", first), ("b", second)):
            coord.data = {key: {"name": "Camera", "serial_number": key, "device_id": key}}
            coord.async_request_refresh = AsyncMock()
            coord.async_refresh_device_config = AsyncMock()
        hass = make_hass(first)
        hass.data[DOMAIN]["second-entry"] = second
        handlers = await registered_handlers(hass)
        data = {"direct": True, "parameter_name": "PET_FEED_2", "value": 2}
        for target in (
            {"device_name": "Camera"},
            {"device_name": "Cam"},
            {"device_name": " "},
            {"device_name": "Camera", "device_id": "missing"},
        ):
            with pytest.raises(HomeAssistantError):
                await handlers["set_parameter"](Mock(data=data | target))
        for coord in (first, second):
            coord.client.find_device_by_name.assert_not_called()
            coord.client.set_device_config.assert_not_called()

        await handlers["set_parameter"](Mock(data=data | {"device_id": "b"}))
        first.client.set_device_config.assert_not_called()
        second.client.set_device_config.assert_called_once_with(
            "b", {"850": 2}, device_id="b", direct=True
        )

    asyncio.run(run())


def test_direct_action_defaults_to_off():
    data = {"device_name": "Camera", "parameter_name": "PET_FEED", "value": 1}
    assert services.SET_PARAMETER_SCHEMA(data)["direct"] is False
    assert services.SET_PARAMETER_SCHEMA(data | {"direct": "false"})["direct"] is False
