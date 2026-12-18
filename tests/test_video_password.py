"""A camera with a video password: the password reaches the session, or a repair says it is missing."""
import asyncio

import pytest

pytest.importorskip("homeassistant")

from homeassistant.helpers import issue_registry as ir

from custom_components.cloudedge import async_remove_entry

from test_coordinator import make_coordinator
from test_preload_repair import issues

PASSWORD_SET = {"216": {"name": "VIDEO_PASSWORD_SET", "value": 1}}
NO_PASSWORD = {"216": {"name": "VIDEO_PASSWORD_SET", "value": 0}}


async def coordinator_with(tmp_path, configuration, passwords=None):
    coordinator = make_coordinator(tmp_path)
    await ir.async_load(coordinator.hass)
    coordinator.config_entry.options = {"video_passwords": passwords or {}}
    coordinator.data = {
        "sn": {"name": "Garden", "type_id": 1, "configuration": configuration},
        "sn-chime": {"name": "Chime", "type_id": 999, "configuration": PASSWORD_SET},
    }
    return coordinator


def test_a_camera_with_a_password_but_none_stored_raises_a_repair(tmp_path):
    async def run():
        coordinator = await coordinator_with(tmp_path, PASSWORD_SET)

        coordinator.async_check_video_passwords()

        (issue_id, issue), = issues(coordinator.hass).items()
        assert issue_id == "video_password_missing_sn"
        assert issue.translation_key == "video_password_missing"
        assert issue.translation_placeholders == {"camera": "Garden"}
        assert coordinator.video_password("sn") is None

        # The password removed in the app: the repair goes away.
        coordinator.data["sn"]["configuration"] = NO_PASSWORD
        coordinator.async_check_video_passwords()
        assert issues(coordinator.hass) == {}

    asyncio.run(run())


def test_a_stored_password_is_used_and_raises_no_repair(tmp_path):
    async def run():
        coordinator = await coordinator_with(tmp_path, PASSWORD_SET, {"sn": "secret"})

        coordinator.async_check_video_passwords()

        assert issues(coordinator.hass) == {}
        assert coordinator.video_password("sn") == "secret"

    asyncio.run(run())


def test_removing_the_entry_drops_its_password_repairs(tmp_path):
    async def run():
        coordinator = await coordinator_with(tmp_path, PASSWORD_SET)
        coordinator.async_check_video_passwords()
        assert issues(coordinator.hass)

        await async_remove_entry(coordinator.hass, coordinator.config_entry)

        assert issues(coordinator.hass) == {}

    asyncio.run(run())


def test_a_camera_that_left_the_account_takes_its_repair_along(tmp_path):
    async def run():
        coordinator = await coordinator_with(tmp_path, PASSWORD_SET)
        coordinator.async_check_video_passwords()
        assert issues(coordinator.hass)

        coordinator.data = {}
        coordinator.async_check_video_passwords()

        assert issues(coordinator.hass) == {}

    asyncio.run(run())
