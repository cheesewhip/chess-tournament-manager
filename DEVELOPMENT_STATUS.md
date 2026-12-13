# Development status

This report describes Milestone 2 of Tournament Desk. The later-round core is
implemented as **Score-First Swiss**, an application variation that uses US
Chess structure and color rules as subordinate tie-breaks. The application
does not claim that this policy is an official or fully compliant US Chess
Swiss-system method.

## Implemented and verified

- The stable tournament-management foundation remains intact: creation,
  settings, registration/import, editable players, withdrawal/reactivation,
  byes, results, wall-chart standings, corrections, undo, reset, audit, and
  SQLite persistence.
- Tournament lifecycle is persisted as Setup, In Progress, or Completed.
  Completion is available only after every configured round is present,
  completed, reviewed, and free of pending results or source-record
  inconsistencies. Final standings are captured in the completion audit entry,
  and the service makes the event read-only while completed.
- A completed tournament can be explicitly reopened without rewriting any
  game, result, bye, pairing, or color source record. Reopening is audited and
  marks the final standings for renewed director review before recompletion.
- Restart and full reset remain available in every lifecycle state. Both create
  and integrity-check a recoverable full SQLite backup before the transactional
  reset. Restart retains stable player identities, ratings, settings, and
  requested byes; full reset also removes the roster and requested byes.
- Round 1 continues to use the separate top-half/bottom-half engine and its
  fixed, persisted pairing numbers.
- `tournament/swiss.py` is a pure later-round engine. Frozen input records carry
  tournament/round data, player and pairing IDs, score, rating, opponents,
  played-color history, bye/forfeit history, active/eligible state, and pairing
  settings. Frozen output records contain games, a proposed full-point bye,
  diagnostics, search mode, and rule cost.
- The later-round search optimizes the complete field, first minimizing the
  largest score difference in any game and then minimizing the sum of all score
  differences. These are distinct lexicographic objectives; the first is
  aggregated with `max`, not an additive penalty.
- After those objectives, the engine follows fixed pairing-number order,
  prefers US Chess score-group and upper-half/lower-half structure where
  applicable, floats between odd groups, and tries deterministic
  transpositions/interchanges. It never pairs Board 1 greedily.
- Played-opponent repeats, inactive/ineligible players, scheduled byes, and
  explicit restricted pairs remain hard constraints. A proposal fails instead
  of silently weakening them.
- Color calculation ignores byes and unplayed forfeits, equalizes color counts
  before alternation, and diagnoses severe imbalance or a third same color.
- The Standings interface derives a color-verification view directly from game,
  result, bye, and round records. It separates actual from projected colors,
  identifies due color and streaks, exposes every round, and provides a
  player-level source breakdown. A dedicated record flag distinguishes an
  unplayed forfeit from a forfeit after play began.
- Color-motivated switches are evaluated against a separate natural/legal
  baseline. Standard 29E5a–e 80/200-point limits, the smaller equivalent
  transposition change, and transposition-versus-interchange priority are
  covered by exact rulebook examples and boundary tests.
- Full-point-bye selection uses the lowest score group and rating order,
  excludes prior full-bye/unplayed-forfeit winners, accounts for half-point-bye
  commitments, distinguishes rating-pending/new/unknown unrated categories,
  and tests whether the remaining field is pairable.
- Exact fields use memoized minimum-cost perfect matching. Larger fields use
  deterministic exhaustive backtracking with memoization; reaching its safety
  limit fails generation rather than returning an unproved proposal.
- The UI previews later-round proposals without writing data. Explicit director
  confirmation is required, the proposal is recomputed, and a changed preview
  is rejected. A confirmed round, games, automatic bye, and diagnostics audit
  record commit in one transaction.
- Every tournament now exposes one later-round policy: **Score-First Swiss**.
  Preview tables show score differences, explain floaters, and flag gaps above
  0.5 points for informational review. Legacy policy values in existing
  databases are accepted and normalized without changing saved pairings or
  results.
- An unstarted round can be explicitly regenerated from a fresh Score-First
  preview. The director must supply a reason and confirmation; the replacement
  and audit entry commit transactionally. Any started, completed, or reopened
  round is preserved and cannot use this path.
- Corrections still preserve all later games. A generated but unstarted later
  round is marked stale; an in-progress or completed later round is protected.
- Generated 8-player/five-round and 16-player/four-round reference sequences
  verify exact opponent sets, complete participation, no repeats, color
  constraints, standings, deterministic output, and restart persistence.
- The reconstructed 20-player Round 4 regression verifies that the default
  policy finds a repeat-free complete proposal with a maximum 0.5-point gap
  instead of pairing the 3.0-point leader down to 1.5 when a closer complete
  matching exists.
- Published Rules 29D/29E regression cases verify exact opponents and colors,
  including 29E5e Examples 1–2, 29E7 Examples 2 and 5, and the exact 80/81 and
  200/201 rating boundaries.

## Partial or intentionally unsupported

- Standard Rule 29E5a–e switch arithmetic is implemented. Complex compound
  switches use the same deterministic baseline arithmetic but have not all
  been independently verified. The full procedural Look Ahead method and all
  announced color-priority variations are not claimed as complete.
- Exceeding a standard rating limit requires the explicit
  `allow_rating_limit_exception` setting and produces a director-review
  warning under Rule 29E5c; the setting is not exposed as an automatic UI
  choice.
- The pure engine accepts explicit restricted pairs, but persisted team,
  family, club, and requested non-pair policies do not yet exist.
- The pure input model distinguishes Rule 28L2 unrated categories, but the
  registration schema does not yet store them. An unrated bye proposed from
  persisted tournament data is therefore categorized as unknown and requires
  director review. Rule 28L5 prize judgment, permanent house players, and
  cross-section/cross-round alternatives remain manual.
- Repeats are allowed only through an explicit engine setting after a
  repeat-free search fails. The Streamlit workflow does not expose that
  exception because it requires director judgment.
- Late entries, reentries, accelerated pairings, unfinished-game estimates,
  expulsions, and class pairings are unsupported.
- Posted stale pairings can be explicitly kept or replaced through the safe
  service/repository/UI preview workflow, provided the round has not started.
- Search above the exact-field threshold can exhaust its configured node
  budget. In that case no proposal is returned and the director must resolve
  the constraints or use a separately reviewed operational procedure.
- Score-First can differ from Rule 29D2's normal floater-count preference. It
  is intentionally labeled as an application variation, not a verified US
  Chess pairing method.
- Standings have stable display ordering but no claimed official tiebreak
  calculation. Rating-report metadata and exports remain absent.

## Architecture

- `app.py`: Streamlit presentation, proposal review/confirmation, forms, tables,
  and feedback; no pairing algorithm.
- `tournament/pairing.py`: pure Round 1 engine.
- `tournament/swiss.py`: pure immutable later-round model, rule costs, exact
  matching, bounded backtracking, colors, byes, and diagnostics.
- `tournament/service.py`: turns persisted history into a Swiss snapshot,
  enforces round and tournament lifecycle rules, validates finalization, and
  recomputes before a confirmed commit.
- `tournament/scoring.py`: pure scores and wall-chart history.
- `tournament/database.py`: schema, migration, constraints, transactions,
  persistence, lifecycle audit, pre-reset backups, and correction safety.
- `tournament/validation.py`: tournament, player, and CSV normalization.
- `tournament/models.py`: shared immutable management-domain records.
- `docs/USCF_PAIRING_SPEC.md`: formal rule classification and support matrix.
- `tests/`: unit, service, Streamlit, persistence, correction, and generated
  multi-round integration coverage.

## Recommended next milestone

Continue validating compound 29E6/29E7 Look Ahead cases, persist the Rule 28L2
unrated subtype at registration, and add explicit policy models for restricted
pairs and late entries. Expand independent reference testing for cases where
Score-First and Rule 29D produce different valid outcomes. Tiebreaks and
rating-report export should remain separate milestones.
