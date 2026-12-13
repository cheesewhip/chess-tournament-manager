from __future__ import annotations

import pytest

from tournament.models import PlayerInput
from tournament.service import TournamentService
from tournament.validation import ValidationError


def populated_event(service: TournamentService):
    tournament = service.create_tournament("Reset Test", 4, "black")
    players = [
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {index}", rating, f"8000000{index}", False),
        )
        for index, rating in enumerate((2000, 1800, 1600), start=1)
    ]
    service.save_manual_bye(tournament.id, players[-1].id, 2, 0.5)
    service.generate_first_round(tournament.id)
    pairings = service.repository.list_pairings(tournament.id, 1)
    service.save_results(
        tournament.id, {pairing.id: "white_win" for pairing in pairings}
    )
    service.remove_player(tournament.id, players[0].id)
    return tournament, players


def test_restart_keeps_roster_requested_byes_and_settings(service):
    tournament, players = populated_event(service)

    summary = service.reset_tournament(
        tournament.id,
        mode="restart",
        confirmation_name=tournament.name,
        confirmed=True,
        reactivate_players=True,
    )

    restarted = service.get_tournament(tournament.id)
    retained_players = service.players(tournament.id, active_only=False)
    retained_byes = service.repository.list_byes(tournament.id)
    assert summary.mode == "restart"
    assert summary.rounds_removed == 1
    assert summary.pairings_removed == 1
    assert restarted.current_round == 0
    assert restarted.number_of_rounds == 4
    assert restarted.first_board_top_color == "black"
    assert [player.id for player in retained_players] == [
        player.id for player in players
    ]
    assert all(player.active for player in retained_players)
    assert [(bye.player_id, bye.round_number, bye.points, bye.kind) for bye in retained_byes] == [
        (players[-1].id, 2, 0.5, "manual")
    ]
    assert service.repository.list_rounds(tournament.id) == []
    assert service.repository.list_pairings(tournament.id) == []
    assert service.repository.pairing_numbers(tournament.id) == {
        player.id: player.registration_order for player in retained_players
    }
    audit = service.repository.list_audit_log(tournament.id)
    assert [item.action for item in audit] == ["tournament_restarted"]


def test_restart_can_preserve_withdrawn_player_status(service):
    tournament, players = populated_event(service)

    service.reset_tournament(
        tournament.id,
        mode="restart",
        confirmation_name=tournament.name,
        confirmed=True,
        reactivate_players=False,
    )

    restored = {
        player.id: player
        for player in service.players(tournament.id, active_only=False)
    }
    assert restored[players[0].id].active is False


def test_full_reset_keeps_tournament_shell_but_clears_event_data(service):
    tournament, _ = populated_event(service)
    service.update_tournament(
        tournament.id,
        name=tournament.name,
        number_of_rounds=tournament.number_of_rounds,
        first_board_top_color=tournament.first_board_top_color,
        pairing_policy="club_closer_scores",
    )
    service.update_bye_policy(
        tournament.id,
        half_point_bye_limit=2,
        half_point_bye_rounds=[1, 2, 3],
        bye_request_deadline=None,
        irrevocable_bye_rounds=[3],
    )

    summary = service.reset_tournament(
        tournament.id,
        mode="full_reset",
        confirmation_name=tournament.name,
        confirmed=True,
    )

    reset = service.get_tournament(tournament.id)
    assert summary.mode == "full_reset"
    assert summary.players_removed == 3
    assert reset.name == "Reset Test"
    assert reset.current_round == 0
    assert reset.number_of_rounds == 4
    assert reset.half_point_bye_limit == 2
    assert reset.half_point_bye_rounds == (1, 2, 3)
    assert reset.pairing_policy == "score_first"
    assert service.players(tournament.id, active_only=False) == []
    assert service.repository.list_rounds(tournament.id) == []
    assert service.repository.list_pairings(tournament.id) == []
    assert service.repository.list_byes(tournament.id) == []
    assert [
        item.action for item in service.repository.list_audit_log(tournament.id)
    ] == ["tournament_fully_reset"]


def test_reset_requires_exact_name_and_explicit_confirmation(service):
    tournament, _ = populated_event(service)

    with pytest.raises(ValidationError, match="understand"):
        service.reset_tournament(
            tournament.id,
            mode="restart",
            confirmation_name=tournament.name,
            confirmed=False,
        )
    with pytest.raises(ValidationError, match="Type the tournament name exactly"):
        service.reset_tournament(
            tournament.id,
            mode="restart",
            confirmation_name="Wrong name",
            confirmed=True,
        )

    assert service.get_tournament(tournament.id).current_round == 1
    assert service.repository.list_rounds(tournament.id)
    assert service.repository.list_pairings(tournament.id)

