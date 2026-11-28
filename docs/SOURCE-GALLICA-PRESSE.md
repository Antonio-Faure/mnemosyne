# Source Gallica (BnF) — Presse (fascicules et articles)

> Source sœur **presse** du connecteur générique `gallica`. Elle vise le
> **fascicule daté** et **l'article**, et non la fiche de **titre** de périodique.

## Pourquoi une source distincte

Le connecteur `gallica` (générique) interroge le SRU de la BnF et renvoie des
**fiches de titre** de périodique, dont la date est une **plage** (« 1891-1979 »).
À partir d'une telle fiche, il est impossible de viser la page d'un jour précis.

Exemple de la demande d'origine : la phrase « Citroën — assignation/liquidation
judiciaire au Tribunal de commerce, fin 1934 (créancier = fabricant de jantes de
volant en bois) » remonte 1 220 fiches pour
`gallica all "Citroën" and dc.type all "fascicule" and dc.date all "1934"`,
mais surtout des titres en plage — pas la coupure de presse de fin 1934.

`gallica_presse` comble ce trou : elle **résout le fascicule daté**, puis
**la page de l'article** dans ce fascicule, et expose cette page comme un
**résultat** en IIIF — c'est-à-dire une **coupure de presse datée**.

Périmètre distinct de :

- `gallica` — générique, niveau **titre** ;
- `gallica_agences_photos` — niveau **photographie** ;
- `gallica_estampes_affiches` — niveau **estampe / affiche**.

## Fonctionnement

Deux étages, tous deux sur des **accès programmatiques** officiels (SRU + IIIF) —
aucune lecture automatique des pages publiques, aucun contournement d'anti-bot.

1. **SRU** — `https://gallica.bnf.fr/SRU`, protocole `sru`, opération
   `searchRetrieve` (version 1.2). Requête CQL restreinte au type documentaire
   `fascicule` (`extra.doc_types`, défaut `[fascicule]`) :

   ```
   (gallica all "<phrase>") and (dc.type all "fascicule")
   ```

   et, si une année est fournie, `and (dc.date all "<année>")`.

2. **Résolution du fascicule** — pour chaque enregistrement SRU, on lit l'**ARK**
   du fascicule ; on **écarte** les ARK de titre (`cb…`) et les dates en
   **plage** ; on ne garde que les fascicules dont l'année correspond à l'année
   visée.

3. **Résolution de l'article** — on interroge le service OCR `ContentSearch`
   (`extra.content_search_url`, défaut
   `https://gallica.bnf.fr/services/ContentSearch`) sur l'ARK du fascicule avec
   la phrase, pour obtenir le(s) numéro(s) de page où l'article apparaît (au plus
   5 pages par fascicule). En cas d'échec de l'OCR (erreur réseau ou réponse
   illisible), on retombe proprement sur la page 1 du fascicule valide — jamais
   de données fausses.

4. **Construction du résultat** — une page d'article = un **résultat** :

   - `page_url` : `https://gallica.bnf.fr/<ark>/f<page>` (la **fiche** de la page) ;
   - `image_url` : IIIF `https://gallica.bnf.fr/iiif/<ark>/f<page>/full/full/0/native.jpg` ;
   - `thumbnail_url` : IIIF réduit (`…/full/384,/0/native.jpg`) — la **vignette** ;
   - `iiif_id` : `<ark>/f<page>` ;
   - tags : `presse`, `fascicule:<id>` ; informations d'issue dans `extra`
     (ARK du fascicule, n° de page, date).

Les **informations** (titre, date, lieu) et les **droits** proviennent de la
fiche ; ils sont recopiés à la frontière du connecteur, sous la forme d'un
**résultat** — la forme brute de la source ne fuit jamais.

## Accès et droits

- Protocole : **SRU** (puis IIIF pour l'image). API officielle de la BnF.
- **Droits** : variables — vérifier la fiche (domaine public / sous licence).
- **État : dégradé.** L'endpoint `https://gallica.bnf.fr/SRU` répond
  **HTTP 403** (WAF Cloudflare « Sorry, you have been blocked ») depuis l'IP
  d'exécution, comme les sources sœurs `gallica`, `gallica_agences_photos` et
  `gallica_estampes_affiches`. Le code frappe bien l'API officielle ; il n'y a
  pas de bug de chemin. La validation en direct (SRU + `ContentSearch`) suppose
  une IP/ASN non bloquée et sera confirmée après fusion ; la structure exacte de
  la réponse `ContentSearch` est à reconfirmer depuis une IP non bloquée. Aucun
  contournement du 403 n'est mis en place (par consigne).

## Configuration

`config/sources/gallica_presse.yaml` :

- `protocol: sru`, `base_url: https://gallica.bnf.fr/SRU`, `auth: none`,
  `license: varies`, `priority: 12` ;
- `extra.doc_types: [fascicule]` ;
- `extra.content_search_url: https://gallica.bnf.fr/services/ContentSearch` ;
- germes orientés presse (Citroën / Tribunal de commerce / liquidation
  judiciaire, fin 1934, etc.).

## Fichiers

- Descripteur : `config/sources/gallica_presse.yaml`
- Connecteur : `src/mnemosyne/sources/gallica_presse.py` (`GallicaPresseConnector`)
- Enregistrement : `src/mnemosyne/sources/__init__.py`
- Tests moqués : `tests/test_gallica_presse.py`
