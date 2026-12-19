# Source Amicale Citroën & DS Deutschland — « Archives CITROËN » / dossiers de documentation (HERITAGE) — abandon documenté

Statut : **abandon documenté — aucun descripteur, aucun connecteur, aucun test,
aucune entrée dans `docs/SOURCES.md`.** Note de la mission de source **#693**
(demande du Résolveur pour la phrase *« C'est une des seules entités rentables et
la banque y voit une machine à cash »* : la SOVAC, filiale de Citroën pour la
vente d'automobiles à crédit, convoitée puis obtenue par Lazard vers 1927-1930).

Ce fonds est **différent** du Centre d'Archives de Terre Blanche
(`docs/SOURCE-TERRE-BLANCHE.md`, missions #544/#553/#559) : autre institution
(l'Amicale Citroën & DS Deutschland, club allemand), autre point d'accès
(`amicale-citroen.de`). Le verdict d'abandon est prononcé ici pour des motifs
propres à ce site, vérifiés par l'API publique du site.

## La demande

- Couverture attendue : une pièce SOVAC d'époque (publicité de vente à crédit,
  note interne, assemblée générale), fenêtre 1922-1932.
- Point d'accès fourni par le Résolveur : le catalogue PDF
  `https://amicale-citroen.de/wp-content/uploads/2013/03/catalogue-dossiers-doc-complet-fr.pdf`
  (2,9 Mo, HTTP 200 ; pièce jointe WordPress id 4921, version GB id 4926, fiche
  `https://amicale-citroen.de/2013/publikationen-2013-conservatoire-citroen/catalogue-dossiers-doc-complet-fr/`).
- Constat déjà fait par le Résolveur : la recherche WordPress du site ne renvoie
  rien pour « SOVAC ».

## Ce que le site expose réellement

Le site est un site de club sous WordPress. Son API REST est **publique, sans
clé** (`/wp-json/wp/v2/` : `posts`, `pages`, `media`, `search`) : c'est le
**seul** accès programmatique du domaine — pas de IIIF, pas de SPARQL, pas
d'OAI-PMH, pas de SRU (`/wp-json/` n'annonce que les namespaces WordPress et
ceux des extensions du site : `ngg`, `imagely`, `aios`, `wp-statistics`…).

Sondes menées en **décembre 2026** sur cette API (aucune page HTML lue, aucun
scraper) :

| Sonde | Résultat | Lecture |
|---|---|---|
| `GET /wp-json/wp/v2/media?search=SOVAC` | `[]` | aucun visuel « SOVAC » dans la médiathèque |
| `GET /wp-json/wp/v2/posts?search=SOVAC` | `[]` | aucun article |
| `GET /wp-json/wp/v2/search?search=SOVAC` | `[]` | aucun contenu indexé (articles, pages, médias) |
| `GET /wp-json/wp/v2/media?search=dossier` | 7 items : kits de presse, le catalogue FR/GB, formulaires d'inscription, une fiche « dossier Citroën Ami6 » | **aucun dossier de documentation numérisé** |
| `GET /wp-json/wp/v2/media?search=conservatoire` | photos du Conservatoire, le catalogue, `conservatoire-bon-de-commande-2015.pdf` | les dossiers s'obtiennent **sur commande** |
| `GET /wp-sitemap-posts-page-1.xml` | 22 pages : club, événements, *downloads*, « Das Conservatoire » | **aucune section « archives » / « bibliothèque »** |
| `GET /wp-json/wp/v2/pages?slug=website-nutzungsbedingungen` | contenus sous droit d'auteur allemand ; « Downloads und Kopien dieser Seite sind nur für den privaten, nicht kommerziellen Gebrauch gestattet » | droits restrictifs, aucune licence ouverte déclarée |

**Ce qu'est le fichier fourni** : le catalogue des **dossiers de documentation du
Conservatoire Citroën** (la collection d'usine d'Automobiles Citroën, à
Aulnay-sous-Bois), publié en mars 2013 à l'occasion des « 21 nouvelles
publications du Conservatoire Citroën » (article
`/2013/publikationen-2013-conservatoire-citroen/`). C'est un **instrument de
recherche** — liste de dossiers + bon de commande —, pas un fonds numérisé : il
ne porte ni URL par pièce, ni image. Les dossiers sont de la documentation
papier, commandée auprès du Conservatoire via l'Amicale.

## Pourquoi aucun connecteur n'est livré

1. **Aucun visuel en ligne.** Une source Mnemosyne rend des `Asset` porteurs
   d'une image ; `normalize()` (`src/mnemosyne/normalize/dedup.py`) écarte tout
   `Asset` sans `image_url` ni `thumbnail_url`. Un connecteur bâti sur le
   catalogue PDF ne produirait donc **aucun résultat** : source fantôme, même
   verdict que `docs/SOURCE-MICHELIN-HERITAGE.md`.
2. **Le catalogue n'est pas lisible par la pile.** Aucune bibliothèque PDF dans
   les dépendances (`requirements.txt` : httpx, pydantic, PyYAML, cryptography,
   python-dotenv…) et l'agent codeur n'a pas le droit d'en ajouter
   (`pyproject.toml` / `requirements.txt` hors de son périmètre d'écriture).
   Extraire à la main le texte d'un PDF de 2,9 Mo (flux FlateDecode, CMaps,
   polices) serait du code fragile pour un résultat sans image.
3. **La médiathèque WordPress n'est pas le fonds.** Elle porte les visuels du
   club (photos d'événements, illustrations d'articles, cartes de vœux 2026,
   quelques scans d'archive comme « Usine Javel – Entry 1930 ») et sa recherche
   porte sur les titres de fichiers : « SOVAC » → 0. En faire une source
   polluerait le catalogue (images hors sujet, personnes identifiables) sans
   jamais couvrir la phrase visée.
4. **Droits restrictifs.** Conditions d'utilisation du site : contenus sous droit
   d'auteur, copies autorisées seulement pour un usage privé non commercial ;
   aucune licence ouverte n'est déclarée dans l'API. Un accès ne pourrait
   exposer que métadonnées + lien vers la fiche.
5. **Les dossiers s'achètent.** Le bon de commande du Conservatoire est en
   ligne : l'accès au contenu documentaire passe par une commande — hors cadre
   (jamais de paiement, jamais d'abonnement).
6. **Pas de scraping HTML** — et il n'y a d'ailleurs rien à scraper : le fonds
   n'est pas publié en ligne. Aucune autorisation de lecture n'a été demandée ni
   tracée (`extra.scraping_consent` absent, comme il se doit).

## Conséquence pour le Résolveur

**Ne pas réveiller le Résolveur en croyant à une source ajoutée** : le trou de
couverture SOVAC 1922-1932 reste ouvert. Aucune autre source du catalogue ne
couvre la SOVAC à ce jour (`gallica_estampes_affiches` répond 403 sur « SOVAC »,
le SRU de `gallica_presse` ne descend pas au niveau de l'article) : une pièce
d'époque reste à trouver ailleurs, hors périmètre de cette note.

## Slug réservé et ce qui rouvrirait le dossier

- Un **seul** identifiant pour ce fonds : **`amicale_citroen_archives`**. Ne pas
  le réutiliser pour la médiathèque du club.
- Rouvrir si : (a) le Conservatoire Citroën ou l'Amicale publie les dossiers
  numérisés avec une URL par pièce ou un entrepôt IIIF ; (b) une autorisation
  écrite d'accès programmatique est reçue (l'agent navigateur la demanderait) ;
  (c) une licence libre est explicitement accordée sur les visuels.
  Le connecteur s'appuierait alors sur l'API REST WordPress publique
  (`wp/v2/media`) ou sur l'entrepôt publié — **jamais** sur un scraper HTML.
