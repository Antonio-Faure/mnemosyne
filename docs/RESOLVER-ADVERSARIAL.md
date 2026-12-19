# Résolveur adversarial phrase → image d'archive

## Vision

La recherche répond à « trouve-moi des images sur X ». Le résolveur répond à
« **cette phrase historique précise** est-elle illustrable par une image
d'archive, et laquelle ? ».

Il prend en entrée :

- des **transcripts de vidéos d'histoire** (YouTube), découpés en phrases ;
- un **corpus de textes historiques** (livres, presse, archives) destiné à
  fournir le vocabulaire, les entités et les preuves.

Il produit :

1. pour chaque phrase, un **validé** (`match` : image + preuves + confiance) ou une
   **abstention** ;
2. pour chaque abstention, un **trou de couverture** : pays, période, type
   d'image, sources candidates à intégrer.

Le résolveur ne remplace pas les connecteurs d'images : il les utilise et les
met à l'épreuve.

## Deux boucles permanentes

```text
job:agency    → missions de source (codeur + navigateur)
job:resolver  → résolutions (une session par phrase)
```

Les deux jobs tournent en parallèle avec des leases séparés :

- `agency` ne sélectionne que les tâches `start_agent ∈ {coder, browser}` ;
- `resolver` ne sélectionne que les tâches `start_agent = resolver`.

`Database.next_task(agents=...)` filtre la famille ; le reste du cycle
(mailbox, cache de session, activation, events) est partagé. Le heartbeat a
`max_workers > 1`, donc les deux boucles avancent en même temps.

Une résolution est créée **par phrase** (ou par petit lot) à partir du
corpus / golden dataset. Elle porte `sentence_id`, la phrase, le claim et
les critères. Elle peut :

1. interroger la **meta API de Mnemosyne** (`Engine.search`, le registre des sources) ;
2. demander une revue humaine ;
3. demander l'ajout d'une ou plusieurs sources à l'Atelier ;
4. se parquer en attendant ces sources, puis être réveillée.

### La boucle s'alimente elle-même

`resolver.auto_feed: true` : quand une activation ne trouve aucune tâche
resolver à faire, le job enfile la **phrase suivante du corpus** (première
`resolver_corpus` qui n'a jamais eu de tâche). Aucun humain n'est nécessaire
pour maintenir le flux ; l'opérateur n'intervient que sur les verdicts.

### Deux garde-fous de validation

- **Pas d'auto-validation** : `record_illustration` ne pose que l'illustration
  provisoire ; `record_result(match|partial)` exige une review opérateur
  `valide` **sur le même `asset_id`/URL**, et aucune question `pending`.
  L'abstention (`no_match`/`ambiguous`) reste possible sans personne.
- **Une image par phrase, une phrase par image** : `record_illustration`
  vérifie l'URL/asset et un **dHash perceptuel** contre les images déjà
  enregistrées (seuil `resolver.duplicate_hash_distance`, 6 par défaut) : la
  même photo recadrée via Europeana/Commons est refusée comme doublon.
- **Titre ≠ sujet** : les grands fonds titrent une *série* (« The German
  Invasion of Belgium ») dont l'image montre parfois autre chose (des troupes
  belges à Ostend). La description tranche ; un titre trompeur est un négatif
  dur dans le golden dataset.
- **Trou de couverture ≠ fallback** : quand le diagnostic conclut qu'aucun
  document du sujet/période/type n'existe au catalogue, le résolveur doit
  passer par `source_search` → `probe_source` → `request_source` →
  `wait_for_sources`. Un portrait, une usine générique, un logo ou une image
  postérieure ne peut pas être enregistré comme `partial` pour « fermer » la
  phrase : c'est une abstention ou une demande de source, pas un repli.

### Réveil par une source

Quand une mission de source se termine par `finish_source`, elle écrit son
issue structurée dans `tasks.outcome` et fait passer chaque demande liée de
`open` à `pr_open` (pour `added` avec `pr_url`) ou à son état terminal
(`covered`, `refused`, `no_access`, `abandoned`). Un réveil (`tasks.ready_at`)
est armé dès qu'une résolution n'a plus aucune demande `open`/`pr_open`. Le job
resolver en réveille **une par tick**, plus ancienne d'abord, et poste le
message `[SOURCES READY]` avec l'état structuré et la preuve de chaque demande.
Le résolveur reprend alors la phrase avec la meta API à jour et des budgets
remis à zéro.

Une PR ouverte (`pr_open`) n'est **pas** un échec : `Catalog.sync()` la fait
passer à `added` quand la source est réellement disponible dans le catalogue
(activée, non flaggée). Le job `source_requests` interroge l'API GitHub pour
détecter une PR fermée ou un merge sans descripteur/connecteur (→ `failed`),
sans jamais faire de merge ni de `git pull` automatique. L'opérateur peut
annuler une demande active avec la commande CLI dédiée (→ `cancelled`).

## Agent resolver

Comme le coder/browser, c'est un agent Stirrup avec un runner et des outils
propres :

| Outil | Rôle |
|---|---|
| `catalog_inventory()` | liste toutes les sources avec leur **identité canonique** (id, alias déclarés, `profile_of`), état global, flag temporaire, santé, périmètre, tags, types de documents et contexte ; plus les demandes de source avec `status`, `pr_url`, `pr_state` et `evidence` |
| `catalog_toggle(source_ids)` | bascule l'état des sources **pour cette session** (active ↔ inactive), plusieurs d'un coup ; le périmètre démarre **vide**, une source désactivée globalement ne peut pas être activée |
| `source_search(query, limit)` | cherche sur le web une **source** (archive, musée, API/IIIF) qui couvre un trou de couverture ; **jamais une image**, **4 recherches max**. TinySearch (repli Bing) → déduplication par domaine → classement par type d'institution → **triage par le modèle de décision** (seules les négatives franches sont écartées ; incertain = conservé/marqué, minimum 3 pistes). À vérifier avec `probe_source` |
| `probe_source(url)` | inspecte un endpoint candidat (HTTP, content-type, clés JSON, signal IIIF, formulaire de recherche) avec la session Chrome sur 403 ; **6 max**, ne télécharge jamais une image |
| `web_research(query, limit)` | cherche le **contexte historique** (personne, date, lieu, technologie, histoire de l'usine) en texte ; **jamais une image ni une source**, **4 recherches max**. TinySearch/TinyFetch (repli Bing/fetch simple) → triage par le modèle de décision ; extraits de pages bornés |
| `catalog_search(query, brief, keywords, date_from, date_to, document_type, limit)` | interroge la meta API **dans le périmètre courant** et rapporte un **état par source** (`ok`, `empty`, `error`, `blocked`, `skipped`, `timeout`) : une source en erreur n'est pas un trou de couverture. La fenêtre de dates est poussée aux connecteurs qui la supportent puis re-filtrée. Sans `keywords` : lignes brutes. Avec `keywords` + `brief` : fait noter **chaque description** par le juge (Perplexity Decider) sur 3-12 mots-clés, puis rend le **top 30** classé `x/X`. Le juge ne voit pas les images, n'élimine personne ; sans clé OpenRouter, retour brut avec avertissement. **6 recherches max par session**. |
| `preview_candidate(asset_id)` | affiche l'image réelle, dimensions/poids, **source, année, licence, droits**, **sans écrire** ; budget `resolver.max_previews` |
| `record_illustration(...)` | enregistre une **illustration provisoire** après inspection (lien, dimensions, unicité **+ doublon perceptuel dHash**) et renvoie l'aperçu ; le verdict final reste à `record_result` |
| `record_result(status, asset_id, evidence)` | enregistre le verdict final : `no_match`/`ambiguous` directement ; `match`/`partial` **seulement après une review opérateur `valide` sur le même asset/URL** |
| `request_source(source_id, source_name, reason, api_url, verification_query, profile_of?, specialisation?)` | enqueue une mission de source et sa demande dans **une transaction**, ou **lie** la résolution à la mission active pour la même identité canonique ; une **URL d'API/docs/portail http(s)** et une **`verification_query`** (requête-témoin) sont obligatoires ; `profile_of` (+ `specialisation=true` + justification) pour un profil distinct |
| `wait_for_sources()` | outil de fin : parque la session resolver jusqu'à ce qu'aucune demande liée ne soit `open`/`pr_open` |
| `ask_operator` | question de validation humaine (Telegram/CLI) ; outil de fin qui **gare la tâche** sans occuper le worker, une seule question affichée par agent ; `image_url` envoie l'aperçu du candidat |
| `video_context(before, after)` | résumé global, plan et fenêtre plus large autour de la phrase |
| `search_transcript(query)` | retrouve un terme, un lieu ou une personne dans la transcription |
| `read_transcript(start_s, end_s)` | lit la transcription entre deux timecodes |

Le compteur de recherches et les `asset_id` déjà vus sont **persistés dans la tâche** : une reprise après attente de source ou redémarrage ne remet ni le budget à zéro ni la provenance à blanc.

Le résolveur n'écrit pas dans le registre des sources : il lit la meta API et produit des
candidats, des verdicts et des demandes de sources.

### Une image par phrase, une phrase par image

`record_illustration` enregistre l'**illustration provisoire** (inspection +
écriture de l'image, pas du verdict). Il exige :

- l'URL exacte de l'image (pas la fiche) ;
- la phrase et le contexte source qu'elle illustre ;
- le contexte de l'image (ce qu'elle montre et pourquoi elle convient) ;
- un statut `match` ou `partial` **visé**, que `record_result` confirmera après
  validation.

Il vérifie que le lien renvoie une image réelle, que ses dimensions et son
poids passent le minimum (`resolver.min_image_side`, `resolver.min_image_bytes`),
et que l'image **n'est pas déjà utilisée par une autre résolution** — toutes
sources confondues. La contrainte est aussi en base (`image_url UNIQUE`,
`asset_id UNIQUE`, `resolver_task_id UNIQUE`) : impossible de réutiliser la
même photo pour toutes les phrases d'une vidéo. Un **dHash perceptuel** est
calculé sur l'aperçu et comparé aux images déjà enregistrées (seuil
`resolver.duplicate_hash_distance`) : un recadrage ou une copie via un autre
agrégateur est signalé comme doublon. En cas de succès, le tool
renvoie l'aperçu de l'image dans le résultat ; l'agent peut d'abord utiliser
`preview_candidate` (read-only) pour comparer les 3 meilleurs candidats, puis
`record_illustration` sur l'élu, puis `record_result(match|partial)` après
validation opérateur. Si l'image ne convient pas, il rappelle
`record_illustration` avec une autre image (la dernière remplace la précédente)
ou enregistre `no_match`.

Le verdict final n'est plus écrit par `record_illustration` : la base ne dit
pas `match` avant la réponse de l'opérateur.

Un **403 transitoire** est réessayé **une fois** (429/5xx : jusqu'à 3, backoff) et un échec n'est
**jamais mis en cache** : le modèle peut réessayer. Si l'URL native est refusée,
le fetcher tente une variante **officielle** de la même image (Gallica
`full/1024,`, Wikimedia `Special:FilePath`) avec un `Referer` de la fiche. Aucun
contournement de blocage, aucun miroir, aucun réhébergement : si l'institution
refuse durablement, on choisit une autre image ou on s'abstient.

### Juge de présence de mots-clés

`catalog_search` en **mode juge** (avec `brief` + `keywords`) comble le vide
entre la recherche brute et l'œil du Résolveur :

- le Résolveur fournit un **brief** (phrase + contexte) et **3 à 12 mots-clés**
  concrets (entités résolues, événements, lieux ; jamais la date ni le type) ;
- le juge reçoit les **descriptions** des candidats, pas les images ;
- les mots-clés **déjà présents exactement** dans le titre/description
  (accents/casse normalisés) sont marqués présents **en code**, sans question
  au modèle ; seuls les absents partent au juge ;
- pour chaque mot-clé envoyé, une question `noul` renvoie `P(présent)` :
  - `P >= 0,70` → présent (`✓`) ;
  - `P < 0,30` → absent (`✗`) ;
  - `30 % <= P < 70 %` → rejugé avec un critère strict ; si encore incertain,
    marqué `incertain` et compté absent ;
- la date est lue dans les métadonnées (`year`/`date_text`), pas envoyée au
  modèle : dans la fenêtre → présente, hors fenêtre → absente, inconnue →
  `incertain` ; poids 2 ; les mots-clés pèsent 1 ;
- le code calcule `x/X`, trie et garde le **top 30**. Le juge n'élimine personne :
  les autres candidats sont seulement sous le cutoff ;
- les résultats sont stockés dans `resolver_judgements` pour la calibration ;
- les appels sont groupés par lots de `resolver.judge_batch_size` (10 par
  défaut ; benchmark live 18 candidats/5 mots-clés : labels identiques à
  batch 1, MAE probabilité ~0,002) ;
- mesure live : **~152 tokens d'entrée par question**, **~489 par image**,
  **~4,5 k max par requête** à batch 10 ; un modèle local à contexte 8 k est
  donc largement suffisant pour ce format ;
  `scripts/bench_judge.py` permet de tester 2/3/5/10.

Le juge ne reçoit jamais l'image : il ne peut pas reconnaître un visage ni juger
un cadrage. Le Résolveur visionne ensuite les 3-5 premiers avec
`preview_candidate`.

### Triage des pistes web (sources et contexte)

TinySearch/Bing renvoient des pages ; le même modèle de décision répond à une
question fermée **par piste**, avant que le Résolveur ne les voie :

- `source_search` : « Est-ce une institution patrimoniale ou un agrégateur
  susceptible de proposer des collections/API d'images sur ce sujet ? » La
  question accepte aussi une page de club/marque/amateur qui **nomme un fonds,
  une photothèque, un conservatoire ou un catalogue** ; un simple article
  historique sans référence à un fonds reste écarté. Si une piste est écartée,
  le Résolveur reformule avec `archives`, `photothèque`, `fonds` ou
  `collection` avant de l'abandonner ;
- `web_research` : « Est-ce une page de contexte historique fiable sur ce
  sujet, plutôt qu'une page commerciale/SEO/hors sujet ? » ;
- une seule question `noul` par piste, groupée par `resolver.triage_batch_size`
  (10) ; `P >= 0,70` = retenue, `P < 0,30` = écartée, `0,30-0,70` = deuxième
  passe stricte ;
- une piste encore `incertaine` est **conservée et marquée `?`** : manquer une
  source réelle coûte plus cher qu'afficher une piste faible ;
- `resolver.triage_min_keep` (3) empêche le triage de vider la liste : les
  meilleures négatives sont promues en « secours » ;
- si le modèle est indisponible, les pistes brutes sont affichées avec un
  avertissement ; le triage ne bloque jamais la recherche ;
- le triage ne crée aucune preuve : `probe_source` reste obligatoire avant
  `request_source`, et une page de contexte n'est jamais une provenance d'image.

TinyFish est une couche de **récupération** (TinySearch/TinyFetch), pas un
modèle : le triage est un appel séparé au Decider. Sans `TINYFISH_API_KEY`,
repli Bing RSS + fetch simple, sans changement de budget. Mesure live du
28/11 : TinySearch renvoie 10 résultats en ~1,7 s ; TinyFetch lit 3 pages en
~12,6 s (une page ANMT bloquée par Anubis, donc TinyFetch ne contourne pas les
anti-bots) ; `source_search` Citroën 1933 garde 4/7 pistes (les sites
d'amateurs sont écartés) ; `web_research` munitionnettes garde 10/10 et affiche
les 4 meilleures. Le Decider reste à ~0,5 s et coût 0 sur ces lots.

### Contexte vidéo

Chaque tâche reçoit une **fiche de contexte** : titre, durée, résumé global,
période, lieux, entités, plan et ~15 segments avant/après la phrase. Le résumé
est généré **une fois par vidéo** et stocké dans `video_contexts` :

```bash
mnemosyne resolve context --video <video_id>   # ou sans --video : toutes
mnemosyne resolve context --force              # régénère
```

Si la fiche ne suffit pas, les trois outils `video_context`,
`search_transcript` et `read_transcript` permettent d'élargir ou de chercher
dans la transcription. La transcription est un **contexte**, jamais une preuve
de provenance pour l'image.

Comme les autres agents, il peut poser une question à l'opérateur (`ask_operator`) :
questionnaire à boutons + réponse libre, attaché à sa session resolver. L'outil
enregistre la question et met la tâche en pause ; la réponse de l'opérateur
réveille la tâche au tick suivant (une seule question affichée à la fois par
agent, sans timeout). Il n'a **pas** `wait_for_email` : l'email est le domaine
du navigateur.


## Demandes de sources et réveil

```text
resolver task (sentence)
  └─ request_source(source_id, verification_query=...)
       ├─ aucune demande active : agent task (coder/browser) + demande `open` (transaction)
       └─ demande active déjà ouverte : lien vers la même mission (agent_task_id)
            └─ finish_source(outcome=..., evidence=..., pr_url?, verification?)
                 ├─ added + PR : demande `pr_open` (pr_url, pr_state=open)
                 ├─ covered/refused/no_access/abandoned : demande terminale
                 └─ sans finish_source : mission et demande `failed` (preuve)
                      └─ si toutes les demandes de la résolution sont terminales :
                           tasks.ready_at posé, budgets réinitialisés
                           job resolver : un [SOURCES READY] par tick, plus ancien d'abord
                           Catalog.sync() : pr_open → added quand la source est disponible
                           job source_requests : PR fermée/merge sans descripteur → failed
```

Table `resolver_requests` (migration additive, états finis) :

```sql
resolver_requests (
  id INTEGER PRIMARY KEY,
  resolver_task_id INTEGER NOT NULL,
  sentence_id TEXT,
  source_id TEXT,
  source_name TEXT,
  agent_task_id INTEGER,
  status TEXT,              -- open|pr_open|added|covered|refused|no_access|abandoned|failed|cancelled
  created_at TEXT,
  completed_at TEXT,
  note TEXT,
  requested_source_id TEXT,
  profile_of TEXT,
  api_url TEXT,
  verification_query TEXT,
  pr_url TEXT,
  pr_state TEXT,            -- open|merged|closed|null
  evidence TEXT,            -- JSON court : summary, evidence, verification, canonical_source_id, pr_url
  closed_by TEXT
)
```

- `request_source` crée la mission de source et la ligne `resolver_requests`
  dans **une seule transaction** (ou lie la résolution à la mission active
  existante) : une mission sert N résolutions, une seule mission active par
  identité canonique. Il exige une **URL d'API/docs/portail http(s)**, jamais
  une URL d'image ni un réseau social, et une **`verification_query`** concrète.
  `probe_source` sert à inspecter l'endpoint avant la demande.
- La mission de source est une tâche `resolver_source` avec un payload
  structuré : `source_id` canonique, `profile_of`, `api_url`, `reason`,
  `verification_query`, `sentence_id`. Elle se termine obligatoirement par
  `finish_source` (`added`, `covered`, `refused`, `no_access`, `abandoned`).
  `added` exige `pr_url` + `verification` ; `covered` exige
  `canonical_source_id` ; aucune PR n'est ouverte pour les autres issues.
- Seuls `open` et `pr_open` sont actifs : `next_task()` parke la résolution
  résolveur pendant l'attente (zéro token, file non bloquée). Une demande
  terminale ne se rouvre jamais ; une source déjà refusée/abandonnée n'est pas
  redemandée et une mission terminale n'est pas un retry.
- La transition `pr_open → added` est événementielle : `Catalog.sync()` appelle
  `apply_catalog_sources` (source activée et non flaggée). Une PR mergée reste
  `pr_open` avec `pr_state=merged` jusqu'à ce que le checkout local soit mis à
  jour et synchronisé ; aucun `git pull` automatique.
- Le job `source_requests` vérifie les PR `pr_open` via l'API GitHub : PR
  fermée sans merge ou merge sans descripteur `config/sources/<id>.yaml` ni
  connecteur enregistré → `failed` avec preuve ; erreur réseau → état inchangé.
- La commande `mnemosyne resolve cancel-request <id> --reason ...` annule une
  demande `open`/`pr_open` (`cancelled`, acteur et preuve enregistrés) et
  réveille la résolution si elle n'a plus de demande active.
- Une question `ask_operator` ouverte est prioritaire pour le stationnement :
  même si un `[SOURCES READY]` arrive entre-temps, la tâche reste garée jusqu'à
  la réponse puis reprend avec les deux messages. Le redémarrage du conteneur
  ne perd ni la question ni le message Telegram. Il n'y a plus de boucle de
  réconciliation périodique ni de drapeau de réveil dans le payload JSON.

## Vérification humaine / anti-triche

Le resolver ne peut pas se contenter d'un score. Pour chaque résultat validé :

1. il présente le résultat, la source, la licence, la date, le lieu, la caption et
   les preuves ;
2. il demande une revue via `ask_operator` :
   - `Valide`
   - `Refuse`
   - `Ambigu`
3. la réponse est stockée dans `resolver_reviews` (décision `valide`,
   `refuse` ou `ambigu`) ; la promotion en `resolver_golden` reste un acte
   éditorial séparé ;
4. un `Refuse` devient un **hard negative** rejoué plus tard.

Contrôles anti-triche automatiques avant la revue :

- l'URL image doit venir de la source/notice (pas d'image générée ou stock) ;
- licence et provenance présentes ;
- date de l'image compatible avec le claim (pas d'anachronisme) ;
- l'agent ne peut pas réutiliser une image d'une autre phrase sans preuve ;
- toute image non issue du registre des sources / meta API est refusée.

## Méta API

Le resolver consomme la même API que le reste de mnemosyne :

- `Engine.search(query, source_ids, limit)` pour les candidats ;
- `/api/search?q=...` si l'API HTTP est utilisée ;
- les résultats normalisés (`Asset`) avec `source_id`, `page_url`, `image_url`,
  `license`, `rights`, `extra`.

Il ne scrape pas les sites des institutions : il utilise les connecteurs et
les URLs canoniques.


## Non-objectifs

- Ce n'est pas un générateur d'images.
- Ce n'est pas un « common crawl » : on interroge les APIs/passages nécessaires.
- Ce n'est pas un juge automatique sans humain : le golden dataset et la revue
  opérateur restent la référence.

## Pipeline

```mermaid
graph TB
    classDef input fill:#e3f2fd,stroke:#1e88e5,color:#0d47a1
    classDef process fill:#f3e5f5,stroke:#8e24aa,color:#4a148c
    classDef output fill:#e8f5e9,stroke:#43a047,color:#1b5e20

    A1(["transcript YouTube"]) --> B1["segmentation phrases"]
    A2(["textes historiques"]) --> B2["chunks + citations"]
    B1 --> C1["extraction claim<br/>quand / où / qui / quoi"]
    B2 --> C1
    C1 --> D1["génération de requêtes<br/>multilingues + synonymes d'époque"]
    D1 --> E1["récupération candidats<br/>catalogue + textes"]
    E1 --> F1["panneau adversarial"]
    F1 --> G1{"match défendable ?"}
    G1 -->|oui| H1(["Asset + preuves + confiance"])
    G1 -->|non| H2(["abstention"])
    H2 --> I1["trou de couverture<br/>sources candidates"]
    I1 --> J1(["spec pour la boucle agency"])
```

## Modèle de données (SQLite, même DB que le registre des sources)

```sql
texts (
  id TEXT PRIMARY KEY,
  source TEXT, title TEXT, author TEXT, date TEXT, language TEXT,
  license TEXT, url TEXT, content TEXT, retrieved_at TEXT
)

text_chunks (
  id INTEGER PRIMARY KEY,
  text_id TEXT, ordinal INTEGER, content TEXT,
  start_char INTEGER, end_char INTEGER
)

segments (
  id TEXT PRIMARY KEY,             -- yt_<video>_<index>
  video_id TEXT, video_title TEXT, channel TEXT, video_url TEXT,
  start_s REAL, end_s REAL, text TEXT
)

video_contexts (
  video_id TEXT PRIMARY KEY,
  title TEXT, duration_s REAL,
  summary TEXT, outline_json TEXT, meta_json TEXT,
  model TEXT, created_at TEXT, updated_at TEXT
)

claims (
  segment_id TEXT PRIMARY KEY,
  when_text TEXT, where_text TEXT, who_json TEXT,
  what_text TEXT, event_type TEXT, visual_intent TEXT,
  must_include_json TEXT, must_exclude_json TEXT,
  queries_json TEXT, model TEXT, created_at TEXT
)

candidates (
  id INTEGER PRIMARY KEY,
  segment_id TEXT, asset_id TEXT, query TEXT,
  rank INTEGER, score REAL, evidence_json TEXT, created_at TEXT
)

verdicts (
  id INTEGER PRIMARY KEY,
  candidate_id INTEGER, lens TEXT,          -- support|refute|anachronism|provenance|visual
  verdict TEXT,                             -- support|reject|neutral
  confidence REAL, reasons_json TEXT, model TEXT, created_at TEXT
)

matches (
  segment_id TEXT PRIMARY KEY,
  asset_id TEXT, status TEXT,               -- match|partial|no_match|ambiguous
  confidence REAL, chosen_by TEXT, reasons_json TEXT, created_at TEXT
)

golden_labels (
  segment_id TEXT PRIMARY KEY,
  status TEXT, images_json TEXT, hard_negatives_json TEXT,
  notes TEXT, annotator TEXT, updated_at TEXT
)

resolver_requests (
  id INTEGER PRIMARY KEY,
  resolver_task_id INTEGER NOT NULL,
  sentence_id TEXT, source_id TEXT, source_name TEXT,
  agent_task_id INTEGER, status TEXT, created_at TEXT,
  completed_at TEXT, note TEXT
)

resolver_reviews (
  id INTEGER PRIMARY KEY,
  resolver_task_id INTEGER NOT NULL,
  ask_id TEXT,
  decision TEXT,            -- valide|refuse|ambigu
  asset_id TEXT,
  image_url TEXT,
  notes TEXT,
  reviewed_at TEXT
)

resolver_judgements (
  id INTEGER PRIMARY KEY,
  resolver_task_id INTEGER NOT NULL,
  asset_id TEXT NOT NULL,
  model TEXT,
  total REAL, max_total REAL,
  keywords TEXT,            -- JSON [{text, probability, label, rejudged}]
  date_label TEXT,          -- present|absent|incertain|none
  date_probability REAL,
  uncertain INTEGER,
  created_at TEXT
)
```

Les `candidates` pointent vers `assets` ; aucune image n'est dupliquée.

## Golden dataset

Un JSONL, une ligne par phrase. Schéma JSON :
[`schemas/golden_sentence.schema.json`](../schemas/golden_sentence.schema.json).

```json
{
  "id": "yt_<video_id>_<sentence_index>",
  "video": {
    "id": "<youtube id>",
    "title": "...",
    "channel": "...",
    "url": "https://www.youtube.com/watch?v=...",
    "published_at": "2026-01-01"
  },
  "segment": {
    "start_s": 123.4,
    "end_s": 130.2,
    "text": "In 1914, the German army crossed into neutral Belgium."
  },
  "claim": {
    "when": "1914",
    "where": "Belgium",
    "who": ["German army"],
    "event": "invasion of Belgium"
  },
  "gold": {
    "status": "match",
    "images": [
      {
        "url": "https://...",
        "source_id": "gallica",
        "source_asset_id": "...",
        "why": "photo de l'entrée des troupes à Bruxelles, 1914"
      }
    ],
    "hard_negatives": [
      {
        "url": "https://...",
        "why_wrong": "même guerre, mais 1918 / autre ville"
      }
    ]
  },
  "notes": "Une photo de réfugiés belges est aussi acceptable.",
  "annotator": "operator"
}
```

Règles d'annotation :

- `match` (validé) : au moins une image défendable pour la phrase ;
- `partial` : l'image illustre une partie seulement (ex. le bon pays, la
  mauvaise année) ;
- `no_match` (abstention) : aucune image du registre des sources ne convient — **très important** ;
- `ambiguous` : désaccord ou image discutable ;
- toujours fournir des **hard negatives** quand ils existent ;
- plusieurs images acceptables sont autorisées ;
- conserver `video_id` + timestamps pour la traçabilité.

### Import / validation

```bash
# valider sans écrire
mnemosyne resolve import-golden data/golden.jsonl --dry-run

# importer (upsert idempotent par segment_id)
mnemosyne resolve import-golden data/golden.jsonl

# état du dataset importé
mnemosyne resolve stats

# générer la fiche de contexte globale (résumé + plan) — une fois par vidéo
mnemosyne resolve context
mnemosyne resolve context --video <video_id> --force

# mettre une phrase dans la boucle resolver (une session par segment)
mnemosyne resolve enqueue yt_<video_id>_<sentence_index>
```

### Corpus vs golden

Deux jeux distincts, deux usages :

| Table | Contenu | Usage |
|---|---|---|
| `resolver_corpus` | phrases **à traiter** (transcript, JSONL, claim) — aucun label requis | flux de travail du resolver |
| `resolver_golden` | paires **évaluées** `match/partial/no_match/ambiguous` + images acceptables + négatifs durs | benchmark (précision, abstention) |

```bash
# importer un transcript (un segment = une phrase, ids yt_<video_id>_<index>)
mnemosyne resolve ingest data/transcript.json --dry-run
mnemosyne resolve ingest data/transcript.json --prefix nb_

# JSONL minimal ou tableau JSON
mnemosyne resolve ingest data/sentences.jsonl --min-words 5

# enfiler une phrase du corpus (le golden est prioritaire si l'id existe des deux côtés)
mnemosyne resolve enqueue yt_<video_id>_<index>
```

`resolve enqueue` refuse d'ouvrir une deuxième session pour une phrase déjà
`pending`/`running`, et rappelle la vidéo + le claim quand ils sont connus.


## Panneau adversarial

Chaque candidat passe des lentilles indépendantes :

| Lentille | Question | Veto |
|---|---|---|
| `support` | Quelles preuves relient l'image au claim ? | non |
| `refute` | Existe-t-il une contradiction fatale ? | oui |
| `anachronism` | L'image est-elle postérieure à l'événement ? | oui |
| `provenance` | Source, caption, licence, crédibilité | oui si licence/notice incompatible |
| `visual` | Que montre réellement l'image ? | oui si sujet incompatible |

Le `judge` agrège :

```text
score = support - (2 × refute) - penalités
```

- `match` si score ≥ seuil haut et aucun veto ;
- `partial` si score moyen ;
- `no_match` si score < seuil bas ou deux candidats trop proches ;
- sinon `ambiguous` (revue humaine).

Le système doit **préférer l'abstention** à un faux match.

## Boucle adversariale

- Les faux positifs et les near-miss deviennent des **hard negatives** rejoués à
  chaque nouveau modèle/source.
- Les phrases `no_match` sont agrégées par `(pays, période, type)` pour produire
  des **specs de sources** :
  ```json
  {
    "claim": "...",
    "missing": {"country": "BE", "period": "1914", "type": "photo de rue"},
    "candidate_sources": ["Amsab", "KBR", "Bundesarchiv"]
  }
  ```
- Ces specs alimentent la boucle `agency` (browser/coder) qui ajoute les sources.

## Textes historiques

Ils servent à :

- enrichir le vocabulaire et les entités (noms, lieux, unités d'époque) ;
- fournir des **citations** qui soutiennent ou réfutent un candidat ;
- générer des requêtes plus précises que la phrase YouTube.

Sources de départ : Gutenberg/Gutendex, Wikisource, Internet Archive, Gallica,
Europeana, ANNO, NDL, Delpher, Perseus/Fordham. On stocke des **passages** avec
source, date, langue et citation — pas des livres entiers.

## Évaluation

Sur le golden dataset :

- `precision@1`, `recall@k`, taux de faux matchs, taux d'abstention ;
- calibration de la confiance (Brier) ;
- slices par période, pays, type de claim, source ;
- rejeu des hard negatives.

Objectif : **maximiser les phrases correctement illustrées sans inventer**.

## Étapes d'implémentation

1. Agent `resolver` + job `resolver` séparé (lease dédié) et `next_task(agents=...)`.
2. Outils meta API (`catalog_search`, `asset_details`) + création d'une session
   resolver par phrase.
3. `request_source` + `resolver_requests` + réveil à la fermeture des tâches
   agents (dépendances).
4. Revue humaine via `ask_operator` + `resolver_reviews` (et hard negatives).
5. Panneau adversarial + juge + abstention.
6. Ingestion des textes historiques + chunks/BM25.
7. CLI `mnemosyne resolve ...` + rapport d'évaluation.
8. Vue observatory : deux boucles, session resolver, demandes de sources.

## Questions ouvertes

- Format exact des transcripts du golden dataset (VTT/SRT/JSONL ?).
- Un label `partial` doit-il compter comme succès dans la métrique principale ?
- Seuils de confiance et politique d'abstention.
- Modèle vision : API (Zen) vs modèle local.
- Périmètre initial : une chaîne YouTube + une période + 50–100 phrases.
