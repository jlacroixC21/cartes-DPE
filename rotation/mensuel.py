"""Mise à jour mensuelle : contrôle prévu / réalisé + régénération des cartes de rotation (vue prévision seule).
Usage (depuis la racine du dépôt cartes-DPE) : python rotation/mensuel.py
Écrit à la racine du dépôt : controle-mensuel.html et carte-rotation-<ville>.html."""
import glob, os, shutil, subprocess, sys
ICI = os.path.dirname(os.path.abspath(__file__))
RACINE = os.path.dirname(ICI)
INJ = """<style>#g-per{display:none!important}#g-vue .fb[data-v="h"]{display:none!important}</style>
<script>window.addEventListener('load',function(){try{setVue('p')}catch(e){}});</script>
</body>"""
villes = [a for a in sys.argv[1:] if not a.startswith('--')]
r = subprocess.run([sys.executable, os.path.join(ICI, 'controle_mensuel.py'), RACINE] + villes, cwd=ICI)
import urllib.request
try:
    urllib.request.urlopen('https://data.ademe.fr/data-fair/api/v1/datasets/dpe03existant/lines?size=1', timeout=60).read()
    ademe = True
except Exception as e:
    ademe = False
    print('ADEME injoignable (%s) : cartes non régénérées pour ne pas perdre leur onglet DPE' % e)
if ademe or '--forcer-cartes' in sys.argv:
    subprocess.run([sys.executable, os.path.join(ICI, 'maj_carte_rotation.py'), '--sans-git'] + [v for v in villes if not v.startswith('--')], cwd=ICI)
n = 0
for f in glob.glob(os.path.join(ICI, 'carte-rotation-*.html')):
    s = open(f, encoding='utf-8').read()
    if s.count('</body>') == 1 and 'g-per{display:none' not in s:
        s = s.replace('</body>', INJ)
    open(os.path.join(RACINE, os.path.basename(f)), 'w', encoding='utf-8').write(s)
    os.remove(f); n += 1
print('cartes copiées à la racine :', n)
