"""Optional per-account Meari application settings."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

CONF_APP_PROFILE = "app_profile"
CONF_APPLICATION = "application"
CLOUDEDGE = "cloudedge"
COCOCAM = "cococam"
IEGEEK = "iegeek"
APPLICATIONS = {CLOUDEDGE: "CloudEdge", COCOCAM: "Cococam", IEGEEK: "ieGeek"}
# pycloudedge has no ieGeek preset. These values log in and stream live video
# on real ieGeek battery cameras.
IEGEEK_SETTINGS = {
    "source_app": "81",
    "partner_id": "81",
    "p2p_brand": "81",
    "app_version": "5.5.2",
    "app_version_code": "552",
    "p2p_app_version": "5.5.2a16",
}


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
    if not isinstance(data, Mapping):
        return {}
    application = data.get(CONF_APPLICATION)
    if application == CLOUDEDGE:
        return {}
    if application == COCOCAM:
        try:
            from cloudedge import COCOCAM_PROFILE
        except ImportError as err:
            raise UnsupportedProfile("Cococam requires pycloudedge with Cococam support") from err
        return {"app_profile": COCOCAM_PROFILE}
    if application == IEGEEK:
        try:
            from cloudedge import AppProfile
        except ImportError as err:
            raise UnsupportedProfile("ieGeek requires pycloudedge AppProfile support") from err
        return {"app_profile": AppProfile(**IEGEEK_SETTINGS)}
    if application is not None:
        raise UnsupportedProfile("Unknown application")

    # Older entries had no selector. Preserve existing manual profiles during
    # startup and reauthentication, without exposing their fields in setup.
    settings = data.get(CONF_APP_PROFILE)
    if not settings or is_default_profile(settings):
        return {}
    try:
        from cloudedge import AppProfile
    except ImportError as err:
        raise UnsupportedProfile("Custom apps require pycloudedge AppProfile support") from err
    return {"app_profile": AppProfile(**settings)}
