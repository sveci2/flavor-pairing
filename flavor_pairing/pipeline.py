"""Neutral, reusable package-building orchestration (CP12A production
ingestion).

Extracted from ``scripts/regenerate_sample.py`` so the same mechanism —
ingest -> parse -> normalize -> affinities -> export -> validate -> write —
is shared, unweakened, between the public sample-regeneration tool and any
other caller (e.g. a private production importer) that explicitly targets a
different destination.

This module contains **no path-safety policy of any kind**. It never checks
whether a path is public-safe, private, or otherwise restricted — that
decision belongs entirely to each caller (``scripts/regenerate_sample.py``
keeps its own ``_reject_private_path``/public-safe-source checks;
``scripts/import_private_pairing_source.py`` makes its own, different,
explicit decision to target a private destination). Extracting the
mechanism here means neither caller duplicates it, and neither caller's
policy is silently weakened by the other's needs.
"""

from __future__ import annotations

import csv
import os
import shutil
import sqlite3
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from flavor_pairing.ingest.raw_ingest import ingest_file
from flavor_pairing.normalize.affinities import normalize_affinities
from flavor_pairing.normalize.entities import MACHINE_MAPPING_STATUSES
from flavor_pairing.normalize.pipeline import normalize_source
from flavor_pairing.parse.row_parser import parse_source
from flavor_pairing.store import csv_io, db
from flavor_pairing.validation import CONFIG_FILES, EXPECTED_FILES, validate_sample_package

__all__ = [
    "BootstrapSummary",
    "EXPORTED_TABLES",
    "IMPORTED_DECISION_TABLES",
    "MAPPING_DECISION_FIELDS",
    "PASSTHROUGH_FILES",
    "PipelineError",
    "PipelineReport",
    "build_bootstrap_seed",
    "build_package",
    "preflight_destination",
]

# Decision tables imported into the working store, in FK-safe order.
IMPORTED_DECISION_TABLES: Tuple[str, ...] = ("sources", "entities", "entity_source_names")

# Files copied verbatim from decision_dir into the temporary complete
# package (and into a self-contained output_dir): the five configuration
# files plus the human-owned, never-regenerated entities.csv.
PASSTHROUGH_FILES: Tuple[str, ...] = CONFIG_FILES + ("entities.csv",)

# The seven exported tables: six generated tables plus the durable mixed
# mapping table. entities.csv is NEVER exported (it is passthrough only).
EXPORTED_TABLES: Tuple[str, ...] = (
    "entity_source_names",
    "raw_source_rows",
    "parsed_source_rows",
    "entity_attributes",
    "pairing_observations",
    "affinity_groups",
    "affinity_members",
)

# entity_source_names fields that carry the decision (bootstrap conflict
# detection); source_name_id is identity, not decision content.
MAPPING_DECISION_FIELDS: Tuple[str, ...] = ("entity_id", "normalization_status", "notes")


class PipelineError(Exception):
    """The pipeline cannot build a package safely."""


@dataclass(frozen=True)
class BootstrapSummary:
    """Before/after accounting for the one-time legacy mapping migration."""

    total_rows: int
    unique_keys: int
    duplicates_retired: int
    preserved_statuses: Dict[str, int]


@dataclass
class PipelineReport:
    source_ids: List[str]
    export_counts: Dict[str, int]
    drift: List[str] = field(default_factory=list)
    validation_errors: List[str] = field(default_factory=list)
    bootstrap: Optional[BootstrapSummary] = None

    @property
    def ok(self) -> bool:
        return not self.drift and not self.validation_errors


def build_bootstrap_seed(
    legacy_path: Path, run_dir: Path
) -> Tuple[Path, BootstrapSummary]:
    """Deduplicate a legacy mapping file into a temporary migration seed.

    The source file is only read, never modified. Duplicates that agree on
    every decision-bearing field collapse to the row with the lowest
    source_name_id (deterministic); any disagreement raises for human
    review.
    """
    spec = csv_io.TABLES["entity_source_names"]
    with legacy_path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        rows = [
            {key: (value or "") for key, value in row.items() if key is not None}
            for row in reader
        ]

    grouped: Dict[Tuple[str, str, str], List[Dict[str, str]]] = {}
    for row in rows:
        key = (row["source_id"], row["source_text"], row["source_role"])
        grouped.setdefault(key, []).append(row)

    retained: List[Dict[str, str]] = []
    duplicates_retired = 0
    for key in sorted(grouped):
        group = sorted(grouped[key], key=lambda row: row["source_name_id"])
        first = group[0]
        for other in group[1:]:
            conflicts = [
                (field_name, first[field_name], other[field_name])
                for field_name in MAPPING_DECISION_FIELDS
                if first[field_name] != other[field_name]
            ]
            if conflicts:
                described = "; ".join(
                    f"{field_name}: {a!r} vs {b!r}" for field_name, a, b in conflicts
                )
                raise PipelineError(
                    f"entity_source_names.csv: duplicate rows for key {key} "
                    f"disagree on decision-bearing field(s) ({described}); "
                    f"resolve this conflict by human review before bootstrapping"
                )
        duplicates_retired += len(group) - 1
        retained.append(first)

    seed_path = run_dir / "bootstrap_entity_source_names.csv"
    with seed_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
        writer.writerow(spec.columns)
        for row in retained:
            writer.writerow([row[column] for column in spec.columns])

    preserved = Counter(
        row["normalization_status"]
        for row in retained
        if row["normalization_status"] not in MACHINE_MAPPING_STATUSES
    )
    summary = BootstrapSummary(
        total_rows=len(rows),
        unique_keys=len(retained),
        duplicates_retired=duplicates_retired,
        preserved_statuses=dict(sorted(preserved.items())),
    )
    return seed_path, summary


def preflight_destination(output_dir: Path, decision_dir: Path) -> bool:
    """Check the destination BEFORE any copy; returns same_as_decision_dir.

    Rejects unexpected CSVs (stale/unknown outputs) so a failure cannot
    leave the destination partially modified, and confirms the passthrough
    files are present when regenerating in place.
    """
    same = output_dir.resolve() == Path(decision_dir).resolve()
    if output_dir.exists():
        present = {path.name for path in output_dir.glob("*.csv")}
        unexpected = sorted(present - set(EXPECTED_FILES))
        if unexpected:
            raise PipelineError(
                f"destination {output_dir} contains unexpected CSV files "
                f"{unexpected}; refusing to modify a directory holding stale "
                f"or unknown outputs"
            )
        if same:
            missing = [name for name in PASSTHROUGH_FILES if name not in present]
            if missing:
                raise PipelineError(
                    f"destination {output_dir} is missing passthrough file(s) "
                    f"{missing}; the decision directory must hold the complete "
                    f"configuration and entities.csv"
                )
    elif same:
        raise PipelineError(f"decision directory {decision_dir} does not exist")
    return same


def build_package(
    run_dir: Path,
    inputs: Sequence[Tuple[str, Path]],
    decision_dir: Path,
    output_dir: Path,
    *,
    check: bool = False,
    clock: Optional[Callable[[], object]] = None,
    bootstrap_legacy_mappings: bool = False,
    private_ledger_root: Optional[Path] = None,
    public_ledger_root: Optional[Path] = None,
) -> PipelineReport:
    """Run the full ingest/parse/normalize/affinities/export/validate/write
    sequence for already-vetted ``inputs`` into a fresh ``run_dir``.

    No path is checked for safety here — see the module docstring. The
    caller is responsible for creating and cleaning up ``run_dir`` (a
    ``regenerate()``-style wrapper typically uses a fresh
    ``tempfile.TemporaryDirectory``).

    ``private_ledger_root``/``public_ledger_root`` default to ephemeral
    directories under ``run_dir`` — correct for a reproducible-build tool
    like ``scripts/regenerate_sample.py``, whose run ledgers are
    deliberately temporary. A caller with real, durable ingestion history
    to preserve (e.g. ``scripts/import_private_pairing_source.py``, whose
    ledger must survive per ``docs/SCHEMA.md`` §11) passes its own
    persistent root explicitly; nothing here decides which is
    appropriate, matching the module's no-path-policy rule.
    """
    from flavor_pairing.config.loaders import load_config

    run_dir = Path(run_dir)
    decision_dir = Path(decision_dir)
    output_dir = Path(output_dir)
    config = load_config(decision_dir)

    bootstrap_summary: Optional[BootstrapSummary] = None
    mapping_spec = csv_io.TABLES["entity_source_names"]
    mapping_import_path = decision_dir / mapping_spec.template_filename
    if bootstrap_legacy_mappings:
        mapping_import_path, bootstrap_summary = build_bootstrap_seed(
            decision_dir / mapping_spec.template_filename, run_dir
        )

    resolved_private_ledger_root = (
        Path(private_ledger_root) if private_ledger_root is not None else run_dir / "ledger_private"
    )
    resolved_public_ledger_root = (
        Path(public_ledger_root) if public_ledger_root is not None else run_dir / "ledger_public"
    )

    connection = db.open_database(run_dir / "working.sqlite")
    try:
        for table in IMPORTED_DECISION_TABLES:
            spec = csv_io.TABLES[table]
            path = (
                mapping_import_path
                if table == "entity_source_names"
                else decision_dir / spec.template_filename
            )
            try:
                csv_io.import_table(connection, spec, path)
            except sqlite3.IntegrityError as exc:
                raise PipelineError(
                    f"{spec.template_filename} could not be imported strictly "
                    f"({exc}); if this is the known legacy duplicated mapping "
                    f"file, rerun once with --bootstrap-legacy-mappings"
                ) from exc

        entities_before = [
            tuple(row)
            for row in connection.execute("SELECT * FROM entities ORDER BY entity_id")
        ]

        for source_id, input_csv in inputs:
            ingest_file(
                config,
                source_id,
                input_csv,
                connection,
                private_ledger_root=resolved_private_ledger_root,
                public_ledger_root=resolved_public_ledger_root,
                clock=clock,
            )
            parse_source(connection, config, source_id)
            normalize_source(connection, config, source_id)
            normalize_affinities(connection, config, source_id)

        entities_after = [
            tuple(row)
            for row in connection.execute("SELECT * FROM entities ORDER BY entity_id")
        ]
        if entities_before != entities_after:
            raise PipelineError(
                "entities table changed during the pipeline run; entities.csv is "
                "an immutable reviewed input and normalization must never alter it"
            )

        # Assemble the COMPLETE package in the run directory.
        package_dir = run_dir / "package"
        package_dir.mkdir()
        for name in PASSTHROUGH_FILES:
            shutil.copyfile(decision_dir / name, package_dir / name)
        export_counts: Dict[str, int] = {}
        for table in EXPORTED_TABLES:
            spec = csv_io.TABLES[table]
            export_counts[spec.template_filename] = csv_io.export_table(
                connection, spec, package_dir / spec.template_filename
            )
    finally:
        connection.close()

    report = PipelineReport(
        source_ids=[source_id for source_id, _ in inputs],
        export_counts=export_counts,
        bootstrap=bootstrap_summary,
    )

    # Validate the freshly built complete package BEFORE touching anything.
    result = validate_sample_package(package_dir)
    if result.errors:
        report.validation_errors = list(result.errors)
        return report

    exported_names = [csv_io.TABLES[table].template_filename for table in EXPORTED_TABLES]

    if check:
        for name in exported_names:
            committed = output_dir / name
            if not committed.is_file():
                report.drift.append(f"{name}: missing from {output_dir}")
            elif committed.read_bytes() != (package_dir / name).read_bytes():
                report.drift.append(f"{name}: content differs from regenerated output")
        present = (
            {path.name for path in output_dir.glob("*.csv")}
            if output_dir.exists()
            else set()
        )
        for name in sorted(present - set(EXPECTED_FILES)):
            report.drift.append(
                f"{name}: unexpected CSV in {output_dir} (stale generated file?)"
            )
        destination = validate_sample_package(output_dir)
        report.validation_errors = list(destination.errors)
        return report

    # Normal mode: preflight the destination, then stage and replace
    # (staged per-file atomic replacement — each individual file replace is
    # atomic and all content is fully staged before the first replace, but
    # the multi-file sequence as a whole is not transactional).
    same_as_decision = preflight_destination(output_dir, decision_dir)
    names_to_copy = (
        exported_names if same_as_decision else list(PASSTHROUGH_FILES) + exported_names
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    stage_dir = Path(
        tempfile.mkdtemp(prefix=".pipeline_stage_", dir=str(output_dir.parent))
    )
    try:
        for name in names_to_copy:
            shutil.copyfile(package_dir / name, stage_dir / name)
        for name in names_to_copy:
            os.replace(stage_dir / name, output_dir / name)
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

    final = validate_sample_package(output_dir)
    report.validation_errors = list(final.errors)
    return report
