# Cité de l'architecture et du patrimoine — Centre d'archives d'architecture contemporaine (CAPA)

Statut : source **`capa_cite_architecture`** déclarée dans le catalogue,
**désactivée** (`enabled: false`, droits restrictifs) ; connecteur **seed-only
IIIF** livré (tâche #691). Aucun scraping HTML, aucun contournement du défi
Anubis.

## L'institution et le catalogue

Cité de l'architecture et du patrimoine — Centre d'archives d'architecture
contemporaine (CAPA), 3 bd Ney, 75018 Paris. Portail :
`https://archiwebture.citedelarchitecture.fr`.

Plateforme **Ligeo-Archives / Boscop** (visionneuse Monocle, IIIF), ARK NAAN
**43435**. Le plan du site ne mentionne ni API, ni IIIF, ni OAI, ni RSS, ni
export ; il n'existe pas de Collection IIIF ni d'API JSON (`/api/`,
`/api/v1/`, `/api/search`, `/rest/`, `/iiif/collection`, `/manifest/<ark>` →
404).

## Matrice d'accès (vérifiée par l'agent navigateur, 2026-10)

| Canal | Constat | Usage dans le connecteur |
|---|---|---|
| Manifeste IIIF Presentation **v2** : `GET /ark:/43435/<ark>/manifest` | **ouvert**, sans Anubis (JSON stable) ; `label` = cote, `related` = URL de la fiche, `metadata` aux clés variables selon le fonds, `ligeoReUseProfil.content`, `sequences[0].canvases[]` (1 canvas par document numérisé, `ligeoRestrictedAccess`, `ligeoPermalink`, service IIIF Image `@id`) | **seule source de données** |
| IIIF Image API **v3** : `<service>/info.json`, `<service>/full/max/0/default.jpg`, `<service>/square/200,/0/default.jpg` | **ouvert**, sans Anubis (séparateur point pour les ARK composés) | `image_url` / `thumbnail_url` en **affichage direct** (lien), jamais de copie |
| Chemins HTML : recherche, résultats, fiches, sitemap, `/archive/oai`, `…/iiif/search` de contenu | défi **Anubis 1.24** pour le bot ; `robots.txt` : `Crawl-delay 5`, `Disallow` sur `/data/`, `/img/`, `/archive/*/view:*` et les URL de recherche / résultats avec query string | **non utilisés** (pas de scraping, pas de contournement) |
| OAI-PMH (`/archive/oai?verb=Identify`, `ListRecords`, …) | 200 XML `<error code="badArgument">Configuration OAI introuvable</error>` ou défi Anubis ; `&config=archives`, `/oai`, `/oai-pmh` → 404 | impasse |
| API JSON / Collection IIIF / export | 404 ; sitemap ≈ 6,4 ko de pages statiques | inexistant |

Un **ARK non numérisé** répond sur la même URL de manifeste une page de fiche
(JSON absent) : le connecteur l'écarte (aucun canvas → aucun résultat, aucune
erreur).

## Volumétrie

- recherche « Hennebique » : **13 335** réponses, dont **12 760** dans le fonds
  Bétons armés Hennebique (code fonds `FRAPN02_BAH`) ;
- recherche « Archives » : **213 812** réponses dans **50 inventaires**.

Ces chiffres proviennent du parcours visiteur (non accessible
programmatiquement) : ils cadrent le fonds, pas la couverture du connecteur.

## Décision : connecteur seed-only IIIF

Aucune recherche programmatique n'est accessible (Anubis + `robots.txt`
`Disallow` sur les query strings ; OAI-PMH en impasse ; pas d'API JSON). Par
application des règles du projet — **pas de scraper HTML sans autorisation
écrite**, **pas de contournement d'anti-bot** — le connecteur
`src/mnemosyne/sources/capa_cite_architecture.py` résout uniquement les **ARK
curatés dans `config/sources/capa_cite_architecture.yaml`** (`seeds`) via les
manifestes IIIF ouverts ; chaque canvas non restreint devient un `Asset`
(`image_url`, `thumbnail_url`, `iiif_id`, `page_url`, `extra` : ark, cote,
fonds, fiche, attribution, métadonnées, profil de réutilisation).

Seeds initiaux (vérifiés numérisés) : `725077` (BAH 6-C-042), `725081`,
`725082`, `725091`, `1026780.1026781` (76 IFA 2907/42). La couverture se
limite donc à ces ARK tant qu'aucun accès à la recherche n'est accordé.

## Droits

**Verdict : `restricted`.** Fonds majoritairement privés (droits de tiers) :
réutilisation libre seulement si l'auteur est mort depuis plus de 70 ans, sinon
**autorisation de l'ayant droit**. **Citation obligatoire** : cote + intitulé
exact du fonds + mentions de la fiche du fonds. Conditions de reproduction et
de réutilisation :
`https://archiwebture.citedelarchitecture.fr/n/conditions-de-reproduction-et-de-reutilisation/n:177`
(reprises dans `ligeoReUseProfil.content` ; le manifeste ne porte aucun champ
`license`).

Le connecteur n'expose que les **métadonnées** et des **liens** vers le service
IIIF de l'institution (affichage direct, vignette) : **aucune copie ni
ré-hébergement**. Contact : `centredarchives@citedelarchitecture.fr`.

## Constat SOVAC (trou de couverture 1919-1930)

La source **ne comble pas le trou SOVAC en images**. Le parcours visiteur
« SOVAC » remonte **2 fiches** (doublons), **0 image** (« Il n'y a pas de
document numérisé pour ce projet ») :

| Cote | Intitulé | ARK | Numérisation |
|---|---|---|---|
| BAH-12-1930-41398 | « Bâtiment pour la SOVAC, rue Newton, Paris 16e » (1930, Georges Wybo, architecte ; commanditaire SOVAC / Société pour le développement de la vente à crédit) | 43435/789942 | **aucune** (fiche seule) |
| 76 IFA 2302/10 | « Terrasse, n.d. (n° d'affaire 105580) : écrit. » | 43435/637297.789944 | **aucune** (fiche seule) |

Les deux ARK ne renvoient pas de manifeste IIIF : ils sont documentés dans
`notes` et `extra.sovac_gap` mais **pas** dans `seeds`. FranceArchives confirme
ces cotes et pointe vers l'ARK 789942. Les résolutions liées retesteront avec
la méta API à jour : la réponse honnête est « notices existantes, 0 image ».

## Activation

`enabled: false` conformément à `docs/SOURCES.md` : « Les sources dont la
licence est restrictive (… non commerciale, tous droits réservés, licence
inconnue) sont désactivées en attendant que la politique du projet les
autorise ». L'activation est un changement d'une ligne dans le descripteur si
l'opérateur autorise l'affichage (métadonnées + vignette en lien direct,
citation obligatoire).

## Prochaine étape

Demander à l'institution, par e-mail officiel
(`centredarchives@citedelarchitecture.fr`, via l'agent navigateur), un accès
programmatique à la recherche (API, OAI-PMH, liste d'ARK ou autorisation de lire
les pages publiques). En cas d'accord écrit : ajouter les ARK ou le canal
autorisé au descripteur, sans jamais contourner Anubis.

## Fichiers

- `config/sources/capa_cite_architecture.yaml` — descripteur (seeds, droits,
  `extra.sovac_gap`) ;
- `src/mnemosyne/sources/capa_cite_architecture.py` — connecteur
  `CapaCiteArchitectureConnector` ;
- `src/mnemosyne/sources/__init__.py` — enregistrement ;
- `tests/test_capa_cite_architecture.py` — tests mockés hors ligne ;
- `docs/SOURCES.md` — ligne dans le tableau des sources désactivées.
