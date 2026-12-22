"""Faits du Chercheur et de la Veille pour le Stratège (branchement du 22/12/2026).

Avant : le Stratège confrontait la flotte aux 20 principes des maîtres sans voir ni les
hypothèses testées par le Chercheur ni les pistes repérées par la Veille. Ses propositions
ignoraient donc les deux agents les plus récents.

Règle de gouvernance (la leçon du Chercheur) : un LLM qui commente tout librement finit par
trouver des motifs dans le bruit. Le Stratège ne peut donc s'appuyer que sur :
  - un résultat du Chercheur dont le verdict est « VALIDÉE EN VIRTUEL » ;
  - ou une hypothèse NOUVELLE, énoncée avec ses critères avant tout test, à pré-inscrire
    dans le Chercheur (jamais présentée comme un résultat).
Les articles de la Veille sont des pistes de lecture, jamais une preuve.

Fonctions pures (lecture de fichiers JSON, aucune écriture, aucun appel réseau).
"""
import json


def _charger(fichier):
    try:
        with open(fichier, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def faits_chercheur(fichier="chercheur_rapport.json"):
    """Hypothèses testées, verdicts et edge net. None si le Chercheur n'a jamais tourné."""
    rap = _charger(fichier)
    if not isinstance(rap, dict) or not rap.get("resultats"):
        return None
    res = [r for r in rap["resultats"] if isinstance(r, dict)]
    comptes = {}
    for r in res:
        v = r.get("verdict", "?")
        comptes[v] = comptes.get(v, 0) + 1
    return {
        "date": rap.get("date"),
        "n_jours_historique": rap.get("n_jours_historique"),
        "n_variantes_testees": rap.get("n_variantes"),
        "seuil_corrige": rap.get("alpha_corrige"),
        "verdicts": comptes,
        "hypotheses": [
            {"id": r.get("id"), "titre": r.get("titre"), "verdict": r.get("verdict"),
             "edge_net_pt": r.get("edge_net"), "n_obs": r.get("n_obs")}
            for r in res],
        "validees_en_virtuel": [r.get("id") for r in res if r.get("verdict") == "VALIDÉE EN VIRTUEL"],
    }


def faits_veille(fichier="veille_rapport.json", max_pistes=3):
    """Les meilleures pistes de lecture de la semaine (titre, score, mots-clés), sans les extraits."""
    rap = _charger(fichier)
    if not isinstance(rap, dict) or not rap.get("date"):
        return None
    top = [t for t in (rap.get("top") or []) if isinstance(t, dict)][:max_pistes]
    return {
        "date": rap.get("date"),
        "nb_articles_lus": rap.get("nb_articles"),
        "pistes": [
            {"titre": t.get("titre"), "score": t.get("score"), "mots_cles": t.get("hits"),
             "deja_tranche": bool(t.get("deja_tranche"))}
            for t in top],
        "ecartes_hors_portee": rap.get("ecartes_hors_portee"),
        "nb_depots_13f": len(rap.get("depots_13f") or []),
        "statut": "PISTES DE LECTURE, JAMAIS UNE PREUVE (aucune n'a été testée)",
    }


def nature_portefeuilles():
    """Mise à jour du 22/12 : l'ancien texte disait « tout virtuel », ce qui est faux depuis
    que l'assurance vie est suivie comme argent réel."""
    return ("ARGENT RÉEL : uniquement l'assurance vie (environ 300 euros, 70 % ETF monde, 30 % fonds euros, "
            "50 euros par mois, gérée par Arnaud) et un PEA vide (10 euros). Décision du 22/12 : l'argent réel "
            "reste en World passif, sans signal d'agent. TOUT LE RESTE EST VIRTUEL (cœur Dual Momentum, "
            "satellite, Risk Engine, Crypto DM, ETF facteur) : c'est un laboratoire d'apprentissage. "
            "Aucun agent n'engage d'argent réel.")
