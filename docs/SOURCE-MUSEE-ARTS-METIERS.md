# Source Musée des Arts et Métiers (Cnam) — bloquée en attente d'autorisation (CGU)

Statut : **bloquée — en attente d'autorisation écrite (CGU)**. Ce n'est **pas**
un échec définitif. La source est présente au catalogue (`config/sources/musee_arts_metiers.yaml`,
`enabled: false`) avec sa méta API renseignée, mais **sans connecteur actif** :
tant qu'aucune autorisation écrite n'est reçue, aucune requête automatique n'est
émise vers le portail. Décision de politique : `docs/INTEGRATION-SOURCES.md` et
politique d'accès `AGENTS.md` (« jamais de scraping pour contourner un accès »).

Demande de résolution à l'origine : illustrer une phrase sur les **engrenages à
chevrons en bois** de la fondation Citroën (1901, Citroën Hinstin et Cie :
« chevrons en bois, engrenages à chevrons en bois »).

## L'institution

**Musée des Arts et Métiers** — Conservatoire national des arts et métiers
(Cnam), Paris. Premier musée technique d'Europe : machines, mécanismes et
engrenages d'époque. Deux entrées numériques :

- `cnum.cnam.fr` — catalogue de mécanique numérisé (conservatoire numérique) ;
- `collections.arts-et-metiers.net` — portail des collections (≈77 542 objets),
  SPA React adossée à une API JSON.

## Trou de couverture visé

Les recherches catalogue déjà épuisées (`gallica`, `gallica_estampes_affiches`,
`gallica_agences_photos`) ne renvoient que des **périodiques/traités au niveau
volume** (couvertures, pages de titre ; ex. *Le mécanicien moderne* 1912), jamais
la planche/pièce d'engrenage. `wikimedia` et `internet_archive` sont muets sur la
requête ; `openverse` renvoie 401. Les fonds Citroën les plus spécifiques sont
déjà `failed`/archivés et non redemandables (`terre_blanche`, `roger_viollet`,
`michelin_heritage`). Le Musée des Arts et Métiers conserve, lui, de vraies
pièces de mécanismes et d'engrenages d'époque.

## Accès constatés par l'agent navigateur (2026-12-08)

| Élément | Constat |
|---|---|
| Portail | `https://collections.arts-et-metiers.net` — SPA React, ~77 542 objets |
| API JSON | `POST https://collections.arts-et-metiers.net/ccProxy.ashx` (CollectiveAccess / CollectionConnection) |
| Corps | `{"action":"get","command":"search","query":"and(recordtype=objects;*=TERME)","range":"1-N","fields":"*","responseformat":"json"}` |
| Plein texte | `*=TERME` (`*=engrenage` → 344 ; `*=chevrons` → 32) |
| Champs | `objectnumber, title, creator, datebegin, medium, description, dimensions, image[]{image,copyright}` |
| Image publique | `https://collections.arts-et-metiers.net/ccImageProxy.ashx?filename=/<image>&width=<W>` (200 image/jpeg vérifié) |
| Permalien notice | `https://collections.arts-et-metiers.net?id=<objectnumber>` |

Objets réels d'**engrenage à chevrons** repérés : `00675-0000-` (engrenage à
denture en chevrons), `02666-0000-`, `03009-0000-`, `04395-0000-` (3 images).
La couverture du trou est donc réelle — le blocage n'est ni technique ni de
licence de réutilisation, il est **contractuel (CGU)**.

## Blocage décisif — CGU du portail (section 3)

Texte exact :

> « l'exploration ou l'extraction automatique par tout moyen de contenus ou
> données du Site est interdite… l'emploi de robots, programmes permettant
> l'extraction directe de données… demeure strictement interdite. »

La section 1.2 autorise la **citation avec source + lien + copyright**, mais elle
**ne lève pas** l'interdiction d'extraction automatique de la section 3. Un
connecteur automatique sur `ccProxy` = extraction automatique = **violation des
CGU**. On ne contourne pas (ni proxy, ni miroir, ni navigateur furtif).

**POP/Joconde n'est pas un substitut** : il ne contient **aucun objet du Cnam**
(les maquettes d'engrenage de Clair Alexandre sont au musée Crozatier, Le
Puy-en-Velay). Il ne comble pas ce trou.

## Demande d'autorisation (voie conforme)

- **E-mail envoyé le 2026-12-08** à `musee-doc@cnam.fr`, depuis
  `archivist.mnemosyne@gmail.com`, objet « Mnemosyne — ajouter les images
  d'archives du Musée des Arts et Métiers (Cnam) à un moteur de recherche ».
- Validation explicite de l'opérateur avant envoi (« Valide — envoyer ») ;
  vérifié dans « Messages envoyés », aucun rebond.
- Détails techniques de l'endpoint et de l'envoi :
  `harness/helpers/musee_arts_metiers.py` et
  `harness/helpers/musee_arts_metiers_outreach.py`.
- **Statut de la demande : `pending`** (aucune réponse à ce jour).

## État côté produit (aujourd'hui)

- Descripteur `config/sources/musee_arts_metiers.yaml` — `protocol: rest`,
  `enabled: false`, méta API complète dans `extra` (`api`, `image`, `permalink`,
  `coverage_objects`, `cgu`, `outreach`, `next_steps`).
- Connecteur `src/mnemosyne/sources/musee_arts_metiers.py` — **garde-fou
  inactif** : `enabled: false` ⇒ `Engine.search` ne le sélectionne jamais, et sa
  `search()` **refuse toute requête réseau** (`SourceAwaitingAuthorizationError`)
  tant que l'autorisation écrite n'est pas reçue. Aucun scraping possible par
  accident.
- Enregistrement dans `src/mnemosyne/sources/__init__.py` (`CONNECTORS`).
- Test `tests/test_musee_arts_metiers.py` (hors ligne) : descripteur bloqué +
  méta, câblage, refus sans I/O réseau.
- Inventaire `docs/SOURCES.md` : ligne « Sources désactivées ».

## Suite

- **Réponse « oui »** : implémenter le corps de `search()` (appel `ccProxy` /
  `ccImageProxy` documenté ci-dessus), normaliser vers `Asset`, stocker une
  éventuelle clé API au vault (`remember`), puis passer `enabled: true`. La
  source devient terminale et les résolutions liées sont réveillées.
- **Réponse « non »** : basculer en `failed`/archivé (CGU) ; ne pas insister.
- Tant que la demande est `pending` : **ne rien activer**, ne pas scraper.
