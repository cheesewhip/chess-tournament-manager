from __future__ import annotations

import json
from collections import Counter

import pytest

from tournament.database import Repository
from tournament.models import PlayerInput
from tournament.service import TournamentError, TournamentService
from tournament.validation import ValidationError


RATINGS = (2200, 2050, 1900, 1750, 1600, 1450, 1325, 1200)


def make_tournament(service: TournamentService, *, rounds: int = 5):
    tournament = service.create_tournament("Swiss Service", rounds, "white")
    players = [
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {number}", rating, f"9000000{number}", False),
        )
        for number, rating in enumerate(RATINGS, start=1)
    ]
    return tournament, players


def finish_round_one(service: TournamentService, tournament_id: int) -> None:
    service.generate_first_round(tournament_id)
    service.save_results(
        tournament_id,
        {
            pairing.id: result
            for pairing, result in zip(
                service.pairings(tournament_id, 1),
                ("white_win", "black_win", "draw", "white_win"),
                strict=True,
            )
        },
    )


def test_preview_is_read_only_and_confirmed_commit_is_atomic(tmp_path):
    database_path = tmp_path / "swiss-service.db"
    service = TournamentService(Repository(database_path))
    tournament, players = make_tournament(service)
    finish_round_one(service, tournament.id)
    round_one_opponents = {
        frozenset((pairing.white_player_id, pairing.black_player_id))
        for pairing in service.pairings(tournament.id, 1)
    }

    proposal = service.propose_later_round(tournament.id, 2)

    assert not service.round_exists(tournament.id, 2)
    assert service.get_tournament(tournament.id).current_round == 1
    participants = [
        player_id
        for game in proposal.games
        for player_id in (game.white_player_id, game.black_player_id)
    ]
    assert Counter(participants) == Counter(player.id for player in players)
    assert not (
        {
            frozenset((game.white_player_id, game.black_player_id))
            for game in proposal.games
        }
        & round_one_opponents
    )

    with pytest.raises(ValidationError, match="confirm"):
        service.generate_later_round(
            tournament.id, 2, confirmed=False
        )
    assert not service.round_exists(tournament.id, 2)

    committed = service.generate_later_round(
        tournament.id, 2, confirmed=True
    )
    assert committed == proposal
    assert service.get_tournament(tournament.id).current_round == 2
    assert len(service.pairings(tournament.id, 2)) == 4
    assert any(
        row.action == "swiss_pairings_generated"
        for row in service.audit_log(tournament.id, round_number=2)
    )

    reloaded = TournamentService(Repository(database_path))
    assert reloaded.get_tournament(tournament.id).current_round == 2
    assert reloaded.pairings(tournament.id, 2) == service.pairings(
        tournament.id, 2
    )


def test_current_requested_bye_is_excluded_and_automatic_bye_is_persisted(
    service,
):
    tournament, players = make_tournament(service)
    service.save_manual_bye(tournament.id, players[0].id, 2, 0.5)
    finish_round_one(service, tournament.id)

    proposal = service.propose_later_round(tournament.id, 2)
    paired_ids = {
        player_id
        for game in proposal.games
        for player_id in (game.white_player_id, game.black_player_id)
    }

    assert players[0].id not in paired_ids
    assert proposal.full_point_bye_player_id is not None
    assert proposal.full_point_bye_player_id not in paired_ids
    service.generate_later_round(tournament.id, 2, confirmed=True)

    byes = service.byes(tournament.id, 2)
    assert {(bye.player_id, bye.points, bye.kind) for bye in byes} == {
        (players[0].id, 0.5, "manual"),
        (proposal.full_point_bye_player_id, 1.0, "automatic_full"),
    }


def test_pending_previous_round_blocks_later_round_generation(service):
    tournament, _ = make_tournament(service)
    service.generate_first_round(tournament.id)

    with pytest.raises(TournamentError, match="pending"):
        service.propose_later_round(tournament.id, 2)

    assert not service.round_exists(tournament.id, 2)


def test_persisted_unrated_bye_requires_category_review(service):
    tournament = service.create_tournament("Unrated category review", 3)
    rated_one = service.register_player(
        tournament.id, PlayerInput("Rated One", 2000, None, False)
    )
    service.register_player(
        tournament.id, PlayerInput("Rated Two", 1800, None, False)
    )
    unrated = service.register_player(
        tournament.id, PlayerInput("New Unrated", None, None, True)
    )
    service.generate_first_round(tournament.id)
    game = service.pairings(tournament.id, 1)[0]
    assert game.white_player_id == rated_one.id
    assert game.black_player_id == unrated.id
    service.save_results(tournament.id, {game.id: "white_win"})

    plan = service.propose_later_round(tournament.id, 2)

    assert plan.full_point_bye_player_id == unrated.id
    assert plan.requires_director_review
    assert any(
        item.code == "unknown_unrated_bye_category"
        for item in plan.diagnostics
    )


def test_generation_never_replaces_an_existing_round(service):
    tournament, _ = make_tournament(service)
    finish_round_one(service, tournament.id)
    service.generate_later_round(tournament.id, 2, confirmed=True)
    original = service.pairings(tournament.id, 2)

    service.update_tournament(
        tournament.id,
        name=tournament.name,
        number_of_rounds=tournament.number_of_rounds,
        first_board_top_color=tournament.first_board_top_color,
        pairing_policy="club_closer_scores",
    )

    with pytest.raises(TournamentError, match="already been generated"):
        service.propose_later_round(tournament.id, 2)

    assert service.pairings(tournament.id, 2) == original


def test_unstarted_round_regeneration_requires_preview_and_confirmation(service):
    tournament, _ = make_tournament(service)
    finish_round_one(service, tournament.id)
    service.generate_later_round(tournament.id, 2, confirmed=True)
    original = tuple(service.pairings(tournament.id, 2))

    preview = service.propose_round_regeneration(tournament.id, 2)

    assert tuple(service.pairings(tournament.id, 2)) == original
    assert preview.pairing_policy == "score_first"
    with pytest.raises(ValidationError, match="Confirm regeneration"):
        service.regenerate_later_round(
            tournament.id,
            2,
            confirmed=False,
            expected_plan=preview,
            reason="Adopt score-first pairing",
        )

    committed = service.regenerate_later_round(
        tournament.id,
        2,
        confirmed=True,
        expected_plan=preview,
        reason="Adopt score-first pairing",
    )

    replacement = tuple(service.pairings(tournament.id, 2))
    assert committed == preview
    assert {pairing.id for pairing in replacement}.isdisjoint(
        pairing.id for pairing in original
    )
    assert service.repository.get_round(tournament.id, 2).pairings_stale is False
    assert any(
        record.action == "swiss_pairings_regenerated"
        for record in service.audit_log(tournament.id, round_number=2)
    )


def test_regeneration_replaces_only_the_current_automatic_bye(service):
    tournament = service.create_tournament("Odd regeneration", 3)
    for number, rating in enumerate(RATINGS[:5], start=1):
        service.register_player(
            tournament.id,
            PlayerInput(f"Odd Player {number}", rating, f"9400000{number}", False),
        )
    service.generate_first_round(tournament.id)
    service.save_results(
        tournament.id,
        {
            pairing.id: "draw"
            for pairing in service.pairings(tournament.id, 1)
        },
    )
    original_plan = service.generate_later_round(
        tournament.id, 2, confirmed=True
    )
    original_bye = next(
        bye
        for bye in service.byes(tournament.id, 2)
        if bye.kind == "automatic_full"
    )

    preview = service.propose_round_regeneration(tournament.id, 2)
    replacement_plan = service.regenerate_later_round(
        tournament.id,
        2,
        confirmed=True,
        expected_plan=preview,
        reason="Verify automatic-bye replacement",
    )
    replacement_byes = [
        bye
        for bye in service.byes(tournament.id, 2)
        if bye.kind == "automatic_full"
    ]

    assert original_plan.full_point_bye_player_id is not None
    assert replacement_plan.full_point_bye_player_id == (
        original_plan.full_point_bye_player_id
    )
    assert len(replacement_byes) == 1
    assert replacement_byes[0].id != original_bye.id
    assert (
        replacement_byes[0].player_id
        == replacement_plan.full_point_bye_player_id
    )


def test_started_round_cannot_be_regenerated(service):
    tournament, _ = make_tournament(service)
    finish_round_one(service, tournament.id)
    service.generate_later_round(tournament.id, 2, confirmed=True)
    service.start_round(tournament.id, 2)
    original = tuple(service.pairings(tournament.id, 2))

    with pytest.raises(TournamentError, match="Only an unstarted round"):
        service.propose_round_regeneration(tournament.id, 2)

    assert tuple(service.pairings(tournament.id, 2)) == original


def test_legacy_tournament_policy_uses_score_first_in_preview_and_audit(service):
    tournament = service.create_tournament(
        "Closer Scores",
        3,
        pairing_policy="club_closer_scores",
    )
    for number, rating in enumerate(RATINGS, start=1):
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {number}", rating, f"9300000{number}", False),
        )
    service.generate_first_round(tournament.id)
    service.save_results(
        tournament.id,
        {
            pairing.id: "draw"
            for pairing in service.pairings(tournament.id, 1)
        },
    )

    preview = service.propose_later_round(tournament.id, 2)
    assert preview.pairing_policy == "score_first"

    service.generate_later_round(
        tournament.id,
        2,
        confirmed=True,
        expected_plan=preview,
    )
    generated = next(
        record
        for record in service.audit_log(tournament.id, round_number=2)
        if record.action == "swiss_pairings_generated"
    )
    generated_value = json.loads(generated.new_value)
    assert generated_value["pairing_policy"] == "score_first"
    assert all(
        {"white_score", "black_score", "score_difference", "explanation"}
        <= game.keys()
        for game in generated_value["games"]
    )


def test_forfeit_history_has_no_color_and_does_not_prohibit_opponent(service):
    tournament, _ = make_tournament(service)
    service.generate_first_round(tournament.id)
    round_one = list(service.pairings(tournament.id, 1))
    service.save_results(
        tournament.id,
        {
            pairing.id: (
                "white_forfeit_win" if index == 0 else "draw"
            )
            for index, pairing in enumerate(round_one)
        },
    )

    snapshot = service._later_round_pairing_request(tournament.id, 2)
    first_game = round_one[0]
    white = next(
        player
        for player in snapshot.players
        if player.player_id == first_game.white_player_id
    )
    black = next(
        player
        for player in snapshot.players
        if player.player_id == first_game.black_player_id
    )

    assert white.color_history == (None,)
    assert black.color_history == (None,)
    assert black.player_id not in white.played_opponents
    assert black.player_id in white.unplayed_opponents
    assert white.unplayed_forfeit_wins == 1


def test_earlier_correction_preserves_generated_later_rounds(service):
    tournament, _ = make_tournament(service)
    service.generate_first_round(tournament.id)
    round_one = list(service.pairings(tournament.id, 1))
    service.save_results(
        tournament.id, {pairing.id: "draw" for pairing in round_one}
    )
    service.generate_later_round(tournament.id, 2, confirmed=True)
    service.save_results(
        tournament.id,
        {
            pairing.id: "draw"
            for pairing in service.pairings(tournament.id, 2)
        },
    )
    service.generate_later_round(tournament.id, 3, confirmed=True)
    saved_round_two = service.pairings(tournament.id, 2)
    saved_round_three = service.pairings(tournament.id, 3)

    service.reopen_round(
        tournament.id, 1, reason="Signed result slip was corrected"
    )
    impact = service.save_results(
        tournament.id,
        {round_one[0].id: "white_win"},
        reason="Verified signed result slip",
    )

    assert impact.protected_rounds == (2,)
    assert impact.stale_rounds == (3,)
    assert service.pairings(tournament.id, 2) == saved_round_two
    assert service.pairings(tournament.id, 3) == saved_round_three
    assert service.rounds(tournament.id)[2].pairings_stale
    with pytest.raises(TournamentError, match="Round 3 pairings require director review"):
        service.propose_later_round(tournament.id, 4)
