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


def test_application_dropdown_only_offers_the_supported_apps():
    from probatio import to_field_list
    import voluptuous as vol
    from homeassistant.helpers import config_validation as cv
    from custom_components.cloudedge.config_flow import STEP_USER_DATA_SCHEMA

    fields = to_field_list(STEP_USER_DATA_SCHEMA, custom_serializer=cv.custom_serializer)
    assert [field["name"] for field in fields] == ["application", *USER_INPUT]
    assert fields[0]["default"] == "cloudedge"
    selector = fields[0]["selector"]["select"]
    assert selector["mode"] == "dropdown"
    assert not selector["custom_value"]
    assert selector["options"] == [
        {"value": "cloudedge", "label": "CloudEdge"},
        {"value": "cococam", "label": "Cococam"},
        {"value": "iegeek", "label": "ieGeek"},
    ]
    assert STEP_USER_DATA_SCHEMA(USER_INPUT)["application"] == "cloudedge"
    with pytest.raises(vol.Invalid):
        STEP_USER_DATA_SCHEMA({**USER_INPUT, "application": "unknown"})
    with pytest.raises(vol.Invalid):
        STEP_USER_DATA_SCHEMA({**USER_INPUT, "app_profile": {"source_app": "82"}})


def test_cococam_is_saved_and_reused_for_reauth_and_coordinator(tmp_path):
    from types import SimpleNamespace
    import cloudedge
    from custom_components.cloudedge.config_flow import STEP_USER_DATA_SCHEMA
    from test_coordinator import make_coordinator

    async def run():
        hass = make_hass()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn: fn())
        flow = make_flow(hass)
        preset = getattr(cloudedge, "COCOCAM_PROFILE", SimpleNamespace(
            source_app="82", partner_id="82", p2p_brand="82", app_version="6.1.1",
            app_version_code="611", p2p_app_version="6.1.1a8.0.0",
        ))
        data = STEP_USER_DATA_SCHEMA({**USER_INPUT, "application": "cococam"})
        with (
            patch("cloudedge.COCOCAM_PROFILE", preset, create=True),
            patch("cloudedge.CloudEdgeClient") as client,
        ):
            client.return_value.get_all_devices.return_value = []
            result = await flow.async_step_user(data)
            assert result["data"] == data
            assert result["title"] == "Cococam (user@example.test)"
            assert flow.unique_id == "user@example.test|82|82"
            flow._reauth_entry = Mock(entry_id="coco", data=result["data"])
            result = await flow.async_step_reauth_confirm({"password": "updated"})
            assert result["reason"] == "reauth_successful"
            updated = hass.config_entries.async_update_entry.call_args.kwargs["data"]
            assert updated == {**data, "password": "updated"}

            coordinator = make_coordinator(tmp_path)
            coordinator.client = None
            coordinator.config_entry.data = updated
            client.return_value.session_data = {}
            with patch.object(coordinator, "_start_mqtt"):
                await coordinator.async_validate_authentication()
            assert client.call_count == 3
            assert all(c.kwargs["app_profile"] is preset for c in client.call_args_list)

            default = make_flow(hass)
            await default.async_step_user(STEP_USER_DATA_SCHEMA(USER_INPUT))
            assert default.unique_id == USER_INPUT["username"]
            assert "app_profile" not in client.call_args.kwargs
    asyncio.run(run())


def test_iegeek_is_a_separate_account_and_reused_for_reauth(tmp_path):
    from cloudedge import AppProfile
    from test_coordinator import make_coordinator

    profile = AppProfile(
        source_app="81", partner_id="81", p2p_brand="81", app_version="5.5.2",
        app_version_code="552", p2p_app_version="5.5.2a16",
    )

    async def run():
        hass = make_hass()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn: fn())
        flow = make_flow(hass)
        data = {**USER_INPUT, "application": "iegeek"}
        with patch("cloudedge.CloudEdgeClient") as client:
            client.return_value.get_all_devices.return_value = []
            result = await flow.async_step_user(data)
            assert result["data"] == data
            assert result["title"] == "ieGeek (user@example.test)"
            # The same address can also have a CloudEdge or Cococam account.
            assert flow.unique_id == "user@example.test|81|81"
            flow._reauth_entry = Mock(entry_id="iegeek", data=data)
            result = await flow.async_step_reauth_confirm({"password": "updated"})
            assert result["reason"] == "reauth_successful"

            coordinator = make_coordinator(tmp_path)
            coordinator.client = None
            coordinator.config_entry.data = data
            client.return_value.session_data = {}
            with patch.object(coordinator, "_start_mqtt"):
                await coordinator.async_validate_authentication()
            assert client.call_count == 3
            assert all(c.kwargs["app_profile"] == profile for c in client.call_args_list)
    asyncio.run(run())


@pytest.mark.parametrize("application,missing", [
    ("cococam", "COCOCAM_PROFILE"), ("iegeek", "AppProfile"),
])
def test_unsupported_app_never_attempts_a_cloudedge_login(monkeypatch, application, missing):
    import cloudedge

    async def run():
        flow = make_flow(make_hass())
        monkeypatch.delattr(cloudedge, missing, raising=False)
        with patch("cloudedge.CloudEdgeClient") as client:
            result = await flow.async_step_user({**USER_INPUT, "application": application})
            assert result["errors"] == {"base": "unsupported_profile"}
            field = next(k for k in result["data_schema"].schema if k == "application")
            assert field.description["suggested_value"] == application
            client.assert_not_called()
    asyncio.run(run())


def test_legacy_manual_profiles_are_still_resolved():
    from types import SimpleNamespace
    from custom_components.cloudedge.app_profile import profile_kwargs

    assert profile_kwargs(USER_INPUT) == {}
    ids = {"source_app": "8", "partner_id": "8", "p2p_brand": "77"}
    for versions in ({}, {"app_version": "6.2.8", "app_version_code": "643"}):
        assert profile_kwargs({"app_profile": {**ids, **versions}}) == {}
    manual = {"source_app": "82", "partner_id": "83", "p2p_brand": "84"}
    with patch("cloudedge.AppProfile", SimpleNamespace, create=True):
        assert profile_kwargs({"app_profile": manual})["app_profile"] == SimpleNamespace(**manual)
