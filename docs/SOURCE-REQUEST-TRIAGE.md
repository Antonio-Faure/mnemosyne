# Triage des demandes de source (Atelier)

> **30/11/2026 — filtre retiré du board.** Le bandeau `Triage`, les badges de
> carte et les compteurs ne sont plus affichés. Les **57 slops** et **18
> doublons** ont été archivés (`status = archived`, historique conservé en
> base) : le board L'Atelier ne garde que les **26 premières demandes**. Le
> classement reste calculé côté API pour d'éventuels scripts de nettoyage, mais
> n'est plus exposé dans l'interface.

> Décision : **une source = une seule mission**. Une mission terminée n'est pas
> un retry ; une PR en revue n'est pas une source absente.

## Deux niveaux à ne pas confondre

- **Résolution** : tâche du Résolveur (`task:<id>`, agent `resolver`). Elle peut
  demander une source.
- **Mission de source** : tâche de L'Atelier (`task:<id>`, agent `coder` ou
  `browser`). C'est l'exécution de la demande : descripteur, connecteur, tests,
  PR.

Une résolution peut lister plusieurs missions demandées ; une mission peut
couvrir plusieurs résolutions. Une même mission n'est jamais dupliquée pour le
même `source_id`.

## Catégories du triage

Le board **L'Atelier** expose un filtre `Triage` et un marqueur sur chaque
carte :

| Catégorie | Définition |
|---|---|
| **1re demande** | première mission connue pour ce `source_id` (alias connus résolus) |
| **Doublon** | mission créée alors qu'une mission existait déjà pour le même `source_id` |
| **Slop** | tâche qui n'est pas une demande de source (`connect`, technique, warmup exclu), `source_id` absent, ou identifiant de contournement (`_browser`, `_fetch`, `_proxy`, `_mirror`) |

Instantané du 29/11/2026 : **101 cartes**, `26` premières demandes, `18`
doublons, `57` slop. Les warmups navigateur ne sont pas des missions de
L'Atelier et sont exclus du board. **Après le nettoyage du 30/11 : 26 cartes**,
toutes des premières demandes ; les 75 autres sont archivées.

Exemples de doublons récents :

- `gallica_presse_articles` : #565 (première), #572 et #574 (doublons) ;
- `gallica_presse_fascicules` : #566 (première), #570, #571 et #573 (doublons) ;
  ces ébauches ont été remplacées par l'unique `gallica_presse` (#199), page-level.
- `citroen_heritage` / `conservatoire_citroen` : alias du même fonds Terre
  Blanche, donc doublons ;
- `la_contemporaine` : alias de `la_contemporaine_argonnaute`.

## Règles appliquées au Résolveur

- `catalog_inventory` liste le catalogue **et** les demandes récentes de
  L'Atelier (source, mission, statut, doublons).
- Source déjà au catalogue : `catalog_toggle` puis `catalog_search` ; jamais
  `request_source`.
- `request_source` refuse un `source_id` qui a déjà une mission, **même avec
  `specialisation=true`**.
- Mission ouverte : le résolveur est lié à la mission existante et attend
  `wait_for_sources`.
- Mission terminale : le message donne le statut et la note. `done` sans source
  au catalogue = PR en revue/merge en attente ; `failed`/`cancelled` = abandon.
- `specialisation=true` reste réservé à un **profil réellement différent**
  (photo vs texte, estampe vs presse) sous un autre `source_id`, avec une
  justification dans `reason`.
- Les variantes `_browser`, `_fetch`, `_proxy`, `_mirror` sont refusées.

## Fichiers

- `src/mnemosyne/source_family.py` : alias et familles de sources.
- `src/mnemosyne/observatory/board.py` : calcul du triage.
- `src/mnemosyne/resolver/agent.py` : garde `request_source` et section
  « Demandes de source (Atelier) » dans `catalog_inventory`.
- `agents/resolver.md` : consignes Atelier.
- `web/src/components/BoardView.tsx` et `BoardCard.tsx` : filtre et libellés.
- `tests/test_source_family.py`, `tests/test_observatory_board.py`,
  `tests/test_resolver_agent.py`.

## PR en revue et merge tardif

Une mission de source qui se termine en `review` (PR ouverte, pas encore
mergée) ne doit **pas** transformer la demande en `failed` : le résolveur
resterait bloqué sur un échec définitif alors que la source arrive plus tard.

- `review` → demande `review` : le résolveur reste parqué ;
- `done` avec une note de PR non mergée → demande `review` aussi ;
- `done` sans source et sans PR → `failed` ;
- une passe de réconciliation tourne dans la boucle resolver (au plus une fois
  par minute) :
  - source exacte ou **vrai alias** (`la_contemporaine`,
    `paris_en_images`) → `done` ;
  - **variante de profil** (`gallica_presse_articles`, `_fascicules`,
    `_images_items`, `_photos`…) → `covered` : la famille canonique
    (`gallica_presse`) est utilisable, mais la variante n'est pas une nouvelle
    source ;
  - la résolution liée est réarmée quand toutes ses demandes sont terminales ;
- les identifiants de contournement (`_browser`, `_fetch`, `_proxy`,
  `_mirror`) ne sont jamais réconciliés comme source.

Le board affiche donc `Source ajoutée` pour une source exacte ou un vrai alias,
`Déjà couverte` pour une variante de famille, `À revoir` pour une PR en attente,
et `Sans source` seulement pour une absence réelle.
