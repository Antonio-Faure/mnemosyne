# Source Gallica Presse — connecteur fascicules & pages (niveau article/OCR)

Statut : **connecteur actif** (`gallica_presse_fascicules`), construit **sans
scraping HTML ni contournement d'anti-bot**, sur deux accès **programmatiques
officiels** de Gallica (BnF) : le SRU Dublin Core (découverte) et le service
« Recherche dans le document » (descente page/OCR). Source **sœur PRESSE** des
connecteurs `gallica` (métadonnées génériques), `gallica_agences_photos`
(photo) et `gallica_estampes_affiches` (estampe/affiche).

## Le trou de couverture visé

Phrase déclencheuse : « Un plan de remboursement des dettes était mis en
place » — liquidation judiciaire de Citroën le 21 décembre 1934, concordat /
plan de remboursement avec ~1 500 créanciers, rachat par Michelin, assignation
de la Compagnie Franco-Américaine des Jantes Bois au tribunal de commerce. Le
document attendu est une **coupure de presse française de 1934-1935**.

Le connecteur `gallica` générique ne suffit pas : il interroge le SRU et ne
remonte, pour la presse, que la notice de **TITRE / collection** du périodique.
Une requête de contenu `gallica all "Citroën liquidation"` renvoie ainsi le run
« L'Éveil ouvrier » 1934-1939 (`ark:/12148/cb327716304/date`, 1764 vues) **sans
exposer le fascicule/page daté** où « Citroën » apparaît ; même le filtre
`dc.type all "fascicule"` ne donne que le titre du journal, ni l'issue ni la
page. D'où cette spécialisation qui **descend au niveau du fascicule / de la
page** (date + ARK de vue + extrait OCR).

## L'institution

Bibliothèque nationale de France (BnF), via **Gallica**, sa bibliothèque
numérique. Les périodiques numérisés (presse quotidienne et périodique,
1800-1950) y sont exposés en IIIF et indexés en **plein texte OCR**.

## Accès constatés

| Canal | Constat | Usage |
|---|---|---|
| SRU Dublin Core `https://gallica.bnf.fr/SRU` | API officielle (`searchRetrieve`), renvoie des fiches DC | **canal retenu** — découverte des runs de périodiques (restriction `dc.type all "fascicule"`) |
| « Recherche dans le document » `https://gallica.bnf.fr/services/Recherche` | plein texte OCR d'un run ; renvoie les pages où le terme apparaît (`num`, `titre`, `intitule`, `legende` = extrait, `lien` = vue) | **canal retenu** — descente page/OCR par run |
| IIIF `https://gallica.bnf.fr/iiif/<ark>/<folio>/…` | dérivés image/vignette d'une vue | URLs exposées sur l'`Asset`, **aucune copie** |
| Pages HTML | lecture de pages = scraping **interdit** | jamais utilisé |

Constat 2026-11-08 : `gallica.bnf.fr` renvoie **HTTP 403** (page WAF
Cloudflare) depuis l'IP d'exécution de l'agent — même blocage **IP/ASN** que
`gallica` et ses sœurs. Le connecteur frappe bien les API officielles ; le 403
n'est pas un bug de chemin. Source laissée **active**, à réévaluer depuis une IP
de production (ADR #15) — voir `docs/SOURCES.md`, section « Sources dégradées ».

## Modèle d'accès du connecteur (`protocol: sru`)

Deux temps, tous deux sur accès officiels :

1. **Découverte des runs** — `GET /SRU?operation=searchRetrieve&query=(gallica
   all "<q>") and (dc.type all "<doc_type>")`. On lit l'ark de run
   (`ark:/12148/<id>[/date]`) et le titre de chaque périodique. Le type
   documentaire est surchargeable via `descriptor.extra["doc_type"]` (défaut
   `fascicule`) ; le nombre de runs explorés est borné par
   `descriptor.extra["max_runs"]` (défaut 5).
2. **Descente page / OCR** — pour chaque run, `GET /services/Recherche?query=<q>
   &url=<run_ark>&page=1`. Chaque `<resultat>` (une page où le terme apparaît)
   donne le folio, l'ARK de vue (`ark:/12148/…/f<n>`) et l'extrait OCR
   (`legende`).

Si aucune page n'est trouvée pour un run pertinent, une fiche **coarse** du run
est renvoyée (niveau fascicule-collection), marquée `extra.niveau = "fascicule"`
— les pages portent `extra.niveau = "page"`.

## Normalisation vers `Asset`

| Champ `Asset` | Source |
|---|---|
| `title` | titre du journal, complété par le titre de rubrique (`titre`) si distinct |
| `description` / `extra.ocr_extrait` | extrait OCR normalisé (`legende`) |
| `date_text` / `year` | date éditoriale détectée (« 21 décembre 1934 ») sinon date du run |
| `page_url` | vue Gallica (`…/f<n>`) |
| `image_url` / `thumbnail_url` | dérivés IIIF `full/full` et `full/384,` |
| `iiif_id` | ark de vue avec folio (`ark:/12148/…/f<n>`) |
| `rights` / `license` | droits du run sinon descripteur ; licence décidée par `Asset` |
| `tags` | `presse:fascicule` |
| `extra` | `source`, `niveau`, `journal`, `fascicule_ark`, `ocr_extrait`, `page` |

La forme brute de Gallica (SRU / `<resultat>`) **ne fuit jamais** au-delà du
connecteur.

## Limites honnêtes

- Le contrat XML exact de `/services/Recherche` (balises `resultat` / `legende`
  / `lien` / `num` / `titre`) **n'a pas pu être vérifié en direct** depuis le
  bac à sable : l'hôte renvoie 403 (WAF) à l'IP de l'agent **et** à `fetch_url`.
  Le parsing est donc **défensif** (tolère un XML inattendu : run ignoré, aucune
  page) et l'étape SRU — elle documentée et vérifiée — reste le socle. À
  revalider depuis une IP non bloquée.
- « Recherche dans le document » ne pagine pas au-delà de la première page
  (`page=1`) ; la borne de résultats par run est portée par `limit`.

## Tests

`tests/test_gallica_presse_fascicules.py` (hors ligne, `FakeHttp` routant SRU et
`/services/Recherche`) vérifie : descente au niveau page (titre, date, année,
`page_url`, dérivés IIIF, `iiif_id`, extrait OCR, `extra.niveau = "page"`), la
restriction SRU `dc.type all "fascicule"`, l'appel « Recherche dans le
document » avec le bon ark de run, la surcharge `doc_type`, l'ajout d'une
rubrique au titre, l'ignorance des runs sans ark, la survie à un XML malformé,
le repli coarse (niveau fascicule) et `limit=0`.

## Références

- SRU Gallica : <https://gallica.bnf.fr/SRU>
- API IIIF Gallica : <https://iiif.bnf.fr/>
