#!/usr/bin/env python3
"""
Agent Chercheur : la version sérieuse de « se remettre en question » (créé le 22/12/2026).

Pourquoi lui et pas un agent qui règle ses paramètres tout seul : sur un historique court
et bruité, un auto-réglage apprend le bruit (testé et échoué : walk-forward crypto, score
auto-pondéré). Le Chercheur fait l'inverse : il teste des HYPOTHÈSES écrites à l'avance,
avec des critères fixés AVANT de voir les chiffres, et il ne change JAMAIS la production
tout seul. Il propose, Arnaud décide.

Règles de rigueur (toutes codées ici) :
  1. Chaque hypothèse (HYPOTHESES) porte ses critères, datés de sa pré-inscription.
  2. Frais réels déduits (1 point par aller-retour) et rendement mesuré contre l'univers du
     MÊME JOUR (sinon on prend la hausse du marché pour un talent).
  3. Plus on teste de variantes, plus il faut être exigeant : le seuil de confiance est
     divisé par le nombre de variantes définies (correction de Bonferroni).
  4. Observations qui se chevauchent : bootstrap par blocs de jours (longueur = horizon).
  5. Une hypothèse n'est retestée que quand ses données ont grandi de 50 % (pas de
     regard répété qui finit toujours par trouver un faux gagnant).
  6. Pas assez de données = verdict « DONNÉES INSUFFISANTES », jamais un chiffre forcé.

Sorties : chercheur_registre.json (journal permanent de toutes les évaluations) et
chercheur_rapport.json (dernier état, repris dans le bilan du dimanche). Aucun mail.
Cadence : samedi 8h, après l'Évaluateur (7h35).
"""

import datetime
import json
import os
import random

import yfinance as yf

from marche_config import CAC40
import chercheur_historique as hist

FICHIER_PERFORMANCE = "performance.json"
FICHIER_REGISTRE    = "chercheur_registre.json"
FICHIER_RAPPORT     = "chercheur_rapport.json"

FRAIS_ALLER_RETOUR  = 1.0     # points de %, 0,5 % par côté (plafond légal PEA)
ALPHA_GLOBAL        = 0.05
N_BOOTSTRAP         = 2000
CROISSANCE_RETEST   = 1.5     # une hypothèse n'est retestée que si n_jours a grandi de 50 %
HORIZONS            = [5, 10, 20]
GRAINE              = 2026    # résultats reproductibles


# ─── HYPOTHÈSES (pré-inscrites le 22/12/2026, avant tout résultat) ────────────
# type "forward"  : test chiffré sur l'historique des recommandations
# type "attente"  : pas assez de données aujourd'hui, évaluation descriptive automatique
# Ajouter une variante augmente N et durcit donc le seuil de TOUTES les autres : c'est voulu.

CRITERES_STANDARD = {"n_jours_min": 30, "n_obs_min": 100, "edge_net_min": 0.30}

HYPOTHESES = [
    {
        "id": "H1a", "type": "forward", "selection": "rsi_survente", "horizon": 10,
        "titre": "RSI en survente (<30), gardé 10 jours",
        "question": ("Le rebond après une survente existe à 5 jours (+1,22 pt brut) mais les frais le mangent. "
                     "Tenir 10 jours au lieu de 5 dilue-t-il assez les frais pour rester positif ?"),
        "criteres": CRITERES_STANDARD, "pre_enregistre": "2026-12-22",
    },
    {
        "id": "H1b", "type": "forward", "selection": "rsi_survente", "horizon": 20,
        "titre": "RSI en survente (<30), gardé 20 jours",
        "question": "Même idée que H1a, en tenant 20 jours (un seul aller-retour de frais pour un gain potentiellement plus grand).",
        "criteres": CRITERES_STANDARD, "pre_enregistre": "2026-12-22",
    },
    {
        "id": "H2a", "type": "forward", "selection": "top3_acheter", "horizon": 5,
        "titre": "Seulement les 3 meilleurs ACHETER du jour, gardés 5 jours",
        "question": ("Tous les ACHETER ensemble font -1,00 pt net. Concentrer sur les 3 plus hauts scores "
                     "(donc 3 fois moins de frais) change-t-il le verdict ?"),
        "criteres": CRITERES_STANDARD, "pre_enregistre": "2026-12-22",
    },
    {
        "id": "H2b", "type": "forward", "selection": "top3_acheter", "horizon": 10,
        "titre": "Seulement les 3 meilleurs ACHETER du jour, gardés 10 jours",
        "question": "Même idée que H2a, avec 10 jours de détention.",
        "criteres": CRITERES_STANDARD, "pre_enregistre": "2026-12-22",
    },
    # ── Nouvelle philosophie (22/12) : approches LENTES, testées sur l'historique des cours ─────
    # Pré-inscrites AVANT tout résultat : les paramètres ci-dessous sont figés, le test est lancé
    # UNE SEULE FOIS sur les données réelles, sans réglage. Univers = CAC actuel (biais du
    # survivant, signalé dans chaque verdict). Entrée à la clôture du lendemain du signal.
    {
        "id": "H5", "type": "historique", "methode": "basse_vol", "horizon": 21,
        "titre": "Valeurs calmes : les 10 moins volatiles, rééquilibrées chaque mois",
        "question": ("Un portefeuille des 10 valeurs les moins volatiles du CAC (écart-type sur 60 jours), "
                     "rééquilibré tous les 21 jours de bourse, bat-il la moyenne de l'univers APRÈS frais "
                     "(frais seulement sur la part renouvelée) ? Effet documenté : surtout moins de risque, "
                     "pas forcément plus de rendement."),
        "criteres": {"n_mois_min": 60, "edge_net_min": 0.10},   # +0,10 pt par mois, soit environ +1,2 %/an
        "pre_enregistre": "2026-12-22",
    },
    {
        "id": "H6", "type": "historique", "methode": "baisse", "selection": "baisse20", "horizon": 100,
        "titre": "Acheter une valeur tombée de 20 % sous son plus haut annuel, tenir 100 jours",
        "question": ("Version prix seulement de « acheter une bonne entreprise qui a baissé » (la qualité "
                     "ROE/dette n'est pas testable sans regarder l'avenir). Signal : franchissement de -20 % "
                     "sous le plus haut des 252 jours. Détention 100 jours de bourse (environ 5 mois). "
                     "Un événement par valeur tous les 100 jours."),
        "criteres": {"n_jours_min": 60, "n_obs_min": 100, "edge_net_min": 1.0},
        "pre_enregistre": "2026-12-22",
    },
    {
        "id": "H7", "type": "historique", "methode": "saut_volume", "selection": "saut_volume", "horizon": 60,
        "titre": "Forte hausse sur gros volume (proxy de bonne nouvelle), tenir 60 jours",
        "question": ("Après une hausse d'au moins +4 % en une séance sur un volume d'au moins 2 fois la moyenne "
                     "des 20 jours précédents (proxy d'une bonne surprise de résultats : les dates de résultats "
                     "ne sont pas fiables chez Yahoo), la valeur continue-t-elle de surperformer l'univers "
                     "pendant 60 jours de bourse ? Un événement par valeur tous les 60 jours."),
        "criteres": {"n_jours_min": 60, "n_obs_min": 100, "edge_net_min": 1.0},
        "pre_enregistre": "2026-12-22",
    },
    {
        "id": "H3", "type": "attente", "test": "stratege_propositions",
        "titre": "Les propositions du Stratège servent-elles ?",
        "question": ("Personne ne sait combien de ses propositions mensuelles ont été utiles. "
                     "Il faut au moins 6 propositions avec une issue documentée (champ 'issue')."),
        "criteres": {"propositions_min": 6}, "pre_enregistre": "2026-12-22",
    },
    {
        "id": "H4", "type": "attente", "test": "etf_facteur",
        "titre": "ETF Quality/Low Vol Europe contre le satellite et le World",
        "question": ("Le suivi mensuel des ETF facteur ne marche vraiment que depuis le 22/12. "
                     "Comparaison descriptive à partir de 6 points mensuels (trop peu pour une inférence)."),
        "criteres": {"points_min": 6}, "pre_enregistre": "2026-12-22",
    },
]


# ─── DONNÉES ──────────────────────────────────────────────────────────────────

def prix_ok(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x


def charger_json(chemin, defaut=None):
    if not os.path.exists(chemin):
        return defaut
    try:
        with open(chemin, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"  WARN lecture {chemin} : {e}")
        return defaut


def charger_closes():
    closes = {}
    for nom, ticker in CAC40.items():
        try:
            h = yf.Ticker(ticker).history(period="6mo")["Close"].dropna()
            if not h.empty:
                closes[nom] = h
        except Exception as e:
            print(f"  {nom} : cours indisponibles ({e})")
    return closes


def close_apres(serie, date_str, n):
    """Clôture du n-ième jour de bourse strictement après date_str, ou None."""
    dates = [d.strftime("%Y-%m-%d") for d in serie.index]
    apres = [i for i, d in enumerate(dates) if d > date_str]
    if len(apres) < n:
        return None
    return float(serie.iloc[apres[n - 1]])


def construire_observations(historique, closes, horizons=HORIZONS):
    """Une observation par (jour, valeur) avec rendement J+h et excès vs univers du jour."""
    obs = []
    for date, recos in sorted(historique.items()):
        for nom, d in recos.items():
            prix = d.get("prix")
            if not prix_ok(prix) or nom not in closes:
                continue
            rends = {}
            for h in horizons:
                px = close_apres(closes[nom], date, h)
                rends[h] = (px / prix - 1) * 100 if (px and prix_ok(px)) else None
            obs.append({"date": date, "nom": nom, "signal": d.get("signal"),
                        "score": d.get("score", 0), "rsi": d.get("rsi"), "rends": rends})
    # excès : rendement moins la moyenne de TOUT l'univers ce jour-là
    par_jour = {}
    for o in obs:
        for h, r in o["rends"].items():
            if r is not None:
                par_jour.setdefault((o["date"], h), []).append(r)
    moy = {k: sum(v) / len(v) for k, v in par_jour.items()}
    for o in obs:
        o["exces"] = {h: (r - moy[(o["date"], h)] if r is not None else None) for h, r in o["rends"].items()}
    marquer_top3(obs)
    return obs


def marquer_top3(obs, n=3):
    """Marque les n plus hauts scores parmi les ACHETER de chaque jour (égalité : ordre alphabétique)."""
    par_jour = {}
    for o in obs:
        if o["signal"] == "ACHETER":
            par_jour.setdefault(o["date"], []).append(o)
    for o in obs:
        o["top3_acheter"] = False
    for jour, liste in par_jour.items():
        for o in sorted(liste, key=lambda x: (-(x["score"] or 0), x["nom"]))[:n]:
            o["top3_acheter"] = True


SELECTEURS = {
    "rsi_survente": lambda o: prix_ok(o.get("rsi")) and o["rsi"] < 30,
    "top3_acheter": lambda o: bool(o.get("top3_acheter")),
    "baisse20":     lambda o: o.get("tag") == "baisse20",
    "saut_volume":  lambda o: o.get("tag") == "saut_volume",
}


# ─── STATISTIQUES ─────────────────────────────────────────────────────────────

def moyennes_par_jour(obs, selecteur, h, frais=FRAIS_ALLER_RETOUR):
    """[(date, moyenne du rendement excédentaire net de frais ce jour-là, n)], triés par date."""
    jours = {}
    for o in obs:
        e = o["exces"].get(h)
        if e is not None and selecteur(o):
            jours.setdefault(o["date"], []).append(e - frais)
    return [(d, sum(v) / len(v), len(v)) for d, v in sorted(jours.items())]


def bootstrap_blocs(valeurs, longueur_bloc, alpha, n_boot=N_BOOTSTRAP, graine=GRAINE):
    """Intervalle unilatéral (borne basse, borne haute) de la moyenne, par blocs de jours consécutifs."""
    n = len(valeurs)
    if n == 0:
        return None, None
    L = max(1, min(longueur_bloc, n))
    rng = random.Random(graine)
    moyennes = []
    for _ in range(n_boot):
        tirage = []
        while len(tirage) < n:
            debut = rng.randint(0, n - L)
            tirage.extend(valeurs[debut:debut + L])
        tirage = tirage[:n]
        moyennes.append(sum(tirage) / n)
    moyennes.sort()
    bas = moyennes[max(0, int(alpha * n_boot) - 1)]
    haut = moyennes[min(n_boot - 1, int((1 - alpha) * n_boot))]
    return bas, haut


def evaluer_forward(obs, hypo, alpha):
    h = hypo["horizon"]
    crit = hypo["criteres"]
    jours = moyennes_par_jour(obs, SELECTEURS[hypo["selection"]], h)
    n_jours = len(jours)
    n_obs = sum(j[2] for j in jours)
    res = {"n_jours": n_jours, "n_obs": n_obs, "alpha_corrige": round(alpha, 5)}
    if n_jours < crit["n_jours_min"] or n_obs < crit["n_obs_min"]:
        res.update(verdict="DONNÉES INSUFFISANTES",
                   phrase=(f"{n_obs} observations sur {n_jours} jours : il en faut au moins "
                           f"{crit['n_obs_min']} sur {crit['n_jours_min']} jours."))
        return res
    valeurs = [j[1] for j in jours]
    edge_net = sum(valeurs) / n_jours
    bas, haut = bootstrap_blocs(valeurs, h, alpha)
    res.update(edge_net=round(edge_net, 3), edge_brut=round(edge_net + FRAIS_ALLER_RETOUR, 3),
               ic_bas=round(bas, 3), ic_haut=round(haut, 3))
    if edge_net >= crit["edge_net_min"] and bas > 0:
        res.update(verdict="VALIDÉE EN VIRTUEL",
                   phrase=(f"Edge net {edge_net:+.2f} pt par trade (borne basse {bas:+.2f} > 0 à seuil corrigé). "
                           f"Candidate à un suivi en virtuel, jamais en réel sans ton accord."))
    elif edge_net <= 0:
        res.update(verdict="REJETÉE",
                   phrase=f"Edge net {edge_net:+.2f} pt par trade : négatif après frais.")
    else:
        res.update(verdict="NON PROUVÉE",
                   phrase=(f"Edge net {edge_net:+.2f} pt, mais intervalle [{bas:+.2f} ; {haut:+.2f}] : "
                           f"on ne peut pas exclure zéro, ou l'edge est sous le seuil de {crit['edge_net_min']:+.2f} pt."))
    return res


NOTE_SURVIVANT = ("Biais du survivant : l'univers est le CAC actuel (les valeurs sorties de l'indice sont "
                  "absentes), ce qui flatte ce type de stratégie.")


def _verdict_edge(res, edge_net, bas, haut, crit, unite=""):
    """Même grille de verdict que evaluer_forward (VALIDÉE / REJETÉE / NON PROUVÉE)."""
    if edge_net >= crit["edge_net_min"] and bas > 0:
        res.update(verdict="VALIDÉE EN VIRTUEL",
                   phrase=(f"Edge net {edge_net:+.2f} pt{unite} (borne basse {bas:+.2f} > 0 à seuil corrigé). "
                           f"Candidate à un suivi en virtuel, jamais en réel sans ton accord."))
    elif edge_net <= 0:
        res.update(verdict="REJETÉE", phrase=f"Edge net {edge_net:+.2f} pt{unite} : négatif après frais.")
    else:
        res.update(verdict="NON PROUVÉE",
                   phrase=(f"Edge net {edge_net:+.2f} pt{unite}, mais intervalle [{bas:+.2f} ; {haut:+.2f}] : "
                           f"on ne peut pas exclure zéro, ou l'edge est sous le seuil de {crit['edge_net_min']:+.2f} pt."))
    return res


def evaluer_basse_vol(periodes, hypo, alpha):
    crit = hypo["criteres"]
    res = {"n_jours": len(periodes), "n_obs": len(periodes), "alpha_corrige": round(alpha, 5)}
    if len(periodes) < crit["n_mois_min"]:
        res.update(verdict="DONNÉES INSUFFISANTES",
                   phrase=f"{len(periodes)} mois évaluables : il en faut au moins {crit['n_mois_min']}.")
        return res
    valeurs = [p["exces_net"] for p in periodes]
    edge_net = sum(valeurs) / len(valeurs)
    bas, haut = bootstrap_blocs(valeurs, 1, alpha)
    turnover = sum(p["turnover"] for p in periodes) / len(periodes)
    res.update(edge_net=round(edge_net, 3), edge_brut=round(edge_net + FRAIS_ALLER_RETOUR * turnover, 3),
               ic_bas=round(bas, 3), ic_haut=round(haut, 3), turnover_moyen=round(turnover, 3))
    _verdict_edge(res, edge_net, bas, haut, crit, unite=" par mois")
    r_ptf = hist.stats_risque([p["rend_ptf"] for p in periodes])
    r_uni = hist.stats_risque([p["rend_univ"] for p in periodes])
    if r_ptf and r_uni:
        res["risque"] = {"ptf": r_ptf, "univers": r_uni}
        res["phrase"] += (f" Risque (contexte, hors verdict) : volatilité {r_ptf['vol_annualisee_pct']:.1f} % "
                          f"contre {r_uni['vol_annualisee_pct']:.1f} % pour l'univers, pire mois "
                          f"{r_ptf['pire_mois_pct']:+.1f} % contre {r_uni['pire_mois_pct']:+.1f} %. "
                          f"Renouvellement moyen {turnover * 100:.0f} % par mois. {NOTE_SURVIVANT}")
    return res


def evaluer_historique(hypo, donnees, alpha):
    """Test d'une hypothèse « lente » sur l'historique des cours. donnees = (closes, volumes)."""
    closes, volumes = donnees
    if not hist.univers_suffisant(closes):
        return {"verdict": "DONNÉES INSUFFISANTES",
                "phrase": "Historique Yahoo insuffisant (il faut 30 valeurs avec au moins 5 ans de cours).",
                "n_jours": 0, "n_obs": 0}
    debut, fin = closes.index[0].date().isoformat(), closes.index[-1].date().isoformat()
    if hypo["methode"] == "basse_vol":
        res = evaluer_basse_vol(hist.portefeuille_mensuel_basse_vol(closes), hypo, alpha)
    else:
        if hypo["methode"] == "baisse":
            evts = hist.evenements_baisse(closes, seuil=-0.20, fenetre=252, refroidissement=hypo["horizon"])
            obs = hist.observations_evenements(evts, closes, hypo["horizon"], "baisse20")
        else:
            evts = hist.evenements_saut_volume(closes, volumes, saut=0.04, mult_volume=2.0, fenetre_vol=20,
                                               refroidissement=hypo["horizon"])
            obs = hist.observations_evenements(evts, closes, hypo["horizon"], "saut_volume")
        res = evaluer_forward(obs, hypo, alpha)
        if res.get("verdict") != "DONNÉES INSUFFISANTES":
            res["phrase"] += " " + NOTE_SURVIVANT
    res["periode_donnees"] = f"{debut} à {fin}"
    return res


def courbe_horizons(obs, nom_selection):
    """Contexte (non compté comme test) : edge net moyen de la sélection à 5, 10 et 20 jours."""
    sel = SELECTEURS[nom_selection]
    out = {}
    for h in HORIZONS:
        jours = moyennes_par_jour(obs, sel, h)
        out[f"J+{h}"] = {"n_obs": sum(j[2] for j in jours), "n_jours": len(jours),
                         "edge_net": round(sum(j[1] for j in jours) / len(jours), 3) if jours else None}
    return out


# ─── HYPOTHÈSES EN ATTENTE ────────────────────────────────────────────────────

def evaluer_stratege(hypo):
    rap = charger_json("stratege_rapport.json", {}) or {}
    props = rap.get("historique_propositions") or []
    avec_issue = [p for p in props if isinstance(p, dict) and p.get("issue")]
    besoin = hypo["criteres"]["propositions_min"]
    if len(avec_issue) < besoin:
        return {"verdict": "DONNÉES INSUFFISANTES",
                "phrase": (f"{len(props)} propositions enregistrées, {len(avec_issue)} avec une issue documentée "
                           f"(il en faut {besoin}). Aucun agent n'écrit encore ce champ 'issue' : "
                           f"à renseigner avec Arnaud à chaque bilan mensuel.")}
    utiles = [p for p in avec_issue if p["issue"] in ("utile", "faite")]
    return {"verdict": "DESCRIPTIF",
            "phrase": f"{len(utiles)} propositions utiles sur {len(avec_issue)} avec issue documentée."}


def _perf(serie_dates_vals, d0, d1):
    v0 = serie_dates_vals.get(d0)
    v1 = serie_dates_vals.get(d1)
    return (v1 / v0 - 1) * 100 if v0 and v1 else None


def evaluer_etf_facteur(hypo):
    etf = charger_json("etf_facteur_portefeuille.json", {}) or {}
    h = etf.get("historique_valeur") or {}
    besoin = hypo["criteres"]["points_min"]
    dates = sorted(h)
    if len(dates) < besoin:
        derniere = f"{(h[dates[-1]] / etf.get('capital_depart', 10000) - 1) * 100:+.2f} %" if dates else "?"
        return {"verdict": "DONNÉES INSUFFISANTES",
                "phrase": (f"{len(dates)} points mensuels enregistrés (il en faut {besoin}). "
                           f"Dernier rendement cumulé : {derniere}.")}
    sat = (charger_json("portefeuille_virtuel.json", {}) or {}).get("historique_valeur") or {}
    d0, d1 = dates[0], dates[-1]
    sat_d = {d: v for d, v in sat.items() if isinstance(v, (int, float))}
    p_etf = _perf(h, d0, d1)
    p_sat = _perf(sat_d, d0, d1) if d0 in sat_d and d1 in sat_d else None
    txt = f"Du {d0} au {d1} : ETF facteur {p_etf:+.2f} %"
    txt += f", satellite {p_sat:+.2f} %." if p_sat is not None else ", satellite non comparable sur ces dates."
    return {"verdict": "DESCRIPTIF", "phrase": txt + " Trop peu de points pour une conclusion statistique."}


# ─── REGISTRE ET BOUCLE PRINCIPALE ────────────────────────────────────────────

def a_retester(registre_h, n_jours_actuel):
    evals = registre_h.get("evaluations") or []
    if not evals:
        return True
    dernier = evals[-1]
    if dernier.get("verdict") == "DONNÉES INSUFFISANTES":
        return True  # on réessaie à chaque passage tant que le minimum n'est pas atteint
    return n_jours_actuel >= (dernier.get("n_jours") or 0) * CROISSANCE_RETEST


def main():
    now = datetime.datetime.now()
    aujourdhui = now.date().isoformat()
    print(f"=== Agent Chercheur : {aujourdhui} ===")

    historique = (charger_json(FICHIER_PERFORMANCE, {}) or {}).get("historique", {})
    if not historique:
        print("Pas d'historique de recommandations : rien à tester.")
        return
    print(f"{len(historique)} jours de recommandations. Chargement des cours...")
    closes = charger_closes()
    obs = construire_observations(historique, closes)
    print(f"{len(obs)} observations construites.")

    registre = charger_json(FICHIER_REGISTRE, {"cree_le": aujourdhui, "hypotheses": {}}) or {"hypotheses": {}}
    # Toutes les hypothèses chiffrées comptent pour Bonferroni (22/12 : 4 forward + 3 historiques = 7)
    n_variantes = sum(1 for h in HYPOTHESES if h["type"] in ("forward", "historique"))
    alpha = ALPHA_GLOBAL / max(1, n_variantes)
    cache_hist = {}
    registre["n_variantes"] = n_variantes
    registre["alpha_corrige"] = round(alpha, 5)

    lignes, resultats = [], []
    for hypo in HYPOTHESES:
        reg = registre["hypotheses"].setdefault(hypo["id"], {
            "titre": hypo["titre"], "question": hypo["question"], "type": hypo["type"],
            "criteres": hypo["criteres"], "pre_enregistre": hypo["pre_enregistre"], "evaluations": []})
        reg["evaluations"] = reg["evaluations"][-20:]
        try:
            if hypo["type"] == "forward":
                n_jours = len(moyennes_par_jour(obs, SELECTEURS[hypo["selection"]], hypo["horizon"]))
                if not a_retester(reg, n_jours):
                    res = dict(reg["evaluations"][-1], reteste=False)
                else:
                    res = evaluer_forward(obs, hypo, alpha)
                    res.update(date=aujourdhui, reteste=True)
                    reg["evaluations"].append(res)
            elif hypo["type"] == "historique":
                # Anti-regard-répété : évalué UNE fois. Seuls « données insuffisantes » et « erreur »
                # sont réessayés au passage suivant ; pour refaire un test, supprimer son entrée du registre.
                dernier = (reg["evaluations"] or [{}])[-1]
                if dernier and dernier.get("verdict") not in ("DONNÉES INSUFFISANTES", "ERREUR", None):
                    res = dict(dernier, reteste=False)
                else:
                    if "donnees" not in cache_hist:
                        print("  Chargement de l'historique des cours (11 ans)...")
                        cache_hist["donnees"] = hist.charger_historique(CAC40)
                    res = evaluer_historique(hypo, cache_hist["donnees"], alpha)
                    res.update(date=aujourdhui, reteste=True)
                    reg["evaluations"].append(res)
            else:
                res = (evaluer_stratege if hypo["test"] == "stratege_propositions" else evaluer_etf_facteur)(hypo)
                res.update(date=aujourdhui, reteste=True)
                reg["evaluations"] = (reg["evaluations"] + [res])[-12:]
        except Exception as e:
            res = {"verdict": "ERREUR", "phrase": f"{type(e).__name__} : {e}", "date": aujourdhui, "reteste": False}
            print(f"  ERREUR {hypo['id']} : {e}")
        resultats.append({"id": hypo["id"], "titre": hypo["titre"], "verdict": res["verdict"],
                          "phrase": res.get("phrase", ""), "n_obs": res.get("n_obs"),
                          "edge_net": res.get("edge_net")})
        lignes.append(f"{hypo['id']} {res['verdict']} : {hypo['titre']}. {res.get('phrase', '')}")
        print(f"  {lignes[-1]}")

    contexte = {"rsi_survente": courbe_horizons(obs, "rsi_survente"),
                "top3_acheter": courbe_horizons(obs, "top3_acheter")}
    rapport = {"date": aujourdhui, "n_variantes": n_variantes, "alpha_corrige": round(alpha, 5),
               "n_jours_historique": len(historique), "resultats": resultats,
               "contexte_horizons": contexte,
               "regle": ("Le Chercheur ne modifie jamais la production : une hypothèse VALIDÉE EN VIRTUEL "
                         "devient une proposition à Arnaud, à suivre en virtuel avant tout euro réel.")}
    for chemin, contenu in ((FICHIER_REGISTRE, registre), (FICHIER_RAPPORT, rapport)):
        with open(chemin, "w", encoding="utf-8") as f:
            json.dump(contenu, f, ensure_ascii=False, indent=2)
    print("Registre et rapport écrits.")


if __name__ == "__main__":
    main()
