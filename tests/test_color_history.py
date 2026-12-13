from __future__ import annotations

from tournament.color_history import build_color_histories, due_color_from_history
from tournament.models import (
    ByeRecord,
    PairingRecord,
    Player,
    PlayerInput,
    PlayerUpdate,
    RoundRecord,
)


def player(player_id: int, rating: int = 2000) -> Player:
    return Player(
        id=player_id,
        tournament_id=1,
        name=f"Player {player_id}",
        rating=rating - player_id,
        us_chess_id=None,
        is_unrated=False,
        registration_order=player_id,
    )


def histories(players, pairings, byes=(), *, through_round: int):
    return build_color_histories(
        players,
        pairings,
        byes,
        [RoundRecord(1, number, "completed") for number in range(1, through_round + 1)],
        pairing_numbers={item.id: item.id for item in players},
        through_round=through_round,
    )


def test_alternating_history_and_due_color_ignore_unplayed_rounds():
    players = [player(number) for number in range(1, 6)]
    pairings = [
        PairingRecord(1, 1, 1, 1, 1, 2, "white_win"),
        PairingRecord(2, 1, 2, 1, 3, 1, "black_win"),
        PairingRecord(3, 1, 3, 1, 1, 4, "draw"),
        PairingRecord(4, 1, 4, 1, 5, 1, "draw"),
    ]

    summary = histories(players, pairings, through_round=4)[0]

    assert summary.history_label == "W-B-W-B"
    assert (summary.white_games, summary.black_games) == (2, 2)
    assert summary.color_difference == 0
    assert summary.due_color == "white"
    assert (summary.consecutive_color, summary.consecutive_count) == ("black", 1)
    assert not summary.diagnostics
    assert due_color_from_history(("white", None, "black")) == "white"


def test_three_consecutive_colors_and_imbalance_are_diagnostic_warnings():
    players = [player(number) for number in range(1, 5)]
    pairings = [
        PairingRecord(number, 1, number, 1, 1, number + 1, "white_win")
        for number in range(1, 4)
    ]

    summary = histories(players, pairings, through_round=3)[0]
    codes = {item.code for item in summary.diagnostics}

    assert summary.history_label == "W-W-W"
    assert (summary.white_games, summary.black_games) == (3, 0)
    assert (summary.consecutive_color, summary.consecutive_count) == ("white", 3)
    assert {"color_imbalance", "three_color_streak"} <= codes


def test_byes_unplayed_forfeit_and_played_forfeit_are_distinguished():
    players = [player(1), player(2), player(3)]
    pairings = [
        PairingRecord(1, 1, 4, 1, 1, 2, "white_win", "forfeit"),
        PairingRecord(
            2,
            1,
            5,
            1,
            3,
            1,
            "black_win",
            "forfeit",
            played_before_forfeit=True,
        ),
    ]
    byes = [
        ByeRecord(1, 1, 1, 1, 0.5, "manual"),
        ByeRecord(2, 1, 1, 2, 0.0, "manual"),
        ByeRecord(3, 1, 1, 3, 1.0, "automatic_full"),
    ]

    summary = histories(players, pairings, byes, through_round=5)[0]

    assert summary.history_label == "H-U-FB-F(W)-B"
    assert (summary.white_games, summary.black_games) == (0, 1)
    assert summary.due_color == "white"
    assert [entry.counts_for_color for entry in summary.entries] == [
        False,
        False,
        False,
        False,
        True,
    ]
    assert summary.entries[3].result_label.endswith("unplayed forfeit")
    assert summary.entries[4].result_label.endswith("forfeit after play began")


def test_pending_assignment_is_projected_but_not_actual():
    players = [player(1), player(2), player(3)]
    pairings = [
        PairingRecord(1, 1, 1, 1, 1, 2, "white_win"),
        PairingRecord(2, 1, 2, 1, 1, 3, "pending"),
    ]
    rounds = [RoundRecord(1, 1, "completed"), RoundRecord(1, 2, "paired")]

    summary = build_color_histories(
        players,
        pairings,
        (),
        rounds,
        pairing_numbers={item.id: item.id for item in players},
        through_round=2,
    )[0]

    assert summary.history_label == "W-W*"
    assert (summary.white_games, summary.black_games) == (1, 0)
    assert (summary.projected_white_games, summary.projected_black_games) == (2, 0)
    assert summary.due_color == "black"
    assert "opposite_due_color" in {item.code for item in summary.diagnostics}


def test_result_correction_recalculates_played_forfeit_colors(service):
    tournament = service.create_tournament("Forfeit correction", 2)
    for number, rating in enumerate((2000, 1800), start=1):
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {number}", rating, f"8800000{number}", False),
        )
    service.generate_first_round(tournament.id)
    game = service.pairings(tournament.id, 1)[0]
    service.save_results(tournament.id, {game.id: "white_forfeit_win"})

    assert all(
        history.white_games == history.black_games == 0
        for history in service.color_histories(tournament.id)
    )
    assert all(
        standing.games_played == 0
        for standing in service.standings(tournament.id)
    )

    service.reopen_round(tournament.id, 1, reason="Moves were documented")
    service.save_results(
        tournament.id,
        {game.id: "white_played_forfeit_win"},
        reason="Forfeit occurred after play began",
    )
    corrected = {item.player_id: item for item in service.color_histories(tournament.id)}

    assert corrected[game.white_player_id].white_games == 1
    assert corrected[game.black_player_id].black_games == 1
    assert all(
        standing.games_played == 1
        for standing in service.standings(tournament.id)
    )
    stored = service.pairings(tournament.id, 1)[0]
    assert stored.played_before_forfeit is True
    assert stored.original_played_before_forfeit is False


def test_regeneration_rebuilds_projection_without_changing_actual_colors(service):
    tournament = service.create_tournament("Color regeneration", 3)
    registered = [
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {number}", rating, f"8900000{number}", False),
        )
        for number, rating in enumerate((2200, 2000, 1800, 1600), start=1)
    ]
    service.generate_first_round(tournament.id)
    service.save_results(
        tournament.id,
        {pairing.id: "draw" for pairing in service.pairings(tournament.id, 1)},
    )
    service.generate_later_round(tournament.id, 2, confirmed=True)
    before = {item.player_id: item for item in service.color_histories(tournament.id)}
    preview = service.propose_round_regeneration(tournament.id, 2)
    service.regenerate_later_round(
        tournament.id,
        2,
        confirmed=True,
        expected_plan=preview,
        reason="Verify color projection",
    )
    after = {item.player_id: item for item in service.color_histories(tournament.id)}

    for player_record in registered:
        assert (
            after[player_record.id].white_games,
            after[player_record.id].black_games,
        ) == (
            before[player_record.id].white_games,
            before[player_record.id].black_games,
        )
        assert after[player_record.id].entries[1].kind == "pending"
    round_two = service.pairings(tournament.id, 2)
    for pairing in round_two:
        assert after[pairing.white_player_id].entries[1].assigned_color == "white"
        assert after[pairing.black_player_id].entries[1].assigned_color == "black"


def test_withdrawal_and_reactivation_preserve_derived_history(service):
    tournament = service.create_tournament("Color reentry", 2)
    registered = [
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {number}", rating, f"8700000{number}", False),
        )
        for number, rating in enumerate((2000, 1800), start=1)
    ]
    service.generate_first_round(tournament.id)
    game = service.pairings(tournament.id, 1)[0]
    service.save_results(tournament.id, {game.id: "draw"})
    service.remove_player(tournament.id, registered[0].id)
    withdrawn = next(
        item
        for item in service.color_histories(tournament.id)
        if item.player_id == registered[0].id
    )

    assert withdrawn.active is False
    assert withdrawn.white_games + withdrawn.black_games == 1

    service.update_players(
        tournament.id,
        [
            PlayerUpdate(
                registered[0].id,
                registered[0].name,
                registered[0].rating,
                registered[0].us_chess_id,
                registered[0].is_unrated,
                True,
            )
        ],
    )
    reactivated = next(
        item
        for item in service.color_histories(tournament.id)
        if item.player_id == registered[0].id
    )
    assert reactivated.active is True
    assert (
        reactivated.white_games,
        reactivated.black_games,
        reactivated.history_label,
    ) == (
        withdrawn.white_games,
        withdrawn.black_games,
        withdrawn.history_label,
    )
