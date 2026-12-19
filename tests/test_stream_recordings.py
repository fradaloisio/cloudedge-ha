"""Live view and recording downloads share one P2P session per camera."""
from unittest.mock import Mock

import pytest

pytest.importorskip("homeassistant")

from test_stream_generations import SessionHarness


@pytest.fixture
def sessions(monkeypatch):
    harness = SessionHarness(monkeypatch)
    yield harness
    harness.close()


def library_with_recordings(sessions, monkeypatch, calls):
    """A pycloudedge that knows on_frame and video_password (0.4.0)."""
    bridge = sessions.bridge
    create = bridge._coordinator.client.create_streamer

    def create_streamer(device, on_video, on_audio, on_login, on_disconnect,
                        video_id, manage_stream_switch=True, keepalive=None,
                        on_frame=None, video_password=None):
        calls.append(("create", on_frame, video_password))
        streamer = create(device, on_video, on_audio, on_login, on_disconnect,
                          video_id, manage_stream_switch)
        streamer.on_login, streamer.on_frame = on_login, on_frame
        return streamer

    monkeypatch.setattr(bridge._coordinator.client, "create_streamer", create_streamer)
    monkeypatch.setattr(bridge._coordinator, "video_password", lambda serial: "secret")
    monkeypatch.setattr(
        bridge._coordinator,
        "set_runtime_connection_status",
        lambda serial, status: None,
        raising=False,
    )
    monkeypatch.setattr(
        bridge._coordinator,
        "release_recording_session",
        lambda serial: calls.append(("release", serial)),
    )


def test_live_view_ends_a_recording_session_before_it_opens_its_own(sessions, monkeypatch):
    calls = []
    library_with_recordings(sessions, monkeypatch, calls)

    sessions.start()
    assert sessions.entered[0].wait(5)

    assert calls[0] == ("release", "sn")
    assert calls[1][0] == "create" and calls[1][2] == "secret"
    assert callable(calls[1][1])  # playback frames reach recordings too


def test_the_logged_in_live_session_is_lent_with_its_playback_frames(sessions, monkeypatch):
    calls = []
    library_with_recordings(sessions, monkeypatch, calls)
    bridge = sessions.bridge
    sink = Mock()

    sessions.start()
    assert sessions.entered[0].wait(5)
    (streamer,) = sessions.created
    # Before the login there is nothing to lend.
    assert bridge.recording_streamer(sink) is None

    streamer.on_login()
    assert bridge.recording_streamer(sink) is streamer
    streamer.on_frame("frame")
    sink.assert_called_once_with("frame")

    # The session ended: the sink and the loan end with it.
    sessions.release[0].set()
    sessions.workers[0].join(5)
    assert bridge.recording_streamer(sink) is None
    streamer.on_frame("late")
    assert sink.call_count == 1


def test_a_stopped_session_is_never_lent_even_after_a_restart(sessions, monkeypatch):
    calls = []
    library_with_recordings(sessions, monkeypatch, calls)
    bridge = sessions.bridge
    sink = Mock()
    sessions.start()
    assert sessions.entered[0].wait(5)
    (old,) = sessions.created
    old.on_login()
    assert bridge.recording_streamer(sink) is old

    # Live view stops; its worker may still be closing the old session.
    bridge.stop("idle_timeout")
    assert bridge.recording_streamer(sink) is None
    assert not bridge.lends(old)

    sessions.start()
    assert sessions.entered[1].wait(5)
    new = sessions.created[1]
    # The new session before its login: nothing to lend either.
    assert bridge.recording_streamer(sink) is None
    new.on_login()
    assert bridge.recording_streamer(sink) is new


def test_ending_a_loan_stops_the_frames(sessions, monkeypatch):
    calls = []
    library_with_recordings(sessions, monkeypatch, calls)
    bridge = sessions.bridge
    sink = Mock()
    sessions.start()
    assert sessions.entered[0].wait(5)
    (streamer,) = sessions.created
    streamer.on_login()
    bridge.recording_streamer(sink)

    bridge.end_loan(Mock())  # another download's sink: no effect
    streamer.on_frame("kept")
    bridge.end_loan(sink)
    streamer.on_frame("dropped")

    sink.assert_called_once_with("kept")


def test_real_job_detaches_its_bound_method_when_a_loan_ends(sessions, monkeypatch):
    from custom_components.cloudedge.recordings import CameraJob

    library_with_recordings(sessions, monkeypatch, [])
    sessions.start()
    assert sessions.entered[0].wait(5)
    (streamer,) = sessions.created
    streamer.on_login()
    bridge = sessions.bridge
    manager = Mock()
    manager.stop_event.is_set.return_value = False
    manager.live_streamer.side_effect = lambda sn, cb: bridge.recording_streamer(cb)
    manager.end_loan.side_effect = lambda sn, cb: bridge.end_loan(cb)
    job = CameraJob(manager, "sn")
    job._sink = sink = Mock()

    with job._sd_card(wake=False) as (_, current, borrowed):
        assert borrowed and current is streamer
        streamer.on_frame("during")

    streamer.on_frame("after")
    sink.assert_called_once_with("during")
    assert bridge.lends(streamer)
