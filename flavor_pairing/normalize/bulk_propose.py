"""Bulk, deterministic entity proposal from a source's own text vocabulary
(CP12A Phase 1 production ingestion).

``normalize_source`` never creates entities (see ``flavor_pairing.normalize.
entities``'s module docstring) — it can only match incoming text against
entities that already exist. For a real two-column pairing source with no
pre-existing entity list, something has to populate ``entities.csv`` first.
This module does exactly that, and only that: given a two-column
(subject, paired-text) CSV, it groups the full union of subject and object
text by this project's one resolution rule (``strip().casefold()``) and
proposes one machine-owned entity per distinct identity, via
:func:`flavor_pairing.normalize.entities.propose_machine_entity` — never
``create_reviewed_entity`` (nothing here has been reviewed by a human).

Canonical-spelling selection, in order, for each casefold identity with
more than one distinct exact spelling in the source:

1. Exactly one spelling is also a *subject* (i.e. the source's own text
   independently uses it as the first column, not just as paired text) —
   prefer that spelling, since it is the source's own canonical form for
   the concept.
2. Otherwise, the spelling with the highest raw-occurrence count across
   the whole file, ties broken alphabetically — fully deterministic, no
   randomness, but never silently trusted: every multi-spelling decision
   is written to a collision report for human review
   (:func:`write_collision_report`), and the created entity's
   ``review_status`` is always ``needs_review`` regardless of which tier
   resolved it.

Nothing here fabricates a fact the source does not contain: the chosen
spelling is always one of the source's own literal strings, never a
rewritten or invented one, and ``entity_type`` is left blank (no type
judgement is attempted at all).

Idempotent by construction: entity_id is derived deterministically from
the casefold identity (never from the chosen spelling, which could
change under review), so re-running against the same or updated input
only ever adds entities for identities not already present — existing
rows are never touched, matching ``propose_machine_entity``'s own
never-overwrite guarantee.
"""

from __future__ import annotations

import csv
import hashlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection
from typing import Dict, List, Sequence, Set, Tuple

from flavor_pairing.normalize.entities import propose_machine_entity

__all__ = [
    "BulkProposeSummary",
    "SpellingDecision",
    "compute_spelling_decisions",
    "entity_id_for_fold_key",
    "fold",
    "propose_entities_from_pairing_csv",
    "write_collision_report",
]

RESOLUTION_SINGLE = "single"
RESOLUTION_SUBJECT_PREFERENCE = "subject_preference"
RESOLUTION_FREQUENCY_FALLBACK = "frequency_fallback"


def fold(name: str) -> str:
    """The one and only identity rule: trim + casefold, nothing more."""
    return name.strip().casefold()


def entity_id_for_fold_key(fold_key: str) -> str:
    """Deterministic entity_id from the casefold identity (not the chosen
    spelling) so it never changes if a later review flips the tiebreak."""
    digest = hashlib.sha256(fold_key.encode("utf-8")).hexdigest()[:16]
    return f"ent_{digest}"


@dataclass(frozen=True)
class SpellingDecision:
    """One casefold identity's canonical-spelling choice."""

    fold_key: str
    canonical_name: str
    exact_spellings: Tuple[str, ...]
    resolution: str

    @property
    def entity_id(self) -> str:
        return entity_id_for_fold_key(self.fold_key)

    @property
    def is_collision(self) -> bool:
        return len(self.exact_spellings) > 1


@dataclass(frozen=True)
class BulkProposeSummary:
    distinct_identities: int
    entities_created: int
    collision_groups: int


def compute_spelling_decisions(
    csv_path: Path,
    *,
    subject_column: str,
    object_column: str,
) -> List[SpellingDecision]:
    """Read a two-column pairing CSV and compute one decision per distinct
    casefold identity in the union of subject/object text, sorted by fold
    key for a fully deterministic result independent of row order."""
    total_occurrences: Counter = Counter()
    subject_texts: Set[str] = set()
    with csv_path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            subject = row[subject_column]
            paired = row[object_column]
            total_occurrences[subject] += 1
            total_occurrences[paired] += 1
            subject_texts.add(subject)

    fold_to_exacts: Dict[str, Set[str]] = {}
    for name in total_occurrences:
        fold_to_exacts.setdefault(fold(name), set()).add(name)

    decisions: List[SpellingDecision] = []
    for fold_key in sorted(fold_to_exacts):
        exacts = fold_to_exacts[fold_key]
        if len(exacts) == 1:
            canonical = next(iter(exacts))
            resolution = RESOLUTION_SINGLE
        else:
            subject_spellings = exacts & subject_texts
            if len(subject_spellings) == 1:
                canonical = next(iter(subject_spellings))
                resolution = RESOLUTION_SUBJECT_PREFERENCE
            else:
                # Highest raw-occurrence count; ties broken alphabetically
                # (max() over pre-sorted input keeps the first-seen, i.e.
                # alphabetically-first, spelling among tied counts).
                canonical = max(
                    sorted(exacts), key=lambda name: total_occurrences[name]
                )
                resolution = RESOLUTION_FREQUENCY_FALLBACK
        decisions.append(
            SpellingDecision(
                fold_key=fold_key,
                canonical_name=canonical,
                exact_spellings=tuple(sorted(exacts)),
                resolution=resolution,
            )
        )
    return decisions


def write_collision_report(
    decisions: Sequence[SpellingDecision], report_path: Path
) -> int:
    """Write every multi-spelling decision to a CSV for human review.

    Singleton (non-colliding) identities are not included — there is
    nothing to review there. Returns the number of rows written.
    """
    collisions = sorted(
        (d for d in decisions if d.is_collision), key=lambda d: d.fold_key
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    with report_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(
            ["fold_key", "entity_id", "chosen_canonical_name", "resolution", "exact_spellings"]
        )
        for decision in collisions:
            writer.writerow(
                [
                    decision.fold_key,
                    decision.entity_id,
                    decision.canonical_name,
                    decision.resolution,
                    "; ".join(decision.exact_spellings),
                ]
            )
    return len(collisions)


def _propose_entities(connection: Connection, decisions: Sequence[SpellingDecision]) -> int:
    """Create one machine-proposed entity per decision not already present.

    Idempotent: an entity_id already in entities.csv is skipped, never
    re-created or overwritten.
    """
    created = 0
    for decision in decisions:
        existing = connection.execute(
            "SELECT 1 FROM entities WHERE entity_id = ?", (decision.entity_id,)
        ).fetchone()
        if existing is not None:
            continue
        propose_machine_entity(
            connection,
            entity_id=decision.entity_id,
            canonical_name=decision.canonical_name,
            display_name=decision.canonical_name,
        )
        created += 1
    return created


def propose_entities_from_pairing_csv(
    connection: Connection,
    csv_path: Path,
    report_path: Path,
    *,
    subject_column: str,
    object_column: str,
) -> BulkProposeSummary:
    """Full orchestration: compute decisions, create missing entities,
    write the collision report. Safe to call repeatedly (idempotent)."""
    decisions = compute_spelling_decisions(
        csv_path, subject_column=subject_column, object_column=object_column
    )
    created = _propose_entities(connection, decisions)
    collision_groups = write_collision_report(decisions, report_path)
    return BulkProposeSummary(
        distinct_identities=len(decisions),
        entities_created=created,
        collision_groups=collision_groups,
    )
