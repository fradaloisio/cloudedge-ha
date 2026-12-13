"""Optional per-account Meari application settings."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

CONF_APP_PROFILE = "app_profile"
APP_IDS = ("source_app", "partner_id", "p2p_brand")


def is_default_profile(settings: Mapping[str, str]) -> bool:
    """Recognize explicitly supplied defaults, including optional versions."""
    from cloudedge.constants import APP_VERSION, APP_VERSION_CODE, SOURCE_APP

    defaults = {
        "source_app": SOURCE_APP,
        "partner_id": "8",
        "p2p_brand": "77",
        "app_version": APP_VERSION,
        "app_version_code": APP_VERSION_CODE,
    }
    return all(defaults.get(key) == value for key, value in settings.items())


class UnsupportedProfile(Exception):
    """The installed pycloudedge lacks app profile support."""


def profile_kwargs(data: Mapping[str, Any]) -> dict[str, Any]:
    """Keep the original constructor and cache identity for CloudEdge users."""
    if not isinstance(data, Mapping) or not (settings := data.get(CONF_APP_PROFILE)):
        return {}
    if is_default_profile(settings):
        return {}
    try:
        from cloudedge import AppProfile
    except ImportError as err:
        raise UnsupportedProfile("Custom apps require pycloudedge AppProfile support") from err
    return {"app_profile": AppProfile(**settings)}
