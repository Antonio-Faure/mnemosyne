# Source `bibliotheque_forney` — Bibliothèque Forney (Ville de Paris)

Fiche de la source `bibliotheque_forney` : affiches publicitaires de la
Bibliothèque Forney, 1 rue du Figuier, 75004 Paris — Bibliothèques spécialisées
et patrimoniales de la Ville de Paris.

- **Statut** : connecteur actif (`protocol: rest`, `auth: none`)
- **Descripteur** : `config/sources/bibliotheque_forney.yaml`
- **Connecteur** : `src/mnemosyne/sources/bibliotheque_forney.py`
- **Tests** : `tests/test_bibliotheque_forney.py` (hors ligne, HTTP simulé)
- **ARK** : `ark:/73873/...` (NAAN 73873, Ville de Paris)
- **Endpoints vérifiés en direct le 2026-12-17** par l'agent navigateur (aucune
  authentification). L'agent codeur, derrière son proxy, a reçu un 502 sur
  `/in/rest/searchSVC/...` : les tests rejouent donc les réponses documentées
  sans sortie réseau.

## Accès constatés

| Accès | Chemin | État |
|---|---|---|
| Recherche (voie principale) | `GET /in/rest/searchSVC/jsonp/geoquery?query=<CCL>&qtype=ccl&pageSize=20&pageNo=1&gen=2&addSearchRestrictions=true&updateHistory=false&facets=true&fl=*,score&order=score_DESC&callback=cb` | **utilisé** — JSONP public (`cb({...})`, ou `fn(` sans `callback`) |
| Vignette | `GET /in/rest/Thumb/image?id=<id>` | **utilisé** — 200 `image/jpg` ; aucun autre paramètre (sinon 400) |
| Visionneuse (image + OCR) | `GET /in/imageReader.xhtml?id=<id>&ark=/ark:/<ark_s>` | **utilisé** — le corps contient `var pictureList = [ ... ];` ; chaque page porte `hiResimage` (ex. `/in/dz/thumb/512/e70/65d/913/56854-5.jpg`), `thumb`, `deepZoomManifest`, `ocrAvailable`, `pagination`, `pageTitle` |
| Sommaire | `GET /in/rest/KUModelSVC/TOC?id=<id>&includeGalleryImages=false` | **utilisé** (méthode `toc`) — sections `imageLink`, `pagination`, `page`, `position`, `thumb` |
| OAI-PMH | `GET /in/rest/oai` | public (documenté, non utilisé par le connecteur) — `Identify` OK, formats `oai_dc`, `oai_dc_syracuse`, `inmedia`, 17 sets dont `NUM:DOC:TYPE:ICONOGRAPHY` |
| API du SPA | `POST /in/rest/api/search` | **jamais appelée** — exige un en-tête `X-InMedia-Authorization` signé serveur (`InvalidSession`) |
| IIIF | `/iiif/2/...`, `/in/iiif/...`, `/in/rest/iiif/...` | **inexistant** — coquille SPA HTML de 760 octets ; `iiif: false`, pas de manifeste |

Aucun scraping HTML : la source n'expose pas d'accès programmatique complet
(pas de IIIF, pas d'API REST documentée), mais le portail publie une **recherche
JSONP** et une **visionneuse** qui délivrent les métadonnées et les URL d'images.
Le connecteur ne lit que ces réponses JSON/JSONP et le tableau `pictureList` de
la visionneuse ; il ne parcourt aucune page de notice (SPA vide côté serveur).

`robots.txt` : `User-agent: *` → `Allow: /` ; quelques robots d'IA nommés
(`GPTBot`, `ClaudeBot`, `CCBot`, `OAI-SearchBot`…) sont en `Disallow: /`. Notre
agent descriptif `mnemosyne-research-bot/1.0 (https://github.com/Antonio-Faure/mnemosyne)`
passe (200). Cadence douce : `rate_limit_per_s: 1.0` (0,5–1 s entre requêtes).

## Requête de recherche

- `query` : syntaxe CCL (`SOVAC`, `Citroën`, `"vente à crédit"`, `id:"p::usmarcdef_0000830484"`,
  `identifier_s:"73873/pf0000830484"`).
- `fq` (Solr, combinés par ` AND `) :
  - défaut du descripteur : `LocalisationLimit_s:FOR AND isDigitized_b:true`
    (catalogue Forney, documents numérisés) ;
  - `posters_only=true` → `+ ZMAT:Poster` (équivalent `documentType_s:Poster`) ;
  - `iconography_only=true` → `+ documentTypeCluster_s:ClusterIconography` ;
  - `date_from` / `date_to` → `DateOfPublication:[1920 TO 1939]` ;
  - `extra_fq` → texte Solr libre ;
  - `fq="..."` → remplace entièrement le filtre (utilisé par `get_item`, qui
    interroge `id:"<id>"`, et par la recherche transversale « tout »).
- ⚠️ Ne pas passer `facetFields` (→ 0 résultat) ; `facets=true` seul renvoie
  `documentTypeCluster_s` et `ZMAT`.
- `order` : `score_DESC` (défaut), `DateOfPublicationSearch_date_ASC|DESC`,
  `SortkeyTitle_ASC|DESC`, `SortkeyAuthor_ASC|DESC`. (`order=date_sort` → 0.)
- Pagination : `pageNo` commence à **1**, `pageSize` ≤ **500** ; le connecteur
  borne à `MAX_PAGES = 10` pages par recherche.

## Champs et normalisation (`Asset`)

| Champ source | Champ `Asset` |
|---|---|
| `id` (`p::usmarcdef_0000830484`, `h::ark:/73873/pf0000553763/1930/n78`) | `source_asset_id` |
| `ark_s` / `identifier_s` (`73873/pf0000830484`) | `extra.ark`, `page_url` = `https://bibliotheques-specialisees.paris.fr/ark:/<ark_s>` |
| `title_display` / `titleFull_display` | `title` |
| `creator_display` | `creator` |
| `DateOfPublication` | `date_text` + `year` |
| `documentType_s` / `ZMAT` (`Poster`, `PeriodicalIssue`, `Image`) | `extra.document_type`, tag `type:<valeur>` |
| `digitizedCopyCallnumber_t` (cote, ex. `AF 220683`, `PER E142`) | `extra.reference_code` |
| `rightsStatement_t` (`DP` / `RSVdP`) | `license` : « domaine public » / « sous droits » |
| `rightsHolder_t` (« Ville de Paris / Bibl. Forney ») | `rights` (`<mention> — <licence>`) |
| `rightsAccessConstraint_s` (`0` sans restriction / `1` restreint) | `extra.access_constraint` |
| `subject_t` | `extra.subjects` |
| `subjectGenre_display` (« Affiches ») | `extra.genre`, tag `genre:affiches` |
| `note_t`, `highlight_cd_pageText` (OCR surligné) | `description`, `extra.ocr_highlight` |
| `parent_t` | `extra.parent` |
| `hiResimage` de `pictureList` (1re page) | `image_url` — **affichage direct**, jamais copiée |
| `/in/rest/Thumb/image?id=<id>` | `thumbnail_url` |
| — | `iiif_id = None`, `extra.iiif = false`, `extra.is_hotlink = true` |

L'`image_url` n'est pas dans la réponse de recherche : le connecteur ouvre la
visionneuse pour les `image_lookups` premiers résultats seulement (défaut **8**,
`extra.image_lookups`), afin de rester à cadence douce. Les autres résultats
gardent leur vignette (le moteur les conserve : la normalisation n'écarte que
les résultats sans image **et** sans vignette). `resolve_images=false` désactive
ces ouvertures de visionneuse.

Une affiche = 1 page ; un numéro de périodique peut compter des dizaines de
pages (ex. `h::ark:/73873/pf0000553763/1930/n78` : 122 pages). `get_pages(id, ark)`
renvoie la liste normalisée des pages (`page`, `hi_res_image`, `thumbnail_url`,
`deep_zoom_manifest`, `ocr_available`, `pagination`, `page_title`, `identifier`,
`copyright`).

## Couverture mesurée (2026-12-17)

| Filtre | Notices Forney |
|---|---|
| `LocalisationLimit_s:FOR` | 475 826 |
| `+ isDigitized_b:true` | 44 791 |
| `+ ZMAT:Poster` | 6 917 |
| `+ documentTypeCluster_s:ClusterIconography` | 24 529 |

| Requête | Forney numérisé | Forney affiches | tout |
|---|---|---|---|
| `SOVAC` | 5 | **0** | 5 |
| `"vente à crédit"` | 224 | 0 | 444 |
| `crédit automobile` | 740 | 0 | 3 691 |
| `Citroën` | 452 | 12 | 1 709 |
| `SOVAC automobile` | 5 | 0 | 5 |
| `Citroën` + `DateOfPublication:[1920 TO 1939]` | — | 2 | — |

### Couverture « SOVAC » : honnête

**Aucune affiche SOVAC dans Forney** (0 sur 6 917 affiches numérisées). Ce qui
existe :

- **5 livraisons** de la revue « Vendre : tout ce qui concerne la vente et la
  publicité » (1930-1931, cote `PER E142`, domaine public) dont l'OCR cite la
  S.O.V.A.C. : `h::ark:/73873/pf0000553763/1930/n78` (n° 78, 1930, 122 pages),
  ainsi que les n° 82, 83, 85 (1930) et 87 (1931). `highlight_cd_pageText`
  permet d'afficher l'extrait OCR.
- **12 affiches Citroën**, dont **2 sur 1920-1939** :
  - « Citroën : [affiche] », 1928, Pierre Louÿs — `p::usmarcdef_0000830484`,
    cote `AF 220683`, `RSVdP` (sous droits, restreint), 1 page ;
  - « Exposition des voitures Citroën : [affiche] », 1925 —
    `p::usmarcdef_0000822974`.
  - Les autres sont plus tardives (`p::usmarcdef_0000837849`, Savignac 1983 ;
    `p::usmarcdef_0000821273`, 2 CV 1960 ; `p::usmarcdef_0000837639`, 1981).

La source ne promet donc pas d'affiche SOVAC : elle documente la publicité
automobile (Citroën) et les périodiques professionnels qui citent la SOVAC.

## Droits et mention de l'institution

- Mention à afficher : **« Ville de Paris / Bibl. Forney »** (`extra.attribution`,
  recopiée depuis `rightsHolder_t`).
- `DP` (domaine public) : téléchargeable selon la page droits, avec mention du
  titre, de l'auteur et de la bibliothèque.
- `RSVdP` (sous droits) : consultation sans téléchargement.
- Page droits : <https://bibliotheques-specialisees.paris.fr/infos-et-services/diffusion-des-images>
  (`extra.rights_page`).
- Aucune copie, aucun hébergement : la source expose l'URL de l'image
  (affichage direct) et renvoie à la fiche pour les droits.

## Tests

`tests/test_bibliotheque_forney.py` (hors ligne) couvre : `parse_jsonp`
(`cb(...)`, `fn(...)`, JSON nu), `build_fq` (défaut, affiches, dates, `fq`
d'override), les URL (`record_url`, `thumb_url`, `image_reader_url`), la requête
JSONP documentée (tous les paramètres), la normalisation d'une affiche et d'un
numéro de périodique, le plafond `image_lookups`, `resolve_images=false`, la
pagination `pageNo`, `count` sur les comptages mesurés ci-dessus, `get_item`
(sans le filtre catalogue), `get_pages`, `parse_picture_list` (littéral JS non
strict, corps sans visionneuse), `toc`, et le descripteur YAML.
