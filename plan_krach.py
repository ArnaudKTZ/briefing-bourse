"""Plan krach : rappel de la règle écrite à froid (context/PLAN_KRACH.md, validé 22/12/2026).

Mesure la baisse du World (CW8.PA, clôtures) depuis son plus haut. Le bloc n'est visible
dans le briefing et la PWA que si la baisse atteint un palier (-10, -20, -30 %).
Information et rappel de comportement, jamais un signal de vente ou d'achat.
"""
import datetime
import json
import os

FICHIER = "plan_krach.json"
TICKER = "CW8.PA"
PALIERS = [  # (seuil en %, titre, consigne), du plus grave au plus léger
    (-30.0, "Baisse de 30 % ou plus",
     "Je ne vends rien. Éventuellement j'ajoute de l'épargne dont je n'ai pas besoin avant 5 ans."),
    (-20.0, "Baisse de 20 % ou plus",
     "Je ne vends rien. Je continue mes versements (je rachète moins cher)."),
    (-10.0, "Baisse de 10 % ou plus",
     "Rien à faire. C'est normal, ça arrive presque chaque année."),
]
RAPPEL = ("Règle absolue : je ne vends jamais à cause d'une baisse. "
          "Pas de décision le jour même, j'attends 48 h et je relis context/PLAN_KRACH.md.")
SAUT_SUSPECT = 12.0  # un mouvement d'un jour au-delà de ce seuil = probable cours Yahoo aberrant


def palier_pour(drawdown_pct):
    """Renvoie (seuil, titre, consigne) du palier atteint, ou None."""
    for seuil, titre, consigne in PALIERS:
        if drawdown_pct <= seuil:
            return seuil, titre, consigne
    return None


def calculer(closes):
    """closes : liste de (date_iso, cours) triée. Renvoie le dict d'état (sans palier si rien)."""
    pts = [(d, float(c)) for d, c in closes if c is not None and c == c and c > 0]
    if len(pts) < 2:
        raise ValueError("historique insuffisant")
    date_haut, plus_haut = max(pts, key=lambda x: x[1])
    date_der, cours = pts[-1]
    veille = pts[-2][1]
    saut = (cours / veille - 1) * 100
    dd = (cours / plus_haut - 1) * 100
    etat = {
        "maj": datetime.date.today().isoformat(),
        "ticker": TICKER,
        "plus_haut": round(plus_haut, 2),
        "date_plus_haut": date_haut,
        "cours": round(cours, 2),
        "date_cours": date_der,
        "drawdown_pct": round(dd, 2),
        "suspect": abs(saut) > SAUT_SUSPECT,
        "palier": None,
    }
    p = palier_pour(round(dd, 2))  # arrondi : -10,000 exact doit déclencher le palier
    if p and not etat["suspect"]:
        etat["palier"] = {"seuil": p[0], "titre": p[1], "consigne": p[2], "rappel": RAPPEL}
    return etat


def mettre_a_jour():
    """Télécharge l'historique du World, écrit plan_krach.json. Renvoie l'état ou None si échec."""
    try:
        import yfinance as yf
        h = yf.Ticker(TICKER).history(period="max")["Close"].dropna()
        closes = [(d.strftime("%Y-%m-%d"), v) for d, v in h.items()]
        etat = calculer(closes)
        with open(FICHIER, "w", encoding="utf-8") as f:
            json.dump(etat, f, ensure_ascii=False, indent=2)
        return etat
    except Exception as e:
        print(f"  WARN plan krach : {e}")
        return None


def generer_html_plan_krach(etat=None):
    """Bloc du briefing : vide tant que le World n'a pas perdu au moins 10 % depuis son plus haut."""
    if etat is None:
        etat = mettre_a_jour()
    if not etat or not etat.get("palier"):
        return ""
    p = etat["palier"]
    dh = etat["date_plus_haut"]
    return f"""
<div style='margin:0 0 16px;padding:14px 16px;background:#fff4e5;border-left:4px solid #e65100;border-radius:6px;'>
  <p style='margin:0;font-size:13px;font-weight:bold;color:#bf360c;'>Plan krach : {p['titre']}</p>
  <p style='margin:6px 0 0;font-size:13px;'>Le World est à <b>{etat['drawdown_pct']:.1f} %</b> de son plus haut
  ({etat['plus_haut']:.2f} € le {dh[8:10]}/{dh[5:7]}/{dh[2:4]}, cours actuel {etat['cours']:.2f} €).</p>
  <p style='margin:6px 0 0;font-size:13px;'><b>Ce que j'ai décidé à froid :</b> {p['consigne']}</p>
  <p style='margin:6px 0 0;font-size:12px;color:#555;'>{p['rappel']}</p>
</div>"""
