# AGENTS.md — mnemosyne

A free and open source search engine for historical archive images — live queries, no image copies, rights and provenance attached.

**Vocabulaire** : lire [`docs/NOMENCLATURE.md`](docs/NOMENCLATURE.md) avant d'écrire un doc, un prompt ou une chaîne UI. Un concept = un terme ; les synonymes interdits y sont listés.

# Opérateur humain

L'opérateur n'est **pas un valideur de routine**. Il n'est sollicité que pour :
un doute réel sur la marche à suivre, un humain qui demande un contact humain,
une décision de politique (licence, argent, éthique, données personnelles,
accès non public), ou un blocage humain (captcha, vérification d'identité).
Jamais pour créer une tâche, ouvrir une PR, lancer un test ou faire valider une
action de routine. **Exception encadrée** : tout e-mail rédigé par un agent vers
une institution exige la validation du **brouillon exact** via
`request_email_approval` (`Valide — envoyer` / `Refuse`), pas une question
libre ; seuls les e-mails transactionnels générés par un site (code de
vérification, confirmation d'inscription) en sont exclus. Détail :
`docs/OPERATEUR-TELEGRAM.md`.

# Priorities

- Clarity · Precision · Low verbosity
- **Token/cost sobriety**: prompt caching, bounded tool outputs, no wasted calls
- **Security & legality**: secrets in the vault, robots/ToS, transparent outreach
- **Atomic writes**: `<path>.tmp` → `os.replace`, always

# Overview

Runtime is a **deterministic heartbeat** (durable jobs) driving **three agents** (coder + browser + resolver). Details in `docs/`.

- `main.py` — CLI entry (`python main.py`, or the `mnemosyne` script)
- `src/mnemosyne/heartbeat/` — durable scheduler, job store (SQLite WAL), job handlers
- `src/mnemosyne/reputation/` — adaptive governor (pacing, blocks, warmup caps)
- `src/mnemosyne/catalog/` — source registry + lifecycle states
- `src/mnemosyne/connectors/` — connector contract (`base.py`)
- `src/mnemosyne/sources/` — one connector per source (`iiif.py` = generic IIIF)
- `src/mnemosyne/agents/` — supervisor + mailbox: `supervisor.py`, `browser_agent.py`, `warmup_schedule.py` (le rodage est une mission du navigateur) ; `src/mnemosyne/email_store.py` (envois/approbations), `src/mnemosyne/mailwatch.py` (veille IMAP) ; `src/mnemosyne/operator/` (questions opérateur)
- **Concurrence** : l'Atelier est **sérialisé** (une seule session codeur *ou* navigateur à la fois, bail `agency`). Le warmup a son propre worker navigateur (bail `warmup`) : il peut tourner **en parallèle d'un codeur**, mais jamais d'une session navigateur de l'Atelier. Le bail `browser` garantit qu'il n'y a jamais deux navigateurs.
- `src/mnemosyne/dev/` — coder agent: `agent.py`, `tools.py`, `guard.py`, `git_ops.py`, `worktree.py`
- `src/mnemosyne/resolver/` — resolver agent: une phrase → une image, questions à l'opérateur, demandes de sources
- `src/mnemosyne/discovery/` — find new sources (Wikidata IIIF hosts)
- `src/mnemosyne/normalize/` — canonical result (`Asset`), dedup
- `src/mnemosyne/api/` — FastAPI federated search service
- `src/mnemosyne/vault/` — encrypted credentials · `src/mnemosyne/notify/` — Telegram
- `src/mnemosyne/browser/` — CDP client, history reader · `src/mnemosyne/journal.py` — daily + per-service journals
- `src/mnemosyne/identity.py` — transparency (identity + repo URL)
- `harness/` — helpers (agent-written, versioned) + vendored interaction skills
- `config/config.yaml`, `config/sources/*.yaml` — settings + source descriptors

# Runtime agents vs AGENTS.md

`AGENTS.md` is for a **coding agent working on this repo** — NOT the runtime prompt of our agents. Each runtime agent has its own editable instructions file, loaded at run time:

- **coder** → `agents/coder.md` (product code, tests, git/PR)
- **browser** → `agents/browser.md` (browser-harness, helpers, video, accounts/keys)
- **resolver** → `agents/resolver.md` (sentence → image, operator validation, source requests)

The validated three-agent design is in **`docs/VISION-ARCHIVIST.md`** — read it before any agent work.

# Commands

```bash
make up | down | logs          # single container: app + real Chrome (Xvfb/VNC/CDP)
make cdp | vnc | record | egress
mnemosyne run | serve | status | doctor | journal
mnemosyne agency "<task>" [--to coder|browser] | messages      # coder/browser supervisor
mnemosyne discover | connect-next | warmup
mnemosyne llm test | telegram test | sources | search "<q>"
make install-timer             # daily connect-next (systemd user timer)
```

Dev: `pip install -e '.[dev]'` then `ruff check .` and `pytest`.

# Security

- **Never commit secrets.** Keys/logins/sessions live in the vault (`vault/`, git-ignored) or `.env` (git-ignored). `.env.example` only names variables. Never put a secret in an agent message — send a `vault:<key>` reference. Source keys are stored as `<key_env>.lower()` and exported to env at `Engine` start (`docs/CREDENTIALS.md`).
- Chrome runs as **uid 1000 with its sandbox enabled**; never `--no-sandbox`. Exposed ports are **loopback only**; the agent's traffic must not transit Tailscale (`make egress`).
- **Accès aux données** : Chrome tourne avec `--disable-blink-features=AutomationControlled` et `--test-type` pour ne pas être refusé par les filtres anti-robots. C'est un **contournement d'accès assumé**, pas une usurpation : pas de résolution de captcha, pas de proxy/miroir, pas de vol de session. Sans cet accès, le résolveur n'a pas de matière.
- **Governor mandatory** for any rate-limited/sensitive action (HTTP, account creation, outbound email). On 403/429/captcha the whole system slows down.
- **Transparent identity**: the agent always states who it is and links the repo — build it with `identity.disclosure()`, never by hand. Human-in-the-loop for anything irreversible. The **operator channel** is the mailbox's third correspondent: agents ASK with `ask_operator` or `request_email_approval` (Telegram inline keyboards, one bot per agent); these are non-blocking finish tools that park the task, and the operator's answer wakes it on the next tick. An agent-authored outbound email requires approval of the exact draft via `request_email_approval` (`Valide — envoyer` / `Refuse`); only site-generated transactional emails (verification codes) are excluded. Never pay, never subscribe (a paid access is abandoned). Telegram alerts stay outbound; see `docs/OPERATEUR-TELEGRAM.md`.
- **Provenance on every result** (source, page URL, license/rights, date).
- **Bounded context**: agent turns are bounded Stirrup sessions (`agents.max_turns`), tool outputs are truncated, and turns go through the durable mailbox instead of replaying history. Stirrup requires an output ceiling — keep `agents.max_tokens` high (32k). Record `usage`.

# Accès Gallica & 403 Cloudflare (critique, 26/11/2026)

- Le **403 Gallica n'est pas un blocage d'IP** : `curl`/`httpx` sont refusés même depuis le téléphone ou une IP résidentielle. Un **vrai Chrome** passe. Ne pas perdre de temps avec Termux, microsocks ou un proxy résidentiel.
- **Cause racine du 0 résultat (27/11)** : les connecteurs `gallica_agences_photos` et `gallica_estampes_affiches` filtraient sur des facettes `dc.type` inexistantes (`photographie`, `estampe`, `affiche`) → 0. La vraie valeur est **`image`** : « Citroën » + `image` = 609 résultats ; « André Citroën » = 66 ; « Citroën grève 1933 » = 8. Corrigé, avec détection de genre affiche/estampe côté texte.
- Le résolveur réutilise la session du Chrome local via **`src/mnemosyne/browser/session.py`** (seule propriétaire CDP, `cookies.py` supprimé) : sur un 403 d'un hôte autorisé, elle prend le verrou CDP partagé (échec propre si un navigateur travaille), ouvre l'hôte dans Chrome via CDP, lit `Network.getAllCookies`, garde les cookies du domaine et les rejoue avec le **même User-Agent**. Déclenché **uniquement sur 403**, jamais en préventif ; cache mémoire par hôte invalidé sur tout 403.
- Chrome est supervisé par `docker/chrome-supervisor.sh` (relance automatique, verrous `Singleton*` nettoyés, log borné `/tmp/chrome.log`) ; toute activation navigateur vérifie CDP avant de démarrer (`session.cdp_ready()`).
- Intégré dans `HttpClient.get` (SRU/API), `resolver/imagecheck.inspect_image` (IIIF) et `resolver/agent._fetch_page_text`. Le cache est par hôte : TTL ~15 min, échec mémorisé ~2 min.
- Variables : `MNEMOSYNE_BROWSER_COOKIES=1` (défaut), `MNEMOSYNE_BROWSER_COOKIE_HOSTS=gallica.bnf.fr` (défaut), `MNEMOSYNE_BROWSER_COOKIE_TTL`, `MNEMOSYNE_CDP_URL=http://localhost:9222`. `websockets>=12` est une dépendance.
- Aucun proxy, miroir, ré-hébergement ni URL fabriquée : l'URL officielle reste celle de l'institution.
- **Piège Chrome** : ne jamais monter un volume sur `/home/agent/.config` (Docker le crée `root:root` et Chrome meurt en SIGTRAP). Monter **uniquement le fichier** `~/.config/mnemosyne/source-flags.json` sur `/app/source-flags.json` + `MNEMOSYNE_SOURCE_FLAGS=/app/source-flags.json`. Le Chrome du conteneur a besoin d'un `$HOME/.config` inscriptible.
- Chrome headful : Xvfb `:99`, CDP `127.0.0.1:9222`, noVNC `6080` (loopback only). Logs : `/tmp/chrome.log`. Dans le conteneur, pas de `curl` : utiliser `wget -qO- http://127.0.0.1:9222/json/version`. Depuis l'hôte, `curl 127.0.0.1:9222` peut être reset par le proxy Docker.
- Au 27/11, `gallica` et `gallica_agences_photos` sont `connected` ; les flags temporaires sont vides.

# Flags temporaires de sources (hors dépôt)

- `src/mnemosyne/source_flags.py` lit `~/.config/mnemosyne/source-flags.json` (ou `MNEMOSYNE_SOURCE_FLAGS`). Le fichier est **hors dépôt**, monté en lecture seule dans les conteneurs.
- Le fichier doit **exister avant `docker compose up`** (sinon Docker crée un répertoire au point de montage). Pour lever un flag, écrire `{}` plutôt que supprimer le fichier.
- Format : `{source_id: {temporary, since, disabled_until, reason}}`. `disabled_until` fait expirer le flag ; sans date, il reste jusqu'à suppression manuelle.
- Un flag actif retire la source de `engine.search`, du `catalog_inventory`, de `catalog_toggle` et des `verify` ; l'API/board/queue exposent `temporary_flag` et le badge « Pause temporaire ».
- **Ne pas désactiver une source temporairement via `enabled: false`** : utiliser ce fichier. Au 27/11, le fichier courant est `{}`.
- `TASK_TERMINAL` inclut `archived` ; le board masque les tâches archivées. Les échecs/annulations de l'Atelier de plus de 2 jours ont été archivés (statut `archived`, conservés en base).

# Opérateur : une seule question ouverte par type d'agent

- `ask_operator` est un **outil de fin non bloquant** : il enregistre la question et **gare la tâche** ; la réponse de l'opérateur réveille la tâche au tick suivant (sans timeout).
- **Max une question ouverte par agent** (`resolver`, `coder`, `browser`). Une deuxième tâche du même agent attend que la première soit répondue ; les autres agents (bots séparés) peuvent avoir chacun une question en parallèle. `operator/telegram.next_ask_to_send` applique la règle par agent, pas globalement. Les approbations d'e-mail (`kind="email_approval"`) comptent dans cette file et se répondent avec `Valide — envoyer`/`Refuse`.
- Une question non répondue **occupe le seul créneau de question ouverte de l'agent** (les questions suivantes du même agent sont `queued` et attendent leur tour) : elle ne **bloque ni le worker ni les autres tâches**, qui continuent d'avancer ; le résolveur mono-worker n'est pas immobilisé par #514, #505 et la file avancent. Répondre ou `mnemosyne queue cancel-wait <task_id>` libère le créneau et réveille la tâche.
- L'opérateur humain est le juge : ne jamais répondre à sa place pour une validation d'image, une licence, un e-mail sortant ou une décision de politique. Les e-mails sortants rédigés par un agent exigent la validation du brouillon exact via `request_email_approval` ; les seuls exclus sont les e-mails transactionnels générés par un site (code de vérification).
- **Veille IMAP** : `wait_for_email` et `request_email_approval` sont des **outils de fin** (ne pas rappeler `finish` après) ; ils exigent `email.enabled`, hôte + identifiants IMAP, et `MNEMOSYNE_EMAIL_USER` (normalisé) == `identity.agent_email`. Le timeout de `wait_for_email` est optionnel (`timeout_s=0` = jamais). Une seule attente `pending` par tâche ; `queue cancel` ferme aussi questions/attentes/envois. Détail : `docs/EMAIL-WAIT.md`.

# Résolveur : données vs sources, qualité

- `catalog_search` cherche des **images** (assets) dans le catalogue. La requête décrit ce que l'image doit **montrer** (sujet, lieu, période, type : portrait, photographie de presse, affiche, usine…). Ne pas y chercher une institution seule. Depuis le 27/11, il accepte `date_from`/`date_to` et `document_type` (`press`, `portrait`, `poster`, `print`, `document`, `photo`) et renvoie le `document_type` inféré dans chaque ligne.
- `source_search` cherche des **institutions/sources** sur le web ; il ne sert jamais à trouver une image. `web_research` est du **texte** de contexte, jamais une preuve d'image. `web_search` n'existe pas.
- **Récupération web** : `source_search` et `web_research` utilisent **TinySearch** (résultats structurés) et, pour le contexte, **TinyFetch** (markdown propre, pages JS) quand `TINYFISH_API_KEY` / vault `tinyfish_api_key` existe ; sinon repli **Bing RSS** + fetch simple. Quotas gratuits : 12 000 recherches/j et 1 000 URLs/j. Aucune image n'est téléchargée par ces outils.
- Budgets : **6 `catalog_search`**, **4 `source_search`**, **6 `probe_source`**, **4 `web_research`**, **5 aperçus read-only** par session ; les compteurs sont persistés dans le payload et remis à zéro sur `[SOURCES READY]`. Ne pas brûler les 6 recherches sur des variantes d'un même nom ; réserver 2 recherches au diagnostic.
- Le périmètre de recherche démarre **vide**. Le Résolveur choisit 2-4 sources avec `catalog_toggle` selon le type de document ; il n'y a plus de « toutes les sources activées » par défaut.
- `preview_candidate(asset_id)` affiche l'image réelle sans écrire ; `record_illustration` enregistre une **illustration provisoire** et `record_result(match|partial)` fige le verdict après validation opérateur. `ask_operator` accepte `image_url` et Telegram envoie la photo (fallback texte avec l'URL).
- `request_source` **lie** une résolution à une mission de source déjà ouverte pour la même source (une mission sert N résolutions) ; il ne crée plus de doublon et ne redemande pas une source déjà refusée/abandonnée. La mission est source-only (pas la phrase).
- Le réveil après source est **progressif** : `_ready_to_wake` puis un `[SOURCES READY]` par tick, plus ancienne résolution d'abord. Le supervisor vérifie que la source existe, est `enabled` et n'est pas flaggée ; un `review` (PR non mergée) est marqué `failed` et réveille la résolution avec ce statut, sans la faire passer pour une source active.
- **Juge de mots-clés (intégré à `catalog_search`)** : `catalog_search(query, brief, keywords, date_from, date_to, limit=200)` cherche puis note la **description** de chaque candidat (jamais l'image) sur 3-12 mots-clés concrets. Les mots-clés déjà présents exactement dans le titre/description (accents/casse normalisés) sont marqués présents **sans appel modèle** ; seuls les absents partent au juge. `P>=0.70` = présent, `P<0.30` = absent, `0.30-0.70` = rejugé avec critère strict ; `incertain` = compté absent. Date lue dans les métadonnées, pas envoyée au modèle ; poids 2 ; mots-clés poids 1. Le code calcule `x/X`, trie et garde le **top 30** : le juge n'élimine personne. Sans `keywords`, `catalog_search` rend des lignes brutes. Résultats stockés dans `resolver_judgements`. Batch **10** par défaut (benchmark live : labels identiques à batch 1, MAE ~0,002 ; ~152 tokens/question, ~489/image, ~4,5 k max/requête). Clé `OPENROUTER_API_KEY` / vault `openrouter_api_key` ; sans clé, résultats bruts avec avertissement.
- **Gallica** : `gallica_agences_photos` filtre désormais sur `dc.type "image"` (l'ancien `photographie` renvoyait 0) ; `gallica_estampes_affiches` filtre `image` puis déduit le genre affiche/estampe du texte. Le 403 est traité par la session Chrome locale ; le 429 par le client HTTP. Le SRU ne descend pas au niveau article de presse : une coupure de journal demande une spécialisation.
- `record_illustration` exige l'`asset_id` et l'URL exacte (`image_url` ou `thumbnail_url`) de la fiche `catalog_search` ; une image par phrase, vérifier les doublons. **dHash perceptuel** (`resolver.duplicate_hash_distance`, 6) contre les images déjà enregistrées : la même photo recadrée via Europeana/Commons est refusée. `record_result(match|partial)` exige une review opérateur **`valide` sur le même asset/URL** ; `no_match`/`ambiguous` restent libres.
- `catalog_search` pousse `date_from`/`date_to` aux connecteurs qui savent les filtrer (Gallica `dc.date`) puis re-filtre ; `catalog_inventory` expose l'**état de santé** et les **types de documents** ; `preview_candidate` renvoie licence/droits/année/source.
- `probe_source` utilise `HttpClient` (cookies Chrome sur 403) et détecte JSON/IIIF/formulaire ; `source_search` déduplique par domaine et classe archives/musée/bibliothèque/agrégateur ; `request_source` exige une URL http(s) d'API/docs/portail (jamais une image, pas de limite de demandes).
- **Triage des pistes web** : après TinySearch/Bing, le même modèle de décision (Perplexity Decider) répond à une question fermée par piste (« institution patrimoniale ? » ou « contexte historique fiable ? »). `P>=0.70` = retenue, `P<0.30` = écartée, `0.30-0.70` = deuxième passe stricte. Une piste `incertaine` est **conservée et marquée** (manquer une source coûte plus cher qu'une piste faible), et `triage_min_keep` (3) empêche de vider la liste. Le résolveur reste le juge final ; le triage ne crée aucune preuve.
- Préférence opérateur : **photo d'époque, sujet bien visible en grand**, pas de basse résolution, pas de CC BY-NC-ND, pas de bâtiment générique si ce n'est pas le sujet.
- **Classement** : `resolver/ranking.py` privilégie maintenant l'année exacte et le type de document demandés, mais reste lexical + année ; le prior visuel/livres reste un défaut à corriger. Audit : `data/outbox/catalog-relevance-summary.md` (gitignoré), script `scripts/audit_catalog_relevance.py`.
- **ANMT** ignore la requête (seeds curatés) → 218/218 candidats sans terme. **La Contemporaine** est aussi à seeds, mais un filtre de pertinence a été ajouté (26/11). **GBIF/Texas/NB** polluent les phrases françaises (homonymes « André », années). `gallica` générique renvoie livres/presse ; `gallica_agences_photos` est la source photo.
- Audit outils : `scripts/audit_tool_pairs.py` + `data/outbox/tool-pairs-summary.md` ; faits marquants : `web_search` inexistant, `wait_for_email` anciennement outil ordinaire (désormais outil de fin), `request_source` doublons, `record_illustration` 403/URL≠asset/doublons, `grep`/`list_files` « invalid path: . ».

# PRs, tests et merge (méthode 26/11/2026)

- `gh pr list --state open` ; reviewer chaque PR dans un **worktree séparé** (`git worktree add /tmp/opencode/...`), pas dans le working tree local qui contient des changements non commités.
- Lancer **`ruff check src tests harness/helpers`** et **`PYTHONPATH=src .venv/bin/pytest -q`** sur chaque branche. Le CI GitHub ne lance que `nomenclature` : les tests locaux sont la vraie barrière.
- `gh pr update-branch` n'existe pas dans le `gh` installé : mettre à jour avec `git merge origin/main` dans la branche de PR, résoudre, pousser sur `agent/<branche>`, puis merger.
- Les PRs sources touchent toutes `src/mnemosyne/sources/__init__.py` et `docs/SOURCES.md` : conflit attendu sur `SOURCES.md`, résoudre en **union** des sources, puis relancer tests.
- Merger en **merge commit** (`gh pr merge N --merge --delete-branch`), pas en squash. Fermer les PRs remplacées avec un commentaire.
- 16 PRs ouvertes au 26/11 : 13 mergées (#158, #164–#173, #175, #176), 3 fermées comme doublons (#160/#162 → #167, #174 → #175). `origin/main` = **981 tests** ; l'arbre local avec les changements non commités = **990 tests**. Les 4 nouveaux connecteurs (`science_museum_group`, `archives_paris`, `gallica_estampes_affiches`, `la_contemporaine_argonnaute`) ne sont chargés qu'au prochain restart.
- Le working tree local contient des changements non commités (flags, cookies Chrome, opérateur, audits, badge board). Ne pas `git reset --hard`. Pour mettre à jour : backup `git diff` + untracked, `git stash push -u`, `git pull --ff-only origin main`, `git stash pop`.

# Déploiement local & état courant (27/11/2026)

- `docker compose ps` : `mnemosyne` (app + Chrome + CDP 9222 + noVNC 6080 + API 8080) et `observatory` (UI/API 8090). `docker compose up -d --no-build` recrée avec les nouveaux mounts ; `docker compose restart mnemosyne` recharge le code Python (bind mount `/repo`), `observatory` recharge le board. Un restart coupe l'activation résolveur en cours ; le superviseur la reprend.
- `config/config.yaml` local est en mode test : `resolver.enabled: true`, `auto_feed: false`, `sources_freeze: false`. À restaurer à la fin du batch.
- Corpus résolveur : **95 phrases** (vidéo Citroën `01grGKLcVOc`), une tâche par phrase (re-runs possibles). Au 27/11 : 75 terminées, 19 en file, 2 en attente, 1 en échec. Une question opérateur #514 (carte postale Tribunal de commerce, 400×623, CC BY-NC-ND) est en attente ; #505 a un `[SOURCES READY]` en attente. La question #514 occupe le créneau de question ouverte du résolveur sans bloquer le worker ni la file : l'opérateur tranche ; recommandation de l'agent : **Refuse — aucune image** (licence NC/ND + basse résolution + sujet générique), ce qui libère le créneau et permet à #505 d'avancer.
- Atelier : 2 cartes en échec (#535/#536, annulées) ; les anciennes missions de plus de 2 jours sont archivées.

# Contributing

- A new source = `config/sources/<id>.yaml` + a `Connector` in `src/mnemosyne/sources/` + registration in `sources/__init__.py` + a mocked test (never hit the network in tests). Normalize into a result (`Asset`) at the connector boundary.
- **Self-extension** runs through `dev/guard.py`: writes only under `config/sources/`, `src/mnemosyne/sources/`, `tests/`, `docs/`; never `.env`, `vault/`, `data/`, `agents/`, `heartbeat/`, `reputation/`, `dev/`, `AGENTS.md`, `pyproject.toml`; no `--force`/`reset`/`clean`; lint + tests must pass; PR reviewed by a human.
- Prefer the smallest diff that fixes the problem; keep token use low (`Grep`/`Glob`, sliced reads, `tail`/`grep ERROR` on logs).
- Architecture decisions are recorded in `docs/`.
