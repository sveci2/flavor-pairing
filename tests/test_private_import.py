"""CP12A Phase 1 tests: the private pairing importer
(scripts/import_private_pairing_source.py).

Every fixture here is synthetic and format-neutral — conftest.py's
``build_config`` fixture (``fmt_alpha``/``col_subject``/``col_entry``),
never ``data/sample``'s ``main_pairing_csv`` and never anything resembling
the real extraction under ``data/imports_private/flavor_bible/``. Every
path used is a temporary directory nested under a literal
``imports_private`` component, exercising the same private-path guard the
real script enforces without ever touching the real ``data/imports_private/``
tree on disk.
"""

from __future__ import annotations

import csv
import shutil
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import import_private_pairing_source as importer  # noqa: E402  (script module, path-loaded)

SOURCE_ID = "src_private_test_pairing"

ENTITIES_COLUMNS = (
    "entity_id", "canonical_name", "display_name", "entity_type",
    "parent_entity_id", "normalization_status", "review_status", "notes",
)
ENTITY_SOURCE_NAMES_COLUMNS = (
    "source_name_id", "source_id", "source_text", "source_role",
    "entity_id", "normalization_status", "notes",
)

# Same fixture shape as tests/test_bulk_propose.py's
# test_collision_report_only_includes_multi_spelling_groups: exactly one
# colliding identity (GARLIC/garlic) plus two trivial ones (basil, onion).
STANDARD_PAIRS = [("GARLIC", "basil"), ("garlic", "onion")]


def write_csv(path: Path, header, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=header, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def read_csv(path: Path):
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), [dict(row) for row in reader]


def write_pairing_csv(path: Path, pairs) -> None:
    write_csv(
        path, ["col_subject", "col_entry"],
        [{"col_subject": subject, "col_entry": obj} for subject, obj in pairs],
    )


def private_source_row(rights_status: str = "restricted") -> dict:
    return {
        "source_id": SOURCE_ID,
        "source_name": "Private test pairing source",
        "source_format": "fmt_alpha",
        "source_uri": "",
        "rights_status": rights_status,
        "allowed_use": "private_importer_testing",
        "notes": "Synthetic-only test fixture; not real private-source data.",
    }


def make_decision_dir(build_config, decision_dir: Path, sources_row: dict) -> Path:
    """A complete, synthetic decision directory: the five fmt_alpha config
    files (from conftest's build_config) copied in, plus empty entities.csv
    and entity_source_names.csv — no pre-existing entity list, matching a
    real never-before-imported pairing source."""
    cfg_src = build_config(overrides={"sources.csv": [sources_row]})
    decision_dir.mkdir(parents=True, exist_ok=True)
    for path in cfg_src.glob("*.csv"):
        shutil.copyfile(path, decision_dir / path.name)
    write_csv(decision_dir / "entities.csv", ENTITIES_COLUMNS, [])
    write_csv(decision_dir / "entity_source_names.csv", ENTITY_SOURCE_NAMES_COLUMNS, [])
    return decision_dir


@pytest.fixture
def private_root(tmp_path):
    return tmp_path / "imports_private"


def import_kwargs(private_root: Path) -> dict:
    return dict(
        subject_column="col_subject",
        object_column="col_entry",
        reports_dir=private_root / "reports",
        ledger_root=private_root / "ledger",
        scratch_parent=private_root / "scratch",
    )


# ---------------------------------------------------------------------------
# End-to-end import: dynamic entity seeding, package build, ledger
# ---------------------------------------------------------------------------

def test_import_seeds_machine_proposed_entities_and_builds_package(build_config, private_root):
    decision_dir = make_decision_dir(build_config, private_root / "decision", private_source_row())
    input_csv = private_root / "input" / f"{SOURCE_ID}.csv"
    write_pairing_csv(input_csv, STANDARD_PAIRS)

    bulk_summary, report = importer.import_source(
        SOURCE_ID, input_csv, decision_dir, private_root / "package",
        **import_kwargs(private_root),
    )

    assert report.ok, (report.drift, report.validation_errors)
    # Dynamic accounting from the fixture written above, never a
    # hard-coded real-source count.
    assert bulk_summary.distinct_identities == 3
    assert bulk_summary.entities_created == 3
    assert bulk_summary.collision_groups == 1

    header, entities = read_csv(decision_dir / "entities.csv")
    assert len(entities) == 3
    for row in entities:
        assert row["normalization_status"] == "machine_proposed"
        assert row["review_status"] == "needs_review"
        assert row["entity_type"] == ""  # blank, never guessed

    _, observations = read_csv(private_root / "package" / "pairing_observations.csv")
    assert observations  # the pipeline actually produced pairing rows
    assert any(row["paired_entity_id"] for row in observations)


def test_ledger_is_persisted_not_ephemeral(build_config, private_root):
    decision_dir = make_decision_dir(build_config, private_root / "decision", private_source_row())
    input_csv = private_root / "input" / f"{SOURCE_ID}.csv"
    write_pairing_csv(input_csv, STANDARD_PAIRS)
    ledger_root = private_root / "ledger"

    importer.import_source(
        SOURCE_ID, input_csv, decision_dir, private_root / "package",
        **{**import_kwargs(private_root), "ledger_root": ledger_root},
    )

    import_runs_path = ledger_root / SOURCE_ID / "import_runs.csv"
    assert import_runs_path.is_file()
    _, runs = read_csv(import_runs_path)
    assert len(runs) == 1
    assert runs[0]["status"] == "completed"


def test_collision_report_persisted_outside_decision_and_output_dirs(build_config, private_root):
    decision_dir = make_decision_dir(build_config, private_root / "decision", private_source_row())
    input_csv = private_root / "input" / f"{SOURCE_ID}.csv"
    write_pairing_csv(input_csv, STANDARD_PAIRS)
    reports_dir = private_root / "reports"

    importer.import_source(
        SOURCE_ID, input_csv, decision_dir, private_root / "package",
        **{**import_kwargs(private_root), "reports_dir": reports_dir},
    )

    report_path = reports_dir / f"{SOURCE_ID}_entity_collisions.csv"
    assert report_path.is_file()
    _, rows = read_csv(report_path)
    assert len(rows) == 1  # only the garlic/GARLIC collision
    assert not (decision_dir / "entity_collisions.csv").exists()
    assert not (private_root / "package" / "entity_collisions.csv").exists()


def test_reimport_is_idempotent(build_config, private_root):
    decision_dir = make_decision_dir(build_config, private_root / "decision", private_source_row())
    input_csv = private_root / "input" / f"{SOURCE_ID}.csv"
    write_pairing_csv(input_csv, STANDARD_PAIRS)
    kwargs = import_kwargs(private_root)

    first_summary, first_report = importer.import_source(
        SOURCE_ID, input_csv, decision_dir, private_root / "package", **kwargs
    )
    second_summary, second_report = importer.import_source(
        SOURCE_ID, input_csv, decision_dir, private_root / "package", **kwargs
    )

    assert first_report.ok and second_report.ok
    assert first_summary.entities_created == 3
    assert second_summary.entities_created == 0  # nothing new the second time
    _, entities = read_csv(decision_dir / "entities.csv")
    assert len(entities) == 3  # no duplicates


# ---------------------------------------------------------------------------
# Path policy: every path must lie inside data/imports_private/ (the
# mirror image of scripts/regenerate_sample.py's guard)
# ---------------------------------------------------------------------------

def test_require_private_path_accepts_private_rejects_public(tmp_path):
    private = tmp_path / "imports_private" / "thing"
    assert importer._require_private_path("x", private) == private.resolve()
    assert importer._require_private_path("x", None) is None
    with pytest.raises(importer.PrivateImportError, match=r"imports_private"):
        importer._require_private_path("x", tmp_path / "public" / "thing")


def test_input_outside_private_marker_is_rejected(build_config, tmp_path, private_root):
    decision_dir = make_decision_dir(build_config, private_root / "decision", private_source_row())
    public_input = tmp_path / "public_input" / f"{SOURCE_ID}.csv"
    write_pairing_csv(public_input, STANDARD_PAIRS)
    with pytest.raises(importer.PrivateImportError, match=r"imports_private"):
        importer.import_source(
            SOURCE_ID, public_input, decision_dir, private_root / "package",
            **import_kwargs(private_root),
        )


def test_decision_dir_outside_private_marker_is_rejected(build_config, tmp_path, private_root):
    public_decision_dir = make_decision_dir(
        build_config, tmp_path / "public_decision", private_source_row()
    )
    input_csv = private_root / "input" / f"{SOURCE_ID}.csv"
    write_pairing_csv(input_csv, STANDARD_PAIRS)
    with pytest.raises(importer.PrivateImportError, match=r"imports_private"):
        importer.import_source(
            SOURCE_ID, input_csv, public_decision_dir, private_root / "package",
            **import_kwargs(private_root),
        )


# ---------------------------------------------------------------------------
# Rights gate: this importer is only for non-public-safe sources
# ---------------------------------------------------------------------------

def test_public_safe_source_is_refused(build_config, private_root):
    decision_dir = make_decision_dir(
        build_config, private_root / "decision",
        private_source_row(rights_status="project_owned_demo"),
    )
    input_csv = private_root / "input" / f"{SOURCE_ID}.csv"
    write_pairing_csv(input_csv, STANDARD_PAIRS)
    with pytest.raises(importer.PrivateImportError, match=r"public-safe"):
        importer.import_source(
            SOURCE_ID, input_csv, decision_dir, private_root / "package",
            **import_kwargs(private_root),
        )


# ---------------------------------------------------------------------------
# Phase 1 scope: pairings only, never a differently-shaped "profile" export
# ---------------------------------------------------------------------------

def test_profile_shaped_input_is_rejected(build_config, private_root):
    decision_dir = make_decision_dir(build_config, private_root / "decision", private_source_row())
    # Denormalized, per-subject shape with no col_subject/col_entry pair —
    # structurally what a "profile" export looks like (one row per
    # subject, pairing-strength-tier lists bundled into separate columns),
    # never what Phase 1 imports.
    profile_csv = private_root / "input" / f"{SOURCE_ID}.csv"
    write_csv(
        profile_csv,
        ["subject_name", "season", "recommended_pairings"],
        [{"subject_name": "GARLIC", "season": "summer", "recommended_pairings": "basil; onion"}],
    )
    with pytest.raises(importer.PrivateImportError, match=r"[Pp]rofile"):
        importer.import_source(
            SOURCE_ID, profile_csv, decision_dir, private_root / "package",
            **import_kwargs(private_root),
        )
