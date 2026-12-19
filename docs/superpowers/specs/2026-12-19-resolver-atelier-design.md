# Dialogue Résolveur ↔ Atelier — refonte par l'état

Date : 2026-12-19
Statut : design proposé, en attente de validation opérateur

## Intention et pourquoi

Le Résolveur ne comprend pas toujours comment chercher, demander et attendre
une source. Il demande des sources déjà couvertes ou impossibles, l'Atelier
exécute des missions sans critère de réussite et ouvre parfois des PR qui ne
livrent rien (« abandon documenté »), puis les résolutions restent parquées sur
un état `review` sans sortie.

L'audit du 19/12 a montré que ces symptômes viennent moins des prompts que des
**contrats et de l'état** :

- une source en erreur (403, timeout) est vue comme « aucun résultat », donc
  comme un trou de couverture ;
- l'identité d'une source est reconstruite par des tables d'alias, des suffixes
  codés en dur et de la similarité de noms, dans plusieurs couches ;
- l'issue d'une mission est devinée à partir du texte libre de la note
  (`_looks_like_open_pr`, mots-clés du board) ;
- `resolver_requests.status` mélange dépendance en cours, issue de mission,
  PR en attente et variante couverte ;
- `review` est un cul-de-sac, et la réconciliation dépend de
  `resolver.enabled` ;
- une mission de source n'a aucun critère de réussite vérifiable et le prompt
  de l'Atelier pousse à ouvrir une PR même pour un abandon ;
- `ask_operator` bloque un worker entier en attendant la réponse, et une
  deuxième question du même agent attend en boucle avant même d'être
  enregistrée.

Le but est de rendre la boucle compréhensible pour l'agent et l'opérateur :
chaque fait (identité d'une source, état d'une recherche, état d'une demande,
issue d'une mission) est porté par une donnée structurée, pas déduit d'un
texte. Les transitions sont déterministes et visibles.

## Objectifs

1. **Identité canonique des sources** : un identifiant, ses alias et son
   éventuelle filiation de profil sont portés par le descripteur de source ;
   une seule fonction les résout pour le Résolveur, le superviseur, la base et
   le board.
2. **Cycle de vie structuré** : une demande de source et sa mission ont des
   états finis, des transitions explicites et une issue obligatoire.
3. **Contrat de mission vérifiable** : une mission de source sait quoi
   chercher (`verification_query`), ce qui constitue une réussite, et ne crée
   de PR que si elle livre une source utilisable.
4. **Recherche honnête** : `catalog_search` dit par source si elle a répondu
   `ok`, `empty`, `error`, `blocked`, `skipped` ou `timeout`. Une source en
   erreur n'est pas un trou de couverture.
5. **Attente sans blocage** : `ask_operator` et `wait_for_sources` garent la
   tâche sans tenir le worker ; la réponse ou l'événement de source la
   réveille.
6. **Transitions événementielles** : le cycle de vie des demandes ne dépend
   plus d'une passe de réconciliation dans le handler du Résolveur ni d'un
   drapeau logé dans le payload JSON.
7. **Prompts et board alignés sur les données** : les prompts n'affirment
   plus des capacités ou des états que le code ne porte pas ; l'Observatoire
   affiche l'état structuré au lieu de relire les notes.

## Non-objectifs

- Pas de ranking d'images par modèle de décision dans la recherche publique.
- Pas de nouveau connecteur de source ni de changement de politique de droits.
- Pas de fusion automatique des PR par Mnemosyne : le merge reste humain.
- Pas de refonte de Telegram (mêmes bots, mêmes messages, même règle « une
  question ouverte par agent ») au-delà du stationnement non bloquant.
- Pas de migration du moteur de sessions Stirrup ni du cache de session.

## Anti-objectifs

- Une nouvelle liste de suffixes, d'alias ou un seuil de similarité de noms
  comme vérité ou comme blocage dur.
- Deviner une issue depuis une note, un champ libre, un payload ou un message.
- Ouvrir une PR pour un abandon, un refus, une source déjà couverte ou une
  absence d'accès.
- Réparer après coup un état mal créé par une boucle périodique silencieuse.
- Bloquer un worker sur une question opérateur ou attendre en boucle.

## Contraintes

- Le dépôt travaille avec SQLite et des migrations additives idempotentes
  (`Database._migrate`).
- Les descripteurs YAML doivent rester lisibles et compatibles avec les
  sources existantes ; les champs ajoutés ont des valeurs par défaut.
- Aucune copie, proxy ou miroir d'image ; l'URL officielle reste celle de
  l'institution.
- Les tests doivent rester hors ligne (connecteurs, GitHub et Telegram
  simulés).
- Les budgets, la provenance et les acquis déjà mesurés (juge, triage,
  recherche progressive, flags temporaires) sont conservés.

## Approches considérées

### A. Refonte par l'état (choisie)

Identité canonique dans les descripteurs, cycle de vie structuré des demandes
et missions, statut par source dans `catalog_search`, question opérateur
garée, transitions événementielles. Supprime les causes racines et la plupart
des rustines. Coût : migration DB, modification des outils/prompts, du
superviseur et du board.

### B. Débloquer puis assainir

Traiter d'abord le blocage opérateur, sortir la réconciliation de
`resolver.enabled` et ajouter des statuts explicites ; refondre l'identité et
les issues de mission dans un second temps. Plus rapide à livrer, mais laisse
coexister deux modèles d'état et prolonge les heuristiques.

### C. Garde-fous et prompts seulement

Ajouter des règles, des refus dans `request_source` et des consignes de prompt.
Rapide, mais ajoute des rustines, ne donne pas à l'agent une vision fiable et
ne règle ni les blocages ni les PR sans valeur.

**Décision** : l'opérateur a choisi A.

## Conception

### 1. Identité des sources portée par le catalogue

#### Descripteur

Ajouter à `SourceDescriptor` (`src/mnemosyne/models.py`) :

- `aliases: list[str] = []` : identifiants alternatifs connus qui désignent
  cette source (ex. `gallica_bnf` → `gallica`, `la_contemporaine` →
  `la_contemporaine_argonnaute`).
- `profile_of: str | None = None` : identifiant de la source canonique dont
  cette source est un profil spécialisé (ex. `gallica_presse` est un profil de
  `gallica`). La racine de famille se calcule en suivant `profile_of` jusqu'à
  une source sans parent, avec détection de cycles.

Les alias et profils existants sont **migrés des données actuelles** de
`source_family.py` vers les descripteurs concernés. Aucune nouvelle table
d'alias statique ne reste dans le code.

#### Résolveur unique

Créer un module unique (par exemple `src/mnemosyne/source_identity.py`) qui
travaille sur les descripteurs du catalogue et expose :

- `SourceIdentity` : `canonical_id`, `root_id`, `relation`
  (`exact`, `alias`, `profile`, `unknown`), descripteur éventuel ;
- `resolve_source_identity(descriptors, raw_id)` : ne reconnaît que les
  identifiants exacts et les alias déclarés. Aucune similarité de noms, aucune
  liste de suffixes.
- `validate_source_request(...)` : utilisée par `request_source`, la
  migration/transitions et le board. Pour un identifiant inconnu :
  - s'il commence par `<source_connexe>_` où `<source_connexe>` est un
    identifiant ou alias du catalogue, refuser en pointant la source
    existante et demander soit d'utiliser cette source, soit de déclarer
    explicitement `profile_of=<source_connexe>` avec `specialisation=true` et
    une justification de différence de profil ;
  - sinon c'est une nouvelle source candidate, autorisée sous réserve du
    contrat de mission ci-dessous.
- Une seule fonction de validation des identifiants de contournement
  (`_browser`, `_fetch`, `_proxy`, `_mirror`) est conservée dans ce module ;
  les copies dans `resolver/agent.py`, `db.py`, `board.py` et `source_family.py`
  disparaissent.
- `source_family.py` est supprimé après migration.

Le chargement du catalogue valide les alias (uniques, pas égaux à un id),
`profile_of` (existant, sans cycle) et échoue proprement sur un descripteur
invalide. `profile_of` sert à l'identité canonique, à la famille et à la
détection des doublons ; il n'implique **aucun héritage** d'`enabled`, de flag
temporaire, de santé ou de périmètre de recherche. Chaque descripteur reste
évalué indépendamment (par exemple `gallica_presse` peut être disponible même
si `gallica` est flaggée ou dégradée).

`catalog_inventory` expose pour chaque source : id canonique, alias,
`profile_of`, racine de famille, état global, flag temporaire, santé
(`state`, `last_error`, `failure_count`), types de documents et notes de
couverture. Les demandes de sources y figurent avec leur état structuré
(voir §2), pas seulement une note libre.

### 2. Cycle de vie structuré des demandes et missions

#### États

`resolver_requests` reçoit des champs structurés (migration additive) :

- `requested_source_id` : ce que l'agent a saisi ;
- `source_id` : identifiant canonique retenu (existant, alias résolu ou
  nouveau id validé) ;
- `profile_of` : parent déclaré pour une spécialisation ;
- `status` : état fini unique :
  - `open` : mission créée/en cours ;
  - `pr_open` : mission `added` a ouvert une PR, en attente de merge ;
  - `added` : source présente, activée et non flaggée dans le catalogue ;
  - `covered` : une source canonique existante couvre déjà la demande ;
  - `refused` : refus de l'institution, licence ou accès ;
  - `no_access` : aucun endpoint/image utilisable ou accès bloqué ;
  - `abandoned` : impasse technique documentée, sans source livrée ;
  - `failed` : mission en échec ou interrompue ;
  - `cancelled` : annulée par l'opérateur ou la résolution ;
- `pr_url`, `pr_state` (`open`, `merged`, `closed`, `null`), `evidence`
  (JSON structuré court : requête-témoin, résultat, lien), `closed_by`,
  `completed_at`.

`tasks` reçoit aussi `outcome` (même vocabulaire pour une mission de source),
`pr_url` et `ready_at` (ou colonne équivalente pour le réveil) afin de sortir
ces états du payload JSON. Le payload garde le contexte de la mission.

Règles de transition (une seule fonction de domaine, testée) :

- `open` → `pr_open` sur `finish_source(added)` avec `pr_url` ;
- `open` → `covered|refused|no_access|abandoned` sur `finish_source` ;
- `open` → `failed` sur échec technique de mission (exception, crash,
  exécution impossible) ;
- `open` → `cancelled` sur annulation explicite (opérateur ou résolution) ;
- `pr_open` → `added` quand le catalogue voit la source disponible ;
- `pr_open` → `cancelled` sur décision opérateur explicite ;
- `pr_open` → `failed` si la PR est fermée sans merge ou si l'API GitHub
  montre qu'une PR mergée ne touche aucun descripteur de source
  (`config/sources/<id>.yaml`) ni aucun connecteur enregistré ;
- une PR mergée qui contient bien le descripteur reste `pr_open` avec
  `pr_state=merged` jusqu'à ce que `Catalog.sync()` voie réellement la source
  dans le catalogue local : Mnemosyne ne fait pas de `git pull` automatique
  du checkout de déploiement. L'opérateur met à jour le checkout, ou annule
  la demande si elle ne doit pas être déployée ;
- une fois terminal (`added`, `covered`, `refused`, `no_access`, `abandoned`,
  `failed`, `cancelled`), aucune transition automatique ne rouvre la demande.

`task_waiting_on_sources` ne considère comme attente que `open` et `pr_open`.
Toutes les autres demandes sont terminales ; une résolution liée est réarmée
quand toutes ses demandes sont terminales.

#### Création transactionnelle et unicité

`request_source` crée la mission et la demande dans **une seule transaction**
(`create_source_mission`), ou lie la résolution à une mission existante si une
demande ouverte existe pour la même identité canonique. Contraintes :

- pas de doublon de demande ouverte pour un même `(resolver_task_id,
  source_id)` ;
- pas de doublon de mission ouverte pour un même identifiant canonique ;
- la validation d'identité (§1) est appelée avant toute écriture.

La création d'une mission ne se fait plus en deux commits séparés.

#### Contrat de mission vérifiable

Le payload de mission structuré contient : `source_id` canonique,
`profile_of` éventuel, `api_url`, `reason`, la `verification_query` (requête
concrète qui doit ramener au moins un asset valide pour la phrase/sujet),
et le `sentence_id` d'origine.

`verification_query` est un paramètre obligatoire de `request_source` pour
toute nouvelle demande ; elle n'est pas dérivée automatiquement de la phrase
(le Résolveur choisit une requête concrète et la fournit). Le prompt du
Résolveur explique qu'une source sans requête-témoin n'est pas une demande
vérifiable.

`profile_of` est un champ optionnel de `RequestSourceParams` (`request_source`).
Après validation (`profile_of` doit désigner un descripteur existant,
`specialisation=true` et une justification de différence de profil sont
requis), il est stocké sur la demande et dans le payload de mission ; le
codeur l'écrit dans le descripteur YAML créé, et le catalogue valide la
filiation au chargement.

La mission doit se terminer par un outil `finish_source` (finish tool de
l'Atelier) avec :

- `outcome` obligatoire parmi `added`, `covered`, `refused`, `no_access`,
  `abandoned` ;
- `summary` et `evidence` ;
- pour `added` : `pr_url` obligatoire et `verification` (requête, nombre
  d'assets, exemple d'asset/URL) ;
- pour `covered` : `canonical_source_id` obligatoire ;
- pour `refused`/`no_access` : la référence de la règle/du constat (CGU,
  droits, endpoint).

Politique de PR : **une PR n'est ouverte que pour `added`**. Les issues
`covered`, `refused`, `no_access` et `abandoned` ferment la mission et la
demande sans branche ni PR ; aucun PR « abandon documenté » n'est créé. Le
prompt de l'agent codeur/navigateur est mis à jour en conséquence (le finish
outil remplace le finish libre pour les missions `resolver_source`).

L'issue de la mission est écrite dans `tasks.outcome` et dans
`resolver_requests.status` + `evidence` au moment du finish, sans lecture de
texte.

#### Wake-up et transitions événementielles

- Le réveil n'est plus lu dans `_ready_to_wake` du payload JSON : une colonne
  `ready_at` sur `tasks` (indexée) marque les résolutions prêtes.
- Quand une demande passe terminale : si la résolution n'a plus de demande
  `open`/`pr_open`, on remet ses budgets à zéro (en conservant la provenance
  et les assets déjà vus), on pose `ready_at`, et le tick suivant envoie un
  message structuré au Résolveur (un seul par tick, plus ancien d'abord)
  listant **uniquement** les demandes liées avec leur état structuré et leur
  issue.
- `Catalog.sync()` détecte les sources apparues/disponibles et appelle la
  transition `pr_open → added` ; cette fonction est appelée au démarrage et
  après tout sync du catalogue, **indépendamment de `resolver.enabled`**.
  `resolver.enabled` ne contrôle que l'exécution des tâches Résolveur.
- Un petit job de heartbeat vérifie l'état GitHub des `pr_open` (via le token
  GitHub déjà utilisé par `git_ops`) pour détecter `merged`/`closed` sans
  deviner depuis une note. Un merge sans descripteur utilisable termine en
  `failed` (avec preuve) ; une PR fermée termine en `failed` ou `cancelled`.
  Aucun merge automatique n'est fait.
- L'opérateur dispose d'une commande CLI explicite pour annuler une demande
  `open`/`pr_open` (issue `cancelled`, preuve et auteur enregistrés), afin
  qu'aucun état ne soit un cul-de-sac.
- La passe `reconcile_resolver_requests` textuelle est supprimée ; la
  transition depuis le catalogue est la seule réconciliation nécessaire.

#### Migration des données existantes

Migration additive idempotente dans `Database._migrate` :

- `pending`/`running` → `cancelled` avec preuve de migration
  (`contrat legacy sans verification_query`) : aucune mission ancienne n'est
  laissée ouverte sans requête-témoin, et les résolutions liées sont réarmées ;
- `done` → `added` si la source est disponible au catalogue au moment de la
  migration, sinon `abandoned` (avec preuve de migration) ;
- `review` → `cancelled` (les anciennes PR doc-only ne sont pas des sources
  exploitables ; les résolutions liées sont réarmées) ;
- `covered` et `failed` restent inchangés ;
- les `source_id` historiques ne sont pas réécrits dans les lignes anciennes ;
  l'identité canonique est appliquée aux nouvelles demandes et à l'affichage
  via le résolveur si le descripteur existe.

Les alias/profils existants de `source_family.py` sont versés dans les
descripteurs YAML avant suppression du module.

### 3. Statut par source dans la recherche

`Engine` expose un rapport détaillé utilisé par `catalog_search` (sans casser
`Engine.search` public ni `/search`) : chaque source interrogée produit un
`SourceSearchOutcome` avec `source_id`, `state` (`ok`, `empty`, `error`,
`blocked`, `skipped`, `timeout`), `error` éventuel et nombre d'assets bruts.
Les exceptions des connecteurs, les blocages du gouverneur, les sources
désactivées/flaggées et les timeouts deviennent des états lisibles.

`catalog_search` renvoie au Résolveur :

- les assets classés comme aujourd'hui ;
- un bloc `sources` structuré avec ces états et messages ;
- un avertissement explicite si aucune source n'a répondu ou si une source
  sélectionnée est en erreur/dégradée : « ces sources n'ont pas permis de
  conclure à un trou de couverture ; vérifie leur état ou réessaie ».

Le prompt du Résolveur interdit de conclure à un trou de couverture à partir
d'une source en `error`/`blocked`/`timeout`/`skipped` ; il doit d'abord
vérifier la santé dans `catalog_inventory`, changer de source ou demander une
source seulement après un diagnostic réel.

Les résultats publics `/search` et `/search/stream` gardent leur contrat
actuel ; le rapport détaillé est utilisé par le Résolveur et les tests
internes.

### 4. Questions opérateur non bloquantes

`ask_operator` devient un outil qui **gare** la tâche :

- l'outil enregistre la question (`operator_asks`), poste le message dans la
  boîte de l'agent et termine l'activation courante (finish tool ou
  équivalent : la session est mise en pause, comme `wait_for_sources`) ;
- la tâche reste `running` mais `next_task` l'exclut tant qu'une question est
  en attente ; le worker est immédiatement disponible pour une autre tâche ;
- la règle « une seule question ouverte par agent » est une contrainte
  d'état : une deuxième question est enregistrée en attente de livraison et
  la tâche est garée ; `next_ask_to_send` n'envoie qu'une question à la fois
  par agent, sans boucle `while … sleep` ni busy-wait dans l'outil ;
- la réponse de l'opérateur (Telegram ou CLI) est routée dans la boîte de la
  tâche avec l'`ask_id` et réveille la tâche ; la session reprend avec la
  réponse comme message opérateur ;
- pas de timeout automatique (comportement produit actuel conservé), mais une
  tâche garée n'immobilise plus les autres tâches ni le worker.

Cette mécanique s'applique aux trois agents (coder, browser, resolver) via le
même outil/contrat.

### 5. Prompts, documentation et Observatoire

- `agents/resolver.md`, `harness/skills/resolution-method.md`,
  `harness/skills/source-discovery.md` :
  - décrivent le catalogue canonique (`catalog_inventory`), les profils et
    alias comme données ;
  - suppriment les exemples d'institutions figés et les règles qui affirment
    un état (« done sans source = PR en attente ») ;
  - décrivent le contrat de mission (`verification_query`, `finish_source`,
    pas de PR pour un abandon) ;
  - expliquent que `catalog_search` peut rapporter des erreurs par source et
    qu'une erreur n'est pas un trou de couverture.
- `agents/coder.md`, `agents/browser.md` : mission de source = `finish_source`
  obligatoire ; PR uniquement pour `added` ; aucun PR de documentation seule
  pour un abandon.
- `docs/SOURCE-REQUEST-TRIAGE.md`, `docs/RESOLVER-ADVERSARIAL.md`,
  `docs/OPERATEUR-TELEGRAM.md` sont mis à jour avec les états finis et le
  stationnement non bloquant.
- Board Observatoire :
  - supprime `_looks_like_open_pr`, `_mission_outcome` par mots-clés et le
    triage textuel ;
  - lit `tasks.outcome`, `tasks.pr_url`, `resolver_requests.status` et
    `pr_state` ;
  - affiche `pr_open` comme attente « sources » (badge PR en revue) ;
  - affiche les issues terminales (`added`, `covered`, `refused`,
    `no_access`, `abandoned`, `failed`, `cancelled`) avec le lien PR ;
  - expose les alias/profils et la santé des sources depuis
    `catalog_inventory`.

## Ce qui reste à trancher par le builder

- nom exact du module d'identité et forme des dataclasses ;
- forme exacte des colonnes JSON `evidence` et du message structuré envoyé au
  Résolveur ;
- détail de la commande CLI d'annulation de demande et du job de vérification
  GitHub ;
- liste exacte des descripteurs à annoter `aliases`/`profile_of` à partir de
  la table actuelle (le plan la détaillera) ;
- tests de migration et de non-régression des endpoints publics.

## Décisions opérateur / appels proposés

- **Politique PR** : aucune PR pour `covered`, `refused`, `no_access`,
  `abandoned` ; PR obligatoire seulement pour `added`, avec vérification
  enregistrée. C'est la réponse directe aux PR « je ne fais rien ».
- **Alias et profils** : les données actuelles de `source_family.py` servent
  de point de départ, migrées dans les descripteurs ; ensuite aucune
  similarité automatique n'est utilisée pour bloquer ou reconnaître une
  source.
- **`review` et demandes legacy ouvertes** : les anciennes demandes `review`,
  `pending` et `running` sont fermées en `cancelled` à la migration et les
  résolutions liées réarmées ; les nouvelles demandes suivent toutes le
  nouveau contrat avec `verification_query`. Les PR ouvertes sont suivies par
  `pr_open`/`pr_state`.
- **Merge et déploiement** : pas de mise à jour automatique du checkout ; une
  PR mergée reste `pr_open` jusqu'au `Catalog.sync()` qui voit le descripteur,
  sauf si l'API GitHub montre que le merge ne contient aucun descripteur. Une
  PR fermée sans merge termine en `failed`, une annulation explicite en
  `cancelled`.
- **Profils** : `profile_of` est déclaré dans le descripteur et transmis par
  `request_source` ; un profil n'hérite ni de l'activation, ni du flag, ni de
  la santé de son parent.
- **Questions opérateur** : pas d'expiration automatique, mais plus aucun
  worker bloqué ; une seule question affichée par agent, les suivantes
  attendent en base et les tâches sont garées.
