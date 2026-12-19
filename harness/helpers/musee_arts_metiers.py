"""Musée des Arts et Métiers (Cnam) — collections techniques : RÉFÉRENCE.

Statut : BLOCAGE CGU — NE PAS extraire automatiquement sans autorisation écrite.
Découvert par Archivist (agent navigateur, tâche #678). Journal d'outreach :
`musee_arts_metiers_outreach.py`. Ce module ne fait AUCUN réseau.

Contexte : combler le trou de couverture « engrenages à chevrons » de Citroën
(Citroën Hinstin et Cie, 1901). Le portail expose une API JSON parfaite, mais
la CGU interdit l'extraction automatique (§2). Aucun connecteur tant qu'aucune
autorisation écrite n'est accordée.

=====================================================================
1) CE QUE LE PORTAIL EXPOSE (techniquement adapté à notre besoin)
=====================================================================
Hôte front  : https://collections.arts-et-metiers.net   (app React, SPA)
API JSON    : POST https://collections.arts-et-metiers.net/ccProxy.ashx
              (proxy CollectionConnection/CollectiveAccess ; répond en GET :
               ccProxy.ashx/?action=get&command=search&query=<q>&fields=*
                          &responseFormat=json)
Index       : Muam_DataServer.idx ; éditeur "CollectionConnection" ; ~77 542 objets.

Corps POST (JSON) :
    {"action":"get","command":"search",
     "query":"and(recordtype=objects;*=engrenage)",
     "range":"1-20","fields":"*","responseformat":"json",
     "sort":"/record/objectnumber,/record/objectnumber2"}

Syntaxe de requête (CollectionConnection / proche CollectiveAccess) :
    and(recordtype=objects;*=TERME)     plein texte TOUS champs (meilleur rappel)
    and(recordtype=objects;record/title, /record/auteur, /record/objectnumber=TERME)
                                        recherche rapide UI (titre/auteur/n° seuls)
    ...;avecimage=Uniquement avec images        filtre « uniquement avec images »
    and(recordtype=objects;objectnumbersearch=[00675-0000-])   une notice par n°
    and(recordtype=objects;ccobjectid=<id>)     une notice par id interne
  NB : l'opérateur `*~` (tilde) ne marche PAS (0 résultat) ; utiliser `*=`.
  Compteurs vérifiés : *=engrenage 344 (151 avec image), *=engrenages 293,
    *=chevrons 32, *=chevron 13, *=Citroen 100, *=* = 77 542 (total).

Réponse :
    {"records":{"record":[{"metadata":{...},"data":{"record":{...}}}, ...]},
     "request":{"count":"344","firstRequested":"1","lastRequested":"20",...},
     "index":{...}}
  Forme variable : records.record = liste (plusieurs) OU dict unique (un seul).

Champs utiles d'une notice (data.record.*) :
    objectnumber / objectnumbersearch : n° d'inventaire (ex. "00675-0000-")
    title {title, titleshort} ; titleorobjectname : désignation
    creator / creatorname / cartelcreator : auteur(s) + rôle + dates
    datebegin / dateend / dated : date(s)
    medium ; description ; dimensions ; location : matière / description / dims
    image[] {image:"p_....jpg", copyright:"© ...", rank} : fichiers + crédit
    imageurl[] -> IP INTERNE 163.173.128.91 (inutilisable) ; deeplink idem
    ThesTerm[] : thésaurus (thèmes, matériaux, nature, état)

Image publique (vérifiée 200 image/jpeg) :
    https://collections.arts-et-metiers.net/ccImageProxy.ashx
        ?filename=/<image[0].image>&width=<W>&bg=ffffff
    (ex. filename=/p_04395-0000_bi2015_001.jpg&width=1024 -> 124 Ko JPEG)
    « /nondisponible.cci » = pas d'image. Deep-zoom DZI :
    ccImageProxy.ashx?filename=<f>.dzi

Permalien public d'une notice (vérifié) :
    https://collections.arts-et-metiers.net?id=<objectnumber>
    (ex. ?id=04395-0000- )

Preuve de couverture (le trou à combler) — objets réels, ex. :
    00675-0000- « Modèle : Engrenage cylindrique hélicoïdal extérieur à
                 denture en chevrons » (Hooke/White, avant 1814)
    02666-0000- « Modèle : Engrenage hélicoïdal simple et à chevrons »
                 (Piat, 1841)
    03009-0000- « Modèle : Engrenage hélicoïdal à crémaillère, à denture à
                 chevrons » (Piat, 1845)
    04395-0000- « Engrenage de 2 roues à hélice » (1849) — 3 images
                 (crédit « © Musée des arts et métiers-Cnam / Photo M. Favareille »)

=====================================================================
2) POURQUOI ON NE BRANCHE PAS TEL QUEL — CGU DU SITE
=====================================================================
CGU de collections.arts-et-metiers.net, section 3 (texte exact) :
  « la reproduction, la rediffusion, l'exploration ou l'extraction automatique
    par tout moyen de contenus ou données du Site est interdite. De ce fait,
    l'emploi de robots, programmes permettant l'extraction directe de données
    ... demeure strictement interdite. »
=> Un connecteur automatique sur ccProxy = « extraction automatique » =
   violation de la CGU. NE PAS CONTOURNER (ni proxy, ni miroir, ni navigateur
   furtif). Pas de connecteur tant qu'aucune autorisation écrite n'est obtenue.
La CGU (§1.2) autorise la CITATION AVEC source et renvoie vers
  https://collections.arts-et-metiers.net/ ; le copyright figure sous chaque photo.

=====================================================================
3) CONTACTS OFFICIELS (site officiel)
=====================================================================
  musee-doc@cnam.fr    Centre de documentation (documentation.arts-et-metiers.net)
                       -> destinataire de la demande d'accès programmatique.
  musee-photo@cnam.fr  Photothèque (cité dans la CGU) -> canal alternatif.
  musee-resa@cnam.fr   Réservations (hors sujet).
  Formulaire : https://www.arts-et-metiers.net/musee/contacts
               (catégories « Contact Documentation », « Contact photothèque »).

=====================================================================
4) ALTERNATIVE OPEN DATA : POP / JOCONDE — NON SUBSTITUT
=====================================================================
POP (https://api.pop.culture.gouv.fr, open data Etalab) contient des
« maquettes d'instruction » d'engrenage de Clair Alexandre MAIS au musée
Crozatier (Le Puy-en-Velay), PAS au Cnam. Aucun objet du Cnam dans Joconde ->
POP ne comble pas ce trou. Ne pas s'en servir comme substitut.

=====================================================================
5) CE QUI DÉBLOQUE
=====================================================================
  oui (autorisation écrite) -> construire le connecteur ccProxy/ccImageProxy ;
          clé API officielle éventuelle : remember("musee_arts_metiers_api_key").
  550 / adresse morte         -> autre canal vivant ; ne pas réutiliser l'adresse.
  non                         -> marquer failed/archivé (CGU), ne pas insister.
  sans réponse (après relance)-> statut bloqué (CGU).
Détails et statut courant : `musee_arts_metiers_outreach.py`.
"""

BASE_URL = "https://collections.arts-et-metiers.net"


def permalink(objectnumber):
    """Permalien public d'une notice, ex. permalink('04395-0000-')."""
    return f"{BASE_URL}?id={objectnumber}"


def image_proxy_url(filename, width=1024, bg="ffffff"):
    """URL d'image publique (proxy) ; filename = image[0].image de la notice."""
    fn = filename if filename.startswith("/") else "/" + filename
    return f"{BASE_URL}/ccImageProxy.ashx?filename={fn}&width={width}&bg={bg}"


def cgu_blocks_automation():
    """Rappel : la CGU du portail interdit l'extraction automatique (§2)."""
    return True
