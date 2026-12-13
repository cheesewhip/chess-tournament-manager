from __future__ import annotations

from collections import Counter, defaultdict

from tournament.database import Repository
from tournament.models import PlayerInput
from tournament.service import TournamentService


def setup_field(service: TournamentService, count: int, rounds: int = 5):
    tournament = service.create_tournament(f"{count}-player Swiss", rounds)
    players = [
        service.register_player(
            tournament.id,
            PlayerInput(
                f"Player {number}",
                2400 - number * 50,
                f"800{count:02d}{number:03d}",
                False,
            ),
        )
        for number in range(1, count + 1)
    ]
    service.generate_first_round(tournament.id)
    numbers = service.pairing_numbers(tournament.id)
    return tournament, players, numbers


def numbered_pairs(service, tournament_id, round_number, numbers):
    return {
        frozenset(
            (
                numbers[pairing.white_player_id],
                numbers[pairing.black_player_id],
            )
        )
        for pairing in service.pairings(tournament_id, round_number)
    }


def assert_round_partition(service, tournament_id, round_number, player_ids):
    participants = [
        player_id
        for pairing in service.pairings(tournament_id, round_number)
        for player_id in (pairing.white_player_id, pairing.black_player_id)
    ]
    assert Counter(participants) == Counter(player_ids)


def save_all_draws(service, tournament_id, round_number):
    service.save_results(
        tournament_id,
        {
            pairing.id: "draw"
            for pairing in service.pairings(tournament_id, round_number)
        },
    )


def test_eight_player_five_round_reference_sequence_and_reload(tmp_path):
    database_path = tmp_path / "eight-multiround.db"
    service = TournamentService(Repository(database_path))
    tournament, players, numbers = setup_field(service, 8)
    player_ids = [player.id for player in players]
    expected = {
        1: {(1, 5), (2, 6), (3, 7), (4, 8)},
        2: {(1, 7), (2, 8), (3, 5), (4, 6)},
        3: {(1, 6), (2, 5), (3, 8), (4, 7)},
        4: {(1, 8), (2, 7), (3, 6), (4, 5)},
        # After four upper/lower cycles, every upper-half player has met every
        # lower-half player. Repeat avoidance therefore requires interchanges.
        5: {(1, 4), (2, 3), (5, 8), (6, 7)},
    }
    expected = {
        round_number: {frozenset(pair) for pair in pairs}
        for round_number, pairs in expected.items()
    }
    previous_opponents: set[frozenset[int]] = set()
    color_history: dict[int, list[str]] = defaultdict(list)

    for round_number in range(1, 6):
        assert_round_partition(
            service, tournament.id, round_number, player_ids
        )
        actual = numbered_pairs(
            service, tournament.id, round_number, numbers
        )
        assert actual == expected[round_number]
        assert not (actual & previous_opponents)
        previous_opponents.update(actual)

        for pairing in service.pairings(tournament.id, round_number):
            color_history[pairing.white_player_id].append("white")
            color_history[pairing.black_player_id].append("black")
        assert all(
            len(history) < 3 or len(set(history[-3:])) > 1
            for history in color_history.values()
        )

        save_all_draws(service, tournament.id, round_number)
        assert {
            standing.points
            for standing in service.standings(
                tournament.id, through_round=round_number
            )
        } == {round_number * 0.5}
        if round_number < 5:
            first_preview = service.propose_later_round(
                tournament.id, round_number + 1
            )
            second_preview = service.propose_later_round(
                tournament.id, round_number + 1
            )
            assert first_preview == second_preview
            assert not first_preview.requires_director_review
            service.generate_later_round(
                tournament.id, round_number + 1, confirmed=True
            )

    reloaded = TournamentService(Repository(database_path))
    assert len(reloaded.pairings(tournament.id)) == 20
    assert all(
        round_record.status == "completed"
        for round_record in reloaded.rounds(tournament.id)
    )
    assert numbered_pairs(reloaded, tournament.id, 5, numbers) == expected[5]


def test_sixteen_player_four_round_reference_constraints(service):
    tournament, players, numbers = setup_field(service, 16)
    player_ids = [player.id for player in players]
    expected = {
        1: {
            (1, 9), (2, 10), (3, 11), (4, 12),
            (5, 13), (6, 14), (7, 15), (8, 16),
        },
        2: {
            (1, 11), (2, 12), (3, 9), (4, 10),
            (5, 15), (6, 16), (7, 13), (8, 14),
        },
        3: {
            (1, 10), (2, 9), (3, 13), (4, 14),
            (5, 11), (6, 12), (7, 16), (8, 15),
        },
        4: {
            (1, 13), (2, 14), (3, 10), (4, 9),
            (5, 16), (6, 15), (7, 11), (8, 12),
        },
    }
    expected = {
        round_number: {frozenset(pair) for pair in pairs}
        for round_number, pairs in expected.items()
    }
    seen: set[frozenset[int]] = set()

    for round_number in range(1, 5):
        assert_round_partition(
            service, tournament.id, round_number, player_ids
        )
        actual = numbered_pairs(
            service, tournament.id, round_number, numbers
        )
        assert actual == expected[round_number]
        assert not actual & seen
        seen.update(actual)
        save_all_draws(service, tournament.id, round_number)
        if round_number < 4:
            proposal = service.propose_later_round(
                tournament.id, round_number + 1
            )
            assert proposal.search_mode == "exact"
            assert all(game.score_difference == 0 for game in proposal.games)
            assert not proposal.requires_director_review
            service.generate_later_round(
                tournament.id, round_number + 1, confirmed=True
            )
