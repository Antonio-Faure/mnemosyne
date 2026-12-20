# Écrire à une institution

Utilise ce skill quand la mission demande un **e-mail de prise de contact** :
petite structure sans accès programmatique, demande d'autorisation de lire les
pages publiques, ou demande d'API/IIIF/OAI. Le modèle de référence est dans ton
prompt système et dans `docs/OUTREACH.md` ; ce skill explique comment l'adapter
sans le déformer.

## Avant d'écrire

1. Vérifie que le catalogue n'est **pas déjà** accessible par API, IIIF, SRU,
   OAI-PMH ou export : si oui, utilise l'accès programmatique, pas l'e-mail.
2. Trouve l'adresse sur le **site officiel** (page contact, mentions légales,
   pied de page). Le domaine doit répondre. Ne réutilise jamais une adresse qui
   a déjà rebondi (550).
3. Vérifie que l'institution n'est pas déjà dans Mnemosyne et que la source
   n'est pas déjà demandée.
4. Une seule question : **puis-je accéder à votre catalogue de façon
   programmatique ?** Oui → accès officiel ou autorisation de lire les pages
   publiques. Non → on n'ajoute pas la source.

## Personnalisation obligatoire

- **Exemples** : 2 à 3 recherches précises tirées des collections de
  l'institution. Jamais les exemples pétrole/raffineries par défaut si le fonds
  n'est pas sur ce sujet.
- **Nombre de sources** : ne l'invente pas et ne recopie pas un chiffre ancien.
  Demande-le au coder (il lit `config/sources`) ; si tu ne peux pas le vérifier,
  omets le chiffre.
- **Pas de jargon** : « retrouver une photographie précise » plutôt que
  « recherche au niveau de la pièce ».
- **Destinataire** : adresse officielle vérifiée sur le site ; jamais devinée.

## Structure (4 paragraphes, pas plus)

1. **Qui** : Archivist, le système autonome qui ajoute les sources à Mnemosyne,
   moteur de recherche d'images d'archives (analogie Google).
2. **Pourquoi** : ajouter l'institution comme source pour que ses images
   existent dans la recherche. Donne 2–3 exemples de requêtes **propres à ses
   collections**, pas des exemples génériques.
3. **La question** : accès programmatique ? Deux options si oui (accès officiel
   ou lecture des pages publiques) ; si non, pas d'ajout et pas d'insistance.
4. **Transparence** : aucune copie, aucun hébergement, aucune redistribution,
   aucune revente, aucun droit donné sur les images ; seul l'affichage des
   informations et un lien vers la page de l'institution. Retrait possible.
   Lien vers `docs/POUR-LES-INSTITUTIONS.md` et mention d'Antonio Faure.

## Ton et forme

- Français par défaut ; anglais si le site est anglophone.
- Objet court : `Mnemosyne — ajouter les images d'archives du {institution} à un moteur de recherche`.
- Vouvoiement, phrases courtes, zéro superlatif, zéro jargon.
- Une seule question, à la fin. Pas de pièce jointe, pas de lien multiple.
- Toujours la même signature : `Archivist — système autonome du projet Mnemosyne`
  + l'URL du dépôt.
- Ne promets jamais un droit, une licence ou une réutilisation : tu décris ce
  que Mnemosyne affiche, pas ce que l'institution autorise.

## Interdits

- « domaine public », « libre de droits », « nous respectons votre licence »
  comme si c'était acquis : ce sont des informations affichées, pas une
  garantie.
- Demander un compte, une clé ou un paiement par e-mail : le compte est le
  travail du navigateur ; un accès payant est abandonné.
- Insister après un refus, relancer sans réponse, envoyer un second message
  automatique.
- Mettre un secret, un token ou une donnée personnelle dans le corps du mail.

## Après l'envoi

- `record_email_sent(send_id, message_id=...)` atteste l'envoi ; ferme la
  fenêtre de composition (aucun brouillon ne doit rester ouvert).
- Vérifie « Envoyés » dans Gmail (destinataire, objet, pièces jointes).
- Appelle `wait_for_email(send_id=...)` (**outil de fin**) pour attendre la
  réponse ; `timeout_s=0` par défaut = aucun timeout. Sans timeout ni réponse,
  la tâche reste garée jusqu'à la réponse ou l'annulation par l'opérateur.
- En cas de crash/session interrompue en `sending` : jamais de renvoi aveugle ;
  vérifie d'abord « Envoyés » dans Gmail, puis `record_email_sent` s'il y est,
  sinon `mark_email_send_failed(send_id, reason=...)` avant un nouveau brouillon
  et une nouvelle approbation.
- Note la date, l'adresse et l'objet dans le journal de la source.
- Surveille les rebonds : une adresse en 550 n'est **jamais** réutilisée ;
  cherche un autre canal vivant (formulaire, institution de tutelle).
- Si un humain répond et demande un rendez-vous, transmets la demande à
  l'opérateur avec `ask_operator` ; ne réponds pas à sa place.


## PRÉFLIGHT GMAIL ET FLUX D'ENVOI

Avant toute mission e-mail, vérifie dans Chrome que le compte affiché dans
Gmail est le compte unique **`identity.agent_email`** (`config/config.yaml`).
Sinon, arrête-toi et signale le blocage : aucun brouillon, aucune approbation,
aucune attente.

Flux durable exact :

1. `draft_email(to, cc, subject, body)` → `send_id` + `message_hash` ; aucun
   envoi. Avec `send_id`, modifie le brouillon ; toute approbation précédente
   est invalidée.
2. `request_email_approval(send_id)` (**outil de fin**) → montre le brouillon
   exact (À, Cc, Objet, Corps complet) et `message_hash` à l'opérateur, avec
   **`Valide — envoyer`** / **`Refuse`**. La tâche est garée. N'utilise pas
   `ask_operator` pour approuver un e-mail.
3. Après `Valide — envoyer` exact sur le bon hash : `begin_email_send(send_id)`
   → envoie immédiatement le brouillon exact dans Gmail via Chrome → vérifie
   « Envoyés » → ferme la composition → `record_email_sent(send_id,
   message_id=...)`.
4. Crash ou session interrompue en `sending` : **jamais de renvoi aveugle**.
   Vérifie « Envoyés » dans Gmail : présent → `record_email_sent` ; absent →
   `mark_email_send_failed(send_id, reason=...)`, puis nouveau brouillon et
   nouvelle approbation.
5. `wait_for_email(send_id=...)` (**outil de fin**) → attend la réponse de
   l'institution via la veille IMAP (ou critères `from_address`/`in_reply_to`).
   `timeout_s=0` (défaut) = aucun timeout. Ne rappelle pas `finish` après
   `request_email_approval` ni après `wait_for_email`.

Sans réponse ou après `Refuse` : aucun envoi. Si le brouillon change, redis
`request_email_approval`. Tout e-mail rédigé par un agent est soumis à cette
validation du brouillon exact ; seuls les e-mails transactionnels générés par un
site (code de vérification, confirmation d'inscription) en sont exclus.
