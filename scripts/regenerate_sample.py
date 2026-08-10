#!/usr/bin/env python3
"""Regenerate the canonical public sample package from the committed
project-owned inputs via the real CP0-CP6 pipeline (CP7).

Input convention: every file in --input-dir is deliberately named
``<source_id>.csv``. The committed inputs are
``data/sample_input/src_synthetic_main_pairing.csv`` and
``data/sample_input/src_synthetic_quality.csv``; each stem must be a source
registered in sources.csv with a public-safe rights_status.
Restricted/unverified sources are refused — sample regeneration processes
only public project-owned demo data.

Pipeline per run, inside a fresh temporary run directory that is always
newly created and removed on success or failure (``--scratch-dir`` names a
*parent* under which the fresh temporary directory is created):

1. fresh SQLite working database;
2. import the decision tables from --decision-dir: sources.csv,
   entities.csv (immutable reviewed input — verified unchanged afterwards
   and never re-exported), entity_source_names.csv (mixed decision table:
   human rows protected by the CP5 merge rule, machine rows regenerated
   deterministically). The import is strict; the one-time
   ``--bootstrap-legacy-mappings`` mode (below) is the only path around a
   legacy duplicated mapping file;
3. ingest each public input file with a fixed deterministic clock; the run
   ledgers live in the run directory — reproducible sample-build ledgers
   are deliberately temporary, unlike the committed operational ledgers
   under data/ledger/ (different purposes);
4. parse (CP4), normalize (CP5), and reconstruct affinities (CP6) per
   source;
5. assemble a COMPLETE package in the run directory: the five
   configuration files and entities.csv copied byte-for-byte from
   --decision-dir, plus the seven exported tables (EXPORTED_TABLES);
6. validate that complete temporary package BEFORE touching the
   destination; any error aborts with nothing copied;
7. then either
   - ``--check``: compare the seven exported files byte-for-byte against
     --output, flag missing/changed files and unexpected stale generated
     CSVs, AND validate --output as a complete canonical package,
     modifying nothing; non-zero on any drift or validation error;
   - normal mode: preflight the destination (reject unexpected CSVs;
     require the passthrough files when --output is the decision directory
     itself — their content validity is already proven by step 6, which
     validated those exact bytes), stage the intended files in a temporary
     sibling directory, then move them into place with os.replace. This is
     **staged per-file atomic replacement**: each individual file replace
     is atomic and all content is fully staged before the first replace,
     but the multi-file sequence as a whole is not transactional — an
     exotic failure mid-sequence could leave some files updated. Into the
     decision directory only the seven exported files are replaced; into
     any other directory the complete self-contained package is written.
     The destination is validated afterwards.

One-time legacy migration (``--bootstrap-legacy-mappings``): the historical
committed entity_source_names.csv contains duplicate
(source_id, source_text, source_role) keys and cannot be imported strictly.
With this flag, the legacy file is read into a temporary migration seed:
rows are grouped by key; duplicates that disagree on any decision-bearing
field (entity_id, normalization_status, notes) abort with a conflict report
for human review; semantically identical duplicates retain one
deterministically selected row (lowest source_name_id). The committed file
is never modified during preprocessing; the deduplicated seed is imported,
the real pipeline runs, and the final deterministic entity_source_names.csv
leaves through the standard export path. A before/after summary (total
rows, unique keys, duplicate rows retired, preserved non-machine statuses)
is reported. After the clean file is committed, ordinary strict
regeneration needs no flag.

No input, decision, output, or scratch path may lie inside
data/imports_private/, and nothing under that path is ever read or
written. No temporary path appears in any exported cell. Runtime is
Python 3.9-compatible standard library plus the flavor_pairing package.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))  # allow `python3 scripts/regenerate_sample.py`

from flavor_pairing import pipeline
from flavor_pairing.config.loaders import load_config
from flavor_pairing.ingest import rights
from flavor_pairing.validation import EXPECTED_FILES

DEFAULT_INPUT_DIR = REPO_ROOT / "data" / "sample_input"
DEFAULT_DECISION_DIR = REPO_ROOT / "data" / "sample"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "data" / "sample"

PRIVATE_PATH_MARKER = "imports_private"

# Re-exported for backward compatibility with existing callers/tests that
# reference these by their historical names on this module.
BootstrapSummary = pipeline.BootstrapSummary
RegenReport = pipeline.PipelineReport

# Fixed epoch so run IDs/timestamps are deterministic and repeated
# regenerations are byte-identical. Sample regeneration is a reproducible-
# build tool (this is what --check compares against); the private importer
# deliberately does not share this — see import_private_pairing_source.py.
CLOCK_EPOCH = datetime(2026, 1, 1, tzinfo=timezone.utc)


class RegenError(Exception):
    """Sample regeneration cannot proceed safely."""


def _fixed_clock(start: datetime = CLOCK_EPOCH, step_seconds: int = 1):
    state = {"t": start}

    def _clock() -> datetime:
        current = state["t"]
        state["t"] = current + timedelta(seconds=step_seconds)
        return current

    return _clock


def _reject_private_path(label: str, path: Optional[Path]) -> None:
    if path is None:
        return
    resolved = Path(path).resolve()
    if PRIVATE_PATH_MARKER in resolved.parts:
        raise RegenError(
            f"{label} path {resolved} lies inside {PRIVATE_PATH_MARKER}; "
            f"sample regeneration never touches private data"
        )


def _discover_inputs(input_dir: Path, config) -> List[Tuple[str, Path]]:
    """(source_id, input_csv) pairs, sorted. Files are deliberately named
    <source_id>.csv; every stem must be a registered, public-safe source."""
    if not input_dir.is_dir():
        raise RegenError(f"input directory not found: {input_dir}")
    pairs: List[Tuple[str, Path]] = []
    for path in sorted(input_dir.glob("*.csv")):
        source_id = path.stem
        if source_id not in config.sources:
            raise RegenError(
                f"{path.name}: file stem '{source_id}' is not a registered "
                f"source_id in sources.csv (input files must be named "
                f"<source_id>.csv)"
            )
        status = config.sources[source_id].rights_status
        if not rights.is_public_safe(status):
            raise RegenError(
                f"{path.name}: source '{source_id}' has rights_status "
                f"'{status}'; sample regeneration processes only public "
                f"project-owned demo data"
            )
        pairs.append((source_id, path))
    if not pairs:
        raise RegenError(f"no <source_id>.csv input files found in {input_dir}")
    return pairs


def regenerate(
    input_dir: Path,
    decision_dir: Path,
    output_dir: Path,
    *,
    check: bool = False,
    scratch_parent: Optional[Path] = None,
    bootstrap_legacy_mappings: bool = False,
) -> RegenReport:
    """Run the full regeneration; write to output_dir or compare (--check).

    The actual run directory is always a fresh ``TemporaryDirectory`` —
    optionally created under ``scratch_parent`` — and is removed after
    success or failure alike. This function keeps every path-safety check
    (below) and every public-safe-source check (in ``_discover_inputs``)
    exactly as before; the reusable pipeline mechanism itself now lives in
    ``flavor_pairing.pipeline`` (no path-safety policy of any kind), shared
    with ``scripts/import_private_pairing_source.py`` — see that module's
    docstring for why the policy is never duplicated or weakened by sharing
    the mechanism.
    """
    _reject_private_path("input", input_dir)
    _reject_private_path("decision", decision_dir)
    _reject_private_path("output", output_dir)
    _reject_private_path("scratch", scratch_parent)
    if scratch_parent is not None:
        Path(scratch_parent).mkdir(parents=True, exist_ok=True)
    config = load_config(decision_dir)
    inputs = _discover_inputs(input_dir, config)
    clock = _fixed_clock()
    with tempfile.TemporaryDirectory(
        prefix="flavor_pairing_regen_",
        dir=str(scratch_parent) if scratch_parent is not None else None,
    ) as temp_dir:
        try:
            return pipeline.build_package(
                Path(temp_dir),
                inputs,
                decision_dir,
                output_dir,
                check=check,
                clock=clock,
                bootstrap_legacy_mappings=bootstrap_legacy_mappings,
            )
        except pipeline.PipelineError as exc:
            raise RegenError(str(exc)) from exc


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--input-dir", default=str(DEFAULT_INPUT_DIR),
                        help="directory of public <source_id>.csv input files")
    parser.add_argument("--decision-dir", default=str(DEFAULT_DECISION_DIR),
                        help="directory of configuration and decision CSVs")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT_DIR),
                        help="directory receiving the generated sample tables")
    parser.add_argument("--check", action="store_true",
                        help="regenerate into a temporary directory and compare "
                             "against --output without modifying it; non-zero on drift")
    parser.add_argument("--scratch-dir", default=None,
                        help="optional PARENT directory under which the fresh "
                             "temporary run directory is created (the run "
                             "directory itself is always new and removed)")
    parser.add_argument("--bootstrap-legacy-mappings", action="store_true",
                        help="one-time migration: deduplicate the legacy "
                             "entity_source_names.csv into a temporary seed "
                             "(aborting on conflicting duplicate decisions) "
                             "before regenerating; normal runs are strict")
    args = parser.parse_args(argv)

    try:
        report = regenerate(
            Path(args.input_dir),
            Path(args.decision_dir),
            Path(args.output),
            check=args.check,
            scratch_parent=Path(args.scratch_dir) if args.scratch_dir else None,
            bootstrap_legacy_mappings=args.bootstrap_legacy_mappings,
        )
    except Exception as exc:  # RegenError, ConfigError, IngestError, ...
        print(f"REGENERATION FAILED: {exc}", file=sys.stderr)
        return 1

    if report.bootstrap is not None:
        summary = report.bootstrap
        print(
            f"BOOTSTRAP: total_rows={summary.total_rows} "
            f"unique_keys={summary.unique_keys} "
            f"duplicates_retired={summary.duplicates_retired} "
            f"preserved_statuses={summary.preserved_statuses}"
        )
    for name in sorted(report.export_counts):
        print(f"{name}: {report.export_counts[name]} rows")
    for line in report.drift:
        print(f"DRIFT: {line}", file=sys.stderr)
    for error in report.validation_errors:
        print(f"VALIDATION: {error}", file=sys.stderr)

    if not report.ok:
        print("SAMPLE REGENERATION CHECK FAILED", file=sys.stderr)
        return 1
    print("SAMPLE UP TO DATE" if args.check else "SAMPLE REGENERATED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
