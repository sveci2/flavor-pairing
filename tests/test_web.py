"""CP10 tests: read-only HTML web UI (flavor_pairing_web).

Requests go through Flask's test client — no sockets, no network. All
fixtures derive dynamically from the committed sample package or from
temporary copies; no hard-coded sample entity IDs, names, or counts.
Nothing modifies committed files. JSON API regression coverage (unknown
/api/v1 routes, API method errors, unchanged response bodies, /health)
already lives in tests/test_api.py and is not duplicated here.
"""

from __future__ import annotations

import csv
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

import pytest

from flavor_pairing.query import FlavorPackage
from flavor_pairing_api import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = REPO_ROOT / "data" / "sample"
WEB_DIR = REPO_ROOT / "flavor_pairing_web"


@pytest.fixture(scope="module")
def package():
    return FlavorPackage.load(SAMPLE_DIR)


@pytest.fixture(scope="module")
def entity_name(package):
    return next(e.canonical_name for e in package.entities if e.canonical_name)


@pytest.fixture(scope="module")
def entity_with_observations(package):
    """A named entity whose query result has at least one observation.

    Deliberately not assumed to be the first named entity — found by
    scanning the loaded package dynamically.
    """
    for entity in package.entities:
        if not entity.canonical_name:
            continue
        result = package.query(entity.canonical_name)
        if result.pairings.as_subject or result.pairings.as_paired:
            return entity
    raise AssertionError("sample should contain a named entity with an observation")


@pytest.fixture(scope="module")
def entity_with_pairings_both_directions(package):
    for entity in package.entities:
        if not entity.canonical_name:
            continue
        result = package.query(entity.canonical_name)
        if result.pairings.as_subject and result.pairings.as_paired:
            return entity
    raise AssertionError(
        "sample should contain a named entity with pairings in both directions"
    )


@pytest.fixture(scope="module")
def entity_subject_and_member_of_same_affinity_group(package):
    for group in package.affinity_groups:
        if not group.subject_entity_id:
            continue
        if any(m.member_entity_id == group.subject_entity_id for m in group.members):
            entity = package.entity(group.subject_entity_id)
            assert entity is not None
            return entity
    raise AssertionError("sample should contain a subject-as-member affinity group")


@pytest.fixture(scope="module")
def entity_with_display_name(package):
    for entity in package.entities:
        if entity.canonical_name and entity.display_name:
            return entity
    raise AssertionError("sample should contain an entity with both names")


@pytest.fixture(scope="module")
def entity_with_attributes(package):
    for entity in package.entities:
        if not entity.canonical_name:
            continue
        result = package.query(entity.canonical_name)
        if result.attributes:
            return entity
    raise AssertionError("sample should contain a named entity with attributes")


@pytest.fixture(scope="module")
def entity_with_affinity_group(package):
    for entity in package.entities:
        if not entity.canonical_name:
            continue
        result = package.query(entity.canonical_name)
        if result.affinities.as_subject or result.affinities.as_member:
            return entity
    raise AssertionError("sample should contain a named entity with an affinity group")


@pytest.fixture(scope="module")
def entity_with_reverse_pair_evidence(package):
    for entity in package.entities:
        if not entity.canonical_name:
            continue
        result = package.query(entity.canonical_name)
        if result.reverse_pairs:
            return entity
    raise AssertionError(
        "sample should contain a named entity with reverse-pair evidence"
    )


@pytest.fixture(scope="module")
def fully_populated_pairing_observation(package):
    for observation in package.observations:
        if (
            observation.paired_entity_id is not None
            and observation.paired_text_raw is not None
            and observation.strength_label is not None
            and observation.strength_score is not None
            and observation.strength_method is not None
            and observation.normalization_status is not None
            and observation.review_status is not None
        ):
            return observation
    raise AssertionError(
        "sample should contain a pairing observation with every optional field populated"
    )


@pytest.fixture(scope="module")
def client():
    return create_app(SAMPLE_DIR).test_client()


@pytest.fixture
def package_copy(tmp_path):
    destination = tmp_path / "pkg"
    destination.mkdir()
    for path in SAMPLE_DIR.glob("*.csv"):
        shutil.copyfile(path, destination / path.name)
    return destination


def read_rows(path: Path):
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), [dict(row) for row in reader]


def write_rows(path: Path, header, rows) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=header, lineterminator="\n", restval=""
        )
        writer.writeheader()
        writer.writerows(rows)


def package_bytes(package_dir: Path):
    return {path.name: path.read_bytes() for path in package_dir.glob("*.csv")}


def html(response) -> str:
    return response.get_data(as_text=True)


# ---------------------------------------------------------------------------
# Standard-library HTML parsing helpers (no new dependencies)
# ---------------------------------------------------------------------------

class _AnchorExtractor(HTMLParser):
    """Collects (href, text) for every <a> inside <TAG class="target_class">."""

    def __init__(self, target_class: str):
        super().__init__()
        self._target_class = target_class
        self._depth = 0
        self._in_target = False
        self._in_anchor = False
        self._href = None
        self._text_parts: list[str] = []
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        classes = (attrs_dict.get("class") or "").split()
        if not self._in_target and self._target_class in classes:
            self._in_target = True
            self._depth = 1
            return
        if self._in_target:
            if tag == "ul":
                self._depth += 1
            elif tag == "a":
                self._in_anchor = True
                self._href = attrs_dict.get("href")
                self._text_parts = []

    def handle_endtag(self, tag):
        if not self._in_target:
            return
        if tag == "a" and self._in_anchor:
            self._in_anchor = False
            self.links.append((self._href, "".join(self._text_parts).strip()))
        elif tag == "ul":
            self._depth -= 1
            if self._depth == 0:
                self._in_target = False

    def handle_data(self, data):
        if self._in_anchor:
            self._text_parts.append(data)


def extract_links_by_class(body: str, target_class: str) -> list[tuple[str, str]]:
    parser = _AnchorExtractor(target_class)
    parser.feed(body)
    return parser.links


def extract_section(body: str, section_id: str) -> str:
    match = re.search(
        rf'<section id="{re.escape(section_id)}".*?>(.*?)</section>',
        body,
        re.DOTALL,
    )
    assert match, f"section id={section_id!r} not found"
    return match.group(1)


def extract_section_by_heading(body: str, heading_id: str) -> str:
    """Like extract_section, but keyed by aria-labelledby, returning the
    full <section>...</section> markup including the opening tag — needed
    to assert the section's own stable id, not just its heading's id.

    Not every section carries its own stable id (only the four with a
    stable-ID requirement do); every section does carry aria-labelledby
    pointing at its heading, so this works uniformly across all six areas.
    """
    match = re.search(
        rf'<section[^>]*aria-labelledby="{re.escape(heading_id)}".*?</section>',
        body,
        re.DOTALL,
    )
    assert match, f"section aria-labelledby={heading_id!r} not found"
    return match.group(0)


def extract_first_table_scroll_block(body: str) -> str:
    match = re.search(
        r'<div class="table-scroll".*?</div>',
        body,
        re.DOTALL,
    )
    assert match, "table-scroll wrapper not found"
    return match.group(0)


def extract_hero(body: str) -> str:
    return body[: body.index('<section id="pairings-as-subject"')]


# ---------------------------------------------------------------------------
# Home page and alphabetical index
# ---------------------------------------------------------------------------

def test_home_page_is_200_html(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.mimetype == "text/html"


def test_index_links_are_alphabetical_by_casefold_and_use_the_id_route(client, package):
    body = html(client.get("/"))
    links = extract_links_by_class(body, "entity-index")
    assert links, "sample should contain named entities"

    by_name = {
        e.canonical_name: e.entity_id for e in package.entities if e.canonical_name
    }
    expected_names = sorted(by_name, key=str.casefold)

    assert [text for _, text in links] == expected_names
    for href, text in links:
        assert href == f"/entities/id/{by_name[text]}"


def test_homepage_headline_and_description_are_truthful_and_present(client):
    body = html(client.get("/"))
    assert "Discover what tastes good together" in body
    assert (
        "Search the flavor knowledge base to explore documented ingredient "
        "pairings, attributes, and affinity groups."
    ) in body


def test_try_one_chips_are_a_deterministic_prefix_of_the_sorted_entity_index(
    client, package
):
    body = html(client.get("/"))
    chip_links = extract_links_by_class(body, "chip-list")
    index_links = extract_links_by_class(body, "entity-index")
    assert chip_links, "chip-list should be populated for the committed sample"

    by_name = {
        e.canonical_name: e.entity_id for e in package.entities if e.canonical_name
    }
    expected_order = [text for _, text in index_links]
    chip_names = [text for _, text in chip_links]

    # A prefix of the same alphabetically-sorted list used by the entity
    # index: proves the chips are a real subset, correctly ordered, and not
    # hardcoded (any invented name would not appear in expected_order).
    assert chip_names == expected_order[: len(chip_names)]
    for href, text in chip_links:
        assert href == f"/entities/id/{by_name[text]}"

    # Requesting again yields identical chips: no randomness involved.
    second_links = extract_links_by_class(html(client.get("/")), "chip-list")
    assert second_links == chip_links


def test_try_one_chips_disappear_when_no_named_entities_exist(package_copy):
    header, rows = read_rows(package_copy / "entities.csv")
    for row in rows:
        row["canonical_name"] = ""
    write_rows(package_copy / "entities.csv", header, rows)

    test_client = create_app(package_copy).test_client()
    body = html(test_client.get("/"))
    assert "Try one of these" not in body
    assert extract_links_by_class(body, "chip-list") == []
    assert extract_links_by_class(body, "entity-index") == []


def test_home_page_has_no_added_filter_form(client):
    body = html(client.get("/"))
    assert body.count("<form") == 1


def test_templates_never_contain_fabricated_reference_design_claims():
    fabricated_phrases = (
        "Signature pairing",
        "the same logic professional kitchens use",
        "every pairing comes with a reason",
        "shared aroma-compound data",
        "last reviewed against",
    )
    files = list(WEB_DIR.glob("templates/*.html"))
    assert files, "web package should contain templates"
    for path in files:
        text = path.read_text(encoding="utf-8")
        for phrase in fabricated_phrases:
            assert phrase not in text, (path, phrase)


# ---------------------------------------------------------------------------
# Successful entity pages: name route and ID route, parity
# ---------------------------------------------------------------------------

def test_entity_page_by_name_is_200_html(client, entity_name):
    response = client.get(f"/entities/{quote(entity_name)}")
    assert response.status_code == 200
    assert response.mimetype == "text/html"


def test_entity_page_by_id_is_200_html(client, package, entity_name):
    entity_id = package.resolve_entity(entity_name).entity_id
    response = client.get(f"/entities/id/{entity_id}")
    assert response.status_code == 200
    assert response.mimetype == "text/html"


def test_name_page_and_id_page_are_byte_identical(client, package, entity_name):
    entity_id = package.resolve_entity(entity_name).entity_id
    by_name = client.get(f"/entities/{quote(entity_name)}").data
    by_id = client.get(f"/entities/id/{entity_id}").data
    assert by_name == by_id


def test_observation_ids_and_provenance_are_present(
    client, package, entity_with_observations
):
    entity = entity_with_observations
    result = package.query_by_id(entity.entity_id)
    body = html(client.get(f"/entities/id/{entity.entity_id}"))
    observations = (*result.pairings.as_subject, *result.pairings.as_paired)
    assert observations
    for observation in observations:
        assert observation.observation_id in body
        assert observation.source_id in body
        assert observation.source_record_id in body


# ---------------------------------------------------------------------------
# Section boundaries: directions and affinities stay physically separate
# ---------------------------------------------------------------------------

def test_direction_sections_remain_separate(
    client, package, entity_with_pairings_both_directions
):
    entity = entity_with_pairings_both_directions
    result = package.query_by_id(entity.entity_id)
    assert result.pairings.as_subject and result.pairings.as_paired

    body = html(client.get(f"/entities/id/{entity.entity_id}"))
    subject_section = extract_section(body, "pairings-as-subject")
    paired_section = extract_section(body, "pairings-as-paired")

    for observation in result.pairings.as_subject:
        assert observation.observation_id in subject_section
        assert observation.observation_id not in paired_section
    for observation in result.pairings.as_paired:
        assert observation.observation_id in paired_section
        assert observation.observation_id not in subject_section


def test_affinities_remain_separate_from_pairings(
    client, package, entity_subject_and_member_of_same_affinity_group
):
    entity = entity_subject_and_member_of_same_affinity_group
    result = package.query_by_id(entity.entity_id)
    assert result.affinities.as_subject and result.affinities.as_member

    body = html(client.get(f"/entities/id/{entity.entity_id}"))
    subject_section = extract_section(body, "affinities-as-subject")
    member_section = extract_section(body, "affinities-as-member")
    pairing_subject_section = extract_section(body, "pairings-as-subject")
    pairing_paired_section = extract_section(body, "pairings-as-paired")

    for group in result.affinities.as_subject:
        assert group.affinity_id in subject_section
    for group in result.affinities.as_member:
        assert group.affinity_id in member_section

    all_affinity_ids = {
        g.affinity_id
        for g in (*result.affinities.as_subject, *result.affinities.as_member)
    }
    for affinity_id in all_affinity_ids:
        assert affinity_id not in pairing_subject_section
        assert affinity_id not in pairing_paired_section


# ---------------------------------------------------------------------------
# Entity heading: prioritizes display name over the internal entity ID
# ---------------------------------------------------------------------------

def test_entity_heading_prioritizes_display_name_over_entity_id(
    client, entity_with_display_name
):
    entity = entity_with_display_name
    body = html(client.get(f"/entities/id/{entity.entity_id}"))
    assert f"<h1>{entity.display_name}</h1>" in body


def test_internal_entity_metadata_is_not_exposed_on_the_public_page(
    client, entity_with_display_name
):
    entity = entity_with_display_name
    body = html(client.get(f"/entities/id/{entity.entity_id}"))
    # "Entity record" is specific to the removed disclosure — a future
    # "Data sources" disclosure using <details> elsewhere is fine and
    # unaffected by this check.
    assert "Entity record" not in body

    hero = extract_hero(body)
    assert entity.display_name in hero
    if entity.entity_type:
        assert entity.entity_type in hero
    assert entity.entity_id not in hero
    assert "<details" not in hero
    assert "<dl" not in hero
    for label in (
        "Entity ID",
        "Canonical name",
        "Parent entity",
        "Normalization status",
        "Review status",
        "Notes",
    ):
        assert label not in hero


def test_entity_heading_falls_back_to_canonical_name_when_display_name_is_blank(
    package_copy,
):
    header, rows = read_rows(package_copy / "entities.csv")
    target = next(
        row for row in rows if row["canonical_name"] and row["display_name"]
    )
    target["display_name"] = ""
    write_rows(package_copy / "entities.csv", header, rows)

    test_client = create_app(package_copy).test_client()
    body = html(test_client.get(f"/entities/id/{target['entity_id']}"))
    assert f"<h1>{target['canonical_name']}</h1>" in body


def test_entity_heading_falls_back_to_entity_id_when_both_names_are_blank(
    package_copy,
):
    header, rows = read_rows(package_copy / "entities.csv")
    target = rows[0]
    target["canonical_name"] = ""
    target["display_name"] = ""
    write_rows(package_copy / "entities.csv", header, rows)

    test_client = create_app(package_copy).test_client()
    body = html(test_client.get(f"/entities/id/{target['entity_id']}"))
    assert f"<h1>{target['entity_id']}</h1>" in body


# ---------------------------------------------------------------------------
# Field completeness: attributes and affinity groups, after the redesign
# ---------------------------------------------------------------------------

def test_attribute_fields_are_present(client, package, entity_with_attributes):
    result = package.query_by_id(entity_with_attributes.entity_id)
    body = html(client.get(f"/entities/id/{entity_with_attributes.entity_id}"))
    for attribute in result.attributes:
        assert attribute.attribute_id in body
        assert attribute.source_id in body
        assert attribute.source_record_id in body


def test_affinity_group_fields_are_present(
    client, package, entity_with_affinity_group
):
    result = package.query_by_id(entity_with_affinity_group.entity_id)
    body = html(client.get(f"/entities/id/{entity_with_affinity_group.entity_id}"))
    for group in (*result.affinities.as_subject, *result.affinities.as_member):
        assert group.affinity_id in body
        assert group.source_id in body
        assert group.source_record_id in body
        for member in group.members:
            assert str(member.member_order) in body


# ---------------------------------------------------------------------------
# Full field preservation: every listed PairingResult field, for one real
# observation and for one reverse-pair result in both directions
# ---------------------------------------------------------------------------

def test_all_pairing_observation_fields_are_rendered(
    client, fully_populated_pairing_observation
):
    observation = fully_populated_pairing_observation
    body = html(client.get(f"/entities/id/{observation.subject_entity_id}"))
    assert observation.observation_id in body
    assert observation.source_id in body
    assert observation.source_record_id in body
    assert observation.subject_entity_id in body
    assert observation.paired_entity_id in body
    assert observation.paired_text_raw in body
    assert observation.strength_label in body
    assert str(observation.strength_score) in body
    assert observation.strength_method in body
    assert observation.normalization_status in body
    assert observation.review_status in body


def test_reverse_pair_evidence_fields_are_rendered(
    client, package, entity_with_reverse_pair_evidence
):
    entity = entity_with_reverse_pair_evidence
    result = package.query_by_id(entity.entity_id)
    evidence = result.reverse_pairs[0]
    body = html(client.get(f"/entities/id/{entity.entity_id}"))

    assert evidence.entity_a in body
    assert evidence.entity_b in body
    for observation in (*evidence.observations_a_to_b, *evidence.observations_b_to_a):
        assert observation.observation_id in body
        assert observation.source_id in body
        assert observation.source_record_id in body
        assert observation.subject_entity_id in body
        if observation.paired_entity_id is not None:
            assert observation.paired_entity_id in body
        if observation.paired_text_raw is not None:
            assert observation.paired_text_raw in body
        if observation.strength_label is not None:
            assert observation.strength_label in body
        if observation.strength_score is not None:
            assert str(observation.strength_score) in body
        if observation.strength_method is not None:
            assert observation.strength_method in body
        if observation.normalization_status is not None:
            assert observation.normalization_status in body
        if observation.review_status is not None:
            assert observation.review_status in body


# ---------------------------------------------------------------------------
# Wide evidence tables: horizontal-scroll wrapper present, native table
# semantics preserved (no display:block on <table> itself)
# ---------------------------------------------------------------------------

def test_evidence_tables_are_wrapped_for_horizontal_scroll(
    client, entity_with_observations
):
    body = html(client.get(f"/entities/id/{entity_with_observations.entity_id}"))
    assert 'class="table-scroll"' in body


def test_non_empty_evidence_table_has_accessible_scroll_region(
    client, package, entity_with_observations
):
    result = package.query_by_id(entity_with_observations.entity_id)
    observation = next(iter(result.pairings.as_subject or result.pairings.as_paired))
    body = html(client.get(f"/entities/id/{entity_with_observations.entity_id}"))
    block = extract_first_table_scroll_block(body)

    assert 'tabindex="0"' in block
    assert 'role="region"' in block
    assert 'aria-label="' in block
    assert observation.observation_id in block


# ---------------------------------------------------------------------------
# Compact empty sections: stable ID/heading/count preserved, but no table,
# table headers, or table-scroll wrapper is rendered when a section is empty
# ---------------------------------------------------------------------------

_EMPTY_SECTION_CASES = (
    (
        "pairings-as-subject",
        "pairings-subject-h",
        "Pairings — as subject",
        lambda r: r.pairings.as_subject,
    ),
    (
        "pairings-as-paired",
        "pairings-paired-h",
        "Pairings — as paired",
        lambda r: r.pairings.as_paired,
    ),
    (None, "reverse-h", "Reverse-pair evidence", lambda r: r.reverse_pairs),
    (None, "attributes-h", "Attributes", lambda r: r.attributes),
    (
        "affinities-as-subject",
        "affinities-subject-h",
        "Affinities — as subject",
        lambda r: r.affinities.as_subject,
    ),
    (
        "affinities-as-member",
        "affinities-member-h",
        "Affinities — as member",
        lambda r: r.affinities.as_member,
    ),
)


def _find_entity_with_section_empty(package, accessor):
    for entity in package.entities:
        if not entity.canonical_name:
            continue
        result = package.query(entity.canonical_name)
        if not accessor(result):
            return entity
    raise AssertionError("sample should contain an entity with this section empty")


@pytest.mark.parametrize(
    "section_id,heading_id,heading_label,accessor",
    _EMPTY_SECTION_CASES,
    ids=[case[1] for case in _EMPTY_SECTION_CASES],
)
def test_zero_count_section_is_compact(
    client, package, section_id, heading_id, heading_label, accessor
):
    entity = _find_entity_with_section_empty(package, accessor)
    body = html(client.get(f"/entities/id/{entity.entity_id}"))
    section = extract_section_by_heading(body, heading_id)

    if section_id is not None:
        assert f'id="{section_id}"' in section
    assert f'aria-labelledby="{heading_id}"' in section
    assert f'id="{heading_id}"' in section
    assert f"{heading_label} (0)" in section
    assert "None recorded." in section
    assert "<table" not in section
    assert "<th" not in section
    assert "table-scroll" not in section


# ---------------------------------------------------------------------------
# Null rendering: "—" only in HTML, never Python None
# ---------------------------------------------------------------------------

def test_null_renders_as_em_dash_not_python_none(client, package):
    _, stored = read_rows(SAMPLE_DIR / "pairing_observations.csv")
    blank = next(
        (
            row
            for row in stored
            if not row["strength_score"]
            and package.entity(row["subject_entity_id"]) is not None
        ),
        None,
    )
    assert blank is not None, "sample should demonstrate a null-score observation"
    body = html(client.get(f"/entities/id/{blank['subject_entity_id']}"))
    assert "—" in body
    assert "None" not in body


# ---------------------------------------------------------------------------
# Exact strip().casefold() resolution; no fuzzy/plural matching
# ---------------------------------------------------------------------------

def test_name_route_resolves_trim_and_casefold_variants(client, package, entity_name):
    expected_id = package.resolve_entity(entity_name).entity_id
    for variant in (entity_name.upper(), f"  {entity_name}  "):
        response = client.get(f"/entities/{quote(variant)}")
        assert response.status_code == 200, variant
        assert expected_id in html(response)


def test_name_route_has_no_fuzzy_or_plural_matching(client, package, entity_name):
    folds = {
        e.canonical_name.strip().casefold()
        for e in package.entities
        if e.canonical_name
    }
    plural = f"{entity_name}s"
    if plural.casefold() not in folds:  # only a real non-name proves "no plural"
        assert client.get(f"/entities/{quote(plural)}").status_code == 404


def test_name_route_rejects_a_definite_non_match(client, entity_name):
    response = client.get(f"/entities/{quote(f'{entity_name} zz suffix')}")
    assert response.status_code == 404
    assert response.mimetype == "text/html"


# ---------------------------------------------------------------------------
# Errors: 404, 409, 400, 503
# ---------------------------------------------------------------------------

def test_unknown_name_is_html_404(client):
    response = client.get("/entities/definitely-unknown-zz")
    assert response.status_code == 404
    assert response.mimetype == "text/html"


def test_unknown_id_is_html_404(client):
    response = client.get("/entities/id/ent_zz_nonexistent")
    assert response.status_code == 404
    assert response.mimetype == "text/html"


def test_ambiguous_name_is_html_409_with_sorted_candidate_links(package_copy):
    header, rows = read_rows(package_copy / "entities.csv")
    original = next(row for row in rows if row["canonical_name"])
    clone = dict(original)
    clone["entity_id"] = "ent_zz_duplicate_name"
    clone["canonical_name"] = original["canonical_name"].upper()  # same casefold
    rows.append(clone)
    write_rows(package_copy / "entities.csv", header, rows)

    test_client = create_app(package_copy).test_client()
    response = test_client.get(f"/entities/{quote(original['canonical_name'])}")
    assert response.status_code == 409
    assert response.mimetype == "text/html"
    body = html(response)
    candidates = sorted([original["entity_id"], "ent_zz_duplicate_name"])
    for candidate in candidates:
        assert f'/entities/id/{candidate}"' in body
    positions = [body.index(f"/entities/id/{c}") for c in candidates]
    assert positions == sorted(positions)


def test_blank_or_missing_search_renders_home_page_with_400(client):
    response = client.get("/search")
    assert response.status_code == 400
    assert response.mimetype == "text/html"
    assert "Enter a name to search." in html(response)

    response = client.get("/search", query_string={"name": "   "})
    assert response.status_code == 400
    assert response.mimetype == "text/html"
    assert "Enter a name to search." in html(response)


def test_search_redirects_to_the_name_route(client, entity_name):
    response = client.get("/search", query_string={"name": entity_name})
    assert response.status_code == 302
    assert response.headers["Location"] == f"/entities/{quote(entity_name)}"


def test_unusable_package_serves_html_503_without_paths(tmp_path):
    target = tmp_path / "nowhere"
    test_client = create_app(target).test_client()
    urls = [
        "/",
        "/search?name=anything",  # nonblank query: would otherwise redirect
        "/entities/id/anything",
        "/entities/anything",
    ]
    for url in urls:
        response = test_client.get(url)
        assert response.status_code == 503, url
        assert response.mimetype == "text/html", url
        body = html(response)
        assert str(tmp_path) not in body
        assert str(target) not in body


# ---------------------------------------------------------------------------
# Startup, read-only, and determinism guarantees
# ---------------------------------------------------------------------------

def test_package_loaded_once_and_web_reuses_the_same_snapshot(monkeypatch, entity_name):
    original = FlavorPackage.load
    calls = []

    def counting_load(package_dir):
        calls.append(package_dir)
        return original(package_dir)

    monkeypatch.setattr(FlavorPackage, "load", counting_load)
    test_client = create_app(SAMPLE_DIR).test_client()
    for _ in range(2):
        test_client.get("/")
        test_client.get(f"/entities/{quote(entity_name)}")
        test_client.get("/health")
    assert len(calls) == 1


def test_web_requests_never_modify_package_files(package_copy, entity_name):
    before = package_bytes(package_copy)
    test_client = create_app(package_copy).test_client()
    test_client.get("/")
    test_client.get(f"/entities/{quote(entity_name)}")
    test_client.get("/search", query_string={"name": entity_name})
    test_client.get("/entities/definitely-unknown-zz")
    assert package_bytes(package_copy) == before


def test_write_methods_remain_unavailable_on_web_routes(package_copy, entity_name):
    before = package_bytes(package_copy)
    test_client = create_app(package_copy).test_client()
    for url in ("/", f"/entities/{quote(entity_name)}"):
        for method in ("post", "put", "patch", "delete"):
            response = getattr(test_client, method)(url)
            assert response.status_code == 405, (method, url)
            assert response.mimetype == "text/html"
    assert package_bytes(package_copy) == before


def test_html_bodies_are_deterministic_across_apps_and_requests(entity_name):
    first = create_app(SAMPLE_DIR).test_client()
    second = create_app(SAMPLE_DIR).test_client()
    for url in ("/", f"/entities/{quote(entity_name)}"):
        body = first.get(url).data
        assert first.get(url).data == body, url  # repeatable
        assert second.get(url).data == body, url  # app-independent


# ---------------------------------------------------------------------------
# Escaping and security
# ---------------------------------------------------------------------------

def test_stored_script_like_text_is_escaped(package_copy):
    header, rows = read_rows(package_copy / "pairing_observations.csv")
    target = next(row for row in rows if row["paired_text_raw"])
    target["paired_text_raw"] = "<script>alert(1)</script>"
    write_rows(package_copy / "pairing_observations.csv", header, rows)

    test_client = create_app(package_copy).test_client()
    response = test_client.get(f"/entities/id/{target['subject_entity_id']}")
    body = html(response)
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body


def test_templates_and_css_have_no_external_resource_urls():
    files = list(WEB_DIR.glob("templates/*.html")) + list(WEB_DIR.glob("static/*.css"))
    assert files, "web package should contain templates and CSS"
    external = re.compile(r'''(href|src)\s*=\s*['"](https?:)?//''', re.IGNORECASE)
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not external.search(text), path
        assert "http://" not in text, path
        assert "https://" not in text, path


def test_csp_header_present_on_html_responses(client):
    response = client.get("/")
    csp = response.headers.get("Content-Security-Policy")
    assert csp is not None
    assert "default-src 'self'" in csp
    assert "script-src 'none'" in csp
    assert "style-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "base-uri 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "form-action 'self'" in csp


def test_csp_header_absent_from_json_responses(client):
    response = client.get("/health")
    assert "Content-Security-Policy" not in response.headers
