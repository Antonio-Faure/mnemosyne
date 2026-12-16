"""Cité de l'architecture et du patrimoine — Centre d'archives d'architecture
contemporaine (CAPA) — référence Mnemosyne (recherche navigateur, lecture seule).

Source    : Cité de l'architecture et du patrimoine (CAPA) — Centre d'archives
            d'architecture contemporaine, 3 boulevard Ney, 75018 Paris.
            https://archiwebture.citedelarchitecture.fr/
Plateforme: Ligeo-Archives / Boscop (Ligeo Diffusion). Visionneuse Monocle (IIIF).
ARK NAAN  : 43435
Fonds     : Bétons armés Hennebique (BAH, code fonds FRAPN02_BAH), 76 IFA
            (architectes), etc. Recherche « Hennebique » = 13 335 réponses
            (dont 12 760 dans le fonds BAH) ; « Archives » = 213 812 réponses.

Ce module est la RÉFÉRENCE en lecture seule dont le codeur se sert pour écrire
`config/sources/capa_cite_architecture.yaml` + son connecteur. Aucune écriture,
aucune copie d'image : les images ne viennent que des points d'accès IIIF.

=====================================================================
MATRICE D'ACCÈS VÉRIFIÉE (2026-10 ; UA bot mnemosyne-research-bot/1.0)
=====================================================================
1) MANIFESTE IIIF Presentation v2 — OUVERT, sans Anubis, 200 application/json
       https://archiwebture.citedelarchitecture.fr/ark:/43435/<ark>/manifest
   Clés : attribution, related (URL notice), @context (iiif presentation/2),
   @type=sc:Manifest, @id, label (= COTE, ex. "6-C-042"), logo, metadata,
   ligeoReUseProfil, ligeoIsIndexable, service (IIIF Content Search v1),
   sequences[0].canvases[].
   -> 1 canvas par DAO numérisé. Canvas : images[0].resource.service.@id =
   base du service IIIF Image ; resource.@id = URL de téléchargement ;
   thumbnail ; ligeoPermalink ; ligeoRestrictedAccess ; ligeoIsSearchable.
   -> PAS de champ `license` dans le manifeste.
   -> Clés de `metadata` VARIABLES selon le fonds :
        BAH   : Fonds, Légende, Type de document, Description physique, Dimensions
        76 IFA: Contexte, Contenu, Conditionnement, ...
      -> exposer `metadata` brut, ne pas dépendre d'une clé unique.
   -> Un ARK NON NUMÉRISÉ renvoie, sur cette même URL, 200 text/html = la page
      de notice (pas de JSON). Détecter : content-type + absence de "sc:Manifest".
   Échantillons testés OK : 725077 (BAH 6-C-042), 725081, 725082, 725091,
   1026780.1026781 (76 IFA 2907/42).

2) IIIF Image API v3 — OUVERT, sans Anubis
       <service>/info.json                       -> 200 JSON (image/3, width, height, sizes, tiles)
       <service>/full/max/0/default.jpg          -> 200 image/jpeg (pleine taille)
       <service>/square/200,/0/default.jpg       -> 200 image/jpeg (vignette)
   Séparateur DOT (`default.jpg`). info.json peut annoncer un id alternatif
   /iiif/disk2/cache/capa_diffusion/.../FOND.TIF (les deux répondent).
   -> Affichage « hotlink » autorisé techniquement ; on ne copie JAMAIS l'image.

3) RECHERCHE (HTML, découverte seulement) — DERRIÈRE ANUBIS pour le UA bot
       GET /archives/recherche/simple/n:153?RECH_S=<q>&RECH_SELECTOR[0]=archives
       -> redirige vers /archive/resultats/simple/n:153?RECH_S=<q>&...&type=simple
   Onglets : .../resultats/simple/simple_images/n:153 (Images),
             .../simple_archives/n:153 (Archives), .../simple_contenus/n:153
   Par fonds : .../resultats/simple/simple_images/<FONDS>/n:153?...
   Pagination dans le CHEMIN : /page:N, /limit:5|15|20|25|50
   Documents numérisés d'une cote : /archive/resultats/documents?type=documents
                                    &RECH_coteobjet=<COTE>
   Anubis 1.24 (techaro.lol-anubis-auth, /.within.website/x/cmd/anubis/...,
   défi metarefresh difficulté 1) protège TOUT le HTML pour le UA bot :
   recherche, résultats, notices /ark:/43435/<ark>, view:, /archive/recherche/fonds/n:103,
   /sitemap/contenus.xml, /archive/oai, /archive/xhr/xhr_monocleDownload,
   /iiif/search de contenu -> page « Making sure you're not a bot! ».
   Dans le vrai Chrome (parcours visiteur normal) ça passe (titre préfixé 🐴).
   AUCUN contournement : on n'utilise pas le HTML pour les images, et on ne
   résout pas le défi hors navigateur.
   robots.txt (200) : User-agent: * / Crawl-delay: 5 / Disallow: /data/, /img/,
   /archive/*/view:*, /archive/recherche/*?*, /archive/resultats/*?*,
   /cms/redirections/url_redirect/*, /archives/archives/fonds/*/tv:*
   -> les URL de recherche/résultats AVEC query string sont interdites par robots.txt.

4) OAI-PMH — /archive/oai?verb=Identify : tantôt 200 XML OAI 2.0 avec
   <error code="badArgument">Configuration OAI introuvable</error>, tantôt
   200 text/html (défi Anubis). Idem ListMetadataFormats, ListSets,
   ListRecords oai_dc|ead, &config=archives, &set=archives, /archive/oai/1 ;
   /oai, /oai-pmh, /oai/request, /archives/oai -> 404.  -> IMPASSE (comme ANMT 60879).

5) Pas d'API JSON : /api/, /api/v1/, /api/search, /api/oai, /rest/ -> 404 Ligeo.
   /iiif/collection, /iiif/2|3/<ark>/manifest, /manifest/<ark> -> 404.
   /ark:/43435/<ark>.json, ?format=json|mods|dc -> Anubis.
   ligeoReUseProfil.asyncBulkDownloadUrl = /archive/xhr/xhr_monocleDownload
   -> Anubis (et un bulk download serait une copie : exclu de toute façon).
   Sitemap /sitemap/contenus.xml : Anubis, ~6,4 ko de pages statiques seulement.
   Le plan du site ne mentionne ni OAI, ni API, ni IIIF, ni export, ni RSS.

CONTACT OFFICIEL (trouvé sur le site, conditions + mentions légales) :
   centredarchives@citedelarchitecture.fr — formulaire /wform/wform/fill/contact_1/n:148
   Éditeur : Cité de l'architecture et du patrimoine, 1 place du Trocadéro et
   du 11 Novembre, 75116 Paris ; hébergeur Boscop.

DROITS (/n/conditions-de-reproduction-et-de-reutilisation/n:177) :
   la majorité des fonds sont privés -> droits de tiers ; réutilisation seulement
   avec l'autorisation de l'ayant droit, sauf exceptions L.122-5 CPI.
   Réutilisation libre et gratuite UNIQUEMENT si l'auteur est mort depuis > 70 ans.
   Citation OBLIGATOIRE dans tous les cas : cote + intitulé exact du fonds +
   mentions de la fiche du fonds ; exemplaire au Centre si publication imprimée.
   ligeoReUseProfil.content du manifeste renvoie le même texte.

TROU DE COUVERTURE « SOVAC » (constat, 2026-10)
   Recherche Chrome « SOVAC » (onglet Archives) : 4 réponses dans 1 inventaire
   = 2 notices (doublons) ; onglet Images : 0 ; « pas de document numérisé ».
   - BAH-12-1930-41398 « Bâtiment pour la SOVAC, rue Newton, Paris 16e » (1930)
     ARK 43435/789942 — auteur Wybo Georges (1880-1943) ; commanditaire SOVAC
     (Société pour le développement de la vente à crédit) ; SGCBA ; BET BAH ;
     12 rue Newton, Paris 16e ; note « ce projet doit dater de 1930 ».
   - 76 IFA 2302/10 « Terrasse, n.d. (n° d'affaire 105580): écrit. »
     ARK 43435/637297.789944.
   -> AUCUNE numérisation (manifeste = page de notice HTML ; documents?RECH_coteobjet
      renvoie « Il n'y a pas de document numérisé pour ce projet. »).
   -> Le trou SOVAC n'est donc PAS comblé par des images CAPA.
   FranceArchives : WAF JS pour HTTP simple (inutilisable par connecteur) ;
   dans Chrome la recherche « SOVAC » donne 73 résultats ; « Voir sur le site
   d'origine » pointe vers archiwebture ARK 789942.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://archiwebture.citedelarchitecture.fr"
ARK_NAAN = "43435"
ROBOTS_CRAWL_DELAY = 5
UA = ("mnemosyne-research-bot/1.0 "
      "(+https://github.com/Antonio-Faure/mnemosyne)")

CONTACT_EMAIL = "centredarchives@citedelarchitecture.fr"
CONTACT_FORM_URL = f"{BASE}/wform/wform/fill/contact_1/n:148"
CONDITIONS_URL = f"{BASE}/n/conditions-de-reproduction-et-de-reutilisation/n:177"
MENTIONS_URL = f"{BASE}/n/mentions-legales/n:78"

SEARCH_URL = f"{BASE}/archives/recherche/simple/n:153"
RESULTS_URL = f"{BASE}/archive/resultats/simple/n:153"
IMAGES_TAB_URL = f"{BASE}/archive/resultats/simple/simple_images/n:153"
DOCS_BY_COTE_URL = f"{BASE}/archive/resultats/documents"
OAI_URL = f"{BASE}/archive/oai"
SITEMAP_URL = f"{BASE}/sitemap/contenus.xml"
XHR_DOWNLOAD_URL = f"{BASE}/archive/xhr/xhr_monocleDownload"

MANIFEST_TMPL = f"{BASE}/ark:/{ARK_NAAN}/{{ark}}/manifest"
NOTICE_TMPL = f"{BASE}/ark:/{ARK_NAAN}/{{ark}}"
CONTENT_SEARCH_TMPL = f"{BASE}/ark:/{ARK_NAAN}/{{ark}}/iiif/search"

# Mots-clés Anubis (page de défi) — page HTML, jamais un résultat.
_ANUBIS_MARKERS = (
    "making sure you're not a bot",
    "techaro.lol-anubis",
    "/.within.website/",
    "anubis_challenge",
    "anubis-auth",
)

RIGHTS_VERDICT = "restricted"
RIGHTS_SUMMARY = (
    "Fonds majoritairement privés : droits de tiers ; réutilisation seulement "
    "avec l'autorisation de l'ayant droit (réutilisation libre uniquement si "
    "l'auteur est mort depuis plus de 70 ans). Citation obligatoire : cote + "
    "intitulé exact du fonds + mentions de la fiche du fonds. "
    "-> affichage des métadonnées + vignettes/lien IIIF, aucune copie, "
    "aucun hébergement, aucune redistribution."
)

# Clés de metadata observées (elles varient selon le fonds).
META_KEYS_BAH = ("Fonds", "Légende", "Type de document", "Description physique", "Dimensions")
META_KEYS_IFA = ("Contexte", "Contenu", "Conditionnement")

# Constat SOVAC — 2 notices, 0 document numérisé.
SOVAC = {
    "query": "SOVAC",
    "archives_hits": 4,          # 2 notices x 2 (doublons d'affichage)
    "notices": 2,
    "images_hits": 0,
    "digitised": False,
    "records": [
        {
            "cote": "BAH-12-1930-41398",
            "ark": "789942",
            "title": "Bâtiment pour la SOVAC, rue Newton, Paris 16e",
            "date": "1930",
            "fonds": "Bétons armés Hennebique (BAH) : bureau technique central "
                     "> Etudes et réalisations en France : Paris",
            "people": ["Wybo Georges (1880-1943), architecte"],
            "corporate": ["SOVAC (Société pour le développement de la vente à crédit)",
                          "SGCBA (Société générale de constructions en béton armé "
                          "et de travaux spéciaux en ciment, anciens établissements Dumesnil)",
                          "Bétons armés Hennebique (BAH) : bureau technique central"],
            "place": "12 rue Newton, Paris 16e",
            "note": "chemise du dossier sans date ; par son numéro d'affaire, "
                    "ce projet doit dater de 1930",
            "digitised": False,
        },
        {
            "cote": "76 IFA 2302/10",
            "ark": "637297.789944",
            "title": "Terrasse, n.d. (n° d'affaire: 105580): écrit.",
            "date": "n.d.",
            "fonds": "Bétons armés Hennebique (BAH) > Bâtiment pour la SOVAC, "
                     "rue Newton, Paris 16e > Ecrits et plans pliés",
            "digitised": False,
        },
    ],
}


# --------------------------------------------------------------------------
# URL builders
# --------------------------------------------------------------------------
def normalize_ark(value):
    """'43435/789942', 'ark:/43435/789942', URL -> '789942'."""
    s = str(value).strip()
    s = s.split("?")[0].split("#")[0].rstrip("/")
    m = re.search(rf"ark:/{ARK_NAAN}/(.+)$", s)
    if m:
        return m.group(1)
    if s.startswith(ARK_NAAN + "/"):
        return s[len(ARK_NAAN) + 1:]
    return s


def ark_from_url(url):
    """Extrait l'ARK d'une URL archiwebture, sinon None."""
    m = re.search(rf"/ark:/{ARK_NAAN}/([0-9][0-9.]*)", str(url))
    return m.group(1) if m else None


def manifest_url(ark):
    return MANIFEST_TMPL.format(ark=normalize_ark(ark))


def notice_url(ark):
    return NOTICE_TMPL.format(ark=normalize_ark(ark))


def content_search_url(ark, q):
    return CONTENT_SEARCH_TMPL.format(ark=normalize_ark(ark)) + "?q=" + urllib.parse.quote(q)


def image_info_url(service_id):
    return service_id.rstrip("/") + "/info.json"


def image_url(service_id, size="max"):
    """size: 'max' (pleine taille), 'square/200,', '!400,400', 'pct:25'..."""
    return f"{service_id.rstrip('/')}/{size}/0/default.jpg"


def thumb_url(service_id, px=200):
    return image_url(service_id, f"square/{px},")


# --------------------------------------------------------------------------
# HTTP (lecture seule)
# --------------------------------------------------------------------------
def fetch(url, timeout=30, accept="application/json, text/html;q=0.9, */*;q=0.1"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return {"status": r.status,
                    "content_type": r.headers.get("Content-Type", ""),
                    "body": r.read().decode("utf-8", "replace")}
    except urllib.error.HTTPError as e:
        return {"status": e.code,
                "content_type": e.headers.get("Content-Type", ""),
                "body": e.read().decode("utf-8", "replace")}
    except Exception as e:  # réseau, timeout
        return {"status": 0, "content_type": "", "body": "", "error": str(e)}


def is_anubis(text):
    """Vrai si le corps est la page de défi Anubis (jamais un résultat)."""
    low = (text or "").lower()
    return any(m in low for m in _ANUBIS_MARKERS)


def classify_oai(body):
    """'oai_error' | 'anubis' | 'other' — l'OAI est une impasse dans tous les cas."""
    if "configuration oai introuvable" in (body or "").lower():
        return "oai_error"
    if is_anubis(body):
        return "anubis"
    return "other"


# --------------------------------------------------------------------------
# Manifeste IIIF v2 -> enregistrement normalisé
# --------------------------------------------------------------------------
def _meta_map(metadata):
    out = {}
    for m in metadata or []:
        label = (m.get("label") or "").strip()
        val = m.get("value")
        if isinstance(val, list):
            val = " ; ".join(str(v) for v in val)
        if label:
            out[label] = (val or "").strip() if isinstance(val, str) else val
    return out


def parse_manifest(man):
    """Manifeste IIIF v2 (dict) -> dict normalisé (métadonnées + canvases)."""
    meta = _meta_map(man.get("metadata"))
    canvases = []
    for seq in man.get("sequences") or []:
        for i, c in enumerate(seq.get("canvases") or []):
            imgs = c.get("images") or []
            svc = None
            if imgs:
                res = imgs[0].get("resource") or {}
                svc = ((res.get("service") or {}) or {}).get("@id")
            canvases.append({
                "index": i,
                "label": c.get("label"),
                "canvas_id": c.get("@id"),
                "service_id": svc,
                "info_url": image_info_url(svc) if svc else None,
                "image_url": image_url(svc, "max") if svc else None,
                "thumb_url": thumb_url(svc) if svc else None,
                "width": c.get("width"),
                "height": c.get("height"),
                "permalink": c.get("ligeoPermalink"),
                "restricted": c.get("ligeoRestrictedAccess"),
                "searchable": c.get("ligeoIsSearchable"),
            })
    ark = ark_from_url(man.get("@id") or "")
    return {
        "ark": ark,
        "cote": man.get("label"),
        "attribution": man.get("attribution"),
        "related": man.get("related"),
        "notice_url": notice_url(ark) if ark else None,
        "manifest_url": man.get("@id"),
        "license": man.get("license"),           # absent en pratique
        "metadata": meta,
        # raccourcis pratiques (None si la clé n'existe pas dans ce fonds)
        "fonds": meta.get("Fonds"),
        "legende": meta.get("Légende"),
        "type_document": meta.get("Type de document"),
        "description_physique": meta.get("Description physique"),
        "dimensions": meta.get("Dimensions"),
        "contexte": meta.get("Contexte"),
        "contenu": meta.get("Contenu"),
        "conditionnement": meta.get("Conditionnement"),
        "services": man.get("service"),
        "reuse_profile": man.get("ligeoReUseProfil"),
        "is_indexable": man.get("ligeoIsIndexable"),
        "canvases": canvases,
        "n_images": len(canvases),
    }


def fetch_manifest(ark, timeout=30):
    """Récupère et parse le manifeste. Gère ARK non numérisé + Anubis.

    Retourne {"ok": bool, "status": int, "kind": "manifest"|"notice_html"|
    "anubis"|"other", "record": dict|None, "url": str}.
    """
    url = manifest_url(ark)
    r = fetch(url, timeout=timeout)
    body = r.get("body") or ""
    ct = (r.get("content_type") or "").lower()
    if r["status"] == 200 and "json" in ct and "sc:Manifest" in body:
        try:
            man = json.loads(body)
        except ValueError:
            return {"ok": False, "status": r["status"], "kind": "other",
                    "record": None, "url": url}
        return {"ok": True, "status": 200, "kind": "manifest",
                "record": parse_manifest(man), "url": url}
    if is_anubis(body):
        return {"ok": False, "status": r["status"], "kind": "anubis",
                "record": None, "url": url}
    if "html" in ct:
        return {"ok": False, "status": r["status"], "kind": "notice_html",
                "record": None, "url": url}
    return {"ok": False, "status": r["status"], "kind": "other",
            "record": None, "url": url}


def parse_info_json(info):
    return {
        "id": info.get("id"),
        "width": info.get("width"),
        "height": info.get("height"),
        "sizes": [s.get("width") for s in (info.get("sizes") or [])],
        "context": info.get("@context") or info.get("context"),
    }


# --------------------------------------------------------------------------
# Découverte (HTML — Anubis pour le UA bot, query string interdite robots.txt)
# --------------------------------------------------------------------------
_ARK_RE = re.compile(rf"/ark:/{ARK_NAAN}/([0-9][0-9.]*)")


def arks_from_html(html):
    """ARKs cités dans une page (résultats de recherche, notice). Dédupliqués."""
    seen, out = set(), []
    for a in _ARK_RE.findall(html or ""):
        if a not in seen:
            seen.add(a)
            out.append(a)
    return out


def is_bot_blocked(html):
    """Alias lisible : la page est-elle un défi Anubis ?"""
    return is_anubis(html)


# --------------------------------------------------------------------------
# Auto-test rapide : python3 -c "import capa_cite_architecture as c; print(c.selftest())"
# --------------------------------------------------------------------------
def selftest():
    out = {}
    # 1) manifeste d'un ARK numérisé connu (BAH, 6-C-042)
    m = fetch_manifest("725077")
    out["manifest_725077"] = {
        "ok": m["ok"], "kind": m["kind"], "cote": (m["record"] or {}).get("cote"),
        "n_images": (m["record"] or {}).get("n_images"),
        "service_id": ((m["record"] or {}).get("canvases") or [{}])[0].get("service_id"),
    }
    # 2) info.json du service image
    svc = out["manifest_725077"]["service_id"]
    if svc:
        r = fetch(image_info_url(svc))
        try:
            out["info_json"] = parse_info_json(json.loads(r["body"]))
        except Exception as e:
            out["info_json"] = {"status": r["status"], "error": str(e)}
    # 3) ARK SOVAC non numérisé -> doit renvoyer notice_html (pas un manifeste)
    s = fetch_manifest(SOVAC["records"][0]["ark"])
    out["sovac_789942"] = {"ok": s["ok"], "kind": s["kind"], "status": s["status"]}
    # 4) OAI : impasse (erreur OAI ou défi Anubis)
    r = fetch(OAI_URL + "?verb=Identify")
    out["oai"] = {"status": r["status"], "kind": classify_oai(r["body"])}
    return out


if __name__ == "__main__":
    print(json.dumps(selftest(), ensure_ascii=False, indent=2))
