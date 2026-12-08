"""Musée des Arts et Métiers (Cnam) — collections techniques (BLOQUÉE, garde-fou).

The museum's online collection portal (``collections.arts-et-metiers.net``) is a
React single-page app backed by a CollectiveAccess / CollectionConnection JSON
API:

* search: ``POST https://collections.arts-et-metiers.net/ccProxy.ashx`` with a
  JSON body::

    {"action":"get","command":"search",
     "query":"and(recordtype=objects;*=TERME)",
     "range":"1-N","fields":"*","responseformat":"json"}

* image: ``https://collections.arts-et-metiers.net/ccImageProxy.ashx?filename=/<image>&width=<W>``;
* notice: ``https://collections.arts-et-metiers.net?id=<objectnumber>``.

It genuinely covers the gap this source was requested for (e.g. ``*=chevrons``
returns engraved chevron gears such as ``00675-0000-``). **But the portal's
terms of service forbid automated extraction.** Section 3 states, verbatim that
"l'exploration ou l'extraction automatique par tout moyen de contenus ou données
du Site est interdite" and "l'emploi de robots, programmes permettant
l'extraction directe de données … demeure strictement interdite". Citation with
source + link + copyright is allowed (section 1.2) but does not lift the ban on
automated extraction.

A written authorization request was therefore sent to ``musee-doc@cnam.fr`` on
2026-12-08 (operator-validated). Until a written "yes" arrives this connector is
a **deliberate guard, not a scraper**: :meth:`search` performs *no* network call
and raises :class:`SourceAwaitingAuthorizationError`, so nothing can silently
hit the portal. The descriptor is also ``enabled: false``, so ``Engine.search``
never selects it. When authorization is granted, the body of :meth:`search`
becomes the ccProxy call documented above and the descriptor flips to
``enabled: true``; a formal refusal archives the source (CGU) instead.

Provider shape (once unblocked) would be normalized here into :class:`Asset`;
no provider field is ever allowed to leak past this boundary.
"""

from __future__ import annotations

from typing import Any

from mnemosyne.connectors.base import Connector
from mnemosyne.models import Asset


class SourceAwaitingAuthorizationError(RuntimeError):
    """Raised when a blocked-by-CGU source is queried before written consent."""


#: human-readable reason reused by the guard and its tests
BLOCK_REASON = (
    "musee_arts_metiers : accès bloqué par la CGU du portail des collections "
    "(section 3 — exploration/extraction automatique et robots interdits). "
    "Autorisation écrite demandée à musee-doc@cnam.fr le 2026-12-08, en attente. "
    "Aucune requête réseau n'est émise tant que la réponse n'est pas arrivée."
)


class MuseeArtsMetiersConnector(Connector):
    """Inactive guard for a source blocked by the portal's terms of service.

    This class intentionally does **not** implement the ccProxy request yet. It
    exists so the source is wired into the catalog (descriptor + connector +
    test) and so that any accidental call is refused loudly instead of scraping
    against the site's written prohibition. See the module docstring for the
    documented API to implement once written authorization is received.
    """

    async def search(
        self, query: str, limit: int = 20, **filters: Any
    ) -> list[Asset]:
        # No network: the CGU forbid automated extraction until we hold written
        # consent. Fail loudly so a misconfiguration can never become a scrape.
        raise SourceAwaitingAuthorizationError(BLOCK_REASON)
