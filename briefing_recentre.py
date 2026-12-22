"""Briefing de 7h recentré (décision d'Arnaud, 22/12/2026).

Avant : un texte rédigé par l'API Claude avec des signaux ACHETER / ÉVITER / SURVEILLER sur
le CAC 40 et un tableau de positions virtuelles, alors que le système a prouvé que ces
signaux perdent net de frais (edge net -1,00 pt, IC nul, pivot du 23/08).
Maintenant : ce qui compte pour la vraie décision. Texte déterministe, sans appel API.

Le mail contient, dans l'ordre : plan krach (si palier atteint), assurance vie (argent réel),
résultats des géants du World (si nouveau), cœur Dual Momentum (virtuel), puis ce court texte
et une ligne de labo. La collecte des signaux, le scoring et performance.json CONTINUENT :
l'Évaluateur et le Chercheur s'en nourrissent. Seul ce qu'on t'envoie change.
"""
import json
import os


def _charger(chemin):
    if not os.path.exists(chemin):
        return None
    try:
        with open(chemin, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _fr(x, nd=1):
    """Nombre au format français (virgule), avec signe."""
    return f"{x:+.{nd}f}".replace(".", ",")


def _milliers(x):
    """12345.6 -> '12 346' (espace insécable fin évité : simple espace, lisible partout)."""
    return f"{x:,.0f}".replace(",", " ")


def generer_briefing_recentre(cac_cours, cac_var, macro, etat_krach):
    """Markdown court (compris par markdown_vers_html et la PWA). Information, jamais un signal."""
    lignes = ["**Marchés ce matin** (information, pas un signal)", ""]

    if cac_cours:
        var = f" ({_fr(cac_var, 2)} %)" if cac_var is not None else ""
        lignes.append(f"- CAC 40 : {_milliers(cac_cours)} points{var}")

    if etat_krach:
        dd = etat_krach.get("drawdown_pct")
        dh = etat_krach.get("date_plus_haut", "")
        date_fr = f"{dh[8:10]}/{dh[5:7]}" if len(dh) >= 10 else "?"
        if etat_krach.get("suspect"):
            lignes.append("- World : cours du jour douteux chez Yahoo, baisse depuis le plus haut non évaluée aujourd'hui.")
        elif etat_krach.get("palier"):
            lignes.append(f"- World : **{_fr(dd)} %** sous son plus haut du {date_fr}. "
                          f"Palier du plan krach atteint, voir le bloc orange ci-dessus.")
        elif dd is not None:
            lignes.append(f"- World : {_fr(dd)} % sous son plus haut du {date_fr}. "
                          f"Plan krach : rien à faire (premier palier à -10 %).")
    else:
        lignes.append("- World : écart au plus haut indisponible ce matin.")

    alertes = [a for a in ((macro or {}).get("alerte_macro") or []) if a]
    if alertes:
        lignes.append("- Alertes de contexte : " + " ; ".join(str(a) for a in alertes))

    lignes += ["", "Ton argent réel, le cœur Dual Momentum (virtuel) et les résultats des géants du World "
                   "sont dans les blocs au-dessus de ce texte. Le plan : World passif, versements réguliers, "
                   "je ne vends jamais à cause d'une baisse."]
    return "\n".join(lignes)


def generer_ligne_labo(pf_data):
    """Une ligne de labo à la place du tableau des positions virtuelles (qui restent calculées)."""
    try:
        hist = (pf_data or {}).get("historique_valeur") or {}
        valeurs = [v for _, v in sorted(hist.items()) if isinstance(v, (int, float)) and v == v]
        sat = (f"satellite virtuel {_milliers(valeurs[-1])} € ({_fr((valeurs[-1] / 10000 - 1) * 100)} %)"
               if valeurs else "satellite virtuel indisponible")
        ev = (_charger("evaluateur_rapport.json") or {}).get("fenetre_propre") or {}
        edge = ev.get("edge_net_j5")
        txt_edge = f", edge net des signaux {_fr(edge, 2)} pt" if edge is not None else ""
        return ("<p style='margin:0;font-size:12px;color:#888;'>Labo (100 % virtuel, rien à suivre) : "
                f"{sat}{txt_edge}. Le détail est dans le bilan du dimanche.</p>")
    except Exception:
        return ""


def resume_sujet(etat_krach):
    """Fragment d'objet du mail : argent réel et World contre son plus haut."""
    morceaux = []
    av = _charger("assurance_vie.json") or {}
    if isinstance(av.get("valeur_actuelle"), (int, float)):
        morceaux.append(f"Assurance vie {av['valeur_actuelle']:.2f} €".replace(".", ","))
    if etat_krach and not etat_krach.get("suspect") and etat_krach.get("drawdown_pct") is not None:
        morceaux.append(f"World {_fr(etat_krach['drawdown_pct'])} % du plus haut")
    return " | ".join(morceaux)
