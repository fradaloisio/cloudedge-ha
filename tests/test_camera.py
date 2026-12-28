"""Camera entity: attributes, still images and teardown of its HA Stream."""
import asyncio
import time
from unittest.mock import AsyncMock, Mock, patch

import pytest

pytest.importorskip("homeassistant")

from custom_components.cloudedge.camera import CloudEdgeCamera

from test_coordinator import make_coordinator


def test_attributes_publish_the_configuration_by_parameter_name(tmp_path):
    # The configuration is keyed by numeric IoT code, but the filter compared
    # those keys with parameter names: no attribute was ever published.
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn": {"name": "Camera", "configuration": {
            "154": {"name": "BATTERY_PERCENT", "code": "154", "value": 75, "formatted": "75%"},
            "150": {"name": "MOTION_DET_ENABLE", "code": "150", "value": 1},
            "151": {"name": "MOTION_DET_SENSITIVITY", "code": "151", "value": 2},
        }}}
        camera = CloudEdgeCamera(coordinator, "sn", coordinator.data["sn"])

        attributes = camera.extra_state_attributes

        assert attributes["battery_percent"] == "75%"
        assert attributes["motion_det_enable"] == 1
        assert "motion_det_sensitivity" not in attributes
        assert not {"154", "150", "151"} & set(attributes)
        # Named only for the older cameras, so that their owners can tell.
        assert "stream_transport" not in attributes
        coordinator.data["sn"]["device_p2p"] = "ppcs"
        assert camera.extra_state_attributes["stream_transport"] == "ppcs"

    asyncio.run(run())


@pytest.mark.parametrize(
    ("stream_state", "streaming", "ha_viewer", "live_image", "expected"),
    [
        ("streaming", True, True, b"live frame", b"live frame"),
        # No keyframe converted yet: keep the alarm snapshot.
        ("streaming", True, True, None, b"alarm snapshot"),
        # Idle camera: never start a stream for a still image.
        ("idle", False, True, b"live frame", b"alarm snapshot"),
        # The bridge streams for another viewer (go2rtc's WebRTC view) while
        # HA's own Stream is idle: its worker is not running either.
        ("streaming", True, False, b"live frame", b"alarm snapshot"),
    ],
)
def test_still_image_comes_from_the_running_live_stream(
    tmp_path, stream_state, streaming, ha_viewer, live_image, expected
):
    # Stills ignored a running live session and kept serving the last alarm
    # snapshot or the product icon while the camera was streaming.
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn": {
            "name": "Camera",
            "last_alarm_image": b"alarm snapshot",
            "last_alarm_time": time.time(),
        }}
        coordinator.get_stream_diagnostics = Mock(return_value={"stream_state": stream_state})
        coordinator.is_device_streaming = Mock(return_value=streaming)
        camera = CloudEdgeCamera(coordinator, "sn", coordinator.data["sn"])
        camera.hass = coordinator.hass
        stream = Mock()
        stream.outputs.return_value = {"hls": Mock()} if ha_viewer else {}
        stream.async_get_image = AsyncMock(return_value=live_image)
        camera.stream = stream

        assert await camera.async_camera_image(width=640, height=360) == expected
        assert camera.content_type == "image/jpeg"
        if streaming and ha_viewer:
            stream.async_get_image.assert_awaited_once_with(width=640, height=360)
        else:
            # Stream.async_get_image() starts the worker: on every dashboard
            # refresh it would wake a sleeping battery camera, or open a second
            # consumer of the camera another viewer is watching.
            stream.async_get_image.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("state", ["starting", "waking", "connecting", "reconnecting"])
@pytest.mark.parametrize("snapshot", [None, b"alarm snapshot"])
def test_loading_indicator_ends_with_the_connection_attempt(tmp_path, state, snapshot):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn": {
            "name": "Camera", "last_alarm_image": snapshot, "last_alarm_time": time.time(),
        }}
        diagnostics = {"stream_state": state}
        coordinator.get_stream_diagnostics = Mock(return_value=diagnostics)
        camera = CloudEdgeCamera(coordinator, "sn", coordinator.data["sn"])

        assert (await camera.async_camera_image()).startswith(b"GIF")
        assert camera.content_type == "image/gif"
        diagnostics["stream_state"] = "idle"
        assert await camera.async_camera_image() == snapshot
        assert camera.content_type == "image/jpeg"

    asyncio.run(run())


def test_loading_indicator_failure_preserves_snapshot(tmp_path):
    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn": {
            "name": "Camera", "last_alarm_image": b"snapshot", "last_alarm_time": time.time(),
        }}
        coordinator.get_stream_diagnostics = Mock(return_value={"stream_state": "starting"})
        camera = CloudEdgeCamera(coordinator, "sn", coordinator.data["sn"])
        with patch("custom_components.cloudedge.camera._render_stream_loading_gif", side_effect=OSError):
            assert await camera.async_camera_image() == b"snapshot"
        assert camera.content_type == "image/jpeg"

    asyncio.run(run())


def test_removed_camera_stops_its_home_assistant_stream(tmp_path):
    # HA core does not stop an entity's Stream on removal: after a reload the
    # orphaned worker kept retrying the closed bridge port, logging errors.
    from homeassistant.components.camera import DynamicStreamSettings

    async def run():
        coordinator = make_coordinator(tmp_path)
        camera = CloudEdgeCamera(coordinator, "sn", {"name": "Camera"})
        camera.hass = coordinator.hass
        # HA hands every Stream of an entity its one cached settings object,
        # the same one the camera preferences ("Preload stream") report.
        preferences = DynamicStreamSettings(preload_stream=True)
        stream = Mock()
        stream.dynamic_stream_settings = preferences
        stream.stop = AsyncMock()
        camera.stream = stream

        await camera.async_will_remove_from_hass()
        await coordinator.hass.async_block_till_done(wait_background_tasks=True)

        assert camera.stream is None
        # Stream.stop() keeps a preloaded worker running.
        assert stream.dynamic_stream_settings.preload_stream is False
        stream.stop.assert_awaited_once()
        # Only the Stream's own copy is cleared: clearing HA's object in place
        # turned the user's "Preload stream" off until Home Assistant restarted.
        assert preferences.preload_stream is True

    asyncio.run(run())


def test_push_snapshot_waits_for_decryption_and_notifies_after_publication(tmp_path):
    from custom_components.cloudedge.image import CloudEdgeAlarmImage
    from test_coordinator import _jpeg

    async def run():
        coordinator = make_coordinator(tmp_path)
        info = {"name": "Doorbell", "type_id": 4, "device_id": "id"}
        coordinator.data = {"sn": info}
        camera = CloudEdgeCamera(coordinator, "sn", info)
        image = CloudEdgeAlarmImage(coordinator, "sn", info)
        assert image.image_last_updated is None
        assert await image.async_image() is None
        received = []
        gate = asyncio.Event()
        jpeg = _jpeg()

        async def delayed(job):
            await gate.wait()
            return job()

        def event(name, data):
            received.append((name, data, image.image_last_updated))

        url = "https://images.example/signed.jpg"
        with (
            patch.object(coordinator.hass, "async_add_executor_job", delayed),
            patch.object(type(coordinator.hass.bus), "async_fire", side_effect=event),
            patch("cloudedge.image_decrypt.decrypt_jpgx3_from_url", return_value=jpeg),
        ):
            coordinator._async_handle_push_event("id", "motion", 1, True, url)
            snapshot = asyncio.create_task(camera.async_camera_image())
            await asyncio.sleep(0)
            assert not snapshot.done()
            assert [e[0] for e in received] == ["cloudedge_event"]
            gate.set()
            assert await snapshot == jpeg
            assert await image.async_image() == jpeg
            assert received[1][0] == "cloudedge_alarm_image_ready"
            assert received[1][1]["serial_number"] == "sn"
            assert "alarm_image_url" not in received[1][1]
            assert received[1][2] == image.image_last_updated is not None
            coordinator.data["sn"]["last_alarm_time"] -= 3601
            assert await camera.async_camera_image() is None
            assert await image.async_image() == jpeg
    asyncio.run(run())


def test_corrupt_alarm_cannot_replace_the_last_photo_or_fire_ready(tmp_path):
    from test_coordinator import _jpeg

    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn": {"name": "Camera", "device_id": "id"}}
        jpeg = _jpeg()
        url = "https://images.example/1.jpg"
        with (
            patch.object(type(coordinator.hass.bus), "async_fire") as fire,
            patch("cloudedge.image_decrypt.decrypt_jpgx3_from_url",
                  side_effect=[b"<html>", jpeg, jpeg[:40]]),
        ):
            coordinator._async_handle_push_event("id", "visitor", 2, False, url + "," + url)
            await coordinator.async_wait_for_alarm_image("sn")
            assert coordinator.data["sn"]["last_alarm_image"] == jpeg
            timestamp = coordinator.data["sn"]["last_alarm_time"]
            coordinator._async_handle_push_event("id", "visitor", 2, False, url)
            await coordinator.async_wait_for_alarm_image("sn")
            assert coordinator.data["sn"]["last_alarm_time"] == timestamp
            assert [c.args[0] for c in fire.call_args_list] == [
                "cloudedge_event", "cloudedge_alarm_image_ready", "cloudedge_event"
            ]
    asyncio.run(run())


def test_intercom_uses_licence_confirmed_by_snapshot_name(tmp_path):
    import hashlib
    from test_coordinator import _jpeg

    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn": {"name": "Doorbell", "device_id": "id"}}
        digest = hashlib.md5(b"photo-id|8|meari.key").hexdigest()
        url = f"https://images.example/{digest}.jpgx3"
        with patch("cloudedge.image_decrypt.decrypt_jpgx3_from_url", return_value=_jpeg()) as fetch:
            coordinator._async_handle_push_event("id", "visitor", 2, False, url, "photo-id")
            await coordinator.async_wait_for_alarm_image("sn")
            fetch.assert_called_once_with(url, "photo-id")
    asyncio.run(run())


@pytest.mark.parametrize("new_valid", [True, False])
def test_newest_valid_alarm_wins_even_when_downloads_finish_out_of_order(tmp_path, new_valid):
    from test_coordinator import _jpeg

    async def run():
        coordinator = make_coordinator(tmp_path)
        coordinator.data = {"sn": {"name": "Doorbell", "device_id": "id"}}
        old_started = asyncio.Event()
        finish_old = asyncio.Event()
        older = _jpeg()
        newer = older + b"second"

        async def download(job):
            if not old_started.is_set():
                old_started.set()
                await finish_old.wait()
                return older
            return newer if new_valid else None

        with (
            patch.object(coordinator.hass, "async_add_executor_job", download),
            patch.object(type(coordinator.hass.bus), "async_fire") as fire,
        ):
            coordinator._async_handle_push_event("id", "motion", 1, True, "https://example.test/a")
            await asyncio.wait_for(old_started.wait(), 1)
            coordinator._async_handle_push_event("id", "visitor", 2, False, "https://example.test/b")
            old, new = coordinator._alarm_tasks["sn"].values()
            await new
            assert not old.done()
            if new_valid:
                await asyncio.wait_for(coordinator.async_wait_for_alarm_image("sn"), 1)
            finish_old.set()
            await old
            assert [c.args[1]["event_type"] for c in fire.call_args_list
                    if c.args[0] == "cloudedge_alarm_image_ready"] == [
                        "visitor" if new_valid else "motion"
                    ]
            assert coordinator.data["sn"]["last_alarm_image"] == (newer if new_valid else older)
            assert not coordinator._alarm_tasks
    asyncio.run(run())


def test_encrypted_photo_is_readable_via_home_assistant(tmp_path):
    from cloudedge.image_decrypt import decrypt_jpgx3
    from homeassistant.components.image import async_get_image
    from homeassistant.components.image.const import DATA_COMPONENT
    from custom_components.cloudedge.image import CloudEdgeAlarmImage
    from test_coordinator import _jpeg

    async def run():
        coordinator = make_coordinator(tmp_path)
        info = {"name": "Doorbell", "type_id": 4, "device_id": "id"}
        coordinator.data = {"sn": info}
        entity = CloudEdgeAlarmImage(coordinator, "sn", info)
        jpeg = _jpeg()
        with patch("requests.get") as get:
            get.return_value.content = decrypt_jpgx3(jpeg, "sn")
            coordinator._async_handle_push_event(
                "id", "visitor", 2, False, "https://images.example/photo.jpgx3"
            )
            await coordinator.async_wait_for_alarm_image("sn")
            component = Mock()
            component.get_entity.return_value = entity
            coordinator.hass.data[DATA_COMPONENT] = component
            image = await async_get_image(coordinator.hass, "image.doorbell_last_alarm", 1)
            assert image.content_type == "image/jpeg"
            assert image.content == jpeg
            get.assert_called_once()
    asyncio.run(run())


@pytest.mark.parametrize("header", ["", "application/octet-stream", "image/png"])
@pytest.mark.parametrize("valid", [True, False])
def test_icon_uses_image_bytes_and_caches_failures(tmp_path, header, valid):
    from test_coordinator import _jpeg

    async def run():
        coordinator = make_coordinator(tmp_path)
        info = {"name": "Doorbell", "device_icon_url": "https://example.test/icon"}
        coordinator.data = {"sn": info}
        camera = CloudEdgeCamera(coordinator, "sn", info)
        camera.hass = coordinator.hass
        image = _jpeg()
        response = Mock(headers={"Content-Type": header})
        response.read = AsyncMock(return_value=image if valid else b"<html>not an image")
        with patch("custom_components.cloudedge.camera.async_get_clientsession") as session:
            session.return_value.get.return_value.__aenter__.return_value = response
            for _ in range(2):
                assert await camera.async_camera_image() == (image if valid else None)
            assert camera.content_type == "image/jpeg"
            session.return_value.get.assert_called_once()
    asyncio.run(run())
