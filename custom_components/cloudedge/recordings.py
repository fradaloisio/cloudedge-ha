"""Save SD card recordings of CloudEdge cameras (experimental).

The flow agreed in pycloudedge#20:

* A motion or person push opens the camera's P2P session right away: the
  camera is awake and recording.
* Every few seconds ``search_by_day`` is asked for a recording that ends
  after the event. Its appearance is the "recording finished" signal; when
  none appears within ``EVENT_WINDOW`` of the last push, the job gives up.
* The recording is played back in the same session and saved as MP4 with a
  JPG thumbnail, then ``cloudedge_recording_saved`` is fired.
* Pushes that arrive meanwhile are handled in the same session.
* Live view has priority, and there is never a second session next to it:
  a job borrows a running live session (live view pauses for the clip), and
  its own session ends as soon as live view starts.

Backfilling other recordings (the scheduled sync and the other missing
clips of an event's day) is an option, off by default; the
``sync_recordings`` action is always available.

Camera clocks run in local time: the camera's time zone is taken to be Home
Assistant's. Recording support depends on the camera firmware and is
experimental.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from cloudedge.p2p.p2p_streamer import StreamFrame
from cloudedge.p2p.sd_card import Recording, SdCard, SdCardError
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify

from .const import (
    DEFAULT_RECORDINGS,
    DEFAULT_RECORDINGS_AUDIO,
    DEFAULT_RECORDINGS_BACKFILL,
    DEFAULT_RECORDINGS_BACKFILL_HOURS,
    DEFAULT_RECORDINGS_MAX_SIZE_GB,
    DEFAULT_RECORDINGS_MIN_FREE_MB,
    DEFAULT_RECORDINGS_PATH,
    DEFAULT_RECORDINGS_RETENTION_DAYS,
    DOMAIN,
)
from .entity import is_camera_device, uses_ppcs
from .recording_clip import ClipError, ClipWriter
from .recording_storage import (
    cleanup,
    clip_path,
    free_bytes,
    size_limit_keeps,
    thumbnail_path,
)

if TYPE_CHECKING:
    from . import CloudEdgeCoordinator

_LOGGER = logging.getLogger(__name__)

EVENT_RECORDING_SAVED = f"{DOMAIN}_recording_saved"
LOW_DISK_SPACE_ISSUE = "recordings_low_disk_space"

# search_by_day lists a recording about a second after it ends.
POLL_INTERVAL = 4.0
# The maintainer suggested IoT 105 (SD_RECORD_DURATION) plus a margin, but it
# reads 5 on cameras that write 10 s clips, so its unit is unknown: bound the
# wait by a fixed time after the last push instead.
EVENT_WINDOW = 60.0
# The camera clock may run a little behind Home Assistant's, and a push may
# arrive late: a recording ending this much before the push still counts.
CLOCK_SLACK = timedelta(seconds=20)
LOGIN_TIMEOUT = 45.0
# Live view that is still connecting gets this long before the job waits on.
LIVE_LOGIN_WAIT = 30.0
# Frames of a clip must arrive within its duration plus this.
CLIP_MARGIN = 15.0
# A clip is complete when its frames cover its duration up to this.
CLIP_COMPLETE_TOLERANCE_MS = 1000
# After the card's newest recording no next one ends the playback: frames
# that reach the end and then stop for this long do.
QUIET_AFTER_END = 1.5
# How long a recording that closed an event is remembered, so that it
# closes no later one.
CLAIM_MEMORY = 3600
MIN_RECORDING = timedelta(seconds=1)
# Live view pauses while a clip plays on its session; longer recordings
# would starve its viewers, so they wait for the job's own session.
MAX_BORROWED_RECORDING = timedelta(seconds=45)
SESSION_CLOSE_TIMEOUT = 15.0
# Live view waits this long at most for a recording session to close.
HANDOVER_CLOSE_TIMEOUT = 5.0
# Wind or a busy street must not keep a battery camera awake for good.
MAX_JOB_SECONDS = 300.0
MAX_CLIPS_PER_JOB = 20
MAX_FAILURES_IN_A_ROW = 3
# After a job reached MAX_JOB_SECONDS, the camera rests this long.
REST_AFTER_JOB_LIMIT = 60.0
# After a job gave up on a camera, pushes are ignored for a while.
FAILURE_COOLDOWN = 60.0
MAX_FAILURE_COOLDOWN = 1800.0
MAX_BACKFILL_DAYS = 7


@dataclass(frozen=True)
class RecordingOptions:
    """Recording settings of one config entry."""

    enabled: bool = DEFAULT_RECORDINGS
    path: str = DEFAULT_RECORDINGS_PATH
    retention_days: int = DEFAULT_RECORDINGS_RETENTION_DAYS
    max_size_gb: float = DEFAULT_RECORDINGS_MAX_SIZE_GB
    min_free_mb: int = DEFAULT_RECORDINGS_MIN_FREE_MB
    backfill: bool = DEFAULT_RECORDINGS_BACKFILL
    backfill_interval_hours: int = DEFAULT_RECORDINGS_BACKFILL_HOURS
    audio: bool = DEFAULT_RECORDINGS_AUDIO

    @property
    def max_bytes(self) -> int:
        return int(self.max_size_gb * 1024**3)

    @property
    def min_free_bytes(self) -> int:
        return self.min_free_mb * 1024**2

    @property
    def backfill_days(self) -> int:
        """Days the backfill looks back: never past what cleanup keeps."""
        days = self.retention_days or MAX_BACKFILL_DAYS
        return max(1, min(days, MAX_BACKFILL_DAYS))


def camera_folder(device: dict[str, Any], serial_number: str) -> str:
    """Folder of a camera: its name, with the serial's end for uniqueness.

    Two cameras of the same name keep apart, and a renamed camera keeps its
    clips apart from another one's.
    """
    name = slugify(str(device.get("name") or ""))
    suffix = slugify(serial_number)[-6:]
    return f"{name}_{suffix}" if name else slugify(serial_number)


def media_content_id(hass: HomeAssistant, path: str) -> str | None:
    """Return the media browser id of a file below a media folder."""
    for name, folder in (getattr(hass.config, "media_dirs", None) or {}).items():
        folder = os.path.abspath(folder)
        if os.path.commonpath([folder, os.path.abspath(path)]) == folder:
            relative = os.path.relpath(path, folder).replace(os.sep, "/")
            return f"media-source://media_source/{name}/{relative}"
    return None


class SessionUnavailable(Exception):
    """No P2P session could be opened or borrowed."""


class SessionEnded(SessionUnavailable):
    """The session ended under a running request; no failure of the camera.

    Live view took it over, or its viewers left.
    """


class _OwnSession:
    """A P2P session opened for recordings while nobody watches live."""

    def __init__(
        self,
        client: Any,
        device: dict[str, Any],
        video_password: str | None,
        on_frame: Callable[[StreamFrame], None],
    ) -> None:
        self._logged_in = threading.Event()
        self._ended = threading.Event()
        # The library refreshes streaming metadata into this dict.
        self.streamer = client.create_streamer(
            device=dict(device),
            on_login=self._logged_in.set,
            on_frame=on_frame,
            video_password=video_password,
        )
        self._thread = threading.Thread(
            target=self._run,
            name=f"cloudedge_recordings_{device.get('serial_number', '')}_session",
            daemon=True,
        )
        self._thread.start()

    def _run(self) -> None:
        try:
            self.streamer.run_session()
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.debug("Recording session ended with an error: %s", err)
        finally:
            self._ended.set()

    @property
    def alive(self) -> bool:
        """Whether the session still runs."""
        return not self._ended.is_set()

    def wait_login(self, timeout: float, stop: threading.Event) -> bool:
        """Wait for the camera to accept the login; False if it did not."""
        deadline = time.monotonic() + timeout
        while not self._logged_in.wait(0.25):
            if self._ended.is_set() or stop.is_set() or time.monotonic() > deadline:
                return False
        return True

    def request_stop(self) -> None:
        """Ask the session to end, without waiting."""
        self.streamer.request_stop()

    def close(self, timeout: float = SESSION_CLOSE_TIMEOUT) -> None:
        """End the session and wait, bounded, until the camera is free."""
        self.streamer.request_stop()
        if self._thread is not threading.current_thread():
            self._ended.wait(timeout)


@dataclass
class _Event:
    when: datetime  # camera local time, naive
    done: bool = False


class CameraJob:
    """Downloads the recordings of one camera, in one thread and session."""

    def __init__(
        self,
        manager: RecordingManager,
        serial_number: str,
        *,
        events: Iterable[datetime] = (),
        backfill_days: Iterable[date] = (),
        previous: CameraJob | None = None,
    ) -> None:
        self._manager = manager
        self.serial_number = serial_number
        self._previous = previous
        self._lock = threading.Lock()
        self._events = [_Event(when) for when in events]
        self._backfill_days = set(backfill_days)
        self._started = self._last_push = time.monotonic()
        self._finished = False
        self._session_lock = threading.Lock()
        self._own: _OwnSession | None = None
        self._sink: Callable[[StreamFrame], None] | None = None
        self.failures = 0
        self.saved = 0
        self.timed_out = False
        # Event recordings too long to play on live view's session.
        self._postponed: set[Recording] = set()
        # The start of the card's newest recording, as last listed.
        self._newest: datetime | None = None
        # The own session whose playback was left at the card's end.
        self._parked: _OwnSession | None = None
        # Why saving stopped for now, e.g. too little free space.
        self._halt: str | None = None
        self._thread = threading.Thread(
            target=self._run, name=f"cloudedge_recordings_{serial_number}", daemon=True
        )

    # -- control, from other threads ------------------------------------------

    def start(self) -> None:
        """Start the job's thread."""
        self._thread.start()

    def join(self, timeout: float) -> None:
        """Wait, bounded, for the job's thread to end."""
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    def add_event(self, when: datetime) -> bool:
        """Hand a push to this job; False once the job is finishing."""
        with self._lock:
            if self._finished:
                return False
            self._events.append(_Event(when))
            self._last_push = time.monotonic()
            return True

    def add_backfill(self, days: Iterable[date]) -> bool:
        """Add days to fetch; False once the job is finishing."""
        with self._lock:
            if self._finished:
                return False
            self._backfill_days.update(days)
            return True

    def release_own_session(self, timeout: float = SESSION_CLOSE_TIMEOUT) -> None:
        """End the job's own session, waiting at most ``timeout``."""
        with self._session_lock:
            own, self._own = self._own, None
        if own is not None:
            own.close(timeout)

    def request_stop(self) -> None:
        """Ask the job's own session to end, without waiting (shutdown)."""
        with self._session_lock:
            own = self._own
        if own is not None:
            own.request_stop()

    # -- the job ------------------------------------------------------------

    def _run(self) -> None:
        try:
            if self._previous is not None:
                # Its session may still be closing: never two at once.
                self._previous.join(SESSION_CLOSE_TIMEOUT + 1)
                self._previous = None
            self._work()
        except Exception:  # pylint: disable=broad-except
            _LOGGER.exception("Saving recordings of %s failed", self.serial_number)
        finally:
            # Rest the camera before its session closes: a push meanwhile
            # must not start the next job.
            self._manager.job_ending(self)
            self.release_own_session()
            self._manager.job_finished(self)

    def finish(self) -> None:
        """Take no more pushes or backfill."""
        with self._lock:
            self._finished = True

    def _pending_events(self) -> list[_Event]:
        with self._lock:
            return [event for event in self._events if not event.done]

    def _drop_events(self, pending: list[_Event], reason: str) -> None:
        _LOGGER.info(
            "No recording of %s saved for the event at %s: %s",
            self.serial_number,
            min(event.when for event in pending).strftime("%H:%M:%S"),
            reason,
        )
        with self._lock:
            for event in pending:
                event.done = True

    def _work(self) -> None:
        stop = self._manager.stop_event
        while not stop.is_set():
            if self.failures >= MAX_FAILURES_IN_A_ROW:
                return
            if time.monotonic() - self._started > MAX_JOB_SECONDS:
                self.timed_out = True
                if pending := self._pending_events():
                    self._drop_events(pending, "the camera was busy for too long")
                return
            pending = self._pending_events()
            if pending:
                with self._lock:
                    expired = time.monotonic() - self._last_push > EVENT_WINDOW
                if expired:
                    self._drop_events(pending, "the camera listed none in time")
                    continue
                if self._step(pending):
                    stop.wait(POLL_INTERVAL)
                continue
            with self._lock:
                days = sorted(self._backfill_days, reverse=True)
                self._backfill_days.clear()
                if not days and not any(not event.done for event in self._events):
                    # Decided under the lock add_event takes: no push is lost.
                    self._finished = True
                    return
            self._backfill(days)

    def _step(self, pending: list[_Event]) -> bool:
        """Look for and save the events' recordings; True to poll again."""
        earliest = min(event.when for event in pending) - CLOCK_SLACK
        days = sorted({earliest.date(), dt_util.now().date()})
        try:
            with self._sd_card(wake=False) as (sd_card, streamer, borrowed):
                try:
                    listed = [rec for day in days for rec in sd_card.recordings(day)]
                except SdCardError as err:
                    self._failed(self._unless_taken(err, streamer, borrowed))
                    return True
        except SessionUnavailable as err:
            self._failed(err)
            return True
        self._note_newest(listed)
        wanted = [rec for rec in listed if rec.end >= earliest]
        if borrowed or not self._manager.options.backfill:
            # The other clips of the day belong to the backfill, which never
            # holds up live view.
            listed = wanted
        saved: list[Recording] = []
        for recording in sorted(listed, key=lambda rec: rec.start, reverse=True):
            if self.saved >= MAX_CLIPS_PER_JOB:
                reason = f"{MAX_CLIPS_PER_JOB} recordings saved already"
                break
            if not self._save(recording):
                if not self._halt:
                    self._close_events(pending, saved)
                    return True
                reason = self._halt
                break
            # A postponed recording is not saved yet: its event stays open,
            # and it is fetched once live view ends while it is followed.
            if recording in wanted and recording not in self._postponed:
                saved.append(recording)
        else:
            self._close_events(pending, saved)
            return bool(self._pending_events())
        self._close_events(pending, saved)
        if still_open := self._pending_events():
            self._drop_events(still_open, reason)
        return False

    def _close_events(self, pending: list[_Event], saved: list[Recording]) -> None:
        """Close the events whose recording is saved.

        The event's recording starts with it, give or take the clocks. A
        recording that closed an earlier event closes no later one: motion
        again right after a clip is a new recording.
        """
        fresh = self._manager.unclaimed(self.serial_number, saved)
        closing = []
        with self._lock:
            for event in pending:
                match = [rec for rec in fresh if rec.start >= event.when - CLOCK_SLACK]
                if match:
                    event.done = True
                    closing.extend(match)
        self._manager.claim(self.serial_number, closing)

    def _backfill(self, days: list[date]) -> None:
        for day in days:
            if self._manager.stop_event.is_set() or self.saved >= MAX_CLIPS_PER_JOB:
                return
            try:
                if self._manager.live_starting(self.serial_number):
                    raise SessionEnded("live view runs")
                with self._sd_card(wake=True) as (sd_card, streamer, borrowed):
                    if borrowed:
                        raise SessionEnded("live view runs")
                    try:
                        recordings = sd_card.recordings(day)
                    except SdCardError as err:
                        self._failed(self._unless_taken(err, streamer, borrowed))
                        return
            except SessionUnavailable as err:
                if isinstance(err, SessionEnded):
                    _LOGGER.info(
                        "Fetching older recordings of %s is skipped while live "
                        "view runs; the next backfill or sync fetches them",
                        self.serial_number,
                    )
                self._failed(err)
                return
            self._note_newest(recordings)
            for recording in sorted(recordings, key=lambda rec: rec.start, reverse=True):
                if self.saved >= MAX_CLIPS_PER_JOB or not self._save(recording):
                    return

    def _note_newest(self, listed: list[Recording]) -> None:
        """Remember the card's newest recording seen so far."""
        starts = [rec.start for rec in listed]
        if self._newest is not None:
            starts.append(self._newest)
        if starts:
            self._newest = max(starts)

    def _unless_taken(self, err: Exception, streamer: Any, borrowed: bool) -> Exception:
        """``err``, or SessionEnded if live view took the session meanwhile."""
        if borrowed:
            gone = not self._manager.lends(self.serial_number, streamer)
        else:
            with self._session_lock:
                own = self._own
            # Released for live view; a session that died by itself counts.
            gone = own is None or own.streamer is not streamer
        return SessionEnded(f"the session ended: {err}") if gone else err

    def _failed(self, err: Exception) -> None:
        if isinstance(err, SessionEnded):
            _LOGGER.debug("Recordings of %s: %s", self.serial_number, err)
            return
        self.failures += 1
        _LOGGER.debug(
            "Recordings of %s failed (%d in a row): %s",
            self.serial_number,
            self.failures,
            err,
        )

    # -- session ----------------------------------------------------------------

    def _on_frame(self, frame: StreamFrame) -> None:
        sink = self._sink
        if sink is not None:
            sink(frame)

    @contextmanager
    def _sd_card(self, *, wake: bool) -> Iterator[tuple[SdCard, Any, bool]]:
        """Borrow live view only for the duration of one listing or playback."""
        # Each access to self._on_frame creates a new bound method. The bridge
        # checks identity so a late release cannot detach another job's sink.
        on_frame = self._on_frame
        streamer, borrowed = self._streamer(wake=wake, on_frame=on_frame)
        try:
            if borrowed:
                self.release_own_session()
            device = self._manager.device(self.serial_number) or {}
            yield SdCard(streamer, device.get("host_key", "")), streamer, borrowed
        finally:
            if borrowed:
                self._manager.end_loan(self.serial_number, on_frame)

    def _streamer(
        self, *, wake: bool, on_frame: Callable[[StreamFrame], None]
    ) -> tuple[Any, bool]:
        """Return a logged-in streamer, live view's (borrowed) or the job's own."""
        manager = self._manager
        deadline = time.monotonic() + LIVE_LOGIN_WAIT
        while True:
            if manager.stop_event.is_set():
                raise SessionUnavailable("stopping")
            live = manager.live_streamer(self.serial_number, on_frame)
            if live is not None:
                return live, True
            with self._session_lock:
                own = self._own
                if own is not None and own.alive:
                    return own.streamer, False
                if not manager.live_starting(self.serial_number):
                    break
            # Live view is connecting: its session will be ours too.
            if time.monotonic() > deadline:
                raise SessionEnded("live view did not log in")
            manager.stop_event.wait(0.5)
        return self._open_own(wake=wake), False

    def _open_own(self, *, wake: bool) -> Any:
        manager = self._manager
        client = manager.client
        device = manager.device(self.serial_number)
        if client is None or device is None:
            raise SessionUnavailable("camera unknown")
        if wake:
            manager.wake(self.serial_number, device)
        self.release_own_session()  # a session that ended on its own
        with self._session_lock:
            # Checked under the lock live view and shutdown take to end it.
            if manager.stop_event.is_set():
                raise SessionUnavailable("stopping")
            if manager.live_starting(self.serial_number):
                raise SessionEnded("live view is starting")
            try:
                own = self._own = _OwnSession(
                    client,
                    device,
                    manager.video_password(self.serial_number),
                    self._on_frame,
                )
            except Exception as err:  # pylint: disable=broad-except
                raise SessionUnavailable(f"could not open a P2P session: {err}") from err
        if not own.wait_login(LOGIN_TIMEOUT, manager.stop_event):
            with self._session_lock:
                taken = self._own is not own
            self.release_own_session()
            if taken:
                raise SessionEnded("live view took over during the login")
            raise SessionUnavailable("the camera did not answer the P2P login")
        return own.streamer

    # -- one recording ---------------------------------------------------------

    def _save(self, recording: Recording) -> bool:
        """Save one recording unless it exists; False when the session failed."""
        manager = self._manager
        device = manager.device(self.serial_number) or {}
        folder = camera_folder(device, self.serial_number)
        target = clip_path(manager.options.path, folder, recording)
        if os.path.exists(target) or recording.duration < MIN_RECORDING:
            return True
        self._halt = None
        if not manager.keeps(recording):
            return True  # cleanup would delete it right away
        if not manager.has_free_space():
            self._halt = "too little free space"
            return False
        writer = ClipWriter(
            int(recording.duration.total_seconds() * 1000),
            audio=manager.options.audio,
        )
        try:
            if not self._play(recording, writer):
                self._postponed.add(recording)
                return True
            self._postponed.discard(recording)
        except (SessionUnavailable, SdCardError) as err:
            self._failed(err)
            return False
        if not writer.covers(CLIP_COMPLETE_TOLERANCE_MS):
            # A stalled, cut or lossy playback: a fetch later gets it whole.
            self._failed(SdCardError(f"incomplete playback of {recording.start}"))
            return False
        try:
            writer.write(target, thumbnail_path(target))
        except ClipError as err:
            _LOGGER.warning("Could not save a recording of %s: %s", self.serial_number, err)
            return True
        self.failures = 0
        if not manager.recording_saved(self.serial_number, device, recording, target):
            # Deleted at once by the size limit: older ones would be too.
            self._halt = "the size limit leaves no room for it"
            return False
        self.saved += 1
        return True

    def _play(self, recording: Recording, writer: ClipWriter) -> bool:
        """Play a recording into ``writer``; False when it has to wait."""
        with self._sd_card(wake=False) as (sd_card, streamer, borrowed):
            if borrowed and (
                recording.duration > MAX_BORROWED_RECORDING
                or self._manager.live_spent(self.serial_number, streamer)
            ):
                return False
            self._play_clip(recording, writer, sd_card, streamer, borrowed)
            return True

    def _play_clip(
        self,
        recording: Recording,
        writer: ClipWriter,
        sd_card: SdCard,
        streamer: Any,
        borrowed: bool,
    ) -> None:
        """Play a clip and restore live view before releasing the callback."""
        own = None if borrowed else self._own
        # Stopped at the card's end, the camera ignores the next start: a
        # playback parked there moves on with a seek instead.
        parked = own is not None and self._parked is own
        self._parked = None
        at_card_end = recording.start == self._newest

        def session_alive() -> bool:
            if borrowed:
                return self._manager.lends(self.serial_number, streamer)
            return own is not None and own.alive and self._own is own

        self._sink = writer.on_frame
        played = False
        try:
            try:
                if parked:
                    sd_card.seek(recording.start)
                else:
                    sd_card.start_playback(recording.start)
            except SdCardError as err:
                # A lost acknowledgement: the first frame confirms the start.
                if not writer.has_video:
                    if not session_alive():
                        raise SessionEnded("the session ended during playback") from err
                    raise
                # The library undoes the pause of an unanswered start.
                try:
                    streamer.pause_live()
                except ConnectionError as err:
                    raise SessionEnded("the session ended during playback") from err
            limit = recording.duration.total_seconds() + CLIP_MARGIN
            deadline = time.monotonic() + limit
            while not writer.done.wait(0.25):
                if self._manager.stop_event.is_set():
                    raise SessionUnavailable("stopping")
                if not session_alive():
                    raise SessionEnded("the session ended during playback")
                if writer.reached_end() and (
                    time.monotonic() - writer.last_frame_at > QUIET_AFTER_END
                ):
                    break  # the card's newest recording: no next one ends it
                if time.monotonic() > deadline:
                    break  # stalled: covers() tells
            played = True
        finally:
            self._sink = None
            if played and not borrowed and at_card_end and session_alive():
                self._parked = own  # closing the session ends it
            elif session_alive():
                try:
                    sd_card.stop_playback()
                except SdCardError:
                    pass
                if borrowed:
                    if played and at_card_end:
                        self._manager.spend_live(self.serial_number, streamer)
                    try:
                        # Live view's viewers get their picture back.
                        streamer.resume_live()
                    except ConnectionError:
                        pass  # the session ended meanwhile


class RecordingManager:
    """Saves the SD card recordings of one config entry's cameras."""

    def __init__(
        self,
        hass: HomeAssistant,
        coordinator: CloudEdgeCoordinator,
        options: RecordingOptions,
    ) -> None:
        self.hass = hass
        self._coordinator = coordinator
        self.options = options
        self.stop_event = threading.Event()
        self._lock = threading.Lock()
        self._jobs: dict[str, CameraJob] = {}
        self._cooldown_until: dict[str, float] = {}
        self._cooldowns: dict[str, float] = {}
        # Per camera: recordings that closed an event, and when.
        self._claimed: dict[str, dict[Recording, float]] = {}
        # Per camera: live view's session after a playback stopped at the
        # card's end; it plays nothing more.
        self._spent_live: dict[str, Any] = {}
        self._unsubs: list[CALLBACK_TYPE] = []
        # None until checked: a reload must clear an issue of the last run.
        self._low_space: bool | None = None
        self._storage_lock = threading.Lock()

    # -- lifecycle ------------------------------------------------------------

    @callback
    def async_start(self) -> None:
        """Schedule the backfill and check the folder; clear stale issues."""
        if not self.options.enabled:
            ir.async_delete_issue(self.hass, DOMAIN, self._low_space_issue_id)
            return
        if self.options.backfill and self.options.backfill_interval_hours > 0:
            self._unsubs.append(
                async_track_time_interval(
                    self.hass,
                    self._async_scheduled_backfill,
                    timedelta(hours=self.options.backfill_interval_hours),
                    name="CloudEdge recordings backfill",
                )
            )
        # Retention also applies while no clip is saved.
        self._unsubs.append(
            async_track_time_interval(
                self.hass,
                self._async_check_storage,
                timedelta(days=1),
                name="CloudEdge recordings cleanup",
            )
        )
        self.hass.async_create_background_task(
            self._async_check_storage(), "cloudedge_recordings_storage"
        )

    async def _async_check_storage(self, _now: datetime | None = None) -> None:
        await self.hass.async_add_executor_job(self._check_storage)

    async def async_stop(self) -> None:
        """End every job and its session, bounded."""
        self.stop_event.set()
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        with self._lock:
            jobs = list(self._jobs.values())
        await self.hass.async_add_executor_job(self._join, jobs)

    @staticmethod
    def _join(jobs: list[CameraJob]) -> None:
        for job in jobs:
            job.request_stop()
        deadline = time.monotonic() + SESSION_CLOSE_TIMEOUT
        for job in jobs:
            job.join(max(0.0, deadline - time.monotonic()))

    # -- triggers -------------------------------------------------------------

    @callback
    def async_on_push(self, serial_number: str) -> None:
        """A motion or person push: save the recording of this event."""
        if not self.options.enabled or self.stop_event.is_set():
            return
        if not self._plays_recordings(serial_number):
            return
        # Camera clocks run in local time.
        when = dt_util.now().replace(tzinfo=None)
        with self._lock:
            job = self._jobs.get(serial_number)
            if job is not None and job.add_event(when):
                return
            if time.monotonic() < self._cooldown_until.get(serial_number, 0.0):
                _LOGGER.debug("Recordings of %s rest after failures", serial_number)
                return
            job = self._jobs[serial_number] = CameraJob(
                self, serial_number, events=[when], previous=job
            )
        job.start()

    def sync(self, serial_numbers: Iterable[str] | None = None, days: int = 1) -> int:
        """Fetch the missing recordings of the last ``days`` days.

        Thread-safe. Returns the number of cameras whose job was started or
        extended; the recordings arrive as events.
        """
        if self.stop_event.is_set():
            return 0
        days = max(1, min(days, self.options.backfill_days))
        today = dt_util.now().date()
        wanted = [today - timedelta(days=offset) for offset in range(days)]
        started = 0
        for serial_number in serial_numbers or list(self._coordinator.data or {}):
            if not self._plays_recordings(serial_number):
                continue
            with self._lock:
                job = self._jobs.get(serial_number)
                if job is not None and job.add_backfill(wanted):
                    job = None
                else:
                    job = self._jobs[serial_number] = CameraJob(
                        self, serial_number, backfill_days=wanted, previous=job
                    )
            if job is not None:
                job.start()
            started += 1
        return started

    async def _async_scheduled_backfill(self, _now: datetime) -> None:
        await self.hass.async_add_executor_job(
            self.sync, None, self.options.backfill_days
        )

    def job_ending(self, job: CameraJob) -> None:
        """Finish a job; rest the camera if the job gave up or ran too long."""
        serial_number = job.serial_number
        cooldown = None
        with self._lock:
            job.finish()
            if job.failures >= MAX_FAILURES_IN_A_ROW:
                cooldown = min(
                    self._cooldowns.get(serial_number, FAILURE_COOLDOWN / 2) * 2,
                    MAX_FAILURE_COOLDOWN,
                )
                self._cooldowns[serial_number] = cooldown
                self._cooldown_until[serial_number] = time.monotonic() + cooldown
            elif job.saved:
                self._cooldowns.pop(serial_number, None)
            if job.timed_out:
                self._cooldown_until[serial_number] = max(
                    self._cooldown_until.get(serial_number, 0.0),
                    time.monotonic() + REST_AFTER_JOB_LIMIT,
                )
        if cooldown is not None:
            _LOGGER.warning(
                "Saving recordings of %s failed %d times in a row; trying again "
                "on a push after %.0f s. If a video password is set in the app, "
                "enter it in the options",
                (self.device(serial_number) or {}).get("name", serial_number),
                job.failures,
                cooldown,
            )

    def job_finished(self, job: CameraJob) -> None:
        """Forget a job whose session has closed."""
        with self._lock:
            if self._jobs.get(job.serial_number) is job:
                del self._jobs[job.serial_number]

    def is_busy(self, serial_number: str) -> bool:
        """Whether a download keeps the camera awake."""
        with self._lock:
            return serial_number in self._jobs

    # -- live view ------------------------------------------------------------

    def release_session(self, serial_number: str) -> None:
        """Live view is about to open a session: end a recording session.

        Called from the stream worker before it creates its streamer.
        """
        with self._lock:
            job = self._jobs.get(serial_number)
        if job is not None:
            _LOGGER.debug("Live view takes over %s from recordings", serial_number)
            job.release_own_session(HANDOVER_CLOSE_TIMEOUT)

    def live_streamer(
        self, serial_number: str, on_frame: Callable[[StreamFrame], None]
    ) -> Any:
        """Borrow the camera's logged-in live session, or None."""
        return self._coordinator.recording_live_streamer(serial_number, on_frame)

    def lends(self, serial_number: str, streamer: Any) -> bool:
        """Whether live view still lends ``streamer``."""
        return self._coordinator.recording_lends(serial_number, streamer)

    def end_loan(
        self, serial_number: str, on_frame: Callable[[StreamFrame], None]
    ) -> None:
        """Stop receiving the borrowed session's frames."""
        self._coordinator.recording_end_loan(serial_number, on_frame)

    def live_spent(self, serial_number: str, streamer: Any) -> bool:
        """Whether live view's ``streamer`` stopped at the card's end."""
        with self._lock:
            return self._spent_live.get(serial_number) is streamer

    def spend_live(self, serial_number: str, streamer: Any) -> None:
        """Remember that ``streamer`` plays no more recordings."""
        with self._lock:
            self._spent_live[serial_number] = streamer

    def live_starting(self, serial_number: str) -> bool:
        """Whether live view runs or is connecting."""
        return self._coordinator.is_device_streaming(serial_number)

    # -- events -------------------------------------------------------------------

    def unclaimed(
        self, serial_number: str, recordings: Iterable[Recording]
    ) -> list[Recording]:
        """The recordings that have closed no event yet."""
        with self._lock:
            claimed = self._claimed.get(serial_number, {})
            return [rec for rec in recordings if rec not in claimed]

    def claim(self, serial_number: str, recordings: Iterable[Recording]) -> None:
        """Remember recordings that closed an event."""
        now = time.monotonic()
        with self._lock:
            claimed = self._claimed.setdefault(serial_number, {})
            for rec in [rec for rec, when in claimed.items() if now - when > CLAIM_MEMORY]:
                del claimed[rec]
            claimed.update(dict.fromkeys(recordings, now))

    # -- camera access ----------------------------------------------------------

    @property
    def client(self) -> Any:
        """The account's pycloudedge client."""
        return self._coordinator.client

    def device(self, serial_number: str) -> dict[str, Any] | None:
        """The latest known device dict."""
        return (self._coordinator.data or {}).get(serial_number)

    def video_password(self, serial_number: str) -> str | None:
        """The camera's video password, if one was entered."""
        return self._coordinator.video_password(serial_number)

    def wake(self, serial_number: str, device: dict[str, Any]) -> None:
        """Wake a sleeping camera for the backfill (a push needs no wake)."""
        client = self.client
        if client is None or not hasattr(client, "wake_device"):
            return
        try:
            if client.get_device_online_status(serial_number) == "online":
                return
            client.wake_device(serial_number, device.get("device_id"))
            client.wait_for_online(serial_number, timeout=20.0, poll_interval=2.0)
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.debug("Waking %s for recordings failed: %s", serial_number, err)

    def _plays_recordings(self, serial_number: str) -> bool:
        """Whether to ask a device at all: older cameras cannot answer."""
        device = self.device(serial_number)
        return is_camera_device(device) and not uses_ppcs(device)

    # -- storage --------------------------------------------------------------

    @property
    def _low_space_issue_id(self) -> str:
        return f"{LOW_DISK_SPACE_ISSUE}_{self._coordinator.config_entry.entry_id}"

    def keeps(self, recording: Recording) -> bool:
        """Whether cleanup keeps ``recording``: no download to delete."""
        days = self.options.retention_days
        if days > 0 and recording.start.date() < dt_util.now().date() - timedelta(
            days=days - 1
        ):
            return False
        with self._storage_lock:
            return size_limit_keeps(self.options.path, recording, self.options.max_bytes)

    def _check_storage(self) -> None:
        self.has_free_space()
        self._cleanup()

    def has_free_space(self) -> bool:
        """False, with a repair issue, while free space is below the minimum."""
        free = free_bytes(self.options.path)
        low = free is not None and free < self.options.min_free_bytes
        with self._lock:
            changed, self._low_space = low != self._low_space, low
        if not changed:
            return not low
        if low:
            _LOGGER.warning(
                "Free space for CloudEdge recordings is below %d MB; downloads paused",
                self.options.min_free_mb,
            )
            ir.create_issue(
                self.hass,
                DOMAIN,
                self._low_space_issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=LOW_DISK_SPACE_ISSUE,
                translation_placeholders={
                    "path": self.options.path,
                    "min_free_mb": str(self.options.min_free_mb),
                },
                data={"entry_id": self._coordinator.config_entry.entry_id},
            )
        else:
            ir.delete_issue(self.hass, DOMAIN, self._low_space_issue_id)
        return not low

    def _cleanup(self) -> int:
        with self._storage_lock:
            removed = cleanup(
                self.options.path,
                self.options.retention_days,
                self.options.max_bytes,
                dt_util.now().date(),
            )
        if removed:
            _LOGGER.info("Deleted %d old CloudEdge recordings", removed)
        return removed

    def recording_saved(
        self,
        serial_number: str,
        device: dict[str, Any],
        recording: Recording,
        path: str,
    ) -> bool:
        """Clean up, then announce the saved clip (from the job thread).

        False if the size limit deleted it right away.
        """
        self._cleanup()
        if not os.path.exists(path):
            _LOGGER.info(
                "The recording of %s from %s does not fit the size limit",
                device.get("name", serial_number),
                recording.start.strftime("%Y-%m-%d %H:%M:%S"),
            )
            return False
        tz = dt_util.get_default_time_zone()
        thumbnail = thumbnail_path(path)
        info = {
            "serial_number": serial_number,
            "device_name": device.get("name", serial_number),
            "path": path,
            "media_content_id": media_content_id(self.hass, path),
            "thumbnail_path": thumbnail if os.path.exists(thumbnail) else None,
            "start": recording.start.replace(tzinfo=tz).isoformat(),
            "end": recording.end.replace(tzinfo=tz).isoformat(),
            "duration": recording.duration.total_seconds(),
        }
        _LOGGER.info(
            "Saved the recording of %s from %s",
            info["device_name"],
            recording.start.strftime("%Y-%m-%d %H:%M:%S"),
        )
        self.hass.bus.fire(EVENT_RECORDING_SAVED, info)
        return True
