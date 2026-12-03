"""Metti nel vano con un telaio fatto da più pezzi (20/11, ALLSER: quattro profili a Z tagliati a 45° in pianta e
accoppiati di testa, lo sportello da mettere dentro). Prima: «il pezzo fermo non è un telaio piatto», perché si
guardava solo il profilo cliccato. Adesso il telaio sono i pezzi accoppiati (o bloccati insieme) col cliccato; gli
accoppiamenti si fanno sui profili veri, quindi se un profilo cambia lo sportello resta centrato."""
import shutil
from pathlib import Path

import numpy as np
import pytest

from app.service import Service
from cad_engine import assembly as A

DATI = Path(__file__).parent / 'data' / 'vano_allser'


@pytest.fixture()
def allser(tmp_path):
    for f in DATI.iterdir():
        shutil.copy(f, tmp_path / f.name)
    s = Service()
    assert s.open(str(tmp_path / 'ALLSER ASSIEME 850X650.steelcad-asm'))['ok']
    assert s.asm_insert(str(tmp_path / 'ALLSER SPORTELLO 850X650.steelcad'))['ok']
    return s, s.asm.instances[-1]['id'], tmp_path


def _ingombro(s, iid):
    i = s.asm.instance(iid)
    b = A.placed_shape(s.asm_parts[i['file']], i['R'], i['T']).bounding_box()
    return np.array([b.min.X, b.min.Y, b.min.Z, b.max.X, b.max.Y, b.max.Z])


@pytest.mark.parametrize('cliccato', ['I1', 'I3'])
def test_il_vano_tra_i_quattro_profili(allser, cliccato):
    s, sp, _ = allser
    r = s.asm_vano({'inst': sp}, {'inst': cliccato}, {}, prova=True)
    assert r['ok'], r
    assert len(r['vani']) == 1 and r['vani'][0]['ci_sta']
    assert (r['vani'][0]['W'], r['vani'][0]['H']) == pytest.approx((840, 640), abs=0.01)
    assert {g['mm'] for g in r['giochi']} == {5.0}


def test_accoppiamenti_sui_profili_veri_e_resta_centrato(allser):
    s, sp, tmp = allser
    r = s.asm_vano({'inst': sp}, {'inst': 'I1'}, {})
    assert r['ok'], r
    assert s.state()['errors'] == []
    centra = [m for m in s.asm.mates if m['type'] == 'centra' and m['b']['inst'] == sp]
    assert sorted((m['a']['inst'], m['a2']['inst']) for m in centra) == [('I1', 'I2'), ('I3', 'I4')]
    tl = np.min([_ingombro(s, x)[:3] for x in ('I1', 'I2', 'I3', 'I4')], axis=0)
    th = np.max([_ingombro(s, x)[3:] for x in ('I1', 'I2', 'I3', 'I4')], axis=0)
    b = _ingombro(s, sp)
    # centrato nel telaio in pianta
    assert (b[0] + b[3]) / 2 == pytest.approx((tl[0] + th[0]) / 2, abs=1e-3)
    assert (b[1] + b[4]) / 2 == pytest.approx((tl[1] + th[1]) / 2, abs=1e-3)
    # salvato e riaperto: lo stesso posto (il risolutore rimette lo sportello coi profili da tutte e due le parti)
    assert s.save(str(tmp / 'rifatto.steelcad-asm'))['ok']
    t = Service()
    assert t.open(str(tmp / 'rifatto.steelcad-asm'))['ok']
    assert _ingombro(t, sp) == pytest.approx(b, abs=1e-3)
    assert t.state()['errors'] == []


def test_un_pezzo_solo_che_non_e_telaio_lo_dice_ancora(tmp_path):
    """Un profilo da solo, senza altri pezzi accoppiati: il messaggio di sempre."""
    shutil.copy(DATI / 'ALLSER TELAIO 850.steelcad', tmp_path / 'p.steelcad')
    shutil.copy(DATI / 'ALLSER SPORTELLO 850X650.steelcad', tmp_path / 's.steelcad')
    s = Service()
    assert s.new_assembly_con_pezzi('A', [{'path': str(tmp_path / 'p.steelcad')}, {'path': str(tmp_path / 's.steelcad')}])['ok']
    a, b = (i['id'] for i in s.asm.instances)
    r = s.asm_vano({'inst': b}, {'inst': a}, {}, prova=True)
    assert not r['ok'] and 'telaio piatto' in r['message']
