# Canal opérateur — questions des agents via Telegram

> Validé le 2026-10-04 ; refonte 2026-12-19 : `ask_operator` **enregistre la
> question et gare la tâche** sans tenir le worker. La réponse de l'opérateur
> réveille la tâche au tick suivant. Le canal vit dans la **boîte de la
> tâche**, jamais dans la file. L'approbation d'un brouillon d'e-mail passe par
> son outil dédié **`request_email_approval`** (outil de fin), pas par
> `ask_operator`.

## Quand déranger l'opérateur (politique)

L'opérateur humain **n'est pas un valideur de routine**. Il a 24 h dans une
journée ; chaque sollicitation doit être justifiée.

**Déclencheurs légitimes :**

1. **doute réel sur la marche à suivre** — pas sur l'exécution d'une action
   déjà prévue et encadrée par un document ;
2. un **humain demande un contact humain** (institution, correspondant,
   demande d'appel ou de visio) ;
3. **décision de politique** : licence restrictive, argent/paiement, éthique,
   données personnelles, accès non public ;
4. **blocage humain** : captcha, vérification SMS/identité, signature,
   appel téléphonique.

**Jamais pour :** créer ou annuler une tâche, ouvrir une PR, lancer un test,
choisir une source, réessayer une requête, demander une clé ou un compte (c'est
le travail du navigateur), ou faire valider une action de routine. Pour un
brouillon d'e-mail, l'agent n'utilise pas `ask_operator` : il appelle
`request_email_approval`, qui soumet le **brouillon exact** à validation.

**Politique d'approbation e-mail (unique)** : tout e-mail **rédigé par un agent**
et sortant vers une institution exige la validation de l'opérateur sur le
brouillon exact (destinataire, Cc, objet, corps complet) via
`request_email_approval` (`Valide — envoyer` / `Refuse`). Seuls les e-mails
**transactionnels générés par un site** (code de vérification, confirmation
d'inscription) sont exclus de cette validation : ils ne sont pas rédigés par
l'agent.

**Règle d'arbitrage :** en cas d'hésitation entre agir et demander, agis
conformément aux règles écrites. Ne demande que si l'action est **irréversible
ET sort du cadre écrit**.

## Le principe

- **Un troisième correspondant** dans la boîte : `operator`. Les agents
  écrivent `agent → operator` (une question), l'opérateur répond
  `operator → agent`. La question et sa preuve sont conservées en base jusqu'à
  un nettoyage/rétention explicite ; la fermeture terminale de la tâche les clôt
  sans les supprimer.
- **`ask_operator` est un outil de fin non bloquant** : l'agent enregistre la
  question (`operator_asks`) et **arrête son tour**. La tâche est garée (elle
  reste `running`, mais `next_task()` la saute), le worker est immédiatement
  libre pour une autre tâche, et la file comme le canal Telegram continuent
  d'avancer. Aucune boucle `sleep` ni attente bloquante dans l'outil.
- **La réponse réveille la tâche** : le listener Telegram (long poll
  permanent) écrit la réponse dans `operator_asks` et poste un message
  `operator → agent` dans la boîte de la tâche ; la session reprend au tick
  suivant avec la réponse. Le message de question `agent → operator` est
  marqué traité pour que le superviseur ne le réinjecte pas.
- **Aucune expiration** : pas de timeout automatique. Une question sans
  réponse laisse sa tâche garée sans bloquer les autres ni le worker ; il faut
  répondre (Telegram ou `mnemosyne answer`) ou annuler la tâche.
- **Une seule question affichée par agent** : une deuxième question du même
  agent est enregistrée en file (`queued`) et n'est expédiée qu'après la
  réponse à la précédente. Les autres agents (bots séparés) gardent leur propre
  question affichée en parallèle.

## Approbation d'e-mail (`request_email_approval`)

Flux exact du navigateur :

```text
draft_email → request_email_approval (outil de fin) → begin_email_send
→ envoi dans Gmail via Chrome → record_email_sent → wait_for_email (outil de fin)
```

- `draft_email(to, cc, subject, body)` crée l'unique brouillon actif et son
  `message_hash` (hash du message complet canonique) ; aucun envoi. Modifier le
  brouillon invalide toute approbation et ferme la question d'approbation
  ouverte.
- `request_email_approval(send_id)` est un **outil de fin** : la tâche est
  garée, le worker est libre, et Telegram affiche le brouillon exact — **À, Cc,
  Objet, Corps complet** — avec le hash et les options **`Valide — envoyer`** et
  **`Refuse`**. L'agent ne rappelle jamais `finish` après cet outil.
- Seule la réponse exacte `Valide — envoyer` sur le hash attendu approuve un
  envoi encore `pending_approval` ; toute autre réponse est un refus. Un tap
  tardif sur une question fermée est rejeté. Si le brouillon a changé, aucune
  approbation n'est enregistrée.
- La question n'a **aucun timeout** : elle reste garée jusqu'à la réponse
  (`Telegram` ou `mnemosyne answer`) ou son annulation (`queue cancel-wait` /
  `queue cancel`).
- Après approbation, l'agent appelle `begin_email_send(send_id)` puis envoie le
  brouillon exact dans Gmail via Chrome et atteste `record_email_sent`. En cas de
  crash en `sending`, il vérifie d'abord l'onglet « Envoyés » de Gmail :
  `record_email_sent` si le message y est, sinon `mark_email_send_failed`, puis
  nouveau brouillon et nouvelle approbation — **jamais de renvoi aveugle**.
- `wait_for_email(send_id=...)` est un **outil de fin** qui gare la tâche jusqu'à
  la réponse par la veille IMAP. `timeout_s=0` (défaut) = aucun timeout ; un
  `timeout_s > 0` réveille la tâche avec `[EMAIL WAIT #N TIMEOUT]`. L'attente et
  `request_email_approval` refusent tôt si la veille ou l'identité unique
  `identity.agent_email` ne sont pas prêtes ; à l'agent de faire le préflight
  Gmail avant toute mission e-mail. Détail : `docs/EMAIL-WAIT.md`.

## Ordonnancement

1. La tâche travaillée le plus récemment continue (sa session est chaude).
2. Sinon, les tâches qui ont une **réponse/agent-message en attente**
   (reprise après crash, réponse opérateur, `[SOURCES READY]`) reprennent, la
   plus ancienne d'abord.
3. Sinon, la plus ancienne tâche **nouvelle** (FIFO).
4. Les tâches **garées** — question opérateur ouverte, approbation e-mail en
   attente, attente d'e-mail, demande de source `open`/`pr_open` — sont sautées
   par `next_task()` : elles ne consomment ni worker ni token, et la file avance.
5. **Une question opérateur ouverte prime sur un message système** : même si
   un `[SOURCES READY]` est en attente, la tâche reste garée jusqu'à la
   réponse, puis reprend avec les deux messages. Un redémarrage ne supprime ni
   la question en base ni le message Telegram : le listener reprend
   `getUpdates` au même offset et la réponse reste valable.

## Telegram : trois bots, une question à la fois par agent

- **Un bot par agent** (`coder`, `browser`, `resolver`) : tu sais toujours qui
  parle, et chaque agent a son propre fil.
- **Une seule question affichée par type d'agent** : tant que la question d'un
  agent n'a pas de réponse, aucune autre question de **ce même agent** n'est
  affichée ni expédiée ; elle est enregistrée en file (`queued`) et part dès
  que tu réponds. Les autres agents (bots séparés) peuvent avoir chacun une
  question en parallèle : une question `browser` ne bloque plus une question
  `resolver`.
- La question part avec des **boutons inline** (2 à 6 options) + un bouton
  **✏️ Autre réponse** (tu réponds au message, texte libre, max 500 caractères).
- **Question longue** : au-delà de 4096 caractères, Telegram refuse le
  message. La question est découpée en plusieurs messages consécutifs ; les
  boutons sont sur le dernier. On ne perd pas le brouillon long.
- **Échec d'envoi** : le sender réessaie avec un backoff (2 s → 5 min), pas
  toutes les deux secondes. Après 5 tentatives, la question passe en
  `delivery_failed` et la tâche est réveillée avec l'échec au lieu de bloquer
  un worker à vie.
- **Un bot en échec ne bloque pas les autres** : à chaque tick, le sender
  envoie au plus une question par agent. Une question `browser` non délivrée
  n'empêche plus la question `resolver` de partir.
- Si le tool fournit `image_url`, Telegram envoie d'abord une **photo** avec
  la question en légende ; si l'URL n'est pas récupérable par Telegram, le
  message texte reprend l'URL.
- Seul **ton chat** est écouté ; tout autre expéditeur est ignoré.
- Après ta réponse, le message Telegram est édité pour montrer le choix. Un
  bouton ancien reste utilisable : l'acquittement du clic peut expirer, la
  carte est éditée quand même (et un message de confirmation est posté si
  l'édition échoue).

## Pourquoi un long poll (et pas un job toutes les 30 s)

Le bridge suit l'architecture du gateway Hermes : un **processus persistant**
qui long-poll `getUpdates` par bot, au lieu d'un job périodique. Telegram garde
la requête jusqu'à 25 s et la rend dès qu'un clic ou un message arrive :
l'acquittement et l'édition de la carte partent dans la seconde, et la réponse
réveille la tâche immédiatement. Chaque bot a sa boucle indépendante ; une
erreur réseau fait un backoff puis reprend, sans bloquer les autres bots.
- Un seul lecteur d'updates : le conteneur (Telegram n'autorise qu'un lecteur
  par bot).

## Quand les agents ont le droit de demander

Uniquement ce qu'**aucun agent** ne peut faire :

- vérification humaine : captcha, SMS, pièce d'identité ;
- décision de politique : activer une source à licence restrictive ;
- action impossible autrement.

**Jamais** pour obtenir une clé/un compte (c'est le travail du navigateur via
`send_message`), ni pour un choix technique, ni pour du confort. **Jamais
d'abonnement payant, jamais de paiement** : si un accès exige de payer,
l'agent abandonne et le dit dans son `finish`. Jamais de secret dans une
question.

## Mise en place (une fois)

1. **Créer trois bots** chez [@BotFather](https://t.me/BotFather) :
   `/newbot` → ex. `mnemosyne_coder_bot`, `mnemosyne_browser_bot` et
   `mnemosyne_resolver_bot`.
2. **Déposer les tokens dans `.env`** (l'environnement est prioritaire) :
   ```bash
   MNEMOSYNE_CODER_BOT_TOKEN=<token coder>
   MNEMOSYNE_BROWSER_BOT_TOKEN=<token browser>
   MNEMOSYNE_RESOLVER_BOT_TOKEN=<token resolver>
   ```
   Variante vault :
   ```bash
   mnemosyne vault set mnemosyne_coder_bot_token <token coder>
   mnemosyne vault set mnemosyne_browser_bot_token <token browser>
   mnemosyne vault set mnemosyne_resolver_bot_token <token resolver>
   ```
3. **Ouvrir chaque bot et appuyer sur /start** (un bot ne peut pas écrire le
   premier). Ton chat id est le même que pour les alertes
   (`MNEMOSYNE_TELEGRAM_CHAT_ID`) ; `mnemosyne telegram updates` l'affiche.
4. **Renseigner les chat ids dans `.env`** :
   ```bash
   MNEMOSYNE_CODER_CHAT_ID=<ton id>
   MNEMOSYNE_BROWSER_CHAT_ID=<ton id>
   MNEMOSYNE_RESOLVER_CHAT_ID=<ton id>
   ```
   puis **activer le canal** dans `config/config.yaml` :
   ```yaml
   operator:
     enabled: true
     coder:    { bot_token_env: MNEMOSYNE_CODER_BOT_TOKEN,    chat_id_env: MNEMOSYNE_CODER_CHAT_ID }
     browser:  { bot_token_env: MNEMOSYNE_BROWSER_BOT_TOKEN,  chat_id_env: MNEMOSYNE_BROWSER_CHAT_ID }
     resolver: { bot_token_env: MNEMOSYNE_RESOLVER_BOT_TOKEN, chat_id_env: MNEMOSYNE_RESOLVER_CHAT_ID }
   ```
   (`chat_id` direct reste possible et prioritaire sur l'environnement.)
5. Redémarrer le conteneur (`docker compose up -d`). Le listener démarre avec
   le heartbeat : long poll permanent des trois bots, sans job périodique.

## Commandes

```bash
mnemosyne queue list                 # ⏳ attend ta réponse, ⏳ attend approbation e-mail, 📧 attend un email
mnemosyne answer <task_id> "texte"   # répondre à une question sans Telegram (fallback CLI)
mnemosyne queue cancel-wait <task_id> [--reason "..."]  # annuler questions/attentes/envois actifs sauf sending en cours, garder la tâche running
mnemosyne queue cancel <task_id>     # annuler la tâche et fermer proprement ses questions, attentes et envois (y compris sending)
```

`answer` répond aux questions (`question` ou `email_approval`) ; pour une
approbation d'e-mail, le texte exact `Valide — envoyer` approuve, toute autre
réponse refuse. `cancel-wait` réveille la tâche par un message système sans
l'annuler : il annule questions, attentes et envois actifs (`draft`,
`pending_approval`, `approved`) mais **préserve un envoi `sending`** en cours,
à vérifier dans Gmail « Envoyés » avant tout renvoi ; `queue cancel` annule la
tâche et ferme aussi cet envoi `sending` avec preuve. Le chien de garde alerte
si une question attend depuis plus de 2 h.

## Où c'est dans le code

- `src/mnemosyne/operator/models.py` — schéma partagé des outils (`question`,
  2-6 `options` label+description ; options canoniques d'approbation e-mail
  `Valide — envoyer` / `Refuse`, `wait_for_email`).
- `src/mnemosyne/operator/telegram.py` — rendu des questions, **listener long
  poll** (`listen_forever`, un `getUpdates` par bot), `register_ask` et
  `register_email_approval_ask` (enregistrement sans attente, questions suivantes
  en file par agent), `deliver_operator_answer` atomique, envoi et routage des
  réponses (`handle_update` est testable sans réseau).
- `src/mnemosyne/email_store.py` — envoi e-mail durable, hash canonique,
  approbation liée au hash, transitions `draft` → `pending_approval` →
  `approved` → `sending` → `sent`/`bounced`/`failed`/`rejected`/`cancelled`.
- `src/mnemosyne/mailwatch.py` — veille IMAP idempotente, identité unique
  `identity.agent_email`, `wait_for_email`.
- `src/mnemosyne/db.py` — tables `operator_asks`, `email_waits`, `email_sends`,
  `email_deliveries` + `next_task()` (tâches garées sautées, reprise
  prioritaire) + clôture des enfants de tâche.
- `src/mnemosyne/agents/mailbox.py` — `operator` comme correspondant.
- `src/mnemosyne/agents/supervisor.py` — injection de la réponse
  (`--- réponse de l'opérateur ---`), destinataires filtrés aux agents.
- `src/mnemosyne/dev/tools.py` + `src/mnemosyne/agents/browser_agent.py` +
  `src/mnemosyne/resolver/agent.py` — outils de fin non bloquants
  `ask_operator`, `request_email_approval`, `wait_for_email` (navigateur).
- `agents/coder.md` / `agents/browser.md` / `agents/resolver.md` — les règles
  de questionnement, le flux e-mail exact et le stationnement de la tâche.
- `src/mnemosyne/heartbeat/scheduler.py` — démarrage du listener et réveil
  immédiat de la tâche répondue.
- `src/mnemosyne/heartbeat/jobs.py` — job `email_watch` et ancien job
  `telegram`, désormais no-op (drainage d'un job en file lors d'une mise à jour).
- `src/mnemosyne/cli.py` — `queue list`, `answer`, `cancel`, `cancel-wait`.
- `src/mnemosyne/monitor.py` — alerte « attend une réponse » (> 2 h).
