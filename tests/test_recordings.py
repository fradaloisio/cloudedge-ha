"""Saving SD card recordings: the push flow, live view priority, storage."""
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

pytest.importorskip("homeassistant")

from cloudedge.p2p.p2p_streamer import (
    STREAM_ID_PLAYBACK,
    STREAM_TYPE_IFRAME,
    STREAM_TYPE_PFRAME,
    StreamFrame,
)
from cloudedge.p2p.sd_card import Recording, SdCardError

from custom_components.cloudedge import recordings
from custom_components.cloudedge.recording_clip import ClipWriter
from custom_components.cloudedge.recordings import (
    EVENT_RECORDING_SAVED,
    RecordingManager,
    RecordingOptions,
)

SERIAL = "sn-garden"
DEVICE = {
    "name": "Garden",
    "serial_number": SERIAL,
    "device_id": "id",
    "type_id": 1,
    "host_key": "HOSTKEY-FAKE",
}
PASSWORD = "VIDEOPWD-FAKE"
IDR = (
    b"\x00\x00\x00\x01\x67\x42\x00\x1f"
    b"\x00\x00\x00\x01\x68\xce\x3c\x80"
    b"\x00\x00\x00\x01\x65\x88\x84"
)
P_SLICE = b"\x00\x00\x00\x01\x41\x9a\x02"


@pytest.fixture(autouse=True)
def fast_timing(monkeypatch):
    monkeypatch.setattr(recordings, "POLL_INTERVAL", 0.05)
    monkeypatch.setattr(recordings, "EVENT_WINDOW", 1.0)
    monkeypatch.setattr(recordings, "LIVE_LOGIN_WAIT", 1.0)
    monkeypatch.setattr(recordings, "LOGIN_TIMEOUT", 1.0)
    monkeypatch.setattr(recordings, "CLIP_MARGIN", 1.0)
    monkeypatch.setattr(recordings, "QUIET_AFTER_END", 0.1)


class Camera:
    """The SD card as SdCard sees it, shared by every session."""

    def __init__(self):
        self.lock = threading.Lock()
        self.listed: list[Recording] = []
        self.played: list[datetime] = []
        self.seeks: list[datetime] = []
        self.stops = 0
        self.passwords: list[str | None] = []
        self.on_list = None  # called as a listing starts

    def record(self, start, seconds=1):
        with self.lock:
            self.listed.append(Recording(start, start + timedelta(seconds=seconds)))

    def sd_card(self, streamer, host_key):
        camera = self
        assert host_key == DEVICE["host_key"]

        class FakeSdCard:
            def recordings(self, day):
                if camera.on_list is not None:
                    camera.on_list()
                if not streamer.alive:
                    raise SdCardError("no P2P session")
                with camera.lock:
                    return [rec for rec in camera.listed if rec.start.date() == day]

            def start_playback(self, start):
                if not streamer.alive:
                    raise SdCardError("no P2P session")
                camera.played.append(start)
                streamer.paused = True
                if not streamer.wedged:  # acknowledged, but no frames follow
                    self._play(start)

            def seek(self, start):
                if not streamer.alive or streamer.wedged:
                    raise SdCardError("camera did not answer")
                camera.seeks.append(start)
                self._play(start)

            def stop_playback(self):
                camera.stops += 1
                # Stopped at the end of the card's newest recording, the
                # camera plays nothing more in this session (seen on hardware).
                streamer.wedged = streamer.wedged or streamer.at_card_end

            def _play(self, start):
                with camera.lock:
                    streamer.at_card_end = start == max(rec.start for rec in camera.listed)
                streamer.play(start, last=streamer.at_card_end)

        return FakeSdCard()


class Streamer:
    """A P2P session: plays a recording as frames with camera timestamps."""

    def __init__(self, on_frame=None, on_login=None, video_password=None):
        self.on_frame = on_frame
        self.on_login = on_login
        self.video_password = video_password
        self.alive = True
        self.paused = False
        self.resumed = 0
        self.at_card_end = False
        self.wedged = False
        self.frames_per_clip = 11  # 0..1000 ms: one past the end
        self._stop = threading.Event()

    def run_session(self):
        self.on_login()
        self._stop.wait(10)
        self.alive = False

    def request_stop(self):
        self.alive = False
        self._stop.set()

    def resume_live(self):
        if not self.alive:
            raise ConnectionError("no P2P session is open")  # as pycloudedge
        self.paused = False
        self.resumed += 1

    def pause_live(self):
        self.paused = True

    def play(self, start, last=False):
        # The card's newest recording: no frame of a next one follows.
        count = min(self.frames_per_clip, 10) if last else self.frames_per_clip

        def send():
            for index in range(count):
                if not self.alive:
                    return
                data = IDR if index == 0 else P_SLICE
                kind = STREAM_TYPE_IFRAME if index == 0 else STREAM_TYPE_PFRAME
                self.on_frame(StreamFrame(kind, data, 5000 + index * 100, STREAM_ID_PLAYBACK))
                time.sleep(0.005)

        threading.Thread(target=send, daemon=True).start()


class Setup:
    def __init__(self, tmp_path, **options):
        self.camera = Camera()
        self.sessions: list[Streamer] = []
        self.live: Streamer | None = None
        self.live_starting = False
        self.events: list[dict] = []
        client = SimpleNamespace(create_streamer=self.create_streamer)
        self.coordinator = SimpleNamespace(
            client=client,
            data={SERIAL: dict(DEVICE)},
            config_entry=SimpleNamespace(entry_id="entry"),
            is_device_streaming=lambda serial: self.live_starting or self.live is not None,
            recording_live_streamer=self.live_streamer,
            recording_lends=lambda serial, streamer: (
                streamer is self.live and streamer.alive
            ),
            recording_end_loan=self.end_loan,
            video_password=lambda serial: PASSWORD,
        )
        hass = Mock()
        hass.config.media_dirs = {"local": str(tmp_path)}
        hass.bus.fire = lambda event, data: self.events.append((event, data))
        self.options = RecordingOptions(
            enabled=True,
            path=str(tmp_path / "cloudedge"),
            **options,
        )
        self.manager = RecordingManager(hass, self.coordinator, self.options)

    def create_streamer(self, device, on_login, on_frame, video_password):
        assert device == DEVICE and device is not self.coordinator.data[SERIAL]
        streamer = Streamer(on_frame, on_login, video_password)
        self.sessions.append(streamer)
        return streamer

    def live_streamer(self, serial, on_frame):
        if self.live is not None and self.live.alive:
            self.live.on_frame = on_frame
            return self.live
        return None

    def end_loan(self, serial, on_frame):
        # The real bridge only detaches the exact callback it received.
        if self.live is not None and self.live.on_frame is on_frame:
            self.live.on_frame = None

    def push(self):
        self.manager.async_on_push(SERIAL)

    def wait_idle(self, timeout=5):
        deadline = time.monotonic() + timeout
        while self.manager._jobs and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not self.manager._jobs, "the job did not finish"

    def saved(self):
        return [data for event, data in self.events if event == EVENT_RECORDING_SAVED]


@pytest.fixture
def stand_in_clips():
    """Write stand-in files instead of muxing."""

    def write(writer, target, thumbnail):
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(b"%d frames" % writer.frames)
        with open(thumbnail, "wb") as handle:
            handle.write(b"jpg")

    with patch.object(ClipWriter, "write", write):
        yield


@pytest.fixture
def repairs():
    """The issue registry, as the job threads call it."""
    with patch.object(recordings.ir, "create_issue") as create, \
         patch.object(recordings.ir, "delete_issue") as delete:
        yield SimpleNamespace(create=create, delete=delete)


@pytest.fixture
def setup(tmp_path, stand_in_clips, repairs, caplog):
    created = []

    def make(**options):
        created.append(Setup(tmp_path, **options))
        with_camera = patch.object(recordings, "SdCard", created[-1].camera.sd_card)
        with_camera.start()
        created[-1].stop_patch = with_camera.stop
        return created[-1]

    yield make
    # No job may die on an exception, whatever the test did to it.
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
    for item in created:
        item.manager.stop_event.set()
        for streamer in item.sessions:
            streamer.request_stop()
        item.stop_patch()


def now():
    return recordings.dt_util.now().replace(tzinfo=None, microsecond=0)


def test_a_push_saves_the_recording_once_the_camera_lists_it(setup):
    test = setup()
    test.camera.record(now() - timedelta(minutes=10))  # before the event

    test.push()
    time.sleep(0.2)  # polling: the recording is not finished yet
    assert not test.saved()
    test.camera.record(now())

    test.wait_idle()
    (saved,) = test.saved()
    assert os.path.exists(saved["path"]) and os.path.exists(saved["thumbnail_path"])
    assert saved["media_content_id"].startswith("media-source://media_source/local/")
    # 10 frames of 100 ms: the frame at 1000 ms already belongs to the next one.
    assert open(saved["path"], "rb").read() == b"10 frames"
    # Only the event's recording: backfilling the older one is off.
    assert test.camera.played == [datetime.fromisoformat(saved["start"]).replace(tzinfo=None)]
    # One session, with the password, closed at the end.
    (session,) = test.sessions
    assert session.video_password == PASSWORD and not session.alive
    # No secret in the event.
    assert DEVICE["host_key"] not in json.dumps(saved) and PASSWORD not in json.dumps(saved)


def test_pushes_during_the_job_are_handled_in_the_same_session(setup):
    test = setup()
    test.push()
    time.sleep(0.2)  # polling: nothing listed yet
    test.push()  # e.g. the person push after the motion push
    test.camera.record(now())

    started = time.monotonic()
    test.wait_idle()

    assert len(test.saved()) == 1
    assert len(test.sessions) == 1
    # One recording closes both pushes: nobody waits out the window.
    assert time.monotonic() - started < recordings.EVENT_WINDOW


def test_after_the_cards_newest_recording_the_next_one_is_reached_by_seeking(setup):
    test = setup()
    older, newest = now() - timedelta(minutes=5), now() - timedelta(minutes=1)
    test.camera.record(older)
    test.camera.record(newest)

    assert test.manager.sync() == 1
    test.wait_idle()

    saved = [datetime.fromisoformat(event["start"]).replace(tzinfo=None) for event in test.saved()]
    assert saved == [newest, older]
    (session,) = test.sessions
    # Never stopped at the card's end: the next recording is sought, and
    # closing the session ends the playback.
    assert test.camera.played == [newest] and test.camera.seeks == [older]
    assert test.camera.stops == 1 and not session.alive


def test_a_push_while_a_job_closes_waits_for_its_session(setup):
    test = setup()
    test.camera.record(now())
    test.push()
    (first,) = test.manager._jobs.values()
    closing = threading.Event()
    original = first.release_own_session

    def slow_release(timeout=recordings.SESSION_CLOSE_TIMEOUT):
        # The first job's session takes a moment to close; meanwhile a push.
        with first._lock:
            finishing = first._finished
        if finishing and not closing.is_set():
            closing.set()
            test.push()
            time.sleep(0.2)
            assert len(test.sessions) == 1, "a second session while the first closes"
        original(timeout)

    first.release_own_session = slow_release
    test.wait_idle()

    assert closing.is_set()
    assert all(not session.alive for session in test.sessions)


def test_without_a_listed_recording_the_job_gives_up_after_the_window(setup):
    test = setup()
    started = time.monotonic()

    test.push()
    test.wait_idle()

    assert 1.0 <= time.monotonic() - started < 3
    assert not test.saved()
    assert not test.sessions[0].alive


def test_backfill_saves_the_other_recordings_of_the_day_too(setup):
    test = setup(backfill=True)
    test.camera.record(now() - timedelta(minutes=10))
    test.camera.record(now())

    test.push()
    test.wait_idle()

    assert len(test.saved()) == 2


def test_running_live_view_lends_its_session_and_gets_its_picture_back(setup):
    test = setup()
    test.live = Streamer()
    test.camera.record(now())

    test.push()
    test.wait_idle()

    assert len(test.saved()) == 1
    assert test.sessions == []  # never a second session
    assert test.live.resumed == 1 and not test.live.paused
    assert test.live.on_frame is None


@pytest.mark.parametrize("case", ["empty", "error", "postponed"])
def test_live_callback_released_between_recording_polls(setup, case):
    test = setup()
    test.live = Streamer()
    if case == "postponed":
        test.camera.record(now(), seconds=60)
    elif case == "error":
        test.camera.on_list = Mock(side_effect=SdCardError("listing failed"))
    job = recordings.CameraJob(test.manager, SERIAL, events=[now()])

    assert job._step(job._pending_events())  # another poll is due
    assert test.live.on_frame is None
    assert test.live.alive and not test.live.paused


def test_live_view_starting_ends_the_recording_session_and_takes_over(setup):
    test = setup()
    test.push()
    deadline = time.monotonic() + 2
    while not test.sessions and time.monotonic() < deadline:
        time.sleep(0.01)
    (own,) = test.sessions

    # The stream worker, before it opens live view.
    test.live_starting = True
    test.manager.release_session(SERIAL)
    assert not own.alive
    test.live = Streamer()
    test.camera.record(now())

    test.wait_idle()

    assert len(test.saved()) == 1
    assert len(test.sessions) == 1  # the job did not open another one
    assert test.live.resumed == 1


def test_a_playback_cut_by_the_session_ending_is_not_saved_but_retried(setup):
    test = setup()
    test.live = live = Streamer()
    live.frames_per_clip = 4
    original = live.play

    def play_and_end(start, **kwargs):
        original(start, **kwargs)
        time.sleep(0.1)
        # The viewer left: live view ends in the middle of the clip.
        live.request_stop()
        test.live = None

    live.play = play_and_end
    test.camera.record(now())

    test.push()
    test.wait_idle()

    # Saved once, whole, from the job's own session.
    (saved,) = test.saved()
    assert open(saved["path"], "rb").read() == b"10 frames"
    assert len(test.camera.played) == 2 and len(test.sessions) == 1


def test_low_disk_space_pauses_downloads_with_a_repair_issue(setup, repairs):
    test = setup(min_free_mb=1)
    test.camera.record(now())

    with patch.object(recordings, "free_bytes", return_value=0):
        started = time.monotonic()
        test.push()
        test.wait_idle()
        # The event is dropped at once: no polling until the window ends.
        assert time.monotonic() - started < recordings.EVENT_WINDOW
    assert not test.saved()
    repairs.create.assert_called_once()
    assert repairs.create.call_args.args[2] == "recordings_low_disk_space_entry"
    assert repairs.create.call_args.kwargs["data"] == {"entry_id": "entry"}

    repairs.delete.reset_mock()
    test.push()
    test.wait_idle()
    assert len(test.saved()) == 1
    repairs.delete.assert_called_once_with(
        test.manager.hass, "cloudedge", "recordings_low_disk_space_entry"
    )


def test_a_saved_recording_is_not_downloaded_again(setup):
    test = setup()
    test.camera.record(now())
    test.push()
    test.wait_idle()

    test.push()
    test.wait_idle()

    assert len(test.saved()) == 1
    assert len(test.camera.played) == 1


def test_sync_fetches_the_days_missing_recordings_on_demand(setup):
    test = setup()
    test.camera.record(now() - timedelta(days=1))
    test.camera.record(now() - timedelta(hours=1))

    assert test.manager.sync([SERIAL], days=2) == 1
    test.wait_idle()

    assert len(test.saved()) == 2


def test_pushes_are_ignored_while_saving_recordings_is_off(setup):
    test = setup()
    test.manager.options = RecordingOptions(enabled=False)

    test.push()

    assert not test.manager._jobs and not test.sessions


def test_an_older_camera_is_not_woken_for_recordings_it_cannot_play(setup):
    test = setup()
    test.coordinator.data[SERIAL]["device_p2p"] = "ppcs"

    test.push()

    assert test.manager.sync() == test.manager.sync([SERIAL]) == 0
    assert not test.manager._jobs and not test.sessions


def test_a_job_that_keeps_failing_rests_the_camera(setup, caplog):
    test = setup()
    test.coordinator.client.create_streamer = Mock(side_effect=OSError("no route"))

    test.push()
    test.wait_idle()
    test.push()  # during the rest: ignored

    assert not test.manager._jobs
    assert test.coordinator.client.create_streamer.call_count == recordings.MAX_FAILURES_IN_A_ROW
    assert "failed 3 times in a row" in caplog.text
    assert PASSWORD not in caplog.text and DEVICE["host_key"] not in caplog.text


def test_endless_pushes_end_the_job_after_its_time_limit_and_rest_it(setup, monkeypatch):
    monkeypatch.setattr(recordings, "MAX_JOB_SECONDS", 0.5)
    close = recordings._OwnSession.close

    def slow_close(session, timeout):
        time.sleep(0.3)  # pushes keep coming while the session closes
        close(session, timeout)

    monkeypatch.setattr(recordings._OwnSession, "close", slow_close)
    test = setup()
    stop = threading.Event()

    def wind():
        while not stop.is_set():
            test.push()
            time.sleep(0.05)

    pusher = threading.Thread(target=wind)
    pusher.start()
    time.sleep(1.0)
    stop.set()
    pusher.join()
    test.wait_idle()

    # One session, closed at the limit; the pushes after it were ignored.
    (session,) = test.sessions
    assert not session.alive


def test_a_stalled_playback_is_not_saved(setup, monkeypatch):
    monkeypatch.setattr(recordings, "MAX_FAILURES_IN_A_ROW", 1)
    test = setup()
    test.camera.record(now(), seconds=3)
    original = test.create_streamer

    def create(**kwargs):
        streamer = original(**kwargs)
        streamer.frames_per_clip = 4  # 0.4 s of 3, then nothing
        return streamer

    test.coordinator.client.create_streamer = create
    test.push()
    test.wait_idle(timeout=10)

    assert not test.saved()
    assert not any(
        name.endswith(".mp4") for _, _, files in os.walk(test.options.path) for name in files
    )


def test_a_late_push_still_finds_its_recording(setup):
    test = setup()
    # The camera clock runs 15 s behind, or the push came late.
    test.camera.record(now() - timedelta(seconds=15))

    test.push()
    started = time.monotonic()
    test.wait_idle()

    assert len(test.saved()) == 1
    assert time.monotonic() - started < recordings.EVENT_WINDOW


def test_recordings_cleanup_would_delete_are_not_downloaded(setup):
    test = setup(retention_days=2)
    test.camera.record(now() - timedelta(days=3))

    test.manager.sync([SERIAL], days=7)
    test.wait_idle()

    assert not test.camera.played


def test_cameras_of_the_same_name_keep_their_own_folders():
    assert recordings.camera_folder({"name": "Garden"}, "SN-0000AA") == "garden_0000aa"
    assert recordings.camera_folder({"name": "Garden"}, "SN-0000BB") == "garden_0000bb"
    assert recordings.camera_folder({}, "SN-0000BB") == "sn_0000bb"


def test_stopping_ends_a_running_job_and_its_session_in_time(setup):
    test = setup()
    test.push()
    deadline = time.monotonic() + 2
    while not test.sessions and time.monotonic() < deadline:
        time.sleep(0.01)

    started = time.monotonic()
    test.manager.stop_event.set()
    recordings.RecordingManager._join(list(test.manager._jobs.values()))
    test.wait_idle()

    assert time.monotonic() - started < 2
    assert not test.sessions[0].alive


def test_with_a_size_limit_every_recording_of_the_event_is_saved(setup):
    test = setup(max_size_gb=10, backfill=True)
    test.camera.record(now() - timedelta(minutes=5))
    test.camera.record(now() - timedelta(seconds=10))
    test.camera.record(now())

    test.push()
    test.wait_idle()

    # Saved newest first: the older ones are no "already deleted" clips.
    assert len(test.saved()) == 3


def test_a_long_event_recording_waits_for_the_jobs_own_session(setup, monkeypatch):
    # Too long for live view's session (45 s in use; shortened here).
    monkeypatch.setattr(recordings, "MAX_BORROWED_RECORDING", timedelta(seconds=0.5))
    test = setup()
    test.live = live = Streamer()
    test.camera.record(now())

    def stop_live_soon():
        time.sleep(0.3)
        live.request_stop()
        test.live = None

    threading.Thread(target=stop_live_soon).start()
    test.push()
    test.wait_idle()

    # Not played on live view's session; fetched on the job's own after it.
    assert live.resumed == 0
    assert len(test.sessions) == 1
    assert len(test.camera.played) == 1


def test_secrets_never_reach_the_log(setup, caplog):
    caplog.set_level("DEBUG")
    test = setup()
    test.camera.record(now())
    test.push()
    test.wait_idle()
    test.coordinator.client.create_streamer = Mock(side_effect=OSError("no route"))
    test.camera.record(now() + timedelta(seconds=30))
    test.push()
    test.wait_idle()

    assert test.saved()
    assert PASSWORD not in caplog.text
    assert DEVICE["host_key"] not in caplog.text



def test_a_recording_that_closed_an_event_closes_no_later_one(setup):
    test = setup()
    first = now()
    test.camera.record(first)
    test.push()
    test.wait_idle()
    assert len(test.saved()) == 1

    # Motion again two seconds after the first recording ended, well within
    # the clock slack: the push comes before its own recording is listed.
    while now() < first + timedelta(seconds=3):
        time.sleep(0.05)
    test.push()
    time.sleep(0.3)
    test.camera.record(now())
    test.wait_idle()

    assert len(test.saved()) == 2


def test_the_cards_newest_recording_on_an_earlier_day_is_not_stopped(setup):
    test = setup()
    newest = now() - timedelta(days=1)
    older = newest - timedelta(minutes=5)
    test.camera.record(older)
    test.camera.record(newest)

    test.manager.sync([SERIAL], days=2)
    test.wait_idle()

    assert len(test.saved()) == 2
    assert test.camera.played == [newest] and test.camera.seeks == [older]


def test_the_cards_newest_recording_ends_when_its_frames_stop(setup, monkeypatch):
    monkeypatch.setattr(recordings, "CLIP_MARGIN", 30.0)
    test = setup()
    test.camera.record(now())

    started = time.monotonic()
    test.push()
    test.wait_idle()

    assert len(test.saved()) == 1
    assert time.monotonic() - started < 5  # not the 31 s of duration + margin


def test_a_size_limit_never_fetches_what_it_would_delete_right_away(setup):
    # The stand-in clips are 9 + 3 bytes: room for one.
    test = setup(max_size_gb=15 / 1024**3)
    newest = now() - timedelta(minutes=1)
    test.camera.record(newest - timedelta(minutes=4))
    test.camera.record(newest)

    test.manager.sync()
    test.wait_idle()
    test.manager.sync()
    test.wait_idle()

    (event,) = test.saved()
    assert os.path.exists(event["path"])
    # The older one would be the first to go: it is not even fetched.
    assert test.camera.played == [newest] and not test.camera.seeks


def test_a_clip_the_size_limit_deletes_at_once_is_not_announced(setup):
    test = setup(max_size_gb=5 / 1024**3)  # smaller than one clip
    test.camera.record(now() - timedelta(minutes=1))

    test.manager.sync()
    test.wait_idle()

    assert not test.saved()


def test_live_view_taking_over_is_no_failure_of_the_camera(setup, monkeypatch):
    monkeypatch.setattr(recordings, "MAX_FAILURES_IN_A_ROW", 1)
    test = setup()
    original = test.coordinator.client.create_streamer

    def slow_login(**kwargs):
        streamer = original(**kwargs)
        streamer.on_login = lambda: None  # the camera has not answered yet
        return streamer

    test.coordinator.client.create_streamer = slow_login
    test.push()
    deadline = time.monotonic() + 2
    while not test.sessions and time.monotonic() < deadline:
        time.sleep(0.01)

    # Live view ends the login under way and takes over.
    test.live_starting = True
    test.manager.release_session(SERIAL)
    test.live = Streamer()
    test.camera.record(now())
    test.wait_idle()

    assert len(test.saved()) == 1
    assert not test.manager._cooldown_until


def test_the_backfill_never_plays_on_live_views_session(setup):
    test = setup()
    test.camera.record(now() - timedelta(minutes=5))
    # Live view starts right after the backfill looked for it.
    test.coordinator.is_device_streaming = lambda serial: False
    test.live = Streamer()

    test.manager.sync()
    test.wait_idle()

    assert not test.saved() and not test.camera.played
    assert test.live.resumed == 0


def test_sync_never_looks_back_past_what_cleanup_keeps(setup):
    test = setup(retention_days=2)
    kept = now() - timedelta(days=1)
    test.camera.record(kept)
    test.camera.record(kept - timedelta(days=2))

    test.manager.sync([SERIAL], days=7)
    test.wait_idle()

    assert [event["path"][-23:-4] for event in test.saved()] == [
        kept.strftime("%Y-%m-%d_%H-%M-%S")
    ]


def test_live_view_spent_at_the_cards_end_lends_no_more_playbacks(setup):
    test = setup()
    test.live = live = Streamer()
    first = now() - timedelta(seconds=5)
    test.camera.record(first)
    test.push()
    test.wait_idle()
    assert len(test.saved()) == 1  # on live view's session, stopped at the end

    # A later event: its recording waits rather than meet a session that
    # plays nothing more...
    second = now()
    test.camera.record(second)
    test.push()
    time.sleep(0.3)
    assert test.camera.played == [first]

    # ...until live view ends while the event is followed.
    live.request_stop()
    test.live = None
    test.wait_idle()

    assert len(test.saved()) == 2
    assert test.camera.played == [first, second]


def test_live_view_taking_the_session_during_a_listing_is_no_failure(setup, monkeypatch):
    monkeypatch.setattr(recordings, "MAX_FAILURES_IN_A_ROW", 1)
    test = setup()

    def live_view_starts():
        test.camera.on_list = None
        test.live_starting = True
        test.manager.release_session(SERIAL)
        test.live = Streamer()
        test.camera.record(now())

    test.camera.on_list = live_view_starts
    test.push()
    test.wait_idle()

    assert len(test.saved()) == 1
    assert not test.manager._cooldown_until


def test_a_session_that_dies_by_itself_counts_as_a_failure(setup, monkeypatch):
    monkeypatch.setattr(recordings, "MAX_FAILURES_IN_A_ROW", 1)
    test = setup()

    def session_dies():
        test.sessions[-1].request_stop()
        own = test.manager._jobs[SERIAL]._own
        while own.alive:  # the session's thread has ended
            time.sleep(0.01)

    test.camera.on_list = session_dies
    test.push()
    test.wait_idle()

    assert SERIAL in test.manager._cooldown_until


def test_retention_also_runs_on_days_without_a_clip(tmp_path):
    hass = Mock()
    coordinator = SimpleNamespace(config_entry=SimpleNamespace(entry_id="entry"))
    manager = RecordingManager(
        hass, coordinator, RecordingOptions(enabled=True, path=str(tmp_path))
    )
    with patch.object(recordings, "async_track_time_interval") as track:
        manager.async_start()
    hass.async_create_background_task.call_args.args[0].close()

    (call,) = track.call_args_list
    assert call.args[2] == timedelta(days=1)


def test_the_clip_cap_drops_only_events_without_their_recording(setup, monkeypatch, caplog):
    monkeypatch.setattr(recordings, "MAX_CLIPS_PER_JOB", 1)
    caplog.set_level(logging.INFO, logger=recordings.__name__)
    test = setup(backfill=True)
    test.camera.record(now() - timedelta(minutes=5))  # another clip of the day
    test.camera.record(now())

    test.push()
    test.wait_idle()

    assert len(test.saved()) == 1
    assert "No recording of" not in caplog.text
