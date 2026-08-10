#!/usr/bin/env python3
"""Import one private, rights-restricted pairing source into a private
package under ``data/imports_private/`` (CP12A Phase 1 private ingestion).

**Phase 1 scope: pairings only.** This script imports exactly one
explicitly-named, pairing-shaped CSV per run — one row per
(subject, paired-entity) pair, e.g. ``data/imports_private/flavor_bible/
flavor_bible_pairings.csv``. It never scans a directory for input files
(unlike ``scripts/regenerate_sample.py``'s ``--input-dir`` discovery), so a
sibling file can never be swept in by accident. A denormalized "profile"
export — one row per subject consolidating multiple pairing-strength-tier
lists into separate columns (e.g. a sibling ``..._ingredient_profiles.csv``)
is a fundamentally different shape and is explicitly out of scope for
Phase 1: pointing ``--subject-column``/``--object-column`` at a file that
does not actually have that pair of columns fails fast with a clear error
(see ``_validate_pairing_shape``) rather than silently misreading list-
bearing columns as single pairing entries.

**Path policy — the mirror image of ``scripts/regenerate_sample.py``.**
Every path this script touches (input, decision dir, output dir, ledger
root, reports dir, scratch dir) must resolve *inside*
``data/imports_private/``; regeneration's guard rejects paths inside it,
this importer's guard (``_require_private_path``) rejects paths outside
it. Neither guard is shared code, and neither is weakened by the other's
existence — see ``flavor_pairing/pipeline.py``'s module docstring for why
the shared pipeline mechanism itself carries no path-safety policy at all.

**No Flavor Bible (or any other private-source) data is committed,
embedded, or hard-coded anywhere in this script.** It knows nothing about
any specific source's columns, row counts, or content — every source_id,
column name, and count it touches comes from the caller's CLI arguments or
from files already local to the caller's machine.

**Entity seeding.** ``normalize_source`` never creates entities (see
``flavor_pairing.normalize.entities``'s module docstring) — a real pairing
source with no pre-existing entity list needs something to populate
``entities.csv`` first. Before the shared pipeline runs, this script calls
:func:`flavor_pairing.normalize.bulk_propose.propose_entities_from_pairing_csv`
directly against ``decision_dir/entities.csv`` on disk: every genuinely new
casefold identity in the input file's own subject/object vocabulary is
appended as a ``machine_proposed``/``needs_review``/blank-``entity_type``
row (never ``human_mapped``, never a guessed type — see
``flavor_pairing.normalize.entities.propose_machine_entity``), and a
collision report is written for human review. This step is idempotent
(propose_entities_from_pairing_csv never touches an existing entity_id) and
happens strictly *before* the shared pipeline runs, since
``flavor_pairing.pipeline.build_package`` asserts ``entities.csv`` is
unchanged *during* its own run. If the pipeline step subsequently fails,
already-appended machine-proposed rows are not rolled back: they are
always safe, always ``needs_review``, and idempotent to reproduce, so a
failed run at worst leaves extra review candidates behind, never anything
invented or already claimed as reviewed.

**Ledger persistence.** Unlike ``scripts/regenerate_sample.py`` (a
reproducible-build tool whose per-run ledger is deliberately thrown away),
this is a real source with real ingestion history to keep
(``docs/SCHEMA.md`` §11: ``data/imports_private/ledger/<source_id>/``,
gitignored). ``--ledger-root`` defaults there and is passed through to
:func:`flavor_pairing.pipeline.build_package` instead of that function's
own ephemeral per-run default.

**Every count this script prints is computed at run time** from
:class:`~flavor_pairing.normalize.bulk_propose.BulkProposeSummary` and
:class:`~flavor_pairing.pipeline.PipelineReport` — nothing here is
hard-coded to any particular source's row counts.
"""

from __future__ import annotations

import argparse
import csv
import sys
import tempfile
from pathlib import Path
from typing import Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))  # allow `python3 scripts/import_private_pairing_source.py`

from flavor_pairing import pipeline
from flavor_pairing.config.loaders import ProjectConfig, load_config
from flavor_pairing.ingest import rights
from flavor_pairing.normalize.bulk_propose import (
    BulkProposeSummary,
    propose_entities_from_pairing_csv,
)
from flavor_pairing.store import csv_io, db
from flavor_pairing.validation import PRIVATE_PATH_MARKER

DEFAULT_PRIVATE_ROOT = REPO_ROOT / "data" / "imports_private"
DEFAULT_DECISION_DIR = DEFAULT_PRIVATE_ROOT / "decision"
DEFAULT_OUTPUT_DIR = DEFAULT_PRIVATE_ROOT / "package"
DEFAULT_LEDGER_ROOT = DEFAULT_PRIVATE_ROOT / "ledger"
DEFAULT_REPORTS_DIR = DEFAULT_PRIVATE_ROOT / "reports"


class PrivateImportError(Exception):
    """The private pairing import cannot proceed safely."""


def _require_private_path(label: str, path: Optional[Path]) -> Optional[Path]:
    """The mirror image of regenerate_sample.py's ``_reject_private_path``:
    every path this script touches must resolve INSIDE the private marker,
    not outside it."""
    if path is None:
        return None
    resolved = Path(path).resolve()
    if PRIVATE_PATH_MARKER not in resolved.parts:
        raise PrivateImportError(
            f"{label} path {resolved} does not lie inside {PRIVATE_PATH_MARKER}; "
            f"the private pairing importer only ever reads or writes private data"
        )
    return resolved


def _check_restricted_rights(config: ProjectConfig, source_id: str) -> None:
    source = config.source(source_id)
    if rights.is_public_safe(source.rights_status):
        raise PrivateImportError(
            f"source '{source_id}' has rights_status '{source.rights_status}', which is "
            f"public-safe; use scripts/regenerate_sample.py for public/project-owned "
            f"sources instead of the private importer"
        )


def _validate_pairing_shape(csv_path: Path, subject_column: str, object_column: str) -> None:
    """Fail fast, with a clear error, if the input file is not actually
    shaped like one-pairing-per-row (see the module docstring's Phase 1
    scope note) rather than raising a confusing KeyError deep inside
    bulk_propose or the ingest layer."""
    with csv_path.open(newline="", encoding="utf-8-sig") as handle:
        header = csv.DictReader(handle).fieldnames or []
    missing = [column for column in (subject_column, object_column) if column not in header]
    if missing:
        raise PrivateImportError(
            f"{csv_path}: column(s) {missing} not found in header {header}; "
            f"Phase 1 imports a single pairing-shaped CSV (one subject/object pair "
            f"per row) — point --subject-column/--object-column at real columns in "
            f"this file. A denormalized per-subject 'profile' export (multiple "
            f"pairing-strength-tier lists bundled into separate columns) is a "
            f"different shape and is out of scope for Phase 1; do not point this "
            f"importer at one."
        )


def _bulk_propose_into_decision_dir(
    decision_dir: Path,
    input_csv: Path,
    report_path: Path,
    *,
    subject_column: str,
    object_column: str,
) -> BulkProposeSummary:
    """Seed decision_dir/entities.csv (on disk) with any machine-proposed
    entities the input file's own vocabulary requires, before the shared
    pipeline (which never creates entities) runs. Existing rows are read
    and re-exported unchanged; propose_entities_from_pairing_csv only ever
    appends genuinely new identities (idempotent by construction)."""
    entities_spec = csv_io.TABLES["entities"]
    entities_path = decision_dir / entities_spec.template_filename
    connection = db.open_database(":memory:")
    try:
        csv_io.import_table(connection, entities_spec, entities_path)
        summary = propose_entities_from_pairing_csv(
            connection,
            input_csv,
            report_path,
            subject_column=subject_column,
            object_column=object_column,
        )
        csv_io.export_table(connection, entities_spec, entities_path)
    finally:
        connection.close()
    return summary


def import_source(
    source_id: str,
    input_csv: Path,
    decision_dir: Path,
    output_dir: Path,
    *,
    subject_column: str,
    object_column: str,
    reports_dir: Path = DEFAULT_REPORTS_DIR,
    ledger_root: Path = DEFAULT_LEDGER_ROOT,
    scratch_parent: Optional[Path] = None,
) -> Tuple[BulkProposeSummary, pipeline.PipelineReport]:
    """Bulk-propose entities from ``input_csv``, then run the shared
    ingest/parse/normalize/affinities/export/validate/write pipeline for
    ``source_id`` into ``output_dir``. Every path is required to lie
    inside ``data/imports_private/``.
    """
    input_csv = _require_private_path("input", input_csv)
    decision_dir = _require_private_path("decision", decision_dir)
    output_dir = _require_private_path("output", output_dir)
    reports_dir = _require_private_path("reports", reports_dir)
    ledger_root = _require_private_path("ledger", ledger_root)
    scratch_parent = _require_private_path("scratch", scratch_parent)

    config = load_config(decision_dir)
    _check_restricted_rights(config, source_id)
    _validate_pairing_shape(input_csv, subject_column, object_column)

    if scratch_parent is not None:
        Path(scratch_parent).mkdir(parents=True, exist_ok=True)
    Path(ledger_root).mkdir(parents=True, exist_ok=True)
    Path(reports_dir).mkdir(parents=True, exist_ok=True)
    report_path = Path(reports_dir) / f"{source_id}_entity_collisions.csv"

    bulk_summary = _bulk_propose_into_decision_dir(
        decision_dir, input_csv, report_path,
        subject_column=subject_column, object_column=object_column,
    )

    with tempfile.TemporaryDirectory(
        prefix="flavor_pairing_private_import_",
        dir=str(scratch_parent) if scratch_parent is not None else None,
    ) as temp_dir:
        try:
            pipeline_report = pipeline.build_package(
                Path(temp_dir),
                [(source_id, input_csv)],
                decision_dir,
                output_dir,
                private_ledger_root=ledger_root,
            )
        except pipeline.PipelineError as exc:
            raise PrivateImportError(str(exc)) from exc

    return bulk_summary, pipeline_report


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--source-id", required=True,
                        help="source_id already registered in decision_dir/sources.csv")
    parser.add_argument("--input", required=True,
                        help="the single pairing-shaped CSV to import (under data/imports_private/)")
    parser.add_argument("--subject-column", required=True,
                        help="input file column holding the pairing subject")
    parser.add_argument("--object-column", required=True,
                        help="input file column holding the paired entity's text")
    parser.add_argument("--decision-dir", default=str(DEFAULT_DECISION_DIR),
                        help="directory of configuration CSVs and entities.csv")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT_DIR),
                        help="directory receiving the generated private package")
    parser.add_argument("--reports-dir", default=str(DEFAULT_REPORTS_DIR),
                        help="directory receiving the entity-collision review report")
    parser.add_argument("--ledger-root", default=str(DEFAULT_LEDGER_ROOT),
                        help="durable ingestion-history ledger root (docs/SCHEMA.md §11)")
    parser.add_argument("--scratch-dir", default=None,
                        help="optional PARENT directory under which the fresh temporary "
                             "run directory is created")
    args = parser.parse_args(argv)

    try:
        bulk_summary, report = import_source(
            args.source_id,
            Path(args.input),
            Path(args.decision_dir),
            Path(args.output),
            subject_column=args.subject_column,
            object_column=args.object_column,
            reports_dir=Path(args.reports_dir),
            ledger_root=Path(args.ledger_root),
            scratch_parent=Path(args.scratch_dir) if args.scratch_dir else None,
        )
    except Exception as exc:  # PrivateImportError, ConfigError, IngestError, ...
        print(f"PRIVATE IMPORT FAILED: {exc}", file=sys.stderr)
        return 1

    print(
        f"ENTITIES PROPOSED: distinct_identities={bulk_summary.distinct_identities} "
        f"entities_created={bulk_summary.entities_created} "
        f"collision_groups={bulk_summary.collision_groups}"
    )
    for name in sorted(report.export_counts):
        print(f"{name}: {report.export_counts[name]} rows")
    for error in report.validation_errors:
        print(f"VALIDATION: {error}", file=sys.stderr)

    if not report.ok:
        print("PRIVATE IMPORT VALIDATION FAILED", file=sys.stderr)
        return 1
    print("PRIVATE PAIRING SOURCE IMPORTED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
