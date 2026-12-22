"""Moteur de test sur l'HISTORIQUE des cours pour le Chercheur (22/12/2026).

Pourquoi : le Chercheur ne testait que les 90 derniers jours de signaux, donc des horizons
de 5 à 20 jours. Les approches « lentes » (acheter une bonne entreprise qui a baissé et tenir
5 mois, dérive après une grosse hausse sur gros volume, valeurs calmes rééquilibrées chaque
mois) demandent des années de cours. Ce module les construit à partir des cours Yahoo.

Règles anti-triche (toutes dans le code) :
  - aucun regard sur l'avenir : un signal calculé à la clôture du jour t n'est exécuté
    qu'à la clôture du jour t+1 (décalage d'un jour systématique) ;
  - rendement mesuré contre la moyenne de TOUT l'univers sur la même période (on ne prend pas
    la hausse du marché pour un talent) ;
  - un événement par valeur et par période de refroidissement (pas de doublons qui gonflent n).

LIMITE ASSUMÉE, écrite dans chaque verdict : l'univers est le CAC actuel. Les valeurs qui ont
été sorties de l'indice (faillites, chutes) sont absentes : c'est le biais du survivant, qui
FLATTE les stratégies d'achat sur baisse. Un résultat positif ici est donc à lire avec méfiance.

Fonctions pures (pandas), sans réseau, sauf charger_historique().
"""
import math

import pandas as pd


def charger_historique(valeurs, debut="2014-06-01"):
    """valeurs : dict nom -> ticker. Renvoie (closes, volumes) DataFrames (colonnes = noms).
    Clôtures ajustées des dividendes (rendement total). Réseau : seule fonction impure."""
    import yfinance as yf
    closes, volumes = {}, {}
    for nom, ticker in valeurs.items():
        try:
            h = yf.Ticker(ticker).history(start=debut)
            if h is None or h.empty:
                continue
            h = h[~h.index.duplicated(keep="last")]
            h.index = pd.to_datetime(h.index).tz_localize(None).normalize()
            closes[nom] = h["Close"].dropna()
            volumes[nom] = h["Volume"].reindex(closes[nom].index)
        except Exception as e:
            print(f"  {nom} : historique indisponible ({e})")
    return pd.DataFrame(closes).sort_index(), pd.DataFrame(volumes).sort_index()


def univers_suffisant(closes, min_valeurs=30, min_annees=5):
    """Vrai si assez de valeurs ont assez d'historique pour que le test ait un sens."""
    if closes is None or closes.empty:
        return False
    jours_min = int(min_annees * 252)
    return int((closes.count() >= jours_min).sum()) >= min_valeurs


def rendements_futurs(closes, h):
    """fwd[t, nom] = rendement en % entre la clôture du jour t et celle du jour t+h."""
    return (closes.shift(-h) / closes - 1.0) * 100.0


def moyenne_univers(fwd):
    """Rendement moyen de tout l'univers disponible ce jour-là (la référence)."""
    return fwd.mean(axis=1, skipna=True)


def _refroidissement(dates_evt, ecart):
    """Garde un événement, saute les suivants de la même valeur tant que l'écart est trop court."""
    gardes, dernier = [], None
    for i in dates_evt:
        if dernier is None or i - dernier >= ecart:
            gardes.append(i)
            dernier = i
    return gardes


def evenements_baisse(closes, seuil=-0.20, fenetre=252, refroidissement=100):
    """Jour où une valeur passe à -20 % ou plus sous son plus haut des 252 derniers jours
    (franchissement : la veille elle était au-dessus du seuil). Renvoie [(indice_jour, nom)]."""
    plus_haut = closes.rolling(fenetre, min_periods=int(fenetre * 0.8)).max()
    dd = closes / plus_haut - 1.0
    franchit = (dd <= seuil) & (dd.shift(1) > seuil)
    evts = []
    for nom in closes.columns:
        idx = [i for i, v in enumerate(franchit[nom].values) if v]
        evts += [(i, nom) for i in _refroidissement(idx, refroidissement)]
    return sorted(evts)


def evenements_saut_volume(closes, volumes, saut=0.04, mult_volume=2.0, fenetre_vol=20, refroidissement=60):
    """Jour de hausse brusque (>= +4 %) sur un volume >= 2 fois la moyenne des 20 jours
    PRÉCÉDENTS. Proxy d'une bonne surprise (résultats, annonce). Renvoie [(indice_jour, nom)]."""
    rend = closes.pct_change()
    vol_moy = volumes.rolling(fenetre_vol, min_periods=fenetre_vol).mean().shift(1)
    cond = (rend >= saut) & (volumes >= mult_volume * vol_moy)
    evts = []
    for nom in closes.columns:
        idx = [i for i, v in enumerate(cond[nom].fillna(False).values) if v]
        evts += [(i, nom) for i in _refroidissement(idx, refroidissement)]
    return sorted(evts)


def observations_evenements(evts, closes, h, tag):
    """Une observation par événement. ENTRÉE à la clôture du jour t+1 (décalage anti-regard-futur),
    sortie h jours plus tard. exces = rendement moins la moyenne de l'univers sur la MÊME fenêtre.
    Format compatible avec le Chercheur : {"date", "nom", "tag", "exces": {h: valeur}}."""
    fwd = rendements_futurs(closes, h)
    fwd_entree = fwd.shift(-1)   # ligne t -> rendement de t+1 à t+1+h
    univ = moyenne_univers(fwd_entree)
    dates = closes.index
    obs = []
    for i, nom in evts:
        if i + 1 >= len(dates):
            continue
        r = fwd_entree[nom].iloc[i]
        u = univ.iloc[i]
        if pd.isna(r) or pd.isna(u):
            continue
        obs.append({"date": dates[i + 1].strftime("%Y-%m-%d"), "nom": nom, "tag": tag,
                    "exces": {h: float(r) - float(u)}, "rends": {h: float(r)}})
    return obs


def portefeuille_mensuel_basse_vol(closes, n=10, fenetre_vol=60, pas=21, frais=1.0):
    """Chaque 21 jours de bourse : les n valeurs les MOINS volatiles (écart-type des rendements
    quotidiens des 60 derniers jours), équipondérées, achetées à la clôture du jour suivant.
    Frais : 1 point d'aller-retour sur la PART RENOUVELÉE seulement (une valeur gardée d'un mois
    à l'autre ne paie rien). Renvoie une liste de périodes :
    {"date", "rend_ptf", "rend_univ", "exces_net", "turnover", "noms"}."""
    rend = closes.pct_change()
    vol = rend.rolling(fenetre_vol, min_periods=int(fenetre_vol * 0.9)).std()
    dates = closes.index
    sorties, precedent = [], set()
    debut = fenetre_vol + 1
    for t in range(debut, len(dates) - pas - 1, pas):
        v = vol.iloc[t].dropna()
        entree, sortie = closes.iloc[t + 1], closes.iloc[t + 1 + pas]
        valides = [nm for nm in v.index if pd.notna(entree.get(nm)) and pd.notna(sortie.get(nm))]
        if len(valides) < max(n * 2, 20):
            continue
        choisis = list(v[valides].sort_values().index[:n])
        r_ind = {nm: (sortie[nm] / entree[nm] - 1.0) * 100.0 for nm in valides}
        rend_ptf = sum(r_ind[nm] for nm in choisis) / len(choisis)
        rend_univ = sum(r_ind.values()) / len(r_ind)
        turnover = len(set(choisis) - precedent) / len(choisis)
        cout = frais * turnover
        sorties.append({"date": dates[t + 1].strftime("%Y-%m-%d"), "rend_ptf": rend_ptf,
                        "rend_univ": rend_univ, "exces_net": rend_ptf - rend_univ - cout,
                        "turnover": turnover, "noms": choisis})
        precedent = set(choisis)
    return sorties


def stats_risque(rendements_pct):
    """Contexte descriptif (pas un critère de verdict) : volatilité annualisée (rendements mensuels
    en %) et pire mois. rendements_pct : liste de rendements mensuels en %."""
    if len(rendements_pct) < 2:
        return None
    m = sum(rendements_pct) / len(rendements_pct)
    var = sum((x - m) ** 2 for x in rendements_pct) / (len(rendements_pct) - 1)
    return {"vol_annualisee_pct": round(math.sqrt(var) * math.sqrt(12), 2),
            "pire_mois_pct": round(min(rendements_pct), 2)}
