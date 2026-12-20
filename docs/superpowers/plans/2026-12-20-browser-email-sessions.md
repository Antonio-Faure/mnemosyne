# Sessions navigateur et e-mail durables — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rendre durables et fiables les envois d'e-mails, les approbations, les attentes IMAP, les questions opérateur et les sessions Chrome de l'agent navigateur, avec des états structurés et des transitions atomiques/idempotentes.

**Architecture:** Un modèle `email_sends` porte brouillon, hash du message complet, approbation opérateur, `sending`/`sent`/rebonds ; les questions et attentes sont des enfants de tâche à cycle de vie fermé et idempotent. `wait_for_email`/`request_email_approval` deviennent des outils de fin. Une couche `browser/session.py` unique possède CDP, bail, cache cookies et retry 403 ; l'entrypoint supervise Chrome.

**Tech Stack:** Python 3.11+, Pydantic, SQLite WAL (migrations additives), FastAPI/httpx, IMAP (`imaplib`), Stirrup tools, shell (entrypoint), pytest, ruff.

**Spec:** `docs/superpowers/specs/2026-12-20-browser-email-sessions-design.md`

## Global Constraints

- `message_hash` couvre le message sortant complet canonique `{to, cc, subject, body}` (adresses normalisées minuscules, lignes `\n`, ordre des destinataires conservé) ; toute modification invalide l'approbation.
- Au plus **un envoi actif** (`draft`, `pending_approval`, `approved`, `sending`) par tâche ; un envoi `sent`/`failed`/`rejected`/`cancelled` reste en historique.
- Tout e-mail rédigé par un agent vers une institution exige l'approbation opérateur du brouillon exact ; seuls les e-mails transactionnels générés par les sites (codes de vérification) en sont exclus. La contradiction de `docs/OPERATEUR-TELEGRAM.md` est corrigée.
- `identity.agent_email` est l'adresse unique ; l'utilisateur IMAP doit lui correspondre (normalisé) ; `wait_for_email` et `request_email_approval` refusent tôt si le watcher ou l'identité n'est pas prêt.
- Une PR/approbation ne s'applique jamais à un brouillon modifié ; un tap tardif sur une question fermée est rejeté.
- Après un envoi commencé (`begin_email_send` → `sending`), un crash impose de vérifier Gmail « Envoyés » avant toute reprise ; jamais de renvoi aveugle.
- Les attentes e-mail et questions sont des enfants de tâche : elles naissent et meurent avec elle, sans message/attente orphelin bloquant un canal ou un worker ; elles sont annulables par l'opérateur sans éditer la base.
- Idempotence de livraison e-mail : clé `(wait_id, uidvalidity, uid)` + Message-ID si connu ; chaque attente a son plancher de scan propre (`sent_at - 1 h` pour un `send_id`, `created_at - 1 h` sinon) et son `last_checked_uid`.
- Un seul pilote Chrome/CDP à la fois : la récolte de cookies prend le bail/verrou CDP (échec propre si occupé), ne concurrence jamais une activation navigateur ; le profil Chrome reste la seule vérité durable ; cache cookies mémoire invalidé sur 403.
- Chrome est supervisé/relancé par l'entrypoint ; toute activation navigateur vérifie CDP avant de démarrer.
- Tests hors ligne uniquement (IMAP, CDP, Chrome/Gmail, Telegram simulés) ; `PYTHONPATH=src .venv/bin/pytest -q` et `.venv/bin/ruff check src tests harness/helpers` passent avant chaque commit.
- Aucun secret dans les messages, logs ou commits ; vault/`.env` uniquement. Aucune copie/proxy/miroir d'image.

## Review Focus

- Brouillon modifié (destinataire/Cc/objet/corps) pendant une question d'approbation ou après approbation : aucun envoi possible, question périmée fermée, tap tardif rejeté.
- Réponse arrivant **avant** l'enregistrement de `wait_for_email` (l'agent finit son tour après l'envoi) : l'attente la retrouve via son plancher `scan_since`/`last_checked_uid` ; livraison unique malgré crash/retry et reconstruction `UIDVALIDITY`.
- Crash pendant `sending` (Gmail a envoyé ou non) : la reprise vérifie « Envoyés » ; jamais de second envoi automatique ; `record_email_sent` ou `mark_email_send_failed` puis nouvelle approbation.
- Tâche annulée/terminée avec questions ou attentes en file : toutes fermées avec preuve, marqueurs traités, canal de l'agent et worker libres ; plusieurs tâches du même agent ne se bloquent pas.
- Chrome occupé/arrêté ou bail pris : récolte cookies échoue proprement sans onglet concurrent ; activation navigateur ne démarre pas sans CDP ; Chrome relancé après arrêt ; nouvel essai cookie après 403 re-récolte.

## File Structure

- `src/mnemosyne/email_store.py` (nouveau) — schéma logique/domaine des envois, hash canonique, transitions et fermeture enfants.
- `src/mnemosyne/mailwatch.py` — veille IMAP idempotente, identité, filigranes, timeouts.
- `src/mnemosyne/operator/telegram.py`, `operator/models.py` — questions, approbation e-mail, livraison/réponse atomique.
- `src/mnemosyne/agents/browser_agent.py` — outils e-mail (`draft_email`, `request_email_approval`, `begin_email_send`, `record_email_sent`, `mark_email_send_failed`), `wait_for_email` en outil de fin, préflight/harness.
- `src/mnemosyne/browser/session.py` (nouveau) — CDP, verrou/bail, cookies, retry 403 ; `docker/chrome-supervisor.sh`.
- `src/mnemosyne/heartbeat/jobs.py`, `scheduler.py`, `agents/supervisor.py`, `cli.py` — readiness, fermeture enfants, commande opérateur.
- `src/mnemosyne/observatory/board.py`, `web/src/**` si types changent — attentes/approbations/attentes e-mail.
- Prompts/docs : `agents/browser.md`, `harness/skills/email-writing.md`, `docs/EMAIL-WAIT.md`, `docs/OPERATEUR-TELEGRAM.md`, `docs/CREDENTIALS.md`, `docs/OUTREACH.md`, `docs/RUNBOOK.md`, `docs/NOMENCLATURE.md`.

---

### Task 1: Modèle durable des envois et des attentes (schéma + domaine)

**Files:**
- Modify: `src/mnemosyne/db.py` (tables/colonnes/index, migration idempotente, primitives transactionnelles)
- Create: `src/mnemosyne/email_store.py`
- Test: `tests/test_email_store.py`, `tests/test_db_migration.py`

**Interfaces:**
- `EMAIL_ACTIVE_STATUSES = frozenset({"draft","pending_approval","approved","sending"})`, `EMAIL_TERMINAL_STATUSES = frozenset({"sent","bounced","failed","rejected","cancelled"})`.
- `canonical_message_hash(to: Sequence[str], cc: Sequence[str], subject: str, body: str) -> str`.
- `create_draft(db, *, task_id, agent, account, to, cc, subject, body) -> dict` ; `edit_draft(db, send_id, *, to=None, cc=None, subject=None, body=None) -> dict` (autorisé sur `draft`/`pending_approval`/`rejected` ; ferme dans la même transaction la question `email_approval` ouverte et son message marqueur en `handled`, puis remet `draft` et recalcule le hash ; refuse `approved`/`sending`/`sent`/`bounced`).
- `set_pending_approval(db, send_id) -> dict`, `apply_approval(db, send_id, *, ask_id, expected_hash, decision) -> bool`, `begin_send(db, send_id) -> dict`, `record_sent(db, send_id, *, message_id=None) -> dict`, `mark_send_failed(db, send_id, *, reason, status="failed") -> dict`, `mark_send_bounced(db, send_id, *, info) -> bool`, `active_send(db, task_id) -> dict|None`, `get_send(db, send_id) -> dict|None`, `close_active_sends_for_task(db, task_id, *, reason) -> int`.
- Les fonctions d'écriture de `email_store` acceptent `commit: bool = True` (défaut) afin que Task 2 puisse les composer avec `operator_asks`/`messages` dans une transaction SQLite unique (`commit=False`, puis commit/rollback par l'appelant).
- Tables : `email_sends` (tous les champs/statuts du design + index unique partiel « un actif par tâche »), `email_waits` enrichie (`send_id`, `account`, `scan_since`, `last_checked_uid`, `matched_uidvalidity`, `matched_uid`, `matched_message_id`, `matched_at`, `closed_by`, `timeout_at`), `email_deliveries` avec uniques `(wait_id, uidvalidity, uid)` et `(wait_id, message_id)` partiel, `operator_asks` enrichie (`kind`, `ref_type`, `ref_id`, `expected_hash`, `closed_at`, `close_reason`).

- [ ] **Step 1: Write failing domain/migration tests**

`tests/test_email_store.py` : hash change sur chaque champ et normalisation adresses/lignes ; un seul actif par tâche (contrainte) ; `edit_draft` d'un brouillon en attente ferme la question/marqueur et remet `draft` ; `edit_draft` refusé sur `approved`/`sending`/`sent` ; approbation exige statut `pending_approval` et hash exact ; `begin_send` exige `approved` + hash égal ; `record_sent` exige `sending` ; `mark_send_failed` exige `sending` ; `close_active_sends_for_task` laisse l'historique et passe les actifs `cancelled` avec preuve.
`tests/test_db_migration.py` : vieille base sans ces tables/colonnes migre additivement, réouvrir ne change rien, index partiels créés.

- [ ] **Step 2: Run tests (fail attendu)**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_email_store.py tests/test_db_migration.py`
Expected: FAIL (`ModuleNotFoundError: mnemosyne.email_store`, colonnes absentes).

- [ ] **Step 3: Implémenter schéma + `email_store.py`**

Ajouter au schéma/migration toutes les colonnes/tables/index ; marqueur `kv` de migration si nettoyage initial. Implémenter les transitions en transactions uniques (`with self._lock`, rollback en erreur) ; jamais de commit partiel entre `email_sends`, `operator_asks` et `messages`. Utiliser `json` pour `to_addresses`/`cc_addresses` et refuser les listes vides/invalides. Enregistrer les événements structurés `email.draft`, `email.submitted`, `email.approved`, `email.rejected`, `email.sent`, `email.bounced` (via `mnemosyne.observatory.events.record` après commit ou dans la transaction si existant).

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_email_store.py tests/test_db_migration.py tests/test_source_requests.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/db.py src/mnemosyne/email_store.py tests/test_email_store.py tests/test_db_migration.py
git commit -m "feat(email): modèle durable des envois, approbations et attentes"
```

---

### Task 2: Cycle de vie des questions, approbation atomique et enfants de tâche

**Files:**
- Modify: `src/mnemosyne/operator/telegram.py`, `src/mnemosyne/operator/models.py`, `src/mnemosyne/db.py`, `src/mnemosyne/cli.py`, `src/mnemosyne/observatory/board.py` (petit ajustement d'attente)
- Test: `tests/test_operator.py`, `tests/test_task_children.py` (nouveau), `tests/test_mailbox.py` si pertinent

**Interfaces:**
- `register_ask(db, *, agent, task_id, question, options, image_url=None, kind="question", ref_type=None, ref_id=None, expected_hash=None) -> dict` : atomique message+ask, idempotent/refusé si tâche terminale, renvoie `{ask_id, status, queued}`.
- `register_email_approval_ask(db, *, send_id, task_id, agent, question, options) -> dict` : transaction unique `draft → pending_approval` + question `kind="email_approval"` `ref_type="email_send"` `ref_id=send_id` `expected_hash=message_hash` + marqueur ; rollback complet sur échec ; options imposées `Valide — envoyer` / `Refuse`.
- `deliver_operator_answer(db, ask_id, answer, *, decision="answer", via="telegram") -> dict|None` : transaction unique : vérifie ask `pending` + tâche `running` ; si `email_approval` applique `email_store.apply_approval` (seulement si hash/ref valides ; `Valide — envoyer` approuve, sinon refuse ; un tap tardif/hash modifié renvoie `None`/stale) ; poste `operator → agent`, marque le marqueur `handled`, passe l'ask `answered` ; idempotent par `ask_id`.
- `Database.close_task_children(task_id, *, reason, kinds=("ask","wait","send")) -> dict` : ferme dans une transaction les questions `pending`, attentes e-mail `pending`, envois actifs de la tâche (statut `cancelled`/preuve, `closed_by="task"`/`operator`), marque les marqueurs `handled` ; appelée par `set_task_status` terminal et `queue cancel` ; ne supprime pas les preuves.
- `Database.close_wait_children(task_id, *, reason, via="operator") -> dict` + commande CLI `mnemosyne queue cancel-wait <task_id> --reason TEXT` pour annuler les questions/attentes sans annuler la tâche, puis réveiller la tâche par message système.
- `next_ask_to_send` joint `tasks` (ignore/ferme les questions de tâche non `running`) ; migration de démarrage ferme les questions/attentes/envois actifs orphelins des tâches terminales/absentes avec marqueur `kv task_children_v1`.

- [ ] **Step 1: Write failing lifecycle tests**

`tests/test_task_children.py` : `set_task_status("cancelled"/"done"/"failed")` ferme questions/attentes/envois et marque marqueurs ; `next_task` ne les voit plus ; `queue cancel` ne laisse aucun ask/wait bloquant ; `next_ask_to_send` ignore une question dont la tâche est terminale ; réponse CLI/Telegram atomique idempotente (double appel ne double pas le message) ; approbation valide seulement si `pending_approval` + hash attendu, refus sinon ; approbation invalide/stale ne change pas le brouillon ni ne réveille ; modification de brouillon ferme la question ouverte ; `close_wait_children` sans annuler la tâche (message système + reprise).
`tests/test_operator.py` : adapter les tests du questionnement; un double `handle_update` sur le même tap ne double pas la réponse; migration legacy ask/waits.

- [ ] **Step 2: Run tests (fail attendu)**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_task_children.py tests/test_operator.py`
Expected: FAIL sur fonctions/colonnes absentes.

- [ ] **Step 3: Implémenter le cycle de vie et la CLI**

Étendre les méthodes DB/telegram ; remplacer `_deliver` par `deliver_operator_answer` (et `mnemosyne answer` l'utilise) ; journaliser `ask.closed`/`ask.delivery_failed` ; ajouter la sous-commande `queue cancel-wait` ; mettre à jour `board.py` pour afficher `email_approval`/waiting email avec âge/état structurés (pas de parsing texte). Ne pas casser le stationnement `ask_operator` existant (Task 7 précédent).

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_task_children.py tests/test_operator.py tests/test_mailbox.py tests/test_resolver_requests.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/operator/telegram.py src/mnemosyne/operator/models.py src/mnemosyne/db.py src/mnemosyne/cli.py src/mnemosyne/observatory/board.py tests/test_operator.py tests/test_task_children.py tests/test_mailbox.py
git commit -m "feat(operator): cycle de vie des questions et approbation atomique"
```

---

### Task 3: Attentes e-mail durables, identité unique et `wait_for_email` en outil de fin

**Files:**
- Modify: `src/mnemosyne/mailwatch.py`, `src/mnemosyne/email_store.py`, `src/mnemosyne/db.py`, `src/mnemosyne/operator/models.py`, `src/mnemosyne/agents/browser_agent.py`, `src/mnemosyne/config.py` (si besoin validation)
- Test: `tests/test_email_wait.py`, `tests/test_finish_tool.py`, `tests/test_email_store.py` (extensions)

**Interfaces:**
- `effective_email_account(config) -> str` = `config.identity.agent_email.strip().lower()`.
- `resolve_credentials(config, vault_get) -> tuple[str,str] | None` ; `watcher_ready(config, vault_get) -> bool` exige `config.email.enabled`, hôte, credentials, et username normalisé == `effective_email_account`.
- `WaitForEmailParams` gagne `send_id: int | None = None` ; règles : au moins `send_id` ou `from_address`/`in_reply_to` ; `from_address` doit être une adresse exacte ou `@domaine` (refuse les sous-chaînes sans `@`) ; un `send_id` exige envoi `sent` et non déjà consommé par une attente.
- `register_email_wait(config, db, mailbox, *, agent, task_id, params, vault_get) -> int` : refus explicite si watcher/identité incomplet, attente déjà pending, critères invalides/ambigus, `send_id` invalide ; transaction unique marqueur + ligne `email_waits` avec `scan_since`/`last_checked_uid=0`.
- `matches(wait, message, config, send=None) -> bool` : règles du design (`send_id` : expéditeur = destinataire de l'envoi + Message-ID/References si connu sinon objet de réponse + date > sent_at - 1 h ; critères explicites ; exclut `identity.agent_email` et auto-réponses ; jamais de match sur le corps seul).
- `poll_once(config, db, vault_get) -> int` : traite les timeouts même si IMAP indisponible/désactivé ; par attente scanne depuis `scan_since`/dernier UID, met à jour `last_checked_uid`, utilise `UIDVALIDITY` dans la clé de livraison ; `deliver_match`, `timeout_wait` et `deliver_bounce` sont atomiques via DB/email_store, sans double message.
- Rebond fiable (`mailer-daemon`/`postmaster`, DSN `multipart/report` ou référence fiable à l'envoi) : `deliver_bounce(wait, send, info)` passe l'envoi `sent → bounced`, ferme l'attente courante en `failed` avec preuve et poste un message système `[EMAIL BOUNCE]` à l'agent ; jamais de rebond sur simple mot du sujet.
- `wait_for_email` est retiré des outils ordinaires de `browser_agent` et exposé comme finish tool (`wait_for_email_tool()`) ; `finish_tools` du navigateur contient `SIMPLE_FINISH_TOOL`, `ask_operator`, `wait_for_email`, plus `finish_source`/`request_email_approval` selon mission/tâche (Task 4 complète).

- [ ] **Step 1: Write failing watcher/identity/finish tests**

`tests/test_email_wait.py` : `watcher_ready` faux si disabled/credentials absents/username IMAP ≠ `identity.agent_email` ; `wait_for_email` outil de fin (plus dans `_tools` ordinaire, dans `finish_tools`) ; `register_email_wait` refuse (sans garer) si watcher pas prêt/identité différente/critères sans @/send non sent ; réponse arrivée avant l'enregistrement de l'attente est retrouvée via `scan_since`/`last_checked_uid` (même si filigrane global avancé) ; livraison idempotente double poll/UIDVALIDITY (un seul message marqueur traité) ; timeout livré même si IMAP échoue/disabled ; `from_address` `@domaine` et exact ; `send_id` matche message_id/references ou réponse sujet+date ; mauvais expéditeur/auto-réponse exclus ; rebond DSN lié passe l'envoi `bounced`, ferme l'attente `failed` et poste `[EMAIL BOUNCE]` ; un simple mot sujet ne déclenche pas de rebond ; un seul wait pending par tâche ; rollback si création attente échoue.
`tests/test_finish_tool.py` : navigateur garde `finish` natif + `ask_operator` + `wait_for_email` (+ `finish_source` sur mission source) ; `wait_for_email` n'est plus un outil ordinaire.

- [ ] **Step 2: Run tests (fail attendu)**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_email_wait.py tests/test_finish_tool.py`
Expected: FAIL sur champs/outil de fin/identité.

- [ ] **Step 3: Implémenter l'attente durable et l'identité**

Mettre à jour `mailwatch.py`, les méthodes DB atomiques (`create_email_wait_with_marker`, `deliver_email_wait`, `timeout_email_wait`, `cancel_email_wait`), `email_store` si règles send_id, `operator/models.py`, `browser_agent.py` (`wait_for_email_tool` finish + retrait de la liste ordinaire, `run_browser_agent` finish_tools). Le watcher ne fait plus de scan naïf `newest 500` sans état : filigrane `(account, folder, UIDVALIDITY,last_uid)` en `kv` + suivi par attente. Mettre à jour les tests existants (`test_email_wait.py` fakes IMAP, `test_operator.py` / `test_heartbeat_agents.py` si finish tools).

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_email_wait.py tests/test_finish_tool.py tests/test_operator.py tests/test_heartbeat_agents.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/mailwatch.py src/mnemosyne/email_store.py src/mnemosyne/db.py src/mnemosyne/operator/models.py src/mnemosyne/agents/browser_agent.py tests/test_email_wait.py tests/test_finish_tool.py tests/test_heartbeat_agents.py
git commit -m "feat(email): attentes durables, identité unique et wait_for_email garé"
```

---

### Task 4: Outils e-mail du navigateur (brouillon → approbation → envoi attesté)

**Files:**
- Modify: `src/mnemosyne/agents/browser_agent.py`, `src/mnemosyne/operator/telegram.py` (si besoin), `src/mnemosyne/email_store.py` (si helper)
- Test: `tests/test_browser_email_tools.py` (nouveau), `tests/test_finish_tool.py`

**Interfaces:**
- Modèles Pydantic :
  - `DraftEmailParams(send_id: int|None=None, to: list[str], cc: list[str]=[], subject: str, body: str)`
  - `RequestEmailApprovalParams(send_id: int)`
  - `BeginEmailSendParams(send_id: int)`
  - `RecordEmailSentParams(send_id: int, message_id: str|None=None)`
  - `MarkEmailSendFailedParams(send_id: int, reason: str)`
- Outils ordinaires dans `BrowserAgentToolProvider._tools`: `draft_email`, `begin_email_send`, `record_email_sent`, `mark_email_send_failed`.
- Outil de fin : `request_email_approval` (exécuteur : vérifie tâche + brouillon actif `draft`, watcher/identité prêts, construit la question complète avec To/Cc/Objet/Corps + options `Valide — envoyer`/`Refuse`, appelle `register_email_approval_ask` ; succès = session garée ; échec = pas de changement d'état). Ajouté aux `finish_tools` de `run_browser_agent` (avec `wait_for_email_tool`, `ask_operator_tool`, `finish_source` sur mission source).
- Règles : `draft_email` crée/modifie le seul envoi actif (`email_store.create_draft`/`edit_draft`), compte = `identity.agent_email`, un second brouillon sans `send_id` refusé ; `begin_email_send` exige `approved`; `record_email_sent` exige `sending`; `mark_email_send_failed` exige `sending` ; `wait_for_email(send_id=...)` possible seulement après `sent`.

- [ ] **Step 1: Write failing tool tests**

`tests/test_browser_email_tools.py` : `draft_email` crée un brouillon au hash complet et compte agent ; deuxième brouillon actif refusé ; `edit_draft` sur `pending_approval` ferme l'ancienne question et remet `draft` ; `request_email_approval` crée question `kind=email_approval`, options exactes, params structurés et gare la tâche ; refus si watcher/identité incomplet ou brouillon non `draft` ; réponse `Valide — envoyer` (via `deliver_operator_answer`) passe `approved`, `Refuse` passe `rejected`, tap tardif/hash modifié sans effet ; `begin_email_send` refuse sans approbation/hash différent, passe `sending` sinon ; `record_email_sent` exige `sending` et pose `sent`/message_id ; `mark_email_send_failed` exige `sending` et permet nouveau brouillon ; récupération crash `sending`: outils refusent tout nouvel envoi aveugle tant que la ligne n'est pas `sent`/`failed`.
`tests/test_finish_tool.py` : `request_email_approval` est un finish tool navigateur, `draft_email` reste ordinaire.

- [ ] **Step 2: Run tests (fail attendu)**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_browser_email_tools.py tests/test_finish_tool.py`
Expected: FAIL sur modèles/outils absents.

- [ ] **Step 3: Implémenter les outils navigateur**

Ajouter les modèles/outils dans `browser_agent.py` et câbler `request_email_approval` en finish tool ; utiliser `email_store` et `register_email_approval_ask`/`watcher_ready` ; ne jamais mettre le corps complet dans un message de log ; pas de Gmail API (l'agent envoie via l'outil navigateur, les outils attestent). Adapter `run_browser_agent` finish_tools et tests.

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_browser_email_tools.py tests/test_finish_tool.py tests/test_operator.py tests/test_email_wait.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/agents/browser_agent.py src/mnemosyne/email_store.py src/mnemosyne/operator/telegram.py tests/test_browser_email_tools.py tests/test_finish_tool.py
git commit -m "feat(browser): brouillon, approbation et envoi e-mail attesté"
```

---

### Task 5: Couche `browser_session` unique, bail CDP et Chrome supervisé

**Files:**
- Create: `src/mnemosyne/browser/session.py`; delete/replace `src/mnemosyne/browser/cookies.py` (wrapper ou suppression après imports)
- Modify: `src/mnemosyne/http.py`, `src/mnemosyne/resolver/imagecheck.py`, `src/mnemosyne/resolver/agent.py`, `src/mnemosyne/agents/supervisor.py`, `src/mnemosyne/heartbeat/jobs.py`
- Create/modify: `docker/chrome-supervisor.sh`, `docker/entrypoint.sh`
- Test: `tests/test_browser_session.py` (nouveau), `tests/test_http.py`, `tests/test_resolver_image.py`, `tests/test_heartbeat_agents.py`/`tests/test_supervisor.py`

**Interfaces:**
- `browser/session.py` : `BrowserCookieSession` (host, user_agent, cookies, fetched_at, headers()/cookie_header), `cdp_ready(timeout_s=3.0) -> bool` (GET `/json/version` trust_env=False), `cdp_activation_lock(data_path=None)` contexte asynchrone basé sur un verrou fichier `data/.browser-cdp.lock` (partagé entre processus), `cookies_for(url, *, force=False, lease_timeout_s=0.5) -> BrowserCookieSession|None`, `invalidate(url_or_host) -> None`, `clear() -> None`, `with_cookie_retry(url, request_fn, *, is_403=...)` (au plus un retry 403, invalide le cache en cas de second 403).
- `ensure_browser_ready` avant activation navigateur : `run_pending_once`/supervisor n'exécute pas une activation `browser` si `cdp_ready` est faux (tâche laissée en file, log/alerte après seuil) ; `run_browser_agent` (ou le superviseur) tient `cdp_activation_lock` pendant toute l'activation navigateur.
- `docker/chrome-supervisor.sh` : boucle relançant Chrome si son processus meurt, nettoie les verrous `Singleton*` avant chaque lancement, honore `CHROME_BIN` pour les tests, log borné ; `entrypoint.sh` le lance en arrière-plan après Xvfb.
- `HttpClient.get`, `imagecheck.inspect_image`, `resolver/agent._fetch_page_text` utilisent tous `browser/session.py` (plus d'import direct `browser.cookies` ni de troisième cache/retry) ; `cookies.py` supprimé ou simple réexport transitoire sans logique.

- [ ] **Step 1: Write failing session/Chrome tests**

`tests/test_browser_session.py` : `cdp_ready` vrai/faux avec fake HTTP CDP ; verrou fichier occupé → `cookies_for` retourne `None` sans appel CDP ; libéré → récolte et cache positif ; `invalidate` force une nouvelle récolte après 403 ; `with_cookie_retry` retry une fois puis abandonne/invalide ; deux processus/threads ne tiennent pas le verrou simultanément (test fichier verrou) ; script superviseur avec faux `CHROME_BIN` qui sort vite redémarre au moins 2 fois (timeout court) et `bash -n`.
`tests/test_http.py` / `tests/test_resolver_image.py` : adaptent les monkeypatches de `session_for`/cookies au nouveau module ; tests de récolte cache/invalidation ; vérifient qu'aucun second cache/retry concurrent ne subsiste.
`tests/test_heartbeat_agents.py` : `run_pending_once` navigateur sauté si `cdp_ready` faux (tâche non consommée), activé si vrai ; le verrou d'activation est tenu puis libéré.

- [ ] **Step 2: Run tests (fail attendu)**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_browser_session.py tests/test_http.py tests/test_resolver_image.py tests/test_heartbeat_agents.py`
Expected: FAIL (`browser.session` absent, anciens imports/cache).

- [ ] **Step 3: Implémenter session, supervision et appels partagés**

Créer `browser/session.py`, déplacer/refondre la logique cookies + verrou/leasing + retry partagé ; mettre à jour les trois appelants ; superviser Chrome dans l'entrypoint (script séparé testable) ; vérifier `cdp_ready` et tenir le verrou dans le superviseur/runs navigateur ; mettre à jour tests et éventuels `scripts/battery.py`.

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_browser_session.py tests/test_http.py tests/test_resolver_image.py tests/test_heartbeat_agents.py tests/test_supervisor.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/browser/session.py src/mnemosyne/browser/cookies.py src/mnemosyne/http.py src/mnemosyne/resolver/imagecheck.py src/mnemosyne/resolver/agent.py src/mnemosyne/agents/supervisor.py src/mnemosyne/heartbeat/jobs.py docker/chrome-supervisor.sh docker/entrypoint.sh tests/test_browser_session.py tests/test_http.py tests/test_resolver_image.py tests/test_heartbeat_agents.py tests/test_supervisor.py
git commit -m "feat(browser): session Chrome unique, bail CDP et supervision"
```

---

### Task 6: Durcissement ciblé du harness navigateur

**Files:**
- Modify: `src/mnemosyne/agents/browser_agent.py`, `scripts/battery.py`
- Test: `tests/test_harness_guard.py`, `tests/test_browser_agent_harness.py` (nouveau)

**Interfaces:**
- `_HARNESS_GUARD` fail-closed : si `"click_at_xy"`, `"js"`, `"cdp"`, `"capture_screenshot"`, `"goto_url"`, `"wait_for_load"` manquent, lève `RuntimeError` explicite (plus de `if all(...)` silencieux).
- Click state : horodatage `time.time()` (plus `time.monotonic()`), fichier par tâche (`data/agent-workspace/clicks-<task_id>.json`, `task_id` absent → `clicks-none.json`) ; un fichier d'une autre tâche ou un timestamp futur ne bloque pas.
- Screenshot : le guard enveloppe `capture_screenshot` et écrit le chemin retourné dans `MNEMOSYNE_SCREENSHOT_STATE` (fichier marqueur par run) ; `BrowserAgentToolProvider` lit ce marqueur (plus de scan mtime `_fresh_screenshot`), valide l'existence/consommation, et garde le fallback `force_vision` en utilisant le même marqueur.
- Environnement harness explicite `_HARNESS_ENV_ALLOWED` (au minimum `PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`, `LC_ALL`, `LC_CTYPE`, `DISPLAY`, `TMPDIR`, `XAUTHORITY`, `XDG_RUNTIME_DIR`, `PYTHONPATH`, `VIRTUAL_ENV`, `BU_CDP_URL`, `BH_HOME`, `CHROME_PROFILE_DIR`, `MNEMOSYNE_CLICK_STATE`, `MNEMOSYNE_SCREENSHOT_STATE`) : `_run_harness` ne passe que ces variables (aucun `*_KEY`/`*_TOKEN` par construction) ; compléter seulement si un besoin documenté du harness apparaît.

- [ ] **Step 1: Write failing harness tests**

`tests/test_harness_guard.py` : absent helper → `RuntimeError` ; `capture_screenshot` fake retourne chemin → marqueur contient ce chemin résolu ; click state utilise `time.time()` (compare timestamp du fichier à `time.time()`), deux tâches ont des fichiers séparés ; timestamp futur/ancien ne fausse pas la fenêtre de 3 s ; tests existants clic/JS/CDP/goto restent verts.
`tests/test_browser_agent_harness.py` : `_harness_env` ne contient aucune variable secrète (`OPENCODE_API_KEY`, `MNEMOSYNE_VAULT_KEY`, etc.) et contient les variables attendues ; marqueur screenshot → image jointe puis consommée ; fallback force_vision via marqueur ; `scripts/battery.py` adapté (test unitaire de la fonction utilisée ou import check).

- [ ] **Step 2: Run tests (fail attendu)**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_harness_guard.py tests/test_browser_agent_harness.py`
Expected: FAIL (guard silencieux, ancien mtime, env non allowlisté).

- [ ] **Step 3: Implémenter le durcissement**

Réécrire `_HARNESS_GUARD` (fail-closed, wrapper capture, click state temps réel) ; ajouter `_harness_env()` et marqueur `MNEMOSYNE_SCREENSHOT_STATE` ; supprimer/recycler `_fresh_screenshot` ; adapter `scripts/battery.py` et les tests existants ; garder les protections anti-git/soumission.

- [ ] **Step 4: Run tests**

Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_harness_guard.py tests/test_browser_agent_harness.py tests/test_browser_agent.py tests/test_observatory.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/mnemosyne/agents/browser_agent.py scripts/battery.py tests/test_harness_guard.py tests/test_browser_agent_harness.py tests/test_browser_agent.py tests/test_observatory.py
git commit -m "fix(browser): garde harness fail-closed, clics et captures fiables"
```

---

### Task 7: Observabilité, docs/prompts et vérification finale

**Files:**
- Modify: `src/mnemosyne/observatory/board.py` (si détails envois/attentes), `src/mnemosyne/agents/browser_agent.py`? (si labels), `docs/EMAIL-WAIT.md`, `docs/OPERATEUR-TELEGRAM.md`, `docs/CREDENTIALS.md`, `docs/OUTREACH.md`, `docs/RUNBOOK.md`, `docs/NOMENCLATURE.md`, `agents/browser.md`, `harness/skills/email-writing.md`, `web/src/**` si champs board changent
- Test: `tests/test_observatory_board.py`, `tests/test_operator.py` (labels), `tests/test_email_wait.py`, éventuel `tests/test_prompts.py` (contrôles de chaînes), full suite

**Interfaces:**
- Board : attente `operator` avec détail `email_approval` (brouillon en attente) ; attente e-mail visible avec raison/date ; tâche garée non active ; aucun parsing de notes ; aucune augmentation obligatoire du frontend si les types existants suffisent (sinon mettre à jour `web/src/lib/board.ts`/`BoardCard.tsx` et build).
- Events/CLI : `queue list`/`answer`/`cancel`/`cancel-wait` lisent les états structurés ; pas de fuite de contenu d'e-mail ou de secret dans les logs/événements (aperçu borné).
- Docs/prompts : flux e-mail exact `draft_email → request_email_approval → begin_email_send → envoi Gmail → record_email_sent → wait_for_email` ; `wait_for_email`/`request_email_approval` outils de fin ; une seule identité `identity.agent_email` + préflight Gmail ; politique unique d'approbation e-mail (corriger la contradiction) ; timeout e-mail/ask documenté ; suppression du vieux texte « wait_for_email inutilisable » dans les docs/prompts concernés ; préflight Gmail avant mission e-mail.
- Vérification finale : suite complète, ruff, `bash -n docker/chrome-supervisor.sh docker/entrypoint.sh`, `cd web && npm run build` si web modifié, grep absence d'anciens imports/chemins (`browser.cookies`, `_fresh_screenshot`/mtime, `wait_for_email` outil ordinaire).

- [ ] **Step 1: Write/adjust failing observability/docs tests**

`tests/test_observatory_board.py` : une tâche avec question `email_approval` affiche attente operator/approbation ; une tâche avec attente email pending affiche attente email + raison ; tâche annulée n'affiche plus d'attente ; pas de contenu d'e-mail complet/secret dans le board (aperçu borné).
`tests/test_prompts.py` (ou tests existants) : `agents/browser.md`/`harness/skills/email-writing.md` mentionnent `draft_email`, `request_email_approval`, `begin_email_send`, `record_email_sent`, `wait_for_email`, l'approbation stricte et le préflight `identity.agent_email` ; `docs/EMAIL-WAIT.md` et `docs/OPERATEUR-TELEGRAM.md` ne contiennent plus les affirmations contradictoires ; grep absence de `from mnemosyne.browser.cookies import` dans src, absence `def _fresh_screenshot` dans browser_agent, `wait_for_email` absent des outils ordinaires (tests).
Run: `PYTHONPATH=src .venv/bin/pytest -q tests/test_observatory_board.py tests/test_prompts.py` (ou fichiers adaptés) → FAIL attendu.

- [ ] **Step 2: Implementer board/CLI displays + docs/prompts**

Mettre à jour board/UI si nécessaire, puis réécrire les prompts/docs listés pour décrire exactement le contrôle : brouillon structuré et approbation, outils de fin, identité unique, watcher/timeouts, Chrome supervisé, pas de renvoi aveugle. Retirer toutes mentions contradictoires (approbation e-mail « jamais » vs obligatoire, `wait_for_email` inutilisable, `review` obsolète sans rapport). Mettre à jour `docs/NOMENCLATURE.md` si de nouveaux termes produit apparaissent.

- [ ] **Step 3: Full verification**

Run:
```bash
PYTHONPATH=src .venv/bin/pytest -q
.venv/bin/ruff check src tests harness/helpers
bash -n docker/entrypoint.sh docker/chrome-supervisor.sh
cd web && npm run build   # seulement si web/ modifié
git status --short
```
Expected: tous les tests passent, ruff/zéro erreur, scripts valides, build web OK si modifié, working tree propre.

- [ ] **Step 4: Commit**

```bash
git add src agents harness docs web tests
git commit -m "docs(email): aligner prompts, board et documentation e-mail durable"
```
