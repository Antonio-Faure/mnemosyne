# Attentes d'e-mail — garer une tâche jusqu'à la réponse

## Pourquoi

L'agent navigateur envoie parfois un e-mail (demande d'autorisation, métadonnée
manquante, précision) et doit attendre la réponse. Interroger la webmail en
boucle brûle des tokens et garde une session navigateur ouverte. `wait_for_email`
transforme cette attente en **état garé durable** :

1. l'agent enregistre des critères : de préférence le `send_id` de l'e-mail
   envoyé (destinataire, objet et Message-ID dérivés), ou un expéditeur
   (`from_address`) / un `in_reply_to` explicites ;
2. un message marqueur est posté dans la boîte de la tâche pour qu'elle ne se
   ferme pas ;
3. `next_task()` gare la tâche (aucune activation, aucun token) ;
4. le job `email_watch` du heartbeat interroge la boîte IMAP configurée ;
5. sur correspondance, l'e-mail est posté dans la boîte de la tâche et la tâche
   redevient éligible au tick suivant.

L'e-mail est ici **une entrée seulement** : `wait_for_email` n'envoie rien et ne
scrape pas la webmail. L'agent navigateur envoie lui-même via Gmail dans Chrome
après approbation opérateur.

## Flux e-mail complet

`draft_email` → `request_email_approval` (outil de fin) → `begin_email_send` →
envoi dans Gmail → `record_email_sent` (ou `mark_email_send_failed`) →
`wait_for_email(send_id=...)` (outil de fin). Voir `docs/OUTREACH.md` et
`agents/browser.md`. `request_email_approval` et `wait_for_email` sont des
**outils de fin** : la session s'arrête et il ne faut pas rappeler `finish`
ensuite.

## Identité unique et configuration

`identity.agent_email` est l'adresse unique de l'agent (celle du compte Gmail
connecté dans le profil Chrome et de l'utilisateur IMAP). La configuration
`email` ne définit pas de seconde adresse : l'utilisateur IMAP effectif doit
être égal (normalisé en minuscules) à `identity.agent_email`.

`config/config.yaml` :

```yaml
identity:
  agent_email: archivist.mnemosyne@gmail.com

email:
  enabled: false              # true une fois les identifiants disponibles
  imap_host: imap.gmail.com
  imap_port: 993
  imap_ssl: true
  folder: INBOX
  poll_interval_s: 60
  lookback_days: 14
  max_body_chars: 4000
  username_env: MNEMOSYNE_EMAIL_USER
  password_env: MNEMOSYNE_EMAIL_PASSWORD
```

Les identifiants sont lus d'abord dans l'environnement, puis dans le vault sous
le nom de variable en minuscules :

```bash
# .env (jamais commité)
MNEMOSYNE_EMAIL_USER=archivist.mnemosyne@gmail.com
MNEMOSYNE_EMAIL_PASSWORD=xxxx-xxxx-xxxx-xxxx   # mot de passe d'application Gmail

# ou
mnemosyne vault set mnemosyne_email_password xxxx-xxxx-xxxx-xxxx
```

Gmail exige IMAP activé et un **app password** (le mot de passe du compte n'est
pas accepté). La boîte est ouverte `readonly=True` et les messages sont lus avec
`RFC822` : drapeaux et état de lecture ne changent pas.

`watcher_ready()` exige `email.enabled`, un hôte IMAP, des identifiants résolus
et `MNEMOSYNE_EMAIL_USER == identity.agent_email` (normalisé). `wait_for_email`
et `request_email_approval` refusent tôt (échec de l'outil, sans stationnement)
si le watcher ou l'identité ne sont pas prêts. `email.enabled: false` empêche le
heartbeat d'ouvrir une socket ; après changement, redémarrer le conteneur.

## Contrat de l'outil

Réservé à l'**agent navigateur** (le codeur ne l'a pas : l'e-mail est le travail
du navigateur, le codeur ne doit pas se garer sur une attente IMAP).

```text
wait_for_email(
  send_id=42,                          # préféré : dérive destinataire, objet, Message-ID
  from_address="person@example.org",   # ou expéditeur exact / @domaine
  in_reply_to="<outgoing@example.org>",# ou Message-ID de l'e-mail envoyé
  subject_contains="permission",       # optionnel
  timeout_s=0,                         # 0 = jamais de timeout (max 30 jours)
  reason="attente du consentement de l'institution"
)
```

Règles d'enregistrement :

- avec `send_id` : l'envoi doit appartenir à la tâche, être au statut `sent` et
  ne pas déjà être associé à une attente `pending` ou `matched` (une attente
  annulée/expirée/vaincue peut être refaite) ; `from_address`, `in_reply_to` et
  `subject_contains` optionnels peuvent préciser/narrower le matching ;
- sans `send_id` : au moins un de `from_address` / `in_reply_to` est requis
  (`subject_contains` seul est trop large) ; `from_address` doit être une
  adresse exacte ou un suffixe `@domaine` (sous-chaîne sans `@` refusée) ;
- une seule attente `pending` par tâche ;
- `timeout_s=0` (défaut) = aucun timeout ; au-delà, timeout borné à 30 jours.

L'outil renvoie :

> attente email #N enregistrée — arrête ton tour. La session sera remise dans
> la file automatiquement quand un email correspondant arrivera.

L'agent arrête son tour comme avec `ask_operator` ; comme c'est un outil de fin,
il n'appelle pas `finish`.

## Règles de correspondance

Un message correspond quand :

- il arrive dans le dossier configuré après le plancher de scan de l'attente
  (tolérance d'horloge 1 h) ;
- avec `send_id` : l'expéditeur est l'un des destinataires de l'envoi (À ou Cc) ; si le
  Message-ID de l'envoi est connu, `In-Reply-To`/`References` doit le contenir ;
  sinon le sujet de réponse (préfixes `Re:`/`Fwd:` retirés) correspond à l'objet
  envoyé et la date est postérieure à l'envoi (tolérance 1 h) ;
- avec critères explicites : `from_address` correspond exactement ou par suffixe
  `@domaine` ; `subject_contains` est optionnel ; `in_reply_to` apparaît dans
  `In-Reply-To` ou `References` (crochets ignorés) ;
- l'expéditeur n'est jamais `identity.agent_email` ;
- une réponse automatique est exclue (`Auto-Submitted` différent de `no`,
  `X-Autoreply`, `X-Autorespond`, `Precedence: auto_reply`) ;
- aucun matching sur le seul corps ; un UID déjà livré n'est jamais relivré.

Chaque attente a son propre plancher `scan_since` (`sent_at - 1 h` pour un
`send_id`, `created_at - 1 h` sinon) et son curseur `last_checked_uid` (initial
0). Cela retrouve une réponse arrivée **avant** l'enregistrement de l'attente.
Un marqueur `(account, folder, UIDVALIDITY)` par compte/dossier permet de
remettre les curseurs à zéro si `UIDVALIDITY` change ; une attente enregistrée
pour un autre compte que `identity.agent_email` courant est ignorée. La
livraison est idempotente par `(wait_id, UIDVALIDITY, UID)` plus le Message-ID
lorsqu'il est connu : un crash avant/après ne double pas l'e-mail ni ne perd le
réveil.

Un rebond DSN/expéditeur système lié de façon fiable à un envoi passe l'envoi en
`bounced`, l'attente en `failed`, et poste un message système ; un simple mot du
sujet ne déclenche jamais un rebond.

## Réveil et format du message

Le watcher poste un message de `email` vers l'agent en attente :

```text
[EMAIL RECEIVED]
From: Person <person@example.org>
To: agent@example.org
Subject: Re: permission
Date: ...
Message-ID: <reply@example.org>

<texte brut, max_body_chars>
```

Le marqueur est marqué `handled`, la ligne `email_waits` passe `matched` et un
événement `email.received` est enregistré (sans corps complet). La tâche redevient
éligible : `next_task()` voit le message `email → agent` en attente et réactive
la session avec l'e-mail dans son contexte.

Si `timeout_s > 0` et qu'aucun e-mail ne correspond, le watcher poste un message
`system → agent` (`[EMAIL WAIT #N TIMEOUT]`) et passe l'attente `timed_out`. Les
timeouts sont évalués à chaque tick même si IMAP est indisponible ou si
`email.enabled` a été coupé après l'enregistrement. Avec le défaut `timeout_s=0`,
la tâche reste garée jusqu'à un e-mail, un rebond fiable, un timeout configuré
ou une annulation par l'opérateur.

## Opérations

- `mnemosyne queue list` distingue `⏳ attend ta réponse`,
  `⏳ attend approbation e-mail` et `📧 attend un email`.
- `mnemosyne queue cancel-wait <task_id> [--reason ...]` annule les questions
  en attente, les attentes e-mail et les envois actifs (`draft`,
  `pending_approval`, `approved`) d'une tâche `running`, la garde `running` et
  la réveille par un message système. Un envoi `sending` en cours est préservé
  pour vérifier Gmail « Envoyés » avant tout renvoi.
- `mnemosyne queue cancel <task_id>` annule la tâche et ferme avec preuve ses
  questions, attentes et envois actifs, y compris un envoi `sending` ; les
  marqueurs sont traités.
- L'Observatoire montre les événements `email.wait`, `email.received`,
  `email.timeout` et `email.bounced` (aperçus bornés, jamais le corps complet).
- Si IMAP est temporairement indisponible, l'attente reste `pending` et le job
  réessaie à l'intervalle suivant ; les timeouts continuent de fonctionner.
- Une attente survit à un redémarrage (SQLite) ; le job `email_watch` est
  recréé au démarrage quand `email.enabled` est vrai ou que des attentes
  `pending` existent (pour continuer d'évaluer leurs timeouts).
- Au démarrage, une migration unique (`email_wait_legacy_v1`) efface un ancien
  critère `from_address` invalide s'il reste un critère valide, sinon ferme
  l'attente avec preuve et réveille la tâche.

## Limites

- IMAP seulement ; pas d'API Gmail / OAuth, pas de scraping de webmail.
- Texte brut seulement ; les pièces jointes sont ignorées.
- Au plus 500 nouveaux UID scannés par attente et par poll depuis son plancher
  `scan_since`/`last_checked_uid` ; une boîte très ancienne ou très volumineuse
  peut nécessiter des critères plus précis (`send_id`, expéditeur, sujet).
- L'e-mail n'est pas un canal opérateur : `mnemosyne answer` répond à
  `ask_operator`, pas à une attente d'e-mail. Utiliser `queue cancel-wait` pour
  annuler une attente sans annuler la tâche, ou `queue cancel` pour la tâche.
- L'agent navigateur envoie toujours l'e-mail lui-même dans Gmail via Chrome ;
  cette fonction ne fait que surveiller la réponse.
