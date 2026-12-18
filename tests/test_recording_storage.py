"""Saved recordings: file layout, retention, maximum size and free space."""
import os
from datetime import date, datetime

import pytest

pytest.importorskip("homeassistant")

from cloudedge.p2p.sd_card import Recording

from custom_components.cloudedge.recording_storage import (
    cleanup,
    clip_path,
    free_bytes,
    thumbnail_path,
)

TODAY = date(2026, 12, 18)


def save(root, camera, stamp, size=100):
    """Write a clip and its thumbnail as the job would; return the MP4 path."""
    start = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    path = clip_path(str(root), camera, Recording(start, start))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    for file, length in ((path, size), (thumbnail_path(path), 10)):
        with open(file, "wb") as handle:
            handle.write(b"x" * length)
    return path


def test_a_clip_is_named_after_its_start_in_a_day_folder(tmp_path):
    start = datetime(2026, 12, 18, 7, 20, 5)

    path = clip_path("/media/cloudedge", "garden", Recording(start, start))

    assert path == "/media/cloudedge/garden/2026-12-18/2026-12-18_07-20-05.mp4"
    assert thumbnail_path(path).endswith("2026-12-18_07-20-05.jpg")


def test_retention_deletes_whole_days_and_keeps_foreign_files(tmp_path):
    old = save(tmp_path, "garden", "2026-12-10 08:00:00")
    kept = save(tmp_path, "garden", "2026-12-12 08:00:00")
    foreign = os.path.join(os.path.dirname(old), "notes.txt")
    with open(foreign, "w") as handle:
        handle.write("mine")

    removed = cleanup(str(tmp_path), retention_days=7, max_bytes=0, today=TODAY)

    assert removed == 1
    assert not os.path.exists(old) and not os.path.exists(thumbnail_path(old))
    assert os.path.exists(kept)
    # The day folder still holds a file that is not ours, so it stays.
    assert os.path.exists(foreign)


def test_the_size_limit_deletes_the_oldest_clips_of_all_cameras_first(tmp_path):
    oldest = save(tmp_path, "kitchen", "2026-12-17 06:00:00")
    middle = save(tmp_path, "garden", "2026-12-17 07:00:00")
    newest = save(tmp_path, "kitchen", "2026-12-18 06:00:00")

    # Each clip is 110 bytes with its thumbnail: room for two.
    removed = cleanup(str(tmp_path), retention_days=0, max_bytes=220, today=TODAY)

    assert removed == 1
    assert not os.path.exists(oldest)
    assert os.path.exists(middle) and os.path.exists(newest)
    # An emptied day folder goes too.
    assert not os.path.exists(os.path.dirname(oldest))


def test_without_limits_nothing_is_deleted(tmp_path):
    clip = save(tmp_path, "garden", "2020-01-01 00:00:00")

    assert cleanup(str(tmp_path), retention_days=0, max_bytes=0, today=TODAY) == 0
    assert os.path.exists(clip)


def test_free_space_is_read_from_the_nearest_existing_folder(tmp_path):
    assert free_bytes(str(tmp_path / "not" / "yet" / "there")) > 0


def test_a_half_written_file_of_an_old_day_is_cleaned_up_too(tmp_path):
    clip = save(tmp_path, "garden", "2026-12-01 08:00:00")
    os.rename(clip, clip + ".part")
    os.utime(clip + ".part", (0, 0))  # left behind long ago

    assert cleanup(str(tmp_path), retention_days=7, max_bytes=0, today=TODAY) == 1
    assert not os.path.exists(os.path.dirname(clip))


def test_a_folder_vanishing_during_cleanup_is_no_error(tmp_path, monkeypatch):
    save(tmp_path, "garden", "2026-12-01 08:00:00")
    real_scandir = os.scandir

    def scandir(path):
        if str(path).endswith("2026-12-01"):
            raise FileNotFoundError(path)
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", scandir)

    assert cleanup(str(tmp_path), retention_days=7, max_bytes=0, today=TODAY) == 0


def test_a_file_being_written_is_not_deleted_by_the_size_limit(tmp_path):
    clip = save(tmp_path, "garden", "2026-12-18 08:00:00")
    os.rename(clip, clip + ".part")  # FFmpeg writes it right now
    save(tmp_path, "kitchen", "2026-12-18 09:00:00")

    cleanup(str(tmp_path), retention_days=0, max_bytes=1, today=TODAY)

    assert os.path.exists(clip + ".part")

