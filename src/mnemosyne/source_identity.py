"""Canonical source identity resolved from catalog descriptors.

Aliases and profile filiation live only in the descriptors passed by the
caller: there is no global alias table and no name-similarity heuristic.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from mnemosyne.models import SourceDescriptor

_WORKAROUND_SUFFIXES = ("_browser", "_fetch", "_proxy", "_mirror")


class SourceIdentityError(ValueError):
    """A source id or descriptor catalog violates the identity contract."""


@dataclass(frozen=True)
class SourceIdentity:
    canonical_id: str
    root_id: str
    relation: str
    descriptor: SourceDescriptor | None = None


def _normalize(raw_id: str | None) -> str:
    return str(raw_id or "").strip().lower()


def _indexes(
    descriptors: Iterable[SourceDescriptor],
) -> tuple[dict[str, SourceDescriptor], dict[str, SourceDescriptor]]:
    by_id: dict[str, SourceDescriptor] = {}
    by_alias: dict[str, SourceDescriptor] = {}
    for descriptor in descriptors:
        source_id = _normalize(descriptor.id)
        if source_id:
            by_id[source_id] = descriptor
        for alias in descriptor.aliases:
            normalized = _normalize(alias)
            if normalized:
                by_alias[normalized] = descriptor
    return by_id, by_alias


def _lookup(
    raw_id: str,
    by_id: dict[str, SourceDescriptor],
    by_alias: dict[str, SourceDescriptor],
) -> SourceDescriptor | None:
    return by_id.get(raw_id) or by_alias.get(raw_id)


def _parent_id(
    descriptor: SourceDescriptor,
    by_id: dict[str, SourceDescriptor],
    by_alias: dict[str, SourceDescriptor],
) -> str | None:
    if not descriptor.profile_of:
        return None
    parent = _lookup(_normalize(descriptor.profile_of), by_id, by_alias)
    if parent is None:
        raise SourceIdentityError(
            f"source {descriptor.id!r}: profile_of {descriptor.profile_of!r} introuvable"
        )
    return _normalize(parent.id)


def _root_id(
    descriptor: SourceDescriptor,
    by_id: dict[str, SourceDescriptor],
    by_alias: dict[str, SourceDescriptor],
) -> str:
    seen: set[str] = set()
    current = descriptor
    while current.profile_of:
        current_id = _normalize(current.id)
        if current_id in seen:
            raise SourceIdentityError(f"cycle profile_of détecté autour de {current.id!r}")
        seen.add(current_id)
        parent_id = _parent_id(current, by_id, by_alias)
        assert parent_id is not None
        parent = by_id.get(parent_id)
        if parent is None:
            raise SourceIdentityError(f"profile_of {current.profile_of!r} introuvable")
        current = parent
    return _normalize(current.id)


def resolve_source_identity(
    descriptors: Iterable[SourceDescriptor], raw_id: str
) -> SourceIdentity:
    """Resolve an exact id or a declared alias; never guess from names."""
    by_id, by_alias = _indexes(descriptors)
    normalized = _normalize(raw_id)
    if not normalized:
        return SourceIdentity(canonical_id="", root_id="", relation="unknown")
    if normalized in by_id:
        descriptor = by_id[normalized]
        return SourceIdentity(
            canonical_id=_normalize(descriptor.id),
            root_id=_root_id(descriptor, by_id, by_alias),
            relation="exact",
            descriptor=descriptor,
        )
    if normalized in by_alias:
        descriptor = by_alias[normalized]
        return SourceIdentity(
            canonical_id=_normalize(descriptor.id),
            root_id=_root_id(descriptor, by_id, by_alias),
            relation="alias",
            descriptor=descriptor,
        )
    return SourceIdentity(canonical_id=normalized, root_id=normalized, relation="unknown")


def is_workaround_source_id(source_id: str | None) -> bool:
    """Reject ids designating a browser/fetch/proxy/mirror workaround."""
    value = _normalize(source_id)
    return bool(value) and value.endswith(_WORKAROUND_SUFFIXES)


def _require_specialisation(source_id: str, specialisation: bool, reason: str) -> None:
    if not specialisation:
        raise SourceIdentityError(
            f"source {source_id!r}: une spécialisation exige specialisation=True"
        )
    if not str(reason or "").strip():
        raise SourceIdentityError(
            f"source {source_id!r}: une spécialisation exige une justification (reason)"
        )


def _resolve_parent(
    descriptors: list[SourceDescriptor],
    raw_parent: str,
    source_id: str,
) -> SourceIdentity:
    parent = resolve_source_identity(descriptors, raw_parent)
    if parent.descriptor is None:
        raise SourceIdentityError(
            f"source {source_id!r}: profile_of {raw_parent!r} ne désigne aucune source existante"
        )
    return parent


def validate_source_request(
    descriptors: Iterable[SourceDescriptor],
    raw_id: str,
    *,
    profile_of: str | None = None,
    specialisation: bool = False,
    reason: str = "",
) -> SourceIdentity:
    """Validate a source request against the canonical descriptor catalog."""
    descriptor_list = list(descriptors)
    normalized = _normalize(raw_id)
    if not normalized:
        raise SourceIdentityError("source_id manquant")
    if is_workaround_source_id(normalized):
        raise SourceIdentityError(
            f"identifiant de source refusé {raw_id!r}: une source n'est pas un "
            "navigateur, un fetch, un proxy ou un miroir de récupération d'images."
        )

    identity = resolve_source_identity(descriptor_list, normalized)
    by_id, by_alias = _indexes(descriptor_list)

    if identity.descriptor is not None:
        if profile_of is None:
            return identity
        _require_specialisation(normalized, specialisation, reason)
        parent = _resolve_parent(descriptor_list, profile_of, normalized)
        expected_parent = None
        if identity.descriptor.profile_of:
            expected = _lookup(
                _normalize(identity.descriptor.profile_of), by_id, by_alias
            )
            expected_parent = _normalize(expected.id) if expected else None
        if expected_parent != parent.canonical_id:
            raise SourceIdentityError(
                f"source {raw_id!r} déjà existante sous {identity.canonical_id!r}: "
                f"profile_of {profile_of!r} incompatible"
            )
        return identity

    # Find the closest existing id or alias used as a prefix (`<existing>_...`).
    candidates: list[SourceDescriptor] = []
    prefixes: list[tuple[str, SourceDescriptor]] = []
    for descriptor in descriptor_list:
        names = [(_normalize(descriptor.id), descriptor)]
        names.extend((_normalize(alias), descriptor) for alias in descriptor.aliases)
        for name, owner in names:
            if name and normalized.startswith(f"{name}_"):
                prefixes.append((name, owner))
    if prefixes:
        longest = max(len(name) for name, _ in prefixes)
        seen_ids: set[str] = set()
        for name, owner in sorted(prefixes, key=lambda item: len(item[0]), reverse=True):
            if len(name) != longest:
                continue
            if _normalize(owner.id) in seen_ids:
                continue
            seen_ids.add(_normalize(owner.id))
            candidates.append(owner)

    parent_identity: SourceIdentity | None = None
    if profile_of is not None:
        parent_identity = _resolve_parent(descriptor_list, profile_of, normalized)

    if candidates:
        existing = candidates[0]
        existing_id = _normalize(existing.id)
        existing_root = _root_id(existing, by_id, by_alias)
        if profile_of is None:
            raise SourceIdentityError(
                f"source {raw_id!r} inconnue mais proche de la source existante "
                f"{existing_id!r} (racine {existing_root!r}) : utilise {existing_id!r} "
                f"ou déclare profile_of={existing_root!r} avec specialisation=True "
                "et une justification de différence de profil"
            )
        _require_specialisation(normalized, specialisation, reason)
        assert parent_identity is not None
        allowed = {existing_id, existing_root}
        if parent_identity.canonical_id not in allowed:
            raise SourceIdentityError(
                f"source {raw_id!r} inconnue mais proche de la source existante "
                f"{existing_id!r} (racine {existing_root!r}) : profile_of "
                f"{profile_of!r} ne correspond pas à cette source"
            )
        return SourceIdentity(
            canonical_id=normalized,
            root_id=parent_identity.root_id,
            relation="profile",
            descriptor=None,
        )

    if profile_of is None:
        return SourceIdentity(
            canonical_id=normalized, root_id=normalized, relation="unknown"
        )

    _require_specialisation(normalized, specialisation, reason)
    assert parent_identity is not None
    return SourceIdentity(
        canonical_id=normalized,
        root_id=parent_identity.root_id,
        relation="profile",
        descriptor=None,
    )


def validate_descriptor_catalog(descriptors: Iterable[SourceDescriptor]) -> None:
    """Validate unique ids, aliases and acyclic profile_of filiation."""
    descriptor_list = list(descriptors)

    ids: set[str] = set()
    for descriptor in descriptor_list:
        source_id = _normalize(descriptor.id)
        if not source_id:
            raise SourceIdentityError("descripteur sans id")
        if source_id in ids:
            raise SourceIdentityError(f"id de source dupliqué: {descriptor.id!r}")
        ids.add(source_id)

    aliases: dict[str, str] = {}
    for descriptor in descriptor_list:
        owner = _normalize(descriptor.id)
        seen_in_descriptor: set[str] = set()
        for alias in descriptor.aliases:
            normalized = _normalize(alias)
            if not normalized:
                raise SourceIdentityError(f"source {owner!r}: alias vide")
            if normalized == owner:
                raise SourceIdentityError(
                    f"source {owner!r}: alias {alias!r} égal à son propre id"
                )
            if normalized in ids:
                raise SourceIdentityError(
                    f"source {owner!r}: alias {alias!r} égal à un id de source"
                )
            if normalized in seen_in_descriptor:
                raise SourceIdentityError(
                    f"source {owner!r}: alias {alias!r} dupliqué dans le descripteur"
                )
            seen_in_descriptor.add(normalized)
            if normalized in aliases and aliases[normalized] != owner:
                raise SourceIdentityError(
                    f"alias {alias!r} déclaré par {aliases[normalized]!r} et {owner!r}"
                )
            aliases[normalized] = owner

    by_id = {_normalize(d.id): d for d in descriptor_list}
    by_alias = {alias: by_id[owner] for alias, owner in aliases.items()}
    for descriptor in descriptor_list:
        if descriptor.profile_of:
            parent = _lookup(_normalize(descriptor.profile_of), by_id, by_alias)
            if parent is None:
                raise SourceIdentityError(
                    f"source {descriptor.id!r}: profile_of "
                    f"{descriptor.profile_of!r} introuvable"
                )
            _root_id(descriptor, by_id, by_alias)


def filter_valid_descriptors(
    descriptors: Iterable[SourceDescriptor],
) -> tuple[list[SourceDescriptor], list[tuple[SourceDescriptor, str]]]:
    """Return valid descriptors plus the rejected ones with an error message.

    Used by catalog loading so one conflicting descriptor cannot crash the
    heartbeat or hide unrelated valid sources.
    """
    candidates = list(descriptors)
    rejected: list[tuple[SourceDescriptor, str]] = []

    def drop(descriptor: SourceDescriptor, message: str) -> None:
        rejected.append((descriptor, message))
        if descriptor in candidates:
            candidates.remove(descriptor)

    # Duplicate ids: keep the first one in load order.
    seen_ids: set[str] = set()
    for descriptor in list(candidates):
        source_id = _normalize(descriptor.id)
        if source_id in seen_ids:
            drop(descriptor, f"id de source dupliqué: {descriptor.id!r}")
        else:
            seen_ids.add(source_id)

    # Alias equal to an id or duplicated across descriptors/in one descriptor.
    all_ids = {_normalize(d.id) for d in candidates}
    alias_owners: dict[str, list[SourceDescriptor]] = {}
    for descriptor in list(candidates):
        with_errors = False
        local_seen: set[str] = set()
        normalized_aliases: list[str] = []
        for alias in descriptor.aliases:
            normalized = _normalize(alias)
            if not normalized:
                with_errors = True
            elif normalized == _normalize(descriptor.id) or normalized in all_ids:
                with_errors = True
            elif normalized in local_seen:
                with_errors = True
            local_seen.add(normalized)
            normalized_aliases.append(normalized)
        if with_errors:
            drop(
                descriptor,
                f"source {descriptor.id!r}: alias invalide (vide, dupliqué ou égal à un id)",
            )
            continue
        for normalized in normalized_aliases:
            alias_owners.setdefault(normalized, []).append(descriptor)
    for alias, owners in alias_owners.items():
        if len(owners) > 1:
            for descriptor in owners:
                if descriptor in candidates:
                    drop(descriptor, f"alias {alias!r} déclaré par plusieurs descripteurs")

    # profile_of must reference a remaining descriptor without cycles; dropping a
    # parent can invalidate children, so iterate until stable.
    while True:
        changed = False
        by_id = {_normalize(d.id): d for d in candidates}
        by_alias = {
            _normalize(alias): d for d in candidates for alias in d.aliases
        }
        for descriptor in list(candidates):
            if not descriptor.profile_of:
                continue
            parent = _lookup(_normalize(descriptor.profile_of), by_id, by_alias)
            if parent is None:
                drop(
                    descriptor,
                    f"source {descriptor.id!r}: profile_of "
                    f"{descriptor.profile_of!r} introuvable",
                )
                changed = True
                continue
            try:
                _root_id(descriptor, by_id, by_alias)
            except SourceIdentityError as exc:
                drop(descriptor, str(exc))
                changed = True
        if not changed:
            break

    return candidates, rejected
