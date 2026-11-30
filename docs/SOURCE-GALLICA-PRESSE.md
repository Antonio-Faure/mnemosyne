# Source `gallica_presse` — pages de presse (BnF)

Source presse **canonique** du catalogue. Une ligne de résultat = **une page de
numéro daté** (coupure de presse), pas la notice d'un périodique.

## Périmètre

- Presse numérisée sur Gallica, consultable par API officielle.
- Période et type de document passés à `catalog_search` (`date_from`,
  `date_to`, `document_type="press"`).
- Complète `gallica` (notices générales), `gallica_agences_photos` (photos
  d'agences) et `gallica_estampes_affiches` (affiches/estampes) ; elle ne les
  remplace pas.

## Chaîne d'accès (100 % API officielle)

1. **SRU** `https://gallica.bnf.fr/SRU` — `(gallica all "<requête>") and
   (dc.type all "fascicule")`, fenêtre `dc.date`, et `collapsing=false` : Gallica
   renvoie alors un enregistrement par **numéro** (ark `bpt6k…`) au lieu de la
   notice de titre repliée.
2. **ContentSearch** `https://gallica.bnf.fr/services/ContentSearch?ark=<ark>&query=<requête>`
   — localise les pages OCR. Schéma réel :
   `<item><p_id>PAG_4</p_id><content>…</content></item>`.
3. **IIIF** `https://gallica.bnf.fr/iiif/ark:/12148/<ark>/f4/full/full/0/native.jpg`
   — image de la page trouvée. Vignette : `…/full/384,/0/native.jpg`.

Aucun scraping HTML, aucun proxy, aucun miroir. Le 403 Cloudflare est traité par
la session Chrome locale (`HttpClient`), comme pour les autres sources Gallica.

## Garde-fous

- Les notices de périodique (`cb…`) sont écartées : seuls les numéros (`bpt6k…`,
  `bd6k…`…) portent des pages.
- Une ancre OCR (mot significatif de la requête, de préférence un nom propre) doit
  apparaître dans le texte de la page ; sinon la page est ignorée. Les requêtes
  réduites à un modèle de deux lettres (« DS 19 ») ne sont pas discriminantes et
  ne remontent rien : préférer « Citroën DS ».
- Plafonds par recherche : `max_issues` (6 numéros) et `max_pages_per_issue`
  (3 pages), réglables dans le descripteur.
- Les droits sont lus sur la notice ; ne pas réutiliser une image sans licence
  compatible.

## Identifiant unique

Un seul `source_id` : `gallica_presse`. Les variantes `gallica_presse_articles`,
`gallica_presse_fascicules`, `gallica_presse_images_items` sont abandonnées (elles
produisaient des doublons de mission). Le garde de `request_source` bloque un
`source_id` déjà demandé, même avec `specialisation=true`.

## Vérification

```bash
mnemosyne search "Citroën" --source gallica_presse
```

Attendu : des pages datées 1934-1935 (Le Figaro, L'Officiel de l'automobile…),
avec snippet OCR, URL de page et image IIIF qui répond.
