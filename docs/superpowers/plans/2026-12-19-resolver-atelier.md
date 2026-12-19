# Refonte Résolveur ↔ Atelier — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Supprimer les demandes de sources impossibles, les missions sans issue et les PR sans valeur en portant l'identité, le cycle de vie et les transitions du dialogue Résolveur ↔ Atelier par des données structurées.

**Architecture:** Les descripteurs YAML portent alias et filiation de profil ; un module `source_identity.py` les résout. Une table de demande structurée (états finis), une création transactionnelle et des événements catalogue/GitHub remplacent les heuristiques textuelles. Les outils Résolveur/Atelier exposent ces états ; `ask_operator` gare la tâche au lieu de bloquer le worker.

**Tech Stack:** Python, Pydantic, FastAPI, SQLite (migrations additives), Stirrup tools, vanilla TS/React (board), pytest, ruff.

**Spec:** `docs/superpowers/specs/2026-12-19-resolver-atelier-design.md`

## Global Constraints

- Aucune table statique d'alias/suffixes, aucune similarité de noms (Jaccard) et aucune lecture de note/texte comme vérité ou blocage.
- Une PR n'est ouverte que pour `finish_source(outcome="added")`, avec `pr_url` et `verification` obligatoires ; aucun PR pour `covered`, `refused`, `no_access`, `abandoned`.
- Une PR mergée reste `pr_open` jusqu'à ce que `Catalog.sync()` voie le descripteur dans le checkout local ; pas de `git pull` automatique. Si l'API GitHub montre que la PR mergée ne touche aucun descripteur/connecteur, la demande passe `failed`.
- Migration : `pending`/`running`/`review` legacy → `cancelled` ; `done` → `added` si la source est disponible/activée, sinon `abandoned` ; `covered`/`failed` inchangés ; réveiller les résolutions impactées sans boucle de réparation périodique.
- `Engine.search`, `/search` et `/search/stream` gardent leur contrat public ; seul le rapport interne par source est ajouté.
- `profile_of` n'hérite ni d'`enabled`, ni d'un flag, ni de la santé, ni du périmètre de recherche du parent.
- Questions opérateur : une seule question affichée par agent, pas de timeout, mais la tâche est garée et le worker immédiatement libre ; aucune boucle `sleep` d'attente dans un outil.
- Tests hors ligne uniquement (GitHub/Telegram/connecteurs simulés). Tous les tests et `ruff check src tests harness/helpers` passent avant chaque commit.
- Aucune copie/proxy/miroir d'image ; les URLs restent celles des institutions.

## Review Focus

- PR source mergée mais checkout non mis à jour : la demande ne doit pas passer `failed` ; elle reste `pr_open` jusqu'au prochain `Catalog.sync()`.
- Identité : alias en collision, cycle `profile_of`, parent désactivé/flaggé, id dérivé (`<source>_...`) sans `profile_of`, identifiants de contournement.
- `catalog_search` : source en `error`/`timeout`/`blocked`/`skipped` ne doit jamais produire « aucun résultat » ni conclure à un trou ; filtres date/type qui vident les assets ne sont pas une erreur source.
- `ask_operator` : deux tâches du même agent, deux questions en file, réponse qui réveille la bonne tâche, double appel idempotent de la même tâche, worker libre.
- Migration/DB : idempotence, plusieurs résolutions liées à la même source, pas de double réveil ni de double reset budget, contrainte transactionnelle anti-doublon de mission active.

## File Structure

- `src/mnemosyne/source_identity.py` — résolution canonique des sources (ids, alias, profils, validation).
- `src/mnemosyne/resolver/source_requests.py` — domaine du cycle de vie des demandes/missions, transitions, migration et synchro PR.
- `src/mnemosyne/agents/source_mission.py` — outil `finish_source` et validation du contrat de mission.
- `src/mnemosyne/engine.py` — `SearchReport`, statut par source ; `search` conserve son contrat.
- `src/mnemosyne/resolver/agent.py` — outils/prompts de demande de source et inventaire sync.
- `src/mnemosyne/agents/supervisor.py`, `heartbeat/jobs.py`, `heartbeat/scheduler.py` — fin de mission structurée, réveil et job PR.
- `src/mnemosyne/operator/telegram.py`, providers d'outils — question opérateur garée.
- `src/mnemosyne/observatory/board.py`, prompts/docs — affichage et consignes alignés sur les données.

---

### Task 1: Identité canonique des sources

**Files:**
- Modify: `src/mnemosyne/models.py` (`SourceDescriptor`)
- Create: `src/mnemosyne/source_identity.py`
- Modify: `src/mnemosyne/catalog/registry.py` (validation au chargement)
- Modify: `config/sources/gallica.yaml`, `gallica_agences_photos.yaml`, `gallica_estampes_affiches.yaml`, `gallica_presse.yaml`, `la_contemporaine_argonnaute.yaml`, `musee_petrole_pechelbronn.yaml`, `paris_musees.yaml`, `wikimedia_commons_photos.yaml`
- Test: `tests/test_source_identity.py`

**Interfaces:**
- Produces: `SourceIdentity(canonical_id, root_id, relation, descriptor)`,
  `resolve_source_identity(descriptors, raw_id) -> SourceIdentity`,
  `validate_source_request(descriptors, raw_id, *, profile_of=None, specialisation=False, reason="") -> SourceIdentity`,
  `is_workaround_source_id(source_id) -> bool`,
  `validate_descriptor_catalog(descriptors) -> None`.

- [ ] **Step 1: Write failing identity tests**

Créer `tests/test_source_identity.py` avec : résolution exacte/alias ; alias d'un id inconnu ; `gallica_presse_agences` refusé si `profile_of` absent ; `profile_of="gallica"` accepté seulement avec `specialisation=True` et `reason` non vide ; `gallica_browser` refusé ; cycle `profile_of` rejeté ; deux descripteurs avec le même alias rejeté ; alias égal à un id rejeté ; `root_id` remonte `gallica_presse` → `gallica`.

- [ ] **Step 2: Run the tests and confirm failure**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_source_identity.py`
Expected: FAIL (`ModuleNotFoundError: mnemosyne.source_identity`).

- [ ] **Step 3: Implementer l'identité**

Ajouter `aliases: list[str] = Field(default_factory=list)` et `profile_of: str | None = None` à `SourceDescriptor`.
Implémenter `source_identity.py` sans table globale : alias et profils lus uniquement depuis les descripteurs passés. Relations retournées : `exact`, `alias`, `profile`, `unknown`.
Règle de validation : un id inconnu commençant par `<id_ou_alias_existant>_` exige `profile_of` vers la racine existante, `specialisation=True` et un `reason` non vide ; sinon `SourceIdentityError` cite la source existante. `validate_descriptor_catalog` vérifie alias uniques/≠ ids et cycles `profile_of`.
Ajouter dans les YAML : `aliases` pour `gallica` (`gallica_bnf`), `la_contemporaine_argonnaute` (`la_contemporaine`), `paris_musees` (`paris_en_images`), `musee_petrole_pechelbronn` (`pechelbronn_petrole`, `musee_francais_du_petrole`) ; `profile_of: gallica` pour `gallica_agences_photos`, `gallica_estampes_affiches`, `gallica_presse` ; `profile_of: wikimedia` pour `wikimedia_commons_photos`. Les alias dont la cible n'existe pas (`terre_blanche`, `michelin_heritage`) ne sont pas migrés.
`Catalog.load_descriptors` appelle la validation et ignore proprement (log erreur) les descripteurs en conflit sans faire tomber le heartbeat.

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_source_identity.py tests/test_catalog.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/models.py src/mnemosyne/source_identity.py src/mnemosyne/catalog/registry.py config/sources tests/test_source_identity.py
git commit -m "feat(sources): identité canonique des sources dans les descripteurs"
```

---

### Task 2: Persistance et cycle de vie structuré des demandes

**Files:**
- Modify: `src/mnemosyne/db.py` (colonnes, index partiels, migration legacy, primitives)
- Create: `src/mnemosyne/resolver/source_requests.py`
- Test: `tests/test_source_requests.py`, `tests/test_db_migration.py`, adapter les tests qui lisent `_ready_to_wake`

**Interfaces:**
- Produces:
  - `ACTIVE_STATES = {"open", "pr_open"}`, `TERMINAL_STATES = {"added", "covered", "refused", "no_access", "abandoned", "failed", "cancelled"}` ;
  - `create_source_mission(db, *, resolver_task_id, sentence_id, source_id, source_name, requested_source_id=None, profile_of=None, api_url="", verification_query="", reason="", agent="coder", objective: str) -> tuple[int, int]` (task_id, request_id, transaction unique) ;
  - `link_existing_mission(db, *, resolver_task_id, sentence_id, source_id, source_name, agent_task_id) -> int` ;
  - `record_mission_outcome(db, agent_task_id, *, outcome, summary, evidence, pr_url=None, canonical_source_id=None, verification=None) -> list[int]` (resolver ids rendus prêts) ;
  - `mark_mission_failed(db, agent_task_id, reason) -> list[int]` ;
  - `cancel_request(db, request_id, *, actor, reason) -> int | None` ;
  - `mark_resolver_ready_if_idle(db, resolver_task_id) -> bool` ;
  - `Database.has_pr_open_requests() -> bool` et `Database.pr_open_requests() -> list[dict]`.
- Database: `tasks` gagne `source_id`, `outcome`, `pr_url`, `ready_at` ; `resolver_requests` gagne `requested_source_id`, `profile_of`, `api_url`, `verification_query`, `pr_url`, `pr_state`, `evidence`, `closed_by`. Index uniques partiels anti-doublon actif.

- [ ] **Step 1: Write failing schema/domain tests**

Dans `tests/test_source_requests.py` : création mission+demande atomique (une seule transaction ; une exception de contrainte ne laisse pas de tâche orpheline) ; doublon de mission active rejeté ; liaison de deux résolutions à une même mission sans nouvelle tâche ; `record_mission_outcome("added")` avec `pr_url` → demande `pr_open`, `pr_state="open"` ; outcomes terminaux → demande terminale et `ready_at` posé seulement quand il n'y a plus de demande active, budget réinitialisé une fois ; `cancel_request` sur `open`/`pr_open` → `cancelled` et réveil ; `mark_mission_failed` → `failed`.
Dans `tests/test_db_migration.py` : une base v1 avec demandes `pending`, `running`, `review`, `done`, `covered`, `failed` migre vers `cancelled`, `cancelled`, `cancelled`, `added`/`abandoned`, `covered`, `failed` ; les résolutions couplées reçoivent `ready_at` ; relancer la migration ne change rien (marqueur `kv` `source_requests_v2`).

- [ ] **Step 2: Run tests and confirm failure**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_source_requests.py tests/test_db_migration.py`
Expected: FAIL sur colonnes/fonctions absentes.

- [ ] **Step 3: Implementer schéma, migration et domaine**

Dans `Database._migrate` : ajouter colonnes via `ALTER TABLE` idempotent ; créer les index uniques partiels (`(resolver_task_id, source_id)` actif et `tasks(source_id)` actif) ; exécuter la migration legacy dans une transaction marquée par `kv/source_requests_v2` (mapping strict ci-dessus, preuve JSON pour les lignes migrées, réveil `ready_at` des résolutions sans demande active, reset budgets via la méthode existante).
Créer `resolver/source_requests.py` avec les fonctions ci-dessus : toutes les transitions d'abord en base dans une transaction ; `record_mission_outcome` écrit `tasks.outcome`/`pr_url`, met à jour les demandes liées et appelle `mark_resolver_ready_if_idle` quand toutes sont terminales ; `evidence` est un JSON court `{summary, evidence, verification, canonical_source_id, pr_url}`.
Remplacer dans `Database` `set_resolver_ready`/`next_ready_resolver`/`clear_resolver_ready` pour utiliser `tasks.ready_at` et non plus `_ready_to_wake` dans le payload. Adapter les assertions existantes (`tests/test_resolver_flow.py`) à `ready_at`.

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_source_requests.py tests/test_db_migration.py tests/test_resolver_flow.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/db.py src/mnemosyne/resolver/source_requests.py tests/test_source_requests.py tests/test_db_migration.py tests/test_resolver_flow.py
git commit -m "feat(resolver): cycle de vie structuré des demandes de sources"
```

---

### Task 3: Rapport par source dans `catalog_search`

**Files:**
- Modify: `src/mnemosyne/engine.py`
- Modify: `src/mnemosyne/resolver/agent.py` (formatage `catalog_search` seulement)
- Test: `tests/test_search_report.py`, adapter `tests/test_resolver_agent.py` si les messages changent

**Interfaces:**
- Produces: `SourceSearchStatus(source_id, status, error=None, asset_count=0)` avec `status` ∈ `ok|empty|error|blocked|skipped|timeout` ; `SearchReport(assets, sources)` ; `async Engine.search_report(query, source_ids=None, limit=20, *, date_from=None, date_to=None) -> SearchReport`. `Engine.search` délègue et retourne `report.assets`.

- [ ] **Step 1: Write failing report tests**

Dans `tests/test_search_report.py` : connecteur qui renvoie 1 asset → `ok`/`asset_count=1` ; liste vide → `empty` ; exception `RuntimeError("HTTP 403")` → `error` avec message sans casser les autres sources ; `asyncio.TimeoutError` → `timeout` ; gouverneur bloqué (`Governor.allowed("search")` faux) → `blocked` ; source inconnue/désactivée/flaggée demandée explicitement → `skipped` ; lorsque toutes les sources sont en erreur, le résultat `catalog_search` contient un avertissement explicite et ne présente pas « aucun résultat » comme un trou de couverture.

- [ ] **Step 2: Run tests and confirm failure**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_search_report.py`
Expected: FAIL (`search_report` absent).

- [ ] **Step 3: Implementer le rapport**

Dans `engine.py`, extraire `async _search_one_report(...) -> tuple[list[Asset], SourceSearchStatus]` : classer disabled/flaggé/inconnu en `skipped`, quota en `blocked`, timeout en `timeout`, exception en `error`, vide en `empty`, succès en `ok`. `search_report` construit les statuts pour chaque source demandée (ou toutes les sources actives), agrège/normalise/déduplique comme `search()` sans changer ce dernier. `search_stream` continue d'utiliser le chemin assets.
Dans `catalog_search_exec` : utiliser `engine.search_report`, inclure un bloc `Sources` listant `id: status (message)` et un avertissement si une source est `error/blocked/timeout/skipped` ; ne pas qualifier de trou de couverture un résultat vide dont une source a échoué. Les filtres date/document_type continuent de s'appliquer après l'agrégation.

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_search_report.py tests/test_search_api.py tests/test_search_stream.py tests/test_resolver_agent.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/engine.py src/mnemosyne/resolver/agent.py tests/test_search_report.py tests/test_resolver_agent.py
git commit -m "feat(search): statut par source dans catalog_search"
```

---

### Task 4: Contrat `request_source` / `catalog_inventory` / `wait_for_sources`

**Files:**
- Modify: `src/mnemosyne/resolver/agent.py`
- Test: `tests/test_resolver_agent.py`, `tests/test_resolver_flow.py`

**Interfaces:**
- `RequestSourceParams` gagne `verification_query: str` (obligatoire, `min_length=3`) et `profile_of: str | None = None`.
- `request_source_exec` consomme `validate_source_request` (Task 1) et `create_source_mission`/`link_existing_mission` (Task 2).
- `catalog_inventory` utilise `SourceIdentity` et affiche les demandes avec statuts/PR structurés ; `wait_for_sources` lit les demandes `open`/`pr_open`.

- [ ] **Step 1: Write failing contract tests**

`tests/test_resolver_agent.py` : `verification_query` absent → validation Pydantic refusée ; source existante/alias (`gallica_bnf`, `gallica`) → refus avec renvoi vers la source canonique ; `gallica_presse_contenu` sans `profile_of` → refus avec mention `gallica_presse` ; `profile_of="gallica_presse"` + `specialisation=True` + `reason` → accepté et payload de mission contient `profile_of` et `verification_query` ; contournement `_browser`/`_fetch` refusé depuis un seul validateur ; doublon actif → liaison à la mission existante sans nouvelle tâche ; `catalog_inventory` montre alias, `profile_of`, santé et statut des demandes et garde un profil (`gallica_presse`) visible même si son parent est désactivé/flaggé ; `wait_for_sources` accepte `open`/`pr_open` et refuse une demande terminale.

- [ ] **Step 2: Run tests and confirm failure**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_resolver_agent.py -k "request_source or wait_for_sources or catalog_inventory"`
Expected: FAIL sur les nouveaux champs/comportements.

- [ ] **Step 3: Implementer le contrat Résolveur**

Supprimer de `request_source_exec` `_same_source` (Jaccard), les boucles `source_family`, les listes de suffixes et les anciennes vérifications d'alias ; conserver uniquement les contrôles d'URL/format légitimes. Résoudre l'identité via `validate_source_request`, puis : si identité connue → `_fail` structuré indiquant la source canonique/commande `catalog_toggle` ; si mission active même source → lier ; sinon valider `verification_query`/`profile_of` et appeler `create_source_mission` (transaction unique avec objectif de mission contenant le contrat).
Mettre à jour `catalog_inventory` pour exposer `canonical_id`, `aliases`, `profile_of`, `root_id`, santé (`state`, `last_error`, `failure_count`), flags et demandes `status/evidence/pr_url/pr_state`. Mettre à jour `wait_for_sources` et sa description pour les statuts `open`/`pr_open` ; supprimer les mentions « toutes terminales » si une demande est encore active.

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_resolver_agent.py tests/test_resolver_flow.py tests/test_source_requests.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/resolver/agent.py tests/test_resolver_agent.py tests/test_resolver_flow.py
git commit -m "feat(resolver): contrat de demande de source vérifiable"
```

---

### Task 5: `finish_source` et fin de mission Atelier structurée

**Files:**
- Create: `src/mnemosyne/agents/source_mission.py`
- Modify: `src/mnemosyne/dev/agent.py`, `src/mnemosyne/dev/tools.py`, `src/mnemosyne/agents/browser_agent.py`
- Modify: `src/mnemosyne/agents/supervisor.py` (supprimer `_looks_like_open_pr`/classification textuelle)
- Test: `tests/test_source_mission.py`, `tests/test_resolver_requests.py`, `tests/test_finish_tool.py`

**Interfaces:**
- `FinishSourceParams(outcome: Literal["added","covered","refused","no_access","abandoned"], summary, evidence, pr_url=None, canonical_source_id=None, verification=None)`.
- `build_finish_source_tool(config, db, task_id) -> Tool` ; pour les missions `payload.kind == "resolver_source"`, les agents coder/browser reçoivent ce second finish tool en plus du `finish` natif.
- `finish_source` valide : `added` exige `pr_url` GitHub et `verification` ; `covered` exige `canonical_source_id` existant ; les autres exigent `evidence` non vide. Il appelle `record_mission_outcome` et retourne un succès de fin de session.

- [ ] **Step 1: Write failing mission tests**

`tests/test_source_mission.py` : outil sur tâche non-source → échec ; `added` sans `pr_url`/`verification` → échec ; `added` valide → `tasks.outcome="added"`, demande `pr_open`, `pr_url`/`evidence` enregistrés ; `covered` sans source canonique existante → échec ; `covered/refused/no_access/abandoned` → demande terminale et résolution réarmée sans PR ; une mission source fermée par le `finish` natif sans `finish_source` → `failed` par le superviseur (pas de devinette de note) ; une mission `finish_source` ne crée jamais de branche/PR pour un abandon.
`tests/test_finish_tool.py` : le coder/browser garde le `finish` natif et reçoit `finish_source` seulement sur mission source ; le résolveur garde `finish` + `wait_for_sources`.

- [ ] **Step 2: Run tests and confirm failure**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_source_mission.py tests/test_finish_tool.py`
Expected: FAIL (outil absent, tests finish à adapter).

- [ ] **Step 3: Implementer `finish_source` et le superviseur**

Créer `agents/source_mission.py` avec le modèle, la validation et l'exécuteur qui appelle `record_mission_outcome` de Task 2. Dans `run_dev_agent`/`run_browser_agent`, construire la liste `finish_tool=[SIMPLE_FINISH_TOOL, finish_source]` uniquement si la tâche lue en base a `payload.kind == "resolver_source"` (sinon garder le finish natif) ; laisser `ask_operator` comme outil ordinaire jusqu'à Task 7.
Dans `supervisor.py`, remplacer `_complete_resolver_dependencies` et `_looks_like_open_pr` par une finalisation qui lit `tasks.outcome` : si une mission source se ferme sans `finish_source`, appeler `mark_mission_failed` avec preuve ; si outcome déjà écrit, ne rien reclasser ; ne plus lire la note pour décider `review`/`failed`. Mettre à jour `tests/test_resolver_requests.py` et `tests/test_observatory_board.py` qui testaient l'ancien texte `review`.

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_source_mission.py tests/test_finish_tool.py tests/test_resolver_requests.py tests/test_supervisor*.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/agents/source_mission.py src/mnemosyne/dev/agent.py src/mnemosyne/dev/tools.py src/mnemosyne/agents/browser_agent.py src/mnemosyne/agents/supervisor.py tests/test_source_mission.py tests/test_finish_tool.py tests/test_resolver_requests.py tests/test_observatory_board.py
git commit -m "feat(atelier): fin de mission source structurée sans PR inutile"
```

---

### Task 6: Transitions catalogue/GitHub et annulation CLI

**Files:**
- Modify: `src/mnemosyne/catalog/registry.py`, `src/mnemosyne/resolver/source_requests.py`, `src/mnemosyne/agents/supervisor.py`
- Modify: `src/mnemosyne/heartbeat/jobs.py`, `src/mnemosyne/heartbeat/scheduler.py`
- Modify: `src/mnemosyne/cli.py`
- Test: `tests/test_source_requests.py`, `tests/test_heartbeat_agents.py` (ou `tests/test_heartbeat_handlers.py`)

**Interfaces:**
- `apply_catalog_sources(db, descriptors, flags=None) -> list[int]` : toute demande `pr_open` dont la source est disponible (`enabled`, non flaggée) passe `added` et réveille la résolution si idle.
- `refresh_pr_states(config, db, *, fetch=None) -> list[int]` : `fetch(method, url, headers) -> awaitable[dict]` injectable ; gère `open/merged/closed`, fichiers de PR ; sortie `["failed"]` si fermée sans merge ou mergée sans descripteur/connecteur, `pr_state="merged"` mais reste `pr_open` sinon.
- Job heartbeat `source_requests` enregistré dans `jobs.py`, planifié par `scheduler.py` uniquement tant qu'il existe des demandes `pr_open` (indépendant de `resolver.enabled`).
- CLI : `mnemosyne resolve cancel-request <request_id> --reason TEXT`.

- [ ] **Step 1: Write failing transition tests**

Dans `tests/test_source_requests.py` : `Catalog.sync()` avec un descripteur désormais disponible et `config.resolver.enabled=False` fait passer une demande `pr_open` → `added` et pose `ready_at` sans exiger le handler Résolveur ; une source `enabled: false` ou flaggée ne transitionne pas ; PR `open` → reste `pr_open`/`pr_state=open` ; PR `closed` non mergée → `failed` ; PR `merged` sans fichier `config/sources/...`/connecteur → `failed` ; PR `merged` avec descripteur → `pr_state=merged` et reste `pr_open` tant que `Catalog.sync()` n'a pas vu la source ; `fetch` en erreur laisse l'état inchangé ; le job heartbeat ne tourne pas sans `pr_open`. CLI cancel : statut `cancelled`, preuve acteur/raison, résolution réarmée.

- [ ] **Step 2: Run tests and confirm failure**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_source_requests.py tests/test_heartbeat_agents.py`
Expected: FAIL sur transitions/job/CLI absents.

- [ ] **Step 3: Implementer les transitions et le job**

Brancher `Catalog.sync()` sur `apply_catalog_sources` (avec flags actifs) après l'upsert, sans dépendre de `resolver.enabled`. Implémenter `refresh_pr_states` avec parsing d'URL PR GitHub, appels REST `/repos/.../pulls/<n>` et `/files` via `httpx.AsyncClient` (token `github_token` vault/env, `fetch` injectable pour les tests), sans faire échouer le job sur erreur réseau. Enregistrer le handler `source_requests` et l'enqueue conditionnel dans le scheduler (une seule job ouverte, intervalle 60 s, seulement si `db.has_pr_open_requests()`). Ajouter la sous-commande CLI et sa fonction qui appelle `cancel_request`. Mettre à jour les messages de réveil pour inclure les états/évidences structurés et retirer l'appel `reconcile_resolver_requests` du handler Résolveur (les transitions catalogue le remplacent).

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_source_requests.py tests/test_heartbeat_agents.py tests/test_resolver_agent.py tests/test_source_mission.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/catalog/registry.py src/mnemosyne/resolver/source_requests.py src/mnemosyne/agents/supervisor.py src/mnemosyne/heartbeat/jobs.py src/mnemosyne/heartbeat/scheduler.py src/mnemosyne/cli.py tests/test_source_requests.py tests/test_heartbeat_agents.py
git commit -m "feat(resolver): transitions catalogue/GitHub et annulation explicite"
```

---

### Task 7: `ask_operator` non bloquant

**Files:**
- Modify: `src/mnemosyne/operator/telegram.py`, `src/mnemosyne/operator/models.py`
- Modify: `src/mnemosyne/resolver/agent.py`, `src/mnemosyne/dev/tools.py`, `src/mnemosyne/dev/agent.py`, `src/mnemosyne/agents/browser_agent.py`
- Test: `tests/test_operator.py`, `tests/test_resolver_agent.py`, `tests/test_finish_tool.py`

**Interfaces:**
- `register_ask(db, *, agent, task_id, question, options, image_url=None) -> dict` : idempotent pour une même tâche, enregistre le message agent→operator + `operator_asks`, retourne `{ask_id, status: "pending", queued}` sans attendre.
- Chaque provider expose `ask_operator_tool() -> Tool` (finish tool) ; `ask_operator` n'est plus un outil ordinaire. Le résolveur reçoit `finish_tool=[SIMPLE_FINISH_TOOL, wait_for_sources_tool(), ask_operator_tool()]` ; coder/browser reçoivent `[SIMPLE_FINISH_TOOL, ask_operator_tool(), finish_source_tool si mission source]`.

- [ ] **Step 1: Write failing non-blocking tests**

Dans `tests/test_operator.py` : `register_ask` retourne immédiatement sans réponse ; deux tâches du même agent créent deux questions en base ; `next_ask_to_send`/`send_due_asks` n'envoient que la première tant que la première n'a pas de réponse ; après `handle_update` de la première, la seconde est envoyée ; la réponse poste dans la boîte de la bonne tâche et la réveille ; double appel de la même tâche retourne le même `ask_id` ; aucune boucle d'attente (tester que l'appel revient même sans réponse opérateur, en `[0, 1s)`).
Dans `tests/test_resolver_agent.py` : l'outil `ask_operator` est un finish tool et fait sortir de la liste des outils ordinaires ; après son appel, `next_task` peut prendre une autre tâche du même agent ; la tâche garée reste exclue tant que la question est ouverte. Adapter `tests/test_finish_tool.py` : les finish tools contiennent `finish` natif, `ask_operator` et `finish_source` sur mission source ; aucun outil `ask_operator` ordinaire.

- [ ] **Step 2: Run tests and confirm failure**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_operator.py tests/test_resolver_agent.py tests/test_finish_tool.py`
Expected: FAIL sur `register_ask`/finish tools.

- [ ] **Step 3: Implementer le stationnement des questions**

Remplacer `ask_operator`/`_wait_for_ask` bloquants par `register_ask` sans boucle ; supprimer la boucle `while … sleep` d'attente d'une question précédente. Les exécuteurs des trois providers appellent `register_ask` via un `Tool` finish qui retourne un succès « question enregistrée, session en pause » ; la toolbox ordinaire ne contient plus `ask_operator`. Dans les créations d'Agent, passer les finish tools requis selon le type de tâche. Vérifier que la réponse `_deliver` reste inchangée (mailbox + `answer_ask`) et que `next_task` gare déjà les tâches avec ask pending ; ajouter un test d'intégration minimal tâche garée → autre tâche prise → réponse → reprise.

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_operator.py tests/test_resolver_agent.py tests/test_finish_tool.py tests/test_heartbeat_agents.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/operator/telegram.py src/mnemosyne/operator/models.py src/mnemosyne/resolver/agent.py src/mnemosyne/dev/tools.py src/mnemosyne/dev/agent.py src/mnemosyne/agents/browser_agent.py tests/test_operator.py tests/test_resolver_agent.py tests/test_finish_tool.py tests/test_heartbeat_agents.py
git commit -m "feat(operator): question opérateur garée sans bloquer le worker"
```

---

### Task 8: Board, prompts, suppression des anciennes rustines et vérification finale

**Files:**
- Modify: `src/mnemosyne/observatory/board.py`, `src/mnemosyne/resolver/queue.py` (retirer `catalog_inventory` mort), `src/mnemosyne/db.py`, `src/mnemosyne/agents/supervisor.py` (nettoyage imports/méthodes legacy)
- Delete: `src/mnemosyne/source_family.py` (et imports restants)
- Modify: `web/src/lib/board.ts`, `web/src/components/BoardCard.tsx` (classes/libellés des nouveaux outcomes)
- Modify: `agents/resolver.md`, `agents/coder.md`, `agents/browser.md`, `harness/skills/resolution-method.md`, `harness/skills/source-discovery.md`, `docs/SOURCE-REQUEST-TRIAGE.md`, `docs/RESOLVER-ADVERSARIAL.md`, `docs/OPERATEUR-TELEGRAM.md`
- Modify tests board/prompts (`tests/test_observatory_board.py`, `tests/test_observatory.py`, éventuels tests `source_family`)
- Test/verify: suite complète, ruff, build web si types board modifiés

**Interfaces:**
- Board lit `tasks.outcome`, `tasks.pr_url`, `resolver_requests.status/pr_url/pr_state/evidence` ; plus de `_mission_outcome` par mots-clés, plus de `_looks_like_open_pr`, plus de triage textuel ni d'alias statique.
- `db.py`/tools n'importent plus `source_family` ; aucune référence à `_ready_to_wake` ou à `reconcile_resolver_requests`.
- Prompts : `request_source` exige `verification_query` + `profile_of` si spécialisation ; `finish_source` obligatoire ; pas de PR pour abandon ; `catalog_search` avertit sur erreurs par source.

- [ ] **Step 1: Write/adjust failing board/prompt tests**

Mettre à jour `tests/test_observatory_board.py` : mission `outcome=added`/`pr_url` affichée structurée ; attente `pr_open` visible comme attente sources avec lien PR ; demande `cancelled/refused/no_access` affichée sans lire la note ; warmup/archivées toujours exclues ; aucune dépendance à `source_family`. Ajouter un test grep ou test de registre : plus d'import `source_family` dans `src`, `reconcile_resolver_requests`/`_looks_like_open_pr`/`_ready_to_wake` absents du code (hors migration historique si besoin), et prompts contiennent les nouvelles consignes (`verification_query`, `finish_source`, interdiction PR abandon).

- [ ] **Step 2: Run tests and confirm failure**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_observatory_board.py tests/test_source_identity.py`
Expected: FAIL sur champs structurés/consignes.

- [ ] **Step 3: Implementer board, prompts et nettoyage**

Réécrire `board.py` : `_mission_outcome` supprimé, `outcome` lu dans `tasks.outcome` ; `_resolver_card` traite `open`/`pr_open` comme attente `sources` (badge distinct PR en revue) et affiche les issues terminales structurées ; `_triage_missions` supprimé (ou remplacé par les seules données canoniques si le board en a besoin) ; exposer `temporary_flags` et états sources sans alias statique.
Supprimer `source_family.py`, les imports et méthodes legacy (`_looks_like_open_pr`, `reconcile_resolver_requests`, `complete_resolver_requests_for_agent_task` si plus utilisées, `_ready_to_wake`, `queue.catalog_inventory` mort) ; s'assurer que la migration Task 2 suffit pour les anciennes données.
Mettre à jour les prompts/docs listés : catalogue canonique, `verification_query`, `profile_of`, `finish_source`, aucune PR pour abandon/refus/couverture, `catalog_search` par source, `ask_operator` qui met en pause sans bloquer. Retirer les exemples d'institutions figés et les affirmations d'état fausses.
Mettre à jour les composants web/types si le board retire/renomme des champs ; vérifier le build front si modifié.

- [ ] **Step 4: Full verification**

Run:
```bash
PYTHONPATH=src .venv/bin/pytest -q
.venv/bin/ruff check src tests harness/helpers
cd web && npm run build   # seulement si web/ modifié ; sinon ignorer
git status --short
```
Expected: tous les tests passent, ruff propre, build web OK si modifié, working tree propre (sauf artéfacts ignorés).

- [ ] **Step 5: Commit**

```bash
git add src tests agents harness docs web
git commit -m "refactor(resolver-atelier): board et prompts alignés sur l'état structuré"
```
