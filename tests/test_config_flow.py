"""Config flow regressions: validation outcomes and reauth targeting."""
import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest

pytest.importorskip("homeassistant")

from custom_components.cloudedge.config_flow import (
    ConfigFlow,
    CannotConnect,
    InvalidAuth,
)
from custom_components.cloudedge.const import DOMAIN


USER_INPUT = {
    "username": "user@example.test",
    "password": "password",
    "country_code": "IT",
    "phone_code": "+39",
    "refresh_interval": 5,
}


def make_hass():
    hass = Mock()
    hass.config_entries = Mock()
    hass.config_entries.async_entries = Mock(return_value=[])
    hass.config_entries.async_get_entry = Mock(return_value=None)
    hass.config_entries.async_update_entry = Mock()
    hass.config_entries.async_reload = AsyncMock()
    hass.config_entries.flow = Mock()
    hass.config_entries.flow.async_progress_by_handler = Mock(return_value=[])
    hass.config_entries.flow.async_abort = Mock()
    hass.config_entries.async_entry_for_domain_unique_id = Mock(return_value=None)
    hass.config_entries.async_schedule_reload = Mock()
    return hass


def make_flow(hass, source="user"):
    flow = ConfigFlow()
    flow.hass = hass
    flow.context = {"source": source}
    return flow


def test_invalid_credentials_show_the_auth_error():
    async def run():
        flow = make_flow(make_hass())
        with patch(
            "custom_components.cloudedge.config_flow.validate_input",
            AsyncMock(side_effect=InvalidAuth("bad credentials")),
        ):
            result = await flow.async_step_user(dict(USER_INPUT))
        assert result["type"] == "form"
        assert result["errors"] == {"base": "invalid_auth"}

    asyncio.run(run())


def test_network_failure_shows_cannot_connect():
    async def run():
        flow = make_flow(make_hass())
        with patch(
            "custom_components.cloudedge.config_flow.validate_input",
            AsyncMock(side_effect=CannotConnect("unreachable")),
        ):
            result = await flow.async_step_user(dict(USER_INPUT))
        assert result["type"] == "form"
        assert result["errors"] == {"base": "cannot_connect"}

    asyncio.run(run())


def test_unexpected_failure_shows_unknown_error():
    async def run():
        flow = make_flow(make_hass())
        with patch(
            "custom_components.cloudedge.config_flow.validate_input",
            AsyncMock(side_effect=RuntimeError("boom")),
        ):
            result = await flow.async_step_user(dict(USER_INPUT))
        assert result["errors"] == {"base": "unknown"}

    asyncio.run(run())


def test_successful_validation_creates_the_entry_with_the_username_title():
    async def run():
        flow = make_flow(make_hass())
        with patch(
            "custom_components.cloudedge.config_flow.validate_input",
            AsyncMock(return_value={"title": "CloudEdge (user@example.test)", "device_count": 2}),
        ):
            result = await flow.async_step_user(dict(USER_INPUT))
        assert result["type"] == "create_entry"
        assert result["title"] == "CloudEdge (user@example.test)"
        assert result["data"] == USER_INPUT

    asyncio.run(run())


def test_duplicate_account_aborts_before_validating():
    """A validation login kills the active vendor session (one session per
    account): it must not even start when the account is already set up."""
    async def run():
        from homeassistant.data_entry_flow import AbortFlow

        hass = make_hass()
        existing = Mock(
            entry_id="e1",
            domain=DOMAIN,
            unique_id="user@example.test",
            data={"username": "user@example.test"},
        )
        hass.config_entries.async_entries = Mock(return_value=[existing])
        # A real hass resolves the duplicate through this lookup; the flow
        # manager converts the AbortFlow into an abort result.
        hass.config_entries.async_entry_for_domain_unique_id = Mock(
            return_value=existing
        )
        flow = make_flow(hass)
        with patch(
            "custom_components.cloudedge.config_flow.validate_input",
            AsyncMock(),
        ) as validate:
            with pytest.raises(AbortFlow, match="already_configured"):
                await flow.async_step_user(dict(USER_INPUT))
        # The duplicate check aborted before any validation login, which
        # would have killed the active vendor session.
        validate.assert_not_awaited()

    asyncio.run(run())


def test_reauth_updates_only_the_entry_that_triggered_it():
    async def run():
        hass = make_hass()
        entry = Mock(entry_id="e1", data=dict(USER_INPUT))
        hass.config_entries.async_get_entry = Mock(return_value=entry)
        flow = make_flow(hass, source="reauth")
        flow.context = {"source": "reauth", "entry_id": "e1"}

        step = await flow.async_step_reauth(dict(USER_INPUT))
        assert step["type"] == "form"
        assert step["step_id"] == "reauth_confirm"

        with patch(
            "custom_components.cloudedge.config_flow.validate_input",
            AsyncMock(return_value={"title": "ok", "device_count": 1}),
        ):
            result = await flow.async_step_reauth_confirm({"password": "new-password"})

        assert result["type"] == "abort"
        assert result["reason"] == "reauth_successful"
        # Only the password changed; everything else came from the entry.
        updated = hass.config_entries.async_update_entry.call_args.kwargs["data"]
        assert updated["password"] == "new-password"
        assert updated["username"] == USER_INPUT["username"]
        hass.config_entries.async_reload.assert_awaited_once_with("e1")

    asyncio.run(run())


def test_reauth_with_bad_credentials_keeps_the_form_open():
    async def run():
        hass = make_hass()
        entry = Mock(entry_id="e1", data=dict(USER_INPUT))
        hass.config_entries.async_get_entry = Mock(return_value=entry)
        flow = make_flow(hass, source="reauth")
        flow.context = {"source": "reauth", "entry_id": "e1"}
        await flow.async_step_reauth(dict(USER_INPUT))

        with patch(
            "custom_components.cloudedge.config_flow.validate_input",
            AsyncMock(side_effect=InvalidAuth("nope")),
        ):
            result = await flow.async_step_reauth_confirm({"password": "wrong"})
        assert result["type"] == "form"
        assert result["errors"] == {"base": "invalid_auth"}
        hass.config_entries.async_update_entry.assert_not_called()

    asyncio.run(run())


def test_username_is_used_and_stored_without_surrounding_spaces():
    # A pasted address often carries a space, which the library rejects
    # as an invalid email before logging in (C29).
    async def run():
        hass = make_hass()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))
        flow = make_flow(hass)
        with patch("cloudedge.CloudEdgeClient") as client_type:
            client_type.return_value.authenticate.return_value = True
            client_type.return_value.get_all_devices.return_value = []
            result = await flow.async_step_user(
                {**USER_INPUT, "username": " user@example.test  "}
            )
        assert client_type.call_args.kwargs["username"] == "user@example.test"
        assert result["type"] == "create_entry"
        assert result["data"] == USER_INPUT
        assert result["title"] == "CloudEdge (user@example.test)"
        assert flow.unique_id == "user@example.test"

    asyncio.run(run())


def test_username_that_is_not_an_email_is_reported_on_its_field(caplog):
    # The library refuses it before any request: not a connection failure,
    # and nothing worth a logged traceback (C29).
    async def run():
        hass = make_hass()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))
        flow = make_flow(hass)
        result = await flow.async_step_user({**USER_INPUT, "username": "user"})
        assert result["type"] == "form"
        assert result["errors"] == {"username": "invalid_email"}

    asyncio.run(run())
    assert not [record for record in caplog.records if record.levelname == "ERROR"]


def test_validation_counts_devices_without_pinging_them():
    # Validation only needs the device count; the default client also read
    # each device's configuration and pinged it on the local network.
    from custom_components.cloudedge.config_flow import validate_input

    async def run():
        hass = make_hass()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))
        with patch("cloudedge.CloudEdgeClient") as client_type:
            client = client_type.return_value
            client.authenticate.return_value = True
            client.get_all_devices.return_value = [{"name": "A"}, {"name": "B"}]
            info = await validate_input(hass, dict(USER_INPUT))
        assert info["device_count"] == 2
        assert client_type.call_args.kwargs["enable_network_ping"] is False

    asyncio.run(run())


@pytest.mark.parametrize("code", [1018, "1017"])
def test_account_rejection_points_to_app_and_country_for_setup_and_reauth(code):
    from cloudedge.exceptions import AuthenticationError

    async def run():
        hass = make_hass()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn: fn())
        data = {**USER_INPUT, "country_code": "BR", "phone_code": "+55"}
        flow = make_flow(hass)
        with patch("cloudedge.CloudEdgeClient") as client:
            client.return_value.authenticate.side_effect = AuthenticationError(
                "Unknown error", details={"error_code": code}
            )
            result = await flow.async_step_user(data)
            assert result["errors"] == {"base": "account_rejected"}
            assert client.call_args.kwargs["phone_code"] == "+55"
            assert "app_profile" not in client.call_args.kwargs
            flow._reauth_entry = Mock(data=data)
            result = await flow.async_step_reauth_confirm({"password": "new"})
            assert result["errors"] == {"base": "account_rejected"}
        hass.config_entries.async_update_entry.assert_not_called()
    asyncio.run(run())


def test_custom_profile_validation_and_storage():
    from types import SimpleNamespace
    from custom_components.cloudedge.config_flow import STEP_USER_DATA_SCHEMA

    async def run():
        hass = make_hass()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn: fn())
        flow = make_flow(hass)
        ids = {"source_app": "82", "partner_id": "83", "p2p_brand": "84"}
        with (
            patch("cloudedge.CloudEdgeClient") as client,
            patch("cloudedge.AppProfile", SimpleNamespace, create=True),
        ):
            client.return_value.get_all_devices.return_value = []
            for invalid in [{"source_app": "82"}, {**ids, "partner_id": "x"}]:
                result = await flow.async_step_user({**USER_INPUT, "app_profile": invalid})
                assert result["errors"] == {"base": "invalid_profile"}
            client.assert_not_called()
            data = STEP_USER_DATA_SCHEMA({**USER_INPUT, "app_profile": ids})
            result = await flow.async_step_user(data)
            assert result["data"]["app_profile"] == ids
            assert result["title"] == "Meari 82/83 (user@example.test)"
            assert client.call_args.kwargs["app_profile"].p2p_brand == "84"
            assert flow.unique_id == "user@example.test|82|83"
    asyncio.run(run())


def test_old_library_cannot_silently_use_cloudedge_for_a_custom_app(monkeypatch):
    import cloudedge

    async def run():
        hass = make_hass()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn: fn())
        flow = make_flow(hass)
        profile = {"source_app": "82", "partner_id": "83", "p2p_brand": "84"}
        monkeypatch.delattr(cloudedge, "AppProfile", raising=False)
        with patch("cloudedge.CloudEdgeClient") as client:
            result = await flow.async_step_user({**USER_INPUT, "app_profile": profile})
            assert result["errors"] == {"base": "unsupported_profile"}
            client.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("versions", [{}, {"app_version": "6.2.8", "app_version_code": "643"}])
def test_explicit_cloudedge_ids_preserve_original_entry_and_session_identity(versions):
    async def run():
        flow = make_flow(make_hass())
        ids = {"source_app": "8", "partner_id": "8", "p2p_brand": "77", **versions}
        with patch("custom_components.cloudedge.config_flow.validate_input",
                   AsyncMock(return_value={"title": "Account"})) as validate:
            result = await flow.async_step_user({**USER_INPUT, "app_profile": ids})
        assert flow.unique_id == USER_INPUT["username"]
        assert result["data"] == USER_INPUT
        validate.assert_awaited_once_with(flow.hass, USER_INPUT)

    asyncio.run(run())
