"""Pictures taken on request: the camera's preview without a live view."""
import asyncio
import io
import itertools
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest

pytest.importorskip("homeassistant")

from homeassistant.exceptions import HomeAssistantError
from PIL import Image

from custom_components.cloudedge.button import CloudEdgeRefreshButton, CloudEdgeSnapshotButton
from custom_components.cloudedge.camera import CloudEdgeCamera
from custom_components.cloudedge.stream_bridge import CloudEdgeStreamBridge

from test_coordinator import make_coordinator
from test_stream_muxer import ScriptedCamera, video_units  # noqa: F401
from test_stream_options import wait_until
from test_stream_source_access import connect, stream_request

HD, SD = 0, 1  # the stream ids of the scripted camera


class FilmingCamera(ScriptedCamera):
    """Films in a loop until the bridge ends each session."""

    def __init__(self, units, monkeypatch, silent=()):
        super().__init__(self.film)
        self.units, self.silent = units, silent
        self.video_ids: list[int] = []
        self.bridge = CloudEdgeStreamBridge(self.coordinator(), "camera")
        monkeypatch.setattr(self.bridge, "_kick_prewake", lambda: None)
        monkeypatch.setattr(self.bridge, "_wait_for_prewake", lambda: True)

    def create_streamer(self, *args, video_id, **kwargs):
        self.stopped = threading.Event()  # sessions run one at a time
        self.video_ids.append(video_id)
        return super().create_streamer(*args, video_id=video_id, **kwargs)

    def film(self, on_video):
        for unit in itertools.cycle(() if self.video_ids[-1] in self.silent else self.units):
            on_video(unit)
            if self.stopped.wait(0.05):
                return

    def watch(self):
        source = self.bridge.ensure_started()
        return connect(source, stream_request(source))


def test_a_snapshot_is_small_and_brief_unless_someone_watches(
    video_units, monkeypatch  # noqa: F811
):
    camera = FilmingCamera(video_units[1], monkeypatch)

    def take_snapshot():
        with Image.open(io.BytesIO(camera.bridge.take_snapshot())) as picture:
            assert (picture.format, picture.size) == ("JPEG", (64, 64))

    try:
        camera.bridge.ensure_started()  # Home Assistant may ask without watching
        take_snapshot()
        assert camera.video_ids == [SD]
        assert camera.stopped.wait(5), "the camera stayed awake after the picture"

        with camera.watch():
            wait_until(lambda: camera.video_ids == [SD, HD], "the live view never opened")
            take_snapshot()
            assert not camera.stopped.wait(1.5), "the snapshot ended the live view"
            assert camera.video_ids == [SD, HD]
    finally:
        camera.bridge.stop("manager_stop")


@pytest.mark.parametrize("video_units", ["h264"], indirect=True)
def test_a_live_view_opened_during_a_snapshot_has_its_own_resolution(
    video_units, monkeypatch  # noqa: F811
):
    camera = FilmingCamera(video_units[1], monkeypatch, silent=[SD])
    with ThreadPoolExecutor() as pool:
        picture = pool.submit(camera.bridge.take_snapshot)
        try:
            wait_until(lambda: camera.video_ids, "the snapshot did not wake the camera")
            with camera.watch():
                assert picture.result(5), "the snapshot was lost"
            assert camera.video_ids == [SD, HD]
        finally:
            camera.bridge.stop("manager_stop")


def test_the_button_updates_preview_and_parameters_or_names_the_silent_camera(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.client.OPENAPI_BASE_URL = "https://openapi.example.invalid"
        coordinator.client.get_device_config.return_value = {"iot": {"154": 80}}
        coordinator.data = {"sn": {"name": "Camera"}}
        take = coordinator._stream_manager.get_bridge("sn").take_snapshot = Mock(return_value=b"new")
        camera = CloudEdgeCamera(coordinator, "sn", coordinator.data["sn"])
        button = CloudEdgeSnapshotButton(coordinator, "sn", coordinator.data["sn"], "snapshot")
        refresh = CloudEdgeRefreshButton(coordinator, "sn", coordinator.data["sn"])
        assert "last_refresh" not in refresh.extra_state_attributes

        await button.async_press()
        assert await camera.async_camera_image() == b"new"
        assert coordinator.data["sn"]["configuration"]["154"]["value"] == 80
        assert "last_refresh" in refresh.extra_state_attributes

        take.return_value = None
        with pytest.raises(HomeAssistantError) as error:
            await button.async_press()
        assert error.value.translation_placeholders == {"camera": "Camera"}
        assert await camera.async_camera_image() == b"new"

    asyncio.run(run())


@pytest.mark.parametrize(
    ("snapshot_age", "alarm_age", "expected"),
    [
        (10, 20, b"snapshot"),
        (20, 10, b"alarm"),
        (9000, 8000, b"snapshot"),  # an alarm photo is only shown for an hour
    ],
)
def test_the_preview_is_the_latest_picture(tmp_path, snapshot_age, alarm_age, expected):
    async def run():
        coordinator = make_coordinator(tmp_path)
        now = time.time()
        coordinator.data = {"sn": {
            "name": "Camera", "last_alarm_image": b"alarm", "last_alarm_time": now - alarm_age,
        }}
        coordinator.snapshots["sn"] = now - snapshot_age, b"snapshot"
        camera = CloudEdgeCamera(coordinator, "sn", coordinator.data["sn"])
        assert await camera.async_camera_image() == expected

    asyncio.run(run())
