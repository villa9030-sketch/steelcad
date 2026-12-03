"""Prova a schermo del cilindro dal comando Cono (03/12): Ø uguali, calandrato; prima era il taglio di testa «in pianta» (20/11): il profilo a Z di Stefano (fondo 500 × 20, piega 30 su,
piega 40 giù), «Bordi e tagli ▾ → Taglio a 45°»: la finestra parte «in pianta», i nomi dei lati cambiano con la
scelta, l'anteprima c'è, Taglia → taglio nell'albero, pannello con «in pianta». Screenshot nella cartella.

    python tools/prova_ui_taglio_pianta.py [cartella_screenshot] [porta]
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from ui_barra import comando

ROOT = Path(__file__).resolve().parents[1]
PY = Path(sys.executable)
out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp())
PORTA = int(sys.argv[2]) if len(sys.argv) > 2 else 5283
out.mkdir(parents=True, exist_ok=True)
tmp = Path(tempfile.mkdtemp())
cart = tmp / 'lavori'
cart.mkdir()
env = {**os.environ, 'STEELCAD_HOME': str(tmp / '.sc'), 'USERPROFILE': str(tmp), 'STEELCAD_RULES': str(tmp / 'r.json')}
srv = subprocess.Popen([str(PY), str(ROOT / 'app' / 'dev_server.py'), '--porta', str(PORTA), '--cartella', str(cart)], cwd=str(ROOT),
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=0x08000000, env=env)
while not srv.stdout.readline().startswith(b'http'):
    pass
esiti = []


def ok(t, c):
    esiti.append(bool(c))
    print(('OK   ' if c else 'NO   ') + t, flush=True)


CHROME = 'C:/Users/Stefano/AppData/Local/ms-playwright/chromium-1243/chrome-win64/chrome.exe'
API = "async ([m, a]) => { const r = await (await fetch('/api/' + m, {method: 'POST', body: JSON.stringify(a)})).json(); await window.__steelcad.apply(r); return r.ok || r.message; }"
try:
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=CHROME, args=['--use-angle=swiftshader', '--enable-unsafe-swiftshader'])
        pg = b.new_page(viewport={'width': 1500, 'height': 900})
        err = []
        pg.on('pageerror', lambda e: err.append(str(e)))
        pg.goto(f'http://127.0.0.1:{PORTA}/?dev')
        pg.wait_for_function('window.__steelcad && window.__steelcad.ready', timeout=30000)
        ok('cilindro creato', pg.evaluate(API, ['new_project', ['cono', {'name': 'Virola', 'D1': 300, 'D2': 300, 'H': 200, 'spessore': 2, 'modo': 'rolled', 'riferimento': 'esterno'}]]) is True)
        pg.evaluate('window.__steelcad.hideHome && window.__steelcad.hideHome()')
        time.sleep(1.5)
        ok('nessun errore nel progetto', pg.evaluate('window.__steelcad.state.errors.length') == 0)
        ok('nome cilindro', 'Cilindro calandrato' == pg.evaluate('window.__steelcad.state.sheet.data.shape_info.nome'))
        pg.click('#bottom .tabs button[data-tab="sheet"]') if pg.query_selector('#bottom .tabs button[data-tab="sheet"]') else None
        time.sleep(0.8)
        testo = pg.inner_text('body')
        ok('sviluppo 936,19 nel pannello', '936,19' in testo)
        pg.screenshot(path=str(out / 'cil1.png'))
        ok('nessun errore di pagina', not err)
        if err:
            print(err)
        b.close()
finally:
    srv.kill()
print(f'{sum(esiti)}/{len(esiti)}')
sys.exit(0 if all(esiti) else 1)
