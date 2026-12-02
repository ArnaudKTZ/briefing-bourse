#!/usr/bin/env python3
"""
Agent Évaluateur — la mesure multi-horizons honnête.

Problème résolu : la "précision" historique (hit-rate binaire à J+1 vs un
hasard supposé à 50%) juge mal des signaux techniques multi-jours. Si le CAC
monte 55% des jours, un ACHETER aveugle "réussit" 55% du temps : le vrai
benchmark n'est pas 50%, c'est le marché lui-même.

Ce que mesure cet agent, à partir de performance.json (90 jours de recos
horodatées avec prix d'entrée à 7h) :
  - Rendement moyen des ACHETER à J+1 / J+3 / J+5 / J+10 (clôtures réelles)
  - Comparé au rendement moyen de TOUT l'univers CAC 40 le même jour
    (= le edge réel, en points)
  - Idem pour les ÉVITER (on veut qu'ils fassent PIRE que l'univers)
  - Découpage par bucket de score (65-74 / 75-84 / 85+) : le score
    discrimine-t-il vraiment ?
  - IC de Spearman à J+5 : corrélation de rang entre le score du jour et le
    rendement forward, en coupe transversale quotidienne (~39 valeurs/jour),
    puis moyenné. LA mesure de pouvoir de classement, plus robuste que les
    buckets. Repères : ~0 aucun pouvoir, 0.03 faible, 0.05+ exploitable
    (avant frais). Ajouté le 05/07 (veille : benchmark CLQT des agents LLM)
  - Ventilation par régime de marché (CAC au-dessus / en dessous de sa MM200) :
    un signal nul en moyenne peut être utile dans un seul régime. Ajouté le
    05/07 (veille : évaluations conditionnelles au régime)
  - Ventilation par contexte de choc (reco émise au lendemain d'une variation
    CAC >= 2%) : la MM200 ne bascule pas sur un choc ponctuel, ce marqueur
    isole la performance des signaux les jours de stress. Ajouté le 09/07
    (choc Iran du 08/07 : première fenêtre de mesure en régime stressé)
  - Edge NET de frais des ACHETER : edge brut moins le péage d'un aller-retour
    (1% : 0.5% par côté Boursobank, aligné sur Shadow et le scoring). C'est le
    chiffre qui compte pour un usage réel ; le verdict s'exprime en net. Les
    ÉVITER restent bruts : ne pas acheter ne coûte rien. Ajouté le 13/07

Rétroactif : évalue tout l'historique disponible à chaque run, pas besoin
d'attendre. Tourne 1x/semaine (samedi matin). Pas d'appel API payant.
Sert de base au bilan du 22/07 et aux décisions du 02/08 (alertes, poids
News/Espion, budget satellite : IC significatif et edge net de frais, sinon
budget symbolique ou zéro).
"""

import datetime
import json
import os
import smtplib
import zoneinfo
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

import pandas as pd
import yfinance as yf

from marche_config import CAC40

TZ_PARIS = zoneinfo.ZoneInfo("Europe/Paris")

ZOHO_EMAIL    = os.environ.get("ZOHO_EMAIL", "Arnaud.kuntz@zoho.eu")
ZOHO_PASSWORD = os.environ.get("ZOHO_PASSWORD", "")
ZOHO_SMTP     = "smtp.zoho.eu"
ZOHO_PORT     = 587
# Rapports de mesure : destinataires fixes zoho uniquement
# (décision Arnaud 02/07, indépendant du secret DESTINATAIRES_HEBDO).
DESTINATAIRES = ["Arnaud.kuntz@zoho.eu"]

FICHIER_PERFORMANCE = "performance.json"
FICHIER_RAPPORT     = "evaluateur_rapport.json"

HORIZONS = [1, 3, 5, 10]
BUCKETS  = [(85, 100, "85+"), (75, 84, "75-84"), (65, 74, "65-74")]

SEUIL_CHOC = 2.0  # variation quotidienne du CAC (en %, valeur absolue) qui marque un choc

# Péage d'un aller-retour : 0.5% par côté (Boursobank), mêmes taux que
# FRAIS_TAUX dans agent_shadow.py et scoring_intraday.py. Appliqué aux
# ACHETER uniquement (suivre un ÉVITER = ne pas acheter = gratuit).
FRAIS_ALLER_RETOUR = 1.0  # en points de %

# Fenêtre "données propres" : avant le 02/07, les trades intraday n'étaient
# jamais persistés et les stats étaient empoisonnées (audit du 02/07). Les
# critères FIGÉS du bilan du 22/07 (ECHEANCES.md, posés le 13/07) se jugent
# exclusivement sur les recos émises à partir de cette date.
DATE_DONNEES_PROPRES = "2026-07-02"


def prix_ok(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x


def charger_historique():
    if not os.path.exists(FICHIER_PERFORMANCE):
        return {}
    with open(FICHIER_PERFORMANCE, "r", encoding="utf-8") as f:
        return json.load(f).get("historique", {})


def charger_closes():
    """Une série de clôtures par valeur (6 mois couvre les 90 jours d'historique + J+10)."""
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


def rendements_forward(historique, closes):
    """Pour chaque reco de chaque jour : rendement % entre le prix stocké à 7h
    et la clôture de J+N. Retourne une liste plate d'observations."""
    obs = []
    for date, recos in sorted(historique.items()):
        for nom, d in recos.items():
            prix = d.get("prix")
            if not prix_ok(prix) or nom not in closes:
                continue
            rends = {}
            for h in HORIZONS:
                px = close_apres(closes[nom], date, h)
                rends[h] = round((px / prix - 1) * 100, 2) if (px and prix_ok(px)) else None
            obs.append({
                "date":         date,
                "nom":          nom,
                "signal":       d.get("signal", "SURVEILLER"),
                "score":        d.get("score", 50),
                "rends":        rends,
                # Champs bruts du briefing, non encore exploités avant le 01/11 :
                # le score composite était mesuré, jamais ses composants un par
                # un. Permet de reproduire l'audit News/Espion (02/07) sur
                # chaque indicateur technique plutôt que sur le score global.
                "rsi":          d.get("rsi"),
                "macd":         d.get("macd"),
                "boll_zone":    d.get("boll_zone"),
                "golden_cross": d.get("golden_cross"),
                "death_cross":  d.get("death_cross"),
            })
    ajouter_exces(obs)
    return obs


def ajouter_exces(obs):
    """Rendement EXCÉDENTAIRE : rendement de la valeur moins la moyenne de
    tout l'univers CE JOUR-LÀ (o["exces"][h]). Avant le 02/12, les edges
    comparaient la moyenne d'un groupe à la moyenne de toute la période :
    un indicateur qui s'allume surtout les jours de hausse générale (ex.
    Bollinger au-dessus de la bande haute) héritait de la hausse du marché.
    Mesuré le 02/12 sur J+5 : +1,08 pt affiché contre +0,21 corrigé.
    Calculé sur l'univers complet, avant tout découpage (régime, fenêtre)."""
    par_jour = {}
    for o in obs:
        for h, r in o["rends"].items():
            if r is not None:
                par_jour.setdefault((o["date"], h), []).append(r)
    moy_jour = {k: sum(v) / len(v) for k, v in par_jour.items()}
    for o in obs:
        o["exces"] = {h: (round(r - moy_jour[(o["date"], h)], 4) if r is not None else None)
                      for h, r in o["rends"].items()}
    return obs


def rsi_bucket(rsi):
    if rsi is None or rsi != rsi:
        return None
    if rsi < 30:  return "survente (<30)"
    if rsi < 45:  return "bas (30-45)"
    if rsi < 55:  return "neutre (45-55)"
    if rsi < 70:  return "haut (55-70)"
    return "surachat (>=70)"


def boll_bucket(boll_zone):
    if not boll_zone:
        return None
    if boll_zone.startswith("SOUS bande inf"):
        return "sous bande basse (survendu)"
    if boll_zone.startswith("AU-DESSUS bande sup"):
        return "au-dessus bande haute (suracheté)"
    if boll_zone.startswith("dans les bandes"):
        return "dans les bandes"
    return None


def stats_par_indicateur(obs, h=5):
    """Edge de l'univers pour chaque sous-indicateur technique PRIS SEUL,
    indépendamment du score composite final. Même logique que l'audit
    News/Espion du 02/07 (poids mis à 0 après preuve d'absence d'edge),
    étendue à RSI/MACD/Bollinger/golden-death cross : ce n'est pas le score
    final qui doit être jugé en bloc, mais chaque brique qui le compose."""
    univers = [o["rends"].get(h) for o in obs]
    m_uni = moyenne(univers)
    if m_uni is None:
        return None

    def _bucket(sel):
        # "moy" = rendement brut moyen (lisible) ; "edge" = moyenne des
        # rendements excédentaires (vs l'univers LE MÊME JOUR), voir ajouter_exces
        sel = [o for o in sel if o["rends"].get(h) is not None]
        m = moyenne([o["rends"][h] for o in sel])
        e = moyenne([o["exces"][h] for o in sel])
        return {"n": len(sel), "moy": m, "edge": round(e, 2) if e is not None else None}

    rsi_res = {label: _bucket([o for o in obs if rsi_bucket(o.get("rsi")) == label])
               for label in ["survente (<30)", "bas (30-45)", "neutre (45-55)", "haut (55-70)", "surachat (>=70)"]}

    macd_res = {label: _bucket([o for o in obs if o.get("macd") == label])
                for label in ["haussier", "baissier"]}

    boll_res = {label: _bucket([o for o in obs if boll_bucket(o.get("boll_zone")) == label])
                for label in ["sous bande basse (survendu)", "dans les bandes", "au-dessus bande haute (suracheté)"]}

    cross_res = {
        "golden cross actif": _bucket([o for o in obs if o.get("golden_cross") is True]),
        "death cross actif":  _bucket([o for o in obs if o.get("death_cross") is True]),
    }

    return {"univers_moy": m_uni, "rsi": rsi_res, "macd": macd_res,
            "bollinger": boll_res, "cross": cross_res}


def verdict_indicateurs(contrib, seuil_n=30, seuil_edge=0.3):
    """Résume quels sous-indicateurs portent un edge mesurable (positif ou
    négatif) et lesquels sont du poids mort — mêmes seuils de lecture que le
    verdict composite (0.3 pt minimum, n>=30 pour ne pas juger sur du bruit)."""
    if not contrib:
        return "Pas encore assez de données pour juger indicateur par indicateur."
    porteurs, morts = [], []
    for famille, buckets in contrib.items():
        if famille == "univers_moy":
            continue
        for label, s in buckets.items():
            if s["n"] < seuil_n or s["edge"] is None:
                continue
            if abs(s["edge"]) >= seuil_edge:
                signe = "edge positif" if s["edge"] > 0 else "edge NÉGATIF"
                porteurs.append(f"{famille}={label} : {signe} {s['edge']:+.2f} pts (n={s['n']})")
            else:
                morts.append(f"{famille}={label} (n={s['n']})")
    if not porteurs:
        return ("Aucun sous-indicateur ne montre d'edge mesurable pris seul (tous proches de "
                "l'univers, <0,3 pt) : le score composite n'est probablement porté par aucun "
                "facteur technique individuel clair.")
    texte = "Indicateurs avec edge mesurable pris seuls : " + " ; ".join(porteurs) + "."
    if morts:
        texte += f" Sans edge mesurable : {', '.join(morts)}."
    return texte


def moyenne(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def charger_contexte_cac():
    """Contexte de marché par jour de bourse, depuis les clôtures du CAC :
    - régime : au-dessus (haussier) ou en dessous (baissier) de sa MM200
    - choc : variation quotidienne >= SEUIL_CHOC % en valeur absolue"""
    h = yf.Ticker("^FCHI").history(period="2y")["Close"].dropna()
    mm200 = h.rolling(200).mean()
    variations = (h.pct_change() * 100).abs()
    regimes, chocs = {}, {}
    for i in range(len(h)):
        date = h.index[i].strftime("%Y-%m-%d")
        if mm200.iloc[i] == mm200.iloc[i]:  # MM200 calculable (200 jours de recul)
            regimes[date] = "haussier" if h.iloc[i] >= mm200.iloc[i] else "baissier"
        if variations.iloc[i] == variations.iloc[i]:
            chocs[date] = "post-choc" if variations.iloc[i] >= SEUIL_CHOC else "calme"
    return regimes, chocs


def contexte_pour(par_date, date_str):
    """Valeur du dernier jour de bourse STRICTEMENT avant la date de la reco :
    à 7h la clôture du jour n'existe pas encore, prendre celle du jour même
    serait un look-ahead."""
    avant = [d for d in par_date if d < date_str]
    return par_date[max(avant)] if avant else None


def ic_spearman(obs, h):
    """IC (Information Coefficient) : Spearman entre score et rendement J+h,
    par coupe transversale quotidienne (minimum 10 valeurs le même jour, tous
    signaux confondus). Retourne le résumé + le détail par jour (pour la
    ventilation par régime)."""
    par_jour = {}
    for o in obs:
        r = o["rends"].get(h)
        if r is not None:
            par_jour.setdefault(o["date"], []).append((float(o["score"]), r))
    ics = {}
    for date, paires in sorted(par_jour.items()):
        if len(paires) < 10:
            continue
        scores = pd.Series([p[0] for p in paires])
        rends  = pd.Series([p[1] for p in paires])
        if scores.nunique() < 2 or rends.nunique() < 2:
            continue
        # Spearman = Pearson sur les rangs (évite la dépendance scipy, absente du CI)
        ics[date] = round(float(scores.rank().corr(rends.rank())), 4)
    if not ics:
        return None
    vals = list(ics.values())
    return {
        "ic_moyen":     round(sum(vals) / len(vals), 4),
        "n_jours":      len(vals),
        "pct_positifs": round(100 * len([v for v in vals if v > 0]) / len(vals)),
        "par_jour":     ics,
    }


def stats_groupes(obs, ics_par_jour, groupe_par_date, cle, groupes, h=5):
    """Edge et IC conditionnels à un découpage des jours de reco (régime de
    marché, contexte de choc...), à l'horizon h. cle = champ de l'observation,
    groupes = valeurs possibles."""
    res = {}
    for groupe in groupes:
        sous_obs = [o for o in obs if o.get(cle) == groupe]
        ics = [ic for d, ic in ics_par_jour.items() if groupe_par_date.get(d) == groupe]
        res[groupe] = {
            "n_obs":       len(sous_obs),
            "stats":       stats_horizon(sous_obs, h) if sous_obs else None,
            "ic_moyen":    round(sum(ics) / len(ics), 4) if ics else None,
            "n_jours_ic":  len(ics),
        }
    return res


def stats_horizon(obs, h):
    """Edge des ACHETER et ÉVITER vs l'univers complet LE MÊME JOUR, à
    l'horizon h (moyenne des rendements excédentaires, voir ajouter_exces).
    "moy" et "univers_moy" restent les rendements bruts, pour lecture."""
    def _sel(signal):
        return [o for o in obs if o["signal"] == signal and o["rends"].get(h) is not None]
    acheter, eviter = _sel("ACHETER"), _sel("ÉVITER")

    m_uni = moyenne([o["rends"][h] for o in obs])
    m_ach = moyenne([o["rends"][h] for o in acheter])
    m_evi = moyenne([o["rends"][h] for o in eviter])
    e_ach = moyenne([o["exces"][h] for o in acheter])
    e_evi = moyenne([o["exces"][h] for o in eviter])
    if m_uni is None:
        return None
    return {
        "univers_moy":  m_uni,
        "acheter":      {"n": len(acheter), "moy": m_ach,
                         "edge": round(e_ach, 2) if e_ach is not None else None,
                         "edge_net": round(e_ach - FRAIS_ALLER_RETOUR, 2) if e_ach is not None else None},
        # Pour ÉVITER, un edge POSITIF = les valeurs évitées font pire que l'univers = signal utile
        "eviter":       {"n": len(eviter), "moy": m_evi,
                         "edge": round(-e_evi, 2) if e_evi is not None else None},
    }


def stats_buckets(obs, h):
    """Le score discrimine-t-il ? Rendement moyen par bucket de score ACHETER."""
    res = {}
    for lo, hi, label in BUCKETS:
        vals = [o["rends"][h] for o in obs
                if o["signal"] == "ACHETER" and lo <= o["score"] <= hi]
        vals = [v for v in vals if v is not None]
        res[label] = {"n": len(vals), "moy": moyenne(vals)}
    return res


def phrase_ic(ic):
    """Lecture directe de l'IC moyen (seuils standards de l'industrie)."""
    if not ic or ic["n_jours"] < 5:
        return None
    icm = ic["ic_moyen"]
    if icm <= -0.03:
        return f"IC de Spearman {icm:+.3f} : le score classe À L'ENVERS"
    if abs(icm) < 0.03:
        return f"IC de Spearman {icm:+.3f} : le score n'a aucun pouvoir de classement"
    if icm < 0.05:
        return f"IC de Spearman {icm:+.3f} : pouvoir de classement faible"
    return f"IC de Spearman {icm:+.3f} : pouvoir de classement exploitable (avant frais)"


def verdict(stats_h, buckets_j5, ic_j5):
    """Verdict factuel sur l'horizon le plus peuplé avec assez de recul (J+5, sinon J+3)."""
    for h in [5, 3, 1]:
        s = stats_h.get(h)
        if s and s["acheter"]["n"] >= 30:
            edge_a = s["acheter"]["edge"]
            edge_a_net = s["acheter"]["edge_net"]
            edge_e = s["eviter"]["edge"]
            morceaux = []
            if edge_a is not None:
                if edge_a_net > 0:
                    morceaux.append(f"les ACHETER battent l'univers MÊME après frais ({edge_a:+.2f} pts bruts, {edge_a_net:+.2f} pts nets à J+{h})")
                elif edge_a > 0.2:
                    morceaux.append(f"les ACHETER battent l'univers de {edge_a:+.2f} pts bruts à J+{h}, mais {edge_a_net:+.2f} pts NETS : les frais mangent l'avantage")
                elif edge_a < -0.2:
                    morceaux.append(f"les ACHETER font {edge_a:+.2f} pts bruts SOUS l'univers à J+{h} ({edge_a_net:+.2f} pts nets) : le signal détruit de la valeur")
                else:
                    morceaux.append(f"les ACHETER ne se distinguent pas de l'univers ({edge_a:+.2f} pts bruts à J+{h}), soit {edge_a_net:+.2f} pts NETS de frais : perdant en réel")
            if edge_e is not None:
                if edge_e > 0.2:
                    morceaux.append(f"les ÉVITER sont utiles ({edge_e:+.2f} pts évités)")
                elif edge_e < -0.2:
                    morceaux.append(f"les ÉVITER sont contre-productifs ({edge_e:+.2f} pts)")
                else:
                    morceaux.append("les ÉVITER sont neutres")
            # Monotonie des buckets : 85+ devrait battre 65-74
            b_haut, b_bas = buckets_j5.get("85+", {}), buckets_j5.get("65-74", {})
            if (b_haut.get("n", 0) >= 10 and b_bas.get("n", 0) >= 10
                    and b_haut.get("moy") is not None and b_bas.get("moy") is not None):
                if b_haut["moy"] > b_bas["moy"] + 0.2:
                    morceaux.append("le score discrimine (85+ bat 65-74)")
                else:
                    morceaux.append("le score ne discrimine PAS (85+ ne bat pas 65-74)")
            p_ic = phrase_ic(ic_j5)
            if p_ic:
                morceaux.append(p_ic)
            return f"Sur {s['acheter']['n']} ACHETER : " + " ; ".join(morceaux) + "."
    p_ic = phrase_ic(ic_j5)
    if p_ic:
        return ("Pas encore 30 ACHETER avec recul suffisant pour l'edge, mais l'IC est déjà mesurable : "
                + p_ic + ".")
    return "Pas encore assez d'observations avec recul suffisant (minimum 30 ACHETER à J+5). On accumule."


def bilan_fenetre_propre(obs):
    """Les DEUX chiffres des critères figés du 22/07, calculés uniquement sur
    les recos émises depuis DATE_DONNEES_PROPRES : edge NET des ACHETER à J+5
    et IC de Spearman à J+5. Applique la grille de décision figée à froid."""
    sous = [o for o in obs if o["date"] >= DATE_DONNEES_PROPRES]
    s5 = stats_horizon(sous, 5) if sous else None
    ic = ic_spearman(sous, 5)
    ic_resume = {k: v for k, v in ic.items() if k != "par_jour"} if ic else None

    edge_net = (s5.get("acheter") or {}).get("edge_net") if s5 else None
    icm      = ic_resume["ic_moyen"] if ic_resume else None

    if edge_net is None or icm is None:
        cas, verdict = None, "Pas encore assez de recul J+5 sur la fenêtre propre : on accumule."
    elif icm <= 0 or edge_net <= 0:
        cas = 1
        verdict = ("CAS 1 de la grille figée (IC <= 0 OU edge net <= 0) : satellite maintenu "
                   "100% virtuel, aucun passage en réel, effort sur la Phase 1 V5.")
    elif icm >= 0.03:
        cas = 2
        verdict = ("CAS 2 (IC >= +0.03 ET edge net > 0) : satellite candidat à un budget "
                   "réel réduit, décision budget au 02/08.")
    else:
        cas = 3
        verdict = "CAS 3 (entre les deux) : observation prolongée d'un mois, re-bilan le 22/08."

    return {
        "depuis":      DATE_DONNEES_PROPRES,
        "n_obs":       len(sous),
        "n_jours":     len({o["date"] for o in sous}),
        "j5":          s5,
        "ic_j5":       ic_resume,
        "edge_net_j5": edge_net,
        "cas_grille":  cas,
        "verdict":     verdict,
    }


def lignes_tableau_groupes(res, labels):
    """Lignes HTML d'un tableau edge/IC par groupe (régimes, chocs...)."""
    lignes = ""
    for groupe, label in labels:
        r = (res or {}).get(groupe) or {}
        s = r.get("stats") or {}
        ea  = (s.get("acheter") or {}).get("edge")
        ee  = (s.get("eviter") or {}).get("edge")
        icm = r.get("ic_moyen")
        ca   = "#2e7d32" if (ea or 0) > 0 else "#c62828"
        ce   = "#2e7d32" if (ee or 0) > 0 else "#c62828"
        c_ic = "#2e7d32" if (icm or 0) >= 0.03 else "#c62828"
        lignes += f"""<tr style='border-bottom:1px solid #eee;'>
          <td style='padding:8px 10px;font-weight:600;'>{label}</td>
          <td style='padding:8px 10px;text-align:center;'>{r.get('n_obs', 0)}</td>
          <td style='padding:8px 10px;text-align:right;color:{ca};font-weight:600;'>{'—' if ea is None else format(ea, '+.2f') + ' pts'}</td>
          <td style='padding:8px 10px;text-align:right;color:{ce};font-weight:600;'>{'—' if ee is None else format(ee, '+.2f') + ' pts'}</td>
          <td style='padding:8px 10px;text-align:right;color:{c_ic};font-weight:600;'>{'—' if icm is None else format(icm, '+.4f')}</td>
        </tr>"""
    return lignes


def bloc_html_fenetre_propre(propre):
    """Encadré mis en avant : les chiffres exacts sur lesquels le bilan du 22/07
    se décide, avec le cas de la grille figée."""
    edge_net, ic = propre["edge_net_j5"], propre["ic_j5"]
    c_edge = "#2e7d32" if (edge_net or 0) > 0 else "#c62828"
    icm = ic["ic_moyen"] if ic else None
    c_ic = "#2e7d32" if (icm or 0) >= 0.03 else "#c62828"
    val_edge = "—" if edge_net is None else f"{edge_net:+.2f} pts"
    val_ic   = "—" if icm is None else f"{icm:+.4f}"
    return f"""
  <div style='margin-top:18px;border:2px solid #1a237e;border-radius:8px;padding:14px 16px;background:#f5f6fb;'>
    <p style='margin:0;font-size:14px;font-weight:700;color:#1a237e;'>Fenêtre propre depuis le {propre['depuis']} — les chiffres du bilan du 22/07</p>
    <p style='margin:8px 0 0;font-size:14px;'>
      Edge NET ACHETER à J+5 : <strong style='color:{c_edge};'>{val_edge}</strong>
      &nbsp;·&nbsp; IC de Spearman J+5 : <strong style='color:{c_ic};'>{val_ic}</strong>
      &nbsp;·&nbsp; {propre['n_obs']} obs sur {propre['n_jours']} jours
    </p>
    <p style='margin:8px 0 0;font-size:13px;'><strong>{propre['verdict']}</strong></p>
    <p style='margin:6px 0 0;font-size:11px;color:#777;'>Critères figés à froid le 13/07 (ECHEANCES.md), avant de connaître ces chiffres.
      Avant le {propre['depuis']}, les données intraday n'étaient pas persistées : elles sont exclues de ce cadre.</p>
  </div>"""


def generer_html(now, obs, stats_h, buckets_j5, ic_j5, regimes, chocs, verdict_txt, propre=None,
                  contrib_indicateurs=None, verdict_indic_txt=None):
    n_jours = len({o["date"] for o in obs})

    lignes = ""
    for h in HORIZONS:
        s = stats_h.get(h)
        if not s:
            lignes += f"""<tr style='border-bottom:1px solid #eee;'>
              <td style='padding:8px 10px;font-weight:600;'>J+{h}</td>
              <td colspan='6' style='padding:8px 10px;color:#999;'>pas encore de données</td></tr>"""
            continue
        ea, ean, ee = s["acheter"]["edge"], s["acheter"]["edge_net"], s["eviter"]["edge"]
        ca  = "#2e7d32" if (ea or 0) > 0 else "#c62828"
        can = "#2e7d32" if (ean or 0) > 0 else "#c62828"
        ce  = "#2e7d32" if (ee or 0) > 0 else "#c62828"
        lignes += f"""<tr style='border-bottom:1px solid #eee;'>
          <td style='padding:8px 10px;font-weight:600;'>J+{h}</td>
          <td style='padding:8px 10px;text-align:right;'>{s['univers_moy']:+.2f}%</td>
          <td style='padding:8px 10px;text-align:right;'>{'' if s['acheter']['moy'] is None else format(s['acheter']['moy'], '+.2f') + '%'} <span style='color:#999;font-size:11px;'>(n={s['acheter']['n']})</span></td>
          <td style='padding:8px 10px;text-align:right;color:{ca};font-weight:700;'>{'' if ea is None else format(ea, '+.2f') + ' pts'}</td>
          <td style='padding:8px 10px;text-align:right;color:{can};font-weight:700;background:#fafafa;'>{'' if ean is None else format(ean, '+.2f') + ' pts'}</td>
          <td style='padding:8px 10px;text-align:right;'>{'' if s['eviter']['moy'] is None else format(s['eviter']['moy'], '+.2f') + '%'} <span style='color:#999;font-size:11px;'>(n={s['eviter']['n']})</span></td>
          <td style='padding:8px 10px;text-align:right;color:{ce};font-weight:700;'>{'' if ee is None else format(ee, '+.2f') + ' pts'}</td>
        </tr>"""

    lignes_buckets = ""
    for label in ["85+", "75-84", "65-74"]:
        b = buckets_j5.get(label, {})
        m = b.get("moy")
        c = "#2e7d32" if (m or 0) > 0 else "#c62828"
        lignes_buckets += f"""<tr style='border-bottom:1px solid #eee;'>
          <td style='padding:8px 10px;font-weight:600;'>Score {label}</td>
          <td style='padding:8px 10px;text-align:center;'>{b.get('n', 0)}</td>
          <td style='padding:8px 10px;text-align:right;color:{c};font-weight:600;'>{'—' if m is None else format(m, '+.2f') + '%'}</td>
        </tr>"""

    if ic_j5:
        icm = ic_j5["ic_moyen"]
        c_ic = "#2e7d32" if icm >= 0.03 else "#c62828"
        bloc_ic = f"""
  <h3 style='font-size:14px;margin:20px 0 8px;'>Pouvoir de classement du score (IC de Spearman à J+5)</h3>
  <p style='margin:0;font-size:13px;'>IC moyen : <strong style='color:{c_ic};'>{icm:+.4f}</strong>
    sur {ic_j5['n_jours']} coupes quotidiennes ({ic_j5['pct_positifs']}% de jours positifs).</p>
  <p style='margin:6px 0 0;font-size:11px;color:#999;'>Corrélation de rang entre le score du matin et le rendement J+5,
    calculée chaque jour sur l'ensemble des ~39 valeurs puis moyennée.
    Repères : ~0 = aucun pouvoir de classement, +0.03 = faible, +0.05 = exploitable (avant frais).</p>"""
    else:
        bloc_ic = """
  <h3 style='font-size:14px;margin:20px 0 8px;'>Pouvoir de classement du score (IC de Spearman à J+5)</h3>
  <p style='margin:0;font-size:13px;color:#999;'>Pas encore assez de coupes quotidiennes avec recul J+5.</p>"""

    if contrib_indicateurs:
        lignes_indic = ""
        for famille, label_famille in [("rsi", "RSI"), ("macd", "MACD"),
                                        ("bollinger", "Bollinger"), ("cross", "Golden/Death cross")]:
            for label, s in contrib_indicateurs.get(famille, {}).items():
                m, e = s.get("moy"), s.get("edge")
                c = "#2e7d32" if (e or 0) > 0 else "#c62828"
                lignes_indic += f"""<tr style='border-bottom:1px solid #eee;'>
                  <td style='padding:6px 10px;font-size:12px;color:#999;'>{label_famille}</td>
                  <td style='padding:6px 10px;'>{label}</td>
                  <td style='padding:6px 10px;text-align:center;'>{s.get('n', 0)}</td>
                  <td style='padding:6px 10px;text-align:right;'>{'—' if m is None else format(m, '+.2f') + '%'}</td>
                  <td style='padding:6px 10px;text-align:right;color:{c};font-weight:600;'>{'—' if e is None else format(e, '+.2f') + ' pts'}</td>
                </tr>"""
        bloc_indicateurs = f"""
  <h3 style='font-size:14px;margin:20px 0 8px;'>Chaque brique du score, prise seule (nouveau 01/11)</h3>
  <p style='margin:0 0 8px;font-size:12px;color:#666;'>Le score final est un composite. Ici chaque sous-indicateur est
    jugé indépendamment, à J+5, contre l'univers — même logique que l'audit qui a mis le poids News à 0 en juillet.</p>
  <table style='width:100%;border-collapse:collapse;font-size:13px;'>
    <thead><tr style='background:#f5f5f5;'>
      <th style='padding:6px 10px;text-align:left;'>Famille</th>
      <th style='padding:6px 10px;text-align:left;'>Bucket</th>
      <th style='padding:6px 10px;'>N</th>
      <th style='padding:6px 10px;text-align:right;'>Rdt moyen</th>
      <th style='padding:6px 10px;text-align:right;'>Edge vs univers</th>
    </tr></thead>
    <tbody>{lignes_indic}</tbody>
  </table>
  <p style='margin:8px 0 0;font-size:12px;color:#555;'><strong>Verdict :</strong> {verdict_indic_txt or ''}</p>"""
    else:
        bloc_indicateurs = ""

    lignes_regimes = lignes_tableau_groupes(regimes, [
        ("haussier", "Haussier (CAC ≥ MM200)"), ("baissier", "Baissier (CAC < MM200)")])
    lignes_chocs = lignes_tableau_groupes(chocs, [
        ("post-choc", f"Lendemain de choc (|CAC| ≥ {SEUIL_CHOC:.0f}%)"), ("calme", "Jour calme")])

    return f"""<html><body style='font-family:Arial,sans-serif;max-width:680px;margin:auto;padding:20px;color:#222;'>
<div style='background:linear-gradient(135deg,#00695c,#00897b);color:white;padding:16px 20px;border-radius:8px 8px 0 0;'>
  <h2 style='margin:0;font-size:18px;'>Agent Évaluateur — mesure multi-horizons</h2>
  <p style='margin:6px 0 0;font-size:12px;opacity:0.9;'>{now.strftime('%d/%m/%Y')} — {n_jours} jours de recos évalués, benchmark = l'univers CAC 40 lui-même</p>
</div>
<div style='border:1px solid #ddd;border-top:none;padding:20px;border-radius:0 0 8px 8px;'>
  <div style='background:#e0f2f1;border-left:4px solid #00695c;padding:14px 16px;border-radius:6px;'>
    <p style='margin:0;font-size:14px;'><strong>Verdict (90 jours glissants) :</strong> {verdict_txt}</p>
  </div>
  {bloc_html_fenetre_propre(propre) if propre else ""}
  <h3 style='font-size:14px;margin:20px 0 8px;'>Rendement moyen après le signal (prix d'entrée 7h → clôture J+N)</h3>
  <table style='width:100%;border-collapse:collapse;font-size:13px;'>
    <thead><tr style='background:#f5f5f5;'>
      <th style='padding:8px 10px;text-align:left;'>Sortie</th>
      <th style='padding:8px 10px;text-align:right;'>Univers</th>
      <th style='padding:8px 10px;text-align:right;'>ACHETER</th>
      <th style='padding:8px 10px;text-align:right;'>Edge brut</th>
      <th style='padding:8px 10px;text-align:right;'>Edge NET**</th>
      <th style='padding:8px 10px;text-align:right;'>ÉVITER</th>
      <th style='padding:8px 10px;text-align:right;'>Utilité*</th>
    </tr></thead>
    <tbody>{lignes}</tbody>
  </table>
  <p style='margin:6px 0 0;font-size:11px;color:#999;'>* Utilité ÉVITER = univers moins ÉVITER : positif quand les valeurs évitées font effectivement pire que le marché (brut : ne pas acheter ne coûte rien).<br>
    ** Edge NET = edge brut moins le péage de {FRAIS_ALLER_RETOUR:.0f}% d'un aller-retour (0,5% par côté, Boursobank). C'est le chiffre qui compte pour un usage réel.</p>
  <h3 style='font-size:14px;margin:20px 0 8px;'>Le score discrimine-t-il ? (ACHETER à J+5, par bucket)</h3>
  <table style='width:60%;border-collapse:collapse;font-size:13px;'>
    <thead><tr style='background:#f5f5f5;'>
      <th style='padding:8px 10px;text-align:left;'>Bucket</th>
      <th style='padding:8px 10px;'>N</th>
      <th style='padding:8px 10px;text-align:right;'>Rdt moyen</th>
    </tr></thead>
    <tbody>{lignes_buckets}</tbody>
  </table>
  {bloc_indicateurs}
  {bloc_ic}
  <h3 style='font-size:14px;margin:20px 0 8px;'>Par régime de marché (à J+5)</h3>
  <table style='width:100%;border-collapse:collapse;font-size:13px;'>
    <thead><tr style='background:#f5f5f5;'>
      <th style='padding:8px 10px;text-align:left;'>Régime</th>
      <th style='padding:8px 10px;'>N obs</th>
      <th style='padding:8px 10px;text-align:right;'>Edge ACHETER</th>
      <th style='padding:8px 10px;text-align:right;'>Utilité ÉVITER</th>
      <th style='padding:8px 10px;text-align:right;'>IC moyen</th>
    </tr></thead>
    <tbody>{lignes_regimes}</tbody>
  </table>
  <p style='margin:6px 0 0;font-size:11px;color:#999;'>Un signal nul en moyenne peut être utile dans un seul régime (et inversement).
    Régime mesuré sur la clôture CAC de la veille de la reco vs sa moyenne mobile 200 jours.</p>
  <h3 style='font-size:14px;margin:20px 0 8px;'>Par contexte de choc (à J+5)</h3>
  <table style='width:100%;border-collapse:collapse;font-size:13px;'>
    <thead><tr style='background:#f5f5f5;'>
      <th style='padding:8px 10px;text-align:left;'>Contexte</th>
      <th style='padding:8px 10px;'>N obs</th>
      <th style='padding:8px 10px;text-align:right;'>Edge ACHETER</th>
      <th style='padding:8px 10px;text-align:right;'>Utilité ÉVITER</th>
      <th style='padding:8px 10px;text-align:right;'>IC moyen</th>
    </tr></thead>
    <tbody>{lignes_chocs}</tbody>
  </table>
  <p style='margin:6px 0 0;font-size:11px;color:#999;'>La MM200 ne bascule pas sur un choc ponctuel : ce découpage isole les signaux
    émis au lendemain d'une variation du CAC de {SEUIL_CHOC:.0f}% ou plus (dans un sens ou l'autre).</p>
  <p style='margin-top:16px;font-size:12px;color:#999;'>
    Le tableau principal affiche l'edge brut (la qualité informationnelle du signal) ET l'edge net de frais
    (ce qui reste après le péage de {FRAIS_ALLER_RETOUR:.0f}% l'aller-retour) : c'est le net qui décide.
    Les ventilations par bucket, régime et choc restent en brut.
    Évaluation rétroactive sur tout l'historique disponible (90 jours glissants).
  </p>
</div>
</body></html>"""


def envoyer(sujet, html):
    if not ZOHO_PASSWORD or not DESTINATAIRES:
        print("  Pas de mot de passe / destinataire — email non envoyé")
        return
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = sujet, ZOHO_EMAIL, ", ".join(DESTINATAIRES)
    msg.attach(MIMEText(html, "html", "utf-8"))
    with smtplib.SMTP(ZOHO_SMTP, ZOHO_PORT) as s:
        s.starttls()
        s.login(ZOHO_EMAIL, ZOHO_PASSWORD)
        s.sendmail(ZOHO_EMAIL, DESTINATAIRES, msg.as_string())
    print(f"  Email envoyé à {', '.join(DESTINATAIRES)}")


if __name__ == "__main__":
    now = datetime.datetime.now(TZ_PARIS)
    print(f"Agent Évaluateur — {now.date()} {now.strftime('%H:%M')} (Paris)")

    historique = charger_historique()
    print(f"{len(historique)} jours de recos dans l'historique")

    print("Récupération des clôtures (39 valeurs)...")
    closes = charger_closes()

    obs = rendements_forward(historique, closes)
    print(f"{len(obs)} observations valeur×jour")

    print("Contexte de marché (régime MM200 + chocs)...")
    regimes_cac, chocs_cac = charger_contexte_cac()
    dates_recos = {o["date"] for o in obs}
    regime_par_date = {d: contexte_pour(regimes_cac, d) for d in dates_recos}
    choc_par_date   = {d: contexte_pour(chocs_cac, d) for d in dates_recos}
    for o in obs:
        o["regime"] = regime_par_date.get(o["date"])
        o["choc"]   = choc_par_date.get(o["date"])

    stats_h    = {h: stats_horizon(obs, h) for h in HORIZONS}
    buckets_j5 = stats_buckets(obs, 5)
    ic_j5      = ic_spearman(obs, 5)
    ic_resume  = ({k: v for k, v in ic_j5.items() if k != "par_jour"}
                  if ic_j5 else None)
    ics_par_jour = ic_j5["par_jour"] if ic_j5 else {}
    regimes = stats_groupes(obs, ics_par_jour, regime_par_date, "regime", ["haussier", "baissier"])
    chocs   = stats_groupes(obs, ics_par_jour, choc_par_date, "choc", ["post-choc", "calme"])
    verdict_txt = verdict(stats_h, buckets_j5, ic_resume)
    contrib_indicateurs = stats_par_indicateur(obs, 5)
    verdict_indic_txt = verdict_indicateurs(contrib_indicateurs)
    propre = bilan_fenetre_propre(obs)
    print(f"IC J+5 : {ic_resume}")
    print(f"Fenêtre propre depuis {propre['depuis']} : edge net J+5 = {propre['edge_net_j5']}, "
          f"IC = {(propre['ic_j5'] or {}).get('ic_moyen')}, {propre['n_obs']} obs -> {propre['verdict']}")
    print(f"Jours post-choc dans l'historique : {len([d for d, c in choc_par_date.items() if c == 'post-choc'])}")
    print(f"Verdict : {verdict_txt}")
    print(f"Verdict par indicateur (J+5) : {verdict_indic_txt}")

    rapport = {
        "date":       now.date().isoformat(),
        "n_jours":    len({o["date"] for o in obs}),
        "n_obs":      len(obs),
        "horizons":   {f"J+{h}": stats_h[h] for h in HORIZONS},
        "buckets_j5": buckets_j5,
        "ic_j5":      ic_resume,
        "regimes":    regimes,
        "chocs":      chocs,
        "verdict":    verdict_txt,
        "fenetre_propre": propre,
        "contribution_par_indicateur_j5": contrib_indicateurs,
        "verdict_par_indicateur": verdict_indic_txt,
    }
    with open(FICHIER_RAPPORT, "w", encoding="utf-8") as f:
        json.dump(rapport, f, ensure_ascii=False, indent=2)

    # Plus de mail individuel depuis le 24/11 : résumé dans le bilan du dimanche
    # (agent_professeur.py). Variable EMAIL_INDIVIDUEL=1 pour le rétablir.
    if os.environ.get("EMAIL_INDIVIDUEL") == "1":
        print("Envoi rapport hebdo...")
        html = generer_html(now, obs, stats_h, buckets_j5, ic_resume, regimes, chocs, verdict_txt, propre,
                             contrib_indicateurs, verdict_indic_txt)
        envoyer(f"Évaluateur — edge réel des signaux multi-horizons — {now.strftime('%d/%m/%Y')}", html)
    else:
        print("Pas de mail : résumé repris dans le bilan du dimanche.")

    print("Terminé.")
