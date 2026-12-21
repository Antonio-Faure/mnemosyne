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

1. **SRU** `https://openapi.bnf.fr/recherche/sru/gallica/1.0.0/sru` — `(gallica all "<requête>") and
   (dc.type all "fascicule")`, fenêtre `dc.date`, et `collapsing=false` : Gallica
   renvoie alors un enregistrement par **numéro** (ark `bpt6k…`) au lieu de la
   notice de titre repliée.
   - **Passe « quotidiens »** : quand une fenêtre de dates est fournie, une
     seconde requête SRU restreint les titres aux grands quotidiens
     (`extra.press_titles` : Le Temps, Le Figaro, Le Petit Parisien, Le Journal,
     L'Œuvre, Le Matin, L'Humanité, Le Populaire, Excelsior). Le classement plein
     texte générique est en effet saturé par les journaux professionnels
     (L'Officiel de l'automobile…) qui répètent les marques dans leurs publicités.
   - **Un numéro par périodique** : six pages du même titre valent moins que six
     titres différents sur le même événement.
2. **ContentSearch** `https://openapi.bnf.fr/occurence/texte/gallica/1.0.0/ContentSearch?ark=<ark>&query=<requête>`
   — localise les pages OCR. Schéma réel :
   `<item><p_id>PAG_4</p_id><content>…</content></item>`.
   - Pour une requête à **deux noms propres** (« Citroën Michelin »), le
     connecteur interroge chaque nom séparément et **intersecte les pages** :
     seules les pages qui mentionnent les deux entités sont retenues, avec le
     snippet du premier nom (souvent le début de l'article, pas le tableau
     boursier).
3. **IIIF** `https://openapi.bnf.fr/image/iiif/gallica/1.0.0/image/v3/ark:/12148/<ark>/f4/full/max/0/default.jpg`
   — image de la page trouvée. Vignette : `…/full/384,/0/default.jpg`.
4. **ALTO** (vérification ponctuelle) —
   `https://openapi.bnf.fr/texte/ocr/gallica/1.0.0/RequestDigitalElement?O=<ark>&E=ALTO&Deb=4`
   renvoie le texte OCR complet de la page. Utilisé pour vérifier un article
   précis, pas dans la recherche courante (1 à 2 Mo par page).


Aucun scraping HTML, aucun proxy, aucun miroir. Les API sont appelées sur la
passerelle officielle `openapi.bnf.fr` (migration BnF documentée), avec le quota
SRU de 10 requêtes/minute/IP.

## Garde-fous

- Les notices de périodique (`cb…`) sont écartées : seuls les numéros (`bpt6k…`,
  `bd6k…`…) portent des pages.
- Une ancre OCR (mot significatif de la requête, de préférence un nom propre) doit
  apparaître dans le texte de la page ; sinon la page est ignorée. Les requêtes
  réduites à un modèle de deux lettres (« DS 19 ») ne sont pas discriminantes et
  ne remontent rien : préférer « Citroën DS ».
- Avec deux noms propres, les deux doivent être présents sur la page
  (intersection), pas seulement dans le numéro.
- Plafonds par recherche : `max_issues` (6 numéros) et `max_pages_per_issue`
  (3 pages), réglables dans le descripteur.
- Les droits sont lus sur la notice ; ne pas réutiliser une image sans licence
  compatible.

## Exemple vérifié

Requête « Citroën Michelin », 1934-1935 : le classement générique renvoie des
tableaux boursiers. La passe quotidiens + intersection ne garantit pas encore de
retrouver l'article du 20 décembre 1934, mais il est bien dans Gallica :

`https://gallica.bnf.fr/ark:/12148/bpt6k249806k/f7.item`

Le Temps, 20 décembre 1934, p. 7, « Société anonyme Citroën » (citant l'Agence
économique et financière) : la solution de M. Michelin « va finalement être
adoptée, en accord avec M. André Citroën », avec un concordat à 100 % pour les
créanciers et « la présence de M. Michelin aux côtés de M. André Citroën ».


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
