"""Musée des Arts et Métiers (Cnam) — journal d'outreach / statut d'autorisation.

Compagnon de `musee_arts_metiers.py` (référence TECHNIQUE : endpoints ccProxy /
ccImageProxy, syntaxe de requête, champs, image proxy, permalien, texte CGU).
Ce fichier-ci ne fait AUCUN réseau : il consigne seulement l'état de la demande
d'accès programmatique.

---------------------------------------------------------------------
STATUT : ⏳ EN ATTENTE DE RÉPONSE — extraction automatique toujours
         interdite par la CGU tant qu'aucune autorisation écrite n'est accordée.
---------------------------------------------------------------------

Contexte (tâche #678) : trou de couverture « engrenages à chevrons » de Citroën.
Le portail collections.arts-et-metiers.net expose une API JSON parfaite
(ccProxy.ashx) MAIS sa CGU (section 3) interdit « l'exploration ou l'extraction
automatique par tout moyen » et « l'emploi de robots, programmes permettant
l'extraction directe de données ». => Aucun connecteur tant qu'aucune autorisation
écrite n'est accordée. (Détails : musee_arts_metiers.py section 2.)

L'alternative open data POP/Joconde (Etalab) a été examinée : elle ne contient
AUCUN objet du Cnam (les maquettes d'engrenage de Clair y sont au musée Crozatier,
Le Puy-en-Velay), donc elle NE comble PAS ce trou.

DEMANDE D'ACCÈS PROGRAMMATIQUE — ENVOYÉE (un seul e-mail, validation opérateur) :
    Date        : 2026-12-08  (validation explicite de l'opérateur : « Valide — envoyer »)
    De          : archivist.mnemosyne@gmail.com
    À (dest.)   : musee-doc@cnam.fr   (Centre de documentation, Cnam)
    Cc          : aucun
    Objet       : Mnemosyne — ajouter les images d'archives du Musée des Arts
                  et Métiers (Cnam) à un moteur de recherche
    Corps       : modèle d'outreach de référence (docs/OUTREACH.md), personnalisé
                  avec des exemples réels du fonds (engrenages à chevrons,
                  engrenage hélicoïdal à crémaillère, modèles de mécanismes).
                  Mentions obligatoires incluses (aucune copie / hébergement /
                  redistribution / revente ; lien POUR-LES-INSTITUTIONS ;
                  Antonio Faure pour un rendez-vous).
    Vérifié     : message présent dans « Messages envoyés » de Gmail ; aucun
                  brouillon résiduel laissé ouvert ; aucun rebond observé à la clôture.
    Question    : accès programmatique oui/non. Si oui -> accès officiel
                  (API/IIIF/OAI-PMH/export) ou autorisation de lire les pages
                  publiques. Si non -> on n'ajoute pas la source, sans insister.

CE QUI DÉBLOQUE (à traiter au prochain run quand un e-mail arrive) :
    - Réponse « oui » de musee-doc@cnam.fr
          -> construire le connecteur sur ccProxy/ccImageProxy (cf.
             musee_arts_metiers.py). Si une clé API officielle est fournie :
             remember("musee_arts_metiers_api_key", "<valeur>").
    - Rebond 550 / adresse morte
          -> chercher un autre canal vivant (musee-photo@cnam.fr, formulaire
             https://www.arts-et-metiers.net/musee/contacts, tutelle Cnam) ;
             ne JAMAIS réutiliser l'adresse rebondie.
    - Réponse « non »
          -> marquer la source failed / archivée (CGU), ne pas insister.
    - Pas de réponse après une relance raisonnable
          -> statut bloqué (CGU) ; NE PAS construire de scraper.

RELANCE : une seule relance autorisée, après un délai raisonnable (jamais de spam).
"""

RECIPIENT = "musee-doc@cnam.fr"
SENT_DATE = "2026-12-08"
SUBJECT = ("Mnemosyne — ajouter les images d'archives du Musée des Arts et Métiers (Cnam) "
           "à un moteur de recherche")
STATUS = "envoye_en_attente_reponse"


def status():
    """État factuel de la démarche d'accès (aucun réseau)."""
    return {
        "source": "musee_arts_metiers",
        "status": STATUS,
        "sent_to": RECIPIENT,
        "sent_date": SENT_DATE,
        "subject": SUBJECT,
        "cgu_blocks_automation": True,
        "next_if_yes": "construire le connecteur (ccProxy/ccImageProxy) après autorisation écrite",
        "next_if_550": "chercher un autre canal vivant ; ne pas réutiliser l'adresse",
        "next_if_no": "marquer failed (CGU), ne pas insister",
    }
