"""Optional per-account Meari application settings."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

CONF_APP_PROFILE = "app_profile"
APP_IDS = ("source_app", "partner_id", "p2p_brand")


class UnsupportedProfile(Exception):
    """The installed pycloudedge lacks app profile support."""


def profile_kwargs(data: Mapping[str, Any]) -> dict[str, Any]:
    """Keep the original constructor and cache identity for CloudEdge users."""
    if not isinstance(data, Mapping) or not (settings := data.get(CONF_APP_PROFILE)):
        return {}
    try:
        from cloudedge import AppProfile
    except ImportError as err:
        raise UnsupportedProfile("Custom apps require pycloudedge AppProfile support") from err
    return {"app_profile": AppProfile(**settings)}
