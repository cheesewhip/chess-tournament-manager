from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping

from .models import PlayerInput


class ValidationError(ValueError):
    pass


_US_CHESS_ID = re.compile(r"^[A-Za-z0-9-]{1,20}$")
_TRUE_VALUES = {"1", "true", "yes", "y", "unrated", "ur"}
_FALSE_VALUES = {"0", "false", "no", "n", "rated"}


def validate_tournament_settings(
    name: str, number_of_rounds: int, first_board_top_color: str
) -> tuple[str, int, str]:
    normalized_name = " ".join(str(name).split())
    if not normalized_name:
        raise ValidationError("Tournament name is required.")
    if len(normalized_name) > 120:
        raise ValidationError("Tournament name must be 120 characters or fewer.")
    if isinstance(number_of_rounds, bool) or not isinstance(number_of_rounds, int):
        raise ValidationError("Number of rounds must be a whole number.")
    if not 1 <= number_of_rounds <= 20:
        raise ValidationError("Number of rounds must be between 1 and 20.")
    if first_board_top_color not in ("white", "black"):
        raise ValidationError("First-board top-player color must be white or black.")
    return normalized_name, number_of_rounds, first_board_top_color


def validate_pairing_policy(pairing_policy: str) -> str:
    if pairing_policy not in (
        "score_first",
        "uscf_standard",
        "club_closer_scores",
    ):
        raise ValidationError("Choose a supported tournament pairing policy.")
    return "score_first"


def validate_player_input(player: PlayerInput) -> PlayerInput:
    name = " ".join(str(player.name).split())
    if not name:
        raise ValidationError("Player name is required.")
    if len(name) > 100:
        raise ValidationError("Player name must be 100 characters or fewer.")

    us_chess_id = (player.us_chess_id or "").strip() or None
    if us_chess_id and not _US_CHESS_ID.fullmatch(us_chess_id):
        raise ValidationError(
            "US Chess ID may contain only letters, numbers, and hyphens (20 characters maximum)."
        )

    if player.is_unrated:
        if player.rating is not None:
            raise ValidationError("An unrated player must not have a rating.")
        rating = None
    else:
        if isinstance(player.rating, bool) or not isinstance(player.rating, int):
            raise ValidationError("A rated player needs a whole-number rating.")
        if not 0 <= player.rating <= 4000:
            raise ValidationError("Rating must be between 0 and 4000.")
        rating = player.rating

    return PlayerInput(
        name=name,
        rating=rating,
        us_chess_id=us_chess_id,
        is_unrated=bool(player.is_unrated),
    )


def _normalized_row(row: Mapping[str | None, str | None]) -> dict[str, str]:
    aliases = {
        "name": "name",
        "player_name": "name",
        "rating": "rating",
        "us_chess_id": "us_chess_id",
        "uscf_id": "us_chess_id",
        "uschess_id": "us_chess_id",
        "unrated": "unrated",
        "is_unrated": "unrated",
    }
    normalized: dict[str, str] = {}
    for key, value in row.items():
        if key is None:
            continue
        canonical_key = aliases.get(key.strip().lower().replace(" ", "_"))
        if canonical_key:
            normalized[canonical_key] = (value or "").strip()
    return normalized


def _parse_unrated(value: str, *, row_number: int) -> bool | None:
    normalized = value.strip().lower()
    if not normalized:
        return None
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ValidationError(
        f"CSV row {row_number}: unrated must be yes/no, true/false, 1/0, or UR."
    )


def parse_players_csv(content: bytes | str) -> list[PlayerInput]:
    try:
        text = content.decode("utf-8-sig") if isinstance(content, bytes) else content
    except UnicodeDecodeError as error:
        raise ValidationError("CSV must use UTF-8 encoding.") from error

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationError("CSV needs a header row.")
    normalized_headers = {
        header.strip().lower().replace(" ", "_") for header in reader.fieldnames
    }
    if not normalized_headers.intersection({"name", "player_name"}):
        raise ValidationError("CSV needs a 'name' column.")

    players: list[PlayerInput] = []
    for row_number, raw_row in enumerate(reader, start=2):
        row = _normalized_row(raw_row)
        if not any(row.values()):
            continue
        rating_text = row.get("rating", "")
        unrated_value = _parse_unrated(row.get("unrated", ""), row_number=row_number)
        is_unrated = not rating_text if unrated_value is None else unrated_value

        if is_unrated:
            if rating_text:
                raise ValidationError(
                    f"CSV row {row_number}: an unrated player must have a blank rating."
                )
            rating = None
        else:
            if not rating_text:
                raise ValidationError(
                    f"CSV row {row_number}: a rated player needs a rating."
                )
            try:
                rating = int(rating_text)
            except ValueError as error:
                raise ValidationError(
                    f"CSV row {row_number}: rating must be a whole number."
                ) from error

        try:
            players.append(
                validate_player_input(
                    PlayerInput(
                        name=row.get("name", ""),
                        rating=rating,
                        us_chess_id=row.get("us_chess_id") or None,
                        is_unrated=is_unrated,
                    )
                )
            )
        except ValidationError as error:
            raise ValidationError(f"CSV row {row_number}: {error}") from error

    if not players:
        raise ValidationError("CSV contains no player rows.")
    return players

