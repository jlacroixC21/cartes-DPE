"""Contrôle mensuel des prévisions des cartes de rotation : prévu contre réalisé.

Pour chaque ville (fichiers ref_<ville>.json du dossier) :
  - la prévision de l'année est figée une fois pour toutes dans previsions/<ville>_<année>.json,
    calculée avec les seules ventes DVF connues avant le 1er janvier de cette année ;
  - chaque mois, on compare :
      * les projets (DPE de logement, ADEME) prévus et réellement faits, mois par mois ;
      * les ventes prévues et les ventes réelles DVF, pour les mois déjà publiés par la DGFiP
        (deux publications par an, avril et octobre, avec environ 6 mois de retard).
Sorties : controle-mensuel.html (rapport), historique_controle.json (un enregistrement par mois et par ville).

Usage : python controle_mensuel.py [dossier_de_sortie] [ville ...]
"""
import collections, datetime, glob, json, os, sys
import maj_carte_rotation as m

ICI = os.path.dirname(os.path.abspath(__file__))
SORTIE = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith('ref_') and os.path.isdir(sys.argv[1]) else ICI
CHOIX = [a.lower() for a in sys.argv[2:]]
AUJ = datetime.date.today()
MOIS_FR = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre']
# mois contrôlé = dernier mois complet
FIN_MOIS = AUJ.replace(day=1) - datetime.timedelta(days=1)
Y, MC = FIN_MOIS.year, FIN_MOIS.month
os.makedirs(os.path.join(ICI, 'previsions'), exist_ok=True)


def profil_mensuel(dates, annees):
    """Part de chaque mois dans l'année (moyenne sur les années données)."""
    tot = collections.Counter(d.year for d in dates if d.year in annees)
    p = [0.0] * 12
    for d in dates:
        if d.year in annees and tot[d.year]:
            p[d.month - 1] += 1 / tot[d.year] / len(annees)
    s = sum(p) or 1
    return [x / s for x in p]


def lire_dpe():
    """DPE de logement de la commune (hors DPE d'immeuble et campagnes), avec quartier et date."""
    f = m.telecharger_dpe()
    if not f:
        return None, None
    import csv
    brut = list(csv.DictReader(open(f, encoding='utf-8'), delimiter=';'))
    camp = collections.Counter((r['adresse_ban'], r['date_etablissement_dpe'][:7]) for r in brut if r.get('type_batiment') != 'immeuble')
    D = []
    for r in brut:
        try:
            la, lo = map(float, r['_geopoint'].split(','))
            d = datetime.date.fromisoformat(r['date_etablissement_dpe'][:10])
        except Exception:
            continue
        if r.get('type_batiment') == 'immeuble' or camp[(r['adresse_ban'], r['date_etablissement_dpe'][:7])] >= m.SEUIL_CAMPAGNE:
            continue
        i = m.iris_de(lo, la)
        if i is not None:
            D.append((d, i))
    return D, (max(d for d, _ in D) if D else None)


def figer_prevision(A, V, D):
    """Prévision de l'année A faite avec les ventes DVF antérieures au 1er janvier A."""
    chemin = os.path.join(ICI, 'previsions', '%s_%d.json' % (m.SLUG, A))
    if os.path.exists(chemin):
        P = json.load(open(chemin, encoding='utf-8'))
        if 'dpe' in P or not D:
            return P
    Vt = [x for x in V if int(x['d'][:4]) < A]
    train = sorted({int(x['d'][:4]) for x in Vt})
    if len(train) < 2:
        return None
    R = m._rythmes(Vt, m._poids(train, {y: 1 for y in train}))
    pv = profil_mensuel([datetime.date.fromisoformat(x['d']) for x in Vt], train[-3:])
    out = dict(ville=m.VILLE, slug=m.SLUG, annee=A, fait_le=str(AUJ), base='ventes DVF %d-%d' % (train[0], train[-1]),
               quartiers=[z['nom'] for z in m.IRIS], ventes=[[round(R[c] * pv[k], 2) for k in range(12)] for c in m.CODES])
    if os.path.exists(chemin):   # prévision déjà figée sans DPE : on garde ses ventes et sa date, on ajoute seulement la partie DPE
        old = json.load(open(chemin, encoding='utf-8'))
        out.update(fait_le=old['fait_le'], base=old['base'], ventes=old['ventes'])
    if D:
        # ratio DPE / vente par quartier sur les 2 dernières années complètes couvertes par les DPE et les ventes
        ans = [y for y in train if y >= 2022 and any(d.year == y for d, _ in D)][-2:]
        if ans:
            dq = collections.Counter(i for d, i in D if d.year in ans)
            vq = collections.Counter(x['i'] for x in Vt if int(x['d'][:4]) in ans)
            rv = sum(dq.values()) / max(1, sum(vq.values()))
            ratio = {c: (dq[c] / vq[c] if vq[c] >= 10 else rv) for c in m.CODES}
            pd = profil_mensuel([d for d, _ in D], ans)
            out['dpe'] = [[round(R[c] * ratio[c] * pd[k], 2) for k in range(12)] for c in m.CODES]
            out['ratio_dpe_vente'] = round(rv, 2)
            out['base_dpe'] = 'DPE %s' % '-'.join(map(str, ans))
    json.dump(out, open(chemin, 'w', encoding='utf-8'), ensure_ascii=False)
    m.log('Prévision %d figée : %s' % (A, os.path.basename(chemin)))
    return out


def controler_ville(ref):
    m.charger_ville(ref)
    m.log('===== %s =====' % m.VILLE)
    lignes, _ = m.telecharger_dvf()
    V, _ = m.extraire_ventes(lignes)
    V = [x for x in V if x['i'] is not None]
    dvf_fin = max(datetime.date.fromisoformat(x['d']) for x in V)
    dvf_fin = datetime.date(dvf_fin.year + (dvf_fin.month == 12), dvf_fin.month % 12 + 1, 1) - datetime.timedelta(days=1)  # mois publié en entier
    D, dpe_fin = lire_dpe()
    res = dict(ville=m.VILLE, slug=m.SLUG, dvf_fin=str(dvf_fin), dpe_fin=str(dpe_fin) if dpe_fin else None, annees={})
    for A in (Y - 1, Y):
        P = figer_prevision(A, V, D)
        if not P:
            continue
        mois = []
        for k in range(12):
            fin_k = datetime.date(A + (k == 11), (k + 1) % 12 + 1, 1) - datetime.timedelta(days=1)
            pv = sum(q[k] for q in P['ventes'])
            rv = sum(1 for x in V if x['d'][:7] == '%d-%02d' % (A, k + 1)) if fin_k <= dvf_fin else None
            pd = sum(q[k] for q in P['dpe']) if 'dpe' in P else None
            rd = sum(1 for d, _ in D if d.year == A and d.month == k + 1) if (D and fin_k <= FIN_MOIS and fin_k <= dpe_fin) else None
            mois.append(dict(m=k + 1, pv=round(pv, 1), rv=rv, pd=round(pd, 1) if pd is not None else None, rd=rd))
        # quartiers : écart DPE du mois contrôlé
        qs = []
        if A == Y and D and 'dpe' in P:
            rq = collections.Counter(i for d, i in D if d.year == A and d.month == MC)
            for n, c, q in zip(P['quartiers'], m.CODES, P['dpe']):
                qs.append(dict(q=n, p=round(q[MC - 1], 1), r=rq[c]))
        res['annees'][str(A)] = dict(base=P['base'], fait_le=P['fait_le'], ratio=P.get('ratio_dpe_vente'), mois=mois, quartiers=qs)
    return res


def pct(r, p):
    return None if (r is None or p in (None, 0)) else round(100 * (r - p) / p)


def couleur(e):
    if e is None:
        return '#888'
    a = abs(e)
    return '#1f7a4d' if a <= 15 else '#c98a00' if a <= 30 else '#b5121b'


def fmt(x, d=0):
    if x is None:
        return '–'
    return ('{:,.%df}' % d).format(x).replace(',', '\u202f').replace('.', ',')


def ecart_html(r, p):
    e = pct(r, p)
    if e is None:
        return '<td class="na">–</td>'
    return '<td style="color:%s;font-weight:700">%+d %%</td>' % (couleur(e), e)


def rapport(R):
    lignes = []
    for v in R:
        a = v['annees'].get(str(Y))
        if not a:
            continue
        mm = a['mois'][MC - 1]
        cum = [x for x in a['mois'][:MC] if x['rd'] is not None and x['pd'] is not None]
        cpd = sum(x['pd'] for x in cum) if cum else None; crd = sum(x['rd'] for x in cum) if cum else None
        ncum = len(cum)
        # dernier semestre DVF disponible sur l'année précédente ou en cours
        dv = None
        for A in (Y, Y - 1):
            b = v['annees'].get(str(A))
            if b:
                pub = [x for x in b['mois'] if x['rv'] is not None]
                if pub:
                    dv = (A, len(pub), sum(x['pv'] for x in pub), sum(x['rv'] for x in pub)); break
        lignes.append((v, mm, cpd, crd, dv, ncum))
    css = """body{font-family:Helvetica,Arial,sans-serif;margin:0;background:#f6f4ef;color:#1a1a1a}
header{background:#1a1a1a;color:#fff;padding:18px 28px}header h1{margin:0;font-size:22px}header h1 span{color:#BEAF87}
header p{margin:6px 0 0;color:#ccc;font-size:13px}main{padding:20px 28px;max-width:1200px}
h2{font-size:17px;border-bottom:2px solid #BEAF87;padding-bottom:4px;margin-top:28px}
table{border-collapse:collapse;width:100%;background:#fff;font-size:13px;margin:8px 0}
th,td{padding:6px 8px;border-bottom:1px solid #eee;text-align:right}th{background:#1a1a1a;color:#fff;font-weight:600}
td:first-child,th:first-child{text-align:left}.na{color:#aaa}.note{color:#6b6b6b;font-size:12px;line-height:1.5}
details{background:#fff;margin:8px 0;padding:6px 12px;border-radius:6px}summary{cursor:pointer;font-weight:700;padding:4px 0}
.leg span{display:inline-block;padding:2px 8px;border-radius:10px;color:#fff;font-size:12px;margin-right:6px}"""
    h = ['<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">',
         '<title>Contrôle mensuel des prévisions · %s %d</title><style>%s</style></head><body>' % (MOIS_FR[MC - 1], Y, css),
         '<header><h1>Contrôle mensuel des prévisions · <span>%s %d</span></h1>' % (MOIS_FR[MC - 1], Y),
         '<p>Mis à jour le %s · prévision figée au 1er janvier, comparée aux DPE réellement faits (ADEME) et aux ventes réelles (DVF, DGFiP)</p></header><main>' % AUJ.strftime('%d/%m/%Y'),
         '<p class="leg"><span style="background:#1f7a4d">écart ≤ 15 %</span><span style="background:#c98a00">15 à 30 %</span><span style="background:#b5121b">plus de 30 %</span></p>',
         '<h2>Synthèse : %s %d</h2><table><tr><th>Ville</th><th>Projets (DPE) prévus</th><th>Projets réels</th><th>Écart</th>'
         '<th>Cumul %d (mois connus) : prévus</th><th>Cumul : réels</th><th>Écart</th><th>Ventes DVF : période publiée</th><th>Prévues</th><th>Réelles</th><th>Écart</th></tr>' % (MOIS_FR[MC - 1], Y, Y)]
    for v, mm, cpd, crd, dv, ncum in lignes:
        per = ('janvier-%s %d' % (MOIS_FR[dv[1] - 1], dv[0])) if dv else 'pas encore publiée'
        h.append('<tr><td><b>%s</b></td><td>%s</td><td>%s</td>%s<td>%s</td><td>%s</td>%s<td>%s</td><td>%s</td><td>%s</td>%s</tr>' % (
            v['ville'], fmt(mm['pd']), fmt(mm['rd']), ecart_html(mm['rd'], mm['pd']), fmt(cpd), fmt(crd), ecart_html(crd, cpd),
            per, fmt(dv[2]) if dv else '–', fmt(dv[3]) if dv else '–', ecart_html(dv[3], dv[2]) if dv else '<td class="na">–</td>'))
    h.append('</table><p class="note">Projets = DPE de logement (obligatoires pour vendre ou louer), hors DPE d\'immeuble et campagnes groupées. '
             'Un tiret signifie que les DPE du mois ne sont pas encore tous publiés. Le cumul porte sur les mois complets. Les projets prévus sont les ventes prévues multipliées par le nombre habituel de DPE par vente dans chaque quartier (2023-2025). '
             'Les ventes DVF ne sont publiées que deux fois par an : le contrôle des ventes se fait donc par semestre, dès publication.</p>')
    h.append('<h2>Détail par ville</h2>')
    for v, mm, cpd, crd, dv, ncum in lignes:
        h.append('<details><summary>%s</summary><p class="note">DVF disponible jusqu\'au %s · DPE jusqu\'au %s</p>' % (
            v['ville'], datetime.date.fromisoformat(v['dvf_fin']).strftime('%d/%m/%Y'),
            datetime.date.fromisoformat(v['dpe_fin']).strftime('%d/%m/%Y') if v['dpe_fin'] else 'non disponible'))
        for A in sorted(v['annees']):
            a = v['annees'][A]
            h.append('<p class="note"><b>%s</b> · prévision calculée le %s avec les seules %s (ce qui était connu au 1er janvier)</p><table><tr><th>Mois</th><th>Ventes prévues</th><th>Ventes DVF réelles</th><th>Écart</th><th>Projets (DPE) prévus</th><th>Projets réels</th><th>Écart</th></tr>' % (
                A, datetime.date.fromisoformat(a['fait_le']).strftime('%d/%m/%Y'), a['base']))
            for x in a['mois']:
                h.append('<tr><td>%s</td><td>%s</td><td>%s</td>%s<td>%s</td><td>%s</td>%s</tr>' % (
                    MOIS_FR[x['m'] - 1], fmt(x['pv']), fmt(x['rv']), ecart_html(x['rv'], x['pv']), fmt(x['pd']), fmt(x['rd']), ecart_html(x['rd'], x['pd'])))
            h.append('</table>')
            if a['quartiers']:
                q = sorted(a['quartiers'], key=lambda z: z['r'] - z['p'])
                h.append('<p class="note"><b>Quartiers, %s %s</b> · plus de projets que prévu : %s · moins que prévu : %s</p>' % (
                    MOIS_FR[MC - 1], A,
                    ', '.join('%s (%d pour %s)' % (z['q'], z['r'], fmt(z['p'], 1)) for z in q[::-1][:3]),
                    ', '.join('%s (%d pour %s)' % (z['q'], z['r'], fmt(z['p'], 1)) for z in q[:3])))
        h.append('</details>')
    h.append('<h2>Méthode</h2><p class="note">La prévision de chaque année est calculée une seule fois, au début de l\'année, avec les seules ventes connues à ce moment-là, '
             'puis conservée sans modification : le contrôle compare donc ce qui avait vraiment été annoncé. Ventes : DVF géolocalisé (DGFiP, Etalab), ventes en bloc de 6 logements ou plus exclues. '
             'DPE : ADEME, base des DPE de logements existants. Quartiers : IRIS INSEE.</p></main></body></html>')
    return '\n'.join(h)


if __name__ == '__main__':
    refs = sorted(glob.glob(os.path.join(ICI, 'ref_*.json')))
    if CHOIX:
        refs = [r for r in refs if os.path.basename(r)[4:-5] in CHOIX]
    R = []
    for r in refs:
        try:
            R.append(controler_ville(r))
        except (Exception, SystemExit) as e:
            m.log('%s : contrôle impossible (%s)' % (r, e))
    hist_f = os.path.join(ICI, 'historique_controle.json')
    hist = json.load(open(hist_f, encoding='utf-8')) if os.path.exists(hist_f) else []
    hist = [h for h in hist if h.get('mois') != '%d-%02d' % (Y, MC)]
    for v in R:
        a = v['annees'].get(str(Y))
        if a:
            x = a['mois'][MC - 1]
            hist.append(dict(mois='%d-%02d' % (Y, MC), ville=v['ville'], dpe_prevus=x['pd'], dpe_reels=x['rd'], ventes_prevues=x['pv'], ventes_reelles=x['rv'], fait_le=str(AUJ)))
    json.dump(hist, open(hist_f, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    open(os.path.join(SORTIE, 'controle-mensuel.html'), 'w', encoding='utf-8').write(rapport(R))
    json.dump(R, open(os.path.join(ICI, 'dernier_controle.json'), 'w', encoding='utf-8'), ensure_ascii=False)
    m.log('Rapport écrit : %s' % os.path.join(SORTIE, 'controle-mensuel.html'))
