"""Config flow for CloudEdge integration."""
from __future__ import annotations

import logging
import os
import tempfile
import uuid
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.exceptions import HomeAssistantError

from .app_profile import (
    APPLICATIONS,
    CLOUDEDGE,
    CONF_APPLICATION,
    UnsupportedProfile,
    profile_kwargs,
)
from .const import (
    DOMAIN,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_COUNTRY_CODE,
    CONF_PHONE_CODE,
    CONF_REFRESH_INTERVAL,
    CONF_BATTERY_KEEPALIVE,
    CONF_BATTERY_MAX_LIVE_MINUTES,
    CONF_STREAM_AUDIO,
    CONF_RECORDINGS,
    CONF_RECORDINGS_AUDIO,
    CONF_RECORDINGS_BACKFILL,
    CONF_RECORDINGS_BACKFILL_HOURS,
    CONF_RECORDINGS_MAX_SIZE_GB,
    CONF_RECORDINGS_MIN_FREE_MB,
    CONF_RECORDINGS_PATH,
    CONF_RECORDINGS_RETENTION_DAYS,
    CONF_VIDEO_PASSWORDS,
    MAX_RECORDINGS_BACKFILL_HOURS,
    MAX_RECORDINGS_RETENTION_DAYS,
    DEFAULT_REFRESH_INTERVAL,
    DEFAULT_COUNTRY_CODE,
    DEFAULT_PHONE_CODE,
    COUNTRY_CODES,
    MAX_BATTERY_MAX_LIVE_MINUTES,
)
from .entity import is_camera_device
from .options import entry_options, recording_entry_options, video_passwords

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_APPLICATION, default=CLOUDEDGE): SelectSelector(
            SelectSelectorConfig(
                options=[{"value": key, "label": name} for key, name in APPLICATIONS.items()],
                mode=SelectSelectorMode.DROPDOWN,
            )
        ),
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_COUNTRY_CODE, default=DEFAULT_COUNTRY_CODE): vol.In(
            list(COUNTRY_CODES.keys())
        ),
        vol.Optional(CONF_PHONE_CODE, default=DEFAULT_PHONE_CODE): vol.In(
            list(COUNTRY_CODES.values())
        ),
        vol.Optional(CONF_REFRESH_INTERVAL, default=DEFAULT_REFRESH_INTERVAL): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=60)
        ),
    }
)

OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_REFRESH_INTERVAL): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=60)
        ),
        vol.Required(CONF_BATTERY_MAX_LIVE_MINUTES): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=MAX_BATTERY_MAX_LIVE_MINUTES)
        ),
        vol.Required(CONF_BATTERY_KEEPALIVE): bool,
        vol.Required(CONF_STREAM_AUDIO): bool,
    }
)

RECORDINGS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_RECORDINGS): bool,
        vol.Required(CONF_RECORDINGS_PATH): str,
        vol.Required(CONF_RECORDINGS_RETENTION_DAYS): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=MAX_RECORDINGS_RETENTION_DAYS)
        ),
        vol.Required(CONF_RECORDINGS_MAX_SIZE_GB): vol.All(
            vol.Coerce(float), vol.Range(min=0)
        ),
        vol.Required(CONF_RECORDINGS_MIN_FREE_MB): vol.All(
            vol.Coerce(int), vol.Range(min=0)
        ),
        vol.Required(CONF_RECORDINGS_AUDIO): bool,
        vol.Required(CONF_RECORDINGS_BACKFILL): bool,
        vol.Required(CONF_RECORDINGS_BACKFILL_HOURS): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=MAX_RECORDINGS_BACKFILL_HOURS)
        ),
    }
)

CONF_CAMERA = "camera"
CONF_VIDEO_PASSWORD = "video_password"


def recordings_path_error(hass: HomeAssistant, path: str) -> str | None:
    """Return the error key for a folder Home Assistant may not write.

    Blocking (file system checks): run it in the executor.
    """
    if not os.path.isabs(path):
        return "recordings_path_not_absolute"
    if not hass.config.is_allowed_path(path):
        return "recordings_path_not_allowed"
    if os.path.exists(path) and not os.path.isdir(path):
        return "recordings_path_not_folder"
    existing = path
    while not os.path.exists(existing):
        existing = os.path.dirname(existing)
    if not os.access(existing, os.W_OK):
        return "recordings_path_not_writable"
    return None


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input allows us to connect.

    Data has the keys from STEP_USER_DATA_SCHEMA with values provided by the user.
    """
    # Import here to avoid issues during startup
    from cloudedge import CloudEdgeClient
    from cloudedge.exceptions import AuthenticationError, CloudEdgeError, ValidationError

    username = data[CONF_USERNAME].strip()
    password = data[CONF_PASSWORD]
    country_code = data[CONF_COUNTRY_CODE]
    phone_code = data[CONF_PHONE_CODE]

    def _validate() -> int:
        """Authenticate and count devices (runs in executor).

        Uses a throwaway session cache path so the validation login's
        token is not persisted (default pycloudedge path would leave a
        token file in HA's working directory).
        """
        tmp_cache = os.path.join(
            tempfile.gettempdir(), f"cloudedge_validate_{uuid.uuid4().hex}"
        )
        try:
            client = CloudEdgeClient(
                username=username,
                password=password,
                country_code=country_code,
                phone_code=phone_code,
                debug=False,  # pycloudedge debug dumps raw API traffic (tokens) to logs
                session_cache_file=tmp_cache,
                **profile_kwargs(data),
                # Only the device count is needed: no config read and LAN
                # ping per device (the coordinator never pings either).
                enable_network_ping=False,
            )
            if not client.authenticate():
                raise InvalidAuth("Authentication failed")
            devices = client.get_all_devices()
            return len(devices) if devices else 0
        finally:
            try:
                os.remove(tmp_cache)
            except OSError:
                pass

    try:
        _LOGGER.debug("Validating CloudEdge credentials for %s", username)
        device_count = await hass.async_add_executor_job(_validate)

        _LOGGER.info(
            "Successfully validated CloudEdge credentials. Found %d devices.",
            device_count,
        )

        # Return info that will be stored in the config entry
        return {
            "title": f"{APPLICATIONS[data.get(CONF_APPLICATION, CLOUDEDGE)]} ({username})",
            "device_count": device_count,
        }

    except (InvalidAuth, UnsupportedProfile):
        raise
    except ValidationError as e:
        # The library checks the email format before any request.
        raise InvalidEmail("Invalid email address") from e
    except AuthenticationError as e:
        if str(e.details.get("error_code")) in {"1017", "1018"}:
            raise AccountRejected("Check account, region and original app") from e
        _LOGGER.error("Authentication failed: %s", e)
        raise InvalidAuth("Authentication failed") from e
    except CloudEdgeError as e:
        _LOGGER.error("CloudEdge API error: %s", e, exc_info=True)
        raise CannotConnect("Cannot connect to CloudEdge API") from e
    except Exception as e:
        _LOGGER.error("Unexpected error during validation: %s", e, exc_info=True)
        raise CannotConnect("Unexpected error occurred") from e


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for CloudEdge."""

    VERSION = 1
    _reauth_entry: config_entries.ConfigEntry | None = None

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> OptionsFlowHandler:
        """Return the options flow."""
        return OptionsFlowHandler()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        
        if user_input is not None:
            user_input = {
                **user_input, CONF_USERNAME: user_input[CONF_USERNAME].strip()
            }
            try:
                profile = profile_kwargs(user_input).get("app_profile")
            except UnsupportedProfile:
                return self._show_user_form({"base": "unsupported_profile"}, user_input)
            # Duplicate check BEFORE logging in: a validation login kills
            # the active CloudEdge session (one session per account), so
            # don't pay that price for an account that is already set up.
            identity = user_input[CONF_USERNAME].lower()
            if profile is not None:
                # Match the identity previously used for manual Cococam entries.
                identity += f"|{profile.source_app}|{profile.partner_id}"
            await self.async_set_unique_id(identity)
            self._abort_if_unique_id_configured()

            try:
                info = await validate_input(self.hass, user_input)

                return self.async_create_entry(title=info["title"], data=user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidEmail:
                errors[CONF_USERNAME] = "invalid_email"
            except AccountRejected:
                errors["base"] = "account_rejected"
            except UnsupportedProfile:
                errors["base"] = "unsupported_profile"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"

        return self._show_user_form(errors, user_input)

    def _show_user_form(
        self, errors: dict[str, str], user_input: dict[str, Any] | None
    ) -> FlowResult:
        schema = STEP_USER_DATA_SCHEMA
        if user_input and user_input.get(CONF_APPLICATION) in APPLICATIONS:
            schema = self.add_suggested_values_to_schema(
                schema, {CONF_APPLICATION: user_input[CONF_APPLICATION]}
            )
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "refresh_interval_min": "1",
                "refresh_interval_max": "60",
            },
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> FlowResult:
        """Handle reauth flow."""
        # Target the entry that triggered reauth, not a unique_id lookup
        # on user-typed input (a typo silently matched nothing before).
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle reauth confirmation step."""
        errors: dict[str, str] = {}
        entry = self._reauth_entry
        if entry is None:
            return self.async_abort(reason="unknown")

        if user_input is not None:
            # Only the password can change in reauth; everything else
            # comes from the existing entry.
            data = {**entry.data, CONF_PASSWORD: user_input[CONF_PASSWORD]}
            try:
                await validate_input(self.hass, data)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except AccountRejected:
                errors["base"] = "account_rejected"
            except UnsupportedProfile:
                errors["base"] = "unsupported_profile"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                self.hass.config_entries.async_update_entry(entry, data=data)
                await self.hass.config_entries.async_reload(entry.entry_id)
                return self.async_abort(reason="reauth_successful")

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )


class OptionsFlowHandler(config_entries.OptionsFlowWithReload):
    """Polling, live-stream and recording options. A change reloads the entry."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Choose which options to change."""
        return self.async_show_menu(
            step_id="init", menu_options=["settings", "recordings", "video_password"]
        )

    def _store(self, changes: dict[str, Any], current: dict[str, Any]) -> FlowResult:
        if changes == current:
            # Nothing changed: storing the defaults an entry made before
            # the options holds would still reload it, ending live views.
            return self.async_create_entry(data=dict(self.config_entry.options))
        return self.async_create_entry(data={**self.config_entry.options, **changes})

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Polling and live-stream options."""
        if user_input is not None:
            return self._store(user_input, entry_options(self.config_entry))
        return self.async_show_form(
            step_id="settings",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, entry_options(self.config_entry)
            ),
        )

    async def async_step_recordings(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Saving SD card recordings."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_RECORDINGS_PATH] = os.path.normpath(
                user_input[CONF_RECORDINGS_PATH].strip()
            )
            error = user_input[CONF_RECORDINGS] and await self.hass.async_add_executor_job(
                recordings_path_error, self.hass, user_input[CONF_RECORDINGS_PATH]
            )
            if error:
                errors[CONF_RECORDINGS_PATH] = error
            else:
                return self._store(
                    user_input, recording_entry_options(self.config_entry)
                )
        return self.async_show_form(
            step_id="recordings",
            data_schema=self.add_suggested_values_to_schema(
                RECORDINGS_SCHEMA,
                user_input or recording_entry_options(self.config_entry),
            ),
            errors=errors,
        )

    async def async_step_video_password(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """The video password of one camera; empty removes it."""
        if user_input is not None:
            passwords = video_passwords(self.config_entry)
            password = user_input.get(CONF_VIDEO_PASSWORD) or ""
            if password:
                passwords[user_input[CONF_CAMERA]] = password
            else:
                passwords.pop(user_input[CONF_CAMERA], None)
            return self._store(
                {CONF_VIDEO_PASSWORDS: passwords},
                {CONF_VIDEO_PASSWORDS: video_passwords(self.config_entry)},
            )
        coordinator = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        devices = getattr(coordinator, "data", None) or {}
        cameras = [
            SelectOptionDict(value=serial, label=device.get("name") or serial)
            for serial, device in devices.items()
            if is_camera_device(device)
        ]
        if not cameras:
            return self.async_abort(reason="no_cameras")
        stored = video_passwords(self.config_entry)
        return self.async_show_form(
            step_id="video_password",
            description_placeholders={
                "stored": ", ".join(
                    sorted(camera["label"] for camera in cameras if camera["value"] in stored)
                )
                or "-"
            },
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CAMERA): SelectSelector(
                        SelectSelectorConfig(
                            options=cameras, mode=SelectSelectorMode.DROPDOWN
                        )
                    ),
                    vol.Optional(CONF_VIDEO_PASSWORD): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""


class AccountRejected(InvalidAuth):
    """The API rejected the login without identifying the cause."""


class InvalidEmail(InvalidAuth):
    """Error to indicate the username is not an email address."""