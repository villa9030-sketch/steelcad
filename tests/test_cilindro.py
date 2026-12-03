"""Cilindro dal comando Cono (03/12, Stefano: «se lo disegno con Ø uguali sopra e sotto, cioè una striscia calandrata,
non me lo disegna»). Ø grande = Ø piccolo: calandrato = virola, sviluppo rettangolo lungo come la circonferenza in
asse lamiera; a pieghe = tubo a facce, le pieghe fanno il giro intero."""
import math
import os
import tempfile

import build123d as bd
import ezdxf
import pytest

os.environ.setdefault('STEELCAD_HOME', tempfile.mkdtemp())

from app.service import Service  # noqa: E402


@pytest.fixture(autouse=True)
def regole_a_parte(tmp_path, monkeypatch):
    monkeypatch.setenv('STEELCAD_RULES', str(tmp_path / 'regole.json'))


def cilindro(modo, rif='esterno', D=300, H=200, t=2):
    s = Service()
    r = s.new_project('cono', {'name': 'V', 'D1': D, 'D2': D, 'H': H, 'spessore': t, 'modo': modo,
                               'riferimento': rif, 'raggio': 1, 'k': 0.21})
    assert r['ok'], r
    assert s.state()['errors'] == []
    return s


@pytest.mark.parametrize('rif,d_asse', [('esterno', 298), ('interno', 302), ('asse', 300)])
def test_calandrato_sviluppo_lungo_come_la_circonferenza_in_asse(rif, d_asse):
    s = cilindro('rolled', rif)
    d = s.state()['sheet']['data']
    assert d['flat_size'] == pytest.approx([math.pi * d_asse, 200], abs=1e-3)
    assert s.result.body.sheet.bend_lines == [] and d['shape_info']['cilindro']
    sol = bd.Shape.cast(s.result.body.shape)
    bb = sol.bounding_box()
    assert (bb.size.X, bb.size.Y, bb.size.Z) == pytest.approx((d_asse + 2, d_asse + 2, 200), abs=1e-3)
    # un tubo vero: volume = corona × altezza
    assert sol.volume == pytest.approx(math.pi / 4 * ((d_asse + 2) ** 2 - (d_asse - 2) ** 2) * 200, rel=1e-4)


def test_a_pieghe_il_giro_intero():
    s = cilindro('press')
    righe = s.result.body.sheet.bend_rows
    assert len(righe) >= 12
    # n facce, n − 1 pieghe (la giunzione è aperta): ogni piega 360/n
    assert sum(b['angle'] for b in righe) == pytest.approx(360 * len(righe) / (len(righe) + 1), abs=1e-3)
    bb = bd.Shape.cast(s.result.body.shape).bounding_box()
    assert bb.size.Z == pytest.approx(200, abs=1e-3) and bb.size.X == pytest.approx(300, abs=0.1)


@pytest.mark.parametrize('modo', ['rolled', 'press'])
def test_dxf(tmp_path, modo):
    s = cilindro(modo)
    p = tmp_path / 'v.dxf'
    assert s.export_dxf(str(p))['ok']
    lay = {}
    for e in ezdxf.readfile(str(p)).modelspace():
        lay.setdefault(e.dxf.layer, []).append(e.dxftype())
    assert lay.get('CUT')
    assert lay.get('BEND', []).count('LINE') == len(s.result.body.sheet.bend_lines)


def test_cono_vero_resta_uguale_e_piu_grande_sotto_no():
    s = Service()
    assert s.new_project('cono', {'D1': 400, 'D2': 200, 'H': 300, 'spessore': 2, 'modo': 'rolled'})['ok']
    assert s.state()['sheet']['data']['shape_info']['nome'] == 'Tronco di cono'
    t = Service()
    r = t.new_project('cono', {'D1': 200, 'D2': 300, 'H': 300, 'spessore': 2})
    assert not r['ok'] or t.state()['errors']
