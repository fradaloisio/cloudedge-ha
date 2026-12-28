"""Pan/tilt moves: always stopped, one at a time, on the exact camera."""
import asyncio
import json
from unittest.mock import Mock, call, patch

import pytest

pytest.importorskip("homeassistant")

import voluptuous as vol
from homeassistant.exceptions import HomeAssistantError

from custom_components.cloudedge import button, services
from custom_components.cloudedge.const import DOMAIN, PTZ_DIRECTIONS
from custom_components.cloudedge.entity import ptz_codes

from conftest import load_empty_registries
from test_coordinator import make_coordinator
from test_services import make_hass, registered_handlers
from test_translations import ENGLISH

START_LEFT = call("sn-a", {"807": '{"ps":-80,"ts":0,"zs":0}'}, device_id="id-a", direct=True)
START_RIGHT = call("sn-a", {"807": '{"ps":80,"ts":0,"zs":0}'}, device_id="id-a", direct=True)
STOP = call("sn-a", {"808": "{}"}, auto_wake=False, device_id="id-a", direct=True)


def camera(suffix="a", name="Camera", type_id=1):
    return {
        "name": name, "device_id": f"id-{suffix}",
        "serial_number": f"sn-{suffix}", "type_id": type_id,
        "capabilities": {"ptz": 1},
    }


def ptz_coordinator(tmp_path):
    coordinator = make_coordinator(tmp_path)
    coordinator.data = {"sn-a": camera()}
    coordinator.client.set_device_config.return_value = True
    return coordinator


@pytest.fixture
def sleep():
    with patch("custom_components.cloudedge.time.sleep") as mock:
        yield mock


def test_directions_are_json_strings_moving_one_axis():
    speeds = {name: json.loads(value) for name, value in PTZ_DIRECTIONS.items()}
    assert set(speeds) == {"up", "down", "left", "right"}
    assert all(set(value) == {"ps", "ts", "zs"} for value in speeds.values())
    for one, other, axis in (("up", "down", "ts"), ("right", "left", "ps")):
        assert speeds[one][axis] == -speeds[other][axis] > 0
        assert [k for k, v in speeds[one].items() if v] == [axis]


def test_move_starts_waits_and_stops_without_reading_the_configuration(tmp_path, sleep):
    async def run():
        coordinator = ptz_coordinator(tmp_path)
        order = Mock()
        order.attach_mock(coordinator.client.set_device_config, "send")
        order.attach_mock(sleep, "sleep")
        await coordinator.async_move_ptz("sn-a", "left", 0.5)
        assert order.mock_calls == [
            getattr(call, "send")(*START_LEFT.args, **START_LEFT.kwargs),
            call.sleep(0.5),
            getattr(call, "send")(*STOP.args, **STOP.kwargs),
        ]
        coordinator.client.get_device_config.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("start", [TimeoutError("no reply"), False])
def test_stop_is_sent_even_when_the_start_fails(tmp_path, sleep, start):
    async def run():
        coordinator = ptz_coordinator(tmp_path)
        coordinator.client.set_device_config.side_effect = [start, True]
        with pytest.raises(HomeAssistantError, match="Failed to move"):
            await coordinator.async_move_ptz("sn-a", "left", 0.5)
        assert coordinator.client.set_device_config.call_args_list == [START_LEFT, STOP]
        sleep.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("stop", [TimeoutError("no reply"), False])
def test_a_failed_stop_is_repeated_then_reported(tmp_path, sleep, stop):
    async def run():
        coordinator = ptz_coordinator(tmp_path)
        send = coordinator.client.set_device_config
        send.side_effect = [True, stop, True]
        await coordinator.async_move_ptz("sn-a", "left", 0.5)
        assert send.call_args_list == [START_LEFT, STOP, STOP]

        send.reset_mock()
        send.side_effect = [True, stop, stop, stop]
        with pytest.raises(HomeAssistantError, match="Failed to move"):
            await coordinator.async_move_ptz("sn-a", "left", 0.5)
        assert send.call_args_list == [START_LEFT, STOP, STOP, STOP]
    asyncio.run(run())


def test_cancelling_the_caller_still_stops_the_camera(tmp_path):
    async def run():
        coordinator = ptz_coordinator(tmp_path)
        move = asyncio.create_task(coordinator.async_move_ptz("sn-a", "left", 0.3))
        while not coordinator.client.set_device_config.called:
            await asyncio.sleep(0.01)
        move.cancel()
        with pytest.raises(asyncio.CancelledError):
            await move
        await asyncio.sleep(0.6)
        assert coordinator.client.set_device_config.call_args_list == [START_LEFT, STOP]
    asyncio.run(run())


def test_the_next_move_waits_for_a_cancelled_one(tmp_path):
    async def run():
        coordinator = ptz_coordinator(tmp_path)
        first = asyncio.create_task(coordinator.async_move_ptz("sn-a", "left", 0.3))
        while not coordinator.client.set_device_config.called:
            await asyncio.sleep(0.01)
        waiting = asyncio.create_task(coordinator.async_move_ptz("sn-a", "up", 0.05))
        await asyncio.sleep(0.01)
        first.cancel()
        waiting.cancel()
        await coordinator.async_move_ptz("sn-a", "right", 0.05)
        # The move that was still waiting never starts.
        assert coordinator.client.set_device_config.call_args_list == [
            START_LEFT, STOP, START_RIGHT, STOP,
        ]
    asyncio.run(run())


def test_repeated_presses_do_not_overlap(tmp_path):
    async def run():
        coordinator = ptz_coordinator(tmp_path)
        await asyncio.gather(
            *(coordinator.async_move_ptz("sn-a", "left", 0.05) for _ in range(3))
        )
        assert coordinator.client.set_device_config.call_args_list == [START_LEFT, STOP] * 3
    asyncio.run(run())


def test_unknown_camera_is_rejected(tmp_path):
    async def run():
        coordinator = ptz_coordinator(tmp_path)
        with pytest.raises(HomeAssistantError, match="not available"):
            await coordinator.async_move_ptz("sn-z", "left", 0.5)
        coordinator.client.set_device_config.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("capabilities, codes", [
    ({"ptz": 1}, ("807", "808")),
    ({"ptz": 1, "ptz2": 1}, ("807", "808")),
    ({"ptz2": 1}, ("841", "842")),
    ({"ptz": 1, "ptz2": 1, "msc": '[{"v_id": 4, "ptz2": 1}]'}, ("841", "842")),
    ({"ptz": 0, "ptz2": "0"}, None),
    ({"ptz": "unknown"}, None),
    ({}, None),
    (None, None),
])
def test_motor_codes_follow_the_reported_capabilities(capabilities, codes):
    assert ptz_codes({"capabilities": capabilities}) == codes


@pytest.mark.parametrize("capabilities, start, stop", [
    ({"ptz2": 1}, "841", "842"),
    # The action can still try a camera that reports nothing.
    ({}, "807", "808"),
])
def test_a_move_uses_the_codes_of_the_camera(tmp_path, sleep, capabilities, start, stop):
    async def run():
        coordinator = ptz_coordinator(tmp_path)
        coordinator.data["sn-a"]["capabilities"] = capabilities
        await coordinator.async_move_ptz("sn-a", "left", 0.5)
        sent = [c.args[1] for c in coordinator.client.set_device_config.call_args_list]
        assert sent == [{start: PTZ_DIRECTIONS["left"]}, {stop: "{}"}]
    asyncio.run(run())


def test_buttons_are_for_cameras_with_a_motor_and_enabled_by_default(tmp_path, sleep):
    async def run():
        coordinator = ptz_coordinator(tmp_path)
        coordinator.data["sn-b"] = camera("b", "Chime", type_id=99)
        coordinator.data["sn-c"] = {**camera("c", "Fixed"), "capabilities": {"ptz": 0}}
        hass = coordinator.hass
        await load_empty_registries(hass)
        hass.data[DOMAIN] = {coordinator.config_entry.entry_id: coordinator}
        entities = []
        await button.async_setup_entry(hass, coordinator.config_entry, entities.extend)
        ptz = {e.unique_id: e for e in entities if "_ptz_" in e.unique_id}
        assert set(ptz) == {f"sn-a_ptz_{direction}" for direction in PTZ_DIRECTIONS}
        assert all(e.entity_registry_enabled_default for e in ptz.values())
        assert {e.unique_id for e in entities} - set(ptz) == {
            "sn-a_refresh_parameters", "sn-b_refresh_parameters", "sn-c_refresh_parameters",
            "sn-a_snapshot", "sn-c_snapshot",  # sn-b is not a camera
        }
        await ptz["sn-a_ptz_left"].async_press()
        assert coordinator.client.set_device_config.call_args_list == [START_LEFT, STOP]
        sleep.assert_called_once_with(0.15)
    asyncio.run(run())


def test_action_targets_one_exact_camera(tmp_path, sleep):
    async def run():
        coordinator = ptz_coordinator(tmp_path)
        coordinator.data["sn-b"] = camera("b")
        coordinator.data["sn-c"] = camera("c", "Chime", type_id=99)
        hass = make_hass(coordinator)
        ptz = (await registered_handlers(hass))["ptz"]
        send = coordinator.client.set_device_config

        for target, error in (
            ({"device_name": "Camera"}, "Ambiguous"),
            ({"device_name": "Other"}, "No exact match"),
            ({"device_name": "Chime"}, "not a camera"),
            ({}, "Specify"),
        ):
            data = services.PTZ_SCHEMA({**target, "direction": "left"})
            with pytest.raises(HomeAssistantError, match=error):
                await ptz(Mock(data=data))
        send.assert_not_called()

        data = services.PTZ_SCHEMA({"device_id": "id-a", "direction": "left", "duration": "2"})
        await ptz(Mock(data=data))
        assert send.call_args_list == [START_LEFT, STOP]
        sleep.assert_called_once_with(2.0)
    asyncio.run(run())


@pytest.mark.parametrize("data", [
    {}, {"direction": "forward"},
    {"direction": "up", "duration": 0}, {"direction": "up", "duration": 6},
])
def test_action_rejects_invalid_moves(data):
    with pytest.raises(vol.Invalid):
        services.PTZ_SCHEMA({"device_id": "id-a", **data})


def test_buttons_and_action_have_a_text_for_every_direction():
    for direction in PTZ_DIRECTIONS:
        assert f"entity.button.ptz_{direction}.name" in ENGLISH
        assert f"selector.ptz_direction.options.{direction}" in ENGLISH
