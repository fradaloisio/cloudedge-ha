"""Playback frames become an MP4 timed by the camera, with a thumbnail."""
from fractions import Fraction

from unittest.mock import Mock

import pytest

pytest.importorskip("homeassistant")
av = pytest.importorskip("av")

from cloudedge.p2p.p2p_streamer import (
    STREAM_ID_LIVE,
    STREAM_ID_PLAYBACK,
    STREAM_TYPE_AUDIO,
    STREAM_TYPE_IFRAME,
    STREAM_TYPE_PFRAME,
    StreamFrame,
)

from custom_components.cloudedge.recording_clip import ClipError, ClipWriter
from custom_components.cloudedge.recordings import CLIP_COMPLETE_TOLERANCE_MS

SPS_PPS = b"\x00\x00\x00\x01\x67\x42\x00\x1f" + b"\x00\x00\x00\x01\x68\xce\x3c\x80"
IDR = SPS_PPS + b"\x00\x00\x00\x01\x65\x88\x84"
P_SLICE = b"\x00\x00\x00\x01\x41\x9a\x02"


def video(timestamp_ms, data=P_SLICE, stream_id=STREAM_ID_PLAYBACK):
    kind = STREAM_TYPE_IFRAME if data is IDR else STREAM_TYPE_PFRAME
    return StreamFrame(kind, data, timestamp_ms, stream_id)


def audio(timestamp_ms, data=b"\x7f" * 160):
    return StreamFrame(STREAM_TYPE_AUDIO, data, timestamp_ms, STREAM_ID_PLAYBACK)


def test_the_clip_starts_at_a_keyframe_and_ends_by_camera_time():
    writer = ClipWriter(1000)

    writer.on_frame(video(900))  # before any keyframe: not decodable
    writer.on_frame(video(1000, IDR))
    for timestamp in range(1100, 2000, 100):
        writer.on_frame(video(timestamp))

    assert (writer.codec, writer.frames, writer.done.is_set()) == ("h264", 10, False)

    # The camera goes on with the next recording: its frames end the clip.
    writer.on_frame(video(2000, IDR))
    writer.on_frame(video(2100))

    assert writer.done.is_set()
    assert writer.frames == 10


def test_live_frames_never_enter_a_recording():
    writer = ClipWriter(1000)

    writer.on_frame(video(1000, IDR, stream_id=STREAM_ID_LIVE))

    assert not writer.has_video


def test_the_camera_clock_wrapping_around_keeps_the_clip_going():
    writer = ClipWriter(1000)
    start = (1 << 32) - 300

    writer.on_frame(video(start, IDR))
    writer.on_frame(video(start + 200))
    writer.on_frame(video((start + 400) % (1 << 32)))

    assert writer.frames == 3 and not writer.done.is_set()


def test_audio_is_kept_from_the_first_picture_to_the_end_of_the_clip():
    writer = ClipWriter(1000)

    writer.on_frame(audio(500, b"\x01"))  # before the picture
    writer.on_frame(video(1000, IDR))
    writer.on_frame(audio(1500, b"\x02"))
    writer.on_frame(audio(2500, b"\x03"))  # the next recording

    assert writer._sound == [(500, b"\x02")]

    silent = ClipWriter(1000, audio=False)
    silent.on_frame(video(1000, IDR))
    silent.on_frame(audio(1500))
    assert not silent._sound


def test_writing_a_clip_without_video_fails(tmp_path):
    with pytest.raises(ClipError):
        ClipWriter(1000).write(str(tmp_path / "clip.mp4"), None)


def encoded_frames(codec, count, fps):
    """Real access units from PyAV's encoder, as the camera would send them."""
    context = av.CodecContext.create(codec, "w")
    context.width, context.height, context.pix_fmt = 64, 48, "yuv420p"
    context.time_base = Fraction(1, fps)
    context.framerate = fps
    context.gop_size = fps
    context.max_b_frames = 0  # cameras send no B-frames
    context.options = {"x265-params": "log-level=none"} if codec == "libx265" else {}
    packets = []
    for index in range(count):
        frame = av.VideoFrame(64, 48, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes([index * 8 % 256]) * plane.buffer_size)
        frame.pts = index
        packets.extend(context.encode(frame))
    packets.extend(context.encode(None))
    return [bytes(packet) for packet in packets]


@pytest.mark.parametrize(("encoder", "codec"), [("libx264", "h264"), ("libx265", "hevc")])
def test_the_clip_is_a_playable_mp4_with_a_thumbnail(tmp_path, encoder, codec):
    fps = 15
    writer = ClipWriter(2000)
    for index, data in enumerate(encoded_frames(encoder, 3 * fps, fps)):
        writer.on_frame(video(10_000 + index * 1000 // fps, data))
        writer.on_frame(audio(10_000 + index * 1000 // fps, b"\xff" * 533))
    assert writer.done.is_set() and writer.codec == codec

    target = tmp_path / "garden" / "2026-12-18" / "2026-12-18_07-20-05.mp4"
    thumbnail = tmp_path / "garden" / "2026-12-18" / "2026-12-18_07-20-05.jpg"
    writer.write(str(target), str(thumbnail))

    with av.open(str(target)) as container:
        stream = container.streams.video[0]
        assert stream.codec_context.name == codec
        assert stream.codec_tag == ("hvc1" if codec == "hevc" else "avc1")
        assert sum(1 for _ in container.decode(video=0)) == writer.frames
        assert container.streams.audio[0].codec_context.name == "aac"
        assert container.duration / 1_000_000 == pytest.approx(2.0, abs=0.1)
    assert thumbnail.read_bytes().startswith(b"\xff\xd8")
    # Nothing half-written is left behind.
    assert sorted(path.name for path in target.parent.iterdir()) == [
        thumbnail.name,
        target.name,
    ]


def test_parameter_sets_in_a_frame_of_their_own_start_the_clip():
    writer = ClipWriter(1000)
    keyframe = b"\x00\x00\x00\x01\x65\x88\x84"

    writer.on_frame(video(900, SPS_PPS))
    writer.on_frame(video(1000, keyframe))
    writer.on_frame(video(1100))

    assert writer.codec == "h264" and writer.frames == 2
    # The decoder gets them in front of the keyframe.
    assert writer._video[0] == SPS_PPS + keyframe


def test_a_clip_covers_its_recording_only_when_the_frames_span_it():
    writer = ClipWriter(5000)
    writer.on_frame(video(0, IDR))
    writer.on_frame(video(400))
    assert not writer.covers(2000)

    for timestamp in range(500, 3100, 100):
        writer.on_frame(video(timestamp))
    assert writer.covers(2000)


def test_a_jump_back_in_camera_time_is_the_next_recording():
    for jump in (-200, -50):
        writer = ClipWriter(60_000)
        writer.on_frame(video(10_000, IDR))
        writer.on_frame(video(10_100))
        writer.on_frame(video(10_100 + jump, IDR))

        assert writer.done.is_set() and writer.frames == 2
        # It ends the clip early, which still counts as the whole recording.
        assert writer.covers(2000)


def test_a_jump_ahead_is_lost_frames_not_the_end():
    writer = ClipWriter(10_000)
    writer.on_frame(video(0, IDR))
    for timestamp in [*range(100, 4000, 100), *range(7500, 10_000, 100)]:
        writer.on_frame(video(timestamp))

    assert not writer.done.is_set()
    assert writer.reached_end() and not writer.covers(1000)


def test_a_playback_that_lost_frames_does_not_cover_its_recording():
    writer = ClipWriter(3000)
    writer.on_frame(video(0, IDR))
    for timestamp in range(100, 3000, 100):
        if timestamp % 300:  # every third frame lost
            writer.on_frame(video(timestamp))

    assert not writer.covers(2000)


def test_lost_frames_keep_their_time_in_the_clip(tmp_path):
    fps = 15
    writer = ClipWriter(2000)
    for index, data in enumerate(encoded_frames("libx264", 2 * fps, fps)):
        if index not in range(10, 15):
            writer.on_frame(video(index * 1000 // fps, data))
    target = tmp_path / "clip.mp4"
    writer.write(str(target), None)

    with av.open(str(target)) as container:
        times = [round(frame.time, 3) for frame in container.decode(video=0)]
        duration = container.duration / 1_000_000
    assert times[9:11] == [0.6, 1.0]
    assert duration == pytest.approx(2.0, abs=0.1)


def test_parameter_sets_in_a_frame_of_their_own_join_the_next_picture(tmp_path):
    fps = 15
    packets = encoded_frames("libx264", 2 * fps, fps)
    parameter_sets = packets[0][: packets[0].index(b"\x00\x00\x01\x65") - 1]
    writer = ClipWriter(2000)
    for index, data in enumerate(packets):
        timestamp = index * 1000 // fps
        if index == fps:  # as some cameras send them before every keyframe
            writer.on_frame(video(timestamp - 10, parameter_sets))
        writer.on_frame(video(timestamp, data))
    assert writer.frames == 2 * fps

    target = tmp_path / "clip.mp4"
    writer.write(str(target), None)
    with av.open(str(target)) as container:
        assert sum(1 for _ in container.decode(video=0)) == 2 * fps


def test_lost_audio_becomes_silence_and_keeps_the_sound_in_step(tmp_path):
    fps = 15
    writer = ClipWriter(2000)
    for index, data in enumerate(encoded_frames("libx264", 2 * fps, fps)):
        timestamp = index * 1000 // fps
        writer.on_frame(video(timestamp, data))
        if not 0.5 <= timestamp / 1000 < 1.5:  # a second of audio lost
            writer.on_frame(audio(timestamp, b"\xff" * 533))
    target = tmp_path / "clip.mp4"
    writer.write(str(target), None)

    with av.open(str(target)) as container:
        stream = container.streams.audio[0]
        duration = stream.duration * stream.time_base
    assert float(duration) == pytest.approx(2.0, abs=0.15)


def test_slices_with_the_same_timestamp_are_one_picture():
    writer = ClipWriter(1000)
    writer.on_frame(video(0, IDR))
    writer.on_frame(video(100, P_SLICE))
    writer.on_frame(video(100, P_SLICE))

    assert writer.frames == 2
    assert writer._video[1] == P_SLICE + P_SLICE


def test_a_stall_before_the_end_has_not_reached_it():
    # Seen on hardware: a 10 s playback paused at 8.1 s for over 3 s.
    writer = ClipWriter(10_000)
    writer.on_frame(video(0, IDR))
    for timestamp in range(67, 8100, 67):
        writer.on_frame(video(timestamp))
    assert not writer.reached_end()

    for timestamp in range(8107, 10_000, 67):
        writer.on_frame(video(timestamp))
    assert writer.reached_end()


def test_overlapping_audio_keeps_to_the_timestamps(tmp_path):
    # Seen on hardware: 40 ms chunks, some only 20 ms apart.
    fps = 15
    writer = ClipWriter(2000)
    for index, data in enumerate(encoded_frames("libx264", 2 * fps, fps)):
        writer.on_frame(video(index * 1000 // fps, data))
    for timestamp in range(0, 2000, 20):
        writer.on_frame(audio(timestamp, b"\xff" * 320))
    target = tmp_path / "clip.mp4"
    writer.write(str(target), None)

    with av.open(str(target)) as container:
        stream = container.streams.audio[0]
        duration = stream.duration * stream.time_base
    assert float(duration) == pytest.approx(2.0, abs=0.15)


def test_audio_chunks_land_at_their_timestamps(tmp_path):
    writer = ClipWriter(1000)
    writer.on_frame(video(0, IDR))
    writer.on_frame(audio(20, b"\x00" * 160))  # 20-40 ms, arrives first
    writer.on_frame(audio(0, b"\xff" * 160))  # 0-20 ms, out of order
    writer.on_frame(audio(30, b"\xff" * 160))  # overlaps: overwrites 30-40 ms

    stream = Mock()
    stream.encode.side_effect = lambda frame: []
    writer._mux_audio(Mock(), stream)

    frame = stream.encode.call_args_list[0].args[0]
    samples = frame.to_ndarray()[0]
    assert frame.pts == 0 and len(samples) == 8 * 50
    assert not samples[:160].any() and not samples[240:].any()  # 0xff: silence
    assert samples[160:240].all()  # 0x00: loudest, where nothing overwrote it


def test_a_clip_short_by_more_than_a_second_does_not_cover_its_recording():
    tolerance = CLIP_COMPLETE_TOLERANCE_MS  # the listing gives whole seconds
    writer = ClipWriter(10_000)
    writer.on_frame(video(0, IDR))
    for timestamp in range(100, 8500, 100):
        writer.on_frame(video(timestamp))
    assert not writer.covers(tolerance)

    for timestamp in range(8500, 9100, 100):
        writer.on_frame(video(timestamp))
    assert writer.covers(tolerance)
