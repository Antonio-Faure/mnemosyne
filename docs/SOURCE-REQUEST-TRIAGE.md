# Demandes de source — cycle de vie structuré (Atelier)

> Remplace l'ancien triage textuel par mots-clés : il n'y a plus de `triage`
> sur les cartes, ni de table d'alias statique, ni de passe de réconciliation
> dans le handler du Résolveur. L'état d'une demande est une donnée en base
> (`resolver_requests.status`, `tasks.outcome`), affichée telle quelle par le
> board.

## Deux niveaux à ne pas confondre

- **Résolution** : tâche du Résolveur (`task:<id>`, agent `resolver`). Elle peut
  demander une ou plusieurs sources.
- **Mission de source** : tâche de L'Atelier (`task:<id>`, agent `coder` ou
  `browser`). C'est l'exécution de la demande : descripteur, connecteur, tests,
  PR ou constat d'impasse.

Une résolution peut lister plusieurs missions demandées ; une mission peut
couvrir plusieurs résolutions. Une même mission n'est jamais dupliquée pour le
même identifiant canonique : `request_source` crée mission + demande dans une
seule transaction, ou lie la résolution à la mission active existante.

## Identité canonique

L'identité d'une source vient des descripteurs du catalogue, résolue par
`source_identity` : identifiant canonique, `aliases` déclarés et
`profile_of` éventuel. Aucune table d'alias codée en dur, aucune similarité de
noms et aucune lecture de note ne servent de vérité.

- Un identifiant de contournement (`_browser`, `_fetch`, `_proxy`, `_mirror`)
  est refusé.
- Une source déjà au catalogue ou un alias déclaré est refusé par
  `request_source` avec l'identifiant canonique et la commande `catalog_toggle`.
- Un profil (`profile_of`) exige `specialisation=true` et une justification de
  différence de profil dans `reason` ; il n'hérite ni de l'activation, ni d'un
  flag, ni de la santé de son parent.

## États finis

`resolver_requests.status` et `tasks.outcome` partagent ce vocabulaire :

| Statut | Signification |
|---|---|
| `open` | mission active, demande en attente de l'Atelier |
| `pr_open` | mission `added` a ouvert une PR, en attente de merge puis de `Catalog.sync()` |
| `added` | source présente, activée et non flaggée dans le catalogue |
| `covered` | une source canonique existante couvre déjà la demande |
| `refused` | refus de l'institution, de licence ou d'accès |
| `no_access` | aucun endpoint/image utilisable ou accès bloqué |
| `abandoned` | impasse technique documentée, sans source livrée |
| `failed` | échec technique de la mission ou PR fermée/inutile |
| `cancelled` | annulation explicite (opérateur ou résolution) |

Seuls `open` et `pr_open` sont actifs : `task_waiting_on_sources` ne considère
que ces deux états. Tous les autres sont terminaux et ne se rouvrent jamais
automatiquement.

## Transitions

- `open` → `pr_open` sur `finish_source(outcome="added")` avec `pr_url` ;
- `open` → `added|covered|refused|no_access|abandoned` sur `finish_source` ;
- `open` → `failed` sur échec technique de mission, ou fermeture d'une mission
  de source sans `finish_source` (le superviseur écrit une preuve) ;
- `open` → `cancelled` sur annulation explicite (`mnemosyne resolve cancel-request`) ;
- `pr_open` → `added` quand `Catalog.sync()` voit la source disponible
  (activée et non flaggée) — jamais de `git pull` automatique ;
- `pr_open` → `failed` si la PR est fermée sans merge ou si l'API GitHub montre
  qu'une PR mergée ne touche aucun descripteur `config/sources/<id>.yaml` ni
  aucun connecteur enregistré ;
- une PR mergée qui contient bien le descripteur reste `pr_open` avec
  `pr_state=merged` jusqu'au sync du catalogue local.

Chaque demande porte `pr_url`, `pr_state` (`open`, `merged`, `closed` ou
`null`), `evidence` (JSON court : résumé, preuve, vérification, source
canonique, PR), `closed_by` et `completed_at`. La mission porte aussi
`tasks.outcome` et `tasks.pr_url`.

## Board Observatoire

Le board lit uniquement les données structurées (`tasks.outcome`,
`tasks.pr_url`, `resolver_requests.status/pr_url/pr_state/evidence`) :

- `open` et `pr_open` s'affichent comme attente **Sources** ; `pr_open` porte
  un badge distinct « PR en revue » avec le lien de la PR ;
- les issues terminales sont libellées : Source ajoutée, Déjà couverte,
  Refusée, Sans accès, Abandonnée, Échec, Annulé ;
- les warmups navigateur et les tâches archivées sont exclus ;
- aucune note libre n'est relue pour deviner une issue.

## Prompts et outillage

- `agents/resolver.md`, `harness/skills/resolution-method.md`,
  `harness/skills/source-discovery.md` : `catalog_inventory` expose
  l'identité/état des sources ; `request_source` exige `verification_query` et
  `profile_of` pour une spécialisation ; `catalog_search` distingue `ok`,
  `empty`, `error`, `blocked`, `skipped` et `timeout` par source — une erreur
  n'est pas un trou de couverture.
- `agents/coder.md`, `agents/browser.md` : toute mission de source se termine
  obligatoirement par `finish_source` ; une PR n'est ouverte que pour `added`
  (avec `pr_url` et `verification`), jamais pour `covered`, `refused`,
  `no_access` ou `abandoned`.
- `ask_operator` enregistre la question et gare la tâche : le worker est
  immédiatement libre, une seule question est affichée par agent, et la réponse
  réveille la tâche sans timeout.

## Migration des données legacy

Au démarrage, la migration `source_requests_v2` (marqueur `kv`) convertit les
anciens états une seule fois : `pending`/`running`/`review` → `cancelled`,
`done` → `added` si la source est disponible dans le catalogue, sinon
`abandoned` ; `covered` et `failed` restent inchangés. Les résolutions liées
sont réarmées via `tasks.ready_at`.
