# Nomenclature

> **Statut : figée le 18 novembre 2026.** Ce document est la référence pour le
> produit, les docs, les prompts et l'UI. Le code garde ses identifiants
> anglais ; la correspondance est en fin de document.

**Règle d'or** : un concept = un terme. Si un terme manque, on l'ajoute ici ;
on n'invente pas de synonyme. Les termes « à éviter » ne doivent pas apparaître
dans la copie produit, les docs actifs, les prompts ou l'UI. Les documents
historiques peuvent les citer avec une mention « historique ».

## 1. Acteurs

| Terme | Définition | À éviter |
|---|---|---|
| **Mnemosyne** | le moteur de recherche (le produit) | mnemosyne (sauf code/CLI), moteur d'archives |
| **Archivist** | le système autonome complet, composé du Résolveur et de l'Atelier | archiviste, tri-agent, bi-agent, « le système » |
| **Le Résolveur** | l'équipe phrase → image | résolveur seul, resolver (sauf code), système résolveur |
| **L'Atelier** | l'équipe qui ajoute et maintient les sources | système navigateur/codeur, coder+browser |
| **L'agent codeur** | l'agent qui écrit les connecteurs et le code | codeur seul, coder (sauf code) |
| **L'agent navigateur** | l'agent qui agit sur le web (comptes, accès, e-mails) | navigateur seul, browser (sauf code) |
| **L'agent résolveur** | l'agent qui cherche l'image d'une phrase | résolveur seul, resolver (sauf code) |
| **L'opérateur** | l'humain qui répond aux questions et valide les choix | humain, HITL, user |
| **Le gestionnaire du projet** | Antonio Faure, responsable public du projet | fondateur, owner, admin |
| **L'institution** | le musée, la bibliothèque ou l'archive qui conserve les images | fournisseur, provider, partenaire |
| **Un fournisseur LLM** | le service qui fournit le modèle (OpenCode Go, etc.) | ne pas confondre avec une source d'images |

**Hiérarchie** : **Archivist** est le système. **Le Résolveur** et **L'Atelier**
sont ses deux équipes. Les **agents** sont « l'agent codeur », « l'agent
navigateur » et « l'agent résolveur ». On ne dit pas « le système résolveur » ni
« le système navigateur/codeur ».

## 2. Unités de travail

| Terme | Définition | À éviter |
|---|---|---|
| **Une tâche** | une unité de travail dans la file, avec un objectif, un agent de départ et un statut ; une carte kanban | job, mission (sauf mission de source), item |
| **Une résolution** | une tâche du Résolveur : une phrase à illustrer | tâche resolver, phrase (comme tâche) |
| **Une demande de source** | une source manquante demandée par une résolution | resolver request (sauf code), requête de source |
| **Une mission de source** | la tâche de l'Atelier qui ajoute une source demandée | tâche coder/browser, onboarding, connect |
| **Une session** | le contexte persistant d'un agent pour une tâche | run, conversation |
| **Une activation** | une exécution de la boucle d'un agent sur une tâche | run, tour |
| **Un tour** | un appel au modèle + ses outils dans une activation | step, iteration |
| **Un job système** | une unité planifiée mécanique (verify, discover, warmup, journal, watchdog) | tâche (pour un job), job seul |
| **Une exécution** | l'occurrence d'un job système ou d'une activation | run |
| **La file** | la liste des tâches en attente | queue (sauf code) |
| **La boîte aux lettres** | la boîte de messages d'une tâche entre agents | mailbox (sauf code) |
| **Un brouillon d'e-mail** | le message sortant structuré d'une tâche (À, Cc, objet, corps) et son empreinte exacte, avant envoi | draft (sauf code), modèle |
| **Une approbation d'e-mail** | la validation par l'opérateur du brouillon exact (`Valide — envoyer` / `Refuse`), liée à son empreinte | validation libre, question e-mail |
| **Un envoi e-mail** | le cycle durable d'un brouillon (`draft`, `pending_approval`, `approved`, `sending`, `sent`, `bounced`, `failed`, `rejected`, `cancelled`) | envoi simple, mail |
| **Une attente d'e-mail** | une tâche garée jusqu'à la réception d'un message correspondant par la veille IMAP | polling mail, boucle webmail |
| **Le backlog** | les tâches accumulées à traiter avant la refonte ; ne pas confondre avec la file active | arriéré (comme terme principal) |

## 3. Sources et objets

| Terme | Définition | À éviter |
|---|---|---|
| **Une source** | le catalogue en ligne d'une institution, tel que connecté à Mnemosyne | fournisseur, provider (sauf code), site |
| **Un catalogue** | le catalogue de l'institution (l'original) | source (pour le catalogue interne) |
| **Le registre des sources** | la liste interne des sources connues (`catalog`) | catalogue seul, catalogue Mnemosyne |
| **Une collection** | un ensemble d'images dans une institution | fonds (sauf archives) |
| **Un fonds** | un ensemble d'archives par provenance | collection (sauf cas) |
| **Un connecteur** | le code qui interroge une source (`connector`) | adaptateur, plugin |
| **Un descripteur** | le fichier YAML qui décrit une source | config, fiche source |
| **Un protocole** | le mode d'accès technique (IIIF, OAI-PMH, REST, SRU…) | API (pour le protocole) |
| **Une API** | une interface programmatique d'une institution | accès seul |
| **Un accès programmatique** | la possibilité de lire automatiquement un catalogue | accès automatique, scraping (dans les mails) |
| **Une lecture automatique des pages publiques** | parcourir les pages publiques avec un programme, avec autorisation | scraping, moissonnage, collecte |
| **Une vignette** | l'image réduite affichée dans un résultat | thumbnail, preview |
| **L'affichage direct** | l'image chargée depuis le site de l'institution, sans copie | hotlink, hotlinking |
| **Les informations** | titre, auteur, date, lieu et droits affichés dans un résultat | métadonnées (sauf technique) |
| **Les droits** | les conditions d'utilisation connues | licence (sauf licence explicite) |
| **La mention de l'institution** | le nom ou le crédit affiché à côté d'un résultat | crédit (sauf légal) |

## 4. Le Résolveur

| Terme | Définition | À éviter |
|---|---|---|
| **Une phrase** | l'unité de texte à illustrer | sentence (sauf code) |
| **Un segment** | une phrase avec ses timestamps dans une vidéo | segment (code) |
| **Un corpus** | l'ensemble des phrases importées | dataset |
| **Un fait** | ce que la phrase affirme (date, lieu, personne, événement) | claim (sauf code) |
| **Un candidat** | une image proposée pour une phrase | match (avant validation) |
| **Un résultat** | une carte de recherche : image + informations + lien | asset, record, item |
| **Une fiche** | la page de l'institution pour une image | notice (sauf archives), page |
| **Une issue** | le type de fin d'une tâche | résultat, outcome |
| **Validé** | `match` : image validée | match (sauf code) |
| **Partiel** | `partial` : image d'illustration partielle | partial (sauf code) |
| **Abstention** | `no_match` : aucune image défendable | no_match (sauf code), échec |
| **Ambigu** | `ambiguous` : jugement impossible en l'état | ambiguous (sauf code) |
| **Le jeu de référence** | le corpus avec issues attendues (`resolver_golden`) | golden (sauf code) |
| **Un trou de couverture** | une source manquante révélée par une abstention | gap |
| **Un mot-clé** | terme concret (entité, événement, lieu) dont la présence est jugée dans la description d'un candidat | keyword (sauf code) |
| **La présence lexicale** | mot-clé présent exactement dans le titre ou la description (accents/casse normalisés) ; réglé en code, sans appel au juge | match exact, keyword match |
| **Le juge de présence** | modèle de décision qui note la présence des mots-clés dans les descriptions, sans voir les images | decision model, classifieur |
| **Le triage des pistes** | filtrage des résultats web par une question fermée du modèle de décision, une par piste ; une négative franche est écartée, une incertaine est conservée et marquée | ranking, scoring |
| **Un incertain** | mot-clé ou date dont la probabilité reste entre 30 % et 70 % après rejugement ; compté absent | ambiguous (sauf code) |
| **Un doublon perceptuel** | image visuellement identique à une image déjà utilisée, même via une autre URL ou un autre agrégateur | doublon sémantique |

## 5. États, issues et kanbans

### Statut et état

- **Un statut** : l'état de vie d'une tâche (`pending`, `running`, `review`,
  `done`, `failed`, `cancelled`).
- **Un état** : l'état d'une source (`discovered`, `connected`, `degraded`).
- On ne dit pas « statut » pour une source ni « état » pour une tâche.

### Colonnes

Les deux kanbans ont les mêmes colonnes :

**En file** · **En cours** · **En attente** · **Terminé** · **Échec**

- **En file** : tâche créée, pas encore activée (`pending`).
- **En cours** : une activation tourne (`running`).
- **En attente** : la tâche est garée sur une dépendance.
- **Terminé** : la tâche a une issue terminale (`done`).
- **Échec** : la tâche a échoué (`failed`) ou a été annulée (`cancelled`).

Le statut historique `review` se place dans **Terminé** ; ce n'est pas une
issue affichée sur une carte. Une mission de source sans `finish_source` est
marquée en échec par le superviseur.

### Types d'attente

| Kanban | Type | Couleur | Sens |
|---|---|---|---|
| Les deux | **Opérateur** | ambre | une question ou une approbation d'e-mail attend une réponse humaine |
| Résolveur | **Sources** | rose | attend une ou plusieurs missions de source |
| Les deux | **Reprise** | violet | un message attend dans la boîte aux lettres |
| Atelier | **E-mail** | bleu | attend une réponse d'institution (navigateur) |

### Issues terminales

| Kanban | Type | Couleur | Sens |
|---|---|---|---|
| Résolveur | **Validé** | vert | image validée (`match`) |
| Résolveur | **Partiel** | turquoise | image d'illustration partielle (`partial`) |
| Résolveur | **Abstention** | gris | aucune image défendable (`no_match`) |
| Résolveur | **Ambigu** | orange | jugement impossible en l'état (`ambiguous`) |
| Atelier | **Source ajoutée** | vert | connecteur fusionné et actif (`added`) |
| Atelier | **Déjà couverte** | turquoise | la source existait déjà (`covered`) |
| Atelier | **Refusée** | gris | l'institution a refusé ; source abandonnée (`refused`) |
| Atelier | **Sans accès** | rose | aucune image ni point d'entrée exploitable (`no_access`) |
| Atelier | **Abandonnée** | orange | impasse technique documentée (`abandoned`) |

### Échecs

| Kanban | Type | Couleur | Sens |
|---|---|---|---|
| Résolveur | **Technique** | rouge | LLM, API, crash, timeout (`technique`) |
| Résolveur | **Budget** | rouge foncé | quota ou coût (`budget`) |
| Résolveur | **Annulé** | gris | arrêté par l'opérateur (`cancelled`) |
| Atelier | **Échec** | rouge | échec enregistré (`failed`) |
| Atelier | **Annulé** | gris | arrêté par l'opérateur (`cancelled`) |

### Kanban du Résolveur

Alimenté par l'importation des nouvelles résolutions. Une résolution peut
demander plusieurs sources ; elle reste en **En attente — Sources** tant que
toutes ses demandes ne sont pas terminales.

### Kanban de l'Atelier

Alimenté par les demandes de source du Résolveur. Une mission de source peut
servir plusieurs résolutions ; la carte affiche « demandée par N résolutions ».
Une mission peut passer par une phase navigateur puis une phase codeur
(connecteur) ; la carte montre l'agent courant.

### Résumé de colonne

Chaque colonne affiche un résumé en tête :

> 12 terminés · 4 validés · 3 partiels · 2 abstentions · 3 ambigus

Les types sont des **badges et des filtres**, pas des colonnes.

## 6. UI

| Terme | Définition | À éviter |
|---|---|---|
| **L'Observatoire** | l'UI de suivi des sessions et du système | preview, dashboard, UI |
| **L'Explorateur** | la page publique de recherche | search page, frontend |
| **Un kanban** | un tableau de tâches en colonnes | board |
| **Le kanban du Résolveur** | le tableau des résolutions | board resolver |
| **Le kanban de l'Atelier** | le tableau des missions de source | board sources |
| **Une carte** | une tâche dans un kanban | item, ticket |
| **Une colonne** | un statut du kanban | lane, swimlane |
| **Un badge** | un type d'attente ou d'issue sur une carte | tag, label |
| **Un filtre** | un contrôle de sélection (agent, type) | facette |
| **Le graphe des sessions** | la vue Canvas de l'Observatoire | canvas, graph |
| **La chronologie** | la timeline d'une session | timeline, replay |
| **La relecture** | le replay d'une session | replay |

## 7. Termes bannis ou réservés

| Terme | Statut |
|---|---|
| **harvest**, **moissonnage**, **collecte**, **stockage d'assets** | bannis : fonctionnalité supprimée |
| **bi-agent** | banni : remplacé par Archivist / deux équipes |
| **tri-agent** | banni : remplacé par Archivist / deux équipes |
| **archiviste** | banni : ce n'est pas Archivist |
| **système résolveur**, **système navigateur/codeur** | bannis : Le Résolveur / L'Atelier |
| **fournisseur** | banni pour une source d'images : utiliser **source**. Autorisé pour un **fournisseur LLM**. |
| **asset**, **record**, **item** | code uniquement : produit = **résultat** |
| **provider** | code / docs techniques anglaises uniquement : docs FR = **source** |
| **metadata**, **métadonnées** | technique uniquement : produit = **informations** |
| **notice** | archives/technique uniquement : produit = **fiche** |
| **credit**, **crédit** | légal uniquement : produit = **mention** |
| **hotlink**, **hotlinking** | technique uniquement : produit = **affichage direct** |
| **scraping** | technique uniquement : institutions = **lecture automatique des pages publiques** |
| **onboarding** | code/technique : produit = **intégration d'une source** |
| **connect** | code/technique : produit = **intégration** |
| **warmup** | code/technique : docs = **rodage** |
| **run** | code/technique : docs = **exécution** |
| **status**, **state** | code : docs = **statut** / **état** |
| **outcome** | code : docs = **issue** |
| **golden** | code : docs = **jeu de référence** |
| **claim** | code : docs = **fait** |
| **preview**, **dashboard** | bannis : **Observatoire** |

## 8. Correspondance code ↔ produit

| Code | Produit |
|---|---|
| `mnemosyne` | Mnemosyne |
| `resolver` | agent résolveur / Le Résolveur (équipe) |
| `coder` | agent codeur |
| `browser` | agent navigateur |
| `task` | tâche |
| `job` | job système |
| `session` | session |
| `activation` | activation |
| `turn` | tour |
| `resolver_request` | demande de source |
| `agent_task_id` | mission de source (tâche liée) |
| `Asset` | résultat |
| `SourceDescriptor` / `source` | source |
| `provider` | source (docs FR) |
| `catalog` | registre des sources |
| `connector` | connecteur |
| `descriptor` | descripteur |
| `protocol` | protocole |
| `match` | validé |
| `partial` | partiel |
| `no_match` | abstention |
| `ambiguous` | ambigu |
| `resolver_golden` | jeu de référence |
| `claim` | fait |
| `judge` / `judgement` | juge de présence / jugement |
| `triage` | triage des pistes |
| `keyword` | mot-clé |
| `uncertain` | incertain |
| `status` | statut |
| `state` | état |
| `outcome` | issue |
| `operator` | opérateur |
| `ask` | question |
| `email_send` | envoi e-mail |
| `email_approval` | approbation d'e-mail |
| `email_wait` | attente d'e-mail |
| `onboarding` | intégration d'une source |
| `connect` | intégration |
| `warmup` | rodage |
| `harvest` | banni (supprimé) |

## 9. Chasse au vocabulaire — état

Corrigé le 18 novembre 2026 :

- [x] `docs/SOURCES.md` : « fournisseurs » → « sources » ; « notice » → « fiche ».
- [x] `docs/ARCHITECTURE.md` : providers → sources, catalog → source registry,
  Asset → result, state machine → source state.
- [x] `docs/OBSERVATORY.md` : queue → file, run → exécution, sidebar → panneau
  des sessions, timeline → chronologie, replay → relecture.
- [x] `docs/ONBOARDING.md` → `docs/INTEGRATION-SOURCES.md` : onboarding →
  intégration, connexion → intégration, catalogue interne → registre des sources.
- [x] `docs/RESOLVER-ADVERSARIAL.md` : match → validé, onboarder → intégrer,
  tâches coder/browser → missions de source, tâches resolver → résolutions.
- [x] `docs/VISION-TRIAGENT.md` → `docs/VISION-ARCHIVIST.md` : tri-agent →
  Archivist / deux équipes.
- [x] `docs/CLEANUP-TRIAGENT.md` → `docs/CLEANUP-AGENTS.md` : document historique.
- [x] `agents/coder.md`, `agents/resolver.md` : fournisseur → source, asset →
  résultat, claim → fait.
- [x] UI : Mnemosyne / Observatoire, Jobs, chronologie, relecture, boîte aux
  lettres, job système, « Voir la fiche ».

Reste assumé :

- `config/sources/*.yaml` : « notice » est un terme technique/archivistique
  acceptable ; « provider » a été corrigé.
- `docs/FIXES-LOT*`, `docs/CLEANUP-AGENTS.md`, `docs/P2-AGENTS.md` : documents
  historiques, le vocabulaire d'époque est conservé avec une note.
- Identifiants de code (`Asset`, `provider`, `status`, `state`, `Sidebar`,
  `ReplayBar`, `TimelineState`, `onboarding`…) : conservés en anglais ; voir la
  correspondance section 8.
