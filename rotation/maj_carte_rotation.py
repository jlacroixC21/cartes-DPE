#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Mise à jour automatique des cartes « Taux de rotation des ventes » (une par ville).

Ce que fait le script :
  1. télécharge les ventes DVF géolocalisées de la commune (data.gouv.fr) ;
  2. recalcule le taux de rotation par quartier IRIS et les prévisions de ventes ;
  3. régénère carte-rotation-<ville>.html à partir du modèle, pour chaque fichier ref_<ville>.json du dossier ;
  4. si DOSSIER_DEPOT est renseigné : copie la carte dans le dépôt GitHub local
     et la publie (git add / commit / push), comme les cartes DPE.

Aucune bibliothèque à installer : Python 3.8+ suffit.
Fichiers attendus dans le même dossier : modele_carte_rotation.html et un ref_<ville>.json par ville

Lancement :  python maj_carte_rotation.py                 (toutes les villes, publie si DOSSIER_DEPOT est renseigné)
             python maj_carte_rotation.py nanterre        (une seule ville)
             python maj_carte_rotation.py --sans-git      (génère seulement les fichiers)
"""
import unicodedata
import csv, collections, datetime, io, json, math, os, re, shutil, statistics, subprocess, sys, urllib.parse, urllib.request, urllib.error

# ----------------------------------------------------------------------------
# RÉGLAGES — à adapter une seule fois
# ----------------------------------------------------------------------------
# Dossier local du dépôt GitHub « cartes-DPE » (celui que votre script DPE pousse).
# Exemple : r"C:\Users\Julien\Documents\cartes-DPE"   — laisser vide pour ne pas publier.
DOSSIER_DEPOT = r""
SEUIL_BLOC = 6          # ventes en bloc exclues à partir de N logements dans un même acte
# Valeurs par défaut de l'onglet « Prévisionnel » (modifiables ensuite dans la carte)
TAUX_HONORAIRES = 5.0   # % TTC du prix de vente
PART_DE_MARCHE = 4.9    # % des ventes de logements de la commune captées par vos agences
OBJECTIF_PART = 10.0    # % visé
# ----------------------------------------------------------------------------

ICI = os.path.dirname(os.path.abspath(__file__))
REF = COMMUNE = VILLE = CP = SLUG = NOM_FICHIER = DPE_CACHE = None
IRIS, LOG, CODES = [], {}, []


def charger_ville(chemin):
    """Charge le fichier de référence d'une ville (quartiers, logements, voisins, rues)."""
    global REF, COMMUNE, VILLE, CP, SLUG, NOM_FICHIER, DPE_CACHE, IRIS, LOG, CODES
    REF = json.load(open(chemin, encoding="utf-8"))
    COMMUNE, VILLE, CP, SLUG = REF["commune"], REF["nom"], REF["cp"], REF["slug"]
    NOM_FICHIER = "carte-rotation-%s.html" % SLUG
    DPE_CACHE = os.path.join(ICI, "dpe_%s.csv" % COMMUNE)
    IRIS = REF["iris"]
    LOG = REF["log"]
    CODES = [z["code"] for z in IRIS]
URL_DVF = "https://files.data.gouv.fr/geo-dvf/latest/csv/{an}/communes/{dep}/{com}.csv"
URL_DPE = "https://data.ademe.fr/data-fair/api/v1/datasets/dpe03existant/lines"
URL_RNIC = "https://opendata.koumoul.com/data-fair/api/v1/datasets/rnic/lines"
SEUIL_CAMPAGNE = 8      # DPE à la même adresse le même mois à partir duquel on parle de campagne de diagnostics
JOURS_ALERTES = 90      # DPE récents affichés dans l'onglet Suivi DPE


def log(*a):
    print(datetime.datetime.now().strftime("%H:%M:%S"), *a, flush=True)


# ---------------------------------------------------------------- 1. DVF ----
def telecharger_dvf():
    """Renvoie toutes les lignes DVF disponibles (5 dernières années publiées).
    Chaque fichier téléchargé est gardé dans le dossier « donnees » : si le site ne répond pas,
    la carte est refaite avec la dernière version téléchargée."""
    dossier = os.path.join(ICI, "donnees")
    os.makedirs(dossier, exist_ok=True)
    lignes, annees, panne = [], [], None
    an_max = datetime.date.today().year
    for an in range(an_max - 7, an_max + 1):
        cache = os.path.join(dossier, "dvf_%s_%d.csv" % (COMMUNE, an))
        url = URL_DVF.format(an=an, dep=COMMUNE[:2], com=COMMUNE)
        txt = None
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "maj-carte-rotation"})
            with urllib.request.urlopen(req, timeout=120) as r:
                txt = r.read().decode("utf-8")
            with open(cache, "w", encoding="utf-8") as f:
                f.write(txt)
        except urllib.error.HTTPError as e:
            if e.code not in (403, 404):
                panne = e
            if os.path.exists(cache) and e.code not in (403, 404):
                txt = open(cache, encoding="utf-8").read()
        except Exception as e:
            panne = e
            if os.path.exists(cache):
                txt = open(cache, encoding="utf-8").read()
        if not txt:
            continue
        rows = list(csv.DictReader(io.StringIO(txt)))
        if rows:
            lignes += rows
            annees.append(an)
            log("DVF %d : %d lignes" % (an, len(rows)))
    if panne:
        log("DVF : site indisponible (%s), fichiers déjà téléchargés utilisés" % panne)
    if not lignes:
        raise SystemExit("Aucune donnée DVF disponible : vérifiez la connexion internet.")
    return lignes, annees


# ------------------------------------------------------ 2. ventes par IRIS ----


def _dans(x, y, ring):
    ins = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            ins = not ins
        j = i
    return ins


def _centre(z):
    r = z["g"][0][0]
    return sum(p[0] for p in r) / len(r), sum(p[1] for p in r) / len(r)


def iris_de(lo, la):
    for z in IRIS:
        for poly in z["g"]:
            if _dans(lo, la, poly[0]) and not any(_dans(lo, la, h) for h in poly[1:]):
                return z["code"]
    return min(IRIS, key=lambda z: (_centre(z)[0] - lo) ** 2 * 0.43 + (_centre(z)[1] - la) ** 2)["code"]


ABREV = {"Av": "Avenue", "Bd": "Boulevard", "Pl": "Place", "Imp": "Impasse", "All": "Allée", "Sq": "Square",
         "Vla": "Villa", "Pas": "Passage", "Rte": "Route", "Che": "Chemin", "Cite": "Cité", "Rpt": "Rond-Point",
         "Crs": "Cours", "Sen": "Sente", "Res": "Résidence", "Qu": "Quai"}
MOTS = {"Doc": "Docteur", "Gen": "Général", "Mal": "Maréchal", "Pdt": "Président", "St": "Saint", "Ste": "Sainte",
        "Eglise": "Église", "Manege": "Manège", "Cdt": "Commandant", "Col": "Colonel", "Cap": "Capitaine",
        "Prof": "Professeur", "Republique": "République", "Barbes": "Barbès", "Peri": "Péri", "Jaures": "Jaurès",
        "Emile": "Émile", "Etienne": "Étienne", "Edouard": "Édouard", "Eugene": "Eugène", "Leon": "Léon",
        "Leger": "Léger", "Theophile": "Théophile", "General": "Général", "Marechal": "Maréchal",
        "Liberation": "Libération", "Resistance": "Résistance", "Sebastien": "Sébastien", "Frederic": "Frédéric",
        "Moliere": "Molière", "Fenelon": "Fénelon", "Perier": "Périer", "Etats": "États", "Solidarite": "Solidarité",
        "Rene": "René", "Andre": "André", "Felix": "Félix", "Cecile": "Cécile", "Carves": "Carvès",
        "Chenier": "Chénier", "Legion": "Légion", "Sevigne": "Sévigné", "Jerome": "Jérôme", "Leopold": "Léopold",
        "Clement": "Clément", "Mace": "Macé", "Elise": "Élise", "Aime": "Aimé", "Cesaire": "Césaire"}
PETITS = {"De", "Du", "Des", "La", "Le", "Les", "Et", "D", "L", "Au", "Aux", "En", "Sur"}


def joli_nom(adresse):
    """'61 B Av De La Republique' -> ('61 B', 'Avenue de la République')"""
    w = adresse.split()
    num = []
    while w and (w[0][0].isdigit() or (len(w[0]) == 1 and num)):
        num.append(w.pop(0))
    if w and w[0] in ABREV:
        w[0] = ABREV[w[0]]
    w = [x.lower() if (i > 0 and x in PETITS) else MOTS.get(x, x) for i, x in enumerate(w)]
    t = re.sub(r"\b([ldLD]) (?=[A-ZÉÈÀ])", lambda m: m.group(1).lower() + "'", " ".join(w))
    return " ".join(num), t


def extraire_ventes(lignes):
    mut = collections.defaultdict(list)
    for r in lignes:
        mut[r["id_mutation"]].append(r)
    ventes, st = [], collections.Counter()
    for ls in mut.values():
        if ls[0]["nature_mutation"] != "Vente":
            continue
        vus, logs = set(), []
        for r in ls:
            if r["type_local"] not in ("Appartement", "Maison"):
                continue
            k = (r["id_parcelle"], r["lot1_numero"], r["type_local"], r["surface_reelle_bati"],
                 r["nombre_pieces_principales"], r["adresse_numero"], r["adresse_nom_voie"])
            if k in vus:
                continue
            vus.add(k)
            logs.append(r)
        if not logs:
            continue
        n = len(logs)
        if n >= SEUIL_BLOC:
            st["bloc_actes"] += 1
            st["bloc_logements"] += n
            continue
        commerce = any(r["type_local"].startswith("Local") for r in ls)
        for r in logs:
            if not r["latitude"]:
                continue
            la, lo = float(r["latitude"]), float(r["longitude"])
            try:
                v = float(r["valeur_fonciere"])
            except ValueError:
                v = None
            s = float(r["surface_reelle_bati"]) if r["surface_reelle_bati"] else None
            pm = round(v / s) if (v and s and n == 1 and not commerce and s >= 9) else 0
            if pm and not (2000 <= pm <= 25000):
                pm = 0
            brut = " ".join(x for x in [r["adresse_numero"], r["adresse_suffixe"], r["adresse_nom_voie"]] if x).title()
            num, rue = joli_nom(brut)
            ventes.append(dict(la=round(la, 5), lo=round(lo, 5), d=r["date_mutation"],
                               t="A" if r["type_local"] == "Appartement" else "M", s=int(s) if s else 0,
                               p=int(r["nombre_pieces_principales"] or 0), v=int(v) if v else 0, pm=pm,
                               a=(num + " " + rue).strip(), rue=rue, i=iris_de(lo, la), n=n, pa=r["id_parcelle"],
                               ka=cle_adresse(r["adresse_numero"].lstrip("0") + (r["adresse_suffixe"][:1] if r["adresse_suffixe"] else ""), r["adresse_nom_voie"]),
                               kv=(r["adresse_code_voie"], r["adresse_numero"].lstrip("0") + (r["adresse_suffixe"][:1].upper() if r["adresse_suffixe"] else "")) if r["adresse_numero"] else None))
    return ventes, st


# ------------------------------------------------------------- 2 bis. DPE ----
def telecharger_dpe():
    """Télécharge les DPE de logements existants de la commune (ADEME) dans DPE_CACHE.
    En cas d'échec, garde le fichier déjà présent. Renvoie le chemin du fichier utilisable, ou None."""
    champs = ["numero_dpe", "date_etablissement_dpe", "adresse_ban", "identifiant_ban", "type_batiment",
              "etiquette_dpe", "surface_habitable_logement", "complement_adresse_logement", "_geopoint"]
    try:
        def lire(url):
            req = urllib.request.Request(url, headers={"User-Agent": "maj-carte-rotation"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read().decode("utf-8"))
        url = URL_DPE + "?" + urllib.parse.urlencode({"qs": 'code_insee_ban:"%s"' % COMMUNE, "size": "5000",
                                                       "select": ",".join(champs)})
        page = lire(url)
        lignes = []
        while True:
            lignes += page.get("results", [])
            if not page.get("next") or not page.get("results"):
                break
            page = lire(page["next"])
        if len(lignes) < 100:
            raise ValueError("trop peu de DPE reçus (%d)" % len(lignes))
        with open(DPE_CACHE, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=champs, delimiter=";", extrasaction="ignore")
            w.writeheader()
            for l in lignes:
                w.writerow(l)
        log("DPE ADEME : %d téléchargés" % len(lignes))
        return DPE_CACHE
    except Exception as e:
        f = _dpe_fichiers_ademe()
        if f:
            log("DPE : téléchargement impossible (%s), fichiers ADEME posés à la main utilisés" % e)
            return f
        for f in (DPE_CACHE, os.path.join(ICI, "dpe_%s_depuis_2021.csv" % SLUG)):
            if os.path.exists(f):
                log("DPE : téléchargement impossible (%s), utilisation du fichier existant %s" % (e, os.path.basename(f)))
                return f
        log("DPE : téléchargement impossible (%s) et aucun fichier local : onglet Suivi DPE désactivé" % e)
        return None


def _lambert93_vers_gps(x, y):
    """Coordonnées Lambert 93 (fichiers ADEME) -> (latitude, longitude)."""
    n, c, xs, ys, e = 0.7256077650532670, 11754255.4261, 700000.0, 12655612.0499, 0.0818191910428158
    dx, dy = x - xs, ys - y
    r = math.hypot(dx, dy)
    gamma = math.atan2(dx, dy)
    lon = 3.0 + math.degrees(gamma / n)
    li = -1 / n * math.log(abs(r / c))
    phi = 2 * math.atan(math.exp(li)) - math.pi / 2
    for _ in range(12):
        phi = 2 * math.atan(((1 + e * math.sin(phi)) / (1 - e * math.sin(phi))) ** (e / 2) * math.exp(li)) - math.pi / 2
    return math.degrees(phi), lon


def _dpe_fichiers_ademe():
    """Fichiers DPE téléchargés à la main sur data.ademe.fr (dpe03existant*.csv ou dpe_<commune>_*.csv) :
    fusionnés, doublons retirés, convertis au format du script dans DPE_CACHE. Renvoie DPE_CACHE ou None."""
    import glob
    noms = set(glob.glob(os.path.join(ICI, "dpe03existant*.csv")) + glob.glob(os.path.join(ICI, "dpe_%s_*.csv" % COMMUNE)))
    vus, out = set(), []
    for fn in sorted(noms):
        try:
            txt = open(fn, encoding="utf-8-sig").read()
        except Exception:
            continue
        tete = txt.split("\n", 1)[0]
        dl = ";" if tete.count(";") > tete.count(",") else ","
        for r in csv.DictReader(txt.splitlines(), delimiter=dl):
            if (r.get("code_insee_ban") or COMMUNE) != COMMUNE or r.get("numero_dpe") in vus:
                continue
            gp = r.get("_geopoint") or ""
            if not gp:
                try:
                    la, lo = _lambert93_vers_gps(float(r["coordonnee_cartographique_x_ban"]), float(r["coordonnee_cartographique_y_ban"]))
                    gp = "%.6f,%.6f" % (la, lo)
                except (KeyError, ValueError, TypeError):
                    continue
            vus.add(r.get("numero_dpe"))
            r["_geopoint"] = gp
            out.append(r)
    if len(out) < 100:
        return None
    champs = ["numero_dpe", "date_etablissement_dpe", "adresse_ban", "identifiant_ban", "type_batiment",
              "etiquette_dpe", "surface_habitable_logement", "complement_adresse_logement", "_geopoint"]
    with open(DPE_CACHE, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=champs, delimiter=";", extrasaction="ignore")
        w.writeheader()
        for r in out:
            w.writerow(r)
    d = sorted(r["date_etablissement_dpe"][:10] for r in out)
    log("DPE : %d DPE lus dans %d fichier(s) ADEME, du %s au %s" % (len(out), len(noms), d[0], d[-1]))
    return DPE_CACHE


def _meme_logement(s1, s2):
    return s1 and s2 and abs(s1 - s2) <= max(2.5, 0.08 * s2)


def suivi_dpe(ventes, R, completes):
    """Suivi mensuel des DPE par quartier, ventes corrigées, transformation et alertes."""
    f = telecharger_dpe()
    if not f:
        return None
    brut = list(csv.DictReader(open(f, encoding="utf-8"), delimiter=";"))
    camp = collections.Counter((r["adresse_ban"], r["date_etablissement_dpe"][:7]) for r in brut
                               if r.get("type_batiment") != "immeuble")
    D = []
    for r in brut:
        try:
            la, lo = map(float, r["_geopoint"].split(","))
            d = datetime.date.fromisoformat(r["date_etablissement_dpe"][:10])
        except Exception:
            continue
        if r.get("type_batiment") == "immeuble" or camp[(r["adresse_ban"], r["date_etablissement_dpe"][:7])] >= SEUIL_CAMPAGNE:
            continue
        p = (r.get("identifiant_ban") or "").split("_")
        k = (p[1], p[2].lstrip("0") + (p[3][:1].upper() if len(p) > 3 and p[3] else "")) if len(p) >= 3 else None
        try:
            s = float(r.get("surface_habitable_logement") or "")
        except ValueError:
            s = None
        D.append(dict(d=d, la=la, lo=lo, k=k, s=s, i=iris_de(lo, la), et=r.get("etiquette_dpe", ""),
                      t="M" if r.get("type_batiment") == "maison" else "A",
                      a=re.sub(r"\s*\d{5}\s+\S.*$", "", r.get("adresse_ban", "")).strip(),
                      cpl=(r.get("complement_adresse_logement") or "")[:60]))
    if not D:
        return None
    dlast = max(x["d"] for x in D)
    vdate = {id(v): datetime.date.fromisoformat(v["d"]) for v in ventes}
    dvf_fin = max(vdate.values())
    VK = collections.defaultdict(list)
    for v in ventes:
        if v.get("kv"):
            VK[v["kv"]].append(v)
    # ratio DPE / vente par quartier sur les deux dernières années complètes couvertes par les DPE
    ans = [y for y in completes if y >= 2023][-2:] or [y for y in completes][-1:]
    dq = collections.Counter(x["i"] for x in D if x["d"].year in ans)
    vq = collections.Counter(v["i"] for v in ventes if vdate[id(v)].year in ans)
    r_ville = sum(dq.values()) / max(1, sum(vq.values()))
    ratio = {c: (dq[c] / vq[c] if vq[c] >= 10 else r_ville) for c in CODES}
    # saisonnalité des DPE
    pm = collections.Counter(x["d"].month for x in D if x["d"].year in ans)
    prof = [pm[m] / max(1, sum(pm.values())) for m in range(1, 13)]
    an = dlast.year
    nb_j = (datetime.date(an + (dlast.month == 12), dlast.month % 12 + 1, 1) - datetime.date(an, dlast.month, 1)).days
    att, reel = {}, {}
    for c in CODES:
        att[c] = [round(R[c] * ratio[c] * prof[m] * (1 if m + 1 < dlast.month else dlast.day / nb_j if m + 1 == dlast.month else 0), 2)
                  for m in range(12)]
        reel[c] = [0] * 12
    for x in D:
        if x["d"].year == an:
            reel[x["i"]][x["d"].month - 1] += 1
    # transformation DPE -> vente du même logement dans les 12 mois
    deb, fin = datetime.date(2022, 7, 1), dvf_fin - datetime.timedelta(days=365)
    tq, oq, tc, oc = collections.Counter(), collections.Counter(), collections.Counter(), collections.Counter()
    def classe(n):
        return 0 if n == 0 else 1 if n == 1 else 2 if n <= 3 else 3 if n <= 9 else 4
    for x in D:
        if not (deb <= x["d"] <= fin) or not x["k"]:
            continue
        vv = VK.get(x["k"], [])
        cl = classe(sum(1 for v in vv if vdate[id(v)] < x["d"]))
        ok = any(_meme_logement(x["s"], v["s"]) and -31 <= (vdate[id(v)] - x["d"]).days <= 365 for v in vv)
        tq[x["i"]] += 1; tc[cl] += 1
        if ok:
            oq[x["i"]] += 1; oc[cl] += 1
    t_ville = sum(oq.values()) / max(1, sum(tq.values()))
    transfo = {c: (oq[c] / tq[c] if tq[c] >= 30 else t_ville) for c in CODES}
    t_classe = [oc[k] / tc[k] if tc[k] >= 30 else t_ville for k in range(5)]
    d12 = collections.Counter(x["i"] for x in D if (dlast - x["d"]).days < 365)
    # alertes : DPE récents
    AL = []
    for x in sorted(D, key=lambda x: x["d"], reverse=True):
        if (dlast - x["d"]).days > JOURS_ALERTES:
            break
        n = len(VK.get(x["k"], [])) if x["k"] else 0
        AL.append([round(x["la"], 5), round(x["lo"], 5), int(x["d"].strftime("%Y%m%d")), x["a"], x["cpl"],
                   round(x["s"]) if x["s"] else 0, x["et"], x["t"], CODES.index(x["i"]), n, round(t_classe[classe(n)] * 100)])
    log("Suivi DPE : %d DPE individuels, dernier le %s, %d alertes sur %d jours" % (len(D), dlast, len(AL), JOURS_ALERTES))
    return dict(an=an, dlast=dlast.strftime("%d/%m/%Y"), mois=dlast.month, att=[att[c] for c in CODES], reel=[reel[c] for c in CODES],
                ratio=[round(ratio[c], 2) for c in CODES], transfo=[round(transfo[c] * 100) for c in CODES],
                t_ville=round(t_ville * 100), t_classe=[round(t * 100) for t in t_classe], d12=[d12[c] for c in CODES],
                ans_ratio=ans, ndpe=len(D), al=AL, jours=JOURS_ALERTES)


# ------------------------------------------------------------ 3. prévisions ----
# ---------------------------------------------------- 2 ter. immeubles ----
_ABR = {"AV": "AVENUE", "BD": "BOULEVARD", "BLD": "BOULEVARD", "PL": "PLACE", "IMP": "IMPASSE", "ALL": "ALLEE",
        "SQ": "SQUARE", "VLA": "VILLA", "PAS": "PASSAGE", "RTE": "ROUTE", "CHE": "CHEMIN", "R": "RUE", "QU": "QUAI",
        "QUA": "QUAI", "CRS": "COURS", "SEN": "SENTE", "ST": "SAINT", "STE": "SAINTE", "GAL": "GENERAL", "GEN": "GENERAL",
        "MAL": "MARECHAL", "PDT": "PRESIDENT", "DR": "DOCTEUR", "DOC": "DOCTEUR", "PROF": "PROFESSEUR", "CDT": "COMMANDANT",
        "COL": "COLONEL", "LT": "LIEUTENANT", "PTE": "PORTE", "CITE": "CITE", "RES": "RESIDENCE"}
_MOTS_VIDES = {"DE", "DU", "DES", "LA", "LE", "LES", "L", "D", "ET", "A", "AU", "AUX"}


def _sans_accent(t):
    t = unicodedata.normalize("NFD", t.upper())
    return "".join(c for c in t if unicodedata.category(c) != "Mn")


def cle_adresse(numero, voie):
    """Clé d'adresse comparable entre DVF et le registre : '12B|RUE GABRIEL PERI' -> ('12B', 'RUE GABRIEL PERI')."""
    if not numero or not voie:
        return None
    v = re.sub(r"[^A-Z0-9 ]", " ", _sans_accent(voie))
    mots = [_ABR.get(m, m) for m in v.split()]
    mots = [m for m in mots if m not in _MOTS_VIDES]
    n = re.sub(r"[^0-9A-Z]", "", _sans_accent(numero))
    m = re.match(r"0*(\d+)\s*(BIS|TER|QUATER|[A-Z])?", n)
    if not m:
        return None
    suf = (m.group(2) or "")[:1]
    return (m.group(1) + suf, " ".join(mots))


def _cles_parcelles(texte):
    """Références cadastrales -> ensemble de (section, numéro). Accepte '92049000AB0123', 'AB 123', 'AB0123', listes."""
    out = set()
    t = _sans_accent(texte or "")
    for m in re.finditer(r"\b\d{5}([0-9A-Z]{3})([0-9A-Z]{2})(\d{4})\b", t):
        out.add((m.group(2).lstrip("0"), int(m.group(3))))
    if out:
        return out
    for m in re.finditer(r"(?<![0-9A-Z])0?([A-Z]{1,2}|0[A-Z])\s*[-/ ]?\s*0*(\d{1,4})(?![0-9])", t):
        out.add((m.group(1).lstrip("0"), int(m.group(2))))
    return out


def cle_parcelle_dvf(idp):
    if not idp or len(idp) < 14:
        return None
    return (idp[8:10].lstrip("0"), int(idp[10:14]))


def telecharger_rnic():
    """Registre national des copropriétés de la commune. Fichier posé à la main (rnic_<commune ou ville>.csv),
    sinon téléchargement (Koumoul, copie open data de l'Anah) avec cache dans donnees/. Renvoie des lignes dict ou None."""
    cache = os.path.join(ICI, "donnees", "rnic_%s.csv" % COMMUNE)
    poses = [os.path.join(ICI, "rnic_%s.csv" % x) for x in (COMMUNE, SLUG)]
    try:
        url = URL_RNIC + "?" + urllib.parse.urlencode({"qs": "code_commune:%s" % COMMUNE, "size": "10000", "format": "csv"})
        req = urllib.request.Request(url, headers={"User-Agent": "maj-carte-rotation"})
        with urllib.request.urlopen(req, timeout=120) as r:
            brut = r.read().decode("utf-8-sig")
        if brut.count("\n") < 5:
            raise ValueError("fichier presque vide")
        os.makedirs(os.path.dirname(cache), exist_ok=True)
        open(cache, "w", encoding="utf-8").write(brut)
        fichier = cache
        log("Registre des copropriétés : téléchargé (%d lignes)" % (brut.count("\n") - 1))
    except Exception as e:
        fichier = next((f for f in poses + [cache] if os.path.exists(f)), None)
        if not fichier:
            log("Registre des copropriétés : téléchargement impossible (%s) et aucun fichier local : couche Immeubles désactivée" % e)
            return None
        log("Registre des copropriétés : téléchargement impossible (%s), fichier %s utilisé" % (e, os.path.basename(fichier)))
    txt = open(fichier, encoding="utf-8-sig").read()
    dl = ";" if txt.split("\n", 1)[0].count(";") > txt.split("\n", 1)[0].count(",") else ","
    lignes = list(csv.DictReader(txt.splitlines(), delimiter=dl))
    return [l for l in lignes if (l.get("code_commune") or COMMUNE) == COMMUNE]


_VOIES = {"R": "Rue", "RUE": "Rue", "AV": "Avenue", "AVE": "Avenue", "BD": "Boulevard", "BLD": "Boulevard", "PL": "Place",
          "IMP": "Impasse", "ALL": "Allée", "SQ": "Square", "VLA": "Villa", "PAS": "Passage", "QU": "Quai", "QUAI": "Quai",
          "CRS": "Cours", "RTE": "Route", "CHE": "Chemin", "SEN": "Sente", "SENT": "Sentier", "CITE": "Cité", "CTR": "Centre"}


def _adr_lisible(a):
    """'126 av henri ginoux' -> '126 Avenue Henri Ginoux' ; 'R D'Estienne' -> 'Rue d'Estienne'."""
    m = re.match(r"\s*(\d+(?:\s*(?:bis|ter|quater)\b|[a-z](?![a-z]))?)\s+(\S+)\s*(.*)", a, re.I)
    if not m:
        return a.strip().title()
    num, voie, reste = m.group(1).replace(" ", "").lower(), m.group(2), m.group(3)
    v = _VOIES.get(_sans_accent(voie).rstrip("."), voie.title())
    r = " ".join(w if w.lower() in ("de", "du", "des", "la", "le", "les", "et") and i else w.capitalize()
                 for i, w in enumerate(reste.lower().split()))
    r = re.sub(r"\b(D|L)'(\w)", lambda x: x.group(1).lower() + "'" + x.group(2).upper(), r)
    r = re.sub(r"\b(De|Du|Des|La|Le|Les) ", lambda x: x.group(1).lower() + " ", r)
    return ("%s %s %s" % (num, v, r)).strip()


def _periode(t):
    """'DE_1961_A_1974' / 'De 1949 à 1974' / 'AVANT_1949' -> 'de 1961 à 1974', 'avant 1949'..."""
    t = (t or "").strip()
    if not t or t.lower() in ("inconnue", "nc", "non connue"):
        return ""
    t = t.replace("_A_", " à ").replace("_", " ").lower()
    t = re.sub(r"\bapres\b", "après", t)
    return t[0].upper() + t[1:]


def _int(x):
    try:
        return int(float(str(x).replace(",", ".")))
    except (TypeError, ValueError):
        return 0


def immeubles(ventes, R, annees, nb_ans):
    """Croise le registre des copropriétés (logements par immeuble) avec les ventes DVF.
    Renvoie (liste compacte des immeubles, statistiques) ou (None, None)."""
    rn = telecharger_rnic()
    if not rn:
        return None, None
    # ventes par parcelle et par adresse
    par_parc = collections.defaultdict(list)
    par_adr = collections.defaultdict(set)
    pos_parc = {}
    for x in ventes:
        k = cle_parcelle_dvf(x.get("pa"))
        if not k:
            continue
        par_parc[k].append(x)
        pos_parc[k] = (x["la"], x["lo"])
        if x.get("ka"):
            par_adr[x["ka"]].add(k)
    # copropriétés
    secondaires_de = collections.defaultdict(list)
    C = []
    for l in rn:
        lots = _int(l.get("nb_lots_habitation"))
        if lots < 2:
            continue
        try:
            la, lo = float(l.get("latitude") or 0), float(l.get("longitude") or 0)
        except ValueError:
            la = lo = 0
        adr = (l.get("adresse") or "").strip()
        m = re.match(r"\s*(\d+(?:\s*(?:BIS|TER|QUATER)\b|[A-Za-z](?![A-Za-z]))?)\s+(.+)", adr, re.I)
        ka = cle_adresse(m.group(1), m.group(2)) if m else None
        c = dict(lots=lots, la=la, lo=lo, adr=adr, ka=ka, per=_periode(l.get("periode_construction")),
                 nom=(l.get("nom_copropriete") or "").strip(), im=(l.get("immatriculation") or "").strip(),
                 pr=(l.get("immatriculation_syndicat_principal") or "").strip(), pc=_cles_parcelles(l.get("parcelles")))
        C.append(c)
        if c["pr"]:
            secondaires_de[c["pr"]].append(c)
    # un syndicat principal compte déjà les lots de ses syndicats secondaires : on garde les secondaires
    C = [c for c in C if not (c["im"] and secondaires_de.get(c["im"]))]
    # rattachement aux parcelles des ventes : référence cadastrale, sinon adresse, sinon point le plus proche (35 m)
    kx = math.cos(math.radians(sum(c["la"] for c in C if c["la"]) / max(1, sum(1 for c in C if c["la"])))) * 111320
    grille = collections.defaultdict(list)
    for k, (la, lo) in pos_parc.items():
        grille[(round(la * 300), round(lo * 300))].append(k)
    mode = collections.Counter()
    pris = set()
    for c in C:
        p = {k for k in c["pc"] if k in par_parc}
        if p:
            mode["parcelle"] += 1
        elif c["ka"] and c["ka"] in par_adr:
            p = set(par_adr[c["ka"]])
            mode["adresse"] += 1
        c["p"] = p
        pris |= p
    for c in C:
        p = c["p"]
        if not p and c["la"]:
            # point le plus proche, seulement sur une parcelle qu'aucune autre copropriété n'a revendiquée
            best, bd = None, 25.0
            gi, gj = round(c["la"] * 300), round(c["lo"] * 300)
            for di in (-1, 0, 1):
                for dj in (-1, 0, 1):
                    for k in grille.get((gi + di, gj + dj), ()):
                        if k in pris:
                            continue
                        la, lo = pos_parc[k]
                        d = math.hypot((la - c["la"]) * 110540, (lo - c["lo"]) * kx)
                        if d < bd:
                            best, bd = k, d
            if best:
                p = {best}
                pris.add(best)
                mode["proximite"] += 1
        c["p"] = p or {("?", id(c))}
        if not p:
            mode["sans vente"] += 1
    # immeuble = parcelles reliées par une même copropriété (union-find)
    par = {}

    def f(a):
        while par.setdefault(a, a) != a:
            par[a] = par[par[a]]
            a = par[a]
        return a
    for c in C:
        l = list(c["p"])
        for k in l[1:]:
            par[f(k)] = f(l[0])
    G = collections.defaultdict(lambda: dict(c=[], p=set()))
    for c in C:
        g = G[f(next(iter(c["p"])))]
        g["c"].append(c)
        g["p"] |= c["p"]
    # taux de rotation des copropriétés par quartier (pour stabiliser les petits immeubles)
    yrs = list(annees)
    Q = collections.defaultdict(lambda: [0, 0])
    B = []
    for g in G.values():
        vs = [x for k in g["p"] for x in par_parc.get(k, [])]
        lots = sum(c["lots"] for c in g["c"])
        if vs:
            la = sum(x["la"] for x in vs) / len(vs)
            lo = sum(x["lo"] for x in vs) / len(vs)
        else:
            cs = [c for c in g["c"] if c["la"]]
            if not cs:
                continue
            la, lo = cs[0]["la"], cs[0]["lo"]
        qi = iris_de(lo, la)
        if qi is None:
            continue
        qi = CODES.index(qi)
        by = [sum(1 for x in vs if int(x["d"][:4]) == y) for y in yrs]
        Q[qi][0] += len(vs)
        Q[qi][1] += lots
        cp = max(g["c"], key=lambda c: c["lots"])
        adr = _adr_lisible(cp["adr"]) if cp["adr"] else (vs[0]["a"] if vs else "")
        pers = [c["per"] for c in g["c"] if c["per"]]
        B.append(dict(la=la, lo=lo, adr=adr, lots=lots, per=pers[0] if pers else "", by=by, n=len(vs), qi=qi,
                      nom=cp["nom"] if cp["nom"].upper() not in ("", "NC", "NON RENSEIGNE") else "", nc=len(g["c"])))
    tot_v = collections.Counter()
    for x in ventes:
        tot_v[x["i"]] += 1
    rq = {q: (Q[q][0] / nb_ans / Q[q][1]) if Q[q][1] else 0 for q in Q}
    A = 30.0  # poids du quartier, en logements x années
    out = []
    for b in B:
        q = b["qi"]
        brut = b["n"] / nb_ans / b["lots"]
        lisse = (b["n"] + A * rq.get(q, 0)) / (nb_ans * b["lots"] + A)
        moy_q = tot_v[CODES[q]] / nb_ans
        tend = (R[CODES[q]] / moy_q) if moy_q else 1
        lam = lisse * b["lots"] * tend
        p = 1 - math.exp(-lam)
        out.append([round(b["la"], 5), round(b["lo"], 5), b["adr"], b["lots"], b["per"], b["by"],
                    round(brut * 100, 1), round(lisse * 100, 2), round(lam, 2), round(p * 100), q, b["nom"]])
    out.sort(key=lambda r: -r[8])
    st = dict(nb=len(out), lots=sum(r[3] for r in out), ventes=sum(sum(r[5]) for r in out), copros=len(C),
              mode=dict(mode), ans=yrs)
    log("Immeubles : %d copropriétés, %d immeubles, %d logements, %d ventes rattachées (%s)"
        % (len(C), len(out), st["lots"], st["ventes"], ", ".join("%s %d" % kv for kv in mode.items())))
    return out, st


def _jour(dt):
    j = 28 if (dt.month == 2 and dt.day == 29) else dt.day
    return (datetime.date(2001, dt.month, j) - datetime.date(2001, 1, 1)).days


def _profil(ventes, annees):
    """Part de chaque jour de l'année dans les ventes (années complètes), lissée sur ±10 jours."""
    tot = collections.Counter(int(x["d"][:4]) for x in ventes)
    c = [0.0] * 365
    for x in ventes:
        y = int(x["d"][:4])
        if y in annees and tot[y]:
            c[_jour(datetime.date.fromisoformat(x["d"]))] += 1 / tot[y] / len(annees)
    W = 10
    sm = [sum(c[(i + k) % 365] * (W + 1 - abs(k)) for k in range(-W, W + 1)) / ((W + 1) ** 2) for i in range(365)]
    t = sum(sm)
    return [v / t for v in sm]


def _poids(annees, couv):
    """Poids par année, croissants vers le récent ; déjà divisés par la couverture de l'année."""
    brut = {y: (0.10 + 0.05 * k) * couv[y] for k, y in enumerate(sorted(annees))}
    t = sum(brut.values())
    return {y: brut[y] / t / couv[y] for y in annees}


def _rythmes(ventes, poids):
    cnt = collections.Counter((x["i"], int(x["d"][:4])) for x in ventes)
    return {c: sum(w * cnt[(c, y)] for y, w in poids.items()) for c in CODES}


def _fr(x, d=1):
    return ("%.*f" % (d, x)).replace(".", ",")


def backtest(ventes, completes):
    """Cale le modèle sur les années complètes sauf la dernière, compare à la dernière."""
    if len(completes) < 3:
        return None
    test, train = completes[-1], completes[:-1]
    P = _profil(ventes, train)
    R = _rythmes(ventes, _poids(train, {y: 1 for y in train}))
    ms = [0.0] * 12
    for i in range(365):
        ms[(datetime.date(2001, 1, 1) + datetime.timedelta(i)).month - 1] += P[i]
    reel = collections.Counter((x["i"], int(x["d"][5:7])) for x in ventes if int(x["d"][:4]) == test)
    E = [R[c] * ms[m] for c in CODES for m in range(12)]
    A = [reel[(c, m + 1)] for c in CODES for m in range(12)]
    sem = collections.Counter()
    for x in ventes:
        dt = datetime.date.fromisoformat(x["d"])
        if dt.year == test and dt.isocalendar()[0] == test:
            sem[(x["i"], dt.isocalendar()[1])] += 1
    Ew, Aw = [], []
    for c in CODES:
        for w in range(1, 53):
            d0 = datetime.date.fromisocalendar(test, w, 1)
            Ew.append(sum(P[_jour(d0 + datetime.timedelta(k))] for k in range(7)) * R[c])
            Aw.append(sem[(c, w)])
    ecart = (sum(E) - sum(A)) / sum(A) * 100 if sum(A) else 0
    return {"__BT_TRAIN__": "%d-%d" % (train[0], train[-1]), "__BT_AN__": str(test),
            "__BT_PREV__": str(round(sum(E))), "__BT_REEL__": str(sum(A)),
            "__BT_ECART__": ("+" if ecart >= 0 else "&minus;") + "%d %%" % round(abs(ecart)),
            "__BT_MAE_M__": _fr(sum(abs(a - e) for a, e in zip(A, E)) / len(E)),
            "__BT_MOY_M__": _fr(sum(A) / len(A)),
            "__BT_MAE_W__": _fr(sum(abs(a - e) for a, e in zip(Aw, Ew)) / len(Ew)),
            "__BT_MOY_W__": _fr(sum(Aw) / len(Aw))}


# ------------------------------------------------------------- 4. la carte ----
def generer():
    lignes, _ = telecharger_dvf()
    ventes, st = extraire_ventes(lignes)
    if len(ventes) < 200:
        raise SystemExit("Trop peu de ventes (%d) : données DVF incomplètes, carte non régénérée." % len(ventes))
    dmin = min(x["d"] for x in ventes)
    dmax = max(x["d"] for x in ventes)
    annees = sorted({int(x["d"][:4]) for x in ventes})
    # couverture de chaque année (1 = complète ; la dernière peut être partielle : DVF sort par semestre)
    couv = {y: 1.0 for y in annees}
    der = datetime.date.fromisoformat(dmax)
    if der.month < 12:
        couv[der.year] = der.month / 12.0
    prem = datetime.date.fromisoformat(dmin)
    if prem.month > 1:
        couv[prem.year] = (13 - prem.month) / 12.0
    completes = [y for y in annees if couv[y] >= 0.99]
    log("%d logements vendus, du %s au %s ; années %s" % (len(ventes), dmin, dmax, annees))

    # ventes -> tableau compact
    rues, idx = [], {}
    S = []
    for x in sorted(ventes, key=lambda v: v["d"], reverse=True):
        if x["rue"] not in idx:
            idx[x["rue"]] = len(rues)
            rues.append(x["rue"])
        S.append([x["la"], x["lo"], int(x["d"].replace("-", "")), x["t"], x["s"], x["p"], x["v"], x["pm"],
                  x["a"], CODES.index(x["i"]), idx[x["rue"]]])
    # quartiers
    Z = []
    for z in IRIS:
        l = LOG[z["code"]]
        occupes = l["total_logements"] * (1 - l["vacancy_rate_pct"] / 100)
        Z.append(dict(c=z["code"], n=z["nom"], g=z["g"], lg=l["total_logements"],
                      hlm=round(occupes * l.get("social_housing_share_pct", 0) / 100),
                      loc=l["renter_share_pct"], vac=l["vacancy_rate_pct"], soc=l.get("social_housing_share_pct", 0)))
    # tracé des rues (fixe)
    RU = []
    for o in REF["rues"]:
        nm = o["n"] or joli_nom(o["dv"].title())[1]
        RU.append([nm, o["l"], o["L"], 1 if re.match(r"(Avenue|Boulevard)", nm) else 0])
    RU.sort(key=lambda r: -r[2])
    # prévisions
    poids = _poids(annees, couv)
    R = _rythmes(ventes, poids)
    auj = datetime.date.today()
    debut = datetime.date(auj.year + (auj.month == 12), auj.month % 12 + 1, 1)
    lundi = auj + datetime.timedelta(days=(7 - auj.weekday()) % 7 or 7)
    PV = dict(P=[round(v, 6) for v in _profil(ventes, completes or annees)], R=[round(R[c], 2) for c in CODES],
              phi_m=1.3, phi_w=1.2, W={str(y): round(w, 4) for y, w in poids.items()},
              start=[debut.year, debut.month], week0=[lundi.year, lundi.month, lundi.day])
    # prix moyen d'une vente par quartier (2 dernières années complètes, ventes d'un seul logement)
    ref_ans = (completes or annees)[-2:]
    def prix_moyen(sel):
        v = [x["v"] for x in sel if int(x["d"][:4]) in ref_ans and x["n"] == 1 and 50000 <= x["v"] <= 3000000]
        return (sum(v) / len(v), len(v)) if v else (0, 0)
    p_ville = prix_moyen(ventes)[0]
    PRIX = []
    for c in CODES:
        m, nb = prix_moyen([x for x in ventes if x["i"] == c])
        PRIX.append(round(m) if nb >= 15 else round(p_ville))
    # scénarios : plus mauvaise et meilleure année complète, rapportées au rythme central
    central = sum(R.values())
    tot_an = [sum(1 for x in ventes if int(x["d"][:4]) == y) for y in completes] or [central]
    PV.update(an=auj.year + 1, prix=PRIX, sc={"p": round(min(tot_an) / central, 3), "d": round(max(tot_an) / central, 3)},
              hon_def=TAUX_HONORAIRES, pm_def=PART_DE_MARCHE, obj_def=OBJECTIF_PART)
    prixper = "%d-%d" % (ref_ans[0], ref_ans[-1]) if len(ref_ans) > 1 else str(ref_ans[0])
    DS = suivi_dpe(ventes, R, completes)
    IM, IMS = immeubles(ventes, R, annees, sum(couv.values()))
    brut = {y: (0.10 + 0.05 * k) * couv[y] for k, y in enumerate(annees)}
    tb = sum(brut.values())
    txt_poids = ", ".join("%d : %d %%" % (y, round(brut[y] / tb * 100)) for y in reversed(annees))
    periode = "%d-%d" % (annees[0], annees[-1]) if len(annees) > 1 else str(annees[0])

    def jfr(iso):
        return "%s/%s/%s" % (iso[8:10], iso[5:7], iso[:4])

    js = lambda o: json.dumps(o, ensure_ascii=False, separators=(",", ":"))
    pts = [p for z in IRIS for poly in z["g"] for p in poly[0]]
    clon = (min(p[0] for p in pts) + max(p[0] for p in pts)) / 2
    clat = (min(p[1] for p in pts) + max(p[1] for p in pts)) / 2
    html = open(os.path.join(ICI, "modele_carte_rotation.html"), encoding="utf-8").read()
    rempl = {"/*S*/": js(S), "/*ST*/": js(rues), "/*Z*/": js(Z), "/*VO*/": js(REF["voisins"]), "/*RU*/": js(RU),
             "/*PV*/": js(PV), "/*DS*/": js(DS), "/*IM*/": js(IM), "/*IMS*/": js(IMS), "/*YEARS*/": js(annees), "/*YF*/": js({str(y): round(couv[y], 4) for y in annees}),
             "__VILLE__": VILLE, "__VOISINS__": ", ".join(v["n"] for v in REF["voisins"]["N"]), "__NQ__": str(len(IRIS)), "__CP__": CP, "__CLAT__": "%.5f" % clat, "__CLON__": "%.5f" % clon, "__PERIODE__": periode, "__PRIXPER__": prixper, "__DEBUT__": jfr(dmin), "__FIN__": jfr(dmax), "__POIDS__": txt_poids,
             "__NB__": "{:,}".format(len(S)).replace(",", " "), "__BLOC__": str(st["bloc_logements"]),
             "__BLOCM__": str(st["bloc_actes"]), "__GEN__": auj.strftime("%d/%m/%Y")}
    bt = backtest(ventes, completes) or {k: "n.d." for k in
                                         ["__BT_TRAIN__", "__BT_AN__", "__BT_PREV__", "__BT_REEL__", "__BT_ECART__",
                                          "__BT_MAE_M__", "__BT_MOY_M__", "__BT_MAE_W__", "__BT_MOY_W__"]}
    rempl.update(bt)
    for k, v in rempl.items():
        html = html.replace(k, v)
    reste = re.findall(r"/\*[A-Z]+\*/|__[A-Z_]+__", html)
    if reste:
        raise SystemExit("Modèle incomplet, repères non remplis : %s" % sorted(set(reste)))
    sortie = os.path.join(ICI, NOM_FICHIER)
    open(sortie, "w", encoding="utf-8").write(html)
    total_parc = sum(z["lg"] for z in Z)
    na = sum(couv.values())
    log("Carte écrite : %s (%d Ko) — taux ville %.2f %%/an, %d ventes attendues sur 12 mois"
        % (sortie, len(html) // 1024, len(S) / na / total_parc * 100, round(sum(R.values()))))
    return sortie, dmax


# ----------------------------------------------------------- 5. publication ----
def git(*args):
    r = subprocess.run(["git", "-C", DOSSIER_DEPOT] + list(args), capture_output=True, text=True)
    if r.returncode:
        raise SystemExit("git %s a échoué :\n%s" % (" ".join(args), (r.stderr or r.stdout).strip()))
    return r.stdout.strip()


def publier(cartes):
    """cartes = liste de (fichier, nom dans le dépôt, date des dernières ventes)"""
    if not DOSSIER_DEPOT:
        log("DOSSIER_DEPOT vide : cartes générées mais non publiées.")
        return
    if not os.path.isdir(os.path.join(DOSSIER_DEPOT, ".git")):
        raise SystemExit("DOSSIER_DEPOT n'est pas un dépôt git : %s" % DOSSIER_DEPOT)
    git("pull", "--rebase", "--autostash")
    noms = []
    for fichier, nom, _ in cartes:
        shutil.copyfile(fichier, os.path.join(DOSSIER_DEPOT, nom))
        git("add", nom)
        noms.append(nom)
    if not git("status", "--porcelain", "--", *noms):
        log("Cartes identiques à celles en ligne : rien à publier.")
        return
    villes = ", ".join(n.replace("carte-rotation-", "").replace(".html", "") for n in noms)
    git("commit", "-m", "MAJ rotation %s (%s)" % (datetime.datetime.now().strftime("%d/%m/%Y %Hh%M"), villes), "--", *noms)
    git("push")
    log("Cartes publiées sur GitHub : %s" % ", ".join(noms))


if __name__ == "__main__":
    import glob
    choix = [a.lower() for a in sys.argv[1:] if not a.startswith("--")]
    refs = sorted(glob.glob(os.path.join(ICI, "ref_*.json")))
    if choix:
        refs = [r for r in refs if os.path.basename(r)[4:-5] in choix]
    if not refs:
        raise SystemExit("Aucun fichier ref_<ville>.json trouvé%s." % (" pour " + ", ".join(choix) if choix else ""))
    cartes = []
    for r in refs:
        charger_ville(r)
        log("===== %s =====" % VILLE)
        try:
            f, dmax = generer()
            cartes.append((f, NOM_FICHIER, dmax))
        except (Exception, SystemExit) as e:
            log("%s : carte non générée (%s)" % (VILLE, e))
    if cartes and "--sans-git" not in sys.argv:
        publier(cartes)
