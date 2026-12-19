# Recherche live d’images — design

Date : 2026-12-19
Statut : proposé
Approche retenue : **A — recherche progressive et classée**

## Intention

La recherche publique doit montrer vite de **vraies images pertinentes**.
Aujourd’hui elle attend la source la plus lente, renvoie les résultats dans
l’ordre des sources et laisse des cartes dont l’image ne charge pas.

Cette première étape ne touche ni au Résolveur, ni à l’Atelier, ni à l’ajout
de sources. Elle rend le produit visible et utilisable.

## Ce qui est vrai aujourd’hui

- L’API et la page `/explorer` sont servies par `observatory` sur `8090`.
  Le port `8080` déclaré pour `mnemosyne` n’écoute rien : le conteneur lance
  `mnemosyne run`, pas `mnemosyne serve`.
- Une recherche sur « Citroën » a mis **60 secondes** et renvoyé **35
  résultats**. Quatre sources dépassent 12 secondes (`auc`,
  `bsb_collection`, `byu`, `colenda`) ; `Engine.search` attend toutes les
  sources.
- Les résultats ne sont pas classés : ils arrivent dans l’ordre des sources.
  « Citroën » remonte aussi des occurrences GBIF, « Citroen, Clara » ou un
  paysage de Tahiti.
- Sur 12 miniatures testées, 4 échouent : DigitalNZ 403, DPLA qui renvoie du
  HTML, GBIF 403. La page affiche « Image indisponible » mais garde une carte
  vide.
- Le paramètre `limit` est un nombre **par source**, pas un plafond global.
- 60 sources sont connectées, 2 dégradées, 13 découvertes. Les résultats ANMT
  et Europeana s’affichent correctement.

## Objectifs

1. Premiers résultats visibles en moins de 2 secondes ; fin de recherche en
   moins de 10 secondes dans le cas normal.
2. Résultats classés par pertinence par rapport à la requête.
3. Un plafond global de résultats (60 par défaut). **Pas de pagination dans
   ce premier lot** : la recherche renvoie les 60 meilleurs résultats classés ;
   un curseur ou « afficher plus » viendra plus tard si le besoin est confirmé.
4. Les cartes sans image affichable ne laissent pas de cadre vide : elles
   deviennent une ligne compacte avec lien vers la source.
5. `/search` reste une API JSON compatible ; `/search/stream` alimente la page
   en flux.
6. Une source lente ou en erreur ne bloque pas les autres.
7. Tests unitaires et API ; contrôle manuel sur « Citroën ».

## Non-objectifs

- Aucune copie, proxy, miroir ou ré-hébergement d’image : les URLs restent
  celles des institutions.
- Pas de nouvel index local ni de cache persistant d’images.
- Pas de pagination ni de curseur dans ce premier lot.
- Pas de refonte du Résolveur, de l’Atelier ou de l’onboarding de sources.
- Pas de nouvelle source dans ce lot.

## Approches considérées

### A. Recherche progressive et classée — retenue

Les sources sont interrogées en parallèle avec une limite par source courte.
Chaque source qui répond envoie ses résultats au fil de l’eau ; les autres
complètent ensuite ou sont coupées. Un classement lexical commun est appliqué
aux résultats. La page affiche les lots au fur et à mesure et remplace les
images cassées par une ligne texte.

**Avantages** : traite la lenteur et le bruit à la racine, garde toute la
couverture, améliore l’expérience immédiatement visible.
**Coût** : touche le moteur, l’API et la page.

### B. Noyau de sources fiables par défaut

Par défaut, interroger seulement 10 à 15 sources rapides et sûres ; les autres
restent disponibles en option.

**Avantages** : plus simple, très rapide.
**Inconvénient** : réduit la couverture par défaut et cache le problème des
sources lentes au lieu de le traiter.

### C. Recherche en deux vagues

Première réponse rapide, puis seconde vague pour les sources lentes.

**Avantages** : intermédiaire.
**Inconvénient** : l’interface doit gérer deux moments ; moins fluide que A.

## Design retenu (A)

### 1. Moteur : flux de résultats

Ajouter `Engine.search_stream(...)` dans `src/mnemosyne/engine.py` :

```python
async def search_stream(
    self,
    query: str,
    source_ids: list[str] | None = None,
    limit: int = 60,
    *,
    date_from: int | None = None,
    date_to: int | None = None,
    deadline_s: float = 8.0,
) -> AsyncIterator[dict]:
    ...
```

- Interroge toutes les sources du périmètre en parallèle, comme
  `Engine.search`.
- Chaque source a une limite de temps `deadline_s` (8 s par défaut). Les
  sources qui dépassent sont annulées et signalées dans le dernier événement ;
  une source lente ne retient pas les autres.
- Limite par source : `min(limit, 8)` quand plusieurs sources sont
  interrogées ; `limit` quand une seule source est demandée.
- Chaque lot est dédupliqué par `asset.id` et par clé
  `(titre normalisé, créateur normalisé)` pour éviter les doublons entre
  agrégateurs.
- Les filtres de date sont passés aux connecteurs puis appliqués une seconde
  fois côté API.
- `Engine.search(...)` reste inchangé pour le Résolveur et les autres
  appelants. Une méthode interne `search_with_deadline` peut accumuler
  `search_stream` pour `/search`.
- Un échec de source isolé est logué et n’interrompt pas le flux.

Événements du flux :

```json
{"type":"batch","source_id":"anmt","results":[...],"elapsed_ms":412}
{"type":"batch","source_id":"europeana","results":[...],"elapsed_ms":638}
{"type":"done","count":37,"results":[...],"elapsed_ms":7800,"timed_out_sources":["auc","byu"]}
```

Chaque résultat contient l’asset sérialisé plus `score` (nombre) et
`source_name` (pour la carte). Le `done` contient la liste finale classée et
plafonnée à `limit`.

### Déduplication et plafond en direct

- Pendant le flux, le serveur n’envoie chaque `asset.id` qu’une fois. Deux
  agrégateurs peuvent encore présenter le même document sous deux IDs
  différents : c’est accepté temporairement pendant la progression.
- La page garde en mémoire un **top `limit` glissant** : elle insère chaque
  nouveau résultat par score et retire le moins bien classé au-delà de 60. Le
  nombre de cartes affichées ne dépasse donc jamais 60, même si les lots
  intermédiaires contiennent plusieurs centaines de candidats.
- Au `done`, le serveur recalcule la liste finale sur l’ensemble des résultats :
  déduplication par `(titre normalisé, créateur normalisé)`, le gagnant étant
  le meilleur score, puis la priorité de source, puis l’ID de source. La page
  remplace alors la liste en direct par cette liste finale déterministe.
- Aucune pagination dans ce lot : `done` est la fin de la recherche. Un curseur
  ne sera ajouté que si le besoin de résultats au-delà de 60 est confirmé.

### 2. Classement

Créer `src/mnemosyne/search_ranking.py` avec les fonctions communes :

- pliage accents/casse ; tokens de la requête sans mots vides ;
- score lexical : titre (poids fort) > créateur > description ;
- bonus phrase exacte dans le titre ou la description ;
- bonus d’année quand la requête ou la fenêtre de dates le permet ;
- tri stable, égalité départagée par priorité de source puis ordre d’origine.

**`resolver/ranking.py` et la recherche publique importent exactement les
mêmes fonctions** (`fold`, `tokens`, `lexical_score`, bonus d’année, etc.)
depuis ce module. Le Résolveur ajoute uniquement son bonus spécifique
`document_type` au-dessus du score commun. Aucune copie de la logique
lexicale ou d’année.

### 3. API

Dans `src/mnemosyne/api/app.py` :

- `GET /search/stream` : réponse `application/x-ndjson` (une ligne JSON par
  événement). Paramètres : `q`, `source` (répétable), `year_from`, `year_to`,
  `limit` (défaut 60, 1..100). La page `/explorer` consomme ce flux via
  `fetch` et un lecteur de flux.
- `GET /search` : conservé, renvoie le même résultat final classé, avec
  `elapsed_ms` et `timed_out_sources`. `limit` devient un plafond global.
- Les erreurs de source sont dans le flux, pas des 500.
- `/explorer` reste la page publique ; le port de recherche de référence est
  `8090` (`observatory`). On retire la promesse du port `8080` mort dans
  `docker-compose.yml` ou on le documente clairement.

### 4. Page de recherche

`web/search.html` :

- lance `/search/stream` avec `AbortController` pour annuler une recherche
  précédente quand l’utilisateur relance ou change de filtre ;
- affiche les lots dès qu’ils arrivent, triés par `score`, puis remplace par
  la liste finale classée au `done` ;
- affiche un état « encore N sources lentes » puis « terminé en X s » ;
- pour chaque carte : `thumbnail_url` puis `image_url` en secours ; en cas
  d’échec de chargement, la carte devient une ligne compacte avec titre,
  date, source et lien « Voir sur la source », sans cadre d’image vide ;
- conserve les filtres source et années, le plafond global et le tri par
  score ;
- garde les styles, l’accessibilité et le lightbox actuels.

### 5. Configuration et tests

- Config sous `api` : `search_deadline_s: 8`, `search_max_results: 60`,
  `search_per_source_limit: 8`. Valeurs par défaut dans le code si absentes.
- Tests :
  - `search_stream` émet les lots avant la source lente et coupe une source
    bloquée au délai ;
  - le plafond global et la limite par source sont respectés ;
  - le classement place un titre pertinent avant un résultat hors sujet ;
  - `/search` et `/search/stream` respectent les filtres et la déduplication ;
  - une image cassée bascule en ligne compacte (test du comportement JS ou
    contrôle manuel documenté).

## Ce qui reste au constructeur

- Choisir les poids exacts du classement et les noms de configuration.

## Définition de terminé

- « Citroën » affiche ses premiers résultats en moins de 2 s ;
- les résultats sont classés et les cas hors sujet ne dominent plus ;
- les sources lentes sont coupées à 8 s et signalées ;
- une carte sans image ne montre plus de cadre vide ;
- les tests complets passent (`pytest` et `ruff`).
