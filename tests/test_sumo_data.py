from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event, Lock

import pytest
import requests

from sumo_data import (
    BashoSchedule,
    BoutRecord,
    SumoApiClient,
    SumoApiError,
    build_bouts,
    build_kanji_lookup,
)


def match(match_no, east_id, west_id, winner_id=None):
    result = {
        "matchNo": match_no,
        "eastId": east_id,
        "eastShikona": f"East {east_id}",
        "eastRank": "Maegashira 1 East",
        "westId": west_id,
        "westShikona": f"West {west_id}",
        "westRank": "Maegashira 1 West",
    }
    if winner_id is not None:
        result["winnerId"] = winner_id
    return result


def test_records_use_only_outcomes_before_each_bout():
    historical = [
        match(1, 1, 2, winner_id=1),
        match(2, 3, 5, winner_id=3),
        match(3, 4, 6, winner_id=4),
    ]
    today = [
        match(1, 1, 3, winner_id=3),
        match(2, 1, 4),
    ]

    bouts = build_bouts([historical], today)

    assert bouts[0].east.record == BoutRecord(wins=1, losses=0)
    assert bouts[0].west.record == BoutRecord(wins=1, losses=0)
    # The winner of bout 1 appears in the later record, but never in bout 1's record.
    assert bouts[1].east.record == BoutRecord(wins=1, losses=1)
    assert bouts[1].west.record == BoutRecord(wins=1, losses=0)
    assert "winnerId" not in bouts[0].to_payload(0, 2)


def test_unresolved_prior_result_hides_only_the_affected_records():
    historical = [match(1, 1, 2)]
    today = [match(1, 1, 3)]

    bout = build_bouts([historical], today)[0]

    assert bout.east.record is None
    assert bout.west.record == BoutRecord(wins=0, losses=0)


def test_winner_must_be_a_bout_participant():
    with pytest.raises(SumoApiError, match="does not match"):
        build_bouts([], [match(1, 1, 2, winner_id=3)])


def test_winner_id_zero_means_no_result_yet():
    """sumo-api.com uses winnerId=0 for upcoming bouts; treat it like null."""
    today = [match(1, 1, 2, winner_id=0), match(2, 3, 4, winner_id=0)]
    bouts = build_bouts([], today)

    assert len(bouts) == 2
    # Records should show 0-0 going into the first day — no history yet.
    assert bouts[0].east.record == BoutRecord(wins=0, losses=0)
    assert bouts[0].west.record == BoutRecord(wins=0, losses=0)
    # Crucially, no SumoApiError should have been raised for winner_id=0.


def test_winner_id_zero_on_prior_day_hides_record_on_current_day():
    """Prior-day bouts with winnerId=0 (upcoming basho) hide the record."""
    prior = [match(1, 1, 2, winner_id=0)]
    today = [match(1, 1, 2, winner_id=0)]
    bouts = build_bouts([prior], today)

    assert bouts[0].east.record is None
    assert bouts[0].west.record is None


def test_tournament_match_history_shows_only_completed_matches_before_bout():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            if day < 15:
                bouts = [match(1, 1, day + 100, winner_id=1)]
            else:
                bouts = [match(1, 1, 115, winner_id=115), match(2, 1, 200)]
            return [
                {
                    **bout,
                    "bashoId": basho_id,
                    "day": day,
                    "division": division,
                }
                for bout in bouts
            ]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 15)
    history = schedule.tournament_match_history(schedule.bouts[1])

    assert len(history["east"]) == 14
    assert history["east"][0] == {"opponent": "West 115", "result": "loss"}
    assert history["east"][-1] == {"opponent": "West 102", "result": "win"}
    assert history["west"] == []


def test_tournament_match_history_is_empty_on_day_one():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            return [{
                **match(1, 1, 2, winner_id=0),
                "bashoId": basho_id,
                "day": day,
                "division": division,
            }]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 1)

    assert schedule.tournament_match_history(schedule.bouts[0]) == {
        "east": [],
        "west": [],
    }


def test_yusho_contenders_include_leaders_tied_after_day_nine():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            if day < 10:
                id_1_wins = day <= 8
                return [
                    {
                        **match(1, 1, 2, winner_id=1 if id_1_wins else 2),
                        "division": division,
                    },
                    {**match(2, 3, 4, winner_id=3), "division": division},
                ]
            return [
                {**match(1, 1, 5, winner_id=1), "division": division},
                {**match(2, 3, 6, winner_id=0), "division": division},
            ]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 10)

    assert schedule.yusho_contender_ids(schedule.bouts[1]) == {3}


def test_yusho_contenders_exclude_wrestlers_below_the_current_leaders():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            if day < 10:
                id_1_wins = day <= 8
                return [
                    {
                        **match(1, 1, 2, winner_id=1 if id_1_wins else 2),
                        "division": division,
                    },
                    {**match(2, 3, 4, winner_id=3), "division": division},
                ]
            return [
                {**match(1, 1, 5, winner_id=1), "division": division},
                {**match(2, 3, 6, winner_id=3), "division": division},
                {**match(3, 2, 4, winner_id=0), "division": division},
            ]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 10)

    assert schedule.yusho_contender_ids(schedule.bouts[2]) == set()


def test_yusho_contenders_are_not_reported_before_day_ten_or_for_other_divisions():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            return [
                {
                    **match(1, 1, 2, winner_id=1),
                    "division": division,
                }
            ]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 9)

    assert schedule.yusho_contender_ids(schedule.bouts[0]) == set()
    non_top_division_bout = type(schedule.bouts[0])(
        match_no=1,
        east=schedule.bouts[0].east,
        west=schedule.bouts[0].west,
        division="Juryo",
    )
    assert schedule.yusho_contender_ids(non_top_division_bout) == set()


def test_yusho_contenders_require_resolved_results_before_the_current_bout():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            if day < 10:
                winner_id = None if day == 9 else 1
                return [{**match(1, 1, 2, winner_id=winner_id), "division": division}]
            return [
                {**match(1, 1, 3, winner_id=1), "division": division},
                {**match(2, 1, 4, winner_id=0), "division": division},
            ]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 10)

    assert schedule.yusho_contender_ids(schedule.bouts[1]) == set()


def test_selected_division_schedule_loads_and_caches_the_next_division():
    class FakeClient:
        def __init__(self):
            self.division_calls = []

        def fetch_torikumi(self, basho_id, division, day):
            self.division_calls.append(division)
            count = 1 if division == "Juryo" else 25
            return [
                {
                    **match(index, index * 2, index * 2 + 1, winner_id=0),
                    "bashoId": basho_id,
                    "day": day,
                    "division": division,
                }
                for index in range(1, count + 1)
            ]

    client = FakeClient()
    schedule = BashoSchedule(client, "202505", "Juryo", 1)

    upcoming = schedule.division_upcoming_matches(schedule.bouts[0])

    assert upcoming["division"] == "Makuuchi"
    assert len(upcoming["matches"]) == 21
    assert upcoming["matches"][0] == {"east": "East 2", "west": "West 3"}
    assert schedule.division_upcoming_matches(schedule.bouts[0]) == upcoming
    assert client.division_calls == ["Juryo", "Makuuchi"]


def test_missing_torikumi_key_is_treated_as_empty_division():
    """Divisions not yet published return a payload without a torikumi key."""
    from sumo_data import SumoApiClient, _parse_matches

    # _parse_matches should return [] rather than raise
    result = _parse_matches({"date": "2026-11-01", "startDate": "...", "endDate": "..."}, day=1)
    assert result == []


def test_schedule_loads_when_some_divisions_have_no_torikumi():
    """In 'all divisions' mode, unpopulated divisions are silently skipped."""

    class PartialClient:
        def fetch_torikumi(self, basho_id, division, day):
            if division in ("Juryo", "Makuuchi"):
                return [
                    {
                        **match(1, 1, 2, winner_id=0),
                        "division": division,
                        "bashoId": basho_id,
                        "day": day,
                    }
                ]
            # Other divisions not yet published — return empty (simulating
            # the missing torikumi key path that now returns [])
            return []

    client = PartialClient()
    # None = all divisions
    schedule = BashoSchedule(client, "202611", None, 1)

    # Only Juryo and Makuuchi matches should be present
    assert len(schedule.bouts) == 2
    divisions_seen = {bout.division for bout in schedule.bouts}
    assert "Juryo" in divisions_seen
    assert "Makuuchi" in divisions_seen


def test_kanji_lookup_maps_api_names_and_drops_ambiguous_keys():
    lookup = build_kanji_lookup(
        [
            {"shikonaJp": "栃大海　雄", "shikonaEn": "Tochitaikai"},
            {"shikonaJp": "栃大海　別", "shikonaEn": "Other"},
            {"shikonaJp": "大の里　泰輝", "shikonaEn": "Onosato"},
        ]
    )

    assert lookup["大の里"] == "Onosato"
    assert lookup["大の里　泰輝"] == "Onosato"
    assert "栃大海" not in lookup


def test_kanji_lookup_strips_parenthetical_reading_for_ocr_matching():
    lookup = build_kanji_lookup(
        [
            {"shikonaJp": "藤天晴(ふじてんせい)", "shikonaEn": "Fujitensei"},
            {"shikonaJp": "夢道鵬(むどうほう)", "shikonaEn": "Mudoho"},
        ]
    )

    assert lookup["藤天晴"] == "Fujitensei"
    assert lookup["夢道鵬"] == "Mudoho"


def test_api_client_surfaces_http_failures():
    class FailedResponse:
        def raise_for_status(self):
            raise requests.HTTPError("503")

    class FailedSession:
        def get(self, url, timeout):
            return FailedResponse()

    client = SumoApiClient(session=FailedSession())

    with pytest.raises(SumoApiError, match="Unable to fetch"):
        client.fetch_torikumi("202505", "Makuuchi", 1)


def test_schedule_caches_history_and_refreshes_only_selected_day():
    class FakeClient:
        def __init__(self):
            self.calls = []

        def fetch_torikumi(self, basho_id, division, day):
            self.calls.append(day)
            if day == 1:
                return [match(1, 1, 2, winner_id=1)]
            return [match(1, 1, 2, winner_id=2)]

        def fetch_rikishi(self, rikishi_id):
            return {
                "shikonaJp": f"力士{rikishi_id}",
                "shikonaEn": f"Rikishi{rikishi_id}",
            }

    client = FakeClient()
    schedule = BashoSchedule(client, "202505", "Makuuchi", 2)

    assert schedule.bouts[0].east.record == BoutRecord(wins=1, losses=0)
    assert client.calls == [1, 2]
    assert schedule.kanji_lookup["力士1"] == "Rikishi1"
    schedule.refresh()
    assert client.calls == [1, 2, 2]


def test_schedule_matches_ocr_names_to_the_unique_bout_in_either_orientation():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            return [match(1, 1, 2)]

        def fetch_rikishi(self, rikishi_id):
            profiles = {
                1: {"shikonaJp": "大喜翔", "shikonaEn": "East 1"},
                2: {"shikonaJp": "栃幸大", "shikonaEn": "West 2"},
            }
            return profiles[rikishi_id]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 1)

    assert schedule.find_bout_index_by_kanji("大喜翔", "栃幸大") == 0
    assert schedule.find_bout_index_by_kanji("栃幸大", "大喜翔") == 0
    assert schedule.find_bout_index_by_kanji("大喜翔", "") == 0
    assert schedule.find_bout_index_by_kanji("", "栃幸大") == 0
    assert schedule.find_bout_index_by_kanji("知らない", "栃幸大") == 0
    assert schedule.find_bout_index_by_kanji("知らない", "") is None


def test_schedule_identifies_unique_bouts_on_the_next_day_without_reloading_history():
    class FakeClient:
        def __init__(self):
            self.calls = []

        def fetch_torikumi(self, basho_id, division, day):
            self.calls.append(day)
            if day == 1:
                return [{**match(1, 4, 5), "division": division}]
            return [
                {**match(1, 1, 2), "division": division},
                {**match(2, 3, 4), "division": division},
                {**match(3, 5, 6), "division": division},
                {**match(4, 5, 7), "division": division},
            ]

        def fetch_rikishi(self, rikishi_id):
            return {
                "shikonaJp": {
                    1: "大喜翔",
                    2: "栃幸大",
                    3: "藤天晴",
                    4: "夢道鵬",
                    5: "宇良丸",
                    6: "王鵬",
                    7: "豊昇龍",
                }[rikishi_id],
                "shikonaEn": f"Rikishi{rikishi_id}",
            }

    client = FakeClient()
    schedule = BashoSchedule(client, "202505", "Makuuchi", 1)

    assert schedule.find_bout_on_next_day_by_kanji("大喜翔", "栃幸大") == (
        "Makuuchi",
        1,
    )
    assert schedule.find_bout_on_next_day_by_kanji("宇良丸", "") is None
    assert schedule.find_bout_on_next_day_by_kanji("知らない", "") is None
    assert client.calls == [1, 2]


def test_schedule_matches_lower_division_ocr_names_with_parenthetical_readings():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            return [
                {
                    **match(1, 9050, 91),
                    "division": "Makushita",
                }
            ]

        def fetch_rikishi(self, rikishi_id):
            profiles = {
                9050: {
                    "shikonaJp": "藤天晴(ふじてんせい)",
                    "shikonaEn": "Fujitensei",
                },
                91: {
                    "shikonaJp": "夢道鵬(むどうほう)",
                    "shikonaEn": "Mudoho",
                },
            }
            return profiles[rikishi_id]

    schedule = BashoSchedule(FakeClient(), "202505", "Makushita", 1)

    assert schedule.find_bout_index_by_kanji("藤天晴", "夢道鵬") == 0


def test_schedule_matches_ocr_by_rikishi_id_when_api_english_spellings_differ():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            return [match(1, 1, 2)]

        def fetch_rikishi(self, rikishi_id):
            profiles = {
                1: {"shikonaJp": "大喜翔", "shikonaEn": "Profile spelling"},
                2: {"shikonaJp": "栃幸大", "shikonaEn": "Another spelling"},
            }
            return profiles[rikishi_id]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 1)

    assert schedule.find_bout_index_by_kanji("大喜翔", "栃幸大") == 0


def test_schedule_does_not_choose_between_ambiguous_ocr_matches():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            return [match(1, 1, 2), match(2, 1, 2)]

        def fetch_rikishi(self, rikishi_id):
            names = {1: "大喜翔", 2: "栃幸大"}
            english = {1: "East 1", 2: "West 2"}
            return {"shikonaJp": names[rikishi_id], "shikonaEn": english[rikishi_id]}

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 1)

    assert schedule.find_bout_index_by_kanji("大喜翔", "栃幸大") is None


def test_schedule_does_not_choose_between_bouts_from_one_recognized_wrestler():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            return [match(1, 1, 2), match(2, 1, 3)]

        def fetch_rikishi(self, rikishi_id):
            return {
                "shikonaJp": {1: "大喜翔", 2: "栃幸大", 3: "藤天晴"}[rikishi_id],
                "shikonaEn": {1: "Rikishi1", 2: "Rikishi2", 3: "Rikishi3"}[rikishi_id],
            }

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 1)

    assert schedule.find_bout_index_by_kanji("大喜翔", "") is None


def test_schedule_fetches_ocr_profiles_concurrently():
    class FakeClient:
        def __init__(self):
            self.profile_barrier = Barrier(2)

        def fetch_torikumi(self, basho_id, division, day):
            return [match(1, 1, 2), match(2, 3, 4)]

        def fetch_rikishi(self, rikishi_id):
            self.profile_barrier.wait(timeout=2)
            return {
                "shikonaJp": f"力士{rikishi_id}",
                "shikonaEn": f"Rikishi{rikishi_id}",
            }

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 1)

    assert schedule.kanji_lookup["力士1"] == "Rikishi1"


def test_schedule_returns_cached_broadcast_profile_details():
    class FakeClient:
        def __init__(self):
            self.profile_calls = []
            self.stats_calls = []
            self.career_calls = []

        def fetch_torikumi(self, basho_id, division, day):
            return [match(1, 1, 2)]

        def fetch_rikishi(self, rikishi_id):
            self.profile_calls.append(rikishi_id)
            return {
                "birthDate": "2000-06-07T00:00:00Z",
                "heya": "Nishonoseki",
                "height": 190,
                "weight": 188,
                "shusshin": "Ishikawa",
                "debut": "202305",
                "currentRank": "Maegashira 4 East",
                "unrelated": "not exposed",
            }

        def fetch_rikishi_stats(self, rikishi_id):
            self.stats_calls.append(rikishi_id)
            return {"yushoByDivision": {"Makuuchi": 2, "Juryo": 1}}

        def fetch_rikishi_matches(self, rikishi_id):
            self.career_calls.append(rikishi_id)
            ranks = {
                1: ("Maegashira 4 East", "Sekiwake 1 West"),
                2: ("Maegashira 2 West", "Ozeki 1 East"),
            }[rikishi_id]
            return [
                {
                    "bashoId": "202401",
                    "day": 1,
                    "winnerId": None,
                    "eastId": rikishi_id,
                    "eastRank": ranks[0],
                    "westId": 100,
                    "westRank": "Maegashira 1 East",
                },
                {
                    "bashoId": "202402",
                    "day": 1,
                    "winnerId": None,
                    "eastId": rikishi_id,
                    "eastRank": ranks[1],
                    "westId": 100,
                    "westRank": "Maegashira 1 East",
                },
            ]

    client = FakeClient()
    schedule = BashoSchedule(client, "202505", "Makuuchi", 1)
    bout = schedule.bouts[0]

    profiles = schedule.wrestler_profiles(bout)
    assert profiles == {
        "east": {
            "birthDate": "2000-06-07T00:00:00Z",
            "heya": "Nishonoseki",
            "height": 190,
            "weight": 188,
            "shusshin": "Ishikawa",
            "debut": "202305",
            "previousRank": "Sekiwake 1 West",
            "firstBasho": False,
            "highestRank": "Sekiwake 1 West",
            "lifetime": {"wins": 0, "losses": 0, "matches": 0},
            "kinboshi": 0,
            "titles": 2,
        },
        "west": {
            "birthDate": "2000-06-07T00:00:00Z",
            "heya": "Nishonoseki",
            "height": 190,
            "weight": 188,
            "shusshin": "Ishikawa",
            "debut": "202305",
            "previousRank": "Ozeki 1 East",
            "firstBasho": False,
            "highestRank": "Ozeki 1 East",
            "lifetime": {"wins": 0, "losses": 0, "matches": 0},
            "kinboshi": 0,
            "titles": 2,
        },
    }
    schedule.wrestler_profiles(bout)
    assert client.profile_calls == [1, 2]
    assert client.stats_calls == [1, 2]
    assert client.career_calls == [1, 2]
    assert schedule.wrestler_stable_names(bout) == {
        "east": "Nishonoseki",
        "west": "Nishonoseki",
    }
    assert client.profile_calls == [1, 2]


def test_lifetime_records_include_only_completed_matches_before_selected_bout():
    def career_match(basho_id, day, match_no, east_id, west_id, winner_id):
        return {
            "bashoId": basho_id,
            "division": "Mae-zumo" if basho_id == "202401" else "Makuuchi",
            "day": day,
            "matchNo": match_no,
            "eastId": east_id,
            "westId": west_id,
            "winnerId": winner_id,
        }

    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            return [match(3, 1, 2)]

        def fetch_rikishi(self, rikishi_id):
            return {"shikonaJp": f"力士{rikishi_id}", "shikonaEn": f"Rikishi{rikishi_id}"}

        def fetch_rikishi_matches(self, rikishi_id):
            if rikishi_id == 1:
                return [
                    career_match("202401", 1, 1, 1, 8, 1),
                    career_match("202403", 16, 1, 1, 9, 9),
                    career_match("202505", 1, 4, 1, 2, 1),
                    career_match("202505", 1, 5, 1, 3, 3),
                ]
            return [
                career_match("202401", 1, 2, 7, 2, 7),
                career_match("202403", 2, 2, 6, 2, 6),
            ]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 1)
    profiles = schedule.wrestler_profiles(schedule.bouts[0])

    assert profiles["east"]["lifetime"] == {"wins": 1, "losses": 1, "matches": 2}
    assert profiles["west"]["lifetime"] == {"wins": 0, "losses": 2, "matches": 2}


def test_profiles_show_previous_basho_rank_and_flag_debuts():
    def career_match(basho_id, day, east_id, east_rank):
        return {
            "bashoId": basho_id,
            "day": day,
            "matchNo": 1,
            "eastId": east_id,
            "eastRank": east_rank,
            "westId": 100,
            "westRank": "Maegashira 1 East",
            "winnerId": None,
        }

    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            return [match(3, 1, 2)]

        def fetch_rikishi(self, rikishi_id):
            return {"shikonaJp": f"力士{rikishi_id}", "shikonaEn": f"Rikishi{rikishi_id}"}

        def fetch_rikishi_stats(self, rikishi_id):
            return {"yushoByDivision": {"Makuuchi": 0}}

        def fetch_rikishi_matches(self, rikishi_id):
            if rikishi_id == 1:
                return [
                    career_match("202401", 1, 1, "Maegashira 9 West"),
                    career_match("202403", 16, 1, "Maegashira 4 East"),
                    career_match("202505", 1, 1, "Maegashira 2 East"),
                ]
            return [career_match("202505", 1, 2, "Maegashira 3 West")]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 1)
    profiles = schedule.wrestler_profiles(schedule.bouts[0])

    assert profiles["east"]["previousRank"] == "Maegashira 4 East"
    assert profiles["east"]["firstBasho"] is False
    assert profiles["west"]["previousRank"] is None
    assert profiles["west"]["firstBasho"] is True


def test_profiles_count_kinboshi_and_makuuchi_titles():
    def career_match(basho_id, east_rank, west_rank, winner_id):
        return {
            "bashoId": basho_id,
            "division": "Makuuchi",
            "day": 1,
            "matchNo": 1,
            "eastId": 1,
            "eastRank": east_rank,
            "westId": 2,
            "westRank": west_rank,
            "winnerId": winner_id,
        }

    class FakeClient:
        def __init__(self):
            self.stats_calls = []

        def fetch_torikumi(self, basho_id, division, day):
            return [match(3, 1, 2)]

        def fetch_rikishi(self, rikishi_id):
            return {"shikonaJp": f"力士{rikishi_id}", "shikonaEn": f"Rikishi{rikishi_id}"}

        def fetch_rikishi_stats(self, rikishi_id):
            self.stats_calls.append(rikishi_id)
            return {"yusho": 5, "yushoByDivision": {"Makuuchi": 3, "Juryo": 2}}

        def fetch_rikishi_matches(self, rikishi_id):
            return [
                career_match("202401", "Maegashira 5 East", "Yokozuna 1 West", 1),
                career_match("202403", "Maegashira 5 East", "Yokozuna 1 West", 2),
                career_match("202405", "Maegashira 5 East", "Ozeki 1 West", 1),
                career_match("202506", "Maegashira 5 East", "Yokozuna 1 West", 1),
            ]

    client = FakeClient()
    schedule = BashoSchedule(client, "202505", "Makuuchi", 1)
    bout = schedule.bouts[0]

    profiles = schedule.wrestler_profiles(bout)
    assert profiles["east"]["kinboshi"] == 1
    assert profiles["east"]["titles"] == 3
    assert profiles["west"]["kinboshi"] == 0
    assert profiles["west"]["titles"] == 3
    assert client.stats_calls == [1, 2]

    schedule.wrestler_profiles(bout)
    assert client.stats_calls == [1, 2]


def test_cached_sumo_api_snapshot_supports_all_divisions_and_safe_h2h(sumo_api_client):
    schedule = BashoSchedule(sumo_api_client, "202505", None, 1)
    onosato_vs_wakamotoharu = next(
        bout
        for bout in schedule.bouts
        if {bout.east.rikishi_id, bout.west.rikishi_id} == {8850, 13}
    )

    assert len(schedule.bouts) == 163
    assert schedule.bouts[0].division == "Jonokuchi"
    assert schedule.bouts[-1].division == "Makuuchi"
    assert onosato_vs_wakamotoharu.match_no == 20

    stats = schedule.head_to_head(onosato_vs_wakamotoharu)

    if onosato_vs_wakamotoharu.east.rikishi_id == 8850:
        assert stats["eastWins"] == 4
        assert stats["westWins"] == 2
    else:
        assert stats["eastWins"] == 2
        assert stats["westWins"] == 4
    assert stats["total"] == 6
    assert len(stats["history"]) == 6
    assert stats["history"].count("east") == stats["eastWins"]
    assert stats["history"].count("west") == stats["westWins"]


def test_head_to_head_history_is_oldest_first_and_excludes_future_matches():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            return [match(1, 1, 2)]

        def fetch_head_to_head(self, rikishi_id, opponent_id):
            return [
                {
                    "bashoId": "202403",
                    "day": 16,
                    "division": "Makuuchi",
                    "matchNo": 4,
                    "winnerId": 1,
                },
                {
                    "bashoId": "202401",
                    "day": 2,
                    "division": "Makuuchi",
                    "matchNo": 3,
                    "winnerId": 1,
                },
                {
                    "bashoId": "202402",
                    "day": 1,
                    "division": "Makuuchi",
                    "matchNo": 2,
                    "winnerId": 2,
                },
                {
                    "bashoId": "202505",
                    "day": 1,
                    "division": "Makuuchi",
                    "matchNo": 2,
                    "winnerId": 1,
                },
            ]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 1)
    stats = schedule.head_to_head(schedule.bouts[0])

    assert stats == {
        "eastWins": 2,
        "westWins": 1,
        "total": 3,
        "history": ["east", "west", "east"],
    }


def test_head_to_head_excludes_fusen_default_wins():
    class FakeClient:
        def fetch_torikumi(self, basho_id, division, day):
            return [match(1, 1, 2)]

        def fetch_head_to_head(self, rikishi_id, opponent_id):
            return [
                {
                    "bashoId": "202401",
                    "day": 2,
                    "division": "Makuuchi",
                    "matchNo": 3,
                    "kimarite": "yorikiri",
                    "winnerId": 1,
                },
                {
                    "bashoId": "202403",
                    "day": 5,
                    "division": "Makuuchi",
                    "matchNo": 4,
                    "kimarite": "fusen",
                    "winnerId": 2,
                },
                {
                    "bashoId": "202405",
                    "day": 8,
                    "division": "Makuuchi",
                    "matchNo": 6,
                    "kimarite": "Fusen",
                    "winnerId": 1,
                },
                {
                    "bashoId": "202407",
                    "day": 10,
                    "division": "Makuuchi",
                    "matchNo": 7,
                    "kimarite": "oshidashi",
                    "winnerId": 2,
                },
            ]

    schedule = BashoSchedule(FakeClient(), "202505", "Makuuchi", 1)
    stats = schedule.head_to_head(schedule.bouts[0])

    assert stats == {
        "eastWins": 1,
        "westWins": 1,
        "total": 2,
        "history": ["east", "west"],
    }


def test_head_to_head_fetch_is_cached_per_pair_across_repeated_and_concurrent_reads():
    class FakeClient:
        def __init__(self):
            self.fetch_calls = []
            self.fetch_started = Event()
            self.second_fetch_started = Event()
            self.release_fetch = Event()

        def fetch_torikumi(self, basho_id, division, day):
            return [match(1, 1, 2), match(2, 3, 4)]

        def fetch_head_to_head(self, rikishi_id, opponent_id):
            self.fetch_calls.append((rikishi_id, opponent_id))
            if len(self.fetch_calls) == 1:
                self.fetch_started.set()
                self.release_fetch.wait(timeout=2)
            else:
                self.second_fetch_started.set()
            return []

    client = FakeClient()
    schedule = BashoSchedule(client, "202505", "Makuuchi", 1)
    first_bout, next_bout = schedule.bouts
    ready = Barrier(2)

    def fetch_first_bout():
        ready.wait(timeout=2)
        return schedule.head_to_head(first_bout)

    with ThreadPoolExecutor(max_workers=2) as executor:
        reads = [executor.submit(fetch_first_bout) for _ in range(2)]
        assert client.fetch_started.wait(timeout=2)
        assert not client.second_fetch_started.wait(timeout=0.05)
        client.release_fetch.set()
        assert [read.result(timeout=2) for read in reads] == [
            {"eastWins": 0, "westWins": 0, "total": 0, "history": []},
            {"eastWins": 0, "westWins": 0, "total": 0, "history": []},
        ]

    assert schedule.head_to_head(first_bout)["total"] == 0
    assert schedule.head_to_head(next_bout)["total"] == 0
    assert client.fetch_calls == [(1, 2), (3, 4)]


def test_head_to_head_prefetch_is_bounded_and_populates_the_pair_cache():
    class FakeClient:
        def __init__(self):
            self.fetch_calls = []
            self.active = 0
            self.max_active = 0
            self.completed = 0
            self.lock = Lock()
            self.three_started = Event()
            self.release_fetches = Event()
            self.all_completed = Event()

        def fetch_torikumi(self, basho_id, division, day):
            return [match(index + 1, index * 2 + 1, index * 2 + 2) for index in range(5)]

        def fetch_head_to_head(self, rikishi_id, opponent_id):
            with self.lock:
                self.fetch_calls.append((rikishi_id, opponent_id))
                self.active += 1
                self.max_active = max(self.max_active, self.active)
                if self.active == 3:
                    self.three_started.set()
            self.release_fetches.wait(timeout=2)
            with self.lock:
                self.active -= 1
                self.completed += 1
                if self.completed == 5:
                    self.all_completed.set()
            return []

    client = FakeClient()
    schedule = BashoSchedule(client, "202505", "Makuuchi", 1)

    schedule.prefetch_head_to_head(schedule.bouts)

    assert client.three_started.wait(timeout=2)
    assert client.max_active == 3
    client.release_fetches.set()
    assert client.all_completed.wait(timeout=2)
    assert len(client.fetch_calls) == 5

    for bout in schedule.bouts:
        assert schedule.head_to_head(bout)["total"] == 0
    assert len(client.fetch_calls) == 5


def test_live_api_client_targets_documented_h2h_route():
    class CapturedResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"matches": [], "total": 0}

    class CapturingSession:
        url = None

        def get(self, url, timeout):
            self.url = url
            return CapturedResponse()

    session = CapturingSession()
    client = SumoApiClient(session=session)

    assert client.fetch_head_to_head(19, 8850) == []
    assert session.url.endswith("/rikishi/19/matches/8850")


def test_live_api_client_targets_documented_rikishi_stats_route():
    class CapturedResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"yusho": 2}

    class CapturingSession:
        url = None

        def get(self, url, timeout):
            self.url = url
            return CapturedResponse()

    session = CapturingSession()
    client = SumoApiClient(session=session)

    assert client.fetch_rikishi_stats(19) == {"yusho": 2}
    assert session.url.endswith("/rikishi/19/stats")


def test_live_api_client_fetches_complete_rikishi_match_history():
    class CapturedResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"records": [{"winnerId": 19}], "total": 1}

    class CapturingSession:
        url = None

        def get(self, url, timeout):
            self.url = url
            return CapturedResponse()

    session = CapturingSession()
    client = SumoApiClient(session=session)

    assert client.fetch_rikishi_matches(19) == [{"winnerId": 19}]
    assert session.url.endswith("/rikishi/19/matches")


def test_api_client_rejects_partial_rikishi_match_history():
    class PartialResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"records": [], "total": 1}

    class PartialSession:
        def get(self, url, timeout):
            return PartialResponse()

    with pytest.raises(SumoApiError, match="only part"):
        SumoApiClient(session=PartialSession()).fetch_rikishi_matches(19)


def test_api_client_rejects_partial_h2h_history():
    class PartialResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"matches": [], "total": 2}

    class PartialSession:
        def get(self, url, timeout):
            return PartialResponse()

    client = SumoApiClient(session=PartialSession())

    with pytest.raises(SumoApiError, match="only part"):
        client.fetch_head_to_head(19, 8850)


@pytest.fixture(autouse=False)
def _require_live_api(request):
    if not request.config.getoption("--live-api"):
        pytest.skip("requires --live-api")


def test_live_api_loads_all_divisions_for_any_basho(live_basho_id, _require_live_api):
    """Smoke-test that BashoSchedule loads cleanly for the given --basho.

    Works for both completed bashos (winners known) and upcoming bashos
    (winnerId=0, some divisions may not be published yet).
    """
    client = SumoApiClient()
    schedule = BashoSchedule(client, live_basho_id, None, 1)

    assert len(schedule.bouts) > 0, "Expected at least one bout"
    divisions_seen = {bout.division for bout in schedule.bouts}
    # At minimum the top two divisions should be published well before the basho.
    salaried = {"Juryo", "Makuuchi"}
    assert salaried & divisions_seen, (
        f"Expected at least one salaried division; got: {divisions_seen}"
    )
    # Every bout must have valid east/west participants.
    for bout in schedule.bouts:
        assert bout.east.rikishi_id > 0
        assert bout.west.rikishi_id > 0
        assert bout.east.name
        assert bout.west.name


def test_api_client_accepts_null_matches_when_total_is_zero():
    """sumo-api.com returns "matches": null with total=0 for first-time pairings."""

    class NullMatchesResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"matches": None, "total": 0}

    class NullMatchesSession:
        def get(self, url, timeout):
            return NullMatchesResponse()

    result = SumoApiClient(session=NullMatchesSession()).fetch_head_to_head(77, 9099)
    assert result == []


def test_api_client_accepts_null_records_when_total_is_zero():
    """sumo-api.com returns "records": null with total=0 for debutant rikishi."""

    class NullRecordsResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {"limit": 0, "skip": 0, "total": 0, "records": None}

    class NullRecordsSession:
        def get(self, url, timeout):
            return NullRecordsResponse()

    result = SumoApiClient(session=NullRecordsSession()).fetch_rikishi_matches(9152)
    assert result == []
