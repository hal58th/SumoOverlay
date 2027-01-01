"""API access and spoiler-safe bout data preparation."""

from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock, local
from typing import Any, TypeVar
from urllib.parse import quote

import requests


DIVISION_ORDER = ("Jonokuchi", "Jonidan", "Sandanme", "Makushita", "Juryo", "Makuuchi")
RANK_ORDER = {
    name: index
    for index, name in enumerate(
        (
            "Mae-zumo",
            "Jonokuchi",
            "Jonidan",
            "Sandanme",
            "Makushita",
            "Juryo",
            "Maegashira",
            "Komusubi",
            "Sekiwake",
            "Ozeki",
            "Yokozuna",
        )
    )
}
# Division numbers count down from the top division: 1 = Makuuchi, 6 = Jonokuchi.
DIVISION_NAMES = {
    index: name for index, name in enumerate(reversed(DIVISION_ORDER), start=1)
}
LookupValue = TypeVar("LookupValue")


class SumoApiError(RuntimeError):
    """Raised when the sumo-api.com response cannot safely be used."""


def _basho_day_key(match: dict[str, Any], label: str) -> tuple[str, int]:
    basho_id = match.get("bashoId")
    if not isinstance(basho_id, str) or len(basho_id) != 6 or not basho_id.isdigit():
        raise SumoApiError(f"sumo-api.com returned an invalid basho ID in {label}")
    day = _required_int(match.get("day"), f"{label} day")
    if not 1 <= day <= 16:
        raise SumoApiError(f"sumo-api.com returned an invalid {label} day")
    return basho_id, day


def _match_order_key(match: dict[str, Any], label: str) -> tuple[str, int, int, int]:
    basho_id, day = _basho_day_key(match, label)
    division = match.get("division")
    if division not in DIVISION_ORDER:
        raise SumoApiError(f"sumo-api.com returned an invalid division in {label}")
    return (
        basho_id,
        day,
        DIVISION_ORDER.index(division),
        _required_int(match.get("matchNo"), f"{label} match number"),
    )


def _is_fusen_match(match: dict[str, Any]) -> bool:
    """Return True when a match was decided by absence / win by default."""
    kimarite = match.get("kimarite")
    if not isinstance(kimarite, str):
        return False
    return kimarite.strip().lower() in {"fusen", "fusensho", "fusenpai"}


@dataclass(frozen=True)
class BoutRecord:
    wins: int
    losses: int

    def to_dict(self) -> dict[str, int]:
        return {"wins": self.wins, "losses": self.losses}


@dataclass(frozen=True)
class BoutSide:
    rikishi_id: int
    name: str
    rank: str | None
    record: BoutRecord | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "rikishiId": self.rikishi_id,
            "name": self.name,
            "rank": self.rank,
            "record": self.record.to_dict() if self.record else None,
        }


@dataclass(frozen=True)
class Bout:
    match_no: int
    east: BoutSide
    west: BoutSide
    division: str = "Makuuchi"

    def to_payload(self, index: int, total: int) -> dict[str, Any]:
        return {
            "index": index,
            "total": total,
            "matchNo": self.match_no,
            "division": self.division,
            "east": self.east.to_dict(),
            "west": self.west.to_dict(),
        }


def _required_int(value: Any, label: str) -> int:
    if isinstance(value, bool):
        raise SumoApiError(f"sumo-api.com returned an invalid {label}")
    try:
        return int(value)
    except (TypeError, ValueError) as error:
        raise SumoApiError(f"sumo-api.com returned an invalid {label}") from error


def _required_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SumoApiError(f"sumo-api.com returned a missing or invalid {label}")
    return value.strip()


def _rank_order_key(rank: Any) -> tuple[int, int] | None:
    if not isinstance(rank, str):
        return None
    rank = rank.strip()
    if rank == "Mae-zumo":
        return (RANK_ORDER["Mae-zumo"], 0)
    parts = rank.split()
    if (
        len(parts) != 3
        or parts[0] not in RANK_ORDER
        or not parts[1].isdigit()
        or parts[2] not in ("East", "West")
    ):
        return None
    return (RANK_ORDER[parts[0]], -int(parts[1]))


def _parse_matches(payload: dict[str, Any], day: int) -> list[dict[str, Any]]:
    matches = payload.get("torikumi")
    # A missing or null torikumi key means the division schedule is not yet
    # published (e.g. an upcoming basho whose lower-division bouts haven't
    # been entered yet).  Treat it as an empty list so callers can skip the
    # division gracefully rather than aborting the whole load.
    if matches is None:
        return []
    if not isinstance(matches, list):
        raise SumoApiError(f"sumo-api.com returned no torikumi list for day {day}")

    parsed: list[dict[str, Any]] = []
    for match in matches:
        if not isinstance(match, dict):
            raise SumoApiError(f"sumo-api.com returned an invalid bout for day {day}")
        parsed.append(match)
    return sorted(parsed, key=lambda match: _required_int(match.get("matchNo"), "match number"))


def _participant_ids(matches: list[dict[str, Any]]) -> set[int]:
    result: set[int] = set()
    for match in matches:
        result.add(_required_int(match.get("eastId"), "east rikishi ID"))
        result.add(_required_int(match.get("westId"), "west rikishi ID"))
    return result


def build_bouts(
    prior_days: list[list[dict[str, Any]]],
    current_day: list[dict[str, Any]],
) -> list[Bout]:
    """Build per-bout records using only outcomes from earlier bouts."""
    wins: dict[int, int] = {}
    losses: dict[int, int] = {}
    known: dict[int, bool] = {}

    def apply_result(match: dict[str, Any]) -> None:
        east_id = _required_int(match.get("eastId"), "east rikishi ID")
        west_id = _required_int(match.get("westId"), "west rikishi ID")
        known.setdefault(east_id, True)
        known.setdefault(west_id, True)

        raw_winner = match.get("winnerId")
        # sumo-api.com uses 0 (integer zero) for not-yet-played bouts in
        # an upcoming basho, in addition to the standard null/None used for
        # completed bashos with unknown outcomes.
        if raw_winner is None or raw_winner == 0:
            known[east_id] = False
            known[west_id] = False
            return

        winner_id = _required_int(raw_winner, "winner ID")
        if winner_id == east_id:
            wins[east_id] = wins.get(east_id, 0) + 1
            losses[west_id] = losses.get(west_id, 0) + 1
        elif winner_id == west_id:
            wins[west_id] = wins.get(west_id, 0) + 1
            losses[east_id] = losses.get(east_id, 0) + 1
        else:
            raise SumoApiError("sumo-api.com winner ID does not match either bout participant")

    for day_matches in prior_days:
        for match in day_matches:
            apply_result(match)

    bouts: list[Bout] = []
    for match in current_day:
        east_id = _required_int(match.get("eastId"), "east rikishi ID")
        west_id = _required_int(match.get("westId"), "west rikishi ID")
        known.setdefault(east_id, True)
        known.setdefault(west_id, True)

        def record_for(rikishi_id: int) -> BoutRecord | None:
            if not known.get(rikishi_id, True):
                return None
            return BoutRecord(wins.get(rikishi_id, 0), losses.get(rikishi_id, 0))

        bouts.append(
            Bout(
                match_no=_required_int(match.get("matchNo"), "match number"),
                east=BoutSide(
                    rikishi_id=east_id,
                    name=_required_text(match.get("eastShikona"), "east English shikona"),
                    rank=match.get("eastRank") if isinstance(match.get("eastRank"), str) else None,
                    record=record_for(east_id),
                ),
                west=BoutSide(
                    rikishi_id=west_id,
                    name=_required_text(match.get("westShikona"), "west English shikona"),
                    rank=match.get("westRank") if isinstance(match.get("westRank"), str) else None,
                    record=record_for(west_id),
                ),
                division=match.get("division", "Makuuchi"),
            )
        )
        apply_result(match)
    return bouts


def _build_kanji_lookup(
    entries: list[tuple[str, LookupValue]],
) -> dict[str, LookupValue]:
    lookup: dict[str, LookupValue] = {}
    ambiguous: set[str] = set()

    for japanese, value in entries:
        ring_name = japanese.split("(", 1)[0].split("（", 1)[0].strip()
        variants = {
            japanese,
            "".join(japanese.split()),
            ring_name,
            "".join(ring_name.split()),
        }
        first_name = ring_name.split()[0] if ring_name.split() else ring_name
        variants.add(first_name)
        variants.add("".join(first_name.split()))

        for variant in variants:
            if not variant:
                continue
            previous = lookup.get(variant)
            if previous is not None and previous != value:
                ambiguous.add(variant)
            else:
                lookup[variant] = value

    for variant in ambiguous:
        lookup.pop(variant, None)
    return lookup


def build_kanji_lookup(profiles: list[dict[str, Any]]) -> dict[str, str]:
    """Map API Japanese shikona variants directly to API English shikona."""
    entries = [
        (
            _required_text(profile.get("shikonaJp"), "Japanese shikona"),
            _required_text(profile.get("shikonaEn"), "English shikona"),
        )
        for profile in profiles
    ]
    return _build_kanji_lookup(entries)


class SumoApiClient:
    def __init__(
        self,
        base_url: str = "https://sumo-api.com/api",
        timeout: float = 30.0,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = session
        self._thread_sessions = local()

    def _get_json(self, url: str) -> dict[str, Any]:
        try:
            session = self.session
            if session is None:
                session = getattr(self._thread_sessions, "session", None)
                if session is None:
                    session = requests.Session()
                    self._thread_sessions.session = session
            response = session.get(url, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as error:
            raise SumoApiError(f"Unable to fetch sumo-api.com data: {error}") from error

        try:
            payload = response.json()
        except ValueError as error:
            raise SumoApiError("sumo-api.com returned invalid JSON") from error
        if not isinstance(payload, dict):
            raise SumoApiError("sumo-api.com returned an invalid response")
        return payload

    def fetch_torikumi(self, basho_id: str, division: str, day: int) -> list[dict[str, Any]]:
        division_path = quote(division, safe="")
        payload = self._get_json(
            f"{self.base_url}/basho/{basho_id}/torikumi/{division_path}/{day}"
        )
        matches = _parse_matches(payload, day)
        for match in matches:
            match["division"] = division
        return matches

    def fetch_rikishi(self, rikishi_id: int) -> dict[str, Any]:
        return self._get_json(f"{self.base_url}/rikishi/{rikishi_id}")

    def fetch_rikishi_stats(self, rikishi_id: int) -> dict[str, Any]:
        return self._get_json(f"{self.base_url}/rikishi/{rikishi_id}/stats")

    def fetch_rikishi_matches(self, rikishi_id: int) -> list[dict[str, Any]]:
        payload = self._get_json(f"{self.base_url}/rikishi/{rikishi_id}/matches")
        total = payload.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise SumoApiError("sumo-api.com returned an invalid rikishi match count")
        matches = payload.get("records")
        # When a rikishi has 0 career matches (e.g. debutants), sumo-api.com
        # returns "records": null with total=0. Treat this as an empty list.
        if matches is None and total == 0:
            return []
        if not isinstance(matches, list) or any(
            not isinstance(match, dict) for match in matches
        ):
            raise SumoApiError("sumo-api.com returned an invalid rikishi match list")
        if total > len(matches):
            raise SumoApiError(
                "sumo-api.com returned only part of the rikishi match history; "
                "cannot calculate a complete career record"
            )
        return matches

    def fetch_head_to_head(self, rikishi_id: int, opponent_id: int) -> list[dict[str, Any]]:
        payload = self._get_json(
            f"{self.base_url}/rikishi/{rikishi_id}/matches/{opponent_id}"
        )
        total = payload.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or total < 0:
            raise SumoApiError("sumo-api.com returned an invalid head-to-head match count")
        matches = payload.get("matches")
        # sumo-api.com returns "matches": null when total is 0 (wrestlers have
        # never met before).  Treat null + total=0 as an empty list.
        if matches is None and total == 0:
            return []
        if not isinstance(matches, list) or any(not isinstance(match, dict) for match in matches):
            raise SumoApiError("sumo-api.com returned an invalid head-to-head match list")
        if total > len(matches):
            raise SumoApiError(
                "sumo-api.com returned only part of the head-to-head history; "
                "cannot calculate a complete pre-match record"
            )
        return matches


class BashoSchedule:
    """Cached basho history with a refreshable current day for live manual control."""

    def __init__(
        self,
        client: SumoApiClient,
        basho_id: str,
        division: str | None,
        day: int,
    ) -> None:
        self.client = client
        self.basho_id = basho_id
        self.division = division
        self.day = day
        self._divisions = DIVISION_ORDER if division is None else (division,)
        self._h2h_cache: dict[tuple[int, int], list[dict[str, Any]]] = {}
        self._h2h_cache_lock = Lock()
        self._h2h_pair_locks: dict[tuple[int, int], Lock] = {}
        self._h2h_prefetch_pending: set[tuple[int, int]] = set()
        self._h2h_prefetch_executor = ThreadPoolExecutor(
            max_workers=3, thread_name_prefix="h2h-prefetch"
        )
        self._rikishi_cache: dict[int, dict[str, Any]] = {}
        self._rikishi_cache_lock = Lock()
        self._rikishi_locks: dict[int, Lock] = {}
        self._rikishi_stats_cache: dict[int, dict[str, Any]] = {}
        self._rikishi_stats_cache_lock = Lock()
        self._rikishi_stats_locks: dict[int, Lock] = {}
        self._career_matches_cache: dict[int, list[dict[str, Any]]] = {}
        self._prior_days = [
            self._fetch_day(current_day)
            for current_day in range(1, day)
        ]
        self._current_day = self._fetch_day(day)
        self._division_day_cache: dict[str, list[dict[str, Any]]] = {}
        self._division_day_cache_lock = Lock()
        self._bouts = build_bouts(self._prior_days, self._current_day)
        if not self._bouts:
            raise SumoApiError(
                f"No bouts were returned for {division or 'any division'}, day {day}. "
                "The schedule may not be published yet for this basho and division."
            )
        self._profile_ids = sorted(_participant_ids(self._current_day))
        self._kanji_lookup: dict[str, str] | None = None
        self._kanji_id_lookup: dict[str, int] | None = None
        self._future_day_lookup_cache: dict[
            int, tuple[list[dict[str, Any]], dict[str, int]]
        ] = {}
        self._future_day_lookup_lock = Lock()

    def _fetch_day(self, day: int) -> list[dict[str, Any]]:
        if len(self._divisions) == 1:
            matches = self.client.fetch_torikumi(self.basho_id, self._divisions[0], day)
        else:
            with ThreadPoolExecutor(max_workers=len(self._divisions)) as executor:
                responses = executor.map(
                    lambda division: self.client.fetch_torikumi(
                        self.basho_id, division, day
                    ),
                    self._divisions,
                )
                matches = [match for response in responses for match in response]
        order = {division: index for index, division in enumerate(DIVISION_ORDER)}
        return sorted(
            matches,
            key=lambda match: (
                order.get(match.get("division"), len(order)),
                _required_int(match.get("matchNo"), "match number"),
            ),
        )

    @property
    def kanji_lookup(self) -> dict[str, str]:
        self._load_kanji_lookups()
        return self._kanji_lookup or {}

    def _load_kanji_lookups(self) -> None:
        profile_ids = sorted(_participant_ids(self._current_day))
        if profile_ids != self._profile_ids:
            self._profile_ids = profile_ids
            self._kanji_lookup = None
            self._kanji_id_lookup = None
        if self._kanji_lookup is None or self._kanji_id_lookup is None:
            if not self._profile_ids:
                self._kanji_lookup = {}
                self._kanji_id_lookup = {}
                return
            with ThreadPoolExecutor(
                max_workers=min(8, len(self._profile_ids))
            ) as executor:
                profiles = list(executor.map(self._fetch_rikishi, self._profile_ids))
            self._kanji_lookup = build_kanji_lookup(profiles)
            self._kanji_id_lookup = _build_kanji_lookup(
                [
                    (
                        _required_text(profile.get("shikonaJp"), "Japanese shikona"),
                        rikishi_id,
                    )
                    for rikishi_id, profile in zip(self._profile_ids, profiles, strict=True)
                ]
            )

    @property
    def bouts(self) -> list[Bout]:
        return self._bouts

    def yusho_contender_ids(self, bout: Bout) -> set[int]:
        """Return top-division leaders before this bout on days 10 through 15."""
        if self.day <= 9 or bout.division != "Makuuchi":
            return set()

        participants: set[int] = set()
        wins: dict[int, int] = {}

        def apply_result(match: dict[str, Any], *, required: bool) -> bool:
            east_id = _required_int(match.get("eastId"), "Makuuchi east rikishi ID")
            west_id = _required_int(match.get("westId"), "Makuuchi west rikishi ID")
            participants.update((east_id, west_id))
            winner_id = match.get("winnerId")
            if winner_id is None or winner_id == 0:
                return not required
            winner_id = _required_int(winner_id, "Makuuchi winner ID")
            if winner_id not in (east_id, west_id):
                raise SumoApiError(
                    "sumo-api.com Makuuchi winner is not a bout participant"
                )
            wins[winner_id] = wins.get(winner_id, 0) + 1
            return True

        for day_matches in self._prior_days:
            for match in day_matches:
                if match.get("division", "Makuuchi") == "Makuuchi":
                    if not apply_result(match, required=True):
                        return set()

        current_matches = [
            match
            for match in self._current_day
            if match.get("division", "Makuuchi") == "Makuuchi"
        ]
        for match in current_matches:
            east_id = _required_int(match.get("eastId"), "Makuuchi east rikishi ID")
            west_id = _required_int(match.get("westId"), "Makuuchi west rikishi ID")
            participants.update((east_id, west_id))
            match_no = _required_int(match.get("matchNo"), "Makuuchi match number")
            if match_no >= bout.match_no:
                continue
            if not apply_result(match, required=True):
                return set()

        if not participants:
            return set()
        highest_score = max(wins.get(rikishi_id, 0) for rikishi_id in participants)
        return {
            rikishi_id
            for rikishi_id in (bout.east.rikishi_id, bout.west.rikishi_id)
            if wins.get(rikishi_id, 0) == highest_score
        }

    def tournament_match_history(self, bout: Bout) -> dict[str, list[dict[str, str]]]:
        """Return each participant's completed basho matches before this bout."""
        target = (
            self.basho_id,
            self.day,
            DIVISION_ORDER.index(bout.division),
            bout.match_no,
        )
        participants = {
            "east": bout.east.rikishi_id,
            "west": bout.west.rikishi_id,
        }
        histories: dict[str, list[tuple[tuple[str, int, int, int], dict[str, str]]]] = {
            "east": [],
            "west": [],
        }
        for day_matches in (*self._prior_days, self._current_day):
            for match in day_matches:
                match_key = _match_order_key(match, "tournament match history")
                if match_key >= target:
                    continue
                east_id = _required_int(match.get("eastId"), "tournament match east ID")
                west_id = _required_int(match.get("westId"), "tournament match west ID")
                winner_id = match.get("winnerId")
                if winner_id is None or winner_id == 0:
                    continue
                winner_id = _required_int(winner_id, "tournament match winner ID")
                if winner_id not in (east_id, west_id):
                    raise SumoApiError(
                        "sumo-api.com tournament match winner is not a bout participant"
                    )

                for side, rikishi_id in participants.items():
                    if rikishi_id not in (east_id, west_id):
                        continue
                    opponent_side = "west" if rikishi_id == east_id else "east"
                    opponent_name = _required_text(
                        match.get(f"{opponent_side}Shikona"),
                        "tournament match opponent English shikona",
                    )
                    histories[side].append(
                        (
                            match_key,
                            {
                                "opponent": opponent_name,
                                "result": "win" if winner_id == rikishi_id else "loss",
                            },
                        )
                    )

        return {
            side: [
                entry
                for _, entry in sorted(matches, key=lambda item: item[0], reverse=True)[:14]
            ]
            for side, matches in histories.items()
        }

    def division_upcoming_matches(self, bout: Bout) -> dict[str, Any]:
        """Return at most 21 bouts in this division, or the next available one."""
        division_index = DIVISION_ORDER.index(bout.division)
        same_division = [
            match
            for match in self._current_day
            if match.get("division") == bout.division
            and _required_int(match.get("matchNo"), "match number") > bout.match_no
        ]
        if same_division:
            target_division = bout.division
            matches = same_division
        elif len(self._divisions) > 1:
            following = [
                match
                for match in self._current_day
                if match.get("division") in DIVISION_ORDER
                and DIVISION_ORDER.index(match["division"]) > division_index
            ]
            if not following:
                return {"division": None, "matches": []}
            target_division = min(
                (match["division"] for match in following),
                key=DIVISION_ORDER.index,
            )
            matches = [
                match for match in following if match["division"] == target_division
            ]
        elif division_index + 1 < len(DIVISION_ORDER):
            target_division = DIVISION_ORDER[division_index + 1]
            with self._division_day_cache_lock:
                if target_division not in self._division_day_cache:
                    fetched = self.client.fetch_torikumi(
                        self.basho_id, target_division, self.day
                    )
                    for match in fetched:
                        match["division"] = target_division
                    self._division_day_cache[target_division] = fetched
                matches = self._division_day_cache[target_division]
        else:
            return {"division": None, "matches": []}

        return {
            "division": target_division,
            "matches": [
                {
                    "east": _required_text(match.get("eastShikona"), "east English shikona"),
                    "west": _required_text(match.get("westShikona"), "west English shikona"),
                }
                for match in matches[:21]
            ],
        }

    def refresh(self) -> list[Bout]:
        current_day = self._fetch_day(self.day)
        bouts = build_bouts(self._prior_days, current_day)
        if not bouts:
            raise SumoApiError(
                f"No bouts were returned for {self.division or 'any division'}, day {self.day}. "
                "The schedule may not be published yet for this basho and division."
            )
        self._current_day = current_day
        self._bouts = bouts
        return self._bouts

    def _fetch_rikishi(self, rikishi_id: int) -> dict[str, Any]:
        with self._rikishi_cache_lock:
            if rikishi_id in self._rikishi_cache:
                return self._rikishi_cache[rikishi_id]
            rikishi_lock = self._rikishi_locks.setdefault(rikishi_id, Lock())
        with rikishi_lock:
            with self._rikishi_cache_lock:
                if rikishi_id in self._rikishi_cache:
                    return self._rikishi_cache[rikishi_id]
            profile = self.client.fetch_rikishi(rikishi_id)
            with self._rikishi_cache_lock:
                self._rikishi_cache[rikishi_id] = profile
            return profile

    def _fetch_rikishi_stats(self, rikishi_id: int) -> dict[str, Any]:
        with self._rikishi_stats_cache_lock:
            if rikishi_id in self._rikishi_stats_cache:
                return self._rikishi_stats_cache[rikishi_id]
            stats_lock = self._rikishi_stats_locks.setdefault(rikishi_id, Lock())
        with stats_lock:
            with self._rikishi_stats_cache_lock:
                if rikishi_id in self._rikishi_stats_cache:
                    return self._rikishi_stats_cache[rikishi_id]
            stats = self.client.fetch_rikishi_stats(rikishi_id)
            with self._rikishi_stats_cache_lock:
                self._rikishi_stats_cache[rikishi_id] = stats
            return stats

    def wrestler_stable_names(self, bout: Bout) -> dict[str, str | None]:
        """Return the stable names for both participants without loading career history."""
        stable_names: dict[str, str | None] = {}
        for side, participant in (("east", bout.east), ("west", bout.west)):
            stable = self._fetch_rikishi(participant.rikishi_id).get("heya")
            stable_names[side] = (
                stable.strip() if isinstance(stable, str) and stable.strip() else None
            )
        return stable_names

    def wrestler_profiles(self, bout: Bout) -> dict[str, dict[str, Any]]:
        """Return broadcast-safe profile details for both participants."""
        profiles: dict[str, dict[str, Any]] = {}
        for side, participant in (("east", bout.east), ("west", bout.west)):
            profile = self._fetch_rikishi(participant.rikishi_id)

            def text_field(name: str) -> str | None:
                value = profile.get(name)
                return value.strip() if isinstance(value, str) and value.strip() else None

            def measurement_field(name: str) -> int | float | None:
                value = profile.get(name)
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or value <= 0
                ):
                    return None
                return value

            highest_rank = self._highest_rank(participant.rikishi_id)
            previous_rank, first_basho = self._previous_rank(participant.rikishi_id)
            profiles[side] = {
                "birthDate": text_field("birthDate"),
                "heya": text_field("heya"),
                "height": measurement_field("height"),
                "weight": measurement_field("weight"),
                "shusshin": text_field("shusshin"),
                "debut": text_field("debut"),
                "previousRank": previous_rank,
                "firstBasho": first_basho,
                "highestRank": highest_rank or text_field("currentRank") or participant.rank,
                "lifetime": self._lifetime_record(participant.rikishi_id, bout),
                "kinboshi": self._kinboshi_count(participant.rikishi_id),
                "titles": self._titles_count(participant.rikishi_id),
            }
        return profiles

    def _career_matches(self, rikishi_id: int) -> list[dict[str, Any]]:
        if rikishi_id not in self._career_matches_cache:
            self._career_matches_cache[rikishi_id] = self.client.fetch_rikishi_matches(
                rikishi_id
            )
        return self._career_matches_cache[rikishi_id]

    def _highest_rank(self, rikishi_id: int) -> str | None:
        highest: tuple[tuple[int, int], str] | None = None
        for match in self._career_matches(rikishi_id):
            for side in ("east", "west"):
                match_rikishi_id = _required_int(
                    match.get(f"{side}Id"), f"rikishi match {side} ID"
                )
                if match_rikishi_id != rikishi_id:
                    continue
                rank = match.get(f"{side}Rank")
                key = _rank_order_key(rank)
                if key is not None and (highest is None or key > highest[0]):
                    highest = (key, rank.strip())
        return highest[1] if highest else None

    def _previous_rank(self, rikishi_id: int) -> tuple[str | None, bool]:
        """Return the rank from the wrestler's last completed basho, plus a debut flag."""
        prior_basho: str | None = None
        ranks: dict[str, tuple[int, str]] = {}
        for match in self._career_matches(rikishi_id):
            basho_id, day = _basho_day_key(match, "rikishi match history")
            if basho_id >= self.basho_id:
                continue
            if prior_basho is None or basho_id > prior_basho:
                prior_basho = basho_id
            for side in ("east", "west"):
                match_rikishi_id = _required_int(
                    match.get(f"{side}Id"), f"rikishi match {side} ID"
                )
                if match_rikishi_id != rikishi_id:
                    continue
                rank = match.get(f"{side}Rank")
                if not isinstance(rank, str) or not rank.strip():
                    continue
                earliest = ranks.get(basho_id)
                if earliest is None or day < earliest[0]:
                    ranks[basho_id] = (day, rank.strip())
        if prior_basho is None:
            return None, True
        rank_entry = ranks.get(prior_basho)
        return (rank_entry[1] if rank_entry else None), False

    def _kinboshi_count(self, rikishi_id: int) -> int:
        target = (self.basho_id, self.day)
        count = 0
        for match in self._career_matches(rikishi_id):
            if _basho_day_key(match, "rikishi match history") >= target:
                continue
            winner_id = match.get("winnerId")
            if winner_id is None or winner_id == 0:
                continue
            winner_id = _required_int(winner_id, "rikishi match winner ID")
            if winner_id != rikishi_id:
                continue
            east_id = _required_int(match.get("eastId"), "rikishi match east ID")
            west_id = _required_int(match.get("westId"), "rikishi match west ID")
            if winner_id not in (east_id, west_id):
                raise SumoApiError(
                    "sumo-api.com rikishi match winner is not a match participant"
                )
            winner_side = "east" if winner_id == east_id else "west"
            opponent_side = "west" if winner_side == "east" else "east"
            winner_rank = match.get(f"{winner_side}Rank")
            opponent_rank = match.get(f"{opponent_side}Rank")
            if (
                isinstance(winner_rank, str)
                and winner_rank.startswith("Maegashira ")
                and isinstance(opponent_rank, str)
                and opponent_rank.startswith("Yokozuna ")
            ):
                count += 1
        return count

    def _titles_count(self, rikishi_id: int) -> int:
        fetch_stats = getattr(self.client, "fetch_rikishi_stats", None)
        if not callable(fetch_stats):
            return 0
        stats = self._fetch_rikishi_stats(rikishi_id)
        titles = stats.get("yushoByDivision")
        if isinstance(titles, dict):
            titles = titles.get("Makuuchi", 0)
        elif titles is None:
            titles = stats.get("yusho", 0)
        if isinstance(titles, bool) or not isinstance(titles, int) or titles < 0:
            raise SumoApiError("sumo-api.com returned an invalid rikishi title count")
        return titles

    def _lifetime_record(self, rikishi_id: int, bout: Bout) -> dict[str, int]:
        target = (self.basho_id, self.day)
        wins = 0
        losses = 0
        for match in self._career_matches(rikishi_id):
            match_key = _basho_day_key(match, "rikishi match history")
            if match_key >= target:
                continue
            winner_id = match.get("winnerId")
            if winner_id is None:
                continue
            winner_id = _required_int(winner_id, "rikishi match winner ID")
            east_id = _required_int(match.get("eastId"), "rikishi match east ID")
            west_id = _required_int(match.get("westId"), "rikishi match west ID")
            if rikishi_id not in (east_id, west_id) or winner_id not in (east_id, west_id):
                raise SumoApiError(
                    "sumo-api.com rikishi match does not match the requested wrestler"
                )
            if winner_id == rikishi_id:
                wins += 1
            else:
                losses += 1
        return {"wins": wins, "losses": losses, "matches": wins + losses}

    def prefetch_head_to_head(self, bouts: list[Bout]) -> None:
        for bout in bouts:
            pair = (
                min(bout.east.rikishi_id, bout.west.rikishi_id),
                max(bout.east.rikishi_id, bout.west.rikishi_id),
            )
            with self._h2h_cache_lock:
                if pair in self._h2h_cache or pair in self._h2h_prefetch_pending:
                    continue
                self._h2h_prefetch_pending.add(pair)
            future = self._h2h_prefetch_executor.submit(
                self._fetch_head_to_head_matches, pair
            )
            future.add_done_callback(
                lambda completed, pair=pair: self._head_to_head_prefetch_done(
                    pair, completed
                )
            )

    def _head_to_head_prefetch_done(
        self, pair: tuple[int, int], future: Future[list[dict[str, Any]]]
    ) -> None:
        with self._h2h_cache_lock:
            self._h2h_prefetch_pending.discard(pair)
        try:
            future.result()
        except SumoApiError as error:
            logging.getLogger(__name__).warning(
                "Unable to prefetch head-to-head data for rikishi %s and %s: %s",
                pair[0],
                pair[1],
                error,
            )

    def _fetch_head_to_head_matches(
        self, pair: tuple[int, int]
    ) -> list[dict[str, Any]]:
        with self._h2h_cache_lock:
            pair_lock = self._h2h_pair_locks.setdefault(pair, Lock())
        with pair_lock:
            with self._h2h_cache_lock:
                matches = self._h2h_cache.get(pair)
            if matches is None:
                matches = self.client.fetch_head_to_head(*pair)
                with self._h2h_cache_lock:
                    self._h2h_cache[pair] = matches
            return matches

    def head_to_head(self, bout: Bout) -> dict[str, Any]:
        pair = (
            min(bout.east.rikishi_id, bout.west.rikishi_id),
            max(bout.east.rikishi_id, bout.west.rikishi_id),
        )
        matches = self._fetch_head_to_head_matches(pair)

        target = (
            self.basho_id,
            self.day,
            DIVISION_ORDER.index(bout.division) if bout.division in DIVISION_ORDER else len(DIVISION_ORDER),
            bout.match_no,
        )
        east_wins = 0
        west_wins = 0
        history: list[str] = []
        prior_matches: list[tuple[tuple[str, int, int, int], int | None]] = []
        for match in matches:
            match_key = _match_order_key(match, "head-to-head history")
            if match_key >= target:
                continue
            if _is_fusen_match(match):
                continue
            winner_id = match.get("winnerId")
            if winner_id is not None:
                winner_id = _required_int(winner_id, "head-to-head winner ID")
                if winner_id not in (bout.east.rikishi_id, bout.west.rikishi_id):
                    raise SumoApiError(
                        "sumo-api.com head-to-head winner is not one of the bout participants"
                    )
            prior_matches.append((match_key, winner_id))

        for _, winner_id in sorted(prior_matches, key=lambda item: item[0]):
            if winner_id == bout.east.rikishi_id:
                east_wins += 1
                history.append("east")
            elif winner_id == bout.west.rikishi_id:
                west_wins += 1
                history.append("west")

        return {
            "eastWins": east_wins,
            "westWins": west_wins,
            "total": east_wins + west_wins,
            "history": history,
        }

    def find_bout_index_by_kanji(self, left_name: str, right_name: str) -> int | None:
        """Resolve one or both OCR-read Japanese names to one scheduled bout."""
        self._load_kanji_lookups()
        lookup = self._kanji_id_lookup or {}
        detected_ids: set[int] = set()
        for name in (left_name, right_name):
            if name:
                rikishi_id = lookup.get(name) or lookup.get("".join(name.split()))
                if rikishi_id is not None:
                    detected_ids.add(rikishi_id)
        if not detected_ids:
            return None

        matches = [
            index
            for index, bout in enumerate(self._bouts)
            if detected_ids & {bout.east.rikishi_id, bout.west.rikishi_id}
        ]
        return matches[0] if len(matches) == 1 else None

    def find_bout_on_next_day_by_kanji(
        self, left_name: str, right_name: str
    ) -> tuple[str, int] | None:
        """Resolve OCR names against the next day's bouts without rebuilding history."""
        next_day = self.day + 1
        if next_day > 15:
            return None

        with self._future_day_lookup_lock:
            cached = self._future_day_lookup_cache.get(next_day)
            if cached is None:
                matches = self._fetch_day(next_day)
                profile_ids = sorted(_participant_ids(matches))
                if profile_ids:
                    with ThreadPoolExecutor(
                        max_workers=min(8, len(profile_ids))
                    ) as executor:
                        profiles = list(
                            executor.map(self._fetch_rikishi, profile_ids)
                        )
                    name_lookup = _build_kanji_lookup(
                        [
                            (
                                _required_text(
                                    profile.get("shikonaJp"), "Japanese shikona"
                                ),
                                rikishi_id,
                            )
                            for rikishi_id, profile in zip(
                                profile_ids, profiles, strict=True
                            )
                        ]
                    )
                else:
                    name_lookup = {}
                cached = (matches, name_lookup)
                self._future_day_lookup_cache[next_day] = cached

        matches, name_lookup = cached
        detected_ids = {
            rikishi_id
            for name in (left_name, right_name)
            if name
            for rikishi_id in (name_lookup.get(name),)
            if rikishi_id is not None
        }
        if not detected_ids:
            return None

        matching_bouts = [
            (
                _required_text(match.get("division"), "division"),
                _required_int(match.get("matchNo"), "match number"),
            )
            for match in matches
            if detected_ids
            & {
                _required_int(match.get("eastId"), "east rikishi ID"),
                _required_int(match.get("westId"), "west rikishi ID"),
            }
        ]
        return matching_bouts[0] if len(matching_bouts) == 1 else None
