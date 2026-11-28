# Source — Gallica (BnF) : presse au niveau fascicule/article

> Descripteur : `config/sources/gallica_presse_articles.yaml`
> Connecteur : `src/mnemosyne/sources/gallica_presse_articles.py`
> Tests : `tests/test_gallica_presse_articles.py`
> Identifiant de source : `gallica_presse_articles`

## Objectif

Cette source sert le **Résolveur** pour les phrases qui demandent une **coupure
de presse** précise (un article daté), là où le connecteur `gallica` générique ne
renvoie que des **titres de périodiques** (Gallica aplatit les fascicules en
« publication en série imprimée »). Couverture visée : la conclusion de la vidéo
Citroën — la faillite et le **départ d'André Citroën** en 1935, puis la **reprise
par Michelin/Lazard** (usine du quai de Grenelle/Javel, obus, « complot » de la
reprise). Exemples de coupures réelles visées :

- « La Révolution prolétarienne », 10 mars 1934, « Un nouvel avatar de Citroën » ;
- numéros 1935 sur la faillite / le départ d'André Citroën (Le Figaro, Le Temps,
  L'Officiel de l'automobile).

Le but diffère des sources photo : on ne cherche pas une photographie du sujet,
mais **la page d'un numéro de journal** qui en parle, avec sa date et son titre.

## Chaîne de résolution (API officielle uniquement)

Tout est **programmatique** — aucun scraping HTML (`protocol: sru`).

1. **Découverte du périodique — SRU** (`https://gallica.bnf.fr/SRU`, Dublin
   Core), restreint au type documentaire « fascicule »
   (`dc.type all "fascicule"`, surchargeable via `extra.doc_type`) et à la
   période demandée (`dc.date`). On extrait l'ARK du périodique
   (`…/ark:/12148/cb…/date`).
2. **Énumération des numéros — service officiel**
   (`https://gallica.bnf.fr/services/Issues?ark=<ark>/date&date=<année>`) : renvoie
   en XML l'ARK de chaque fascicule (`ark:/12148/bpt6k…`) et sa date.
3. **Localisation de l'article — OCR page à page**
   (`…/<ark>/fN.texteBrut`, bornée par le manifeste IIIF
   `…/<ark>/manifest.json`) : on retient la première page qui contient un mot-clé
   du sujet.
4. **Image de la page — IIIF**
   (`…/iiif/<ark>/fN/full/full/0/native.jpg`, vignette `…/full/384,/0/native.jpg`)
   avec le titre du périodique et la date (`date_text` ISO, `year`).

Chaque résultat est normalisé en `Asset` à la frontière du connecteur : la forme
brute de Gallica ne fuit jamais.

### Surcharges utiles

- `search(query, ark="ark:/12148/cb…")` (ou `arks`, ou `extra.periodicals`) :
  court-circuite l'étape 1 (SRU) et énumère directement les numéros du périodique
  fourni — utile quand l'ARK est connu.
- `extra.doc_type` : change le type documentaire SRU (défaut `fascicule`).
- `extra.year` / `filters["year"]` : force l'année (sinon extraite de la requête).

## Droits

`license: varies` — la licence est décidée au niveau de l'`Asset` ; vérifier les
droits sur la fiche Gallica (domaine public / sous licence).

## État d'accès (constat 2026-11-08)

`gallica.bnf.fr` renvoie **HTTP 403** (page de blocage WAF Cloudflare) depuis
l'IP d'exécution de l'agent — même blocage **infrastructurel (IP/ASN)** que les
sources sœurs `gallica`, `gallica_agences_photos` et `gallica_estampes_affiches`
(voir `docs/SOURCES.md`, section « Sources dégradées »). Le connecteur frappe bien
l'API officielle ; **aucun contournement d'anti-bot**. Les formats des nouveaux
endpoints (`services/Issues`, manifeste IIIF, `texteBrut`) ne sont donc pas
vérifiables en direct depuis cette IP ; le parsing est défensif et la source est
laissée **active**, à réévaluer depuis une IP de production (ADR #15).

## Tests

`tests/test_gallica_presse_articles.py` couvre, entièrement hors ligne (fake HTTP
routé par URL) : localisation d'une page par OCR, paramètres SRU (type + année +
sujet), paramètres du service des numéros, court-circuit par ARK explicite, page
absente / numéro sans pages / aucun numéro / SRU malformé (→ liste vide), et
surcharge `doc_type`.
