"""Every translation has the keys and placeholders of the English one."""

import json
import re
from pathlib import Path

import pytest

TRANSLATIONS = Path(__file__).parent.parent / "custom_components" / "cloudedge" / "translations"
PLACEHOLDER = re.compile(r"\{\w+\}")


def _flatten(tree: dict, prefix: str = "") -> dict[str, str]:
    flat = {}
    for key, value in tree.items():
        if isinstance(value, dict):
            flat.update(_flatten(value, f"{prefix}{key}."))
        else:
            flat[f"{prefix}{key}"] = value
    return flat


def _load(path: Path) -> dict[str, str]:
    return _flatten(json.loads(path.read_text(encoding="utf-8")))


ENGLISH = _load(TRANSLATIONS / "en.json")
OTHERS = sorted(path for path in TRANSLATIONS.glob("*.json") if path.name != "en.json")


@pytest.mark.parametrize("path", OTHERS, ids=lambda path: path.stem)
def test_same_keys_as_english(path):
    other = _load(path)
    assert sorted(set(ENGLISH) - set(other)) == []
    assert sorted(set(other) - set(ENGLISH)) == []


@pytest.mark.parametrize("path", OTHERS, ids=lambda path: path.stem)
def test_same_placeholders_as_english(path):
    other = _load(path)
    wrong = [
        key
        for key, text in ENGLISH.items()
        if key in other
        and set(PLACEHOLDER.findall(text)) != set(PLACEHOLDER.findall(other[key]))
    ]
    assert wrong == []
