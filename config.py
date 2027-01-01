"""YAML settings loading, validation, and hot-reload support."""

from __future__ import annotations

import copy
import logging
import math
import os
import re
from pathlib import Path
from threading import Event, RLock, Thread
from typing import Any, Callable

import yaml

from sumo_data import DIVISION_NAMES


ALL_DIVISIONS = 0
DEFAULT_OVERLAY_STYLE = {
    "font_family": '"Segoe UI", Arial, sans-serif',
    "colors": {
        "text": "#ffffff",
        "muted": "#d4d8de",
        "accent": "#e8bd68",
        "result": "#ff4b4b",
        "background": "#10141c",
    },
}
DEFAULT_SCOREBOARD_FONT_SIZES = {
    "text": 65,
    "muted": 36,
    "accent": 46,
    "current_score": 36,
    "result": 40,
    "stable_name": 22,
}
DEFAULT_SLIM_FONT_SIZES = {
    "text": 18,
    "muted": 16,
    "accent": 16,
    "current_score": 16,
    "result": 16,
}
DEFAULT_SLIMHALF_FONT_SIZES = {
    "text": 30,
    "muted": 20,
    "accent": 22,
    "current_score": 24,
    "result": 24,
    "upcoming_matches": 22,
    "stable_name": 20,
}
DEFAULT_SLIMFULL_FONT_SIZES = {
    "text": 30,
    "muted": 20,
    "accent": 22,
    "current_score": 24,
    "result": 24,
    "upcoming_matches": 22,
    "stable_name": 20,
}
DEFAULT_PREMATCH_FONT_SIZES = {
    "text": 80,
    "muted": 36,
    "accent": 54,
    "current_score": 38,
    "result": 60,
}
DEFAULT_CONTROL_FONT_SIZES = {
    "text": 28,
    "muted": 36,
    "accent": 36,
    "current_score": 16,
    "result": 16,
}
DEFAULT_SCOREBOARD_BORDER = {
    "width": 0,
    "color": "#ffffff38",
}
DEFAULT_PREMATCH_BORDER = {
    "width": 1,
    "color": "#ffffff33",
}
BOX_OVERLAYS = (
    "scoreboard",
    "prematch",
    "prematchv2",
    "slimhalf",
    "slimfull",
    "upcomingmatches",
    "matchhistory",
    "divisionupcoming",
)
DEFAULT_SOUNDBOARD_SOUNDS = {
    f"test-sound-{index:02}": {
        "label": f"Test Sound {index:02}",
        "file": f"test-sound-{index:02}.wav",
    }
    for index in range(1, 11)
}

DEFAULT_SETTINGS: dict[str, Any] = {
    "basho_id": "202609",
    "division": ALL_DIVISIONS,
    "day": 1,
    "api": {"base_url": "https://sumo-api.com/api", "timeout_seconds": 30},
    "server": {
        "host": "127.0.0.1",
        "port": 5000,
        "watch_interval_seconds": 1,
        "allow_lan_access": False,
    },
    "control": {
        "mode": "automated",
        "pre_match_salaried_seconds": 30,
        "pre_match_unsalaried_seconds": 20,
        "pre_match_pinned": False,
    },
    "soundboard": {
        "sounds": copy.deepcopy(DEFAULT_SOUNDBOARD_SOUNDS),
        "triggers": {
            "enabled": False,
            "watched_wrestlers": [],
            "watched_wrestlers_sound": None,
            "specific_wrestlers": {},
            "rising_star": {
                "sound": None,
                "win_rate": 0.65,
                "min_matches": 30,
                "max_matches": 100,
            },
            "yusho_contender": {"sound": None},
        },
    },
    "ocr": {
        "enabled": True,
        "monitor": 1,
        "interval_seconds": 0.1,
        "stable_readings": 2,
        "minimum_confidence": 0.25,
        "capture_regions": {
            "scoresheet": {
                "x": 0,
                "y": 0,
                "width": 1920,
                "height": 1080,
            },
        },
        "layout_box": None,
        "name_boxes": {
            "left": {"x": 298, "y": 38, "width": 250, "height": 49},
            "right": {"x": 653, "y": 38, "width": 250, "height": 49},
        },
    },
    "overlay": {
        "control": {
            **copy.deepcopy(DEFAULT_OVERLAY_STYLE),
            "colors": {
                **copy.deepcopy(DEFAULT_OVERLAY_STYLE["colors"]),
                "current_score": "#e8bd68",
                "background": "#151923",
            },
            "font_sizes": copy.deepcopy(DEFAULT_CONTROL_FONT_SIZES),
        },
        "scoreboard": {
            "width": 993,
            "height": 158,
            "show_current_score": True,
            "show_stable_name": True,
            "opacity": 0.85,
            "text_opacity": 0.85,
            "font_sizes": copy.deepcopy(DEFAULT_SCOREBOARD_FONT_SIZES),
            "border": copy.deepcopy(DEFAULT_SCOREBOARD_BORDER),
            **copy.deepcopy(DEFAULT_OVERLAY_STYLE),
            "colors": {
                **copy.deepcopy(DEFAULT_OVERLAY_STYLE["colors"]),
                "current_score": "#e8bd68",
                "stable_name": "#d4d8de",
                "background": "#10141c",
            },
        },
        "prematch": {
            "width": 1656,
            "height": 800,
            "opacity": 0.95,
            "text_opacity": 1,
            "font_sizes": copy.deepcopy(DEFAULT_PREMATCH_FONT_SIZES),
            "border": copy.deepcopy(DEFAULT_PREMATCH_BORDER),
            **copy.deepcopy(DEFAULT_OVERLAY_STYLE),
            "colors": {
                **copy.deepcopy(DEFAULT_OVERLAY_STYLE["colors"]),
                "current_score": "#e8bd68",
                "background": "#141922",
            },
        },
        "prematchv2": {
            "width": 1656,
            "height": 860,
            "opacity": 0.95,
            "text_opacity": 1,
            "font_sizes": copy.deepcopy(DEFAULT_PREMATCH_FONT_SIZES),
            "border": copy.deepcopy(DEFAULT_PREMATCH_BORDER),
            **copy.deepcopy(DEFAULT_OVERLAY_STYLE),
            "colors": {
                **copy.deepcopy(DEFAULT_OVERLAY_STYLE["colors"]),
                "current_score": "#e8bd68",
                "background": "#141922",
            },
        },
        "slimhalf": {
            "width": 960,
            "height": 52,
            "show_current_score": True,
            "show_stable_name": True,
            "show_upcoming_matches": False,
            "upcoming_matches_count": 2,
            "opacity": 0.85,
            "text_opacity": 0.85,
            "font_sizes": copy.deepcopy(DEFAULT_SLIMHALF_FONT_SIZES),
            "border": copy.deepcopy(DEFAULT_SCOREBOARD_BORDER),
            **copy.deepcopy(DEFAULT_OVERLAY_STYLE),
            "colors": {
                **copy.deepcopy(DEFAULT_OVERLAY_STYLE["colors"]),
                "current_score": "#e8bd68",
                "upcoming_matches": "#ffffff",
                "stable_name": "#d4d8de",
                "background": "#10141c",
            },
        },
        "slimfull": {
            "width": 1920,
            "height": 52,
            "show_current_score": True,
            "show_stable_name": True,
            "show_upcoming_matches": True,
            "upcoming_matches_count": 2,
            "opacity": 0.85,
            "text_opacity": 0.85,
            "font_sizes": copy.deepcopy(DEFAULT_SLIMFULL_FONT_SIZES),
            "border": copy.deepcopy(DEFAULT_SCOREBOARD_BORDER),
            **copy.deepcopy(DEFAULT_OVERLAY_STYLE),
            "colors": {
                **copy.deepcopy(DEFAULT_OVERLAY_STYLE["colors"]),
                "current_score": "#e8bd68",
                "upcoming_matches": "#ffffff",
                "stable_name": "#d4d8de",
                "background": "#10141c",
            },
        },
        "upcomingmatches": {
            "width": 1920,
            "height": 36,
            "match_count": 6,
            "swipe_duration_ms": 1200,
            "opacity": 0.85,
            "text_opacity": 0.85,
            "font_sizes": {
                "text": 22,
                "muted": 20,
                "accent": 20,
                "current_score": 20,
                "result": 20,
            },
            "border": copy.deepcopy(DEFAULT_SCOREBOARD_BORDER),
            **copy.deepcopy(DEFAULT_OVERLAY_STYLE),
            "colors": {
                **copy.deepcopy(DEFAULT_OVERLAY_STYLE["colors"]),
                "current_score": "#e8bd68",
                "background": "#10141c",
            },
        },
        "matchhistory": {
            "width": 960,
            "height": 900,
            "opacity": 0.9,
            "text_opacity": 1,
            "font_sizes": copy.deepcopy(DEFAULT_SLIM_FONT_SIZES),
            "border": copy.deepcopy(DEFAULT_SCOREBOARD_BORDER),
            **copy.deepcopy(DEFAULT_OVERLAY_STYLE),
            "colors": {
                **copy.deepcopy(DEFAULT_OVERLAY_STYLE["colors"]),
                "current_score": "#e8bd68",
                "background": "#10141c",
            },
        },
        "divisionupcoming": {
            "width": 1920,
            "height": 900,
            "opacity": 0.9,
            "text_opacity": 1,
            "font_sizes": copy.deepcopy(DEFAULT_SLIM_FONT_SIZES),
            "border": copy.deepcopy(DEFAULT_SCOREBOARD_BORDER),
            **copy.deepcopy(DEFAULT_OVERLAY_STYLE),
            "colors": {
                **copy.deepcopy(DEFAULT_OVERLAY_STYLE["colors"]),
                "current_score": "#e8bd68",
                "background": "#10141c",
            },
        },
    },
    "templates": {
        "scoreboard": "scoreboard_overlay.html",
        "prematch": "prematch_overlay.html",
        "slimhalf": "slim_scoreboard_overlay.html",
        "slimfull": "slim_scoreboard_overlay.html",
        "upcomingmatches": "upcoming_matches_overlay.html",
        "matchhistory": "match_history_overlay.html",
        "divisionupcoming": "division_upcoming_overlay.html",
    },
}


class SettingsError(ValueError):
    """Raised when the YAML settings file is missing or invalid."""


DEPRECATED_CONFIG_PATHS: tuple[tuple[str, ...], ...] = ()


def default_settings(*, enable_ocr: bool = True) -> dict[str, Any]:
    settings = copy.deepcopy(DEFAULT_SETTINGS)
    if not enable_ocr:
        settings["control"]["mode"] = "manual"
        settings["ocr"]["enabled"] = False
    return settings


def _positive_number(value: Any, label: str, *, allow_zero: bool = False) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SettingsError(f"{label} must be a number")
    if not math.isfinite(value):
        raise SettingsError(f"{label} must be finite")
    invalid = value < 0 if allow_zero else value <= 0
    if invalid:
        comparison = "zero or greater" if allow_zero else "greater than zero"
        raise SettingsError(f"{label} must be {comparison}")
    return value


def _validate_overlay_style(
    section: dict[str, Any],
    label: str,
    *,
    extra_colors: dict[str, str] | None = None,
) -> dict[str, Any]:
    font_family = section.get("font_family")
    if (
        not isinstance(font_family, str)
        or not font_family
        or len(font_family) > 200
        or re.fullmatch(r"""[A-Za-z0-9 ,'"_-]+""", font_family) is None
    ):
        raise SettingsError(
            f"{label}.font_family must be a CSS font-family list"
        )

    colors = section.get("colors")
    if not isinstance(colors, dict):
        raise SettingsError(f"{label}.colors must be an object")
    default_colors = {
        **DEFAULT_OVERLAY_STYLE["colors"],
        **(extra_colors or {}),
    }
    unknown_colors = set(colors) - set(default_colors)
    if unknown_colors:
        raise SettingsError(f"Unknown {label}.colors setting: {sorted(unknown_colors)[0]}")
    colors = {**default_colors, **colors}
    for name, value in colors.items():
        if not isinstance(value, str) or re.fullmatch(
            r"#[0-9A-Fa-f]{3,4}|#[0-9A-Fa-f]{6}|#[0-9A-Fa-f]{8}", value
        ) is None:
            raise SettingsError(f"{label}.colors.{name} must be a hex color")
    section["font_family"] = font_family
    section["colors"] = colors
    return section


def _validate_overlay_font_sizes(
    font_sizes: Any, defaults: dict[str, int], label: str
) -> dict[str, int | float]:
    if not isinstance(font_sizes, dict):
        raise SettingsError(f"{label}.font_sizes must be an object")
    unknown_sizes = set(font_sizes) - set(defaults)
    if unknown_sizes:
        raise SettingsError(
            f"Unknown {label}.font_sizes setting: {sorted(unknown_sizes)[0]}"
        )
    validated = {**defaults, **font_sizes}
    for name, value in validated.items():
        validated[name] = _positive_number(value, f"{label}.font_sizes.{name}")
    return validated


def _validate_overlay_border(
    raw_border: Any, defaults: dict[str, Any], label: str
) -> dict[str, Any]:
    if raw_border is None:
        return copy.deepcopy(defaults)
    if raw_border is False:
        return {"width": 0, "color": defaults["color"]}
    if raw_border is True:
        default_width = defaults["width"] if defaults["width"] > 0 else 1
        return {"width": default_width, "color": defaults["color"]}
    if isinstance(raw_border, (int, float)) and not isinstance(raw_border, bool):
        if not math.isfinite(raw_border) or raw_border < 0:
            raise SettingsError(f"{label}.border.width must be zero or greater")
        return {"width": int(raw_border), "color": defaults["color"]}
    if isinstance(raw_border, str):
        normalized = raw_border.strip().lower()
        if normalized in ("none", "off", "false", "disabled", "no"):
            return {"width": 0, "color": defaults["color"]}
        if normalized in ("solid", "on", "true", "enabled", "yes"):
            default_width = defaults["width"] if defaults["width"] > 0 else 1
            return {"width": default_width, "color": defaults["color"]}
        if re.fullmatch(r"#[0-9A-Fa-f]{3,4}|#[0-9A-Fa-f]{6}|#[0-9A-Fa-f]{8}", raw_border):
            default_width = defaults["width"] if defaults["width"] > 0 else 1
            return {"width": default_width, "color": raw_border}
        raise SettingsError(f"{label}.border must be an object, boolean, number, or hex color")
    if not isinstance(raw_border, dict):
        raise SettingsError(f"{label}.border must be an object")

    unknown_keys = set(raw_border) - {"width", "thickness", "color", "enabled"}
    if unknown_keys:
        raise SettingsError(f"Unknown {label}.border setting: {sorted(unknown_keys)[0]}")

    if "enabled" in raw_border and not isinstance(raw_border["enabled"], bool):
        raise SettingsError(f"{label}.border.enabled must be true or false")

    width_val = raw_border.get("width")
    thickness_val = raw_border.get("thickness")
    if width_val is not None and thickness_val is not None and width_val != thickness_val:
        raise SettingsError(f"{label}.border cannot have conflicting width and thickness")

    width_to_use = width_val if width_val is not None else thickness_val
    if width_to_use is not None:
        if isinstance(width_to_use, bool) or not isinstance(width_to_use, (int, float)):
            raise SettingsError(f"{label}.border.width must be a number")
        if not math.isfinite(width_to_use) or width_to_use < 0:
            raise SettingsError(f"{label}.border.width must be zero or greater")
        final_width = int(width_to_use)
    elif raw_border.get("enabled") is False:
        final_width = 0
    elif raw_border.get("enabled") is True:
        final_width = defaults["width"] if defaults["width"] > 0 else 1
    elif "color" in raw_border and defaults["width"] == 0:
        final_width = 1
    else:
        final_width = defaults["width"]

    if raw_border.get("enabled") is False:
        final_width = 0

    color_val = raw_border.get("color")
    if color_val is not None:
        if not isinstance(color_val, str) or re.fullmatch(
            r"#[0-9A-Fa-f]{3,4}|#[0-9A-Fa-f]{6}|#[0-9A-Fa-f]{8}", color_val
        ) is None:
            raise SettingsError(f"{label}.border.color must be a hex color")
        final_color = color_val
    else:
        final_color = defaults["color"]

    return {"width": final_width, "color": final_color}


def _validate_bounds(bounds: Any, label: str) -> dict[str, int]:
    if not isinstance(bounds, dict):
        raise SettingsError(f"{label} must be an object with x, y, width, and height")
    result: dict[str, int] = {}
    for key in ("x", "y", "width", "height"):
        value = bounds.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise SettingsError(f"{label}.{key} must be an integer")
        result[key] = value
    if result["x"] < 0 or result["y"] < 0:
        raise SettingsError(f"{label}.x and {label}.y must be zero or greater")
    if result["width"] <= 0 or result["height"] <= 0:
        raise SettingsError(f"{label}.width and {label}.height must be greater than zero")
    return result


def validate_settings(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise SettingsError("The settings file must contain a YAML mapping")

    settings = default_settings()
    for key, value in raw.items():
        if key not in settings:
            raise SettingsError(f"Unknown settings key: {key}")
        settings[key] = value

    basho_id = settings.get("basho_id")
    if not isinstance(basho_id, str) or len(basho_id) != 6 or not basho_id.isdigit():
        raise SettingsError("basho_id must be six digits, for example 202505")

    division = settings.get("division")
    if (
        isinstance(division, bool)
        or not isinstance(division, int)
        or division != ALL_DIVISIONS and division not in DIVISION_NAMES
    ):
        raise SettingsError("division must be 0 for all or a number from 1 through 6")

    day = settings.get("day")
    if isinstance(day, bool) or not isinstance(day, int) or not 1 <= day <= 15:
        raise SettingsError("day must be an integer from 1 through 15")

    api = settings.get("api")
    if not isinstance(api, dict):
        raise SettingsError("api must be a YAML mapping")
    api = {**default_settings()["api"], **api}
    if not isinstance(api["base_url"], str) or not api["base_url"].startswith(("http://", "https://")):
        raise SettingsError("api.base_url must be an HTTP or HTTPS URL")
    api["timeout_seconds"] = _positive_number(api["timeout_seconds"], "api.timeout_seconds")
    settings["api"] = api

    server = settings.get("server")
    if not isinstance(server, dict):
        raise SettingsError("server must be a YAML mapping")
    server = {**default_settings()["server"], **server}
    if not isinstance(server["host"], str) or not server["host"]:
        raise SettingsError("server.host must be a non-empty string")
    if not isinstance(server["allow_lan_access"], bool):
        raise SettingsError("server.allow_lan_access must be true or false")
    port = server["port"]
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise SettingsError("server.port must be an integer from 1 through 65535")
    server["watch_interval_seconds"] = _positive_number(
        server["watch_interval_seconds"], "server.watch_interval_seconds"
    )
    settings["server"] = server

    soundboard = settings.get("soundboard")
    if not isinstance(soundboard, dict):
        raise SettingsError("soundboard must be a YAML mapping")
    unknown_soundboard_keys = set(soundboard) - {"sounds", "triggers"}
    if unknown_soundboard_keys:
        raise SettingsError(
            f"Unknown soundboard setting: {sorted(unknown_soundboard_keys)[0]}"
        )
    sounds = soundboard.get("sounds", {})
    if not isinstance(sounds, dict):
        raise SettingsError("soundboard.sounds must be a YAML mapping")
    validated_sounds: dict[str, dict[str, str]] = {}
    for sound_id, sound in sounds.items():
        if (
            not isinstance(sound_id, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", sound_id) is None
        ):
            raise SettingsError(
                "soundboard sound IDs must be 1-64 letters, numbers, underscores, "
                "or hyphens and start with a letter or number"
            )
        if not isinstance(sound, dict):
            raise SettingsError(f"soundboard.sounds.{sound_id} must be a YAML mapping")
        unknown_sound_keys = set(sound) - {"label", "file"}
        if unknown_sound_keys:
            raise SettingsError(
                f"Unknown soundboard.sounds.{sound_id} setting: "
                f"{sorted(unknown_sound_keys)[0]}"
            )
        label = sound.get("label")
        if not isinstance(label, str) or not label.strip() or len(label) > 80:
            raise SettingsError(
                f"soundboard.sounds.{sound_id}.label must be a non-empty string "
                "of at most 80 characters"
            )
        filename = sound.get("file")
        if (
            not isinstance(filename, str)
            or not filename
            or Path(filename).name != filename
            or "/" in filename
            or "\\" in filename
            or Path(filename).suffix.lower() not in {".mp3", ".wav", ".ogg", ".m4a"}
        ):
            raise SettingsError(
                f"soundboard.sounds.{sound_id}.file must be an audio filename "
                "(.mp3, .wav, .ogg, or .m4a) without a path"
            )
        validated_sounds[sound_id] = {"label": label.strip(), "file": filename}
    triggers = soundboard.get("triggers", {})
    if not isinstance(triggers, dict):
        raise SettingsError("soundboard.triggers must be a YAML mapping")
    triggers = dict(triggers)
    if "watched_sound" in triggers:
        legacy_watched_sound = triggers.pop("watched_sound")
        if legacy_watched_sound is not None:
            triggers["watched_wrestlers_sound"] = legacy_watched_sound
    trigger_defaults = default_settings()["soundboard"]["triggers"]
    unknown_trigger_keys = set(triggers) - set(trigger_defaults)
    if unknown_trigger_keys:
        raise SettingsError(
            f"Unknown soundboard.triggers setting: {sorted(unknown_trigger_keys)[0]}"
        )
    triggers = {**trigger_defaults, **triggers}
    if not isinstance(triggers["enabled"], bool):
        raise SettingsError("soundboard.triggers.enabled must be true or false")
    watched_wrestlers = triggers["watched_wrestlers"]
    if not isinstance(watched_wrestlers, list):
        raise SettingsError("soundboard.triggers.watched_wrestlers must be a list")
    normalized_watched: set[str] = set()
    for wrestler in watched_wrestlers:
        if not isinstance(wrestler, str) or not wrestler.strip() or len(wrestler) > 120:
            raise SettingsError(
                "soundboard.triggers.watched_wrestlers entries must be non-empty "
                "wrestler names of at most 120 characters"
            )
        normalized_name = wrestler.strip().casefold()
        if normalized_name in normalized_watched:
            raise SettingsError(
                "soundboard.triggers.watched_wrestlers cannot contain duplicate names"
            )
        normalized_watched.add(normalized_name)
    triggers["watched_wrestlers"] = [wrestler.strip() for wrestler in watched_wrestlers]

    def sound_reference(value: Any, label: str, *, optional: bool) -> str | None:
        if value is None and optional:
            return None
        if not isinstance(value, str) or value not in validated_sounds:
            raise SettingsError(f"{label} must reference a configured sound ID")
        return value

    triggers["watched_wrestlers_sound"] = sound_reference(
        triggers["watched_wrestlers_sound"],
        "soundboard.triggers.watched_wrestlers_sound",
        optional=True,
    )
    specific_wrestlers = triggers["specific_wrestlers"]
    if not isinstance(specific_wrestlers, dict):
        raise SettingsError("soundboard.triggers.specific_wrestlers must be a mapping")
    normalized_specific: dict[str, str] = {}
    seen_specific: set[str] = set()
    for wrestler, sound_id in specific_wrestlers.items():
        if (
            not isinstance(wrestler, str)
            or not wrestler.strip()
            or len(wrestler) > 120
        ):
            raise SettingsError(
                "soundboard.triggers.specific_wrestlers keys must be non-empty "
                "wrestler names of at most 120 characters"
            )
        normalized_name = wrestler.strip().casefold()
        if normalized_name in seen_specific:
            raise SettingsError(
                "soundboard.triggers.specific_wrestlers cannot contain duplicate names"
            )
        seen_specific.add(normalized_name)
        normalized_specific[wrestler.strip()] = sound_reference(
            sound_id,
            f"soundboard.triggers.specific_wrestlers.{wrestler}",
            optional=False,
        )
    triggers["specific_wrestlers"] = normalized_specific

    rising_star = triggers["rising_star"]
    if not isinstance(rising_star, dict):
        raise SettingsError("soundboard.triggers.rising_star must be a mapping")
    rising_defaults = trigger_defaults["rising_star"]
    unknown_rising_keys = set(rising_star) - set(rising_defaults)
    if unknown_rising_keys:
        raise SettingsError(
            "Unknown soundboard.triggers.rising_star setting: "
            f"{sorted(unknown_rising_keys)[0]}"
        )
    rising_star = {**rising_defaults, **rising_star}
    rising_star["sound"] = sound_reference(
        rising_star["sound"],
        "soundboard.triggers.rising_star.sound",
        optional=True,
    )
    win_rate = rising_star["win_rate"]
    if (
        isinstance(win_rate, bool)
        or not isinstance(win_rate, (int, float))
        or not math.isfinite(win_rate)
        or not 0 <= win_rate <= 1
    ):
        raise SettingsError(
            "soundboard.triggers.rising_star.win_rate must be from 0 through 1"
        )
    for setting in ("min_matches", "max_matches"):
        value = rising_star[setting]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SettingsError(
                f"soundboard.triggers.rising_star.{setting} must be a non-negative integer"
            )
    if rising_star["max_matches"] <= rising_star["min_matches"]:
        raise SettingsError(
            "soundboard.triggers.rising_star.max_matches must be greater than min_matches"
        )
    triggers["rising_star"] = rising_star
    yusho_contender = triggers["yusho_contender"]
    if not isinstance(yusho_contender, dict):
        raise SettingsError("soundboard.triggers.yusho_contender must be a mapping")
    unknown_yusho_keys = set(yusho_contender) - {"sound"}
    if unknown_yusho_keys:
        raise SettingsError(
            "Unknown soundboard.triggers.yusho_contender setting: "
            f"{sorted(unknown_yusho_keys)[0]}"
        )
    yusho_contender = {"sound": yusho_contender.get("sound")}
    yusho_contender["sound"] = sound_reference(
        yusho_contender["sound"],
        "soundboard.triggers.yusho_contender.sound",
        optional=True,
    )
    triggers["yusho_contender"] = yusho_contender
    if triggers["enabled"]:
        if watched_wrestlers and triggers["watched_wrestlers_sound"] is None:
            raise SettingsError(
                "soundboard.triggers.watched_wrestlers_sound is required when watched "
                "wrestlers are configured and triggers are enabled"
            )
        if not (
            specific_wrestlers
            or watched_wrestlers and triggers["watched_wrestlers_sound"]
            or rising_star["sound"]
            or yusho_contender["sound"]
        ):
            raise SettingsError(
                "soundboard.triggers.enabled requires at least one configured sound rule"
            )
    settings["soundboard"] = {
        "sounds": validated_sounds,
        "triggers": triggers,
    }

    control = settings.get("control")
    if not isinstance(control, dict):
        raise SettingsError("control must be a YAML mapping")
    unknown_control_keys = set(control) - set(default_settings()["control"])
    if unknown_control_keys:
        raise SettingsError(
            f"Unknown control setting: {sorted(unknown_control_keys)[0]}"
        )
    control = {**default_settings()["control"], **control}
    if control["mode"] not in ("manual", "automated"):
        raise SettingsError("control.mode must be 'manual' or 'automated'")
    if not isinstance(control["pre_match_pinned"], bool):
        raise SettingsError("control.pre_match_pinned must be true or false")
    for group in ("salaried", "unsalaried"):
        setting = f"pre_match_{group}_seconds"
        control[setting] = _positive_number(
            control[setting], f"control.{setting}", allow_zero=True
        )
    settings["control"] = control

    ocr = settings.get("ocr")
    if not isinstance(ocr, dict):
        raise SettingsError("ocr must be a YAML mapping")
    unknown_ocr_keys = set(ocr) - set(default_settings()["ocr"])
    if unknown_ocr_keys:
        raise SettingsError(f"Unknown OCR setting: {sorted(unknown_ocr_keys)[0]}")
    ocr = {**default_settings()["ocr"], **ocr}
    capture_regions = ocr.get("capture_regions")
    if not isinstance(capture_regions, dict):
        raise SettingsError("ocr.capture_regions must be a YAML mapping")
    unknown_capture_region_keys = set(capture_regions) - {"scoresheet"}
    if unknown_capture_region_keys:
        raise SettingsError(
            "Unknown OCR capture region: "
            f"{sorted(unknown_capture_region_keys)[0]}"
        )
    raw_scoresheet = capture_regions.get("scoresheet")
    if raw_scoresheet is None:
        raise SettingsError("ocr.capture_regions.scoresheet is required")
    capture_region = _validate_bounds(
        raw_scoresheet, "ocr.capture_regions.scoresheet"
    )
    ocr["capture_regions"] = {"scoresheet": capture_region}
    layout_box = ocr.get("layout_box")
    if layout_box is not None:
        layout_box = _validate_bounds(layout_box, "ocr.layout_box")
        if (
            layout_box["x"] + layout_box["width"] > capture_region["width"]
            or layout_box["y"] + layout_box["height"] > capture_region["height"]
        ):
            raise SettingsError(
                "ocr.layout_box must fit inside ocr.capture_regions.scoresheet"
            )
    ocr["layout_box"] = layout_box
    if not isinstance(ocr["enabled"], bool):
        raise SettingsError("ocr.enabled must be true or false")
    if (
        isinstance(ocr["monitor"], bool)
        or not isinstance(ocr["monitor"], int)
        or ocr["monitor"] < 1
    ):
        raise SettingsError("ocr.monitor must be a monitor number of 1 or greater")
    ocr["interval_seconds"] = _positive_number(
        ocr["interval_seconds"], "ocr.interval_seconds"
    )
    if (
        isinstance(ocr["stable_readings"], bool)
        or not isinstance(ocr["stable_readings"], int)
        or ocr["stable_readings"] < 1
    ):
        raise SettingsError("ocr.stable_readings must be an integer of 1 or greater")
    confidence = ocr["minimum_confidence"]
    if (
        isinstance(confidence, bool)
        or not isinstance(confidence, (int, float))
        or not math.isfinite(confidence)
        or not 0 <= confidence <= 1
    ):
        raise SettingsError("ocr.minimum_confidence must be a number from 0 through 1")
    boxes = ocr["name_boxes"]
    if not isinstance(boxes, dict) or not all(
        isinstance(boxes.get(side), dict) for side in ("left", "right")
    ):
        raise SettingsError("ocr.name_boxes must contain left and right pixel rectangles")
    normalized_boxes: dict[str, dict[str, int]] = {}
    for side in ("left", "right"):
        normalized_boxes[side] = _validate_bounds(
            boxes[side], f"ocr.name_boxes.{side}"
        )
        box = normalized_boxes[side]
        if (
            box["x"] + box["width"] > capture_region["width"]
            or box["y"] + box["height"] > capture_region["height"]
        ):
            raise SettingsError(
                f"ocr.name_boxes.{side} must fit inside ocr.capture_regions.scoresheet"
            )
    ocr["name_boxes"] = normalized_boxes
    settings["ocr"] = ocr

    overlay = settings.get("overlay")
    if not isinstance(overlay, dict):
        raise SettingsError("overlay must be a YAML mapping")
    overlay_defaults = default_settings()["overlay"]
    unknown_overlay_keys = set(overlay) - set(overlay_defaults)
    if unknown_overlay_keys:
        raise SettingsError(
            f"Unknown overlay setting: {sorted(unknown_overlay_keys)[0]}"
        )
    for key in overlay_defaults:
        section = overlay.get(key, {})
        if not isinstance(section, dict):
            raise SettingsError(f"overlay.{key} must be an object")
        allowed_keys = {"font_family", "colors"}
        if key != "control":
            allowed_keys.update({"width", "height", "border"})
        allowed_keys.add("font_sizes")
        if key in BOX_OVERLAYS:
            allowed_keys.update({"opacity", "text_opacity"})
        if key in ("scoreboard", "slimhalf", "slimfull"):
            allowed_keys.add("show_current_score")
            allowed_keys.add("show_stable_name")
        if key == "upcomingmatches":
            allowed_keys.update({"match_count", "swipe_duration_ms"})
        if key in ("slimhalf", "slimfull"):
            allowed_keys.update({"show_upcoming_matches", "upcoming_matches_count"})
        unknown_keys = set(section) - allowed_keys
        if unknown_keys:
            raise SettingsError(
                f"Unknown overlay.{key} setting: {sorted(unknown_keys)[0]}"
            )
        if "colors" in section and not isinstance(section["colors"], dict):
            raise SettingsError(f"overlay.{key}.colors must be an object")
        if "font_sizes" in section and not isinstance(section["font_sizes"], dict):
            raise SettingsError(f"overlay.{key}.font_sizes must be an object")
    overlay = {
        key: {
            **overlay_defaults[key],
            **overlay.get(key, {}),
            "colors": {
                **overlay_defaults[key]["colors"],
                **overlay.get(key, {}).get("colors", {}),
            },
            "font_sizes": {
                **overlay_defaults[key]["font_sizes"],
                **overlay.get(key, {}).get("font_sizes", {}),
            },
        }
        for key in overlay_defaults
    }
    for key in BOX_OVERLAYS:
        raw_border = overlay.get(key, {}).get("border")
        overlay[key]["border"] = _validate_overlay_border(
            raw_border, overlay_defaults[key]["border"], f"overlay.{key}"
        )
    for key in overlay_defaults:
        extra_colors = {"current_score": "#e8bd68"}
        if key in ("scoreboard", "slimhalf", "slimfull"):
            extra_colors["stable_name"] = "#d4d8de"
        if key in ("slimhalf", "slimfull"):
            extra_colors["upcoming_matches"] = "#ffffff"
        if key in BOX_OVERLAYS and "border" in overlay.get(key, {}).get("colors", {}):
            extra_colors["border"] = overlay[key]["border"]["color"]
        overlay[key] = _validate_overlay_style(
            overlay[key], f"overlay.{key}", extra_colors=extra_colors
        )
        if key in BOX_OVERLAYS and "border" in overlay.get(key, {}).get("colors", {}):
            raw_b = overlay.get(key, {}).get("border")
            if not isinstance(raw_b, dict) or "color" not in raw_b:
                overlay[key]["border"]["color"] = overlay[key]["colors"]["border"]
    font_size_defaults = {
        "control": DEFAULT_CONTROL_FONT_SIZES,
        "scoreboard": DEFAULT_SCOREBOARD_FONT_SIZES,
        "prematch": DEFAULT_PREMATCH_FONT_SIZES,
        "prematchv2": DEFAULT_PREMATCH_FONT_SIZES,
        "slimhalf": DEFAULT_SLIMHALF_FONT_SIZES,
        "slimfull": DEFAULT_SLIMFULL_FONT_SIZES,
        "upcomingmatches": DEFAULT_SLIM_FONT_SIZES,
        "matchhistory": DEFAULT_SLIM_FONT_SIZES,
        "divisionupcoming": DEFAULT_SLIM_FONT_SIZES,
    }
    for key, defaults in font_size_defaults.items():
        overlay[key]["font_sizes"] = _validate_overlay_font_sizes(
            overlay[key]["font_sizes"], defaults, f"overlay.{key}"
        )
    for key in BOX_OVERLAYS:
        for dimension in ("width", "height"):
            value = overlay[key].get(dimension)
            overlay[key][dimension] = _positive_number(
                value, f"overlay.{key}.{dimension}"
            )
            if not isinstance(overlay[key][dimension], int):
                raise SettingsError(f"overlay.{key}.{dimension} must be an integer")
    for key in BOX_OVERLAYS:
        for opacity_key in ("opacity", "text_opacity"):
            opacity = overlay[key][opacity_key]
            if (
                isinstance(opacity, bool)
                or not isinstance(opacity, (int, float))
                or not math.isfinite(opacity)
                or not 0 <= opacity <= 1
            ):
                raise SettingsError(
                    f"overlay.{key}.{opacity_key} must be a number from 0 through 1"
                )
    for key in ("scoreboard", "slimhalf", "slimfull"):
        if not isinstance(overlay[key]["show_current_score"], bool):
            raise SettingsError(
                f"overlay.{key}.show_current_score must be true or false"
            )
        if not isinstance(overlay[key]["show_stable_name"], bool):
            raise SettingsError(
                f"overlay.{key}.show_stable_name must be true or false"
            )
    for key in ("slimhalf", "slimfull"):
        if not isinstance(overlay[key]["show_upcoming_matches"], bool):
            raise SettingsError(
                f"overlay.{key}.show_upcoming_matches must be true or false"
            )
        count = overlay[key]["upcoming_matches_count"]
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise SettingsError(
                f"overlay.{key}.upcoming_matches_count must be an integer of 1 or greater"
            )
    upcoming_match_count = overlay["upcomingmatches"]["match_count"]
    if (
        isinstance(upcoming_match_count, bool)
        or not isinstance(upcoming_match_count, int)
        or upcoming_match_count < 1
    ):
        raise SettingsError(
            "overlay.upcomingmatches.match_count must be an integer of 1 or greater"
        )
    upcoming_swipe_duration = overlay["upcomingmatches"]["swipe_duration_ms"]
    if (
        isinstance(upcoming_swipe_duration, bool)
        or not isinstance(upcoming_swipe_duration, int)
        or upcoming_swipe_duration < 1
    ):
        raise SettingsError(
            "overlay.upcomingmatches.swipe_duration_ms must be an integer of 1 or greater"
        )
    settings["overlay"] = overlay

    templates = settings.get("templates")
    if not isinstance(templates, dict):
        raise SettingsError("templates must be a YAML mapping")
    template_defaults = default_settings()["templates"]
    unknown_template_keys = set(templates) - set(template_defaults)
    if unknown_template_keys:
        raise SettingsError(f"Unknown template setting: {sorted(unknown_template_keys)[0]}")
    templates = {**template_defaults, **templates}
    for key, value in templates.items():
        if (
            not isinstance(value, str)
            or not value
            or Path(value).name != value
            or Path(value).suffix.lower() != ".html"
        ):
            raise SettingsError(f"templates.{key} must be an HTML filename without a path")
    settings["templates"] = templates

    return settings


def load_settings(path: Path, override_path: Path | None = None) -> dict[str, Any]:
    settings = _read_settings_file(path)
    overrides = _read_settings_file(override_path) if override_path is not None else {}
    return validate_settings(_merge_settings(settings, overrides))


def _read_settings_file(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as config_file:
            raw = yaml.safe_load(config_file)
    except FileNotFoundError as error:
        raise SettingsError(
            f"Settings file not found: {path}. Create it as a YAML settings file; see README.md."
        ) from error
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        location = (
            f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        )
        problem = getattr(error, "problem", None) or str(error)
        raise SettingsError(f"Invalid YAML in {path}{location}: {problem}") from error
    except UnicodeDecodeError as error:
        raise SettingsError(f"Settings file {path} must be UTF-8 encoded YAML") from error
    except OSError as error:
        raise SettingsError(f"Unable to read settings file {path}: {error}") from error
    if not isinstance(raw, dict):
        raise SettingsError(f"Settings file {path} must contain a YAML mapping")
    return raw


def _merge_settings(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_settings(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def _remove_setting_path(settings: dict[str, Any], path: tuple[str, ...]) -> bool:
    if not path:
        raise ValueError("A deprecated settings path cannot be empty")
    current = settings
    for key in path[:-1]:
        child = current.get(key)
        if not isinstance(child, dict):
            return False
        current = child
    if path[-1] not in current:
        return False
    del current[path[-1]]
    return True


def _contains_path(settings: dict[str, Any], path: tuple[str, ...]) -> bool:
    current: Any = settings
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return False
        current = current[key]
    return True


def _set_path(settings: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    current = settings
    for key in path[:-1]:
        child = current.get(key)
        if not isinstance(child, dict):
            child = {}
            current[key] = child
        current = child
    current[path[-1]] = copy.deepcopy(value)


def _changed_paths(
    previous: dict[str, Any], updated: dict[str, Any], prefix: tuple[str, ...] = ()
) -> list[tuple[str, ...]]:
    changed: list[tuple[str, ...]] = []
    for key in previous.keys() | updated.keys():
        old_value = previous.get(key)
        new_value = updated.get(key)
        path = (*prefix, key)
        if isinstance(old_value, dict) and isinstance(new_value, dict):
            changed.extend(_changed_paths(old_value, new_value, path))
        elif old_value != new_value:
            changed.append(path)
    return changed


def _write_settings_file(path: Path, settings: dict[str, Any], logger: logging.Logger) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as config_file:
            yaml.safe_dump(
                settings,
                config_file,
                allow_unicode=True,
                default_flow_style=False,
                sort_keys=False,
            )
            config_file.flush()
            os.fsync(config_file.fileno())
        os.replace(temporary, path)
    except OSError as error:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            logger.exception("Unable to remove temporary settings file %s", temporary)
        raise SettingsError(f"Unable to save settings file {path}: {error}") from error


def initialize_config_file(
    path: Path,
    logger: logging.Logger,
    *,
    enable_ocr: bool = True,
    deprecated_paths: tuple[tuple[str, ...], ...] = DEPRECATED_CONFIG_PATHS,
) -> None:
    """Create or safely update the app's managed default config."""
    base_settings = validate_settings(default_settings(enable_ocr=enable_ocr))
    if not path.exists():
        _write_settings_file(path, base_settings, logger)
        return

    user_settings = _read_settings_file(path)
    removed_deprecated_setting = False
    for deprecated_path in deprecated_paths:
        if _remove_setting_path(user_settings, deprecated_path):
            removed_deprecated_setting = True
    updated_settings = validate_settings(_merge_settings(base_settings, user_settings))
    if removed_deprecated_setting or updated_settings != user_settings:
        _write_settings_file(path, updated_settings, logger)


def _settings_file_signature(path: Path) -> tuple[int, int]:
    try:
        stat = path.stat()
    except OSError as error:
        raise SettingsError(f"Unable to inspect settings file {path}: {error}") from error
    return stat.st_mtime_ns, stat.st_size


class SettingsWatcher:
    def __init__(
        self,
        path: Path,
        interval_seconds: float,
        on_change: Callable[[dict[str, Any]], None],
        logger: logging.Logger,
        override_path: Path | None = None,
    ) -> None:
        self.path = path
        self.override_path = override_path
        self.interval_seconds = interval_seconds
        self.on_change = on_change
        self.logger = logger
        self._stop = Event()
        self._lock = RLock()
        self._base_raw = _read_settings_file(path)
        self._override_raw = (
            _read_settings_file(override_path) if override_path is not None else {}
        )
        self._settings = validate_settings(
            _merge_settings(self._base_raw, self._override_raw)
        )
        self._signature = self._file_signature()
        self._last_error: str | None = None
        self._thread = Thread(target=self._watch, name="settings-watcher", daemon=True)
        self._thread.start()

    def _file_signature(self) -> tuple[tuple[int, int], ...]:
        paths = (self.path,) if self.override_path is None else (
            self.path,
            self.override_path,
        )
        return tuple(_settings_file_signature(path) for path in paths)

    def _load_layers(self) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
        base_raw = _read_settings_file(self.path)
        override_raw = (
            _read_settings_file(self.override_path)
            if self.override_path is not None
            else {}
        )
        settings = validate_settings(_merge_settings(base_raw, override_raw))
        return base_raw, override_raw, settings

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._settings)

    @property
    def last_error(self) -> str | None:
        with self._lock:
            return self._last_error

    def write(self, settings: dict[str, Any]) -> dict[str, Any]:
        validated = validate_settings(settings)
        if self.override_path is None:
            _write_settings_file(self.path, validated, self.logger)
            base_raw, override_raw = validated, {}
        else:
            with self._lock:
                previous = copy.deepcopy(self._settings)
                base_raw = copy.deepcopy(self._base_raw)
                override_raw = copy.deepcopy(self._override_raw)
            base_changed = False
            override_changed = False
            for path in _changed_paths(previous, validated):
                if _contains_path(override_raw, path):
                    _set_path(override_raw, path, self._get_path(validated, path))
                    override_changed = True
                else:
                    _set_path(base_raw, path, self._get_path(validated, path))
                    base_changed = True
            validated = validate_settings(_merge_settings(base_raw, override_raw))
            if override_changed:
                _write_settings_file(self.override_path, override_raw, self.logger)
            if base_changed:
                _write_settings_file(self.path, base_raw, self.logger)
        self.apply(validated)
        with self._lock:
            self._base_raw = base_raw
            self._override_raw = override_raw
        self._signature = self._file_signature()
        return validated

    @staticmethod
    def _get_path(settings: dict[str, Any], path: tuple[str, ...]) -> Any:
        current: Any = settings
        for key in path:
            current = current[key]
        return current

    def apply(self, settings: dict[str, Any]) -> None:
        validated = validate_settings(settings)
        self.on_change(validated)
        with self._lock:
            self._settings = validated
            self._last_error = None
            self.interval_seconds = validated["server"]["watch_interval_seconds"]

    def _watch(self) -> None:
        while not self._stop.wait(float(self.interval_seconds)):
            try:
                signature = self._file_signature()
                if signature == self._signature:
                    continue
                base_raw, override_raw, settings = self._load_layers()
                self.apply(settings)
                with self._lock:
                    self._base_raw = base_raw
                    self._override_raw = override_raw
                self._signature = signature
            except (SettingsError, OSError, ValueError) as error:
                try:
                    self._signature = self._file_signature()
                except SettingsError:
                    self._signature = None
                with self._lock:
                    self._last_error = str(error)
                self.logger.error("Settings reload failed; keeping the last valid settings: %s", error)

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=max(1.0, float(self.interval_seconds) + 0.5))
