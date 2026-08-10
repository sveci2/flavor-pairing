"""CP12A Phase 1 tests: bulk, deterministic entity proposal
(flavor_pairing/normalize/bulk_propose.py).

Every fixture here is a small synthetic CSV written to tmp_path — never the
real Flavor Bible files under data/imports_private/. Column names are
deliberately generic (subject/object) rather than the real format's
ingredient/pairs_with, to keep these tests format-agnostic and obviously
synthetic.
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest

from flavor_pairing.normalize.bulk_propose import (
    RESOLUTION_FREQUENCY_FALLBACK,
    RESOLUTION_SINGLE,
    RESOLUTION_SUBJECT_PREFERENCE,
    compute_spelling_decisions,
    entity_id_for_fold_key,
    fold,
    propose_entities_from_pairing_csv,
    write_collision_report,
)
from flavor_pairing.normalize.entities import (
    NORMALIZATION_STATUS_HUMAN_MAPPED,
    NORMALIZATION_STATUS_MACHINE_PROPOSED,
)
from flavor_pairing.store import db


@pytest.fixture
def conn():
    connection = db.open_database(":memory:")
    yield connection
    connection.close()


def write_pairing_csv(path: Path, rows) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["subject", "object"])
        writer.writerows(rows)


# ---------------------------------------------------------------------------
# Spelling decisions
# ---------------------------------------------------------------------------

def test_single_spelling_identity_is_trivial(tmp_path):
    csv_path = tmp_path / "pairs.csv"
    write_pairing_csv(csv_path, [("GARLIC", "basil")])
    decisions = compute_spelling_decisions(
        csv_path, subject_column="subject", object_column="object"
    )
    by_fold = {d.fold_key: d for d in decisions}
    assert by_fold[fold("GARLIC")].canonical_name == "GARLIC"
    assert by_fold[fold("GARLIC")].resolution == RESOLUTION_SINGLE
    assert by_fold[fold("basil")].canonical_name == "basil"
    assert not by_fold[fold("GARLIC")].is_collision


def test_subject_spelling_is_preferred_on_collision(tmp_path):
    csv_path = tmp_path / "pairs.csv"
    write_pairing_csv(
        csv_path,
        [
            ("BASIL", "tomato"),   # BASIL appears as a subject (chart heading)
            ("tomato", "basil"),   # "basil" (lowercase) appears only as an object here
        ],
    )
    decisions = compute_spelling_decisions(
        csv_path, subject_column="subject", object_column="object"
    )
    basil_decision = next(d for d in decisions if d.fold_key == fold("basil"))
    assert basil_decision.canonical_name == "BASIL"
    assert basil_decision.resolution == RESOLUTION_SUBJECT_PREFERENCE
    assert set(basil_decision.exact_spellings) == {"BASIL", "basil"}


def test_frequency_then_alphabetical_fallback_when_no_subject_spelling(tmp_path):
    csv_path = tmp_path / "pairs.csv"
    write_pairing_csv(
        csv_path,
        [
            ("GARLIC", "wine, red"),
            ("BASIL", "WINE, RED"),
            ("ONION", "WINE, RED"),  # "WINE, RED" now occurs twice, "wine, red" once
        ],
    )
    decisions = compute_spelling_decisions(
        csv_path, subject_column="subject", object_column="object"
    )
    wine_decision = next(d for d in decisions if d.fold_key == fold("wine, red"))
    assert wine_decision.resolution == RESOLUTION_FREQUENCY_FALLBACK
    assert wine_decision.canonical_name == "WINE, RED"  # higher occurrence count


def test_frequency_tie_breaks_alphabetically(tmp_path):
    csv_path = tmp_path / "pairs.csv"
    write_pairing_csv(
        csv_path,
        [
            ("GARLIC", "Sea Salt"),
            ("BASIL", "sea salt"),
        ],
    )
    decisions = compute_spelling_decisions(
        csv_path, subject_column="subject", object_column="object"
    )
    salt_decision = next(d for d in decisions if d.fold_key == fold("sea salt"))
    assert salt_decision.resolution == RESOLUTION_FREQUENCY_FALLBACK
    assert salt_decision.canonical_name == "Sea Salt"  # tie -> alphabetically first


def test_entity_id_is_derived_from_fold_key_not_chosen_spelling():
    assert entity_id_for_fold_key(fold("GARLIC")) == entity_id_for_fold_key(fold("garlic"))
    assert entity_id_for_fold_key(fold("garlic")) != entity_id_for_fold_key(fold("basil"))


# ---------------------------------------------------------------------------
# Collision report
# ---------------------------------------------------------------------------

def test_collision_report_only_includes_multi_spelling_groups(tmp_path):
    csv_path = tmp_path / "pairs.csv"
    write_pairing_csv(csv_path, [("GARLIC", "basil"), ("garlic", "onion")])
    decisions = compute_spelling_decisions(
        csv_path, subject_column="subject", object_column="object"
    )
    report_path = tmp_path / "reports" / "collisions.csv"
    count = write_collision_report(decisions, report_path)

    assert count == 1  # only GARLIC/garlic collides; basil and onion do not
    with report_path.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert rows[0]["fold_key"] == fold("garlic")
    assert rows[0]["chosen_canonical_name"] == "GARLIC"
    assert set(rows[0]["exact_spellings"].split("; ")) == {"GARLIC", "garlic"}


# ---------------------------------------------------------------------------
# Full orchestration: entity creation, idempotency, honest provenance
# ---------------------------------------------------------------------------

def test_propose_entities_from_pairing_csv_is_deterministic_and_idempotent(conn, tmp_path):
    csv_path = tmp_path / "pairs.csv"
    write_pairing_csv(
        csv_path,
        [("GARLIC", "basil"), ("BASIL", "garlic, elephant"), ("garlic", "onion")],
    )
    report_path = tmp_path / "reports" / "collisions.csv"

    first = propose_entities_from_pairing_csv(
        conn, csv_path, report_path, subject_column="subject", object_column="object"
    )
    rows_after_first = {
        row["entity_id"]: dict(row)
        for row in conn.execute("SELECT * FROM entities").fetchall()
    }

    second = propose_entities_from_pairing_csv(
        conn, csv_path, report_path, subject_column="subject", object_column="object"
    )
    rows_after_second = {
        row["entity_id"]: dict(row)
        for row in conn.execute("SELECT * FROM entities").fetchall()
    }

    assert first.distinct_identities == second.distinct_identities
    assert second.entities_created == 0  # nothing new on the second run
    assert rows_after_first == rows_after_second  # byte-for-byte identical


def test_no_machine_proposed_entity_is_ever_labelled_human_mapped(conn, tmp_path):
    csv_path = tmp_path / "pairs.csv"
    write_pairing_csv(csv_path, [("GARLIC", "basil"), ("BASIL", "garlic")])
    report_path = tmp_path / "reports" / "collisions.csv"

    propose_entities_from_pairing_csv(
        conn, csv_path, report_path, subject_column="subject", object_column="object"
    )
    rows = conn.execute("SELECT normalization_status, review_status FROM entities").fetchall()
    assert rows  # sanity: something was actually created
    for row in rows:
        assert row["normalization_status"] == NORMALIZATION_STATUS_MACHINE_PROPOSED
        assert row["normalization_status"] != NORMALIZATION_STATUS_HUMAN_MAPPED
        assert row["review_status"] == "needs_review"


def test_proposed_entities_have_blank_entity_type(conn, tmp_path):
    csv_path = tmp_path / "pairs.csv"
    write_pairing_csv(csv_path, [("GARLIC", "basil")])
    report_path = tmp_path / "reports" / "collisions.csv"

    propose_entities_from_pairing_csv(
        conn, csv_path, report_path, subject_column="subject", object_column="object"
    )
    rows = conn.execute("SELECT entity_type FROM entities").fetchall()
    for row in rows:
        assert row["entity_type"] is None
