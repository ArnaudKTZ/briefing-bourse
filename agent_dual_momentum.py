#!/usr/bin/env python3
"""
Agent Dual Momentum — le conseiller patrimonial mensuel.

Stratégie (GEM, évolution du 08/09/2026 prouvée par piste1_bridage_pea.py) :
  - Poche rotative sur le momentum 12 mois :
      * compare World vs USA sur 12 mois
      * garde le meilleur s'il est en hausse (momentum absolu positif)
      * sinon, se met à l'abri sur le MONÉTAIRE (Amundi PEA Euro Court Terme)
      * ne change que si le challenger bat la position en cours de +3% (anti-whipsaw)
  - SOCLE_PONDERATION : part du capital collée en permanence sur le World.
      Mise à 0 le 08/09/2026 : la recette sur 22 ans a montré que le socle
      permanent coûtait à la fois du rendement ET de la protection (pire chute
      -20% sans socle vs -35% à 50% de socle). Mettre 0.25 pour un compromis.

Recette : World/USA + refuge monétaire + socle 0% = CAGR 11,4% / pire chute
-20% / Sharpe 0,76, contre 10,5% / -35% / 0,66 pour l'ancienne version bridée.
Reste virtuel/forward tant qu'aucun euro réel n'est engagé (discipline pivot).

Tourne 1x par mois (1er du mois). Pas d'appel API payant.
Le cerveau calcule sur des données fiables longue histoire (CW8, ESE).
L'utilisateur achète les ETF équivalents de sa liste Boursobank PEA.
"""

import datetime
import json
import os
import smtplib
import sys
import zoneinfo
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

import yfinance as yf

TZ_PARIS = zoneinfo.ZoneInfo("Europe/Paris")

ZOHO_EMAIL    = os.environ.get("ZOHO_EMAIL", "Arnaud.kuntz@zoho.eu")
ZOHO_PASSWORD = os.environ.get("ZOHO_PASSWORD", "")
ZOHO_SMTP     = "smtp.zoho.eu"
ZOHO_PORT     = 587
_dest_env     = os.environ.get("DESTINATAIRES", "")
DESTINATAIRES = [d.strip() for d in _dest_env.split(",") if d.strip()] if _dest_env else []

FICHIER_ETAT   = "dual_momentum_etat.json"
FICHIER_STATUT = "dual_momentum_statut.json"   # lu par le briefing V4 quotidien
FICHIER_PF_DM  = "dual_momentum_portefeuille.json"  # portefeuille virtuel V5 (cœur)
CAPITAL_DEPART = 10000.0

LOOKBACK_MOIS = 12
BUFFER_SWITCH = 0.03   # +3% requis pour changer la poche rotative

# Évolution 08/09/2026 (piste1_bridage_pea.py) :
SOCLE_PONDERATION       = 0.0    # part collée en permanence sur le World (0 = GEM pur ; 0.25 = compromis)
MONETAIRE_TAUX_ANNUEL   = 0.02   # rendement du refuge monétaire (Amundi PEA Euro Court Terme, ~€STR)
ETF_MONETAIRE           = "Amundi PEA Euro Court Terme"

# Univers de rotation. proxy = ticker fiable pour le CALCUL du momentum.
# etf_achat = ce que l'utilisateur achète réellement dans son PEA Boursobank.
UNIVERS = {
    "World": {"proxy": "CW8.PA",  "etf_achat": "Amundi MSCI World Screened"},
    "USA":   {"proxy": "ESE.PA",  "etf_achat": "Amundi MSCI USA Screened"},
}
SOCLE = "World"   # la moitié buy & hold permanente


def momentum_12m(ticker):
    """Rendement sur 12 mois (cours de fin de mois). Lève une exception si données absentes."""
    hist = yf.Ticker(ticker).history(period="14mo")
    if hist.empty or len(hist) < 200:
        raise RuntimeError(f"Données insuffisantes pour {ticker} ({len(hist)} lignes)")
    mensuel = hist["Close"].resample("ME").last().dropna()
    if len(mensuel) < LOOKBACK_MOIS + 1:
        raise RuntimeError(f"Pas assez de mois pour {ticker} ({len(mensuel)})")
    actuel = float(mensuel.iloc[-1])
    ref    = float(mensuel.iloc[-(LOOKBACK_MOIS + 1)])
    # Momentum NON arrondi : la décision doit utiliser la même valeur que la recette.
    # L'arrondi se fait uniquement à l'affichage.
    return (actuel / ref - 1) * 100, round(actuel, 2)


def charger_etat():
    if os.path.exists(FICHIER_ETAT):
        with open(FICHIER_ETAT, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"poche_rotative": None, "date": None, "historique": []}


def sauvegarder_etat(etat):
    with open(FICHIER_ETAT, "w", encoding="utf-8") as f:
        json.dump(etat, f, ensure_ascii=False, indent=2)


def decider_poche_rotative(momentums, position_actuelle):
    """
    momentums : {"World": (mom, cours), "USA": (mom, cours)}
    Retourne la cible de la poche rotative : "World", "USA" ou "Cash".
    """
    classement = sorted(momentums.items(), key=lambda x: x[1][0], reverse=True)
    meilleur, (mom_meilleur, _) = classement[0]

    # Momentum absolu : si le meilleur est négatif, on se met à l'abri
    if mom_meilleur <= 0:
        return "Cash"

    # Anti-whipsaw : on garde la position en cours si elle est encore positive
    # et que le challenger ne la bat pas d'au moins BUFFER_SWITCH
    if position_actuelle in momentums:
        mom_actuel = momentums[position_actuelle][0]
        if mom_actuel > 0 and mom_meilleur < mom_actuel + BUFFER_SWITCH * 100:
            return position_actuelle

    return meilleur


def gerer_portefeuille_dm(momentums, poche, now):
    """
    Portefeuille virtuel V5 (cœur) : 10 000€ au départ, suit l'allocation Dual Momentum.
    Rééquilibré à chaque revue mensuelle. Le briefing le valorise ensuite chaque jour.
    Stocke les parts d'ETF pour permettre la valorisation quotidienne.
    """
    world_px = momentums["World"][1]
    usa_px   = momentums["USA"][1]
    today    = now.date().isoformat()

    if os.path.exists(FICHIER_PF_DM):
        with open(FICHIER_PF_DM, "r", encoding="utf-8") as f:
            pf = json.load(f)
    else:
        pf = {"date_init": today, "capital_depart": CAPITAL_DEPART,
              "units_world": 0.0, "units_usa": 0.0, "cash": 0.0,
              "historique_valeur": {}}

    # Le refuge monétaire rapporte : on accroît le cash détenu d'un mois d'intérêts
    # avant de valoriser (approx mensuelle du taux €STR du fonds PEA Euro Court Terme).
    if pf["historique_valeur"] and pf.get("cash", 0) > 0:
        pf["cash"] = round(pf["cash"] * (1 + MONETAIRE_TAUX_ANNUEL / 12), 2)

    # Valeur courante (marquée au prix du jour) avant rééquilibrage
    if pf["historique_valeur"]:
        valeur = pf["units_world"] * world_px + pf["units_usa"] * usa_px + pf["cash"]
    else:
        valeur = pf["capital_depart"]

    # Rééquilibrage vers l'allocation cible (le total ne change pas, frais négligés)
    alloc = construire_allocation(poche)   # pourcentages
    w_eur = valeur * alloc.get("World", 0) / 100
    u_eur = valeur * alloc.get("USA", 0) / 100
    c_eur = valeur * alloc.get("Cash", 0) / 100
    pf["units_world"] = round(w_eur / world_px, 6)
    pf["units_usa"]   = round(u_eur / usa_px, 6) if u_eur > 0 else 0.0
    pf["cash"]        = round(c_eur, 2)
    pf["historique_valeur"][today] = round(valeur, 2)
    pf["dernier_cours"] = {"World": world_px, "USA": usa_px}

    with open(FICHIER_PF_DM, "w", encoding="utf-8") as f:
        json.dump(pf, f, ensure_ascii=False, indent=2)

    perf = (valeur - CAPITAL_DEPART) / CAPITAL_DEPART * 100
    return round(valeur, 2), round(perf, 2), pf["date_init"]


# ─── SUIVI ETF FACTEUR (Quality/Low Vol Europe) — ajout du 01/11 ──────────────
# Recommandation chiffrée le 29/10 (piste5_etf_facteur.py) pour remplacer le
# satellite stock-picking : sur 10 ans ET sur la fenêtre exacte du satellite,
# les deux ETF battent le CAC 40 ET le satellite, sans aucun trading. Restait
# un calcul ponctuel ; transformé ici en suivi mensuel buy & hold (zéro euro
# réel, zéro trading, juste accumuler un historique comparable au cœur DM
# plutôt que de refaire le calcul à la main chaque fois qu'on veut un chiffre
# à jour). Aucune décision d'allocation réelle : Arnaud décide, pas l'agent.

FICHIER_ETF_FACTEUR = "etf_facteur_portefeuille.json"
ETF_FACTEUR = {"Quality Europe": "EQUA.PA", "Low Vol Europe": "EVOE.PA"}


def gerer_portefeuille_etf_facteur(now):
    today = now.date().isoformat()
    if os.path.exists(FICHIER_ETF_FACTEUR):
        with open(FICHIER_ETF_FACTEUR, "r", encoding="utf-8") as f:
            pf = json.load(f)
    else:
        pf = {"date_init": today, "capital_depart": CAPITAL_DEPART, "historique_valeur": {}}

    # Fenêtre de 3 mois : EQUA.PA (Quality Europe) est peu liquide et Yahoo n'y a parfois
    # aucune barre sur 5 jours (dernière barre du 09/12 vue le 22/12). On prend le dernier
    # cours connu et on trace sa date ; au-delà de 10 jours on le signale.
    prix, dates_cours = {}, {}
    for nom, ticker in ETF_FACTEUR.items():
        try:
            h = yf.Ticker(ticker).history(period="3mo")["Close"].dropna()
            if not h.empty:
                prix[nom] = float(h.iloc[-1])
                dates_cours[nom] = h.index[-1].date().isoformat()
                age = (now.date() - h.index[-1].date()).days
                if age > 10:
                    print(f"  ETF facteur {nom} : dernier cours vieux de {age} jours ({dates_cours[nom]})")
        except Exception as e:
            print(f"  ETF facteur {nom} : indisponible ({e})")

    if len(prix) < len(ETF_FACTEUR):
        print("  ETF facteur : prix incomplets, pas de mise à jour ce mois-ci")
        return None

    if "units" not in pf:
        budget_par_etf = pf["capital_depart"] / len(prix)
        pf["units"] = {nom: round(budget_par_etf / p, 6) for nom, p in prix.items()}

    valeur = sum(pf["units"].get(nom, 0) * p for nom, p in prix.items())
    pf["historique_valeur"][today] = round(valeur, 2)
    pf["dernier_cours"] = prix
    pf["date_dernier_cours"] = dates_cours

    with open(FICHIER_ETF_FACTEUR, "w", encoding="utf-8") as f:
        json.dump(pf, f, ensure_ascii=False, indent=2)

    perf = (valeur - pf["capital_depart"]) / pf["capital_depart"] * 100
    return round(valeur, 2), round(perf, 2)


# ─── SUIVI RISK PARITY INTER-POCHES — ajout du 01/11 ──────────────────────────
# Cadre calculé le 29/10 (piste4_risk_parity_poches.py) : répartir le capital
# RÉEL futur entre poches à edge positif (cœur DM, Crypto DM) par inverse de
# leur volatilité réalisée, plutôt qu'un pourcentage choisi à la main. Le
# satellite reste exclu (edge net négatif prouvé, le risk parity est agnostique
# au rendement et lui redonnerait du capital à tort). Recalculé chaque mois
# avec la volatilité TRAILING réelle des deux poches, pas figé une fois pour
# toutes. Rien n'est déplacé : c'est un chiffre de référence, pas une action.

FICHIER_RISK_PARITY = "risk_parity_poches.json"


def volatilite_annualisee(historique_valeur, n_derniers, facteur_annualisation):
    """Écart-type des rendements successifs sur les n_derniers points connus,
    annualisé par facteur_annualisation. ATTENTION fréquence : le cœur DM est
    marqué au marché CHAQUE JOUR (facteur 252), Crypto DM seulement une fois
    par mois (facteur 12) — appliquer le même facteur aux deux aurait sous-
    estimé la vol du cœur d'un ordre de grandeur (bug corrigé le 01/11, avant
    le premier test de cette fonction)."""
    dates = sorted(historique_valeur.keys())
    vals = [historique_valeur[d] for d in dates if isinstance(historique_valeur[d], (int, float))]
    vals = vals[-n_derniers:]
    if len(vals) < 3:
        return None, "historique trop court"
    rends = [(vals[i] / vals[i - 1] - 1) for i in range(1, len(vals)) if vals[i - 1] > 0]
    if len(rends) < 2:
        return None, "historique trop court"
    moy = sum(rends) / len(rends)
    var = sum((r - moy) ** 2 for r in rends) / (len(rends) - 1)
    vol = (var ** 0.5) * (facteur_annualisation ** 0.5)
    if vol < 1e-6:
        return 0.0, "poche immobile sur la fenêtre (volatilité réalisée nulle, ex. refuge stablecoin)"
    return vol, None


def calculer_risk_parity(now):
    today = now.date().isoformat()

    def _charger(fichier):
        if os.path.exists(fichier):
            with open(fichier, "r", encoding="utf-8") as f:
                return json.load(f)
        return {}

    vol_coeur, msg_coeur = volatilite_annualisee(
        (_charger(FICHIER_PF_DM) or {}).get("historique_valeur", {}), n_derniers=60, facteur_annualisation=252)
    vol_crypto, msg_crypto = volatilite_annualisee(
        (_charger("crypto_dm_portefeuille.json") or {}).get("historique_valeur", {}), n_derniers=6, facteur_annualisation=12)

    if vol_coeur is None or vol_crypto is None:
        print(f"  Risk parity : pas calculable (cœur : {msg_coeur or 'ok'} ; crypto : {msg_crypto or 'ok'})")
        return None
    if vol_coeur == 0 or vol_crypto == 0:
        print(f"  Risk parity : une poche est immobile ({msg_coeur or msg_crypto}), "
              f"le poids inverse-vol n'a pas de sens tant que les deux ne bougent pas")
        return None

    inv = {"coeur_dm": 1 / vol_coeur, "crypto_dm": 1 / vol_crypto}
    total = sum(inv.values())
    poids = {k: round(v / total * 100, 1) for k, v in inv.items()}

    log = _charger(FICHIER_RISK_PARITY)
    historique = log.get("historique", [])
    historique.append({"date": today, "vol_coeur_pct": round(vol_coeur * 100, 1),
                        "vol_crypto_pct": round(vol_crypto * 100, 1), "poids": poids})
    historique = historique[-24:]
    with open(FICHIER_RISK_PARITY, "w", encoding="utf-8") as f:
        json.dump({"date": today, "poids_actuel": poids, "historique": historique},
                   f, ensure_ascii=False, indent=2)
    return poids


def construire_allocation(poche_rotative):
    """Combine le socle permanent (SOCLE_PONDERATION sur World) et la poche
    rotative (le reste) en allocation finale. À socle 0, c'est du GEM pur."""
    socle_pct = SOCLE_PONDERATION * 100
    rot_pct   = 100.0 - socle_pct
    alloc = {}
    if socle_pct > 0:
        alloc[SOCLE] = socle_pct
    cle = "Cash" if poche_rotative == "Cash" else poche_rotative
    alloc[cle] = alloc.get(cle, 0) + rot_pct
    return alloc


def formater_alloc(alloc):
    parts = []
    for actif, pct in alloc.items():
        if actif == "Cash":
            parts.append(f"{pct:.0f}% {ETF_MONETAIRE}")
        else:
            parts.append(f"{pct:.0f}% {UNIVERS[actif]['etf_achat']}")
    return " + ".join(parts)


def envoyer_email(sujet, html):
    if not ZOHO_PASSWORD or not DESTINATAIRES:
        print("  Pas de mot de passe / destinataire — email non envoyé")
        return
    msg = MIMEMultipart("alternative")
    msg["Subject"] = sujet
    msg["From"]    = ZOHO_EMAIL
    msg["To"]      = ", ".join(DESTINATAIRES)
    msg.attach(MIMEText(html, "html", "utf-8"))
    with smtplib.SMTP(ZOHO_SMTP, ZOHO_PORT) as serveur:
        serveur.starttls()
        serveur.login(ZOHO_EMAIL, ZOHO_PASSWORD)
        serveur.sendmail(ZOHO_EMAIL, DESTINATAIRES, msg.as_string())
    print(f"  Email envoyé à {', '.join(DESTINATAIRES)}")


def generer_html(now, momentums, ancienne, nouvelle, alloc_av, alloc_ap, action):
    couleur_action = "#b71c1c" if action == "BASCULE" else "#2e7d32"
    lignes_mom = ""
    for actif, (mom, cours) in momentums.items():
        c = "#2e7d32" if mom > 0 else "#c62828"
        lignes_mom += f"""<tr style='border-bottom:1px solid #eee;'>
          <td style='padding:8px 10px;font-weight:500;'>{UNIVERS[actif]['etf_achat']}</td>
          <td style='padding:8px 10px;text-align:right;color:{c};font-weight:600;'>{mom:+.1f}%</td>
        </tr>"""

    if action == "BASCULE":
        bloc_action = f"""<div style='background:#fff3e0;border-left:4px solid #e65100;padding:14px 16px;border-radius:6px;'>
          <p style='margin:0;font-weight:600;color:#e65100;'>Action ce mois-ci : bascule de la poche rotative</p>
          <p style='margin:8px 0 0;font-size:14px;'>Vends <strong>{ancienne}</strong>, achète <strong>{nouvelle}</strong>.</p>
        </div>"""
    else:
        bloc_action = f"""<div style='background:#e8f5e9;border-left:4px solid #2e7d32;padding:14px 16px;border-radius:6px;'>
          <p style='margin:0;font-weight:600;color:#2e7d32;'>Rien à faire ce mois-ci.</p>
          <p style='margin:8px 0 0;font-size:14px;'>La poche rotative reste sur <strong>{nouvelle}</strong>.</p>
        </div>"""

    return f"""<html><body style='font-family:Arial,sans-serif;max-width:640px;margin:auto;padding:20px;color:#222;'>
<div style='background:linear-gradient(135deg,#0f6e56,#1d9e75);color:white;padding:16px 20px;border-radius:8px 8px 0 0;'>
  <h2 style='margin:0;font-size:18px;'>Conseiller Dual Momentum — revue mensuelle</h2>
  <p style='margin:6px 0 0;font-size:12px;opacity:0.9;'>{now.strftime('%d/%m/%Y')} — cœur du patrimoine (hybride 50/50)</p>
</div>
<div style='border:1px solid #ddd;border-top:none;padding:20px;border-radius:0 0 8px 8px;'>
  {bloc_action}
  <h3 style='font-size:14px;margin:20px 0 8px;'>Allocation cible</h3>
  <p style='font-size:15px;margin:0;padding:10px 12px;background:#f5f5f5;border-radius:6px;'>{formater_alloc(alloc_ap)}</p>
  <h3 style='font-size:14px;margin:20px 0 8px;'>Momentum 12 mois</h3>
  <table style='width:100%;border-collapse:collapse;font-size:14px;'>
    <thead><tr style='background:#f5f5f5;'>
      <th style='padding:8px 10px;text-align:left;'>Actif</th>
      <th style='padding:8px 10px;text-align:right;'>Perf 12 mois</th>
    </tr></thead>
    <tbody>{lignes_mom}</tbody>
  </table>
  <p style='margin-top:16px;font-size:12px;color:#999;'>
    Règle : le capital suit le meilleur momentum 12 mois (World ou USA), ou se met au
    monétaire si tout baisse. Socle World permanent : {int(SOCLE_PONDERATION*100)}%.
    Revue le 1er de chaque mois. Ceci est une aide à la décision, tu restes maître de tes ordres.
  </p>
</div>
</body></html>"""


if __name__ == "__main__":
    now = datetime.datetime.now(TZ_PARIS)
    print(f"Agent Dual Momentum — {now.date()} {now.strftime('%H:%M')} (Paris)")

    print("Calcul des momentums 12 mois...")
    momentums = {}
    for actif, cfg in UNIVERS.items():
        mom, cours = momentum_12m(cfg["proxy"])
        momentums[actif] = (mom, cours)
        print(f"  {actif:6} ({cfg['proxy']}) : {mom:+.1f}% sur 12 mois")

    etat = charger_etat()
    ancienne_poche = etat.get("poche_rotative")

    nouvelle_poche = decider_poche_rotative(momentums, ancienne_poche)
    print(f"Poche rotative : {ancienne_poche} -> {nouvelle_poche}")

    action = "BASCULE" if (ancienne_poche is not None and nouvelle_poche != ancienne_poche) else "RIEN"

    alloc_avant = construire_allocation(ancienne_poche) if ancienne_poche else {}
    alloc_apres = construire_allocation(nouvelle_poche)

    def libelle(poche):
        if poche is None:   return "—"
        if poche == "Cash": return ETF_MONETAIRE
        return UNIVERS[poche]["etf_achat"]

    # Mise à jour de l'état
    etat["poche_rotative"] = nouvelle_poche
    etat["date"] = now.date().isoformat()
    etat.setdefault("historique", []).append({
        "date": now.date().isoformat(),
        "poche": nouvelle_poche,
        "momentums": {k: round(v[0], 1) for k, v in momentums.items()},
    })
    etat["historique"] = etat["historique"][-36:]
    sauvegarder_etat(etat)

    # Portefeuille virtuel V5 (cœur)
    pf_valeur, pf_perf, pf_date_init = gerer_portefeuille_dm(momentums, nouvelle_poche, now)
    print(f"Portefeuille V5 : {pf_valeur}€ ({pf_perf:+.2f}% depuis {pf_date_init})")

    print("Suivi ETF facteur (Quality/Low Vol Europe)...")
    etf = gerer_portefeuille_etf_facteur(now)
    if etf:
        print(f"  Valeur : {etf[0]}€ ({etf[1]:+.2f}%)")

    print("Risk parity inter-poches (cœur DM / Crypto DM, cadre du 29/10)...")
    poids_rp = calculer_risk_parity(now)
    if poids_rp:
        print(f"  Poids recommandé : {poids_rp}")

    # Statut court pour le briefing quotidien
    statut = {
        "date": now.date().isoformat(),
        "allocation": formater_alloc(alloc_apres),
        "poche_rotative": nouvelle_poche,
        "momentums": {k: round(v[0], 1) for k, v in momentums.items()},
        "derniere_action": action,
        "pf_valeur": pf_valeur,
        "pf_perf": pf_perf,
        "pf_date_init": pf_date_init,
    }
    with open(FICHIER_STATUT, "w", encoding="utf-8") as f:
        json.dump(statut, f, ensure_ascii=False, indent=2)

    print(f"Allocation cible : {formater_alloc(alloc_apres)}")

    print("Envoi email mensuel...")
    sujet = (f"Dual Momentum — {'BASCULE ' + libelle(ancienne_poche) + ' vers ' + libelle(nouvelle_poche) if action == 'BASCULE' else 'rien a faire'} "
             f"— {now.strftime('%m/%Y')}")
    html = generer_html(now, momentums, libelle(ancienne_poche), libelle(nouvelle_poche),
                        alloc_avant, alloc_apres, action)
    envoyer_email(sujet, html)

    print("Terminé.")
