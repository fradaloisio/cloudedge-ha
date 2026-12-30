"""What a push message changes: Connection Status."""
import asyncio
import threading
from unittest.mock import Mock

import pytest

pytest.importorskip("homeassistant")

from test_coordinator import make_coordinator


@pytest.fixture
def camera(tmp_path, monkeypatch):
    """A sleeping camera, and the actions of the timers it started."""
    timers = []
    monkeypatch.setattr(
        "custom_components.cloudedge.async_call_later",
        lambda hass, delay, action: timers.append(action) or Mock(),
    )

    def build():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn": {"device_id": "id", "connection_status": "dormancy"}}
        coordinator.recordings = Mock(is_busy=Mock(return_value=False))
        coordinator.client.get_device_online_status.return_value = "dormancy"
        return coordinator, timers

    return build


def test_the_cloud_is_asked_once_the_camera_had_time_to_sleep(camera):
    async def run():
        coordinator, timers = camera()
        ask = coordinator.client.get_device_online_status

        coordinator._async_handle_push_event("id", "PIR", 1, True, "")
        assert coordinator.data["sn"]["connection_status"] == "online"
        assert coordinator._get_device_connection_status("sn") == "online"  # a poll

        coordinator.recordings.is_busy.return_value = True
        await timers[-1](None)  # the recording is still being downloaded
        assert coordinator.data["sn"]["connection_status"] == "online"
        ask.assert_not_called()

        coordinator.recordings.is_busy.return_value = False
        await timers[-1](None)
        assert coordinator.data["sn"]["connection_status"] == "dormancy"
        ask.assert_called_once_with("sn")
        assert len(timers) == 2  # no further request

        coordinator.set_runtime_connection_status("sn", "online")  # a live view
        await asyncio.sleep(0)
        assert len(timers) == 3

    asyncio.run(run())


def test_a_new_movement_wins_over_an_older_answer(camera):
    async def run():
        coordinator, timers = camera()
        loop = asyncio.get_running_loop()
        arrived = threading.Event()

        def push():
            coordinator._async_handle_push_event("id", "PIR", 1, True, "")
            arrived.set()

        def answer(_serial_number):
            arrived.clear()
            loop.call_soon_threadsafe(push)
            assert arrived.wait(timeout=5)
            return "dormancy"

        coordinator.client.get_device_online_status.side_effect = answer
        push()
        await timers[-1](None)
        assert coordinator.data["sn"]["connection_status"] == "online"

    asyncio.run(run())
