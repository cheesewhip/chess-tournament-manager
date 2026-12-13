from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from tournament.database import Repository
from tournament.models import Player, PlayerInput, PlayerUpdate
from tournament.service import TournamentError, TournamentService
from tournament.validation import ValidationError


APP_DIR = Path(__file__).resolve().parent
DEFAULT_DATABASE = APP_DIR / "data" / "tournaments.db"
RESULT_LABELS = {
    "pending": "Pending",
    "white_win": "1-0",
    "draw": "½-½",
    "black_win": "0-1",
    "white_forfeit_win": "X-F · White forfeit win",
    "black_forfeit_win": "F-X · Black forfeit win",
    "forfeit_draw": "Z-Z · Forfeit draw",
    "white_played_forfeit_win": "1-0 · Played game; White win by forfeit",
    "black_played_forfeit_win": "0-1 · Played game; Black win by forfeit",
    "played_forfeit_draw": "½-½ · Played game; forfeit draw",
}
RESULT_VALUES = {label: value for value, label in RESULT_LABELS.items()}
BYE_LABELS = {
    "Zero-point bye (0)": 0.0,
    "Half-point bye (½)": 0.5,
}
PAIRING_POLICY_LABELS = {
    "score_first": "Score-First Swiss",
    # Historical audit values remain readable after the algorithm change.
    "uscf_standard": "Legacy US Chess Standard mode",
    "club_closer_scores": "Legacy closer-scores mode",
}
ROUND_STATUS_LABELS = {
    "paired": "Paired · not started",
    "in_progress": "In progress",
    "completed": "Completed",
    "reopened": "Reopened for correction",
}
TOURNAMENT_STATUS_LABELS = {
    "setup": "Setup",
    "in_progress": "In Progress",
    "completed": "Completed",
}
LOCAL_TIMEZONE = ZoneInfo("America/New_York")


st.set_page_config(
    page_title="Tournament Desk",
    page_icon="♞",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Layout, inputs, tables, and feedback remain native Streamlit components.
st.markdown(
    """
    <style>
      .block-container { max-width: 1320px; padding-top: 1.75rem; padding-bottom: 3rem; }
      h1, h2, h3 { letter-spacing: -0.025em; }
      [data-testid="stCaptionContainer"] { line-height: 1.45; }
      [data-testid="stMetric"] {
        background: color-mix(in srgb, var(--secondary-background-color) 72%, white);
        border: 1px solid color-mix(in srgb, var(--text-color) 12%, transparent);
        border-radius: 0.65rem;
        padding: 0.9rem 1rem;
      }
      [data-testid="stForm"] { border-radius: 0.65rem; }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_resource
def get_service(database_path: str) -> TournamentService:
    return TournamentService(Repository(database_path))


def announce(kind: str, message: str) -> None:
    st.session_state["notice"] = (kind, message)


def show_notice() -> None:
    notice = st.session_state.pop("notice", None)
    if notice:
        kind, message = notice
        getattr(st, kind)(message)


def rating_label(player: Player) -> str:
    return "UR" if player.is_unrated else str(player.rating)


def stored_result_value(
    result: str, result_type: str, played_before_forfeit: bool = False
) -> str:
    if result_type == "played":
        return result
    if played_before_forfeit:
        if result == "white_win":
            return "white_played_forfeit_win"
        if result == "black_win":
            return "black_played_forfeit_win"
        return "played_forfeit_draw"
    if result == "white_win":
        return "white_forfeit_win"
    if result == "black_win":
        return "black_forfeit_win"
    return "forfeit_draw"


def result_value(pairing) -> str:
    return stored_result_value(
        pairing.result,
        pairing.result_type,
        pairing.played_before_forfeit,
    )


def correction_notice(prefix: str, impact) -> str:
    parts = [prefix]
    if impact.stale_rounds:
        rounds = ", ".join(str(value) for value in impact.stale_rounds)
        parts.append(
            f"Unstarted round(s) {rounds} are flagged for pairing review."
        )
    if impact.protected_rounds:
        rounds = ", ".join(str(value) for value in impact.protected_rounds)
        parts.append(
            f"Started/completed round(s) {rounds} were preserved."
        )
    return " ".join(parts)


def swiss_generation_metadata(audit_records) -> dict | None:
    generated = next(
        (
            record
            for record in audit_records
            if record.action
            in {"swiss_pairings_generated", "swiss_pairings_regenerated"}
            and record.new_value
        ),
        None,
    )
    if generated is None:
        return None
    try:
        value = json.loads(generated.new_value)
    except (TypeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def player_updates_from_editor(editor: pd.DataFrame) -> list[PlayerUpdate]:
    updates: list[PlayerUpdate] = []
    for player_id, row in editor.iterrows():
        is_unrated = bool(row["Unrated"])
        raw_rating = row["Rating"]
        if is_unrated or pd.isna(raw_rating):
            rating = None
        else:
            numeric_rating = float(raw_rating)
            if not numeric_rating.is_integer():
                raise ValidationError("Ratings must be whole numbers.")
            rating = int(numeric_rating)

        raw_us_chess_id = row["US Chess ID"]
        us_chess_id = (
            None
            if pd.isna(raw_us_chess_id) or not str(raw_us_chess_id).strip()
            else str(raw_us_chess_id).strip()
        )
        updates.append(
            PlayerUpdate(
                id=int(player_id),
                name=str(row["Player"]),
                rating=rating,
                us_chess_id=us_chess_id,
                is_unrated=is_unrated,
                active=bool(row["Active"]),
            )
        )
    return updates


def roster_frame(players: list[Player]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "Player": player.name,
                "Rating": player.rating,
                "US Chess ID": player.us_chess_id or "",
                "Unrated": player.is_unrated,
                "Active": player.active,
            }
            for player in players
        ],
        index=[player.id for player in players],
    )


@st.dialog("Confirm tournament reset")
def confirm_tournament_reset(
    tournament_id: int,
    tournament_name: str,
    *,
    mode: str,
    reactivate_players: bool,
) -> None:
    action_label = "Restart tournament" if mode == "restart" else "Full reset"
    if mode == "restart":
        st.warning(
            "This clears generated rounds, pairings, results, automatic byes, "
            "seed order, and correction history. The roster, settings, and "
            "requested zero/half-point byes are retained."
        )
    else:
        st.warning(
            "This also clears every registered player and requested bye from the "
            "active event. Tournament settings are retained."
        )
    st.info(
        "A complete, integrity-checked SQLite backup is created before the reset."
    )
    confirmation_name = st.text_input(
        "Type the tournament name to confirm",
        placeholder=tournament_name,
        key=f"reset_name_{tournament_id}_{mode}",
    )
    confirmed = st.checkbox(
        "I understand which active tournament data will be reset",
        key=f"reset_confirm_{tournament_id}_{mode}",
    )
    if st.button(
        action_label,
        type="primary",
        disabled=(
            not confirmed or confirmation_name.strip() != tournament_name
        ),
        key=f"reset_submit_{tournament_id}_{mode}",
    ):
        try:
            summary = service.reset_tournament(
                tournament_id,
                mode=mode,
                confirmation_name=confirmation_name,
                confirmed=True,
                reactivate_players=reactivate_players,
            )
            for key in tuple(st.session_state):
                if str(key).startswith(f"roster_editor_{tournament_id}_"):
                    st.session_state.pop(key, None)
            if summary.mode == "restart":
                message = (
                    "Tournament restarted. The roster and requested byes were kept; "
                    f"{summary.rounds_removed} round(s) and "
                    f"{summary.pairings_removed} pairing(s) were cleared."
                )
            else:
                message = (
                    "Tournament fully reset. "
                    f"{summary.players_removed} player(s), "
                    f"{summary.rounds_removed} round(s), and "
                    f"{summary.byes_removed} bye assignment(s) were cleared."
                )
            announce("success", f"{message} Backup: {summary.backup_path}")
            st.rerun()
        except (ValidationError, TournamentError) as error:
            st.error(str(error))


database_path = os.environ.get("CHESS_TOURNAMENT_DB", str(DEFAULT_DATABASE))
service = get_service(database_path)
tournaments = service.tournaments()

with st.sidebar:
    st.title("♞ Tournament Desk")
    st.caption("Local tournament management")

    selected_id: int | None = None
    if tournaments:
        tournament_by_id = {item.id: item for item in tournaments}
        remembered_id = st.session_state.get("tournament_id")
        default_index = next(
            (
                index
                for index, item in enumerate(tournaments)
                if item.id == remembered_id
            ),
            0,
        )
        selected_id = st.selectbox(
            "Tournament",
            options=[item.id for item in tournaments],
            index=default_index,
            format_func=lambda item_id: tournament_by_id[item_id].name,
        )
        st.session_state["tournament_id"] = selected_id

    with st.expander("Create tournament", expanded=False):
        with st.form("create_tournament", border=False):
            new_name = st.text_input("Tournament name")
            new_rounds = st.number_input(
                "Number of rounds", min_value=1, max_value=20, value=4, step=1
            )
            new_top_color = st.selectbox(
                "Board 1 top-player color",
                options=["white", "black"],
                format_func=str.title,
                help="Record the tournament director's first-board coin toss.",
            )
            create_submitted = st.form_submit_button(
                "Create tournament", type="primary", width="stretch"
            )
        if create_submitted:
            try:
                created = service.create_tournament(
                    new_name,
                    int(new_rounds),
                    new_top_color,
                )
                st.session_state["tournament_id"] = created.id
                announce("success", f"Created {created.name}.")
                st.rerun()
            except (ValidationError, TournamentError) as error:
                st.error(str(error))

    st.divider()
    st.caption(
        "Later rounds use Score-First Swiss as a reviewed, complete-field proposal. "
        "This is not a claim of full US Chess compliance."
    )

if selected_id is None:
    st.title("Tournament Desk")
    st.subheader("Run your event from one clear workspace")
    st.write(
        "Create a tournament in the sidebar to register players, manage byes, "
        "pair round one, enter results, and track standings."
    )
    with st.container(border=True):
        st.markdown("**Getting started**")
        st.write("1. Create a tournament  ·  2. Add players  ·  3. Generate round one")
    st.stop()

tournament = service.get_tournament(selected_id)
all_players = list(service.players(selected_id, active_only=False))
active_players = [player for player in all_players if player.active]
player_by_id = {player.id: player for player in all_players}
all_pairings = list(service.pairings(selected_id))
all_byes = list(service.byes(selected_id))
round_records = list(service.rounds(selected_id))
round_by_number = {item.round_number: item for item in round_records}
round_one_exists = service.round_exists(selected_id, 1)
completed_games = sum(pairing.result != "pending" for pairing in all_pairings)
pending_games = sum(pairing.result == "pending" for pairing in all_pairings)
tournament_locked = tournament.status == "completed"
completion_issues = service.tournament_completion_issues(selected_id)

st.title(tournament.name)
event_state = (
    "Completed"
    if tournament_locked
    else "Not started"
    if tournament.current_round == 0
    else f"Round {tournament.current_round} of {tournament.number_of_rounds}"
)
st.caption(
    f"Status: {TOURNAMENT_STATUS_LABELS[tournament.status]}  ·  {event_state}  ·  "
    f"{tournament.number_of_rounds}-round event  ·  "
    f"Board 1 top player: {tournament.first_board_top_color.title()}  ·  "
    f"Pairing algorithm: {PAIRING_POLICY_LABELS[tournament.pairing_policy]}"
)
if tournament_locked:
    completed_when = (
        f" on {tournament.completed_at}" if tournament.completed_at else ""
    )
    st.success(
        f"Tournament completed{completed_when}. Final records are read-only; "
        "round history, standings, and statistics remain available."
    )
elif tournament.final_standings_needs_review:
    st.warning(
        "This tournament was reopened. Final standings need director review "
        "before it can be completed again."
    )
show_notice()

overview_tab, players_tab, pairings_tab, standings_tab, byes_tab = st.tabs(
    [
        "Tournament Overview",
        "Players",
        "Pairings",
        "Standings",
        "Byes",
    ]
)

with overview_tab:
    metric_columns = st.columns(5)
    metric_columns[0].metric(
        "Tournament status", TOURNAMENT_STATUS_LABELS[tournament.status]
    )
    metric_columns[1].metric("Current round", event_state)
    metric_columns[2].metric("Active players", len(active_players))
    metric_columns[3].metric("Completed games", completed_games)
    metric_columns[4].metric("Pending results", pending_games)

    st.subheader("Next action")
    with st.container(border=True):
        if tournament_locked:
            st.markdown("**Tournament complete**")
            st.write(
                "Review the final standings and round history. Reopen the event "
                "only when a correction is required."
            )
        elif not active_players:
            st.markdown("**Add players to the tournament**")
            st.write(
                "Open **Players** to register players manually or import a CSV file."
            )
        elif not round_one_exists:
            st.markdown("**Prepare and generate round 1**")
            st.write(
                "Confirm the active roster and requested byes, then open "
                "**Pairings** to generate the round."
            )
        elif pending_games:
            noun = "result" if pending_games == 1 else "results"
            st.markdown(f"**Enter {pending_games} pending game {noun}**")
            st.write(
                "Open **Pairings**, choose each result, and save once for the round."
            )
        else:
            st.markdown(f"**Round {tournament.current_round} results are complete**")
            st.write(
                "Review **Standings**, then open **Pairings** to preview the next "
                "Swiss round. The proposal is not saved until you confirm it."
            )

    st.subheader("Event status")
    status_rows = [
        {
            "Round": round_number,
            "Status": (
                ROUND_STATUS_LABELS[round_by_number[round_number].status]
                + (
                    " · review needed"
                    if round_by_number[round_number].pairings_stale
                    else ""
                )
                if round_number in round_by_number
                else "Not paired"
            ),
            "Games": len(
                [p for p in all_pairings if p.round_number == round_number]
            ),
        }
        for round_number in range(1, tournament.number_of_rounds + 1)
    ]
    st.dataframe(
        status_rows,
        hide_index=True,
        width="stretch",
        column_config={
            "Round": st.column_config.NumberColumn("Round", format="%d"),
            "Games": st.column_config.NumberColumn("Games", format="%d"),
        },
    )

    with st.expander(
        "Complete or reopen tournament",
        expanded=tournament_locked or not completion_issues,
    ):
        if tournament_locked:
            st.markdown("**Final standings are locked**")
            st.write(
                "Reopening preserves every pairing, result, bye, color-history "
                "source record, and audit entry, but enables corrections again."
            )
            reopen_tournament_reason = st.text_input(
                "Reason for reopening",
                placeholder="Example: correct a signed result slip",
                key=f"reopen_tournament_reason_{selected_id}",
            )
            reopen_tournament_confirmed = st.checkbox(
                "I understand the final standings will require review again",
                key=f"confirm_reopen_tournament_{selected_id}",
            )
            if st.button(
                "Reopen tournament",
                type="primary",
                disabled=(
                    not reopen_tournament_confirmed
                    or not reopen_tournament_reason.strip()
                ),
                key=f"reopen_tournament_{selected_id}",
            ):
                try:
                    service.reopen_tournament(
                        selected_id,
                        confirmed=True,
                        reason=reopen_tournament_reason,
                    )
                    announce(
                        "success",
                        "Tournament reopened. Existing records were preserved; "
                        "reopen an individual round before correcting it.",
                    )
                    st.rerun()
                except (ValidationError, TournamentError) as error:
                    st.error(str(error))
        else:
            if completion_issues:
                st.write("Complete the following before finalizing the event:")
                for issue in completion_issues:
                    st.write(f"- {issue}")
            else:
                st.success(
                    "All scheduled rounds and results are complete, pairings are "
                    "reviewed, and final standings calculated successfully."
                )
            complete_confirmed = st.checkbox(
                "I reviewed the final standings and want to make the tournament read-only",
                disabled=bool(completion_issues),
                key=f"confirm_complete_tournament_{selected_id}",
            )
            if st.button(
                "Complete Tournament",
                type="primary",
                disabled=bool(completion_issues) or not complete_confirmed,
            ):
                try:
                    service.complete_tournament(selected_id, confirmed=True)
                    announce(
                        "success",
                        "Tournament completed. Final standings and all event records were preserved.",
                    )
                    st.rerun()
                except (ValidationError, TournamentError) as error:
                    st.error(str(error))

    with st.expander("Advanced tournament settings"):
        with st.form("tournament_settings", border=False):
            settings_name = st.text_input(
                "Tournament name",
                value=tournament.name,
                disabled=tournament_locked,
            )
            settings_rounds = st.number_input(
                "Number of rounds",
                min_value=1,
                max_value=20,
                value=tournament.number_of_rounds,
                step=1,
                disabled=tournament_locked,
            )
            color_options = ["white", "black"]
            settings_color = st.selectbox(
                "Round 1, board 1 top-player color",
                options=color_options,
                index=color_options.index(tournament.first_board_top_color),
                format_func=str.title,
                disabled=bool(tournament.current_round) or tournament_locked,
                help="This setting is locked after round 1 is generated.",
            )
            settings_submitted = st.form_submit_button(
                "Save settings", type="primary", disabled=tournament_locked
            )
        if settings_submitted:
            try:
                service.update_tournament(
                    selected_id,
                    name=settings_name,
                    number_of_rounds=int(settings_rounds),
                    first_board_top_color=settings_color,
                )
                for key in tuple(st.session_state):
                    if str(key).startswith(f"swiss_preview_{selected_id}_"):
                        st.session_state.pop(key, None)
                announce("success", "Tournament settings saved.")
                st.rerun()
            except (ValidationError, TournamentError) as error:
                st.error(str(error))

    with st.expander("Danger zone · restart or reset"):
        st.warning(
            "These actions remove tournament progress from the active event. A "
            "recoverable full SQLite backup is created automatically first. They do not "
            "change the tournament name, round count, color setting, pairing "
            "algorithm, or bye policy."
        )
        st.markdown(
            "**Restart tournament** — keeps the roster and requested zero/half-point "
            "byes, but clears rounds, pairings, results, automatic full-point byes, "
            "seed order, and correction history.\n\n"
            "**Full reset** — also removes every player and every bye request, leaving "
            "an empty tournament with the current settings."
        )
        reset_mode_label = st.radio(
            "Reset action",
            options=["Restart tournament", "Full reset"],
        )
        reset_reactivate = st.checkbox(
            "Reactivate all retained players",
            value=True,
            disabled=reset_mode_label == "Full reset",
            help="Applies only to Restart tournament; Full reset removes the roster.",
        )
        reset_mode = (
            "restart"
            if reset_mode_label == "Restart tournament"
            else "full_reset"
        )
        if st.button(
            "Review restart details"
            if reset_mode == "restart"
            else "Review full reset details",
        ):
            confirm_tournament_reset(
                selected_id,
                tournament.name,
                mode=reset_mode,
                reactivate_players=reset_reactivate,
            )

    st.info(
        "Round 1 uses its separate top-half/bottom-half engine; later rounds use "
        "Score-First Swiss. The application does not claim complete US Chess "
        "Swiss-system compliance."
    )

with players_tab:
    st.header("Players")
    registration_locked = tournament.current_round > 0 or tournament_locked
    if registration_locked:
        if tournament_locked:
            st.info(
                "The completed roster is read-only. Reopen the tournament before "
                "correcting player details or active status."
            )
        else:
            st.info(
                "You can still correct player names, ratings, IDs, and active status. "
                "New registrations remain unavailable because late-entry pairing rules "
                "are not implemented. Existing pairings are never changed automatically."
            )

    if not registration_locked:
        add_column, import_column = st.columns(2, gap="large")
        with add_column, st.container(border=True):
            st.subheader("Add a player")
            with st.form("register_player", clear_on_submit=True, border=False):
                player_name = st.text_input("Player name")
                detail_columns = st.columns(2)
                rating = detail_columns[0].number_input(
                    "Rating", min_value=0, max_value=4000, value=1200, step=1
                )
                unrated = detail_columns[1].checkbox("Unrated")
                us_chess_id = st.text_input("US Chess ID", help="Optional")
                register_submitted = st.form_submit_button(
                    "Add player", type="primary"
                )
            if register_submitted:
                try:
                    created_player = service.register_player(
                        selected_id,
                        PlayerInput(
                            name=player_name,
                            rating=None if unrated else int(rating),
                            us_chess_id=us_chess_id or None,
                            is_unrated=unrated,
                        ),
                    )
                    announce("success", f"Added {created_player.name}.")
                    st.rerun()
                except (ValidationError, TournamentError) as error:
                    st.error(str(error))

        with import_column, st.container(border=True):
            st.subheader("Import a roster")
            st.write(
                "Upload a UTF-8 CSV with `name`, `rating`, `us_chess_id`, and "
                "`unrated` columns."
            )
            uploaded_csv = st.file_uploader(
                "Player CSV",
                type=["csv"],
                label_visibility="collapsed",
            )
            import_actions = st.columns(2)
            import_actions[0].download_button(
                "Download template",
                data=(
                    "name,rating,us_chess_id,unrated\n"
                    "Ada Player,1850,12345678,no\n"
                    "New Player,,,yes\n"
                ),
                file_name="players-template.csv",
                mime="text/csv",
                width="stretch",
            )
            import_submitted = import_actions[1].button(
                "Import CSV",
                type="primary",
                disabled=uploaded_csv is None,
                width="stretch",
            )
            if import_submitted:
                try:
                    imported = service.import_players_csv(
                        selected_id, uploaded_csv.getvalue()
                    )
                    announce("success", f"Imported {len(imported)} players.")
                    st.rerun()
                except (ValidationError, TournamentError) as error:
                    st.error(str(error))

    st.subheader(f"Roster · {len(active_players)} active")
    roster_caption, roster_filter = st.columns([4, 1])
    roster_caption.caption(
        "Edit cells directly, then save once. Clear Active to withdraw a player; "
        "enable Show withdrawn and restore Active to reactivate them. History is preserved."
    )
    show_inactive = roster_filter.checkbox(
        "Show withdrawn",
        value=False,
        key=f"show_withdrawn_{selected_id}",
    )
    if all_players:
        visible_players = (
            all_players if show_inactive else [player for player in all_players if player.active]
        )
        if not visible_players:
            st.info(
                "No active players are visible. Enable Show withdrawn to reactivate a player."
            )
        else:
            edited_roster = st.data_editor(
                roster_frame(visible_players),
                hide_index=True,
                width="stretch",
                disabled=tournament_locked,
                key=f"roster_editor_{selected_id}_{int(show_inactive)}",
                column_config={
                    "Player": st.column_config.TextColumn(
                        "Player", required=True, width="large"
                    ),
                    "Rating": st.column_config.NumberColumn(
                        "Rating", min_value=0, max_value=4000, step=1, format="%d"
                    ),
                    "US Chess ID": st.column_config.TextColumn(
                        "US Chess ID", width="medium"
                    ),
                    "Unrated": st.column_config.CheckboxColumn("Unrated"),
                    "Active": st.column_config.CheckboxColumn(
                        "Active",
                        help="Clear to withdraw; select again to reactivate.",
                    ),
                },
            )
            if st.button(
                "Save roster changes",
                type="primary",
                disabled=tournament_locked,
            ):
                try:
                    service.update_players(
                        selected_id, player_updates_from_editor(edited_roster)
                    )
                    announce("success", "Roster changes saved.")
                    st.rerun()
                except (ValidationError, TournamentError) as error:
                    st.error(str(error))

    else:
        st.info("No players registered. Add a player or import a roster above.")

with pairings_tab:
    heading_column, round_column = st.columns([4, 1])
    heading_column.header("Pairings")
    selected_round = round_column.selectbox(
        "Round",
        options=list(range(1, tournament.number_of_rounds + 1)),
        index=max(
            0,
            min(
                tournament.current_round or 1,
                tournament.number_of_rounds,
            )
            - 1,
        ),
        format_func=lambda value: f"Round {value}",
        key=f"pairings_round_{selected_id}",
    )
    round_record = round_by_number.get(selected_round)
    round_exists = round_record is not None
    round_pairings = list(service.pairings(selected_id, selected_round))
    round_byes = [bye for bye in all_byes if bye.round_number == selected_round]

    if not round_exists:
        st.info(f"Round {selected_round} has not been paired.")
        if selected_round == 1:
            st.write(
                "Round 1 uses the active roster and excludes players with a "
                "requested bye for this round."
            )
            if st.button(
                "Generate round 1",
                type="primary",
                disabled=not active_players or tournament_locked,
            ):
                try:
                    service.generate_first_round(selected_id)
                    announce("success", "Round 1 pairings generated.")
                    st.rerun()
                except (ValidationError, TournamentError) as error:
                    st.error(str(error))
        else:
            st.write(
                "Previewing is read-only. Review every proposed game and diagnostic; "
                "a separate confirmation is required to save the round."
            )
            preview_key = f"swiss_preview_{selected_id}_{selected_round}"
            if st.button(
                f"Preview round {selected_round} Swiss pairings",
                type="primary",
                disabled=(
                    selected_round != tournament.current_round + 1
                    or tournament_locked
                ),
                key=f"preview_swiss_{selected_round}",
            ):
                try:
                    st.session_state[preview_key] = service.propose_later_round(
                        selected_id, selected_round
                    )
                except (ValidationError, TournamentError) as error:
                    st.session_state.pop(preview_key, None)
                    st.error(str(error))
            if (
                selected_round != tournament.current_round + 1
                and not tournament_locked
            ):
                st.caption(
                    f"Round {tournament.current_round + 1} must be completed next; "
                    f"Round {selected_round} cannot be generated yet."
                )

            preview = st.session_state.get(preview_key)
            if preview is not None:
                st.subheader("Proposed pairings")
                st.info(
                    "Pairing algorithm: Score-First Swiss — a complete-field "
                    "optimizer, not a claim of full US Chess compliance. "
                    f"Maximum score difference: {preview.maximum_score_difference:.1f}; "
                    f"total score difference: {preview.total_score_difference:.1f}."
                )
                st.dataframe(
                    [
                        {
                            "Board": game.board_number,
                            "White": player_by_id[game.white_player_id].name,
                            "W Rtg": rating_label(
                                player_by_id[game.white_player_id]
                            ),
                            "W Score": f"{game.white_score:.1f}",
                            "Black": player_by_id[game.black_player_id].name,
                            "B Rtg": rating_label(
                                player_by_id[game.black_player_id]
                            ),
                            "B Score": f"{game.black_score:.1f}",
                            "Score Δ": f"{game.score_difference:.1f}",
                        }
                        for game in preview.games
                    ],
                    hide_index=True,
                    width="stretch",
                    height=min(42 + 36 * len(preview.games), 430),
                    column_config={
                        "Board": st.column_config.NumberColumn(
                            "Board", format="%d", width="small"
                        ),
                        "White": st.column_config.TextColumn(width="medium"),
                        "W Rtg": st.column_config.TextColumn(width="small"),
                        "W Score": st.column_config.TextColumn(width="small"),
                        "Black": st.column_config.TextColumn(width="medium"),
                        "B Rtg": st.column_config.TextColumn(width="small"),
                        "B Score": st.column_config.TextColumn(width="small"),
                        "Score Δ": st.column_config.TextColumn(width="small"),
                    },
                )
                unusual_games = [
                    game for game in preview.games if game.is_floater_pairing
                ]
                if unusual_games:
                    with st.expander("Why these players crossed score groups"):
                        for game in unusual_games:
                            st.write(
                                f"**Board {game.board_number}:** {game.explanation}"
                            )
                if preview.full_point_bye_player_id is not None:
                    bye_player = player_by_id[preview.full_point_bye_player_id]
                    st.info(
                        f"Proposed automatic full-point bye: {bye_player.name} "
                        f"({rating_label(bye_player)})"
                    )
                for diagnostic in preview.diagnostics:
                    if diagnostic.code == "score_group_floater":
                        continue
                    if diagnostic.level == "warning":
                        display = st.warning
                    elif diagnostic.code == "large_score_difference":
                        display = st.info
                    else:
                        display = st.caption
                    display(diagnostic.message)
                if preview.requires_director_review:
                    st.warning(
                        "This proposal contains an exception that requires director review."
                    )
                confirm_pairings = st.checkbox(
                    "I reviewed these pairings, the bye assignment, and all diagnostics",
                    key=f"confirm_swiss_{selected_round}",
                )
                if st.button(
                    f"Confirm and create round {selected_round}",
                    type="primary",
                    disabled=not confirm_pairings or tournament_locked,
                    key=f"commit_swiss_{selected_round}",
                ):
                    try:
                        service.generate_later_round(
                            selected_id,
                            selected_round,
                            confirmed=True,
                            expected_plan=preview,
                        )
                        st.session_state.pop(preview_key, None)
                        announce(
                            "success",
                            f"Round {selected_round} Swiss pairings created.",
                        )
                        st.rerun()
                    except (ValidationError, TournamentError) as error:
                        st.session_state.pop(preview_key, None)
                        st.error(str(error))
    else:
        round_pending = sum(pairing.result == "pending" for pairing in round_pairings)
        round_audit = service.audit_log(
            selected_id, round_number=selected_round
        )
        generation_metadata = swiss_generation_metadata(round_audit)
        st.caption(f"Status: {ROUND_STATUS_LABELS[round_record.status]}")
        if generation_metadata is not None:
            generated_policy = generation_metadata.get(
                "pairing_policy", "score_first"
            )
            st.caption(
                "Generated with: "
                + PAIRING_POLICY_LABELS.get(
                    generated_policy, str(generated_policy)
                )
            )
        elif selected_round >= 2:
            st.caption(
                "This round predates stored pairing-explanation metadata. Its "
                "score context is recalculated from the current corrected history; "
                "the original pairing rationale is unavailable."
            )

        if round_record.pairings_stale:
            st.warning(
                round_record.stale_reason
                or "An earlier correction may have changed the standings used for these pairings."
            )
            with st.expander("Review pairings", expanded=True):
                st.write(
                    "These games have not started. You may explicitly keep them, or "
                    "replace them through the safe pairing-replacement workflow."
                )
                keep_reason = st.text_input(
                    "Reason for keeping the existing pairings",
                    key=f"keep_reason_{selected_round}",
                )
                confirm_keep = st.checkbox(
                    "I reviewed the effect of the earlier correction",
                    key=f"confirm_keep_{selected_round}",
                )
                if st.button(
                    "Keep existing pairings",
                    type="primary",
                    disabled=not confirm_keep or not keep_reason.strip(),
                ):
                    try:
                        service.keep_existing_pairings(
                            selected_id, selected_round, reason=keep_reason
                        )
                        announce("success", "Existing pairings kept after review.")
                        st.rerun()
                    except (ValidationError, TournamentError) as error:
                        st.error(str(error))
                st.caption(
                    "To replace these pairings, use the Score-First regeneration "
                    "panel below. No replacement occurs without a fresh preview and confirmation."
                )
        elif round_record.status == "paired":
            st.info(
                f"Round {selected_round} is paired and has not started. Review the "
                "pairings before starting play."
            )
            if st.button(
                "Start round", type="primary", disabled=tournament_locked
            ):
                try:
                    service.start_round(selected_id, selected_round)
                    announce("success", f"Round {selected_round} marked in progress.")
                    st.rerun()
                except (ValidationError, TournamentError) as error:
                    st.error(str(error))
        elif round_record.status == "completed":
            st.success(f"All round {selected_round} results are recorded.")
            if tournament_locked:
                st.caption(
                    "This round is finalized. Reopen the tournament from Overview "
                    "before reopening an individual round."
                )
            else:
                with st.expander("Edit results · reopen round"):
                    st.warning(
                        "Corrected scores recalculate immediately. Unstarted later pairings "
                        "will be flagged; games already underway or completed are preserved."
                    )
                    reopen_reason = st.text_input(
                        "Reason for reopening",
                        key=f"reopen_reason_{selected_round}",
                    )
                    confirm_reopen = st.checkbox(
                        "I understand this correction may affect later standings",
                        key=f"confirm_reopen_{selected_round}",
                    )
                    if st.button(
                        "Reopen round",
                        type="primary",
                        disabled=not confirm_reopen or not reopen_reason.strip(),
                        key=f"reopen_{selected_round}",
                    ):
                        try:
                            service.reopen_round(
                                selected_id, selected_round, reason=reopen_reason
                            )
                            announce(
                                "success",
                                f"Round {selected_round} reopened. Edit and save the corrected result.",
                            )
                            st.rerun()
                        except (ValidationError, TournamentError) as error:
                            st.error(str(error))
        elif round_pending:
            st.warning(
                f"Round {selected_round} has {round_pending} pending "
                f"result{'s' if round_pending != 1 else ''}."
            )

        if selected_round > 1 and round_record.status == "paired":
            with st.expander("Regenerate this unstarted round"):
                st.warning(
                    "This replaces only pending pairings and any pairing-allocated "
                    "full-point bye. It cannot be used after the round starts or a "
                    "result is recorded. Review and confirm the replacement explicitly."
                )
                regeneration_key = (
                    f"swiss_regeneration_{selected_id}_{selected_round}"
                )
                if st.button(
                    "Preview Score-First regeneration",
                    key=f"preview_regeneration_{selected_round}",
                ):
                    try:
                        st.session_state[regeneration_key] = (
                            service.propose_round_regeneration(
                                selected_id, selected_round
                            )
                        )
                    except (ValidationError, TournamentError) as error:
                        st.session_state.pop(regeneration_key, None)
                        st.error(str(error))

                regeneration = st.session_state.get(regeneration_key)
                if regeneration is not None:
                    st.info(
                        "Score-First Swiss preview · maximum score difference "
                        f"{regeneration.maximum_score_difference:.1f} · total "
                        f"score difference {regeneration.total_score_difference:.1f}"
                    )
                    st.dataframe(
                        [
                            {
                                "Board": game.board_number,
                                "White": player_by_id[game.white_player_id].name,
                                "W Score": f"{game.white_score:.1f}",
                                "Black": player_by_id[game.black_player_id].name,
                                "B Score": f"{game.black_score:.1f}",
                                "Score Δ": f"{game.score_difference:.1f}",
                            }
                            for game in regeneration.games
                        ],
                        hide_index=True,
                        width="stretch",
                        column_config={
                            "Board": st.column_config.NumberColumn(
                                "Board", format="%d", width="small"
                            ),
                            "White": st.column_config.TextColumn(width="medium"),
                            "W Score": st.column_config.TextColumn(width="small"),
                            "Black": st.column_config.TextColumn(width="medium"),
                            "B Score": st.column_config.TextColumn(width="small"),
                            "Score Δ": st.column_config.TextColumn(width="small"),
                        },
                    )
                    regeneration_reason = st.text_input(
                        "Reason for regeneration",
                        key=f"regeneration_reason_{selected_round}",
                    )
                    confirm_regeneration = st.checkbox(
                        "I reviewed and confirm replacement of this unstarted round",
                        key=f"confirm_regeneration_{selected_round}",
                    )
                    if st.button(
                        "Confirm and replace pairings",
                        type="primary",
                        disabled=(
                            not confirm_regeneration
                            or not regeneration_reason.strip()
                        ),
                        key=f"commit_regeneration_{selected_round}",
                    ):
                        try:
                            service.regenerate_later_round(
                                selected_id,
                                selected_round,
                                confirmed=True,
                                expected_plan=regeneration,
                                reason=regeneration_reason,
                            )
                            st.session_state.pop(regeneration_key, None)
                            announce(
                                "success",
                                f"Round {selected_round} regenerated with Score-First Swiss.",
                            )
                            st.rerun()
                        except (ValidationError, TournamentError) as error:
                            st.session_state.pop(regeneration_key, None)
                            st.error(str(error))

        if round_pairings:
            prior_scores = {
                standing.player_id: standing.points
                for standing in service.standings(
                    selected_id, through_round=selected_round - 1
                )
            }
            generated_games = {
                int(item["board_number"]): item
                for item in (
                    generation_metadata.get("games", [])
                    if generation_metadata is not None
                    else []
                )
                if isinstance(item, dict) and "board_number" in item
            }
            pairing_scores: dict[int, tuple[float, float]] = {}
            unusual_context = []
            large_gap_boards = []
            for pairing in round_pairings:
                stored_context = generated_games.get(pairing.board_number, {})
                white_score = float(
                    stored_context.get(
                        "white_score", prior_scores[pairing.white_player_id]
                    )
                )
                black_score = float(
                    stored_context.get(
                        "black_score", prior_scores[pairing.black_player_id]
                    )
                )
                score_difference = float(
                    stored_context.get(
                        "score_difference", abs(white_score - black_score)
                    )
                )
                pairing_scores[pairing.board_number] = (
                    white_score,
                    black_score,
                )
                explanation = stored_context.get("explanation")
                if explanation and score_difference:
                    unusual_context.append(
                        (pairing.board_number, str(explanation))
                    )
                if score_difference > 0.5:
                    large_gap_boards.append(
                        f"Board {pairing.board_number} ({score_difference:.1f})"
                    )

            if large_gap_boards:
                st.info(
                    "Score-gap review: "
                    + ", ".join(large_gap_boards)
                    + ". This is informational, not an automatic finding that a pairing is illegal."
                )
            if unusual_context:
                with st.expander("Pairing explanations"):
                    for board_number, explanation in unusual_context:
                        st.write(f"**Board {board_number}:** {explanation}")

            result_frame = pd.DataFrame.from_records(
                [
                    {
                        "Board": pairing.board_number,
                        "White": str(player_by_id[pairing.white_player_id].name),
                        "White Rating": rating_label(
                            player_by_id[pairing.white_player_id]
                        ),
                        "White Score": f"{pairing_scores[pairing.board_number][0]:.1f}",
                        "Result": RESULT_LABELS[result_value(pairing)],
                        "Black": str(player_by_id[pairing.black_player_id].name),
                        "Black Rating": rating_label(
                            player_by_id[pairing.black_player_id]
                        ),
                        "Black Score": f"{pairing_scores[pairing.board_number][1]:.1f}",
                    }
                    for pairing in round_pairings
                ],
                columns=[
                    "Board",
                    "White",
                    "White Rating",
                    "White Score",
                    "Result",
                    "Black",
                    "Black Rating",
                    "Black Score",
                ],
            )
            results_editable = (
                round_record.status in {"paired", "in_progress", "reopened"}
                and not round_record.pairings_stale
                and not tournament_locked
            )
            with st.form(f"round_{selected_round}_results", border=False):
                edited_results = st.data_editor(
                    result_frame,
                    hide_index=True,
                    width="stretch",
                    height=min(40 + 33 * len(round_pairings), 400),
                    row_height=32,
                    column_order=[
                        "Board",
                        "White",
                        "White Rating",
                        "White Score",
                        "Result",
                        "Black",
                        "Black Rating",
                        "Black Score",
                    ],
                    disabled=(
                        [
                            "Board",
                            "White",
                            "White Rating",
                            "White Score",
                            "Black",
                            "Black Rating",
                            "Black Score",
                        ]
                        if results_editable
                        else True
                    ),
                    column_config={
                        "Board": st.column_config.NumberColumn(
                            "#", format="%d", width="small"
                        ),
                        "White": st.column_config.TextColumn(
                            "White", width="medium"
                        ),
                        "White Rating": st.column_config.TextColumn(
                            "Rtg", width="small"
                        ),
                        "White Score": st.column_config.TextColumn(
                            "Score",
                            width="small",
                            help="Player's score entering this round.",
                        ),
                        "Black": st.column_config.TextColumn(
                            "Black", width="medium"
                        ),
                        "Black Rating": st.column_config.TextColumn(
                            "Rtg", width="small"
                        ),
                        "Black Score": st.column_config.TextColumn(
                            "Score",
                            width="small",
                            help="Player's score entering this round.",
                        ),
                        "Result": st.column_config.SelectboxColumn(
                            "Result",
                            options=list(RESULT_VALUES),
                            required=True,
                            width="small",
                        ),
                    },
                )
                correction_reason = ""
                if round_record.status == "reopened":
                    correction_reason = st.text_input(
                        "Correction reason",
                        placeholder="Example: signed result slip showed 0-1",
                    )
                results_submitted = st.form_submit_button(
                    "Save corrected results"
                    if round_record.status == "reopened"
                    else "Save results",
                    type="primary",
                    disabled=not results_editable,
                )
            if results_submitted:
                try:
                    impact = service.save_results(
                        selected_id,
                        {
                            pairing.id: RESULT_VALUES[str(result)]
                            for pairing, result in zip(
                                round_pairings,
                                edited_results["Result"].tolist(),
                                strict=True,
                            )
                        },
                        reason=correction_reason or None,
                    )
                    announce(
                        "success",
                        correction_notice(
                            "Results saved and standings recalculated.", impact
                        ),
                    )
                    st.rerun()
                except (KeyError, ValidationError, TournamentError) as error:
                    st.error(str(error))

            corrected_pairings = [
                pairing
                for pairing in round_pairings
                if pairing.original_result is not None
                and (
                    pairing.original_result != pairing.result
                    or pairing.original_result_type != pairing.result_type
                    or (
                        pairing.original_played_before_forfeit or False
                    ) != pairing.played_before_forfeit
                )
            ]
            if corrected_pairings:
                with st.expander("Original recorded results"):
                    st.dataframe(
                        [
                            {
                                "Board": pairing.board_number,
                                "Original": RESULT_LABELS[
                                    stored_result_value(
                                        pairing.original_result,
                                        pairing.original_result_type or "played",
                                        pairing.original_played_before_forfeit
                                        or False,
                                    )
                                ],
                                "Current": RESULT_LABELS[result_value(pairing)],
                            }
                            for pairing in corrected_pairings
                        ],
                        hide_index=True,
                        width=520,
                    )

        if round_byes:
            st.subheader("Round byes")
            st.dataframe(
                [
                    {
                        "Player": player_by_id[bye.player_id].name,
                        "Type": (
                            "Automatic full-point bye"
                            if bye.kind == "automatic_full"
                            else "Requested bye"
                        ),
                        "Points": bye.points,
                    }
                    for bye in round_byes
                ],
                hide_index=True,
                width="stretch",
                column_config={
                    "Points": st.column_config.NumberColumn(
                        "Points", format="%.1f"
                    )
                },
            )

        if round_record.status == "reopened":
            with st.expander("Finish round correction"):
                st.write(
                    "Use this after correcting a bye or when no game result needed to change."
                )
                if round_pending:
                    st.warning(
                        f"Record the remaining {round_pending} game result(s) before finishing."
                    )
                completion_note = st.text_input(
                    "Completion note", key=f"completion_note_{selected_round}"
                )
                if st.button(
                    "Mark correction complete",
                    type="primary",
                    disabled=bool(round_pending) or not completion_note.strip(),
                    key=f"complete_correction_{selected_round}",
                ):
                    try:
                        service.complete_reopened_round(
                            selected_id,
                            selected_round,
                            reason=completion_note,
                        )
                        announce("success", "Round correction completed.")
                        st.rerun()
                    except (ValidationError, TournamentError) as error:
                        st.error(str(error))

        if round_audit:
            with st.expander("Round history and audit"):
                st.dataframe(
                    [
                        {
                            "When": item.created_at,
                            "Action": item.action.replace("_", " ").title(),
                            "Previous": item.old_value or "—",
                            "Updated": item.new_value or "—",
                            "Reason": item.reason or "—",
                        }
                        for item in round_audit
                    ],
                    hide_index=True,
                    width="stretch",
                    column_config={
                        "Previous": st.column_config.TextColumn(width="medium"),
                        "Updated": st.column_config.TextColumn(width="medium"),
                        "Reason": st.column_config.TextColumn(width="large"),
                    },
                )
                undoable = next(
                    (
                        item
                        for item in round_audit
                        if item.action == "result_corrected" and item.undone_at is None
                    ),
                    None,
                )
                if undoable is not None:
                    undo_reason = st.text_input(
                        "Reason for undo",
                        key=f"undo_reason_{undoable.id}",
                    )
                    confirm_undo = st.checkbox(
                        "Undo the most recent eligible result correction",
                        key=f"confirm_undo_{undoable.id}",
                        disabled=tournament_locked,
                    )
                    if st.button(
                        "Undo correction",
                        disabled=(
                            not confirm_undo
                            or not undo_reason.strip()
                            or tournament_locked
                        ),
                        key=f"undo_{undoable.id}",
                    ):
                        try:
                            impact = service.undo_result_correction(
                                selected_id, undoable.id, reason=undo_reason
                            )
                            announce(
                                "success",
                                correction_notice("Correction undone.", impact),
                            )
                            st.rerun()
                        except (ValidationError, TournamentError) as error:
                            st.error(str(error))

with standings_tab:
    standings_heading, standings_round_column = st.columns([4, 1])
    standings_heading.header(
        "Final Standings" if tournament_locked else "Standings"
    )
    if tournament_locked:
        standings_heading.caption(
            "Finalized tournament view · fixed pairing numbers and round-by-round results"
        )
    standings_round = standings_round_column.selectbox(
        "Through",
        options=list(range(0, tournament.current_round + 1)),
        index=tournament.current_round,
        format_func=lambda value: "Registration" if value == 0 else f"Round {value}",
    )
    st.caption(
        "Round cells show W/L/D plus the opponent's current rank in this standings "
        "view; H half-point bye, B full-point bye, U zero-point/unpaired, and X/F/Z "
        "unplayed forfeit results. Rank uses the displayed score/rating order; no "
        "formal tiebreak is claimed."
    )
    standings = service.standings(selected_id, through_round=standings_round)
    if standings:
        pairing_numbers = service.pairing_numbers(selected_id)
        history = {
            (entry.player_id, entry.round_number): entry.code
            for entry in service.round_result_entries(
                selected_id, through_round=standings_round
            )
        }
        standing_frame = pd.DataFrame(
            [
                {
                    "Rank": rank,
                    "No.": pairing_numbers.get(
                        standing.player_id, standing.player_id
                    ),
                    "Player": standing.name,
                    "Rating": standing.rating_label,
                    "Status": "Active" if standing.active else "Withdrawn",
                    **{
                        f"Rd {round_number}": history.get(
                            (standing.player_id, round_number), "—"
                        )
                        for round_number in range(1, standings_round + 1)
                    },
                    "Score": standing.points,
                    "GP": standing.games_played,
                }
                for rank, standing in enumerate(standings, start=1)
            ]
        )
        st.dataframe(
            standing_frame,
            hide_index=True,
            width="stretch",
            column_config={
                "Rank": st.column_config.NumberColumn("Rank", format="%d"),
                "No.": st.column_config.NumberColumn("No.", format="%d"),
                "Player": st.column_config.TextColumn("Player", width="medium"),
                "Status": st.column_config.TextColumn("Status", width="small"),
                "Score": st.column_config.NumberColumn("Score", format="%.1f"),
                "GP": st.column_config.NumberColumn("GP", format="%d"),
                **{
                    f"Rd {round_number}": st.column_config.TextColumn(
                        f"Rd {round_number}", width="small"
                    )
                    for round_number in range(1, standings_round + 1)
                },
            },
        )
    else:
        st.info("Standings will appear after players are registered.")

    st.subheader("Color History & Verification")
    st.caption(
        "Actual totals count only games recorded as played. W*/B* are projected "
        "assignments, F(W)/F(B) are unplayed forfeits, and H/U/FB are half-point, "
        "zero-point, and full-point byes. These diagnostics support director review; "
        "they are not automatic rule-violation findings."
    )
    color_histories = service.color_histories(
        selected_id, through_round=standings_round
    )
    if color_histories:
        has_projection = any(
            any(entry.kind == "pending" for entry in history.entries)
            for history in color_histories
        )
        color_rows = []
        for history in color_histories:
            due_label = (
                "W"
                if history.due_color == "white"
                else "B"
                if history.due_color == "black"
                else "Either"
            )
            streak_label = (
                f"{history.consecutive_color[0].upper()} × {history.consecutive_count}"
                if history.consecutive_color is not None
                else "—"
            )
            row = {
                "No.": history.pairing_number,
                "Player": history.player_name,
                "W": history.white_games,
                "B": history.black_games,
                "W-B": history.color_difference,
                "History": history.history_label,
                "Due": due_label,
                "Streak": streak_label,
                **{
                    f"Rd {entry.round_number}": entry.marker
                    for entry in history.entries
                },
            }
            if has_projection:
                row["Projected W"] = history.projected_white_games
                row["Projected B"] = history.projected_black_games
            color_rows.append(row)
        st.dataframe(
            pd.DataFrame(color_rows),
            hide_index=True,
            width="stretch",
            column_config={
                "No.": st.column_config.NumberColumn("No.", format="%d", width="small"),
                "Player": st.column_config.TextColumn("Player", width="medium"),
                "W": st.column_config.NumberColumn("W", format="%d", width="small"),
                "B": st.column_config.NumberColumn("B", format="%d", width="small"),
                "W-B": st.column_config.NumberColumn("W-B", format="%d", width="small"),
                "History": st.column_config.TextColumn("History", width="medium"),
                "Due": st.column_config.TextColumn("Due", width="small"),
                "Streak": st.column_config.TextColumn("Streak", width="small"),
                **{
                    f"Rd {round_number}": st.column_config.TextColumn(
                        f"Rd {round_number}", width="small"
                    )
                    for round_number in range(1, standings_round + 1)
                },
            },
        )

        warning_rows = [
            {
                "No.": history.pairing_number,
                "Player": history.player_name,
                "Round": diagnostic.round_number or "—",
                "Verification warning": diagnostic.message,
            }
            for history in color_histories
            for diagnostic in history.diagnostics
        ]
        if warning_rows:
            st.warning(
                f"Color verification found {len(warning_rows)} item(s) for director review."
            )
            st.dataframe(
                warning_rows,
                hide_index=True,
                width="stretch",
                column_config={
                    "No.": st.column_config.NumberColumn(width="small"),
                    "Player": st.column_config.TextColumn(width="medium"),
                    "Round": st.column_config.TextColumn(width="small"),
                    "Verification warning": st.column_config.TextColumn(width="large"),
                },
            )
        else:
            st.success("No color-balance verification warnings in this view.")

        st.markdown("#### Player color breakdown")
        selected_color_player_id = st.selectbox(
            "Player",
            options=[history.player_id for history in color_histories],
            format_func=lambda player_id: next(
                f"#{history.pairing_number} · {history.player_name}"
                for history in color_histories
                if history.player_id == player_id
            ),
            key="color_history_player",
        )
        selected_color_history = next(
            history
            for history in color_histories
            if history.player_id == selected_color_player_id
        )
        metric_columns = st.columns(5)
        metric_columns[0].metric("Actual White", selected_color_history.white_games)
        metric_columns[1].metric("Actual Black", selected_color_history.black_games)
        metric_columns[2].metric(
            "Difference", selected_color_history.color_difference
        )
        metric_columns[3].metric(
            "Due next",
            (
                selected_color_history.due_color.title()
                if selected_color_history.due_color
                else "Either"
            ),
        )
        metric_columns[4].metric(
            "Current streak",
            (
                f"{selected_color_history.consecutive_color.title()} × "
                f"{selected_color_history.consecutive_count}"
                if selected_color_history.consecutive_color
                else "None"
            ),
        )
        if any(
            entry.kind == "pending" for entry in selected_color_history.entries
        ):
            st.info(
                "Projected totals if pending assignments are played: "
                f"{selected_color_history.projected_white_games} White, "
                f"{selected_color_history.projected_black_games} Black."
            )
        st.dataframe(
            [
                {
                    "Round": entry.round_number,
                    "Mark": entry.marker,
                    "Assignment": (
                        entry.assigned_color.title()
                        if entry.assigned_color
                        else "—"
                    ),
                    "Opponent": (
                        f"#{entry.opponent_pairing_number} · {entry.opponent_name}"
                        if entry.opponent_name
                        else "—"
                    ),
                    "Result / status": entry.result_label,
                    "Counts for color": "Yes" if entry.counts_for_color else "No",
                }
                for entry in selected_color_history.entries
            ],
            hide_index=True,
            width="stretch",
            column_config={
                "Round": st.column_config.NumberColumn(format="%d", width="small"),
                "Mark": st.column_config.TextColumn(width="small"),
                "Assignment": st.column_config.TextColumn(width="small"),
                "Opponent": st.column_config.TextColumn(width="medium"),
                "Result / status": st.column_config.TextColumn(width="medium"),
                "Counts for color": st.column_config.TextColumn(width="small"),
            },
        )
    else:
        st.info("Color history will appear after players are registered.")

with byes_tab:
    st.header("Byes")
    st.caption(
        "Requested zero- and half-point byes remain separate from pairing-allocated "
        "full-point byes. Byes add score but never count as played games."
    )

    with st.expander("Half-point bye policy"):
        deadline_value = (
            datetime.fromisoformat(tournament.bye_request_deadline).astimezone(
                LOCAL_TIMEZONE
            )
            if tournament.bye_request_deadline
            else datetime.now(LOCAL_TIMEZONE) + timedelta(days=1)
        )
        with st.form("bye_policy", border=False):
            policy_columns = st.columns([1, 2, 2])
            policy_limit = policy_columns[0].number_input(
                "Maximum per player",
                min_value=0,
                max_value=tournament.number_of_rounds,
                value=tournament.half_point_bye_limit,
                step=1,
                disabled=tournament_locked,
            )
            round_options = list(range(1, tournament.number_of_rounds + 1))
            policy_rounds = policy_columns[1].multiselect(
                "Rounds allowing half-point byes",
                options=round_options,
                default=list(tournament.half_point_bye_rounds),
                disabled=tournament_locked,
            )
            policy_irrevocable = policy_columns[2].multiselect(
                "Irrevocable rounds",
                options=round_options,
                default=list(tournament.irrevocable_bye_rounds),
                disabled=tournament_locked,
                help="Requests in these rounds cannot be edited or canceled normally.",
            )
            use_deadline = st.checkbox(
                "Use one event-wide request deadline",
                value=tournament.bye_request_deadline is not None,
                disabled=tournament_locked,
            )
            deadline_columns = st.columns(2)
            policy_deadline_date = deadline_columns[0].date_input(
                "Deadline date",
                value=deadline_value.date(),
                disabled=not use_deadline or tournament_locked,
            )
            policy_deadline_time = deadline_columns[1].time_input(
                "Deadline time",
                value=deadline_value.time().replace(second=0, microsecond=0),
                disabled=not use_deadline or tournament_locked,
            )
            policy_submitted = st.form_submit_button(
                "Save bye policy", type="primary", disabled=tournament_locked
            )
        if policy_submitted:
            try:
                policy_deadline = None
                if use_deadline:
                    policy_deadline = datetime.combine(
                        policy_deadline_date,
                        policy_deadline_time,
                        tzinfo=LOCAL_TIMEZONE,
                    ).isoformat()
                service.update_bye_policy(
                    selected_id,
                    half_point_bye_limit=int(policy_limit),
                    half_point_bye_rounds=policy_rounds,
                    bye_request_deadline=policy_deadline,
                    irrevocable_bye_rounds=policy_irrevocable,
                )
                announce("success", "Half-point bye policy saved.")
                st.rerun()
            except (ValidationError, TournamentError) as error:
                st.error(str(error))

    st.subheader("Register a requested bye")
    available_bye_rounds = [
        round_number
        for round_number in range(1, tournament.number_of_rounds + 1)
        if not service.round_exists(selected_id, round_number)
    ]
    if active_players and available_bye_rounds:
        with st.form("assign_bye"):
            bye_columns = st.columns([2.5, 1, 2])
            bye_player_id = bye_columns[0].selectbox(
                "Player",
                options=[player.id for player in active_players],
                format_func=lambda player_id: player_by_id[player_id].name,
            )
            bye_round = bye_columns[1].selectbox(
                "Round", options=available_bye_rounds
            )
            bye_label = bye_columns[2].selectbox(
                "Bye type", options=list(BYE_LABELS)
            )
            bye_submitted = st.form_submit_button(
                "Assign bye", type="primary", disabled=tournament_locked
            )
        if bye_submitted:
            try:
                service.save_manual_bye(
                    selected_id,
                    bye_player_id,
                    int(bye_round),
                    BYE_LABELS[bye_label],
                )
                announce("success", "Bye assigned.")
                st.rerun()
            except (ValidationError, TournamentError) as error:
                st.error(str(error))
    elif not active_players:
        st.info("Add an active player before assigning a bye.")
    else:
        st.info("All configured rounds have already been paired.")

    st.subheader("Assigned byes")
    if all_byes:
        bye_frame = pd.DataFrame(
            [
                {
                    "Round": bye.round_number,
                    "Player": player_by_id[bye.player_id].name,
                    "Type": (
                        "Automatic full-point"
                        if bye.kind == "automatic_full"
                        else "Requested half-point"
                        if bye.points == 0.5
                        else "Requested zero-point"
                    ),
                    "Points": bye.points,
                    "Status": (
                        ROUND_STATUS_LABELS[round_by_number[bye.round_number].status]
                        if bye.round_number in round_by_number
                        else "Scheduled"
                    ),
                    "Policy": (
                        "Pairing allocated"
                        if bye.kind == "automatic_full"
                        else "Irrevocable"
                        if bye.irrevocable
                        else "Editable before pairing"
                    ),
                }
                for bye in all_byes
            ]
        ).sort_values(["Round", "Player"])
        st.dataframe(
            bye_frame,
            hide_index=True,
            width="stretch",
            column_config={
                "Round": st.column_config.NumberColumn("Round", format="%d"),
                "Points": st.column_config.NumberColumn("Points", format="%.1f"),
            },
        )

        requested_byes = [bye for bye in all_byes if bye.kind == "manual"]
        if requested_byes:
            bye_by_id = {bye.id: bye for bye in requested_byes}
            with st.expander("Edit or cancel a requested bye"):
                manage_bye_id = st.selectbox(
                    "Requested bye",
                    options=[bye.id for bye in requested_byes],
                    format_func=lambda bye_id: (
                        f"Round {bye_by_id[bye_id].round_number} · "
                        f"{player_by_id[bye_by_id[bye_id].player_id].name} · "
                        f"{bye_by_id[bye_id].points:g} points"
                    ),
                )
                managed_bye = bye_by_id[manage_bye_id]
                managed_round = round_by_number.get(managed_bye.round_number)
                normal_edit = managed_round is None
                correction_edit = managed_round is not None and managed_round.status in {
                    "paired",
                    "reopened",
                }
                can_edit = (
                    (normal_edit and not managed_bye.irrevocable) or correction_edit
                ) and not tournament_locked
                if managed_bye.irrevocable and normal_edit:
                    st.warning(
                        "This request is irrevocable under the saved tournament policy."
                    )
                elif managed_round is not None and managed_round.status == "completed":
                    st.info(
                        f"Reopen round {managed_bye.round_number} on Pairings before correcting this bye."
                    )
                elif managed_round is not None and managed_round.status == "in_progress":
                    st.warning(
                        "Assignments cannot be changed after games in the round have started."
                    )
                manage_label = st.selectbox(
                    "Updated bye type",
                    options=list(BYE_LABELS),
                    index=0 if managed_bye.points == 0.0 else 1,
                    disabled=not can_edit,
                )
                correction_reason = ""
                if correction_edit:
                    correction_reason = st.text_input(
                        "Correction reason",
                        key=f"bye_correction_reason_{managed_bye.id}",
                    )
                    st.warning(
                        "Canceling a bye after pairings were created can make that round's pairings outdated."
                    )
                updated_bye_points = BYE_LABELS[manage_label]
                bye_value_changed = updated_bye_points != managed_bye.points
                correction_reason_missing = (
                    correction_edit and not correction_reason.strip()
                )
                confirm_cancel = st.checkbox(
                    "Confirm cancellation",
                    key=f"confirm_cancel_bye_{managed_bye.id}",
                    disabled=not can_edit,
                )
                manage_actions = st.columns(2)
                if manage_actions[0].button(
                    "Update requested bye",
                    type="primary",
                    disabled=(
                        not can_edit
                        or not bye_value_changed
                        or correction_reason_missing
                    ),
                    width="stretch",
                ):
                    try:
                        if normal_edit:
                            service.save_manual_bye(
                                selected_id,
                                managed_bye.player_id,
                                managed_bye.round_number,
                                updated_bye_points,
                            )
                            message = "Requested bye updated."
                        else:
                            impact = service.correct_manual_bye(
                                selected_id,
                                managed_bye.id,
                                points=updated_bye_points,
                                reason=correction_reason,
                            )
                            message = correction_notice(
                                "Requested bye corrected and standings recalculated.",
                                impact,
                            )
                        announce("success", message)
                        st.rerun()
                    except (ValidationError, TournamentError) as error:
                        st.error(str(error))
                if manage_actions[1].button(
                    "Cancel requested bye",
                    disabled=(
                        not can_edit
                        or not confirm_cancel
                        or correction_reason_missing
                    ),
                    width="stretch",
                ):
                    try:
                        if normal_edit:
                            service.delete_manual_bye(selected_id, managed_bye.id)
                            message = "Requested bye canceled."
                        else:
                            impact = service.correct_manual_bye(
                                selected_id,
                                managed_bye.id,
                                points=None,
                                reason=correction_reason,
                            )
                            message = correction_notice(
                                "Requested bye canceled as a correction.", impact
                            )
                        announce("success", message)
                        st.rerun()
                    except (ValidationError, TournamentError) as error:
                        st.error(str(error))
    else:
        st.info("No byes have been assigned.")
