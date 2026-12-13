from __future__ import annotations

import pytest

from tournament.database import Repository
from tournament.models import PlayerInput, PlayerUpdate
from tournament.service import TournamentError, TournamentService
from tournament.validation import ValidationError


def test_entering_result_recalculates_persisted_standings(service):
    tournament = service.create_tournament("Results", 3)
    white_or_black = []
    for name, rating in (("Alpha", 2000), ("Bravo", 1800)):
        white_or_black.append(
            service.register_player(
                tournament.id,
                PlayerInput(name, rating, None, False),
            )
        )
    service.generate_first_round(tournament.id)
    pairing = service.repository.list_pairings(tournament.id, 1)[0]

    service.save_results(tournament.id, {pairing.id: "black_win"})

    standings = service.standings(tournament.id)
    assert standings[0].player_id == pairing.black_player_id
    assert standings[0].points == 1.0
    assert standings[1].points == 0.0


def test_csv_import_is_atomic_when_a_row_is_invalid(service):
    tournament = service.create_tournament("CSV", 3)
    csv_data = "name,rating,us_chess_id,unrated\nGood,1800,12345678,no\nBad,nope,,no\n"

    with pytest.raises(ValidationError, match="row 3"):
        service.import_players_csv(tournament.id, csv_data)

    assert service.players(tournament.id) == []


def test_csv_can_import_rated_and_unrated_players(service):
    tournament = service.create_tournament("CSV", 3)
    csv_data = "name,rating,us_chess_id,unrated\nRated,1800,12345678,no\nNew,,,yes\n"

    imported = service.import_players_csv(tournament.id, csv_data)

    assert len(imported) == 2
    assert imported[0].rating == 1800
    assert imported[1].is_unrated is True
    assert imported[1].rating is None


def test_player_table_edits_are_validated_and_persisted_atomically(service):
    tournament = service.create_tournament("Editable", 3)
    first = service.register_player(
        tournament.id, PlayerInput("First", 1800, "10000001", False)
    )
    second = service.register_player(
        tournament.id, PlayerInput("Second", 1700, "10000002", False)
    )

    updated = service.update_players(
        tournament.id,
        [
            PlayerUpdate(first.id, "First Updated", 1850, "10000001", False, True),
            PlayerUpdate(second.id, "Second", None, None, True, False),
        ],
    )

    assert [(player.name, player.rating, player.is_unrated, player.active) for player in updated] == [
        ("First Updated", 1850, False, True),
        ("Second", None, True, False),
    ]
    assert [player.id for player in service.players(tournament.id)] == [first.id]


def test_duplicate_ids_roll_back_all_player_table_edits(service):
    tournament = service.create_tournament("Atomic", 3)
    first = service.register_player(
        tournament.id, PlayerInput("First", 1800, "10000001", False)
    )
    second = service.register_player(
        tournament.id, PlayerInput("Second", 1700, "10000002", False)
    )

    with pytest.raises(ValidationError, match="unique"):
        service.update_players(
            tournament.id,
            [
                PlayerUpdate(first.id, "Changed", 1810, "duplicate", False, True),
                PlayerUpdate(second.id, "Second", 1700, "duplicate", False, True),
            ],
        )

    players = service.players(tournament.id, active_only=False)
    assert [(player.name, player.rating) for player in players] == [
        ("First", 1800),
        ("Second", 1700),
    ]


def test_player_details_can_be_corrected_after_pairing(service):
    tournament = service.create_tournament("Editable After Pairing", 3)
    player = service.register_player(
        tournament.id, PlayerInput("First", 1800, None, False)
    )
    service.generate_first_round(tournament.id)

    service.update_players(
        tournament.id,
        [PlayerUpdate(player.id, "Corrected Name", 1810, "12345678", False, True)],
    )

    corrected = service.players(tournament.id, active_only=False)[0]
    assert (corrected.name, corrected.rating, corrected.us_chess_id) == (
        "Corrected Name",
        1810,
        "12345678",
    )
    assert any(
        item.action == "player_updated"
        for item in service.repository.list_audit_log(tournament.id)
    )


def test_reducing_round_count_clamps_bye_policy_without_invalid_defaults(service):
    tournament = service.create_tournament("Policy Resize", 5)
    service.update_bye_policy(
        tournament.id,
        half_point_bye_limit=5,
        half_point_bye_rounds=[1, 2, 3, 4, 5],
        bye_request_deadline=None,
        irrevocable_bye_rounds=[4, 5],
    )

    resized = service.update_tournament(
        tournament.id,
        name=tournament.name,
        number_of_rounds=3,
        first_board_top_color=tournament.first_board_top_color,
    )

    assert resized.number_of_rounds == 3
    assert resized.half_point_bye_limit == 3
    assert resized.half_point_bye_rounds == (1, 2, 3)
    assert resized.irrevocable_bye_rounds == ()


def test_round_history_rejects_rounds_outside_the_event(service):
    tournament = service.create_tournament("History Bounds", 3)

    with pytest.raises(ValidationError, match="between 0 and 3"):
        service.round_result_entries(tournament.id, through_round=4)


def test_legacy_pairing_policy_names_collapse_to_score_first(service):
    tournament = service.create_tournament(
        "Club Policy",
        4,
        pairing_policy="club_closer_scores",
    )
    assert tournament.pairing_policy == "score_first"

    reloaded = TournamentService(Repository(service.repository.database_path))
    assert (
        reloaded.get_tournament(tournament.id).pairing_policy
        == "score_first"
    )

    updated = reloaded.update_tournament(
        tournament.id,
        name=tournament.name,
        number_of_rounds=tournament.number_of_rounds,
        first_board_top_color=tournament.first_board_top_color,
        pairing_policy="uscf_standard",
    )
    assert updated.pairing_policy == "score_first"

    with pytest.raises(ValidationError, match="supported tournament pairing policy"):
        reloaded.update_tournament(
            tournament.id,
            name=tournament.name,
            number_of_rounds=tournament.number_of_rounds,
            first_board_top_color=tournament.first_board_top_color,
            pairing_policy="unverified-value",
        )

