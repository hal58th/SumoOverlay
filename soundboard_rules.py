"""Automatic sound selection for newly selected bouts."""

from __future__ import annotations

from typing import Any


def select_automatic_sounds(
    state: dict[str, Any], triggers: dict[str, Any]
) -> list[tuple[str, str]]:
    if not triggers["enabled"]:
        return []

    sides = ("east", "west")
    participants = [
        (side, state.get(side, {}).get("name"))
        for side in sides
    ]
    named_participants = [
        (side, name, name.strip().casefold())
        for side, name in participants
        if isinstance(name, str) and name.strip()
    ]

    specific = {
        wrestler.strip().casefold(): sound_id
        for wrestler, sound_id in triggers["specific_wrestlers"].items()
    }
    selected: list[tuple[str, str]] = []
    selected_ids: set[str] = set()

    def add_sound(sound_id: str | None, reason: str) -> None:
        if sound_id and sound_id not in selected_ids:
            selected.append((sound_id, reason))
            selected_ids.add(sound_id)

    for _, name, normalized_name in named_participants:
        sound_id = specific.get(normalized_name)
        if sound_id:
            add_sound(sound_id, f"Specific wrestler: {name}")

    watched = {name.casefold() for name in triggers["watched_wrestlers"]}
    watched_sound = triggers["watched_wrestlers_sound"]
    if watched_sound:
        for _, name, normalized_name in named_participants:
            if normalized_name in watched:
                add_sound(watched_sound, f"Watched wrestler: {name}")
                break

    rising_star = triggers["rising_star"]
    rising_sound = rising_star["sound"]
    profiles = state.get("wrestlerProfiles")
    rising_names: list[str] = []
    if rising_sound and isinstance(profiles, dict):
        for side, name, _ in named_participants:
            profile = profiles.get(side)
            lifetime = profile.get("lifetime") if isinstance(profile, dict) else None
            if not isinstance(lifetime, dict):
                continue
            wins = lifetime.get("wins")
            matches = lifetime.get("matches")
            if (
                isinstance(wins, bool)
                or not isinstance(wins, int)
                or isinstance(matches, bool)
                or not isinstance(matches, int)
                or matches <= rising_star["min_matches"]
                or matches >= rising_star["max_matches"]
                or wins < 0
                or wins > matches
            ):
                continue
            if wins / matches > rising_star["win_rate"]:
                rising_names.append(name)

    if rising_names:
        add_sound(rising_sound, f"Rising star: {', '.join(rising_names)}")

    yusho_sound = triggers["yusho_contender"]["sound"]
    yusho_contender_ids = set(state.get("yushoContenderIds", []))
    yusho_names = [
        name
        for side, name, _ in named_participants
        if state.get(side, {}).get("rikishiId") in yusho_contender_ids
    ]
    if yusho_names:
        add_sound(yusho_sound, f"Yusho contender: {', '.join(yusho_names)}")
    return selected
