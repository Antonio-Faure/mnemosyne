# Découverte de sources — entonnoir multi-étages

Une source n'est pas un thème : c'est une **institution** (ou un fonds) qui
détient des images de **ce sujet, à cette date, dans ce lieu**, avec un accès
réel et des droits compatibles. Le Résolveur ne demande une source qu'après
avoir constaté que le catalogue ne couvre pas le document attendu.

## Principe

1. **Spécificité d'abord** : fonds/entreprise > ville > département > région >
   pays > aire culturelle > international > technique.
2. On n'élargit que si le niveau précédent est vide.
3. La source doit couvrir la **période**, le **lieu** et le **type de
   document**, pas seulement le thème.
4. Une source sans endpoint réel (API/IIIF/OAI), sans exemple d'image ou sans
   droits utilisables n'est pas une source.

## Les étages

### 1. Fonds, entreprise, collection nommée

- Qui détenait réellement le fonds à la date ? La marque finale n'est pas
  forcément le propriétaire.
- Archives de production, fondation/patrimoine, musée d'entreprise, comité
  d'entreprise, successeurs, groupes.
- Exemples : Citroën Heritage, Michelin Heritage, archives Lazard, fonds d'un
  photographe ou d'une agence de presse nommée.

### 2. Ville, commune

- Archives municipales, musées locaux, sociétés d'histoire, photothèques,
  presse locale.
- Exemple : Paris, Javel, quai de Grenelle, Levallois, Montlhéry.

### 3. Département, comté, province

- Archives départementales, archives de comté, musées départementaux.
- Exemple : Hauts-de-Seine, Seine-Saint-Denis, Val-de-Marne.

### 4. Région, Land, état

- Archives régionales, musées régionaux, fonds photographiques régionaux.
- Exemple : Île-de-France, Auvergne-Rhône-Alpes, Rhénanie.

### 5. Pays

- Archives nationales, bibliothèque nationale, agences de presse nationales,
  bases patrimoniales du ministère de la Culture.
- Exemples : BnF/Gallica, Archives nationales, INA, Library of Congress,
  Bundesarchiv, KBR, IWM.

### 6. Aire culturelle, région du monde

- Bibliothèques et musées nationaux étrangers, agrégateurs régionaux.
- Exemples : Europeana, DPLA, Digital NZ, Japan Search.

### 7. International, agrégateurs

- Europeana, Wikimedia Commons, Smithsonian, UNESCO, réseaux GLAM.
- À utiliser si le sujet dépasse le cadre national ou si les niveaux
  précédents sont vides.

### 8. Technique, spécialisé

- Musées techniques et collections d'ingénierie : CNAM, Deutsches Museum,
  Science Museum Group, musée de l'automobile.
- Pertinents pour un **objet** (machine, engrenage, brevet), pas pour remplacer
  l'archive de l'entreprise ou de la ville.

### 9. Presse

- Gallica Presse (BnF), archives de journaux, RetroNews, bibliothèques de
  presse.
- Une coupure de presse est un document d'époque valide : date, titre, page,
  OCR. Vérifie que l'accès est gratuit et programmatique ; une source
  payante est abandonnée (pas d'abonnement).
- Si le connecteur existe mais ne descend pas au niveau de l'article (SRU
  renvoie le titre du périodique, pas l'issue), c'est une **spécialisation**
  à demander (`specialisation=true`) avec un exemple d'URL et un endpoint,
  pas une nouvelle source générique.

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
- agrégateur : `site:europeana.eu <sujet>`, `site:commons.wikimedia.org <sujet>`

## Règles de demande

1. **Maximum 3 demandes par trou de couverture**, classées par spécificité.
2. **Une demande par source**, avec un `source_id` stable, un nom, une raison
   de couverture et une URL d'API/docs.
3. **Pas de doublon** : une source déjà au catalogue se sélectionne avec
   `catalog_toggle` et s'interroge avec `catalog_search` ; une source déjà
   demandée se **lie** à la mission existante ; une source déjà refusée ne se
   redemande pas.
4. **Pas de contournement** : jamais de proxy, miroir, « fix 403 », scraping
   sans autorisation ou source payante.
5. Si aucune source spécifique n'existe, dis-le et abstiens-toi, ou demande une
   source contextuelle en expliquant la limite.

## Exemple : Citroën, Javel, 1933-1935

- **Fonds/entreprise** : Citroën Heritage, Michelin Heritage, archives Lazard.
  Les deux premiers sont documentés comme bloqués/abandonnés : ne pas les
  redemander.
- **Ville** : Archives de Paris, musées locaux, presse parisienne.
- **Département** : Archives des Hauts-de-Seine.
- **Pays** : BnF/Gallica (presse et photos), Archives nationales, INA.
- **Presse** : Gallica Presse, coupures de 1933 (grèves) et 1935 (départ
  d'André Citroën).
- **Européen/international** : Europeana, Wikimedia Commons.
- **Technique** : CNAM, musée de l'automobile — pour les machines, pas pour
  remplacer l'archive de l'entreprise.
