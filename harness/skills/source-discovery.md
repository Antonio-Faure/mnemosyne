# Découverte de sources — entonnoir multi-étages

Une source n'est pas un thème : c'est une **institution** (ou un fonds) qui
détient des images de **ce sujet, à cette date, dans ce lieu**, avec un accès
réel et des droits compatibles. Le Résolveur ne demande une source qu'après
avoir constaté que le catalogue ne couvre pas le document attendu — et jamais
parce qu'une source du périmètre est en erreur.

## Principe

1. **Spécificité d'abord** : fonds/entreprise > ville > département > région >
   pays > aire culturelle > international > technique.
2. On n'élargit que si le niveau précédent est vide.
3. La source doit couvrir la **période**, le **lieu** et le **type de
   document**, pas seulement le thème.
4. Une source sans endpoint réel (API/IIIF/OAI), sans exemple d'image ou sans
   droits utilisables n'est pas une source.
5. L'identité d'une source vient du catalogue (`catalog_inventory`) : un alias
   ou un profil déclaré (`profile_of`) ne se devine pas par son nom.

## Les étages

### 1. Fonds, entreprise, collection nommée

- Qui détenait réellement le fonds à la date ? La marque finale n'est pas
  forcément le propriétaire.
- Archives de production, fondation/patrimoine, musée d'entreprise, comité
  d'entreprise, successeurs, groupes.
- Fonds d'un photographe, d'une agence de presse ou d'une institution nommée
  dans la phrase ou le contexte.

### 2. Ville, commune

- Archives municipales, musées locaux, sociétés d'histoire, photothèques,
  presse locale.
- Le lieu exact de la phrase (quartier, usine, tribunal) aide à viser la bonne
  collectivité.

### 3. Département, comté, province

- Archives départementales, archives de comté, musées départementaux.

### 4. Région, Land, état

- Archives régionales, musées régionaux, fonds photographiques régionaux.

### 5. Pays

- Archives nationales, bibliothèque nationale, agences de presse nationales,
  bases patrimoniales du ministère de la Culture.

### 6. Aire culturelle, région du monde

- Bibliothèques et musées nationaux étrangers, agrégateurs régionaux.

### 7. International, agrégateurs

- Agrégateurs patrimoniaux internationaux et réseaux GLAM.
- À utiliser si le sujet dépasse le cadre national ou si les niveaux
  précédents sont vides.

### 8. Technique, spécialisé

- Musées techniques et collections d'ingénierie.
- Pertinents pour un **objet** (machine, engrenage, brevet), pas pour remplacer
  l'archive de l'entreprise ou de la ville.

### 9. Presse

- Bibliothèques de presse, archives de journaux, bases de presse numérisée.
- Une coupure de presse est un document d'époque valide : date, titre, page,
  OCR. Vérifie que l'accès est gratuit et programmatique ; une source payante
  est abandonnée (pas d'abonnement).
- Si le connecteur existe mais ne descend pas au niveau de l'article (recherche
  qui renvoie le titre du périodique, pas l'issue), c'est une **spécialisation**
  à demander avec `profile_of=<source parente>`, `specialisation=true`, un
  exemple d'URL et un endpoint — jamais une nouvelle source générique.

## Vérification avant de demander

Pour chaque piste, note :

- **endpoint** : API, IIIF, OAI-PMH, SRU, recherche HTML autorisée ;
- **exemple** : une URL d'image ou de manifeste réelle, pas la page d'accueil ;
- **couverture** : lieu, période, type de document ;
- **droits** : licence/mentions, téléchargement, réutilisation ;
- **accès** : gratuit, sans compte payant, sans captcha bloquant ;
- **langue** : français, anglais, langue locale.

Une page d'accueil, un logo ou un article de presse sur la source ne prouvent
rien. Un manifeste IIIF, un exemple de notice et une recherche qui renvoie un
résultat prouvent quelque chose.

## Requêtes de découverte

Adapte la requête au niveau :

- fonds : `"<entreprise>" archives photographiques patrimoine`
- ville : `"<ville>" archives municipales photographies <sujet>`
- département : `"archives départementales <département>" fonds photographique`
- pays : `"<pays>" national archives photo <subject>`
- presse : `"<journal>" "<date>" <événement>`
- technique : `"<musée>" collection <machine> photographie`
- agrégateur : `site:<domaine-agrégateur> <sujet>`

## Règles de demande

1. **Maximum 3 demandes par trou de couverture**, classées par spécificité.
2. **Une demande par source**, avec un `source_id` canonique stable, un nom,
   une raison de couverture, une URL d'API/docs et une **`verification_query`
   obligatoire** (requête concrète qui ramène au moins un asset valide pour la
   phrase).
3. **Pas de doublon** : consulte `catalog_inventory` (identités canoniques,
   alias et profils déclarés dans les descripteurs) ; une source déjà au
   catalogue se sélectionne avec `catalog_toggle` sur son identifiant canonique
   et s'interroge avec `catalog_search` ; une source déjà demandée se **lie** à
   la mission existante ; une source déjà refusée/abandonnée ne se redemande
   pas.
4. **Pas de contournement** : jamais de proxy, miroir, « fix 403 », scraping
   sans autorisation ou source payante ; les identifiants `_browser`, `_fetch`,
   `_proxy`, `_mirror` sont refusés.
5. `catalog_search` rapporte un état par source : une source en `error`,
   `timeout`, `blocked` ou `skipped` n'est pas un trou de couverture. Vérifie
   son état ou réessaie avant de conclure.
6. La mission de source se clôt côté Atelier par `finish_source` avec une issue
   structurée (`added`, `covered`, `refused`, `no_access`, `abandoned`) et une
   preuve ; une PR n'est ouverte que pour `added`.
7. Si aucune source spécifique n'existe, dis-le et abstiens-toi, ou demande une
   source contextuelle en expliquant la limite.
