from __future__ import annotations

import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

from tournament.database import Repository
from tournament.models import PlayerInput
from tournament.service import TournamentService


def test_sidebar_create_tournament_form_submits_working_values(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "create-interface.db"
    monkeypatch.setenv("CHESS_TOURNAMENT_DB", str(database_path))
    app_path = Path(__file__).parents[1] / "app.py"
    app = AppTest.from_file(str(app_path)).run(timeout=20)

    next(
        item for item in app.text_input if item.label == "Tournament name"
    ).input("Public Release Test")
    next(
        item for item in app.number_input if item.label == "Number of rounds"
    ).set_value(3)
    next(
        item
        for item in app.selectbox
        if item.label == "Board 1 top-player color"
    ).select("black")
    next(
        button for button in app.button if button.label == "Create tournament"
    ).click().run(timeout=20)

    assert not app.exception
    created = TournamentService(Repository(database_path)).tournaments()
    assert len(created) == 1
    assert created[0].name == "Public Release Test"
    assert created[0].number_of_rounds == 3
    assert created[0].first_board_top_color == "black"


def test_restart_uses_a_separate_confirmation_dialog(tmp_path, monkeypatch):
    database_path = tmp_path / "reset-dialog-interface.db"
    service = TournamentService(Repository(database_path))
    service.create_tournament("Reset Dialog", 3)
    monkeypatch.setenv("CHESS_TOURNAMENT_DB", str(database_path))
    app_path = Path(__file__).parents[1] / "app.py"
    app = AppTest.from_file(str(app_path)).run(timeout=20)

    next(
        button
        for button in app.button
        if button.label == "Review restart details"
    ).click().run(timeout=20)

    assert not app.exception
    assert any(
        item.label == "Type the tournament name to confirm"
        for item in app.text_input
    )
    final_button = next(
        button for button in app.button if button.label == "Restart tournament"
    )
    assert final_button.disabled is True
    assert service.get_tournament(1).status == "setup"


def test_pairings_grid_contains_names_ratings_scores_and_result_dropdown(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "interface.db"
    service = TournamentService(Repository(database_path))
    tournament = service.create_tournament("Pairings Grid", 4)
    ratings = (2200, 2050, 1900, 1750, 1600, 1450, 1325, 1200)
    for index, rating in enumerate(ratings, start=1):
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {index}", rating, f"5000000{index}", False),
        )
    service.generate_first_round(tournament.id)

    monkeypatch.setenv("CHESS_TOURNAMENT_DB", str(database_path))
    app_path = Path(__file__).parents[1] / "app.py"
    app = AppTest.from_file(str(app_path)).run(timeout=20)

    assert not app.exception
    expected_columns = [
        "Board",
        "White",
        "White Rating",
        "White Score",
        "Result",
        "Black",
        "Black Rating",
        "Black Score",
    ]
    pairings_grid = next(
        frame
        for frame in app.dataframe
        if list(frame.value.columns) == expected_columns
    )
    assert pairings_grid.value["White"].str.strip().ne("").all()
    assert pairings_grid.value["Black"].str.strip().ne("").all()
    assert pairings_grid.value["White Rating"].tolist() == [
        "2200",
        "1450",
        "1900",
        "1200",
    ]
    assert pairings_grid.value["White Score"].tolist() == ["0.0"] * 4
    assert pairings_grid.value["Black Score"].tolist() == ["0.0"] * 4
    assert pairings_grid.value["Result"].tolist() == ["Pending"] * 4

    column_config = json.loads(pairings_grid.proto.columns)
    assert column_config["Result"]["type_config"] == {
        "type": "selectbox",
        "options": [
            "Pending",
            "1-0",
            "½-½",
            "0-1",
            "X-F · White forfeit win",
            "F-X · Black forfeit win",
            "Z-Z · Forfeit draw",
            "1-0 · Played game; White win by forfeit",
            "0-1 · Played game; Black win by forfeit",
            "½-½ · Played game; forfeit draw",
        ],
    }

    color_grid = next(
        frame
        for frame in app.dataframe
        if {"No.", "Player", "W", "B", "W-B", "History", "Due", "Rd 1"}
        <= set(frame.value.columns)
    )
    assert color_grid.value["W"].tolist() == [0] * 8
    assert color_grid.value["B"].tolist() == [0] * 8
    assert set(color_grid.value["Rd 1"]) == {"W*", "B*"}
    assert color_grid.value["Projected W"].sum() == 4
    assert color_grid.value["Projected B"].sum() == 4


def test_standings_grid_uses_current_opponent_ranks_in_result_codes(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "standings-interface.db"
    service = TournamentService(Repository(database_path))
    tournament = service.create_tournament("Wall Chart", 3)
    for index, rating in enumerate((2000, 1800, 1600, 1400), start=1):
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {index}", rating, f"6000000{index}", False),
        )
    service.generate_first_round(tournament.id)
    pairings = service.pairings(tournament.id, 1)
    service.save_results(
        tournament.id,
        {
            pairings[0].id: "black_win",
            pairings[1].id: "draw",
        },
    )

    monkeypatch.setenv("CHESS_TOURNAMENT_DB", str(database_path))
    app_path = Path(__file__).parents[1] / "app.py"
    app = AppTest.from_file(str(app_path)).run(timeout=20)

    assert not app.exception
    standings_grid = next(
        frame
        for frame in app.dataframe
        if {"Rank", "No.", "Player", "Rd 1", "Score", "GP"}.issubset(
            frame.value.columns
        )
    )
    round_codes = standings_grid.value.set_index("Player")["Rd 1"].to_dict()
    assert round_codes == {
        "Player 3": "W 4",
        "Player 2": "D 3",
        "Player 4": "D 2",
        "Player 1": "L 1",
    }


def test_completed_tournament_shows_final_state_and_reopen_action(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "completed-interface.db"
    service = TournamentService(Repository(database_path))
    tournament = service.create_tournament("Finished Event", 1)
    for index, rating in enumerate((2000, 1800, 1600, 1400), start=1):
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {index}", rating, f"6900000{index}", False),
        )
    service.generate_first_round(tournament.id)
    service.save_results(
        tournament.id,
        {
            pairing.id: "draw"
            for pairing in service.pairings(tournament.id, 1)
        },
    )
    service.complete_tournament(tournament.id, confirmed=True)

    monkeypatch.setenv("CHESS_TOURNAMENT_DB", str(database_path))
    app_path = Path(__file__).parents[1] / "app.py"
    app = AppTest.from_file(str(app_path)).run(timeout=20)

    assert not app.exception
    assert any("Tournament completed" in item.value for item in app.success)
    assert any(item.value == "Final Standings" for item in app.header)
    assert any(button.label == "Reopen tournament" for button in app.button)
    player_editor = next(
        editor
        for editor in app.dataframe
        if {"Player", "Rating", "US Chess ID", "Unrated", "Active"}
        == set(editor.value.columns)
    )
    assert player_editor.proto.disabled is True

    next(
        item
        for item in app.text_input
        if item.label == "Reason for reopening"
    ).input("Correct a signed result slip").run(timeout=20)
    next(
        item
        for item in app.checkbox
        if item.label.startswith("I understand the final standings")
    ).check().run(timeout=20)
    reopen_button = next(
        button for button in app.button if button.label == "Reopen tournament"
    )
    assert reopen_button.disabled is False
    reopen_button.click().run(timeout=20)

    assert TournamentService(Repository(database_path)).get_tournament(
        tournament.id
    ).status == "in_progress"


def test_later_round_preview_is_read_only_until_director_confirms(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "swiss-preview-interface.db"
    service = TournamentService(Repository(database_path))
    tournament = service.create_tournament("Swiss Preview", 3)
    for index, rating in enumerate(
        (2200, 2050, 1900, 1750, 1600, 1450, 1325, 1200), start=1
    ):
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {index}", rating, f"6100000{index}", False),
        )
    service.generate_first_round(tournament.id)
    service.save_results(
        tournament.id,
        {
            pairing.id: "draw"
            for pairing in service.pairings(tournament.id, 1)
        },
    )

    monkeypatch.setenv("CHESS_TOURNAMENT_DB", str(database_path))
    app_path = Path(__file__).parents[1] / "app.py"
    app = AppTest.from_file(str(app_path)).run(timeout=20)
    round_selector = next(
        selectbox for selectbox in app.selectbox if selectbox.label == "Round"
    )
    round_selector.select(2).run(timeout=20)
    next(
        button
        for button in app.button
        if button.label == "Preview round 2 Swiss pairings"
    ).click().run(timeout=20)

    assert not app.exception
    assert not any(
        selectbox.label == "Later-round pairing policy"
        for selectbox in app.selectbox
    )
    assert not TournamentService(Repository(database_path)).round_exists(
        tournament.id, 2
    )
    preview_grid = next(
        frame
        for frame in app.dataframe
        if list(frame.value.columns)
        == [
            "Board",
            "White",
            "W Rtg",
            "W Score",
            "Black",
            "B Rtg",
            "B Score",
            "Score Δ",
        ]
    )
    assert len(preview_grid.value) == 4
    assert preview_grid.value["W Score"].tolist() == ["0.5"] * 4
    assert preview_grid.value["B Score"].tolist() == ["0.5"] * 4
    assert preview_grid.value["Score Δ"].tolist() == ["0.0"] * 4

    next(
        checkbox
        for checkbox in app.checkbox
        if checkbox.label.startswith("I reviewed these pairings")
    ).check().run(timeout=20)
    next(
        button
        for button in app.button
        if button.label == "Confirm and create round 2"
    ).click().run(timeout=20)

    reloaded = TournamentService(Repository(database_path))
    assert reloaded.round_exists(tournament.id, 2)
    assert len(reloaded.pairings(tournament.id, 2)) == 4


def test_unstarted_round_can_be_explicitly_regenerated_from_interface(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "swiss-regeneration-interface.db"
    service = TournamentService(Repository(database_path))
    tournament = service.create_tournament("Swiss Regeneration", 3)
    for index, rating in enumerate(
        (2200, 2050, 1900, 1750, 1600, 1450, 1325, 1200), start=1
    ):
        service.register_player(
            tournament.id,
            PlayerInput(f"Player {index}", rating, f"6200000{index}", False),
        )
    service.generate_first_round(tournament.id)
    service.save_results(
        tournament.id,
        {
            pairing.id: "draw"
            for pairing in service.pairings(tournament.id, 1)
        },
    )
    service.generate_later_round(tournament.id, 2, confirmed=True)
    original_ids = {pairing.id for pairing in service.pairings(tournament.id, 2)}

    monkeypatch.setenv("CHESS_TOURNAMENT_DB", str(database_path))
    app_path = Path(__file__).parents[1] / "app.py"
    app = AppTest.from_file(str(app_path)).run(timeout=20)
    next(
        selectbox for selectbox in app.selectbox if selectbox.label == "Round"
    ).select(2).run(timeout=20)
    next(
        button
        for button in app.button
        if button.label == "Preview Score-First regeneration"
    ).click().run(timeout=20)

    assert not app.exception
    regeneration_grid = next(
        frame
        for frame in app.dataframe
        if list(frame.value.columns)
        == ["Board", "White", "W Score", "Black", "B Score", "Score Δ"]
    )
    assert len(regeneration_grid.value) == 4
    assert regeneration_grid.value["W Score"].tolist() == ["0.5"] * 4
    assert regeneration_grid.value["B Score"].tolist() == ["0.5"] * 4

    next(
        text_input
        for text_input in app.text_input
        if text_input.label == "Reason for regeneration"
    ).input("Explicit score-first regeneration").run(timeout=20)
    next(
        checkbox
        for checkbox in app.checkbox
        if checkbox.label.startswith("I reviewed and confirm replacement")
    ).check().run(timeout=20)
    next(
        button
        for button in app.button
        if button.label == "Confirm and replace pairings"
    ).click().run(timeout=20)

    reloaded = TournamentService(Repository(database_path))
    replacement_ids = {
        pairing.id for pairing in reloaded.pairings(tournament.id, 2)
    }
    assert replacement_ids.isdisjoint(original_ids)
    assert any(
        record.action == "swiss_pairings_regenerated"
        for record in reloaded.audit_log(tournament.id, round_number=2)
    )

