"""Turn the playback frames of one SD card recording into MP4 and JPG.

The camera's frame timestamps, not arrival times, time the clip: every
frame keeps its timestamp in the MP4, so a gap stays a gap. They also end
the clip: the camera continues with the next recording after the requested
one, and its frames jump in time.

PyAV (a dependency of Home Assistant's stream integration) muxes the
camera's H.264/HEVC without re-encoding and encodes the G.711 µ-law audio
as AAC.
"""

from __future__ import annotations

import contextlib
import io
import logging
import os
import statistics
import threading
import time
from fractions import Fraction

import av
import numpy as np
from cloudedge.p2p.p2p_streamer import (
    STREAM_ID_PLAYBACK,
    STREAM_TYPE_AUDIO,
    StreamFrame,
)

# The live view's parsers: recordings detect codecs exactly as live view does.
from .stream_bridge import (
    _convert_to_annex_b,
    _detect_video_codec,
    _is_video_keyframe,
    _split_nal_units,
)

_LOGGER = logging.getLogger(__name__)

# A 10 s clip is 1-3 MB; this only bounds a camera that never stops.
_MAX_VIDEO_BYTES = 64 * 1024 * 1024
_TIMESTAMP_WRAP = 1 << 32
# Below this share of the expected frames, the playback lost frames.
_MIN_FRAME_SHARE = 0.9
# NAL unit types of the parameter sets a decoder needs before a keyframe.
_PARAMETER_SETS = {"h264": (7, 8), "hevc": (32, 33, 34)}
# NAL unit types that carry picture data.
_PICTURE_NAL_TYPES = {"h264": range(1, 6), "hevc": range(32)}
_MILLISECONDS = Fraction(1, 1000)
_AUDIO_RATE = 8000


def _nal_type(nal: bytes, codec: str) -> int:
    return (nal[0] & 0x1F) if codec == "h264" else ((nal[0] >> 1) & 0x3F)


def _ulaw_table() -> np.ndarray:
    """G.711 µ-law byte → 16-bit sample."""
    codes = ~np.arange(256, dtype=np.int32) & 0xFF
    magnitude = (((codes & 0x0F) << 3) + 0x84) << ((codes & 0x70) >> 4)
    return np.where(codes & 0x80, 0x84 - magnitude, magnitude - 0x84).astype(np.int16)


_ULAW = _ulaw_table()


class ClipError(Exception):
    """The clip could not be written."""


class ClipWriter:
    """Collects the playback frames of one recording.

    ``on_frame`` runs on the P2P session's thread; everything else on the
    thread that downloads the recording, after playback stopped.
    """

    def __init__(self, duration_ms: int, *, audio: bool = True) -> None:
        self._duration_ms = max(duration_ms, 1)
        self._audio = audio
        self.done = threading.Event()
        self.codec: str | None = None
        self._video: list[bytes] = []
        self._video_bytes = 0
        self._times: list[int] = []  # ms since the first frame, per frame
        self._sound: list[tuple[int, bytes]] = []
        self._first_ts: int | None = None
        # Parameter sets that came in a frame before the first keyframe.
        self._parameter_sets: dict[int, bytes] = {}
        # A frame without picture data, for the next picture.
        self._prefix = b""
        self.last_frame_at: float | None = None  # monotonic

    @property
    def frames(self) -> int:
        """Video frames collected."""
        return len(self._video)

    @property
    def has_video(self) -> bool:
        """Whether a decodable picture arrived."""
        return bool(self._video)

    def covers(self, tolerance_ms: int) -> bool:
        """Whether the frames make the whole recording.

        They must span it (give or take ``tolerance_ms``) unless the camera
        moved on to the next recording, and none may be missing: a stalled
        or lossy playback does neither.
        """
        if len(self._times) < 2:
            return False
        span = self._times[-1]
        if not self.done.is_set() and span < self._duration_ms - tolerance_ms:
            return False
        step = self._frame_step()
        expected = span / step + 1 if step > 0 else len(self._times)
        return len(self._times) >= _MIN_FRAME_SHARE * expected

    def reached_end(self) -> bool:
        """Whether the frames reach the recording's end, give or take two.

        Not the listing's tolerance: playback can stall for seconds just
        before the end (seen on hardware), and the rest still comes.
        """
        if len(self._times) < 2:
            return False
        return self._times[-1] + 2 * self._frame_step() >= self._duration_ms

    def _frame_step(self) -> float:
        """The usual time between two frames, in ms."""
        if len(self._times) < 2:
            return 0.0
        return statistics.median(b - a for a, b in zip(self._times, self._times[1:]))

    def _elapsed(self, timestamp_ms: int) -> int:
        return (timestamp_ms - self._first_ts) % _TIMESTAMP_WRAP

    def on_frame(self, frame: StreamFrame) -> None:
        """Take a frame of the session; anything but playback is ignored."""
        if frame.stream_id != STREAM_ID_PLAYBACK or self.done.is_set():
            return
        if frame.frame_type == STREAM_TYPE_AUDIO:
            if self._audio and self._first_ts is not None:
                elapsed = self._elapsed(frame.timestamp_ms)
                if elapsed < self._duration_ms:
                    self._sound.append((elapsed, frame.data))
            return
        data = _convert_to_annex_b(frame.data)
        nal_units = _split_nal_units(data)
        if self._first_ts is None:
            data = self._first_keyframe(data, nal_units)
            if data is None:
                return
            self._first_ts = frame.timestamp_ms
        elif not any(
            _nal_type(nal, self.codec) in _PICTURE_NAL_TYPES[self.codec] for nal in nal_units
        ):
            # Parameter sets or SEI in a frame of their own: the decoder
            # needs them with the next picture.
            self._prefix += data
            return
        elapsed = self._elapsed(frame.timestamp_ms)
        last = self._times[-1] if self._times else 0
        if (
            elapsed >= self._duration_ms
            or elapsed < last
            or self._video_bytes > _MAX_VIDEO_BYTES
        ):
            # Past the end, the next recording (its time jumps back), or a
            # camera that does not stop. A jump ahead is lost frames: the
            # frame share in covers() catches it.
            self.done.set()
            return
        data, self._prefix = self._prefix + data, b""
        self._video_bytes += len(data)
        self.last_frame_at = time.monotonic()
        if self._times and elapsed == last:
            self._video[-1] += data  # another slice of the same picture
            return
        self._video.append(data)
        self._times.append(elapsed)

    def _first_keyframe(self, data: bytes, nal_units: list[bytes]) -> bytes | None:
        """Return the first decodable frame, parameter sets first, or None."""
        # Parameter sets may come in a frame of their own before it.
        codec = _detect_video_codec(nal_units) or self.codec
        if codec is None:
            return None
        self.codec = codec
        required = _PARAMETER_SETS[codec]
        for nal in nal_units:
            if _nal_type(nal, codec) in required:
                self._parameter_sets[_nal_type(nal, codec)] = b"\x00\x00\x00\x01" + nal
        if not _is_video_keyframe(nal_units, codec):
            return None
        if any(kind not in self._parameter_sets for kind in required):
            return None
        present = {_nal_type(nal, codec) for nal in nal_units}
        if present.issuperset(required):
            return data
        return b"".join(self._parameter_sets[kind] for kind in required) + data

    def write(self, target: str, thumbnail: str | None) -> None:
        """Write the MP4 atomically, then its thumbnail; raise ClipError.

        Blocking. The thumbnail is best effort: the MP4 counts as saved
        without it.
        """
        if not self.has_video or self.codec is None:
            raise ClipError("no video")
        partial = f"{target}.part"
        try:
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            self._mux(partial)
            os.replace(partial, target)
        except (OSError, av.FFmpegError, ValueError) as err:
            with contextlib.suppress(OSError):
                os.remove(partial)
            raise ClipError(str(err)) from err
        if thumbnail:
            try:
                self._thumbnail(thumbnail)
            except (OSError, av.FFmpegError, ValueError, StopIteration) as err:
                with contextlib.suppress(OSError):
                    os.remove(f"{thumbnail}.part")
                _LOGGER.debug("No thumbnail for %s: %s", target, err)

    def _raw_video(self) -> av.container.InputContainer:
        return av.open(io.BytesIO(b"".join(self._video)), format=self.codec)

    def _mux(self, path: str) -> None:
        with self._raw_video() as source, av.open(
            path, "w", format="mp4", options={"movflags": "+faststart"}
        ) as output:
            video_in = source.streams.video[0]
            video_out = output.add_stream_from_template(video_in)
            if self.codec == "hevc":
                video_out.codec_tag = "hvc1"  # plays in Safari and iOS
            audio_out = None
            if self._sound:
                audio_out = output.add_stream("aac", rate=_AUDIO_RATE, layout="mono")
                audio_out.bit_rate = 32000
            packets = [packet for packet in source.demux(video_in) if packet.size]
            if len(packets) != len(self._times):
                raise ValueError(
                    f"{len(packets)} access units for {len(self._times)} frames"
                )
            # Each frame lasts until the next; the last one as long as usual.
            ends = [*self._times[1:], self._times[-1] + round(self._frame_step())]
            for packet, elapsed, end in zip(packets, self._times, ends):
                packet.pts = packet.dts = elapsed
                packet.duration = end - elapsed
                packet.time_base = _MILLISECONDS
                packet.stream = video_out
                output.mux(packet)
            if audio_out is not None:
                self._mux_audio(output, audio_out)

    def _mux_audio(self, output: av.container.OutputContainer, stream) -> None:
        # Every chunk at its own timestamp, so the sound stays in step with
        # the picture: lost audio stays silent, and chunks the camera sends
        # overlapping (seen on hardware: 11 s of samples in 10 s) overwrite.
        start = min(elapsed for elapsed, _ in self._sound) * _AUDIO_RATE // 1000
        chunks = [
            (elapsed * _AUDIO_RATE // 1000 - start, _ULAW[np.frombuffer(data, np.uint8)])
            for elapsed, data in self._sound
        ]
        samples = np.zeros(max(offset + len(chunk) for offset, chunk in chunks), np.int16)
        for offset, chunk in chunks:
            samples[offset : offset + len(chunk)] = chunk
        frame = av.AudioFrame.from_ndarray(
            samples.reshape(1, -1), format="s16", layout="mono"
        )
        frame.sample_rate = _AUDIO_RATE
        frame.time_base = Fraction(1, _AUDIO_RATE)
        frame.pts = start
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            output.mux(packet)

    def _thumbnail(self, path: str) -> None:
        partial = f"{path}.part"
        with self._raw_video() as source:
            picture = next(source.decode(video=0))
        encoder = av.CodecContext.create("mjpeg", "w")
        encoder.width, encoder.height = picture.width, picture.height
        encoder.pix_fmt = "yuvj420p"
        encoder.time_base = Fraction(1, 1)
        image = picture.reformat(format="yuvj420p")
        data = b"".join(
            bytes(packet) for packet in [*encoder.encode(image), *encoder.encode(None)]
        )
        with open(partial, "wb") as file:
            file.write(data)
        os.replace(partial, path)
