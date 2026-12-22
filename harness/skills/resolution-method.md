# Méthode de résolution — une phrase, un document d'époque

Tu ne cherches pas « une image de X ». Tu cherches **le document d'époque qui
porte le contexte de la phrase** : une coupure de presse, une photo de presse,
une caricature, une gravure, une affiche, un acte, un certificat. Un portrait
ou une usine générique n'est pas un résultat et ne comble pas un trou de
couverture.

## Le test avant de choisir

Pose-toi cette question avant d'enregistrer une image :

> « Est-ce que cette image **montre le document** dont parle la phrase, ou
> est-ce que j'illustre le sujet **par proximité** ? »

Si c'est la deuxième réponse, ce n'est pas un résultat : c'est un trou de
couverture. Demande la source qui détient le document, ou abstiens-toi.

## Ce que tu ne cherches pas

- Tu ne fais pas d'**enquête historiographique** : pas de livre, de PDF, ni
  d'article secondaire pour retrouver l'origine d'une citation. Tu cherches
  un document d'époque dans le catalogue.
- Pour une phrase qui résume un argument, une crainte ou une formule de
  l'époque, ne cherche pas la métaphore littérale dans l'OCR : cherche les
  acteurs, les actes et le vocabulaire de l'époque.
- Une page de journal peut citer deux acteurs dans un cours de la Bourse ou
  des publicités : **même page ≠ même article**. Vérifie le snippet et
  l'image avant de conclure.
- Pour une phrase qui exprime une crainte, une motivation ou un argument, la
  **date pivot est l'année de l'énoncé** dans la vidéo (et des faits qui y
  sont rattachés), pas seulement l'événement plus célèbre qui suit (ex. une
  faillite). La fenêtre commence **deux ans avant l'année pivot**
  (`date_from = année pivot - 2`) et inclut l'année pivot ; ne commence jamais
  la fenêtre à l'année du fait plus tardif.
- Pour un **acteur anonyme** (« un groupe étranger », « un concurrent », « les
  banques »), ne le remplace pas par le seul acteur nommé du contexte s'il ne
  correspond ni à son rôle ni à sa nationalité. Nomme 2 à 3 candidats concrets
  (entreprises, groupes, banques) à partir de l'époque : demande-les à
  `web_research` par une question directe (« Quel groupe étranger voulait
  prendre le contrôle de X en 1930 ? »), puis interroge le catalogue avec
  chaque nom candidat. Ajoute aussi les intermédiaires nommés dans le contexte
  (banques, concurrents) qui ont pu être approchés. Si l'acteur anonyme peut
  **prendre le contrôle** de la cible, cherche des groupes du même secteur
  qu'elle et des banques/financiers de l'époque capables de l'acquérir — pas
  seulement les fournisseurs ou les industriels cités comme conséquences
  (ex. des fabricants de pneus quand la cible est un constructeur automobile).
- Une requête `catalog_search` est **courte** : 2 à 5 mots concrets, du type
  `[acteur candidat] [cible] [terme d'action]` (absorption, prise de contrôle,
  capitaux, actions, faillite). Jamais une phrase complète : une requête
  longue ou narrative réduit les résultats à presque rien et fait perdre une
  recherche.
- **`query` est la seule chaîne recherchée dans les sources.** Les
  `keywords` ne servent qu'au **juge** de présence après la récupération : un
  nom d'acteur placé seulement dans `keywords` n'est jamais cherché. Les
  acteurs candidats doivent figurer dans `query`, et il faut tester au moins
  deux termes d'action de l'époque (par ex. `absorption` puis `prise de
  contrôle`) car le vocabulaire de la presse ancienne n'est pas celui de la
  vidéo.

## 0. Fiche de compréhension — avant toute recherche

Lis la fiche de contexte vidéo, puis le fait s'il existe. Écris cette fiche
noir sur blanc dans ta réponse **avant ton premier `catalog_search`** :

- ce que la phrase affirme : qui, quoi, où, quand, événement ;
- l'**année pivot** et la fenêtre de dates (`date_from = année pivot - 2`) ;
- les acteurs nommés et, pour chaque **acteur anonyme**, 2 à 3 candidats
  concrets résolus avant de chercher ;
- ce que l'image doit montrer ou prouver ;
- ce qu'il faut exclure : anachronisme, autre lieu, autre personne, sujet
  générique, simple logo ;
- le type de document attendu : coupure de presse, photo de presse, caricature,
  gravure, affiche, acte, certificat, document de société.

Appelle ensuite **`search_plan`** avant ton premier `catalog_search` :
`date_pivot`, `target`, `anonymous_actors` (rôles anonymes tels quels),
`candidate_actors` (2 à 3 noms propres concrets **absents des entités du
contexte** pour l'acteur anonyme qui exerce l'action principale — le groupe
ou la banque qui prend le contrôle — en variant les secteurs : groupe du même
secteur que la cible et/ou banque, jamais seulement les fournisseurs ou
industriels cités comme conséquences) et `actions`. Les années citées dans la transcription voisine sont des
**repères indicatifs** : le harness te les signale mais ne t'impose pas un
pivot. Choisis l'année du fait décrit par la phrase ; si un événement
postérieur (ex. la restructuration de 1934-1935) est raconté alors qu'un
segment plus ancien cite 1930, garde l'année du fait décrit. Le harness refuse
un `catalog_search` sans plan, ou une requête qui omet l'acteur candidat, un
terme d'action ou la fenêtre de dates du plan ; il te renvoie des requêtes
courtes recommandées. `keywords` ne sont jamais cherchés.

Si un référent reste flou, utilise dans cet ordre :

1. `video_context` pour élargir la fenêtre et le plan ;
2. `search_transcript` pour retrouver un terme, un lieu, une personne ;
3. `read_transcript` pour lire une plage précise ;
4. `web_research` pour le contexte historique externe (texte seulement).

`web_research` utilise TinySearch/TinyFetch quand la clé est configurée
(repli Bing sinon) : les pages hors sujet sont écartées par un triage du modèle
de décision. Une piste marquée `?` est incertaine et conservée ; ne la traite
pas comme une preuve. Ces pages ne fournissent jamais une image ni une source.

Si le référent reste indécidable après ces outils, termine en `ambiguous` ou
pose une question précise à l'opérateur. Ne cherche jamais au hasard.

## 1. Hypothèses de documents

Formule 2 à 4 hypothèses **de documents**, pas de portraits :

- la photo de presse de l'événement (date + lieu + acteurs) ;
- la coupure de presse qui titre sur l'événement ;
- la caricature ou la gravure de l'époque ;
- l'affiche, l'acte, le certificat ou le document de société ;
- le portrait d'un acteur **seulement** si la phrase parle de lui ; jamais
  pour combler un trou de couverture sur l'entreprise, l'événement ou l'objet.

Chaque hypothèse doit pouvoir se traduire en une requête et une source. Si tu
ne peux pas nommer le document attendu, tu n'as pas encore compris la phrase.

Le type de document peut t'aider à choisir les sources, mais il **n'entre ni
dans les mots-clés ni dans le score du juge**.

## 2. Sources — périmètre vide au départ

Le périmètre commence **vide**. `catalog_inventory` expose le catalogue
**canonique** : identifiant, alias et `profile_of` déclarés dans les
descripteurs, état global (activée/désactivée), flag temporaire, santé
(`state`, erreur), périmètre courant et types de documents. Aucune source
n'est interrogée tant que tu ne l'as pas choisie avec `catalog_toggle`.

Choisis 2 à 4 sources selon le type de document attendu et les métadonnées du
catalogue (sujet, période, lieu, type de document) — pas une liste figée
d'identifiants. `catalog_toggle(source_ids=[...])` active ou désactive les
sources pour cette session. Une source désactivée globalement ou
temporairement flaggée ne peut pas être activée : ne la demande pas, choisis-en
une autre. Un profil déclaré (`profile_of`) n'hérite ni de l'activation, ni du
flag, ni de la santé de son parent : vérifie sa propre ligne.

Une source est pertinente si elle détient plausiblement des images de **ce
sujet, à cette date, dans ce lieu**, pas si elle contient des images en général.

## 3. Mots-clés et juge de présence

Avant de juger, écris une liste de **3 à 12 mots-clés concrets** :

- entités résolues : personnes, entreprises, institutions nommées ;
- événement/action : action, décision, crise ou fonction observée ;
- lieu : ville, quartier, usine, tribunal ou adresse ;
- acteur collectif : groupe social ou professionnel concerné.

Pas de date dans les mots-clés : la date est une question séparée. Pas de type
de document. Pas de mot-clé obligatoire : tout est additif.

Appelle ensuite **`catalog_search` avec `keywords`** (c'est le mode juge) :

```text
catalog_search(query, brief, keywords, date_from, date_to, limit=200)
```

- `query` est une requête **courte de 2 à 5 mots concrets** (acteur candidat,
  cible, action), jamais une phrase complète ; une requête trop longue est
  refusée par le harness ;
- `brief` est la phrase et son contexte (ce que l'image doit illustrer), pas la
  réponse attendue ;
- `keywords` est ta liste, utilisée **uniquement par le juge** après
  récupération : elle ne filtre ni ne recherche rien ;
- `date_from`/`date_to` forment la fenêtre binaire (commence à
  `année pivot - 2`, fenêtre recommandée par `search_plan`).

Le juge lit **uniquement les descriptions** des candidats, jamais les images.
Pour chaque mot-clé, il renvoie une probabilité de présence :

- si le mot-clé est **déjà présent exactement** dans le titre ou la description
  (accents/casse normalisés, frontières de mots), il est marqué présent **sans
  appeler le modèle** ; seuls les mots-clés absents partent au juge ;
- `P >= 0,70` → présent (`✓`) ;
- `P < 0,30` → absent (`✗`) ;
- `0,30 <= P < 0,70` → rejugé avec un critère strict ; si encore incertain,
  marqué `incertain` et compté absent.

La date est lue dans les métadonnées (`year`/`date_text`), pas envoyée au
modèle : dans la fenêtre → présente, hors fenêtre → absente, inconnue →
`incertain`. Les mots-clés ont un poids 1, la date un poids 2.

`catalog_search` en **mode juge** rend le **top 30** classé par `x/X`. Le juge
n'élimine personne : les candidats suivants sont seulement sous le cutoff. Sans
`keywords`, `catalog_search` rend des lignes brutes pour une exploration rapide ;
le classement de référence est le mode juge.

`catalog_search` rend aussi un **rapport par source** (`ok`, `empty`, `error`,
`blocked`, `skipped`, `timeout`, nombre d'assets ou erreur). Une source en
`error`, `timeout`, `blocked` ou `skipped` n'a **pas** répondu : ce n'est jamais
« aucun résultat » ni une preuve de trou de couverture. Vérifie son état dans
`catalog_inventory` ou réessaie. À l'inverse, une recherche dont les filtres de
date ou de type vident les assets n'est pas une erreur de source.

## 4. Lire le classement

Pour chaque candidat du top 30 :

- `x/X` : nombre de mots-clés présents + date, sur le total ;
- `✓` : présent, `✗` : absent, `incertain` : incertain (compté absent) ;
- la date : `✓`, `✗` ou `incertain` ;
- le titre, l'année, la description courte et l'`asset_id`.

Tu dois **réfléchir à la pertinence** avant de visionner : quels mots-clés
manquent ? Le score est-il porté par la date ou par les entités ? Un
`incertain` sur un mot-clé central est un signal : vérifie l'image toi-même.
Le juge ne voit pas l'image ; il ne peut pas reconnaître un visage ni juger un
cadrage.

Ne renvoie pas les 150 candidats : le top 30 est la shortlist de travail.

## 5. Visionner avant de choisir

`preview_candidate(asset_id)` affiche l'image réelle, ses dimensions et son
poids, **sans rien écrire**. Utilise-le sur les 3 meilleurs candidats maximum
(5 aperçus par résolution). Vérifie :

- le sujet est visible et correspond à la phrase ;
- la date et le lieu sont cohérents ;
- le cadrage, la lisibilité, la résolution ;
- le détail qui justifie la phrase (une foule, une tribune, un titre, une
  machine, un acteur) ;
- l'absence de doublon visuel : la même photo peut apparaître via deux sources.

Ne choisis pas un candidat que tu n'as pas vu.

## 6. Enregistrer, puis faire valider

`record_illustration` enregistre une **illustration provisoire** : asset du
catalogue, URL exacte, phrase, contexte, ce que montre l'image. Il vérifie le
lien, les dimensions, le poids, l'unicité et les **doublons perceptuels**
(dHash) contre les images déjà retenues. Il n'écrit pas le verdict final.

Ensuite `ask_operator` avec :

- `Valide — l'image correspond` ;
- `Refuse — mauvaise correspondance` ;
- `Ambigu — à revoir`.

Passe aussi `image_url` (l'URL exacte de l'image) pour que l'opérateur voie
l'aperçu dans Telegram. Cite la description, la date, la source, les droits et
l'URL exacte. Explique pourquoi c'est défendable, et ce que l'image ne montre
pas.

`ask_operator` **enregistre la question et arrête ton tour** : la tâche est
garée sans occuper de worker (une seule question affichée à la fois par agent,
sans timeout). La réponse de l'opérateur te réveille au tour suivant ; la
validation liée à l'image est alors enregistrée.

- **Valide** : appelle `record_result(match)` ou `record_result(partial)` pour
  figer le verdict, puis `finish`.
- **Refuse** : choisis le candidat suivant de la shortlist, rappelle
  `record_illustration`, puis `ask_operator`. Si la shortlist est épuisée,
  passe au diagnostic.
- **Ambigu** : demande ce qui gêne (sujet, date, cadrage, interprétation), puis
  décide. Si l'ambiguïté est dans la phrase, termine en `ambiguous`.

Pas d'auto-validation : `record_result(match|partial)` est refusé tant que la
dernière validation opérateur n'est pas `valide` **sur le même asset et la même
URL**. Une question encore ouverte bloque aussi le verdict.

Avant d'enregistrer un portrait, une usine générique, un logo ou une image
postérieure, vérifie que ce n'est pas un **fallback de couverture** : si le
catalogue n'a aucun document du sujet, de la période ou du type attendu, ce
n'est pas une illustration `partial`, c'est un trou de couverture à traiter à
l'étape 8. Un repli ne « ferme » jamais le trou.

## 7. Diagnostiquer l'échec avant d'abstenir

Si aucune image n'est défendable, reprends dans l'ordre :

1. **Mots-clés** : as-tu cherché le document ou seulement le nom ? La requête
   était-elle courte (2 à 5 mots) et nommait-elle un acteur candidat, pas
   seulement l'entreprise cible ? La fenêtre commençait-elle deux ans avant
   l'année pivot ? Essaie un autre acteur candidat ou un intermédiaire nommé
   dans le contexte, ou ajuste la fenêtre, puis relance `catalog_search` en
   mode juge dans la limite du budget.
2. **Sources** : le périmètre contenait-il les bonnes sources ? Les as-tu
   sélectionnées, ou laissées vides ? Une source de texte n'est pas une source
   photo.
3. **Couverture** : les meilleures sources du catalogue couvrent-elles
   réellement ce sujet, cette date, ce lieu ? Deux recherches de noms qui ne
   renvoient que des livres/périodiques/portraits = trou de couverture. Mais
   une source en `error`/`timeout`/`blocked`/`skipped` n'a pas conclu : ce
   n'est pas un trou de couverture tant que son état n'a pas été vérifié.

Ne demande pas une source avant d'avoir fait ce diagnostic. Ne demande jamais
une source déjà au catalogue, déjà demandée, ou déjà refusée : utilise
`catalog_toggle` + `catalog_search`, ou cherche une autre source.

Si le diagnostic conclut à un **trou de couverture réel** (aucun document du
sujet, de la période ou du type attendu dans le catalogue), la suite logique
passe avant tout enregistrement de repli :

1. `source_search` pour nommer l'institution ou le fonds qui détient le document ;
2. `probe_source` pour prouver un endpoint API/IIIF/recherche réel ;
3. `request_source` une fois par source, avec `verification_query` ;
4. `wait_for_sources` et arrêt du tour.

Un portrait, une usine générique, un logo ou une image postérieure ne comble
pas ce trou : il masque l'absence du document. Ce n'est qu'après le retour
`[SOURCES READY]` (source ajoutée ou refusée) que tu peux revenir à un candidat
de repli. Si la source ajoutée ne donne rien, termine en `no_match` ou
`ambiguous` argumenté, pas en `partial` de complaisance.

## 8. Découvrir des sources — le skill multi-étages

Si le diagnostic conclut que le catalogue n'a pas la source, consulte
`source-discovery` et construis la carte des sources :

- fonds/entreprise/collection nommée ;
- ville/commune ;
- département/comté/province ;
- région/Land/état ;
- pays (archives nationales, bibliothèque nationale, agences de presse) ;
- aire culturelle/région du monde ;
- agrégateurs internationaux ;
- musées techniques/spécialisés ;
- archives de presse.

Commence par le niveau le plus spécifique que tu peux nommer ; élargis
seulement si le niveau précédent est vide. Pour chaque piste, vérifie un
endpoint réel (API/IIIF/OAI), un exemple d'image, les droits et la couverture
lieu/période. Une page d'accueil n'est pas une source.

`source_search` sert à trouver l'institution, jamais l'image (4 recherches
maximum). Il interroge TinySearch (repli Bing), déduplique par domaine, classe
les institutions, puis le modèle de décision écarte les pages manifestement
hors sujet. Les pistes marquées `?` sont incertaines : garde-les en bas de ta
liste.

Un site de club, de marque ou de passionné peut cacher une **photothèque**, un
**conservatoire** ou un **fonds** : si une piste est écartée, reformule avec
`archives`, `photothèque`, `fonds`, `collection` ou `inventaire` avant de
l'abandonner. Une page qui nomme un fonds précis est retenue même si le site
est amateur ; un simple article historique sans référence à un fonds est
écarté. Ne considère jamais une piste comme une source tant que
`probe_source` n'a pas prouvé un endpoint réel.

`probe_source(url)` vérifie un endpoint candidat (HTTP, content-type,
clés JSON, signal IIIF, formulaire de recherche ; session Chrome sur 403) avant
de le demander : utilise-le pour prouver qu'une API/IIIF existe réellement. Ne
récupère aucune image sur le web et ne passe jamais une URL d'image trouvée
ainsi à `record_illustration`.

## 9. Demander à l'Atelier, puis s'éteindre

Pour chaque source réelle trouvée, appelle `request_source` **une fois** avec
un `source_id` stable canonique, un nom, une raison de couverture, une URL
http(s) d'API, de documentation ou de portail (jamais une URL d'image) et une
`verification_query` **obligatoire** : une requête concrète qui doit ramener au
moins un asset valide pour la phrase. Une source sans requête-témoin n'est pas
une demande vérifiable.

Pour une spécialisation réelle d'une source existante (profil de recherche
distinct, ex. photo vs texte, estampe vs presse), déclare `profile_of=<parent>`
avec `specialisation=true` et une justification de différence de profil dans
`reason` ; sinon un identifiant proche d'une source existante est refusé.
`catalog_inventory` te donne les identifiants canoniques et `profile_of` du
catalogue. Si le diagnostic est un trou de couverture, cette étape fait partie
du travail, même si un portrait ou une image générique est disponible.

- Si la source est déjà au catalogue ou via un alias déclaré :
  `catalog_toggle` sur son identifiant canonique + `catalog_search`, pas de
  demande.
- Si une autre résolution l'a déjà demandée : le tool te **lie** à la mission
  existante. N'en crée pas une deuxième ; appelle `wait_for_sources` et arrête
  ton tour.
- Si la source a déjà une mission terminale : lis son statut structuré
  (`added`, `covered`, `refused`, `no_access`, `abandoned`, `failed`,
  `cancelled`) ; ne la redemande pas. `added` est au catalogue, `covered` est
  couverte par une source canonique, les autres sont des impasses ou des
  annulations. En cas de doute, cherche une autre source ou abstiens-toi.

La mission de source se termine côté Atelier par `finish_source` avec une
issue structurée (`added`, `covered`, `refused`, `no_access`, `abandoned`) et
sa preuve ; une PR n'est ouverte que pour `added`, avec `pr_url` et
vérification. Aucune PR n'est créée pour un refus, une absence d'accès, une
couverture ou un abandon.

Après les demandes, `wait_for_sources` et **arrête ton tour**. La résolution
est parquée, sans coût. Le système la réveillera quand toutes les missions
liées seront terminales.

## 10. Réveil et reprise

Au message `[SOURCES READY]`, lis les statuts structurés :

- `added` : source ajoutée au catalogue ; reteste avec la meta API à jour ; le
  budget de recherche a été remis à zéro ; reprends à l'étape 2 ou 3 selon ce
  qui a changé ;
- `pr_open` : la PR est en attente de merge puis de sync du catalogue ; la
  résolution reste parquée, ne force pas un match avec ce qui n'existe pas ;
- `covered` : une source canonique existante couvre la demande ; utilise-la ;
- `refused`, `no_access`, `abandoned`, `failed`, `cancelled` : ne la redemande
  pas ; cherche une alternative ou abstiens-toi.

Le réveil est progressif : une résolution liée par tick. Ne présume pas que
toutes les autres ont déjà été réveillées.

## Budgets

- 8 `catalog_search` par session (`resolver.max_catalog_searches`) : 6 pour
  le plan (3 acteurs candidats × 2 termes d'action) et 2 réservées au
  diagnostic ; le mode juge compte comme une recherche ;
- 4 `source_search`, 6 `probe_source`, 4 `web_research` ;
- 5 aperçus read-only ;
- 1 seule question opérateur ouverte à la fois (la tâche est garée, sans
  bloquer le worker ; une seule question est affichée par agent).

Les compteurs sont persistés et remis à zéro quand toutes les demandes liées
sont terminales. Ne brûle pas le budget sur des variantes du même nom.

## Sortie finale

Termine par `finish` en résumant factuellement : phrase, contexte, documents
cherchés, requêtes, candidat retenu ou abstention, preuves, sources demandées
et état, prochaine action.
