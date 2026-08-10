# Data Sources

This document records every dataset considered for the flavour-pairing project.

A source must not be treated as commercially approved merely because it is accessible online.

## Source: Public GitHub Flavor Bible extraction

Source ID: `src_github_flavor_bible`

Source name: Public GitHub Flavor Bible CSV

Original filename: To be recorded

Source URL: To be recorded

Creator or repository owner: To be recorded

Original publication represented: The Flavor Bible

Date obtained: To be recorded

Format: CSV

Known columns: `main`, `pairing`

Licence: No verified dataset licence recorded

Commercial use permitted: Unknown

Redistribution permitted: Unknown

Model or analytical use permitted: Unknown

Rights status: `unknown`

Current permitted project use: Format analysis and private technical evaluation only

Notes: Do not commit the full dataset to this repository until its usage rights have been resolved.

---

## Source: Personal Flavor Bible extraction

Source ID: `src_private_flavor_bible`

Source name: Personal structured extraction from a legally obtained copy

Original filename: To be recorded

Source URL: Not applicable

Publisher: To be recorded

Date obtained or extracted: To be recorded

Format: To be recorded

Licence: Copyrighted publication; no separate application licence currently recorded

Commercial use permitted: Unknown

Redistribution permitted: No permission currently recorded

Model or analytical use permitted: Unknown

Rights status: `restricted`

Current permitted project use: Private importer testing only

Notes: Keep outside GitHub under a private local import directory
(`data/imports_private/`, gitignored).

The personal extraction is split across two differently-shaped local files, never committed:
a normalized file with one pairing per row, and a separate consolidated per-ingredient "profile"
file that bundles descriptive attributes together with multiple pairing-strength-tier lists in
denormalized columns. **CP12A Phase 1 (`scripts/import_private_pairing_source.py`) imports the
normalized pairings file only.** The profile file is out of scope until a later phase; the
importer refuses to run against a file that does not have the caller-declared subject/object pair
of columns, so it cannot be pointed at the profile file by mistake. See `docs/DECISIONS.md` §K.

---

## Source: Synthetic schema examples

Source ID: `src_project_synthetic`

Source name: Original flavour-pairing schema examples

Creator: Project owner and development assistants

Format: CSV

Licence: Project-owned demonstration material

Commercial use permitted: Yes

Redistribution permitted: Yes

Model or analytical use permitted: Yes

Rights status: `project_owned`

Current permitted project use: Development, testing, validation, and documentation

Notes: These records test the schema and software. They are not authoritative culinary evidence.
