# Tournament Desk

Tournament Desk is a local chess tournament manager built with Python,
Streamlit, and SQLite. It provides one workspace for registration, pairing,
results, standings, byes, corrections, and tournament completion. Tournament
records remain on the local computer unless the database file is deliberately
copied elsewhere.

> **Pairing scope:** later rounds use **Score-First Swiss**, an application
> variation that minimizes the largest score gap and then the total score gap
> across the complete round. It incorporates tested US Chess pairing structure
> and color preferences, but it is **not** presented as a fully US Chess-compliant
> pairing method.

## Features

- Manual registration and atomic CSV roster import
- Editable names, ratings, US Chess IDs, and active/withdrawn status
- Fixed pairing numbers established with Round 1
- Top-half/bottom-half Round 1 pairings
- Reviewed Score-First Swiss proposals for later rounds
- Compact result entry, including played and unplayed forfeits
- Requested zero- and half-point byes and pairing-allocated full-point byes
- Live standings with round-by-round result notation
- Derived color history, due-color calculations, projections, and diagnostics
- Previous-round corrections, undo history, and safe downstream-pairing review
- Persisted Setup, In Progress, and Completed tournament states
- Reopen, restart, and full-reset workflows with audited SQLite backups

Round Robin pairing is not currently implemented, so the interface does not
expose a Round Robin control.

## Quick start

Python 3.11 or newer is recommended.

```bash
cd chess-tournament-manager
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -m streamlit run app.py
```

Streamlit normally opens `http://localhost:8501`. The default database is
`data/tournaments.db` and is created automatically.

To use a different database:

```bash
CHESS_TOURNAMENT_DB="/absolute/path/to/events.db" python -m streamlit run app.py
```

## Application workflow

The interface is organized into five areas:

1. **Overview** — status, current round, player count, next action, completion,
   advanced settings, and the restart/reset danger zone.
2. **Players** — manual registration, CSV import, roster corrections,
   withdrawal, and reactivation. Clear **Active** to withdraw a player; enable
   **Show withdrawn** and restore **Active** to reactivate them.
3. **Pairings** — round history, read-only pairing previews, director-confirmed
   generation, result entry, regeneration of unstarted rounds, and corrections.
4. **Standings** — rankings, scores, round-result notation, color history, and
   player-level color-source details.
5. **Byes** — event bye policy, future bye requests, corrections, and
   cancellation where policy permits.

Later-round proposals are never committed from preview alone. Existing rounds
that have started or completed are never silently regenerated.

### Roster CSV

```csv
name,rating,us_chess_id,unrated
Ada Player,1850,12345678,no
New Player,,,yes
```

`name` is required. Rated players need a whole-number rating from 0 through
4000. Unrated players leave the rating blank. US Chess ID is optional and must
be unique within the tournament. If any imported row is invalid, no rows are
inserted.

### Results and standings

Normal results are `1-0`, `0-1`, and `½-½`. Forfeit choices distinguish games
that were never played from games forfeited after moves began; only actual play
contributes to color history.

Standings cells use forms such as `W 14`, `L 3`, and `D 22`. The number is the
opponent's current rank in the selected standings view, not the fixed pairing
number. This is a local display choice rather than standard US Chess wall-chart
notation. `H` is a requested half-point bye, `B` a full-point bye, and `U` a
zero-point or unpaired round.

### Completion, reopening, and reset

Completion becomes available only after every scheduled round and result is
finalized and pairing-review checks pass. A completed tournament is read-only
but remains fully viewable. Reopening preserves all records, writes an audit
entry, and marks final standings for review.

- **Restart tournament** retains settings, the roster, stable player IDs, and
  requested zero/half-point byes while clearing generated play.
- **Full reset** also removes the roster and bye requests from the active event.

Both reset paths require the exact tournament name and explicit confirmation.
Before changing the active event, the application creates an integrity-checked
SQLite snapshot under `data/backups/` and reports its path.

To inspect a backup without replacing the active database:

```bash
CHESS_TOURNAMENT_DB="/path/to/backup.db" python -m streamlit run app.py
```

Stop Streamlit and preserve the current database before replacing it with a
backup file.

## Tests

Install development dependencies and run the complete suite:

```bash
python -m pip install -r requirements-dev.txt
python -m pytest
```

Tests cover pairing constraints and exact reference cases, scoring, byes,
color history, persistence, corrections, tournament lifecycle, transactional
rollback, and rendered Streamlit workflows.

## Architecture

```text
app.py                         Streamlit presentation and interaction
tournament/
  pairing.py                   Pure Round 1 pairing engine
  swiss.py                     Pure immutable later-round search engine
  scoring.py                   Pure scoring and result-history calculation
  color_history.py             Derived color history and verification
  service.py                   Tournament workflow and validation boundary
  database.py                  SQLite schema, migration, and transactions
  validation.py                Manual-entry and CSV validation
  models.py                    Shared immutable domain records
tests/                         Unit, integration, persistence, and UI tests
```

The pairing engines do not import Streamlit or SQLite. `TournamentService`
enforces workflow rules, and `Repository` owns transactional persistence.

## Rules reference and current limitations

The rules reference is the US Chess Federation's
[*Official Rules of Chess*, 7th Edition, free chapters revised January 1,
2026](https://new.uschess.org/sites/default/files/media/documents/us-chess-rule-book-online-2026.pdf),
Chapter 2, especially Rules 27–29. See
[USCF_PAIRING_SPEC.md](docs/USCF_PAIRING_SPEC.md) for the rule-by-rule support
matrix and [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) for current engineering
status.

Important limitations include:

- Score-First Swiss can choose a different valid pairing than standard Rule
  29D floater priorities.
- Complex compound Look Ahead cases and every announced Rule 29E variation have
  not all been independently verified.
- Persisted registration does not yet distinguish every Rule 28L unrated
  category; uncertain full-point-bye cases require director review.
- Late entry, accelerated pairings, restricted team/family/club pairings,
  unfinished-game estimates, formal tiebreak configuration, prize calculation,
  rating-report export, and Round Robin are not implemented.
- Large constrained fields can reach the configured search safety limit. The
  engine reports failure instead of returning an unproved proposal.

Database details and recovery guarantees are documented in
[database-schema.md](docs/database-schema.md).
