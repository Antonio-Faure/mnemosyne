"""Bibliothèque Forney (Ville de Paris) — affiches publicitaires.

Référence read-only, écrite par l'agent navigateur (Archivist) pour mnemosyne.
C'est le module que le codeur utilise pour bâtir
`config/sources/bibliotheque_forney.yaml` + son connecteur. Il n'écrit rien sur
le distant, ne copie/réhéberge aucune image : il renvoie des URLs publiques
servies par l'institution (hotlink). mnemosyne n'héberge pas l'image.

Institution : **Bibliothèque Forney**, 1 rue du Figuier, 75004 Paris —
Bibliothèques spécialisées et patrimoniales de la Ville de Paris.
Portail : https://bibliotheques-specialisees.paris.fr  (ARK `ark:/73873/...`)
Fonds : arts décoratifs, métiers d'art, mode, publicité, **affiches
publicitaires** (l'un des trois grands conservatoires français de l'affiche
avec la BnF et le musée des Arts décoratifs). Cote des affiches : `AF ...`
(ex. `AF 220683`), périodiques `PER ...` (ex. `PER E142`).

=====================================================================
CE QU'IL FAUT SAVOIR AVANT DE CODER
=====================================================================
1) **PAS DE IIIF.** Tous les chemins essayés (`/iiif/2/.../info.json`,
   `/in/iiif/2/.../manifest`, `/in/rest/iiif/...`) renvoient la coquille SPA
   HTML (760 octets, 200 text/html). `/in/rest/api/manifest.json` est le
   manifeste PWA (icônes), pas IIIF. => `iiif = None`.

2) **L'API du SPA n'est PAS utilisable** : `POST /in/rest/api/search` exige
   un en-tête `X-InMedia-Authorization: Bearer null <apiToken> <hash>` où le
   3e segment est signé côté serveur. Même avec les cookies `JSESSIONID` et
   l'`apiToken` public (`/in/rest/api/settings.js`) : `{"code":"Fatal",
   "error":"InvalidSession"}`. => NE PAS l'appeler.

3) **LA VOIE PRINCIPALE EST UN ENDPOINT JSONP PUBLIC, SANS AUTH** :
       GET {BASE}/in/rest/searchSVC/jsonp/geoquery
           ?query=<CCL>&qtype=ccl&pageSize=20&pageNo=1
           &gen=2&addSearchRestrictions=true&updateHistory=false
           &facets=true&fl=*,score&order=score_DESC&callback=cb
   -> `cb({"numHits":..,"pageNo":..,"pageSize":..,"maxPageNo":..,
           "facets":{..},"results":[ {champ: {"value": "..."}}, ... ]})`
   Sans `callback`, la réponse est préfixée `fn(` — parser avec
   `json.loads(t[t.index("(")+1:t.rindex(")")])` (cf. `parse_jsonp`).
   `pageSize` testé jusque 500. `pageNo` commence à 1.

4) **Vignette publique** : `GET {BASE}/in/rest/Thumb/image?id=<id>`
   -> image/jpeg (ou png) 200. `id` = id du résultat, ex.
   `p::usmarcdef_0000830484` ; la forme `ark:/73873/pf0000830484` marche
   aussi. NE PAS ajouter d'autre paramètre sans `size` (sinon 400).

5) **Visionneuse publique (images + OCR)** :
       GET {BASE}/in/imageReader.xhtml?id=<id>&ark=/ark:/<ark_s>
   -> HTML contenant `var pictureList = [ {...}, ... ];`
   Chaque page : `hiResimage` (ex. `/in/dz/thumb/512/e70/.../56854-5.jpg`,
   200 image/jpeg ~100 Ko), `thumb`, `deepZoomManifest`, `attachmentId`,
   `ocrAvailable`, `pagination`, `pageTitle`, `identifier`, `copyright`.
   C'est LA source d'`image_url` (hotlink) : pas de recalcul de hash DZI.

6) **Sommaire (TOC) public** :
       GET {BASE}/in/rest/KUModelSVC/TOC?id=<id>&includeGalleryImages=false
   -> JSON `section[]` avec `imageLink`, `pagination`, `page`, `thumb`.
   ⚠️ Ne marche qu'avec un id de la forme `p::usmarcdef_...` ou
   `h::ark:/73873/...` (pas avec `h::ark:/73873/pf...` seul).

7) **Tuiles DeepZoom publiques** (si besoin) :
   `<deepZoomManifest sans .xml>_files/<level>/<col>_<row>.jpg` -> 200.
   DZI XML : `GET /in/dz/<hash>/<f>.xml`.

8) **OAI-PMH public, officiel** : `GET {BASE}/in/rest/oai`
   - `Identify` : « Entrepôt OAI-PMH des bibliothèques spécialisées et
     patrimoniales de la Ville de Paris », adminEmail sib@paris.fr,
     earliestDatestamp 1900-01-01, granularité `YYYY-MM-DDThh:mm:ssZ`.
   - formats : `oai_dc`, `oai_dc_syracuse`,
     `inmedia` (ns `http://www.bibliomondo.com/formats/inmedia`).
   - 17 sets dont `NUM` (Documents numérisés) et
     `NUM:DOC:TYPE:ICONOGRAPHY` (Images numérisées).
   - Identifiant : `oai:bibliotheques-specialisees.paris.fr:ark:/73873/...`
   - oai_dc : `dc:title`, `dc:contributor`, `dc:date`, `dc:format`,
     `dc:identifier` (URL ark), `dc:relation` (dont une vignette
     `/in/rest/Thumb/image?id=...`), `dc:source` (« Ville de Paris /
     Bibl. Forney, PER E142 »).
   - Un ARK nu `ark:/73873` n'est PAS un document -> `idDoesNotExist`
     (c'est l'origine du 404 du probe_source : un ARK valide a un suffixe,
     ex. `ark:/73873/pf0000830484`).

9) **robots.txt** : `User-agent: *` -> `Allow: /` ; mais une liste de bots
   IA nommés (GPTBot, ClaudeBot, CCBot, OAI-SearchBot, ...) est en
   `Disallow: /`. Notre UA descriptif
   `mnemosyne-research-bot/1.0 (https://github.com/Antonio-Faure/mnemosyne)`
   passe (200). Cadence douce (0.5–1 s), pas de rafale.

10) **Pages notice = SPA** : `/ark:/...`, `/notice?id=...`, `/query?q=...`
    renvoient 760 octets de HTML vide (pas de SSR, pas de métadonnées dans
    le HTML). => lire les métadonnées par le JSONP, jamais par scraping HTML.
    `/query?q=SOVAC` redirige vers une URL `/search/<uuid>` éphémère.

=====================================================================
FILTRES SOLR (`fq`) VÉRIFIÉS
=====================================================================
    LocalisationLimit_s:FOR              -> 475 826 notices (catalogue Forney)
    + isDigitized_b:true                 ->  44 791 documents numérisés
    + ZMAT:Poster (== documentType_s:Poster)  -> 6 917 affiches numérisées
    + documentTypeCluster_s:ClusterIconography -> 24 529 images numérisées
    DateOfPublication:[1920 TO 1939]     -> fonctionne
    DCRange_start_date:[1920-01-01T00:00:00Z TO 1939-12-31T23:59:59Z] aussi
⚠️ `date_sort:[...]` ne marche pas (0 résultat).
⚠️ Ne PAS passer `facetFields` (paramètre non reconnu -> numHits tombe à 0).
   `facets=true` seul renvoie 2 facettes (`documentTypeCluster_s`, `ZMAT`).
⚠️ `order=date_sort ASC` -> 0 résultat. Utiliser les valeurs de ORDER_* :
   `score_DESC`, `DateOfPublicationSearch_date_ASC|DESC`,
   `SortkeyTitle_ASC|DESC`, `SortkeyAuthor_ASC|DESC`.

=====================================================================
CHAMPS UTILES D'UN RÉSULTAT (aplatis par `doc_fields`)
=====================================================================
  id                      ex. `p::usmarcdef_0000830484` (affiche)
                              `h::ark:/73873/pf0000553763/1930/n78` (périodique)
  ark_s / identifier_s    ex. `73873/pf0000830484`
  title_display, titleFull_display, title_t ; author_t ; creator_display ;
  publisher_display ; publicationPlace_t
  DateOfPublication (ex. 1928), yearOfPublication_display, date_t, date_sort
  documentType_s (Poster, PeriodicalIssue, Image), ZMAT, ZMATFacet,
  documentTypeCluster_s (ClusterIconography, ClusterPeriodical)
  rightsHolder_t          « Ville de Paris / Bibl. Forney »
  rightsStatement_t       `DP` (domaine public) | `RSVdP` (sous droits)
  rightsAccessConstraint_s  `0` (sans restriction) | `1` (restreint)
  digitizedCopyLocalization_s `FOR` ; digitizedCopyCallnumber_t (cote)
  LocalisationLimit_s     `FOR` | `ALL` ; isDigitized_b ; hasImageFields_b
  readerEnabled_s         `ImageReader`
  subject_t, subjectGeneral_display, subjectGenre_display (« Affiches »),
  note_t ; GalleryLink_t (ex. `/dz/72406-22.jpg`) ; __thumbSVCQueryParam ;
  highlight_cd_pageText (OCR surligné : item.cd_pageText, cd_pageNumber,
  cd_sourceFileName, cd_parentId) ; OAIIdentifier_s ; parent_iid ; parent_t

=====================================================================
DROITS (page officielle /infos-et-services/diffusion-des-images)
=====================================================================
  « La majorité des documents numérisés sont dans le domaine public.
    Toutefois certaines œuvres sont protégées [...] dites "sous droit". »
  - domaine public : téléchargement possible, l'utilisateur doit mentionner
    le titre de l'œuvre, le nom de l'auteur et le nom de la bibliothèque
    (Ville de Paris).
  - sous droits : consultation sans téléchargement ou sur postes publics.
  - aucun service de reproduction à la demande.
  - crédit à afficher : « Ville de Paris / Bibl. Forney » (rightsHolder_t).
  Mapping : rightsStatement_t `DP` -> domaine public ; `RSVdP` -> sous droits.
  mnemosyne n'héberge rien : hotlink + lien vers la notice.

=====================================================================
EXEMPLES VÉRIFIÉS EN DIRECT (pour les tests)
=====================================================================
  Périodique citant la S.O.V.A.C. (pas une affiche) :
    h::ark:/73873/pf0000553763/1930/n78 — « Vendre : tout ce qui concerne la
    vente et la publicité, n° 78, 1930 », 1930, DP, cote PER E142, 122 p.
    notice https://bibliotheques-specialisees.paris.fr/ark:/73873/pf0000553763/1930/n78
  Affiche Citroën 1928 :
    p::usmarcdef_0000830484 — « Citroën : [affiche] / Pierre Louÿs »,
    Louys, Pierre (1874-1976), 1928, cote AF 220683, RSVdP (restreint), 1 p.
    ark 73873/pf0000830484
  Affiche Citroën 1925 :
    p::usmarcdef_0000822974 — « Exposition des voitures Citroën : [affiche] »
  Autres affiches Citroën : p::usmarcdef_0000837849 (Savignac 1983),
    p::usmarcdef_0000821273 (2 CV 1960), p::usmarcdef_0000837639 (1981)

  Comptages mesurés (Forney / Forney numérisé / Forney affiches / tout) :
    SOVAC             5 / 5 /  0 /    5   (aucune affiche SOVAC !)
    "vente à crédit"  224 / 224 / 0 / 444
    crédit automobile 740 / 740 / 0 / 3691
    Citroën           452 / 452 / 12 / 1709
    SOVAC automobile  5 / 5 / 0 / 5
  => La couverture « affiche SOVAC » n'existe pas dans Forney. Ce qui existe :
     - affiches Citroën (12, dont 2 sur 1920-1939) ;
     - 5 livraisons de « Vendre » (1930-1931) dont l'OCR cite la S.O.V.A.C.
       (12, rue Newton, Paris XVIe) — accessibles par `highlight_cd_pageText`.
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import quote

import requests

SOURCE_KEY = "bibliotheque_forney"
BASE = "https://bibliotheques-specialisees.paris.fr"
SEARCH_URL = BASE + "/in/rest/searchSVC/jsonp/geoquery"
THUMB_URL = BASE + "/in/rest/Thumb/image"
IMAGE_READER_URL = BASE + "/in/imageReader.xhtml"
TOC_URL = BASE + "/in/rest/KUModelSVC/TOC"
OAI_URL = BASE + "/in/rest/oai"
ARK_NAMESPACE = "73873"

HEADERS = {
    "User-Agent": ("mnemosyne-research-bot/1.0 "
                   "(https://github.com/Antonio-Faure/mnemosyne)"),
    "Accept": "application/json, text/javascript, */*;q=0.1",
    "Accept-Language": "fr-FR,fr;q=0.9",
}

# Filtres Solr vérifiés (à combiner avec " AND ").
FQ_FORNEY = "LocalisationLimit_s:FOR"
FQ_DIGITIZED = "isDigitized_b:true"
FQ_AFFICHE = "ZMAT:Poster"                     # == documentType_s:Poster
FQ_ICONOGRAPHY = "documentTypeCluster_s:ClusterIconography"
FQ_DATE_1920_1939 = "DateOfPublication:[1920 TO 1939]"

ORDER_SCORE = "score_DESC"
ORDER_DATE_ASC = "DateOfPublicationSearch_date_ASC"
ORDER_DATE_DESC = "DateOfPublicationSearch_date_DESC"
ORDER_TITLE_ASC = "SortkeyTitle_ASC"
ORDER_AUTHOR_ASC = "SortkeyAuthor_ASC"

LICENSE_SUMMARY = (
    "Ville de Paris — Bibliothèques spécialisées et patrimoniales "
    "(Bibliothèque Forney). La majorité des documents numérisés sont dans le "
    "domaine public (rightsStatement_t=DP) ; d'autres sont « sous droit » "
    "(RSVdP) et consultables sans téléchargement. Crédit obligatoire : "
    "« Ville de Paris / Bibl. Forney ». mnemosyne n'héberge rien : hotlink "
    "et lien vers la notice."
)

RIGHT_LABELS = {
    "DP": "domaine public",
    "RSVdP": "sous droits",
}


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------
def _get(url, params=None, timeout=30, retries=2, **kw):
    """GET avec retry (un échec DNS transitoire a déjà été observé)."""
    last = None
    for attempt in range(retries + 1):
        try:
            r = requests.get(url, params=params, headers=HEADERS,
                             timeout=timeout, **kw)
            r.raise_for_status()
            return r
        except requests.RequestException as exc:  # noqa: PERF203
            last = exc
            time.sleep(1.0 + attempt)
    raise last


def parse_jsonp(text: str) -> dict:
    """Extrait le JSON d'une réponse JSONP (`fn({...})` ou `cb({...})`)."""
    t = (text or "").strip()
    if not t:
        raise ValueError("réponse vide")
    if t[0] in "{[":
        return json.loads(t)
    i, j = t.find("("), t.rfind(")")
    if i == -1 or j == -1 or j <= i:
        raise ValueError(f"réponse JSONP inattendue : {t[:120]!r}")
    return json.loads(t[i + 1:j])


def _flat_value(v):
    """Un champ résultat est `{"value": ...}` ou `{"item": {...}}`."""
    if isinstance(v, dict):
        if "value" in v:
            return v["value"]
        if "item" in v:
            return v["item"]
    return v


def doc_fields(doc: dict) -> dict:
    """Aplatit un résultat brut `{champ: {"value": ...}}` en dict simple."""
    if not isinstance(doc, dict):
        return {}
    return {k: _flat_value(v) for k, v in doc.items()}


# ---------------------------------------------------------------------------
# Recherche (JSONP public)
# ---------------------------------------------------------------------------
def search(query: str, page: int = 1, page_size: int = 20,
           fq: str | None = None, order: str = ORDER_SCORE,
           facets: bool = False, restrictions: bool = True,
           timeout: int = 30) -> dict:
    """Recherche CCL sur le portail des bibliothèques spécialisées.

    Retourne {numHits, pageNo, pageSize, maxPageNo, query, solrQuery,
              facets, items[]} — `items` est déjà aplati par `doc_fields`.

    Exemples de requêtes CCL vérifiées : `SOVAC`, `Citroën`,
    `"vente à crédit"`, `affiche citroen`, `id:"p::usmarcdef_0000830484"`,
    `identifier_s:"73873/pf0000830484"`.
    """
    params = {
        "query": query,
        "qtype": "ccl",
        "pageSize": int(page_size),
        "pageNo": int(page),
        "gen": 2,
        "addSearchRestrictions": "true" if restrictions else "false",
        "updateHistory": "false",
        "facets": "true" if facets else "false",
        "fl": "*,score",
        "order": order,
        "callback": "cb",
    }
    if fq:
        params["fq"] = fq
    r = _get(SEARCH_URL, params=params, timeout=timeout)
    j = parse_jsonp(r.text)
    results = j.get("results") or []
    return {
        "numHits": int(j.get("numHits") or 0),
        "pageNo": j.get("pageNo", page),
        "pageSize": j.get("pageSize", page_size),
        "maxPageNo": j.get("maxPageNo"),
        "query": j.get("query"),
        "solrQuery": j.get("solrQuery"),
        "facets": j.get("facets") or {},
        "items": [doc_fields(d) for d in results],
    }


def count(query: str, fq: str | None = None, **kw) -> int:
    """Nombre de résultats (pageSize=1, on ne lit que `numHits`)."""
    return search(query, page=1, page_size=1, fq=fq, **kw)["numHits"]


def iter_all(query: str, page_size: int = 100, max_items: int | None = None,
             fq: str | None = None, order: str = ORDER_SCORE,
             pause: float = 0.6):
    """Générateur paginé sur tous les résultats d'une requête."""
    page, seen = 1, 0
    while True:
        res = search(query, page=page, page_size=page_size, fq=fq, order=order)
        items = res["items"]
        if not items:
            break
        for it in items:
            yield it
            seen += 1
            if max_items and seen >= max_items:
                return
        max_page = res.get("maxPageNo") or page
        if page >= max_page:
            break
        page += 1
        time.sleep(pause)


# ---------------------------------------------------------------------------
# URLs publiques (hotlink)
# ---------------------------------------------------------------------------
def thumb_url(item_id: str) -> str:
    """Vignette publique (`/in/rest/Thumb/image?id=<id>`)."""
    return f"{THUMB_URL}?id={quote(str(item_id), safe=':/')}"


def record_url(ark_s: str) -> str:
    """URL de la notice (SPA) à partir de `ark_s` (ex. `73873/pf0000830484`)."""
    ark_s = str(ark_s or "").strip()
    if ark_s.startswith("ark:/"):
        return f"{BASE}/{ark_s}"
    return f"{BASE}/ark:/{ark_s}"


def image_reader_url(item_id: str, ark_s: str) -> str:
    """URL de la visionneuse publique (contient `var pictureList = [...]`)."""
    return (f"{IMAGE_READER_URL}?id={quote(str(item_id), safe=':/')}"
            f"&ark=/ark:/{str(ark_s).lstrip('/')}")


def _abs(path) -> str | None:
    """Chemin relatif du portail -> URL absolue (les booléens TOC -> None)."""
    if not isinstance(path, str) or not path:
        return None
    if path.startswith("http://") or path.startswith("https://"):
        return path
    return BASE + (path if path.startswith("/") else "/" + path)


# ---------------------------------------------------------------------------
# Visionneuse : pictureList (images + OCR)
# ---------------------------------------------------------------------------
_PICTURE_LIST_RE = re.compile(r"var\s+pictureList\s*=\s*(\[.*?\])\s*;", re.S)


def parse_picture_list(html: str) -> list:
    """Extrait `var pictureList = [...]` du HTML de l'imageReader."""
    m = _PICTURE_LIST_RE.search(html or "")
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def normalise_page(pic: dict) -> dict:
    """Page de la visionneuse -> URLs absolues (hotlink)."""
    return {
        "thumb": _abs(pic.get("thumb")),
        "hi_res_image": _abs(pic.get("hiResimage")),
        "deep_zoom_manifest": _abs(pic.get("deepZoomManifest")),
        "attachment_id": pic.get("attachmentId"),
        "ocr_available": pic.get("ocrAvailable"),
        "pagination": pic.get("pagination"),
        "page_title": pic.get("pageTitle"),
        "identifier": pic.get("identifier"),
        "copyright": pic.get("copyright"),
    }


def get_pages(item_id: str, ark_s: str, timeout: int = 30) -> list:
    """Pages de la visionneuse (`hi_res_image` = hotlink de l'image)."""
    r = _get(image_reader_url(item_id, ark_s), timeout=timeout)
    return [normalise_page(p) for p in parse_picture_list(r.text)]


def get_picture_list(item_id: str, ark_s: str, timeout: int = 30) -> list:
    """Alias brut : la `pictureList` telle quelle (dicts d'origine)."""
    r = _get(image_reader_url(item_id, ark_s), timeout=timeout)
    return parse_picture_list(r.text)


# ---------------------------------------------------------------------------
# Sommaire (TOC)
# ---------------------------------------------------------------------------
def toc(item_id: str, timeout: int = 30) -> dict:
    """Sommaire JSON d'une notice (`/in/rest/KUModelSVC/TOC`)."""
    r = _get(TOC_URL, params={"id": item_id, "includeGalleryImages": "false"},
             timeout=timeout)
    return r.json()


def toc_pages(toc_json: dict) -> list:
    """Aplatit `section[]` du TOC en liste de pages simples."""
    out = []
    for sec in (toc_json or {}).get("section") or []:
        out.append({
            "label": (sec.get("title") or sec.get("identifier")
                      or sec.get("pagination") or sec.get("position")),
            "image_link": _abs(sec.get("imageLink")),
            "pagination": sec.get("pagination"),
            "position": sec.get("position"),
            "page": sec.get("page"),
            "thumb": _abs(sec.get("thumb")),
        })
    return out


# ---------------------------------------------------------------------------
# Notice par identifiant + mapping mnemosyne
# ---------------------------------------------------------------------------
def get_item(item_id: str, timeout: int = 30) -> dict | None:
    """Notice complète (champs aplatis) via CCL `id:"<item_id>"`."""
    res = search(f'id:"{item_id}"', page=1, page_size=1, timeout=timeout)
    return res["items"][0] if res["items"] else None


def rights_label(code: str | None) -> str | None:
    """`DP` -> domaine public ; `RSVdP` -> sous droits."""
    return RIGHT_LABELS.get(code or "", code)


def to_document(it: dict, page: dict | None = None,
                meta: dict | None = None) -> dict:
    """Mappe un résultat (aplati) [+ une page visionneuse] vers un doc mnemosyne.

    Hotlink seulement : aucune copie. `record_url` renvoie à la notice.
    Sans `page`, `image_url` reste None : il faut passer par `get_pages()`.
    """
    it = it or {}
    page = page or {}
    m = meta or {}
    item_id = it.get("id")
    ark_s = it.get("ark_s") or it.get("identifier_s")
    date = (it.get("DateOfPublication") or it.get("yearOfPublication_display")
            or it.get("date_t"))
    return {
        "source": SOURCE_KEY,
        "id": item_id,
        "title": (m.get("title") or it.get("title_display")
                  or it.get("titleFull_display") or it.get("title_t")),
        "creator": m.get("creator") or it.get("creator_display") or it.get("author_t"),
        "date": str(date) if date is not None else None,
        "reference_code": (it.get("digitizedCopyCallnumber_t")
                           or it.get("StockShelfmark")),
        "document_type": it.get("documentType_s") or it.get("ZMAT"),
        "rights_code": it.get("rightsStatement_t"),
        "license": rights_label(it.get("rightsStatement_t")),
        "rights_holder": it.get("rightsHolder_t"),
        "access_constraint": it.get("rightsAccessConstraint_s"),
        "image_url": page.get("hi_res_image") or m.get("image_url"),
        "thumbnail_url": thumb_url(item_id) if item_id else None,
        "record_url": record_url(ark_s) if ark_s else None,
        "iiif": None,
        "is_hotlink": True,
    }


# ---------------------------------------------------------------------------
# Vérification live
# ---------------------------------------------------------------------------
def verify() -> dict:
    """Contrôles live rapides (à lancer : `python bibliotheque_forney.py`)."""
    out = {}
    fq_forney = f"{FQ_FORNEY} AND {FQ_DIGITIZED}"
    out["sovac_forney"] = count("SOVAC", fq=fq_forney)
    out["sovac_forney_affiches"] = count("SOVAC", fq=fq_forney + " AND " + FQ_AFFICHE)
    out["citroen_forney"] = count("Citroën", fq=fq_forney)
    out["citroen_forney_affiches"] = count("Citroën", fq=fq_forney + " AND " + FQ_AFFICHE)
    out["citroen_affiches_1920_1939"] = count(
        "Citroën", fq=fq_forney + " AND " + FQ_AFFICHE + " AND " + FQ_DATE_1920_1939)

    res = search("Citroën", page_size=12, fq=fq_forney + " AND " + FQ_AFFICHE)
    out["exemple_affiche"] = [
        {"id": it.get("id"), "titre": it.get("title_display"),
         "date": it.get("DateOfPublication"), "cote": it.get("digitizedCopyCallnumber_t"),
         "droits": it.get("rightsStatement_t")}
        for it in res["items"][:3]
    ]

    it = get_item("p::usmarcdef_0000830484")
    if it:
        pages = get_pages(it["id"], it.get("ark_s") or it.get("identifier_s"))
        doc = to_document(it, pages[0] if pages else None)
        out["doc_citroen_1928"] = {
            "id": doc["id"], "title": doc["title"], "date": doc["date"],
            "creator": doc["creator"], "reference_code": doc["reference_code"],
            "license": doc["license"], "record_url": doc["record_url"],
            "thumbnail_url": doc["thumbnail_url"],
            "image_url": doc["image_url"], "pages": len(pages),
        }
        try:
            r = _get(doc["thumbnail_url"], timeout=30)
            out["thumb_status"] = (r.status_code, r.headers.get("content-type"))
        except Exception as exc:  # noqa: BLE001
            out["thumb_status"] = str(exc)
    return out


if __name__ == "__main__":
    print(json.dumps(verify(), ensure_ascii=False, indent=2))
