# Sessions navigateur et e-mail durables — refonte par l'état

Date : 2026-12-20
Statut : design proposé, en attente de validation opérateur

## Intention et pourquoi

Les données sont déjà persistées (profil Chrome sur `data/`, caches Stirrup,
tables `operator_asks`/`email_waits`, vault), mais les **machines à états et
les contrats** ne sont pas durables :

- les questions opérateur ne se ferment pas avec leur tâche ; des questions
  orphelines bloquent le canal d'un agent pour toujours (en base live :
  questions #643 et #691 en attente depuis plusieurs jours) ;
- l'e-mail sortant n'existe pas comme entité : pas de brouillon structuré, pas
  d'approbation liée au hash exact, pas de Message-ID, pas de statut
  d'envoi/rebond ; `wait_for_email` est un outil ordinaire, pas un outil de
  stationnement, et `email.enabled: false` laisse la chaîne à moitié branchée ;
- l'identité de messagerie est éclatée entre le profil Gmail de Chrome, les
  identifiants IMAP et `identity.agent_email` ;
- les transitions e-mail/opérateur ne sont pas atomiques et ne sont pas
  idempotentes par UID/message ;
- Chrome est lancé une fois par l'entrypoint sans supervision ; la récolte de
  cookies ouvre un onglet dans le Chrome live sans prendre le bail navigateur,
  et trois copies du retry 403 coexistent ;
- le harness navigateur s'appuie sur des gardes textuelles et un état de clic
  sur disque non fiable après reboot.

Le chantier rend la navigation et l'e-mail **durables et compréhensibles** :
chaque envoi, approbation, attente, question et session a un état structuré et
des transitions atomiques ; Chrome est une ressource unique supervisée ; les
outils disent la vérité sur les comptes et les capacités disponibles.

## Objectifs

1. **E-mail sortant comme entité durable** : brouillon structuré, hash exact,
   approbation opérateur liée au brouillon approuvé, statut d'envoi, lien
   éventuel au Message-ID/réponse, rebond visible.
2. **Attente d'e-mail durable et fiable** : `wait_for_email` devient un outil
   de fin/stationnement ; l'attente est liée à l'envoi quand pertinent ; la
   livraison et le timeout sont atomiques et idempotents (UID/Message-ID) ;
   les timeouts fonctionnent même si IMAP est momentanément indisponible.
3. **Cycle de vie des enfants de tâche** : `operator_asks` et `email_waits`
   naissent et meurent avec la tâche ; une tâche annulée/terminée ne laisse
   aucun orphelin ; une question ou une attente ne bloque jamais un canal ou
   un worker après la mort de sa tâche.
4. **Identité de messagerie unique** : `identity.agent_email` est la référence ;
   l'utilisateur IMAP doit correspondre ; le compte Gmail du profil Chrome est
   vérifié avant toute mission e-mail ; les outils refusent tôt si la veille
   ou l'identité est incomplète.
5. **Session Chrome unique et supervisée** : Chrome est relancé s'il meurt ;
   toute activation navigateur et toute récolte de cookies passent par une
   couche `browser_session` unique qui vérifie CDP et respecte le bail
   navigateur ; un seul retry 403 partagé, cache mémoire invalidé sur échec ;
   le profil Chrome reste la seule vérité durable.
6. **Observabilité et prompts alignés** : l'opérateur voit les brouillons en
   attente, les envois, les attentes et les questions avec leur âge/état ; les
   prompts et docs décrivent le contrat réel, sans contradiction.

## Non-objectifs

- Pas d'API Gmail / OAuth ni d'envoi SMTP : l'envoi reste fait dans l'interface
  Gmail via Chrome, la lecture reste IMAP.
- Pas d'envoi automatique d'e-mail : toute action sortante est rédigée par
  l'agent et validée par l'opérateur.
- Pas de changement de politique d'accès (profil Chrome réel, contournement
  d'accès déjà assumé, pas de proxy ni de captcha).
- Pas de refonte générale de Stirrup ni de l'Observatoire.
- Pas de nouvel endpoint public de recherche.

## Anti-objectifs

- Deviner un Message-ID, un compte ou un statut depuis du texte libre ou une
  note.
- Considérer `email.enabled` ou une variable d'environnement comme preuve que
  le compte Gmail du profil correspond.
- Réparer après coup par une boucle de nettoyage silencieuse des questions ou
  e-mails orphelins.
- Ouvrir un onglet dans le Chrome de l'agent pendant son activation.
- Supprimer les gardes d'accès existants ou introduire un proxy/miroir.

## Contraintes

- SQLite avec migrations additives idempotentes (`Database._migrate` + marqueur
  `kv`).
- Tests hors ligne : IMAP, CDP, Chrome, Telegram et Gmail simulés.
- Aucun secret dans les messages, logs ou commits ; vault/`.env` uniquement.
- Nomenclature : `docs/NOMENCLATURE.md` (résultat, source, opérateur, etc.).
- Le working tree reste propre par commit ; `ruff` + suite complète avant
  chaque commit.
- Les décisions déjà prises (ask_operator non bloquant, `finish_source`,
  flags de sources, recherche live) restent en place.

## Approches considérées

### A. Refonte complète par l'état (choisie)

Modéliser l'envoi e-mail, l'approbation, l'attente et la question comme des
états liés à la tâche ; une seule identité de messagerie ; une seule couche de
session Chrome avec bail et supervision ; transitions transactionnelles et
idempotentes ; prompts/docs/board alignés. Coût : migration DB, plusieurs
outils et modules ; supprime les causes racines.

### B. E-mail d'abord, navigateur ensuite

Traiter d'abord `email_sends`, approbation, identité et attentes, puis Chrome
et cookies. Plus rapide à livrer pour la douleur e-mail, mais laisse les
problèmes de bail Chrome et de supervision pour un second lot.

### C. Navigateur d'abord, e-mail ensuite

Traiter d'abord la supervision Chrome, le bail unique et les cookies, puis
l'e-mail. Utile si l'accès navigateur est le blocage principal, mais ne règle
pas les tâches bloquées par les questions/e-mails.

**Décision** : l'opérateur a choisi A.

## Conception

### 1. Envoi d'e-mail durable et approbation liée au brouillon

Nouvelle table `email_sends` (ou `email_outbox`, nom à trancher par le plan) :

- `id`, `task_id`, `agent`, `account`, `to_addresses`, `cc_addresses`,
  `subject`, `body`, `message_hash`, `status` ;
- statuts finis : `draft`, `pending_approval`, `approved`, `sending`, `sent`,
  `bounced`, `failed`, `rejected`, `cancelled` ;
- `approval_ask_id`, `approved_at`, `approved_hash`, `send_started_at`,
  `message_id` (si l'agent peut le relever dans Gmail), `sent_at`,
  `bounce_at`, `bounce_info`, `created_at`, `updated_at` ;
- `message_hash` couvre le **message sortant complet canonique** :
  `{to, cc, subject, body}` (adresses normalisées en minuscules, lignes du
  corps normalisées en `\n`, ordre des destinataires conservé). Modifier un
  destinataire, un Cc, l'objet ou une ligne du corps change le hash et
  invalide toute approbation antérieure ;
- au plus **un envoi actif** par tâche (`draft`, `pending_approval`, `approved`,
  `sending`) ; les envois passés (`sent`, `failed`, `rejected`, `cancelled`)
  restent en historique. Un index partiel unique porte cette règle.

Outils de l'agent navigateur :

1. `draft_email(send_id=None, to, cc, subject, body)` (outil ordinaire) :
   - sans `send_id`, crée l'unique envoi actif de la tâche au statut `draft`
     (refuse si un envoi actif existe déjà) ;
   - avec `send_id`, met à jour ce brouillon s'il est `draft` ou `rejected` ;
     modifier un brouillon `pending_approval` ferme d'abord la question
     d'approbation périmée (voir plus bas) et le remet en `draft` ; modifier un
     envoi `approved`/`sending`/`sent` est refusé ;
   - retourne `send_id` et `message_hash`. Aucun envoi.
2. `request_email_approval(send_id)` (outil de fin) : passe le brouillon en
   `pending_approval`, crée une question opérateur structurée
   `kind="email_approval"` contenant `send_id`, `message_hash`,
   destinataires, Cc, objet et le corps complet (découpé par le mécanisme
   Telegram existant) ; gare la tâche. Une seule question d'approbation
   ouverte par `send_id`.
3. Réponse opérateur :
   - « Valide » / option d'approbation : seulement si le brouillon est encore
     `pending_approval` et que `message_hash` égale le hash attendu de la
     question, la transaction passe le brouillon en `approved` et enregistre
     `approval_ask_id`/`approved_hash` ;
   - « Refuse » : brouillon `rejected` ;
   - si le brouillon a changé, la question a été fermée ou la tâche annulée :
     aucune approbation n'est enregistrée ; un tap tardif sur un ancien bouton
     Telegram est rejeté et signalé dans la boîte de la tâche.
4. `begin_email_send(send_id)` (outil ordinaire) : exige `approved`,
   `approved_hash == message_hash` et absence de tout autre envoi `sending` ;
   passe le brouillon en `sending` et enregistre `send_started_at`. L'agent
   envoie ensuite immédiatement l'e-mail exact dans Gmail via Chrome, puis
   appelle `record_email_sent(send_id, message_id=None)` (`sending` →
   `sent`, `sent_at` enregistré).
   En cas de crash ou de session interrompue en `sending`, la reprise ne
   renvoie jamais à l'aveugle : le prompt et les outils obligent l'agent à
   vérifier d'abord l'onglet « Envoyés » de Gmail. Si le message y est, il
   appelle `record_email_sent` ; s'il est absent, il appelle
   `mark_email_send_failed(send_id, reason)` (`failed`) avant de créer un
   nouveau brouillon et une nouvelle approbation.
5. `wait_for_email(send_id=...)` (outil de fin) dérive les critères de l'envoi
   `sent` (destinataire, objet, Message-ID si connu) et enregistre
   `email_waits.send_id` ; il peut aussi accepter des critères explicites pour
   une attente sans envoi de l'agent. Il gare la tâche sans attendre dans le
   tour.
6. Un rebond détecté par le watcher (DSN/expéditeur système) passe l'envoi en
   `bounced` si le lien est fiable, sinon laisse l'attente se terminer par
   timeout/annulation ; jamais de faux marquage sur simple mot du sujet.

Politique d'approbation : **tout e-mail rédigé par un agent et sortant vers
une institution exige la validation de l'opérateur sur le brouillon exact**
(`AGENTS.md`, `agents/browser.md`, `harness/skills/email-writing.md`). La
contradiction de `docs/OPERATEUR-TELEGRAM.md` (« jamais pour envoyer un
e-mail conforme ») est corrigée : les seuls e-mails non soumis à cette
validation sont les messages transactionnels générés par un site (code de
vérification, confirmation d'inscription), qui ne sont pas rédigés par
l'agent.

### 2. Attentes d'e-mail durables et idempotentes

`email_waits` est enrichi : `send_id`, `account`, `status`
(`pending|matched|timed_out|cancelled|failed`), `matched_uid`,
`matched_message_id`, `matched_at`, `timeout_at` éventuel. Une table
`email_deliveries` (ou contrainte unique équivalente) garantit qu'un même
`(wait_id, uid)` ou Message-ID ne délivre qu'une fois.

Transitions (fonctions de domaine uniques, testées) :

- `register_wait(...)` : transaction unique qui crée la ligne d'attente et le
  message marqueur dans la boîte de la tâche ; si l'écriture échoue, aucun
  marqueur orphelin. Chaque attente porte `scan_since` (pour un `send_id` :
  `sent_at - 1 h` ; sinon `created_at - 1 h`) et `last_checked_uid` initial à
  `0`, ce qui permet de retrouver une réponse arrivée **avant** l'enregistrement
  de l'attente (cas « l'agent envoie, la réponse arrive pendant qu'il finit son
  tour »). Refuse si :
  - une attente est déjà en cours pour la tâche ;
  - le watcher n'est pas prêt (feature désactivée, identifiants IMAP absents,
    compte IMAP ≠ `identity.agent_email`) ;
  - `send_id` n'est pas au statut `sent` (ou déjà consommé par une attente) ;
  - les critères sont vides/ambigus.
- `deliver_match(wait_id, uidvalidity, uid, message)` : transaction unique qui
  insère la preuve de livraison, poste le message `email → agent`, marque le
  marqueur `handled`, passe l'attente en `matched`, enregistre l'événement. La
  clé d'idempotence est `(wait_id, uidvalidity, uid)` (plus le Message-ID
  lorsqu'il est connu) : un crash avant/après ne peut pas doubler l'e-mail ni
  perdre le réveil, et une reconstruction de boîte (`UIDVALIDITY` changée) ne
  bloque pas une livraison légitime.
- Chaque poll parcourt, par attente, les UID depuis son `scan_since`/dernier
  UID contrôlé, puis avance `last_checked_uid` ; le filigrane global
  `(account, folder, UIDVALIDITY, last_uid)` n'est qu'une optimisation de
  lecture et ne masque jamais une attente neuve.
- `timeout_wait(wait_id)` : transaction unique qui poste le message système de
  timeout, marque le marqueur, passe l'attente en `timed_out`. Les timeouts
  sont évalués à chaque tick même si IMAP est indisponible ou si
  `email.enabled` a été coupé après le dépôt de l'attente.
- `cancel_wait(wait_id)` : annulation opérateur/annulation de tâche ;
  transaction avec preuve et nettoyage du marqueur.
- Le watcher garde un filigrane `(account, folder, UIDVALIDITY, last_uid)` en
  `kv` pour ne pas re-scanner 500 UID à chaque poll ; si UIDVALIDITY change,
  il repart sur une fenêtre bornée. Ce filigrane ne sert qu'à borner la
  lecture : la vérité de livraison reste par attente (`scan_since`,
  `last_checked_uid`, clé d'idempotence avec UIDVALIDITY).

Règles de correspondance :

- avec `send_id` : expéditeur = destinataire de l'envoi (adresse normalisée)
  et, si `message_id` est connu, `In-Reply-To`/`References` doit le contenir ;
  sinon sujet de réponse correspondant à l'objet envoyé et date postérieure à
  l'envoi (tolérance d'horloge 1 h) ;
- avec critères explicites : `from_address` doit être une adresse exacte ou un
  suffixe `@domaine` (plus de sous-chaîne sans `@`), `subject_contains`
  optionnel, `in_reply_to` optionnel ; expéditeur différent de
  `identity.agent_email` ; réponses automatiques exclues ;
- pas de matching sur le seul corps ; jamais de relivraison d'un UID déjà
  livré.

### 3. Cycle de vie des questions et enfants de tâche

`operator_asks` reçoit un champ `kind` (`question` ou `email_approval`),
`ref_id`/`ref_type` (lien vers l'envoi e-mail ou autre entité), `expected_hash`,
et un statut de cycle de vie complet (`pending`, `answered`, `delivery_failed`,
`cancelled`, `closed`) avec dates et preuve. Les règles :

- `next_ask_to_send` ne considère que les questions dont la tâche associée est
  encore `running` et active (jointure `tasks`) ;
- à la fermeture ou l'annulation d'une tâche (`done`, `failed`, `cancelled`,
  `archived`), **toute** question `pending` de cette tâche est fermée
  (`cancelled`/`closed`) dans la même transaction, son message opérateur est
  marqué traité et les entrées Telegram en attente ne bloquent plus l'agent ;
- la réponse (`answer_ask` + message + marquage) est une transaction unique et
  idempotente par `ask_id` : un double tap ou un crash ne crée pas deux
  messages ;
- pour une question `email_approval`, modifier le brouillon (retour à `draft`),
  le refuser ou l'annuler ferme la question ouverte dans la même transaction
  (statut `cancelled`, message opérateur marqué traité) ; un tap tardif ne peut
  jamais approuver un brouillon différent ;
- `queue cancel` d'une tâche ferme aussi ses questions et attentes e-mail
  (mêmes transactions) ;
- migration : les questions/attentes dont la tâche est absente ou terminale
  sont fermées avec preuve `migration` ; les questions encore légitimes d'une
  tâche `running` restent visibles et peuvent être répondues ou annulées.

Les même règles de cycle de vie s'appliquent à `email_waits` et aux brouillons
`email_sends` : fermeture/annulation d'une tâche nettoie ou clôt ses enfants
avec preuve, sans laisser de message marqueur bloquant.

### 4. Identité de messagerie unique

- `identity.agent_email` est l'adresse canonique du compte de l'agent.
- La configuration `email` ne définit plus une seconde adresse : l'utilisateur
  IMAP effectif doit être égal (normalisation minuscules/domaine) à
  `identity.agent_email`. Le mot de passe/app-password reste dans env/vault.
- `watcher_ready()` exige : `email.enabled`, hôte IMAP, credentials résolus,
  et égalité d'adresse ; sinon erreur explicite.
- `wait_for_email` et `request_email_approval` refusent tôt (échec de l'outil,
  pas de stationnement) si le watcher ou l'identité n'est pas prêt.
- Avant toute mission e-mail, le prompt navigateur impose un préflight Gmail :
  vérifier que le compte affiché dans Gmail correspond à
  `identity.agent_email` ; sinon s'arrêter et demander à l'opérateur (pas
  d'envoi, pas d'attente).
- La doc (`docs/CREDENTIALS.md`, `docs/EMAIL-WAIT.md`) et `.env.example`
  présentent l'adresse unique et les conditions de préflight.

### 5. Une seule couche session Chrome, supervisée

Créer `src/mnemosyne/browser/session.py` comme unique propriétaire des
opérations CDP/cookies :

- `ensure_ready()` : vérifie `/json/version` avec un timeout court ; retourne
  un état (`ready`/`unavailable`) ; appelé avant toute activation navigateur
  (Atelier, warmup, missions navigateur) et avant toute récolte de cookies.
  Si CDP est indisponible, l'activation n'est pas lancée et la tâche n'est pas
  consommée ; le job réessaie au tick suivant avec alerte après seuil.
- Bail : la récolte de cookies prend le bail `browser` (ou un bail CDP dédié
  partagé avec lui) avec attente bornée ; si l'agent navigateur travaille,
  elle n'ouvre pas d'onglet concurrent et échoue proprement (`None`) pour
  retenter plus tard.
- `cookies_for(url, force=False)` : cache mémoire par hôte, TTL positive
  courte, négatif court, **invalidé sur tout 403** ; le profil Chrome reste la
  seule vérité durable. Un `browser_session` unique est utilisé par
  `HttpClient`, `resolver/imagecheck` et `resolver/agent` ; les trois copies
  du retry 403 fusionnent en une seule fonction (retry une fois avec cookies,
  même User-Agent, URL officielle inchangée).
- Supervision Chrome : `docker/entrypoint.sh` lance un superviseur
  (script shell) qui relance Chrome s'il s'arrête, nettoie les verrous
  `Singleton*` au besoin, conserve le profil `data/chrome-profile` et les
  options d'accès documentées ; les logs sont bornés et un échec répété est
  visible dans `/health`/les logs. Xvfb/VNC restent comme aujourd'hui.
- Durcissement ciblé du harness : garde `fail-closed` (si les helpers
  attendus disparaissent, l'outil échoue explicitement au lieu de continuer
  sans garde), état anti-double-clic horodaté en temps réel et scopé par
  tâche, capture retournée par l'outil plutôt que devinée par mtime, liste
  d'environnement explicite pour les sous-processus. Les contournements
  d'accès existants (profil réel, options Chrome) restent documentés.

### 6. Observabilité, CLI et prompts

- Événements structurés : `email.draft`, `email.submitted`, `email.approved`,
  `email.rejected`, `email.sent`, `email.bounced`, `email.wait`,
  `email.received`, `email.timeout`, `ask.delivery_failed`, `ask.closed`.
- Board/session : afficher les questions et attentes avec leur âge/statut, le
  brouillon en attente d'approbation et son lien vers l'envoi ; une tâche
  garée n'est plus présentée comme active indéfiniment sans motif.
- CLI : `mnemosyne queue list` distingue attente opérateur / e-mail /
  approbation ; `mnemosyne answer` répond aux questions ; `queue cancel`
  ferme proprement les questions et attentes liées. Un opérateur peut annuler
  une question ou une attente sans éditer la base.
- Prompts : `agents/browser.md` et `harness/skills/email-writing.md` décrivent
  le cycle `draft_email → request_email_approval → envoi Gmail →
  record_email_sent → wait_for_email` ; `docs/EMAIL-WAIT.md`,
  `docs/OPERATEUR-TELEGRAM.md`, `docs/CREDENTIALS.md`, `docs/RUNBOOK.md` et
  `docs/OUTREACH.md` sont alignés (une seule politique d'approbation, un seul
  compte, outils de fin).

## Ce qui reste à trancher par le builder

- nom exact des modules (`email_store.py` vs extension de `db.py`), des tables
  et des champs JSON d'évidence ;
- format exact de la question Telegram d'approbation (découpage du corps
  complet, boutons Valide/Refuse, hash affiché ou non) ;
- stratégie de collecte du Message-ID depuis Gmail (si disponible) et de
  détection des rebonds DSN ;
- tests de migration et de concurrence (double livraison, crash simulé) ;
- détail du superviseur shell Chrome (PID, backoff, healthcheck) et de son
  intégration au conteneur.

## Décisions opérateur / appels proposés

- **Approbation e-mail** : tout e-mail rédigé par un agent et sortant exige la
  validation opérateur du brouillon exact ; les e-mails transactionnels
  générés par un site (codes de vérification) en sont exclus. La phrase
  contradictoire de `docs/OPERATEUR-TELEGRAM.md` est corrigée.
- **Identité** : `identity.agent_email` est l'adresse unique ; l'utilisateur
  IMAP doit correspondre ; Gmail dans Chrome est préflighté avant mission.
- **Envoi** : reste manuel dans Gmail via Chrome (pas de Gmail API/SMTP dans
  ce lot) ; `begin_email_send` précède le clic, `record_email_sent` l'atteste ;
  après crash en `sending`, vérifier l'onglet « Envoyés » avant toute reprise,
  jamais de renvoi aveugle.
- **Brouillons** : un seul envoi actif par tâche ; un brouillon modifié invalide
  et ferme la question d'approbation précédente ; le hash couvre
  destinataires/Cc/objet/corps.
- **Attentes** : `timeout_s=0` par défaut (garage sans expiration), l'agent
  peut fixer un timeout ; les questions opérateur restent sans expiration,
  mais visibles et annulables.
- **Accès Chrome** : conserver le profil réel, `--password-store=basic`,
  les options anti-automatisation et le contournement d'accès déjà assumé ;
  ajouter seulement la supervision, le bail unique et la vérification CDP.
- **Chrome unique** : la récolte de cookies partage le bail `browser` et ne
  concurrence jamais une activation navigateur ; en cas de bail occupé elle
  échoue proprement sans ouvrir d'onglet.
