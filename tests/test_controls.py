"""Settings and light of a camera: what it offers, its state and the commands."""
import asyncio
from unittest.mock import AsyncMock, call

import pytest

pytest.importorskip("homeassistant")

from custom_components.cloudedge import light, number, select
from custom_components.cloudedge.const import DOMAIN
from test_coordinator import make_coordinator


async def add_entities(coordinator, *platforms):
    entry = coordinator.config_entry
    coordinator.hass.data[DOMAIN] = {entry.entry_id: coordinator}
    coordinator.async_set_device_parameter = AsyncMock()
    entities = []
    for platform in platforms:
        await platform.async_setup_entry(coordinator.hass, entry, entities.extend)
    return {entity.unique_id.removeprefix("cloudedge_sn_"): entity for entity in entities}


@pytest.mark.parametrize("capabilities,code,options", [
    ({"dnm": 1}, "113", ["auto", "day", "night"]),
    ({"dnm": 2}, "209", ["smart", "full_color", "black_white"]),
    ({"dnm": 1, "dnm2": 4}, "209", ["smart", "full_color", "black_white", "color_no_light"]),
    ({"dnm2": 16 | 8}, "209", ["full_color", "color_no_light", "schedule"]),
])
def test_night_vision_offers_what_the_camera_can_do(capabilities, code, options):
    chosen_code, chosen = select.night_vision({"capabilities": capabilities})
    assert (chosen_code, list(chosen)) == (code, options)


@pytest.mark.parametrize("capabilities,options", [
    ({"pir": 1}, ["low", "medium", "high"]),
    ({"pir": 5}, ["low", "high"]),
    ({"pir": 2}, None),
    ({"pir": 1, "plv": 3}, None),  # a scale instead of names
    ({}, None),
])
def test_named_sensitivity_levels(capabilities, options):
    chosen = select.sensitivity({"capabilities": capabilities})
    assert (list(chosen[1]) if chosen else None) == options


def test_settings_show_and_change_the_values_of_the_camera(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        configuration = {"209": {"value": 2}, "151": {"value": "5"}, "152": {"value": 70}}
        coordinator.data = {
            "sn": {"capabilities": {"dnm": 2, "plv": 10}, "configuration": configuration},
        }
        controls = await add_entities(coordinator, select, number)
        night, level, volume = (
            controls[key] for key in ("night_vision", "motion_sensitivity", "speaker_volume")
        )
        assert night.current_option == "black_white"
        assert (level.native_value, level.native_max_value, volume.native_value) == (5, 10, 70)

        await night.async_select_option("full_color")
        await level.async_set_native_value(7.0)
        await volume.async_set_native_value(30.0)
        assert coordinator.async_set_device_parameter.call_args_list == [
            call("sn", "209", 1), call("sn", "151", 7), call("sn", "152", 30),
        ]

        del configuration["209"]
        assert volume.available and not night.available

    asyncio.run(run())


def test_rgb_light(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        configuration = {
            "198": {"value": "[0,64,128]"}, "200": {"value": 2}, "1014": {"value": 1},
        }
        coordinator.data = {
            "sn": {"configuration": configuration},
            "dark": {"configuration": {"152": {"value": 70}}},
        }
        lights = await add_entities(coordinator, light)
        assert list(lights) == ["rgb_light"]
        lamp = lights["rgb_light"]
        assert (lamp.is_on, lamp.brightness, lamp.rgb_color, lamp.effect) == (
            True, 128, (0, 128, 255), "breathing",
        )

        await lamp.async_turn_on(brightness=64)
        await lamp.async_turn_on(rgb_color=(255, 0, 0), effect="off")
        await lamp.async_turn_off()
        assert coordinator.async_set_device_parameter.call_args_list == [
            call("sn", "198", "[0,32,64]"), call("sn", "197", 1),
            call("sn", "198", "[128,0,0]"), call("sn", "200", 0), call("sn", "197", 1),
            call("sn", "197", 0),
        ]

        configuration["197"] = {"value": 0}  # the switch itself, once reported
        assert lamp.is_on is False

    asyncio.run(run())
