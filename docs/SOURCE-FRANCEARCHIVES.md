# Portail FranceArchives (`francearchives`) — abandon documenté

Statut : **abandon documenté — aucune API exploitable, open data data.gouv
vide, portail sous challenge anti-bot**. Pas de descripteur
(`config/sources/francearchives.yaml`), pas de connecteur, pas de test. Cette
note documente la **tâche #692** (mission de source).

## La demande

Trou de couverture **SOVAC** (Société de vente d'automobiles à crédit, créée
par Citroën en 1922, rachetée par Lazard en 1928-1930) — phrase « Une sorte de
précurseur du leasing dont Lazard a flairé le potentiel ». Les 6 recherches
catalogue déjà faites (Gallica générique, `gallica_presse`,
`gallica_estampes_affiches`, `gallica_agences_photos`, Wikimedia Commons,
Europeana) ne renvoient aucun document SOVAC. FranceArchives était proposé
comme source : portail national des archives, agrégation des inventaires de
plus de 200 services (Archives nationales, départementales, municipales,
ANMT/CAMT, organismes privés), avec une notice d'agent « SOVAC (Société pour le
développement de la vente à crédit) » :
<https://francearchives.gouv.fr/agent/844637813>.

## Accès constatés (relevés `fetch_url` de l'agent codeur, session #692, 2026-11)

| Canal | Constat |
|---|---|
| `https://francearchives.gouv.fr/agent/844637813` | **challenge JS/cookies** : HTTP 200 avec `<script>window.location.href='/redirect_<TOKEN>====/agent/844637813'</script>` et « This website requires JS enabled and cookies » |
| `https://francearchives.gouv.fr/oai?verb=Identify` | même challenge → **pas d'OAI-PMH** accessible |
| `https://francearchives.fr/` | même challenge (le domaine alternatif est derrière le même dispositif) |
| `https://data-dump.francearchives.gouv.fr/ape-ead-eac/` | même challenge → le ZIP « APE-EAD » cité par le jeu de données data.gouv est inaccessible |
| `https://api.francearchives.gouv.fr/` | hôte inexistant (DNS) |
| API data.gouv — jeu « Portail FranceArchives – Inventaires des archives françaises » (`659d7da1a28b115513e756ff`, Licence Ouverte) | **HTTP 200 JSON, mais 2 ressources vides** |

Le détail du jeu de données data.gouv, qui était l'« endpoint public prouvé » de
la demande :

- `inventaires-des-archives-publiques-francearchives.csv` — **109 octets**,
  en-tête seul (`recordid;_record_id;…`), analyse data.gouv :
  « csv_detective: Table seems to be empty » ;
- `inventaires-des-archives-publiques-francearchives.json` — **2 octets**,
  contenu **`[]`** ;
- `last_modified` de la fiche : 2025-08-27 ; `resources.total` : 2.

Le jeu ne contient donc **aucun inventaire**, aucune notice d'agent, aucune
image : sa description renvoie seulement au ZIP « APE-EAD » du dump
`data-dump.francearchives.gouv.fr`, lui-même derrière le challenge.

## Décision (politique d'accès aux images)

- **Pas de contournement du challenge** (ni proxy, ni miroir, ni réhébergement,
  ni navigateur furtif, ni résolution programmatique du `redirect_<TOKEN>`) :
  c'est un dispositif anti-bot → règle dure.
- **Pas de scraper HTML** : FranceArchives n'est pas une « petite structure »
  et aucune autorisation écrite de lecture automatique n'est tracée
  (`extra.scraping_consent`) ; le portail est de toute façon derrière le
  challenge.
- **Pas de connecteur sur le dump** : le ZIP APE-EAD est (a) inaccessible sans
  résoudre le challenge, (b) un export en masse non interrogeable par requête
  (contrat `Connector.search`), (c) un EAD décrivant des **fonds** — les vues
  numérisées sont servies par les serveurs IIIF des services partenaires, pas
  par le portail.
- **Aucune API documentée** trouvée (ni sur data.gouv, ni sur un autre hôte).

⇒ La source `francearchives` **n'est pas ajoutée** au registre des sources :
aucun descripteur, aucun connecteur, aucun test.

## Meta à retenir côté Résolveur

**« aucune API exploitable — open data data.gouv vide, portail sous challenge
anti-bot »** : ne pas relancer l'ajout de cette source pour ces demandes.

## Pistes pour l'imagier SOVAC (sans FranceArchives)

- **`anmt`** (Archives nationales du monde du travail, déjà au registre) :
  archives d'entreprises et de sociétés — candidat le plus plausible pour un
  fonds SOVAC ; le connecteur ANMT n'interroge qu'une liste curatée d'ARK IIIF
  (`seeds`), donc la recherche par mot-clé n'y remontera rien.
- **`archives_paris`** (déjà au registre) : fonds photographiques, API JSON +
  IIIF sans clé.
- **`gallica_presse`** / **`gallica_estampes_affiches`** (déjà au registre) :
  relancer la phrase avec les graphies d'époque (« société pour le
  développement de la vente à crédit », « vente à crédit automobile »).
- **Piste humaine** : la notice d'agent FranceArchives indiquerait le service
  détenteur du fonds ; l'obtenir suppose un accès (API/OAI ou miroir du dump)
  ou une lecture du portail par un humain — **décision de l'opérateur**, hors
  du périmètre de l'agent codeur (contact data.gouv :
  `francearchives.siaf@culture.gouv.fr`).
