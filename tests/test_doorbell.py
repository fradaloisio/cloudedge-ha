"""A pressed doorbell button becomes an event of Home Assistant."""
import asyncio

import pytest

pytest.importorskip("homeassistant")

from homeassistant.core import callback

from custom_components.cloudedge import event
from custom_components.cloudedge.const import DOMAIN
from conftest import load_empty_registries
from test_coordinator import make_coordinator


def test_each_press_is_reported_once(tmp_path, monkeypatch):
    async def run():
        coordinator = make_coordinator(tmp_path)
        hass = coordinator.hass
        await load_empty_registries(hass)
        hass.data[DOMAIN] = {coordinator.config_entry.entry_id: coordinator}
        coordinator.data = {
            "bell": {"name": "Gate", "device_id": "id-1", "type_id": 4},
            # A doorbell that the cloud does not mark as one.
            "sn": {"name": "Door", "device_id": "id-2", "type_id": 5},
        }
        now = [1000.0]
        monkeypatch.setattr("custom_components.cloudedge.time.time", lambda: now[0])
        fired, entities, rings = [], [], []
        hass.bus.async_listen("cloudedge_event", callback(lambda e: fired.append(e.data)))

        def push(name, message_id):
            coordinator._async_handle_push_event(
                "id-2", name, 1, name == "PIR", "", None, message_id
            )

        await event.async_setup_entry(hass, coordinator.config_entry, entities.extend)
        push("PIR", "189")
        assert [entity.unique_id for entity in entities] == ["cloudedge_bell_doorbell"]

        push("Doorbell", "111")
        assert (fired[-1]["event_type"], fired[-1]["message_id"]) == ("Doorbell", "111")
        doorbell = entities[1]
        doorbell.async_write_ha_state = lambda: rings.append(now[0])
        await doorbell.async_added_to_hass()
        assert doorbell.state is not None  # the press that revealed it

        for now[0] in (1001.1, 1060.0):  # the same press again, then another one
            push("Doorbell", "111")
        push("PIR", "189")
        assert rings == [1060.0]
        coordinator.last_update_success = False
        assert doorbell.available

    asyncio.run(run())
