from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from mnemosyne.catalog import Catalog
from mnemosyne.db import Database
from mnemosyne.models import SourceDescriptor
from mnemosyne.source_identity import (
    SourceIdentityError,
    is_workaround_source_id,
    resolve_source_identity,
    validate_descriptor_catalog,
    validate_source_request,
)


def _desc(source_id: str, **kwargs) -> SourceDescriptor:
    return SourceDescriptor(
        id=source_id,
        name=source_id,
        base_url=f"https://example.invalid/{source_id}",
        **kwargs,
    )


def _sample_descriptors() -> list[SourceDescriptor]:
    return [
        _desc("gallica", aliases=["gallica_bnf"]),
        _desc("gallica_presse", profile_of="gallica"),
    ]


def test_resolve_exact_and_alias():
    descriptors = _sample_descriptors()

    exact = resolve_source_identity(descriptors, "gallica")
    assert exact.canonical_id == "gallica"
    assert exact.root_id == "gallica"
    assert exact.relation == "exact"
    assert exact.descriptor is not None
    assert exact.descriptor.id == "gallica"

    alias = resolve_source_identity(descriptors, "gallica_bnf")
    assert alias.canonical_id == "gallica"
    assert alias.root_id == "gallica"
    assert alias.relation == "alias"
    assert alias.descriptor is not None


def test_resolve_unknown_id_returns_unknown_relation():
    identity = resolve_source_identity(_sample_descriptors(), "source_inconnue")
    assert identity.canonical_id == "source_inconnue"
    assert identity.root_id == "source_inconnue"
    assert identity.relation == "unknown"
    assert identity.descriptor is None


def test_resolve_normalizes_case_and_whitespace():
    alias = resolve_source_identity(_sample_descriptors(), "  Gallica_BNF ")
    assert alias.canonical_id == "gallica"
    assert alias.relation == "alias"


def test_root_id_walks_profile_of_to_root():
    descriptors = [
        _desc("gallica", aliases=["gallica_bnf"]),
        _desc("gallica_presse", profile_of="gallica"),
        _desc("gallica_presse_articles", profile_of="gallica_presse"),
    ]
    identity = resolve_source_identity(descriptors, "gallica_presse")
    assert identity.canonical_id == "gallica_presse"
    assert identity.root_id == "gallica"
    nested = resolve_source_identity(descriptors, "gallica_presse_articles")
    assert nested.root_id == "gallica"


def test_validate_unknown_prefixed_id_requires_profile_of():
    descriptors = _sample_descriptors()
    with pytest.raises(SourceIdentityError) as exc:
        validate_source_request(descriptors, "gallica_presse_agences")
    message = str(exc.value)
    assert "gallica" in message


def test_validate_profile_of_requires_specialisation_and_reason():
    descriptors = _sample_descriptors()
    identity = validate_source_request(
        descriptors,
        "gallica_presse_agences",
        profile_of="gallica",
        specialisation=True,
        reason="profils agences distinct des pages de presse",
    )
    assert identity.canonical_id == "gallica_presse_agences"
    assert identity.root_id == "gallica"
    assert identity.relation == "profile"
    assert identity.descriptor is None

    with pytest.raises(SourceIdentityError):
        validate_source_request(
            descriptors,
            "gallica_presse_agences",
            profile_of="gallica",
            specialisation=False,
            reason="raison",
        )
    with pytest.raises(SourceIdentityError):
        validate_source_request(
            descriptors,
            "gallica_presse_agences",
            profile_of="gallica",
            specialisation=True,
            reason="   ",
        )


def test_validate_workaround_id_refused():
    descriptors = _sample_descriptors()
    assert is_workaround_source_id("gallica_browser")
    assert is_workaround_source_id("gallica_fetch")
    assert is_workaround_source_id("gallica_proxy")
    assert is_workaround_source_id("gallica_mirror")
    assert not is_workaround_source_id("gallica")
    with pytest.raises(SourceIdentityError):
        validate_source_request(descriptors, "gallica_browser")


def test_validate_new_candidate_source_allowed():
    identity = validate_source_request(_sample_descriptors(), "nouvelle_archive")
    assert identity.canonical_id == "nouvelle_archive"
    assert identity.root_id == "nouvelle_archive"
    assert identity.relation == "unknown"


def test_validate_existing_source_returns_identity():
    identity = validate_source_request(_sample_descriptors(), "gallica_bnf")
    assert identity.canonical_id == "gallica"
    assert identity.relation == "alias"


def test_validate_descriptor_catalog_rejects_profile_cycle():
    descriptors = [
        _desc("a", profile_of="b"),
        _desc("b", profile_of="a"),
    ]
    with pytest.raises(SourceIdentityError):
        validate_descriptor_catalog(descriptors)


def test_validate_descriptor_catalog_rejects_unknown_profile_parent():
    with pytest.raises(SourceIdentityError):
        validate_descriptor_catalog([_desc("a", profile_of="absent")])


def test_validate_descriptor_catalog_rejects_duplicate_alias():
    descriptors = [
        _desc("a", aliases=["same"]),
        _desc("b", aliases=["same"]),
    ]
    with pytest.raises(SourceIdentityError):
        validate_descriptor_catalog(descriptors)


def test_validate_descriptor_catalog_rejects_alias_equal_to_id():
    descriptors = [
        _desc("a", aliases=["b"]),
        _desc("b"),
    ]
    with pytest.raises(SourceIdentityError):
        validate_descriptor_catalog(descriptors)


def test_catalog_load_descriptors_skips_conflicting_descriptor(tmp_path: Path, config):
    sources = tmp_path / "conflicting"
    sources.mkdir()
    (sources / "a.yaml").write_text(
        yaml.safe_dump({"id": "a", "name": "A", "base_url": "https://a.invalid", "aliases": ["b"]}),
        encoding="utf-8",
    )
    (sources / "b.yaml").write_text(
        yaml.safe_dump({"id": "b", "name": "B", "base_url": "https://b.invalid"}),
        encoding="utf-8",
    )
    (sources / "c.yaml").write_text(
        yaml.safe_dump({"id": "c", "name": "C", "base_url": "https://c.invalid"}),
        encoding="utf-8",
    )
    db = Database(config.db_file())
    catalog = Catalog(sources, db)
    descriptors = catalog.load_descriptors()
    assert sorted(d.id for d in descriptors) == ["b", "c"]
    db.close()


def test_shipped_descriptors_validate_and_declare_filiation():
    root = Path(__file__).resolve().parents[1] / "config" / "sources"
    descriptors = []
    for path in sorted(root.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        descriptors.append(SourceDescriptor(**raw))
    validate_descriptor_catalog(descriptors)

    by_id = {d.id: d for d in descriptors}
    assert "gallica_bnf" in by_id["gallica"].aliases
    assert "la_contemporaine" in by_id["la_contemporaine_argonnaute"].aliases
    assert "paris_en_images" in by_id["paris_musees"].aliases
    assert "pechelbronn_petrole" in by_id["musee_petrole_pechelbronn"].aliases
    assert "musee_francais_du_petrole" in by_id["musee_petrole_pechelbronn"].aliases
    for source_id in ("gallica_agences_photos", "gallica_estampes_affiches", "gallica_presse"):
        assert by_id[source_id].profile_of == "gallica"
    assert by_id["wikimedia_commons_photos"].profile_of == "wikimedia"
    assert resolve_source_identity(descriptors, "gallica_presse").root_id == "gallica"
