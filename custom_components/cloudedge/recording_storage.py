"""Files of saved SD card recordings: layout, clean-up and free space.

``<root>/<camera>/<YYYY-MM-DD>/<YYYY-MM-DD_HH-MM-SS>.mp4`` in camera local
time, with a JPG thumbnail of the same name next to it. Clean-up touches
only day folders and files of this layout, so other files in the folder
survive.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import time
from dataclasses import dataclass
from datetime import date, timedelta

from cloudedge.p2p.sd_card import Recording

_LOGGER = logging.getLogger(__name__)

_DAY_DIR = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Clip, thumbnail, and what an interrupted write left behind.
_CLIP_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.(mp4|jpg)(\.part)?$")
_STEM_FORMAT = "%Y-%m-%d_%H-%M-%S"
# A half-written file younger than this may still be written.
_PART_AGE = 600


def clip_path(root: str, folder: str, recording: Recording) -> str:
    """Return the MP4 path of a recording."""
    return os.path.join(
        root,
        folder,
        recording.start.strftime("%Y-%m-%d"),
        recording.start.strftime(_STEM_FORMAT) + ".mp4",
    )


def thumbnail_path(clip: str) -> str:
    """Return the JPG thumbnail path that belongs to a clip."""
    return os.path.splitext(clip)[0] + ".jpg"


@dataclass(frozen=True)
class _Clip:
    day: date
    name: str
    paths: tuple[str, ...]
    size: int


def _scan(path: str) -> list[os.DirEntry]:
    """The entries of a folder; none if it vanished or cannot be read."""
    try:
        with os.scandir(path) as entries:
            return list(entries)
    except OSError as err:
        _LOGGER.debug("Cannot read %s: %s", path, err)
        return []


def _young(entry: os.DirEntry) -> bool:
    try:
        return time.time() - entry.stat(follow_symlinks=False).st_mtime < _PART_AGE
    except OSError:
        return True


def _clips(root: str) -> list[_Clip]:
    """Every clip of the layout below ``root``, oldest first."""
    found: dict[tuple[str, str], list[os.DirEntry]] = {}
    days: dict[str, date] = {}
    for camera in _scan(root):
        if not camera.is_dir(follow_symlinks=False):
            continue
        for day in _scan(camera.path):
            if not day.is_dir(follow_symlinks=False) or not _DAY_DIR.match(day.name):
                continue
            try:
                days[day.path] = date.fromisoformat(day.name)
            except ValueError:
                continue
            for entry in _scan(day.path):
                if not entry.is_file(follow_symlinks=False) or not _CLIP_FILE.match(
                    entry.name
                ):
                    continue
                if entry.name.endswith(".part") and _young(entry):
                    continue  # being written right now
                stem = entry.name.split(".", 1)[0]
                found.setdefault((day.path, stem), []).append(entry)
    clips = []
    for (day_path, stem), entries in found.items():
        size = 0
        for entry in entries:
            try:
                size += entry.stat(follow_symlinks=False).st_size
            except OSError:
                pass
        clips.append(
            _Clip(days[day_path], stem, tuple(entry.path for entry in entries), size)
        )
    # The stem starts with date and time, so it orders clips across cameras.
    clips.sort(key=lambda clip: clip.name)
    return clips


def _remove(clip: _Clip) -> bool:
    removed = False
    for path in clip.paths:
        try:
            os.remove(path)
            removed = True
        except OSError as err:
            _LOGGER.debug("Could not delete %s: %s", path, err)
    try:
        os.rmdir(os.path.dirname(clip.paths[0]))
    except OSError:
        pass  # other clips, or files that are not ours, are still in it
    return removed


def cleanup(root: str, retention_days: int, max_bytes: int, today: date) -> int:
    """Delete clips past the retention and, oldest first, above ``max_bytes``.

    ``0`` turns either limit off. Returns the number of clips deleted.
    """
    if retention_days <= 0 and max_bytes <= 0:
        return 0
    clips = _clips(root)
    removed = 0
    if retention_days > 0:
        oldest_kept = today - timedelta(days=retention_days - 1)
        kept = []
        for clip in clips:
            if clip.day < oldest_kept:
                removed += _remove(clip)
            else:
                kept.append(clip)
        clips = kept
    if max_bytes > 0:
        total = sum(clip.size for clip in clips)
        for clip in clips:
            if total <= max_bytes:
                break
            total -= clip.size
            removed += _remove(clip)
    return removed


def size_limit_keeps(root: str, recording: Recording, max_bytes: int) -> bool:
    """Whether ``max_bytes`` keeps a new clip of ``recording``.

    Cleanup deletes the oldest clips first: in a full folder, one older
    than all of them would go right away.
    """
    if max_bytes <= 0:
        return True
    clips = _clips(root)
    if not clips:
        return True
    total = sum(clip.size for clip in clips)
    if total + total / len(clips) <= max_bytes:
        return True
    return recording.start.strftime(_STEM_FORMAT) > clips[0].name


def free_bytes(path: str) -> int | None:
    """Free space on the file system of ``path``, or None when unknown.

    ``path`` need not exist yet: its nearest existing parent counts.
    """
    path = os.path.abspath(path)
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None
