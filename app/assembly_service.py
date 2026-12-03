"""La modalità assieme del servizio: più pezzi SteelCAD messi insieme con gli accoppiamenti.

Quando è aperto un assieme (self.asm), lo stato, la scena e la selezione parlano dell'assieme; aprendo un suo
pezzo si passa al pezzo e con "Torna all'assieme" si rientra (i pezzi cambiati si rileggono da soli).
"""
from __future__ import annotations

import copy
import math
import re
import time
from pathlib import Path

import numpy as np

from app.assembly_moto_service import MotoMixin
from cad_engine import assembly as A
from cad_engine import assembly_moto as AM
from cad_engine.errors import SteelCADError
from cad_engine.units import fmt_kg, fmt_mm


def _ok(**kw):
    return {'ok': True, **kw}



def _in_assieme(fn):
    """I comandi dell'assieme fuori da un assieme (dal menu comandi, mentre si lavora su un pezzo): un messaggio."""
    import functools

    @functools.wraps(fn)
    def dentro(self, *a, **kw):
        if self.asm is None:
            return {'ok': False, 'code': 'assieme', 'message': 'Questo comando è per gli assiemi: apri o crea un assieme.'}
        return fn(self, *a, **kw)
    return dentro

class AssemblyMixin(MotoMixin):
    asm = None

    # ------------------------------------------------------------------ apertura, salvataggio, cronologia
    def _asm_set(self, asm, path=None):
        self.asm = asm
        self.asm_parts = {}
        self.asm_moto = {}                          # 05/11: i giunti mossi a mano (non si salva)
        self.asm_undo, self.asm_redo = [], []
        self.asm_dirty = False
        self._asm_ritorno = None
        self.path = Path(path) if path else None
        self.blank = False
        self.asm_ritrovati, self._asm_cercati = [], set()
        self._asm_reload()
        self.scene_version += 1

    def _ritrova_pezzo(self, vecchio: str, cartelle_prima=()) -> str | None:
        """Un pezzo che non è più dove l'assieme l'aveva lasciato (spostato a mano, 23/10): lo si cerca per nome
        nelle cartelle dove ne sono già stati ritrovati altri, accanto all'assieme e sotto, poi in Documenti\\SteelCAD.
        Se ce n'è più d'uno con quel nome non si tira a indovinare."""
        nome = Path(vecchio).name
        luoghi = [Path(c) for c in cartelle_prima]
        if self.path:
            luoghi.append(Path(self.path).parent)
        luoghi.append(Path.home() / 'Documents' / 'SteelCAD')
        visti = set()
        for base in luoghi:
            try:
                if not base.is_dir() or str(base) in visti:
                    continue
                visti.add(str(base))
                if (base / nome).is_file():
                    return str((base / nome).resolve())
                trovati = {str(x.resolve()) for _, x in zip(range(50), base.rglob(nome)) if x.is_file()}
            except OSError:
                continue
            if len(trovati) == 1:
                return trovati.pop()
            if len(trovati) > 1:
                return None
        return None

    def _sposta_pezzo(self, vecchio: str, nuovo: str):
        for i in self.asm.instances:
            if i['file'] == vecchio:
                i['file'] = nuovo
        self.asm_ritrovati = list(getattr(self, 'asm_ritrovati', [])) + [{'name': Path(nuovo).stem, 'folder': str(Path(nuovo).parent)}]
        self.asm_dirty = True

    def _asm_reload(self):
        """Rilegge i pezzi (solo quelli cambiati) e rimette a posto le istanze."""
        t0 = time.perf_counter()
        self.asm_errors = []
        # i pezzi spostati si ritrovano da soli; quelli che non si trovano restano in elenco, con «Cerca…»
        cercati = getattr(self, '_asm_cercati', set())
        cartelle = []
        for f in dict.fromkeys(i['file'] for i in self.asm.instances):
            if Path(f).exists() or f in cercati:
                continue
            nuovo = self._ritrova_pezzo(f, cartelle)
            if nuovo:
                self._sposta_pezzo(f, nuovo)
                cartelle.insert(0, str(Path(nuovo).parent))
            else:
                cercati.add(f)
        self._asm_cercati = cercati
        parti = {}
        for i in self.asm.instances:
            if i['file'] in parti:
                continue
            try:
                parti[i['file']] = A.load_part(i['file'], self._pila())
            except SteelCADError as ex:
                self.asm_errors.append({'id': i['id'], 'message': ex.message})
        self.asm_parts = parti
        self._nomi_dai_pezzi()
        validi = A.Assembly(self.asm.name, [i for i in self.asm.instances if i['file'] in parti],
                            [m for m in self.asm.mates if m['a']['inst'] in self._asm_ids(parti) and m['b']['inst'] in self._asm_ids(parti)],
                            self.asm.path)
        # 05/11: i giunti mossi a mano (cerniera aperta): per il risolutore, senza cambiare il disegno
        self.asm.moto = validi.moto = self._moto()
        validi.gruppi = self.asm.gruppi
        A.solve(validi, parti)
        self.asm.warnings = getattr(validi, 'warnings', [])
        self.asm_ms = (time.perf_counter() - t0) * 1000

    def _nomi_dai_pezzi(self):
        """Le copie che si chiamano ancora come il modello («Lamiera», «Lamiera (2)») prendono il nome del pezzo (03/11)."""
        for i in self.asm.instances:
            part = self.asm_parts.get(i['file'])
            if part is None:
                continue
            m = re.match(r'^(.*?)(?: \((\d+)\))?$', str(i.get('name') or ''))
            base, n = m.group(1), m.group(2)
            nome = part.doc.meta.get('name') or Path(i['file']).stem
            # 03/11: anche la copia che si chiamava come il pezzo («Piastra base») segue il pezzo rinominato da solo
            # (clic sul nome in alto); un nome dato a mano solo alla copia resta. dal_pezzo: il nome del pezzo che aveva
            dal = i.get('dal_pezzo')
            if (A.nome_di_partenza(base) or (dal and base == dal)) and base != nome:
                i['name'] = f'{nome} ({n})' if n else nome
                base = nome
            if base == nome:
                i['dal_pezzo'] = nome

    @_in_assieme
    def asm_rinomina(self, iid: str, nome: str) -> dict:
        """Il nome del pezzo (03/11): si scrive nel file del pezzo, così vale per tutte le sue copie, la distinta e le
        tavole. Le copie tengono il loro numero («Staffa (2)»)."""
        from cad_engine import project_io
        nome = str(nome or '').strip()
        if not nome:
            return {'ok': False, 'message': 'Scrivi il nome del pezzo.'}
        if re.search(r'[\\/:*?"<>|]', nome):
            return {'ok': False, 'message': 'Nel nome non vanno i segni \\ / : * ? " < > |'}
        try:
            i = self.asm.instance(iid)
        except SteelCADError as ex:
            return {'ok': False, 'message': ex.message}
        f = Path(i['file'])
        try:
            if f.name.endswith(A.EXT):                  # un sottoassieme: il nome sta nel suo file d'assieme
                sotto = A.load(f)
                sotto.name = nome
                A.save(sotto, f)
            else:
                doc = project_io.load(f)
                doc.meta['name'] = nome
                project_io.save(doc, f)
        except Exception as ex:  # noqa: BLE001
            return {'ok': False, 'message': f'Il pezzo non si rinomina: {getattr(ex, "message", ex)}'}

        def fn():
            k = 0
            for j in self.asm.instances:
                if j['file'] == i['file']:
                    k += 1
                    j['name'] = nome if k == 1 else f'{nome} ({k})'
            return {'select': iid}
        r = self._asm_change(f'Nome: {nome}', fn)
        if r.get('ok'):
            r['message'] = f'Il pezzo si chiama «{nome}» (anche in distinta e nelle tavole). Il file resta {f.name}.'
        return r

    def _asm_ids(self, parti):
        return {i['id'] for i in self.asm.instances if i['file'] in parti}

    def asm_ritrova_in(self, vecchio: str, nuovo: str) -> dict:
        """Il pezzo mancante indicato a mano (Cerca…): si usa quel file, e gli altri mancanti si cercano per nome nella
        stessa cartella (di solito sono stati spostati tutti insieme)."""
        q = Path(nuovo)
        if not q.is_file():
            return {'ok': False, 'message': f'{q.name} non c’è.'}
        self.asm_ritrovati = []
        self._sposta_pezzo(vecchio, str(q.resolve()))
        for f in dict.fromkeys(i['file'] for i in self.asm.instances):
            if not Path(f).exists() and (q.parent / Path(f).name).is_file():
                self._sposta_pezzo(f, str((q.parent / Path(f).name).resolve()))
        self._asm_cercati = set()
        self._asm_reload()
        self.scene_version += 1
        n = len(self.asm_ritrovati)
        self.asm_ritrovati = []                     # li hai indicati tu: non sono «ritrovati da solo»
        r = _ok(state=self.state())
        r['message'] = (f'Ritrovat{"o" if n == 1 else "i"} {n} pezz{"o" if n == 1 else "i"}: salva l’assieme per ricordare '
                        'dove stanno adesso.')
        return r

    def new_assembly(self, name: str = 'Assieme') -> dict:
        self._asm_set(A.Assembly(name or 'Assieme'))
        return _ok(state=self.state())

    def new_assembly_con_pezzi(self, name: str, pezzi: list) -> dict:
        """Assieme nuovo coi pezzi scelti e le loro quantità (22/10: una scatola = fondo 1, parete A 2, parete B 2):
        ogni copia entra a fianco della precedente; il primo pezzo resta fermo (la base)."""
        lista = []
        for p in pezzi or []:
            try:
                n = int(p.get('n') or 1)
            except (TypeError, ValueError):
                n = 0
            if not 1 <= n <= 100:
                return {'ok': False, 'message': f'Quantità di «{Path(str(p.get("path"))).stem}»: scrivi un numero da 1 a 100.'}
            lista += [str(p['path'])] * n
        r = self.new_assembly(name)
        if not r.get('ok') or not lista:
            return r
        for k, f in enumerate(lista):
            r = self.asm_insert(f)
            if not r.get('ok'):
                return r
            if k == 0:
                self.asm.instances[0]['fixed'] = True
        self.asm_undo.clear()                       # Annulla non torna all'assieme vuoto: è il punto di partenza
        r = _ok(state=self.state())
        # 04/11 (occhio): come metterli al loro posto lo dice la riga «prossimo passo» in basso: il messaggio non lo ripete
        r['message'] = (f'Assieme con {len(lista)} {"pezzo" if len(lista) == 1 else "pezzi"}: «{self.asm.instances[0]["name"]}» è fermo'
                        + (', gli altri sono a fianco.' if len(lista) > 1 else '.'))
        return r

    def _asm_change(self, label: str, fn):
        prima = self.asm.to_dict()
        try:
            out = fn()
            self._asm_reload()
        except Exception as ex:  # noqa: BLE001 - qualunque errore: l'assieme torna com'era
            self.asm.__dict__.update(A.Assembly.from_dict(prima, self.asm.path).__dict__)
            self._asm_reload()
            if isinstance(ex, SteelCADError):
                return {'ok': False, 'message': ex.message, 'code': ex.code}
            from app.service import _err
            return _err(ex)
        self.asm_undo.append((label, prima))
        self.asm_redo.clear()
        self.asm_dirty = True
        self.scene_version += 1
        r = _ok(state=self.state())
        if isinstance(out, dict):
            r.update(out)
        return r

    def _asm_undo(self, avanti=False):
        da, a = (self.asm_redo, self.asm_undo) if avanti else (self.asm_undo, self.asm_redo)
        if not da:
            return _ok(state=self.state())
        label, d = da.pop()
        a.append((label, self.asm.to_dict()))
        self.asm = A.Assembly.from_dict(d, self.asm.path)
        self._asm_reload()
        self.asm_dirty = True
        self.scene_version += 1
        return _ok(state=self.state())

    def asm_history_goto(self, pos) -> dict:
        pos = int(pos)
        qui = len(self.asm_undo)
        if not 0 <= pos <= qui + len(self.asm_redo):
            return {'ok': False, 'message': 'Quel passo non c’è più.'}
        r = _ok(state=self.state())
        for _ in range(abs(pos - qui)):
            r = self._asm_undo(pos > qui)
        return r

    def _asm_save(self, path=None):
        p = Path(path) if path else self.path
        if p is None:
            return {'ok': False, 'code': 'serve_percorso', 'message': 'Scegli dove salvare l’assieme.'}
        self.path = A.save(self._asm_salvabile(), p)      # 05/11: i giunti nella posizione disegnata
        self.asm.path = self.path
        self.asm_dirty = False
        from app.service import _add_recent
        _add_recent(self.path)
        return _ok(state=self.state(), path=str(self.path))

    def _asm_open(self, path):
        asm = A.load(path)
        self._asm_set(asm, path)
        from app.service import _add_recent
        _add_recent(Path(path))
        return _ok(state=self.state())

    # ------------------------------------------------------------------ istanze
    def _pila(self) -> tuple:
        """Gli assiemi che stanno leggendo questo (per non mettere un assieme dentro se stesso)."""
        return (str(Path(self.asm.path).resolve()),) if self.asm is not None and self.asm.path else ()

    def _non_sotto(self, i: dict, cosa: str):
        if str(i['file']).endswith(A.EXT):
            raise A.AssemblyError(f'«{i["name"]}» è un sottoassieme: {cosa} si fa sui suoi pezzi. Aprilo («Apri il '
                                  'sottoassieme»), cambia il pezzo e torna qui.')

    @_in_assieme
    def asm_insert(self, path: str) -> dict:
        """Mette nell'assieme una copia del pezzo (file .steelcad) o di un altro assieme (.steelcad-asm, un
        sottoassieme: un blocco solo), a destra di quello che c'è già."""
        p = Path(path).resolve()

        def fn():
            part = A.load_part(p, self._pila())
            dx = 0.0
            if self.asm.instances:
                xs = []
                for i in self.asm.instances:
                    pp = self.asm_parts.get(i['file'])
                    if pp is not None:
                        bb = A.placed_shape(pp, i['R'], i['T']).bounding_box() if i.get('R') else None
                        if bb is not None:
                            xs.append(bb.max.X)
                bb0 = __import__('build123d').Shape.cast(part.shape).bounding_box()
                dx = (max(xs) if xs else 0) + 50 - bb0.min.X
            iid = self.asm.new_id('I', {i['id'] for i in self.asm.instances})
            nome = A.nome_visibile(part.doc, p)
            n = sum(1 for i in self.asm.instances if i['file'] == str(p))
            self.asm.instances.append({'id': iid, 'file': str(p), 'name': f'{nome} ({n + 1})' if n else nome,
                                       'R': np.eye(3).tolist(), 'T': [dx, 0, 0]})
            return {'select': iid}
        return self._asm_change(f'Inserisci {p.stem}', fn)

    _VERSI = {'destra': (1, 0, 0), 'sinistra': (-1, 0, 0), 'dietro': (0, 1, 0), 'davanti': (0, -1, 0),
              'su': (0, 0, 1), 'giu': (0, 0, -1)}

    @_in_assieme
    def asm_ripeti(self, iid: str, quante, passo, verso: str = 'destra', su_lunghezza=None) -> dict:
        """Lo stesso pezzo ripetuto in fila (03/11: la stessa staffa × 4): quante in tutto (originale compreso), a
        passo «passo» mm verso «verso» (destra, sinistra, dietro, davanti, su, giu); con su_lunghezza (mm) il passo
        lo calcola Radius: la prima e l'ultima a quella distanza. Le copie restano bloccate all'originale: si muovono
        con lui (se lo rimetti con Appoggia, la fila viene dietro). Un solo Annulla."""
        from app.service import _numero
        try:
            n = int(float(str(quante).replace(',', '.')))
        except ValueError:
            return {'ok': False, 'message': 'Quante: scrivi un numero.'}
        if not 2 <= n <= 100:
            return {'ok': False, 'message': 'Quante in tutto: da 2 a 100 (compresa quella che c’è).'}
        if verso not in self._VERSI:
            return {'ok': False, 'message': f'Verso «{verso}» sconosciuto.'}
        try:
            if su_lunghezza not in (None, ''):
                p = _numero(su_lunghezza, 'la lunghezza') / (n - 1)
            else:
                p = _numero(passo, 'il passo')
        except SteelCADError as ex:
            return {'ok': False, 'message': ex.message}
        if p <= 0:
            return {'ok': False, 'message': 'Il passo deve essere più di zero.'}
        d = np.array(self._VERSI[verso], dtype=float)
        nuovi = []

        def fn():
            i = self.asm.instance(iid)
            base = re.sub(r' \(\d+\)$', '', i['name'])
            gia = sum(1 for j in self.asm.instances if j['file'] == i['file'])
            usati = {j['id'] for j in self.asm.instances}
            mate_usati = {m['id'] for m in self.asm.mates}
            R0, T0 = np.array(i['R'], dtype=float), np.array(i['T'], dtype=float)
            for k in range(1, n):
                nid = self.asm.new_id('I', usati)
                usati.add(nid)
                gia += 1
                self.asm.instances.append({'id': nid, 'file': i['file'], 'name': f'{base} ({gia})',
                                           'R': R0.tolist(), 'T': (T0 + d * p * k).tolist()})
                mid = self.asm.new_id('M', mate_usati)
                mate_usati.add(mid)
                self.asm.mates.append({'id': mid, 'type': 'blocca', 'a': {'inst': iid}, 'b': {'inst': nid}, 'offset': 0.0,
                                       'flip': False, 'rel_R': np.eye(3).tolist(), 'rel_T': (R0.T @ (d * p * k)).tolist(),
                                       'da': 'ripeti'})
                nuovi.append(nid)
            return {'select': iid}
        r = self._asm_change(f'{n} × {self.asm.instance(iid)["name"]}', fn)
        if r.get('ok'):
            r['message'] = (f'{n} × «{re.sub(r" [(][0-9]+[)]$", "", self.asm.instance(iid)["name"])}» in fila verso {verso.replace("giu", "giù")}, '
                            f'passo {fmt_mm(round(p, 2))} mm. Le copie seguono l’originale: spostalo e vengono dietro.')
            r['copie'] = nuovi
        return r

    @_in_assieme
    def asm_remove(self, iid: str) -> dict:
        def fn():
            self.asm.instance(iid)
            self.asm.instances = [i for i in self.asm.instances if i['id'] != iid]
            self.asm.mates = [m for m in self.asm.mates if iid not in (m['a']['inst'], m['b']['inst'])]
            self._togli_dai_gruppi(iid)
        return self._asm_change(f'Togli {iid}', fn)

    @_in_assieme
    def asm_move(self, iid: str, dx, dy, dz) -> dict:
        from app.service import _numero

        def fn():
            self.asm.instance(iid)
            d = [_numero(v or 0, 'lo spostamento') for v in (dx, dy, dz)]
            for x in A.compagni(self.asm, iid):         # i pezzi bloccati insieme si spostano tutti
                i = self.asm.instance(x)
                i['T'] = (np.array(i.get('T') or [0, 0, 0]) + d).tolist()
        return self._asm_change(f'Sposta {iid}', fn)

    @_in_assieme
    def asm_rotate(self, iid: str, axis: str, deg) -> dict:
        """Ruota attorno al centro del pezzo, lungo un asse del mondo (X, Y, Z)."""
        from app.service import _numero

        def fn():
            if str(axis).lower() not in ('x', 'y', 'z'):
                raise A.AssemblyError('Si ruota attorno a X, Y o Z.')
            gradi = _numero(deg, 'l’angolo')
            i = self.asm.instance(iid)
            part = self.asm_parts[i['file']]
            R, T = np.array(i['R']), np.array(i['T'])
            bb = __import__('build123d').Shape.cast(part.shape).bounding_box()
            c = R @ np.array([(bb.min.X + bb.max.X) / 2, (bb.min.Y + bb.max.Y) / 2, (bb.min.Z + bb.max.Z) / 2]) + T
            d = {'x': [1, 0, 0], 'y': [0, 1, 0], 'z': [0, 0, 1]}[axis.lower()]
            Q = A._rot_axis(np.array(d, dtype=float), np.radians(gradi))
            insieme = A.compagni(self.asm, iid)
            if len(insieme) > 1:                        # bloccati insieme: girano tutti attorno al centro del gruppo
                c = self._centro_gruppo(insieme)
                self._sposta_compagni(iid, Q, c - Q @ c, anche_lui=True)
                return
            i['R'] = (Q @ R).tolist()
            i['T'] = (Q @ (T - c) + c).tolist()
        return self._asm_change(f'Ruota {iid}', fn)

    @_in_assieme
    def asm_rotate_all(self, axis: str, deg) -> dict:
        """Ruota tutto l'assieme insieme (gli accoppiamenti restano rispettati) attorno al suo centro, lungo X, Y o Z."""
        from app.service import _numero

        def fn():
            if str(axis).lower() not in ('x', 'y', 'z'):
                raise A.AssemblyError('Si ruota attorno a X, Y o Z.')
            gradi = _numero(deg, 'l’angolo')
            if not self.asm.instances:
                raise A.AssemblyError('L’assieme è vuoto: non c’è niente da ruotare.')
            punti = []
            for i in self.asm.instances:
                part = self.asm_parts.get(i['file'])
                if part is None:
                    continue
                bb = __import__('build123d').Shape.cast(part.shape).bounding_box()
                Ri, Ti = np.array(i['R']), np.array(i['T'])
                for x in (bb.min.X, bb.max.X):
                    for y in (bb.min.Y, bb.max.Y):
                        for z in (bb.min.Z, bb.max.Z):
                            punti.append(Ri @ np.array([x, y, z]) + Ti)
            c = (np.min(punti, axis=0) + np.max(punti, axis=0)) / 2 if punti else np.zeros(3)
            d = {'x': [1, 0, 0], 'y': [0, 1, 0], 'z': [0, 0, 1]}[axis.lower()]
            Q = A._rot_axis(np.array(d, dtype=float), np.radians(gradi))
            for i in self.asm.instances:
                Ri, Ti = np.array(i['R']), np.array(i['T'])
                i['R'] = (Q @ Ri).tolist()
                i['T'] = (Q @ (Ti - c) + c).tolist()
        return self._asm_change(f'Ruota l’assieme attorno a {str(axis).upper()}', fn)

    @_in_assieme
    def asm_set(self, iid: str, fields: dict) -> dict:
        def fn():
            i = self.asm.instance(iid)
            if 'name' in fields and str(fields['name']).strip():
                i['name'] = str(fields['name']).strip()
            if 'fixed' in fields:
                for j in self.asm.instances:
                    j.pop('fixed', None)
                if fields['fixed']:
                    i['fixed'] = True
        return self._asm_change(f'{iid}: modifica', fn)

    # ------------------------------------------------------------------ accoppiamenti
    def _asm_face(self, iid, face_index):
        from cad_engine.topology.naming import _faces_of
        i = self.asm.instance(iid)
        part = self.asm_parts.get(i['file'])
        if part is None:
            raise A.AssemblyError(f'Il pezzo di {iid} non si legge.')
        facce = list(_faces_of(part.shape))
        if face_index is None or not 0 <= int(face_index) < len(facce):
            raise A.AssemblyError('Clicca una faccia del pezzo.')
        return {'inst': iid, **A.face_info(part, facce[int(face_index)])}

    # cosa vuole ogni accoppiamento: le facce da cliccare (fermo, mobile) e il messaggio se non vanno
    _SERVE = {
        'faccia': ({'piana'}, {'piana'}, 'Faccia su faccia vuole due facce piane.'),
        'distanza': ({'piana'}, {'piana'}, 'Distanza vuole due facce piane.'),
        'asse': ({'cilindrica'}, {'cilindrica'}, 'Foro su foro vuole due fori (facce cilindriche).'),
        'parallelo': ({'piana', 'cilindrica'}, {'piana', 'cilindrica'}, 'Parallele vuole facce piane o fori/tubi.'),
        'perpendicolare': ({'piana', 'cilindrica'}, {'piana', 'cilindrica'},
                           'Perpendicolari vuole facce piane o fori/tubi.'),
        'angolo': ({'piana'}, {'piana'}, 'Angolo vuole due facce piane.'),
        'tangente': ({'piana', 'cilindrica'}, {'piana', 'cilindrica'},
                     'Tangente vuole un tubo (o un foro) e una faccia piana, o due tubi.'),
        'centra': ({'piana'}, {'piana'}, 'In mezzo vuole facce piane: due del pezzo fermo, due di quello da centrare.'),
        'blocca': (None, None, ''),
        'spigolo': ({'spigolo'}, {'spigolo'}, 'Spigolo su spigolo vuole due spigoli dritti.'),
        'spigolo_faccia': ({'piana'}, {'spigolo'}, 'Spigolo su faccia: prima la faccia piana del pezzo fermo, poi lo '
                           'spigolo dritto dell’altro.'),
        'cono': ({'conica'}, {'conica'}, 'Cono su cono vuole due facce coniche: la svasatura del foro e la testa della vite.'),
        'testa': ({'piana'}, {'piana'}, 'Testa a testa vuole le due facce piane dei tagli di testa (a 45°), una per pezzo.'),
    }

    def _asm_edge(self, iid, punto):
        """Lo spigolo dritto della copia iid più vicino al punto cliccato (nel mondo)."""
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        from OCP.gp import gp_Pnt

        from cad_engine.topology.naming import _edges_of
        i = self.asm.instance(iid)
        part = self.asm_parts.get(i['file'])
        if part is None:
            raise A.AssemblyError(f'Il pezzo di {iid} non si legge.')
        Rm, T = np.array(i['R'], dtype=float), np.array(i['T'], dtype=float)
        q = Rm.T @ (np.array(punto, dtype=float) - T)
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(c) for c in q])).Vertex()
        migliore = None
        for e in _edges_of(part.shape):
            dd = BRepExtrema_DistShapeShape(v, e)
            if dd.IsDone() and (migliore is None or dd.Value() < migliore[0]):
                migliore = (dd.Value(), e)
        if migliore is None or migliore[0] > 2.0:
            raise A.AssemblyError('Clicca proprio sullo spigolo.')
        return {'inst': iid, **A.edge_info(part, migliore[1])}

    def _movimenti(self, iid: str) -> list:
        """Distanze e angoli che muovono questo pezzo: col cursore nel suo pannello (un cassetto si apre e si chiude
        cliccando il cassetto, senza cercare l'accoppiamento nell'albero). In avanti/indietro prima di su/giù."""
        out = []
        for m in self.asm.mates:
            if m.get('off') or m['type'] not in ('distanza', 'angolo') or m['b']['inst'] != iid:
                continue
            try:
                ia = self.asm.instance(m['a']['inst'])
                n = np.array(ia['R']) @ A._info(m['a'], self.asm_parts, self.asm)['n']
            except (A.AssemblyError, KeyError):
                continue
            if m['type'] == 'angolo':
                nome, val, campo = 'Gira', float(m.get('angle') or 0), 'angle'
            elif m.get('lato'):                      # da «Appoggia»: a quanto dal bordo
                nome = f'Da {m["lato"]} (dal bordo)'
                val, campo = float(m.get('offset') or 0) * (m.get('segno') or 1), 'offset'
            else:
                nome = 'Su / giù' if abs(n[2]) > 0.9 else 'Apri / chiudi'
                val, campo = float(m.get('offset') or 0), 'offset'
            out.append({'id': m['id'], 'nome': nome, 'campo': campo, 'valore': val})
        out.sort(key=lambda x: x['nome'] != 'Apri / chiudi')
        return out

    def _misura_mate(self, m: dict) -> float:
        """Il valore che l'accoppiamento ha adesso, per partire da lì senza spostare niente: la distanza (mm) o
        l'angolo (gradi). Tangente e in mezzo partono da 0 (appoggiato, centrato)."""
        F = {}
        for k in ('a', 'b', 'a2', 'b2'):
            if m.get(k):
                i = self.asm.instance(m[k]['inst'])
                F[k] = A._nel_mondo(A._info(m[k], self.asm_parts, self.asm), np.array(i['R']), np.array(i['T']))
        a, b = F['a'], F['b']
        if m['type'] == 'distanza':
            d = float(np.dot(a['n'], b['p'] - a['p']))
            if np.dot(a['n'], b['n']) > 0:              # le facce guardano dalla stessa parte: allineate
                m['flip'] = True
            return d
        if m['type'] == 'angolo':
            c = -float(np.dot(a['n'], b['n']))
            return math.degrees(math.acos(max(-1.0, min(1.0, c))))
        return 0.0

    def _faccia_gemella(self, rm: dict, km, rfermo: dict):
        """Faccia su faccia (03/11): se la faccia cliccata del pezzo da muovere guarda dalla stessa parte di quella
        del pezzo fermo (si è cliccata quella che si vede) ed è un lato della lamiera (dietro, a meno di 30 mm, c'è
        l'altro lato), l'indice della faccia con cui appoggia senza capovolgersi, come in Appoggia. None se le facce
        già si guardano o se è la punta di un'ala (si appoggia quella, come prima)."""
        if km is None or rm.get('kind') != 'piana' or rfermo.get('kind') != 'piana':
            return None
        im, ifm = self.asm.instance(rm['inst']), self.asm.instance(rfermo['inst'])
        nM, nF = np.array(im['R']) @ np.array(rm['n']), np.array(ifm['R']) @ np.array(rfermo['n'])
        if float(np.dot(nM, nF)) <= 0.01:
            return None
        from cad_engine.assembly_appoggia import _pezzo
        pb = _pezzo(self.asm_parts[im['file']])
        n = np.array(rm['n'], dtype=float)
        pts = pb.per_faccia.get(int(km))
        if pts is None or not len(pts):
            return None
        liv = float((pts @ n).mean())
        # l'ingombro della faccia cliccata, sul suo piano
        u = A._perp(np.eye(3)[int(np.argmin(np.abs(n)))], n)
        u /= np.linalg.norm(u)
        v = np.cross(n, u)
        qu, qv = pts @ u, pts @ v
        migliore = None
        for k, i in pb.piane():
            if k == int(km) or float(np.dot(i['n'], n)) > -0.9999:
                continue
            q = pb.per_faccia.get(k)
            if q is None or not len(q):
                continue
            d = liv - float((q @ n).mean())
            c = q.mean(axis=0)
            if not 0 < d <= 30 or not (qu.min() - 1e-6 <= c @ u <= qu.max() + 1e-6 and qv.min() - 1e-6 <= c @ v <= qv.max() + 1e-6):
                continue
            if migliore is None or d < migliore[0]:
                migliore = (d, k)
        if migliore is None:
            return None
        # come Appoggia: la faccia più in fondo del pezzo dalla parte opposta (sotto una staffa la sua base; con la
        # faccia di sotto cliccata contro un'altra che guarda giù, la punta dell'ala: resta fuori dall'altro)
        k = pb.faccia_estrema(n, -1, pts.mean(axis=0))
        return k if k is not None else migliore[1]

    def _misura_centra(self, m: dict) -> float:
        """In mezzo: di quanto il centro delle due facce di b è spostato da quello delle due di a, adesso."""
        F = {}
        for k in ('a', 'b', 'a2', 'b2'):
            i = self.asm.instance(m[k]['inst'])
            F[k] = A._nel_mondo(A._info(m[k], self.asm_parts, self.asm), np.array(i['R']), np.array(i['T']))
        nA = F['a']['n']
        return float((np.dot(nA, F['b']['p']) + np.dot(nA, F['b2']['p'])) / 2
                     - (np.dot(nA, F['a']['p']) + np.dot(nA, F['a2']['p'])) / 2)

    @_in_assieme
    def asm_add_mate(self, kind: str, a: dict, b: dict, offset=0, flip=False, a2=None, b2=None, da_clic=False) -> dict:
        """a: la faccia del pezzo che sta fermo, b: quella del pezzo che si muove. {'inst': id, 'face': indice}.
        In mezzo vuole anche a2 (la faccia opposta del pezzo fermo) e b2 (l'opposta di quello da centrare).
        offset: la distanza (mm) o l'angolo (gradi); None o vuoto = quello che c'è adesso (non si sposta niente).
        da_clic: cliccato dall'utente (le regole di Appoggia per Faccia su faccia: non capovolge)."""
        from app.service import _numero
        if kind not in A.MATE_TYPES:
            return {'ok': False, 'message': f'Accoppiamento "{kind}" sconosciuto.'}
        if kind in AM.GIUNTI:                       # 05/11: cerniera, guida, perno
            return self._aggiungi_giunto(kind, a, b)

        def fn():
            if a['inst'] == b['inst']:
                raise A.AssemblyError('Le due facce sono dello stesso pezzo: scegline una su un altro pezzo.')
            if self._stesso_gruppo(a['inst'], b['inst']):
                raise A.AssemblyError('I due pezzi sono bloccati insieme: tra loro non si muove niente. Scegli un pezzo '
                                      'fuori dal gruppo (o sciogli il gruppo).')
            serve_a, serve_b, msg = self._SERVE[kind]
            refs = {'a': self._foro_da_clic(a), 'b': self._foro_da_clic(b)} if kind == 'asse' else {'a': a, 'b': b}
            if kind == 'centra':
                if not a2 or not b2:
                    raise A.AssemblyError(msg)
                if a2['inst'] != a['inst'] or b2['inst'] != b['inst']:
                    raise A.AssemblyError('In mezzo: le prime due facce sono di un pezzo, le altre due dell’altro.')
                refs.update(a2=a2, b2=b2)
            if kind == 'blocca':
                rf = {'a': {'inst': a['inst']}, 'b': {'inst': b['inst']}}
            else:
                rf = {k: (self._asm_edge(v['inst'], v['edge_pt']) if v.get('edge_pt') is not None
                          else self._asm_face(v['inst'], v.get('face'))) for k, v in refs.items()}
                for k, r in rf.items():
                    if r['kind'] not in (serve_a if k.startswith('a') else serve_b):
                        raise A.AssemblyError(msg)
                if kind == 'tangente' and rf['a']['kind'] == 'piana' and rf['b']['kind'] == 'piana':
                    raise A.AssemblyError(msg)
                if kind == 'cono' and abs(rf['a']['r'] - rf['b']['r']) > 0.5:
                    raise A.AssemblyError(f'I due coni hanno angoli diversi ({2 * rf["a"]["r"]:.0f}° e {2 * rf["b"]["r"]:.0f}°): '
                                          'la vite non si appoggerebbe. Rifai la svasatura con l’angolo della vite (90°).')
                if kind == 'centra':
                    for x, y, chi in (('a', 'a2', 'del pezzo fermo'), ('b', 'b2', 'del pezzo da centrare')):
                        if abs(abs(float(np.dot(rf[x]['n'], rf[y]['n']))) - 1) > 1e-6 or rf[x]['p'] == rf[y]['p']:
                            raise A.AssemblyError(f'In mezzo: le due facce {chi} devono essere parallele e diverse '
                                                  '(i due lati di un U, le due facce di una piastra).')
            terra = next((i['id'] for i in self.asm.instances if i.get('fixed')), self.asm.instances[0]['id'])
            if kind == 'faccia' and not flip and da_clic:
                # (03/11) le regole di Appoggia: cliccata la faccia che si vede (sopra), il pezzo non si capovolge,
                # appoggia con la faccia dall'altra parte della lamiera
                km = 'a' if rf['a']['inst'] != terra and rf['b']['inst'] == terra else 'b'
                kf = 'b' if km == 'a' else 'a'
                gem = self._faccia_gemella(rf[km], refs[km].get('face'), rf[kf])
                if gem is not None:
                    rf[km] = self._asm_face(rf[km]['inst'], gem)
            if rf['a']['inst'] != terra and rf['b']['inst'] == terra:      # il fermo va in a
                rf = {'a': rf['b'], 'b': rf['a'], **({'a2': rf['b2'], 'b2': rf['a2']} if 'a2' in rf else {})}
            mid = self.asm.new_id('M', {m['id'] for m in self.asm.mates})
            m = {'id': mid, 'type': kind, **rf, 'offset': 0.0, 'flip': bool(flip)}
            vuoto = offset is None or str(offset).strip() == ''
            if kind == 'blocca':
                ia, ib = self.asm.instance(rf['a']['inst']), self.asm.instance(rf['b']['inst'])
                RA, TA = np.array(ia['R'], dtype=float), np.array(ia['T'], dtype=float)
                m['rel_R'] = (RA.T @ np.array(ib['R'], dtype=float)).tolist()
                m['rel_T'] = (RA.T @ (np.array(ib['T'], dtype=float) - TA)).tolist()
            elif kind == 'angolo':
                m['angle'] = round(self._misura_mate(m), 3) if vuoto else _numero(offset, 'l’angolo')
                if not 0 <= m['angle'] <= 180:
                    raise A.AssemblyError('L’angolo va da 0° a 180°.')
            elif kind == 'testa':
                m['offset'] = self._gioco_teste(rf['a']['inst'], rf['b']['inst']) if vuoto else _numero(offset, 'il gioco')
                if m['offset'] < 0:
                    raise A.AssemblyError('Il gioco non può essere negativo.')
            elif kind in ('faccia', 'distanza', 'tangente', 'centra', 'spigolo_faccia'):
                m['offset'] = round(self._misura_mate(m), 3) if vuoto else _numero(offset, 'la distanza')
            self.asm.mates.append(m)
            return {'select': 'mate=' + mid}
        return self._asm_change(A.MATE_TYPES[kind].capitalize(), fn)

    # ------------------------------------------------------------------ Appoggia (03/11)
    def _terra(self) -> str:
        return next((i['id'] for i in self.asm.instances if i.get('fixed')), self.asm.instances[0]['id'])

    def _appoggia_conti(self, mobile: dict, fermo: dict, opz: dict | None):
        from cad_engine.assembly_appoggia import appoggia_senza_entrare
        if not mobile or not fermo or mobile.get('inst') == fermo.get('inst'):
            raise A.AssemblyError('Appoggia: clic su una faccia del pezzo da mettere, poi su una faccia di un altro pezzo.')
        if self._stesso_gruppo(mobile['inst'], fermo['inst']):
            raise A.AssemblyError('I due pezzi sono bloccati insieme: scegli un pezzo fuori dal gruppo.')
        terra = set(A.compagni(self.asm, self._terra()))
        if mobile['inst'] in terra and fermo['inst'] not in terra:
            mobile, fermo = fermo, mobile                # il pezzo fermo resta fermo: si muove l'altro
        ia, ib = self.asm.instance(fermo['inst']), self.asm.instance(mobile['inst'])
        pa, pb = self.asm_parts.get(ia['file']), self.asm_parts.get(ib['file'])
        if pa is None or pb is None:
            raise A.AssemblyError('Uno dei due pezzi non si legge.')
        if mobile.get('face') is None or fermo.get('face') is None:
            raise A.AssemblyError('Clicca una faccia di ciascun pezzo.')
        r = appoggia_senza_entrare(pa, ia['R'], ia['T'], int(fermo['face']), pb, ib['R'], ib['T'], int(mobile['face']), opz)
        return ia, ib, int(fermo['face']), r

    @staticmethod
    def _appoggia_info(ia, ib, r) -> dict:
        """Per il pannello: le due direzioni con i nomi dei lati, le distanze dai bordi e se resteranno legate."""
        out = {}
        for k, d in r['dirs'].items():
            fermo, mobile = d['fermo'], d['mobile']
            if d['modo'] == 'centro':
                tiene = None not in fermo and None not in mobile
            elif d['modo'] == 'basso':
                tiene = fermo[0] is not None and mobile[0] is not None
            else:
                tiene = fermo[1] is not None and mobile[1] is not None
            out[k] = {'modo': d['modo'], 'mm': d['mm'], 'basso': d['basso'], 'alto': d['alto'],
                      'da_basso': round(d['da_basso'], 2), 'da_alto': round(d['da_alto'], 2),
                      'lungo_a': round(d['lungo_a'], 2), 'lungo_b': round(d['lungo_b'], 2), 'tiene': tiene}
        return {'fermo': ia['id'], 'mobile': ib['id'], 'nome_fermo': ia['name'], 'nome_mobile': ib['name'], 'dirs': out,
                'dentro': round(float(r.get('dentro') or 0), 1), 'alzato': round(float(r.get('alzato') or 0), 2),
                'proposte': r.get('proposte') or [], 'scelto': r.get('scelto'), 'cambio': r.get('cambio')}

    @_in_assieme
    def asm_appoggia(self, mobile: dict, fermo: dict, opz: dict | None = None, prova: bool = False) -> dict:
        """Appoggia (03/11): il pezzo della faccia «mobile» si appoggia sulla faccia «fermo» dell'altro, senza
        capovolgersi né entrarci, al centro (o su un bordo, o a una misura dai bordi: opz). Con prova solo dove
        andrebbe (per l'anteprima); se no gli accoppiamenti veri: faccia su faccia + in mezzo / distanza."""
        if prova:
            try:
                ia, ib, ka, r = self._appoggia_conti(mobile, fermo, opz)
            except SteelCADError as ex:
                return {'ok': False, 'message': ex.message}
            return {'ok': True, 'pose': self._pose_insieme(ib['id'], r['R'], r['T']), **self._appoggia_info(ia, ib, r)}
        esito = {}

        def fn():
            from cad_engine.assembly_appoggia import DENTRO
            ia, ib, ka, r = self._appoggia_conti(mobile, fermo, opz)
            if r['dentro'] > DENTRO:
                raise A.AssemblyError(f'Così «{ib["name"]}» entra in «{ia["name"]}» e non trovo dove posarlo: scegli '
                                      'un’altra faccia o spostalo dal bordo.')
            esito.update(self._appoggia_info(ia, ib, r))
            self._sposta_compagni(ib['id'], *self._movimento(ib['id'], r['R'], r['T']))   # i bloccati con lui
            ib['R'], ib['T'] = r['R'].tolist(), r['T'].tolist()
            self.asm.mates = self._senza_accoppiamenti_tra(ia['id'], ib['id'])   # anche dei pezzi bloccati con loro
            usati = {m['id'] for m in self.asm.mates}

            def nuovo(tipo, lato=None, **refs):
                mid = self.asm.new_id('M', usati)
                usati.add(mid)
                m = {'id': mid, 'type': tipo, **refs, 'offset': 0.0, 'flip': False, 'da': 'appoggia'}
                if lato:
                    m['lato'] = lato
                if tipo == 'distanza':
                    m['offset'] = round(self._misura_mate(m), 4)
                    if lato:
                        # «a 20 dal bordo» si legge e si scrive 20, non −20: verso dentro la faccia è positivo (anche
                        # a filo del bordo, dove la distanza è zero e il segno non si vede)
                        Ra_ = np.array(ia['R'], dtype=float)
                        nA_ = Ra_ @ np.array(m['a']['n'], dtype=float)
                        pA_ = Ra_ @ np.array(m['a']['p'], dtype=float) + np.array(ia['T'], dtype=float)
                        cK = Ra_ @ np.array(fa(ka)['p'], dtype=float) + np.array(ia['T'], dtype=float)
                        if float(np.dot(nA_, cK - pA_)) < 0:
                            m['segno'] = -1
                elif tipo == 'centra':
                    # le facce di riferimento possono non essere proprio sui bordi (un pannello piegato): quanto il
                    # centro è spostato adesso resta (per una coppia messa simmetrica è zero)
                    m['offset'] = round(self._misura_centra(m), 4)
                self.asm.mates.append(m)
            fa = lambda k: self._asm_face(ia['id'], k)          # noqa: E731
            fb = lambda k: self._asm_face(ib['id'], k)          # noqa: E731
            if r['alzato'] > 0:                         # non ci sta: posato su quello che tocca
                if r['contatto']:
                    nuovo('faccia', a=fa(r['contatto'][0]), b=fb(r['contatto'][1]))
                else:
                    nuovo('distanza', a=fa(ka), b=fb(r['kb2']))
            else:
                nuovo('faccia', a=fa(ka), b=fb(r['kb2']))
            for d in r['dirs'].values():
                (fa0, fa1), (fb0, fb1) = d['fermo'], d['mobile']
                ca, cb = d.get('coppia_fermo'), d.get('coppia_mobile')
                if d['modo'] == 'centro' and ca and cb:
                    nuovo('centra', f"{d['basso']}/{d['alto']}", a=fa(ca[0]), a2=fa(ca[1]), b=fb(cb[0]), b2=fb(cb[1]))
                elif d['modo'] == 'basso' and None not in (fa0, fb0):
                    nuovo('distanza', d['basso'], a=fa(fa0), b=fb(fb0))
                elif d['modo'] == 'alto' and None not in (fa1, fb1):
                    nuovo('distanza', d['alto'], a=fa(fa1), b=fb(fb1))
            return {'select': ib['id']}
        r = self._asm_change('Appoggia', fn)
        if r.get('ok'):
            dd = esito['dirs']
            dove = ('al centro' if all(d['modo'] == 'centro' for d in dd.values()) else
                    ', '.join(f'a {fmt_mm(round(d["da_basso"] if d["modo"] == "basso" else d["da_alto"], 1))} da {d["basso"] if d["modo"] == "basso" else d["alto"]}'
                              if d['modo'] != 'centro' else f'al centro {d["basso"]}/{d["alto"]}' for d in dd.values()))
            liberi = [f'{d["basso"]}/{d["alto"]}' for d in dd.values() if not d['tiene']]
            r['message'] = (f'Fatto: «{esito["nome_mobile"]}» sta su «{esito["nome_fermo"]}», {dove}.'
                            + (f' Sulla faccia non ci stava: posato su quello che tocca prima, {fmt_mm(round(esito["alzato"], 1))} mm più su.'
                               if esito['alzato'] > 0 else '')
                            + (f' {", ".join(liberi).capitalize()}: non c’è un lato piano per tenerlo, resta dove l’ho messo.'
                               if liberi else ' Se cambi un pezzo resta al suo posto.'))
            r['appoggia'] = esito
        return r

    # ------------------------------------------------------------------ Metti nel vano (04/11)
    def _vano_conti(self, mobile: dict, fermo: dict, opz: dict | None):
        from cad_engine.assembly_vano import metti_senza_entrare
        if not mobile or not fermo or mobile.get('inst') == fermo.get('inst'):
            raise A.AssemblyError('Metti nel vano: clic sul pannello da mettere, poi sul telaio.')
        if self._stesso_gruppo(mobile['inst'], fermo['inst']):
            raise A.AssemblyError('I due pezzi sono bloccati insieme: scegli un pezzo fuori dal gruppo.')
        terra = set(A.compagni(self.asm, self._terra()))
        if mobile['inst'] in terra and fermo['inst'] not in terra:
            mobile, fermo = fermo, mobile                # il pezzo fermo resta fermo: si muove l'altro
        ia, ib = self.asm.instance(fermo['inst']), self.asm.instance(mobile['inst'])
        pa, pb = self.asm_parts.get(ia['file']), self.asm_parts.get(ib['file'])
        if pa is None or pb is None:
            raise A.AssemblyError('Uno dei due pezzi non si legge.')
        # 20/11 (il telaio ALLSER: quattro profili a Z tagliati a 45° e accoppiati di testa): se il pezzo cliccato da
        # solo non è un telaio con un vano, il telaio sono lui e i pezzi bloccati insieme o accoppiati con lui
        pezzi = None
        try:
            from cad_engine.assembly_vano import telaio
            solo = bool(telaio(pa, ia['R']).vani)
        except A.AssemblyError:
            solo = False
        if not solo:
            unito = self._telaio_unito(ia['id'], ib['id'])
            if unito is not None:
                pa, pezzi = unito
        try:
            r = metti_senza_entrare(pa, ia['R'], ia['T'], pb, ib['R'], opz, fermo.get('point'))
        except A.AssemblyError as ex:
            if pezzi is None:
                raise
            nomi = ', '.join(f'«{self.asm.instance(x)["name"]}»' for x in dict.fromkeys(i for i, _ in pezzi))
            raise A.AssemblyError(f'Ho guardato insieme i pezzi del telaio ({nomi}): {ex.message}') from None
        r['pezzi'] = pezzi                     # faccia del telaio unito → (istanza, faccia sua); None = un pezzo solo
        return ia, ib, r

    def _telaio_unito(self, fermo: str, mobile: str):
        """Il telaio fatto da più pezzi (20/11): quelli bloccati insieme al pezzo cliccato, se no quelli legati a lui
        dagli accoppiamenti (il pannello e i suoi compagni esclusi), messi in un pezzo solo nelle coordinate del
        cliccato. Ritorna (Part, [(istanza, faccia sua)] per ogni faccia del pezzo unito) o None se è da solo."""
        from cad_engine.topology.naming import _faces_of
        via = set(A.compagni(self.asm, mobile))
        membri = [x for x in A.compagni(self.asm, fermo) if x not in via]
        if len(membri) < 2:
            membri, coda = [fermo], [fermo]
            while coda:
                x = coda.pop()
                for m in self.asm.mates:
                    ab = {m['a']['inst'], m['b']['inst']}
                    if x not in ab:
                        continue
                    for y in ab:
                        for z in A.compagni(self.asm, y):
                            if z not in via and z not in membri:
                                membri.append(z)
                                coda.append(z)
        if len(membri) < 2:
            return None
        ia = self.asm.instance(fermo)
        Ra, Ta = np.array(ia['R'], dtype=float), np.array(ia['T'], dtype=float)
        ordine = [i['id'] for i in self.asm.instances if i['id'] in membri]
        chiave = tuple((x, id(self.asm_parts.get(self.asm.instance(x)['file'])),
                        tuple(np.round(np.array(self.asm.instance(x)['R'], dtype=float), 9).ravel()),
                        tuple(np.round(np.array(self.asm.instance(x)['T'], dtype=float), 6))) for x in [fermo] + ordine)
        cache = self.__dict__.setdefault('_telai_uniti', {})
        if chiave in cache:
            return cache[chiave]
        solidi, pezzi, gruppi = [], [], []
        for x in ordine:
            i = self.asm.instance(x)
            part = self.asm_parts.get(i['file'])
            if part is None:
                return None
            R = Ra.T @ np.array(i['R'], dtype=float)
            T = Ra.T @ (np.array(i['T'], dtype=float) - Ta)
            solidi.append(A.placed_shape(part, R.tolist(), T.tolist()).wrapped)
            n = len(_faces_of(part.shape))
            gruppi.append((len(pezzi), n, part))
            pezzi += [(x, k) for k in range(n)]
        forma = A._compound(solidi)
        if len(_faces_of(forma)) != len(pezzi):
            return None
        unito = A.Part(Path('telaio unito'), 0.0, None, None, forma, {})
        if len(cache) > 8:
            cache.clear()
        cache[chiave] = (unito, pezzi)
        return cache[chiave]

    @staticmethod
    def _vano_info(ia, ib, r) -> dict:
        g, lati = r['giochi'], r['lati']
        return {'fermo': ia['id'], 'mobile': ib['id'], 'nome_fermo': ia['name'], 'nome_mobile': ib['name'],
                # un lato senza parete (la scanalatura aperta da una parte): misura None, «aperto»
                'vani': [{k: x[k] for k in ('i', 'nome', 'ci_sta', 'rett')}
                         | {k: round(x[k], 2) if math.isfinite(x[k]) else None for k in ('W', 'H')} for x in r['vani']],
                'vano': r['vano'], 'rett': r['rett'], 'prof': r['prof'], 'versi': r['versi'],
                'pannello': [round(r['pannello'][0], 2), round(r['pannello'][1], 2)],
                'giochi': [{'lato': lati[k][i], 'mm': None if g[k][i] is None else round(g[k][i], 2)}
                           for k in ('u', 'v') for i in (0, 1)],
                'sede': None if not r.get('sede') else {k: r['sede'][k] for k in ('alta', 'giu', 'quante', 'i')},
                'davanti': lati['f'][0], 'dietro': lati['f'][1], 'dentro': round(float(r.get('dentro') or 0), 1),
                'tocca': round(float(r.get('tocca') or 0), 2), 'tiene': r['tiene']}

    @_in_assieme
    def asm_vano(self, mobile: dict, fermo: dict, opz: dict | None = None, prova: bool = False) -> dict:
        """Metti nel vano (04/11): il pannello (mobile) entra nel vano del telaio (fermo), girato nel verso in cui ci
        sta, centrato con lo stesso gioco tutto intorno, a filo davanti / in mezzo / a filo dietro (opz). Con prova
        solo dove andrebbe (l'anteprima); se no gli accoppiamenti veri: in mezzo sui due lati del vano, e in
        profondità distanza dal davanti (o dal dietro) o in mezzo."""
        from cad_engine.assembly_appoggia import DENTRO
        if prova:
            try:
                ia, ib, r = self._vano_conti(mobile, fermo, opz)
            except SteelCADError as ex:
                return {'ok': False, 'message': ex.message}
            return {'ok': True, 'pose': self._pose_insieme(ib['id'], r['R'], r['T']), **self._vano_info(ia, ib, r)}
        esito = {}

        def fn():
            ia, ib, r = self._vano_conti(mobile, fermo, opz)
            # in una scanalatura lo spigolo che entra di qualche decimo nei raggi delle pieghe si mette lo stesso
            # (lo si dice con la misura); un pannello che sbatte davvero contro il telaio no
            if r['dentro'] > DENTRO and not (r.get('sede') and 0 < r.get('tocca', 0) <= 1.0):
                raise A.AssemblyError(f'Così «{ib["name"]}» tocca dentro «{ia["name"]}» (qualcosa nel vano lo ferma): '
                                      'prova «Capovolgi» o l’altra profondità.')
            esito.update(self._vano_info(ia, ib, r))
            self._sposta_compagni(ib['id'], *self._movimento(ib['id'], r['R'], r['T']))   # i bloccati con lui
            ib['R'], ib['T'] = r['R'].tolist(), r['T'].tolist()
            self.asm.mates = self._senza_accoppiamenti_tra(ia['id'], ib['id'])   # anche dei pezzi bloccati con loro
            usati = {m['id'] for m in self.asm.mates}
            pezzi = r.get('pezzi')
            if pezzi:                                   # il telaio fatto da più pezzi: ogni faccia sul suo pezzo
                for x in dict.fromkeys(i for i, _ in pezzi):
                    if x != ia['id']:
                        self.asm.mates = self._senza_accoppiamenti_tra(x, ib['id'])
                fa = lambda k: self._asm_face(*pezzi[k])        # noqa: E731
            else:
                fa = lambda k: self._asm_face(ia['id'], k)      # noqa: E731
            fb = lambda k: self._asm_face(ib['id'], k)          # noqa: E731

            def nuovo(tipo, lato=None, **refs):
                mid = self.asm.new_id('M', usati)
                usati.add(mid)
                m = {'id': mid, 'type': tipo, **refs, 'offset': 0.0, 'flip': False, 'da': 'vano'}
                if tipo == 'distanza':
                    m['offset'] = round(self._misura_mate(m), 4)
                    m['lato'] = lato
                    if m.get('flip'):                # a filo della faccia del telaio che guarda fuori: dentro è positivo
                        m['segno'] = -1
                else:
                    m['offset'] = round(self._misura_centra(m), 4)
                self.asm.mates.append(m)
            for v in r['vincoli']:
                if v[0] == 'centra':
                    nuovo('centra', a=fa(v[1]), a2=fa(v[2]), b=fb(v[3]), b2=fb(v[4]))
                else:
                    nuovo('distanza', v[1], a=fa(v[2]), b=fb(v[3]))
            return {'select': ib['id']}
        r = self._asm_change('Metti nel vano', fn)
        if r.get('ok'):
            g = [x for x in esito['giochi'] if x['mm'] is not None]
            gioco = (f'{fmt_mm(g[0]["mm"])} mm per lato' if len({x['mm'] for x in g}) == 1
                     else ', '.join(f'{x["lato"]} {fmt_mm(x["mm"])}' for x in g) + ' mm')
            sede = esito.get('sede')
            prof = (f'nella scanalatura da {fmt_mm(round(sede["alta"], 1))} mm' if sede else
                    {'davanti': f'a filo {esito["davanti"]}', 'dietro': f'a filo {esito["dietro"]}', 'mezzo': 'in mezzo'}[esito['prof']])
            r['message'] = (f'Fatto: «{esito["nome_mobile"]}» è nel vano di «{esito["nome_fermo"]}», gioco {gioco}, {prof}.'
                            + (f' Attenzione: lo spigolo entra di {fmt_mm(esito["tocca"])} mm nei raggi delle pieghe della '
                               'scanalatura: per entrare pulito serve più gioco (almeno il raggio) o uno spessore più sottile.'
                               if esito.get('tocca') and esito['dentro'] > DENTRO else '')
                            + (' Se cambi il telaio resta centrato.' if esito['tiene']
                               else ' Un lato del vano non è piano: lì resta dove l’ho messo.'))
            r['vano'] = esito
        return r

    def _gioco_teste(self, ia: str, ib: str) -> float:
        """Testa a testa senza gioco scritto: quello dei tagli di testa dei due pezzi (metà ciascuno)."""
        tot = 0.0
        for iid in (ia, ib):
            part = self.asm_parts.get(self.asm.instance(iid)['file'])
            tagli = [f for f in getattr(part.doc, 'features', []) if isinstance(f, dict) and f.get('type') == 'sheet_miter'
                     and not f.get('disattiva')] if part is not None else []
            if tagli:
                try:
                    tot += float(tagli[-1].get('gap') or 0) / 2
                except (TypeError, ValueError):
                    pass
        return round(tot, 6)

    @_in_assieme
    def asm_edit_mate(self, mid: str, fields: dict) -> dict:
        from app.service import _numero

        def fn():
            m = next((x for x in self.asm.mates if x['id'] == mid), None)
            if m is None:
                raise A.AssemblyError(f'Non c’è l’accoppiamento {mid}.')
            if 'offset' in fields and str(fields['offset']).strip() != '':
                m['offset'] = _numero(fields['offset'], 'la distanza') * (m.get('segno') or 1)
            if 'angle' in fields and str(fields['angle']).strip() != '':
                ang = _numero(fields['angle'], 'l’angolo')
                if not 0 <= ang <= 180:
                    raise A.AssemblyError('L’angolo va da 0° a 180°.')
                m['angle'] = ang
            if 'flip' in fields:
                m['flip'] = bool(fields['flip'])
            if 'off' in fields:
                m['off'] = bool(fields['off'])
            if AM.e_giunto(m):                      # 05/11: finecorsa e verso dei giunti
                self._limiti_da_campi(m, fields)
        return self._asm_change(f'{mid}: modifica', fn)

    @_in_assieme
    def asm_trascina_mate(self, mid: str, campo: str, valore, fine: bool = False) -> dict:
        """Il cursore di un accoppiamento (distanza, angolo) mentre lo si trascina: i pezzi si muovono subito e si
        rimandano solo le loro posizioni. A cursore lasciato (fine) la modifica si registra una volta, con l'annulla
        che torna a prima del trascinamento."""
        from app.service import _numero
        if campo not in ('offset', 'angle'):
            return {'ok': False, 'message': 'Si trascinano solo distanza e angolo.'}
        m = next((x for x in self.asm.mates if x['id'] == mid), None)
        if m is None:
            return {'ok': False, 'message': f'Non c’è l’accoppiamento {mid}.'}
        tenuti = self.__dict__.setdefault('_trascinati', {})
        if fine:
            if mid in tenuti:
                m[campo] = tenuti.pop(mid)                # si riparte da prima: l'annulla torna lì
            return self.asm_edit_mate(mid, {campo: valore})
        try:
            v = _numero(valore, 'il valore')
        except SteelCADError as ex:
            return {'ok': False, 'message': ex.message}
        tenuti.setdefault(mid, m.get(campo) or 0)
        m[campo] = v * ((m.get('segno') or 1) if campo == 'offset' else 1)
        A.solve(self.asm, self.asm_parts)
        pose = {}
        for i in self.asm.instances:
            R, T = i['R'], i['T']
            pose[i['id']] = [R[0][0], R[0][1], R[0][2], T[0], R[1][0], R[1][1], R[1][2], T[1], R[2][0], R[2][1], R[2][2], T[2], 0, 0, 0, 1]
        return {'ok': True, 'pose': pose}

    @_in_assieme
    def asm_delete_mate(self, mid: str) -> dict:
        def fn():
            self.asm.mates = [m for m in self.asm.mates if m['id'] != mid]
        return self._asm_change(f'Togli {mid}', fn)

    @_in_assieme
    def asm_gioco(self, a: dict, b: dict) -> dict:
        """Il gioco tra due pezzi (05/11, da SolidCraft inspect.clearance): clic su una faccia di un pezzo e su una
        dell'altro → la distanza tra le due facce e quella più corta tra i due pezzi interi, coi punti per la linea
        nel 3D. Se si toccano o uno entra nell'altro lo dice (il pezzo in comune come nelle interferenze)."""
        from cad_engine.mesh import tessellate
        try:
            g = A.gioco(self.asm, self.asm_parts, a, b)
        except SteelCADError as ex:
            return {'ok': False, 'message': ex.message, 'code': ex.code}
        nomi = {i['id']: i['name'] for i in self.asm.instances}
        na, nb = nomi.get(a['inst'], a['inst']), nomi.get(b['inst'], b['inst'])
        mm = lambda v: fmt_mm(round(v, 2))  # noqa: E731
        pz = g['pezzi']
        forma = pz.pop('forma', None)
        if pz['stato'] == 'dentro':
            frase = f'«{na}» e «{nb}» entrano uno nell’altro: {fmt_mm(round(pz["volume"], 1))} mm³ in comune, in rosso.'
            try:
                m = tessellate(forma.wrapped if hasattr(forma, 'wrapped') else forma)
                bb = forma.bounding_box()
                pz['mesh'] = {'positions': m['positions'], 'indices': m['indices']}
                pz['centro'] = [(bb.min.X + bb.max.X) / 2, (bb.min.Y + bb.max.Y) / 2, (bb.min.Z + bb.max.Z) / 2]
            except Exception:  # noqa: BLE001 - senza la forma resta la frase
                pass
        elif pz['stato'] == 'tocca':
            frase = f'«{na}» e «{nb}» si toccano (gioco zero).'
        else:
            frase = f'Tra «{na}» e «{nb}», nel punto più vicino: {mm(pz["mm"])} mm.'
        if 'facce' in g:
            fc = g['facce']
            frase = (f'Tra le due facce: {mm(fc["mm"])} mm.' if fc['mm'] > 1e-3 else 'Le due facce si toccano.') + ' ' + frase
        return _ok(gioco=g, nomi=[na, nb], message=frase)

    @_in_assieme
    def asm_interferences(self) -> dict:
        """Le interferenze, ognuna col pezzo in comune (03/11: si vede in rosso sul 3D, col nome dei due pezzi)."""
        from cad_engine.mesh import tessellate
        trovate = A.interferences(self.asm, self.asm_parts, forme=True)
        nomi = {i['id']: i['name'] for i in self.asm.instances}
        righe = []
        for x in trovate:
            forma = x.pop('forma', None)
            r = {**x, 'label': f'{nomi.get(x["a"], x["a"])} e {nomi.get(x["b"], x["b"])}: {fmt_mm(round(x["volume"], 1))} mm³',
                 'nomi': [nomi.get(x['a'], x['a']), nomi.get(x['b'], x['b'])]}
            try:
                m = tessellate(forma.wrapped if hasattr(forma, 'wrapped') else forma)
                bb = forma.bounding_box()
                r['mesh'] = {'positions': m['positions'], 'indices': m['indices']}
                r['centro'] = [(bb.min.X + bb.max.X) / 2, (bb.min.Y + bb.max.Y) / 2, (bb.min.Z + bb.max.Z) / 2]
            except Exception:  # noqa: BLE001 - senza la forma resta il nome
                pass
            righe.append(r)
        return _ok(interferences=righe, message='Nessuna interferenza: i pezzi non si compenetrano.' if not righe else
                   f'{len(righe)} interferenz{"a" if len(righe) == 1 else "e"}.')

    # ------------------------------------------------------------------ incastri tra due pezzi
    def _asm_tip_contact(self, iid: str, face_index):
        """La faccia scelta è la punta di una flangia (o un fianco della base) che appoggia su una faccia piana di un
        altro pezzo? Ritorna (info punta nel mondo, altra istanza, nome dell'altra faccia, faccia nel mondo)."""
        import build123d as bd
        from cad_engine.topology.naming import _faces_of
        ra = self._asm_face(iid, face_index)
        nome = ra.get('name') or ''
        if ra['kind'] != 'piana' or not (nome.endswith('/punta') or '/lato/' in nome):
            return None
        ia = self.asm.instance(iid)
        Ra, Ta = np.array(ia['R']), np.array(ia['T'])
        pA, nA = Ra @ np.array(ra['p']) + Ta, Ra @ np.array(ra['n'])
        for ib in self.asm.instances:
            if ib['id'] == iid or ib['file'] not in self.asm_parts:
                continue
            part = self.asm_parts[ib['file']]
            Rb, Tb = np.array(ib['R']), np.array(ib['T'])
            locale = Rb.T @ (pA - Tb)                    # il centro della punta, nel pezzo B
            for f in _faces_of(part.shape):
                inf = A.face_info(part, f)
                if inf['kind'] != 'piana' or not inf['name']:
                    continue
                nB = Rb @ np.array(inf['n'])
                pB = Rb @ np.array(inf['p']) + Tb
                if np.dot(nA, nB) > -0.999999 or abs(np.dot(pA - pB, nB)) > 1e-3:
                    continue
                if bd.Face(f).distance_to(bd.Vector(*locale)) < 1e-3:
                    return ra, ib['id'], inf['name'], nome
        return None

    @_in_assieme
    def asm_tabs(self, iid: str, face_index, n, w, gioco, sporgenza=0) -> dict:
        """Incastri tra due pezzi: la punta (faccia scelta) del pezzo di iid appoggia su una faccia di un altro pezzo.
        Linguette nel file del primo pezzo, asole nel file del secondo: si modificano e si salvano i due file
        (resta la copia .bak). Tutte le copie di quei pezzi cambiano."""
        import build123d as bd
        from app.service import _number
        from cad_engine import project_io
        from cad_engine.sketch.face_plane import plane_of
        from app import sketch_ops
        try:
            n, w, c, sp = int(_number(n)), _number(w), _number(gioco), _number(sporgenza or 0)
            if n < 1 or w <= 0 or c < 0 or sp < 0:
                raise SteelCADError('Numero almeno 1, larghezza maggiore di zero, gioco e sporgenza non negativi.')
            cont = self._asm_tip_contact(iid, face_index)
            if cont is None:
                raise SteelCADError('Questa faccia non appoggia su un altro pezzo: scegli la punta di una flangia (o il fianco '
                                    'della base) che tocca una faccia di un altro pezzo.')
            ra, iidb, nome_b, nome_a = cont
            ia, ib = self.asm.instance(iid), self.asm.instance(iidb)
            if ia['file'] == ib['file']:
                raise SteelCADError('I due pezzi sono lo stesso file: gli incastri si fanno tra pezzi diversi.')
            pa, pb = self.asm_parts[ia['file']], self.asm_parts[ib['file']]
            sa = getattr(pa.result.body, 'sheet', None)
            sb = getattr(pb.result.body, 'sheet', None)
            if sa is None or sb is None:
                raise SteelCADError('Gli incastri si fanno tra due lamiere.')
            fid = nome_a.split('/')[0]
            if nome_a.endswith('/punta'):
                flid = nome_a.split('/')[1]
                g = next(x for x in sa.flanges if x.fid == flid)
                dvec, nrm = (v.normalized() for v in g.frame())
                xf = g.xf.normalized()
                nome_est = f'{fid}/{flid}/esterno'
            else:
                raise SteelCADError('Per ora gli incastri tra pezzi partono dalla punta di una flangia.')
            punta = max((bd.Face(f) for f in pa.result.body.names.get(nome_a, [])), key=lambda f: f.area)
            us = [(bd.Vector(v) - g.origin).dot(xf) for v in punta.vertices()]
            u0, u1 = min(us), max(us)
            # solo il tratto dove la punta appoggia davvero sull'altro pezzo
            Ra_, Ta_ = np.array(ia['R']), np.array(ia['T'])
            Rb_, Tb_ = np.array(ib['R']), np.array(ib['T'])
            fb = [bd.Face(f) for f in pb.result.body.names.get(nome_b, [])]
            c0 = punta.center()
            bu0 = (c0 - g.origin).dot(xf)
            sopra = []
            for k in range(201):
                u = u0 + (u1 - u0) * k / 200
                q = c0 + xf * (u - bu0)
                qb = Rb_.T @ (Ra_ @ np.array([q.X, q.Y, q.Z]) + Ta_ - Tb_)
                if any(f.distance_to(bd.Vector(*qb)) < 1e-3 for f in fb):
                    sopra.append(u)
            if not sopra:
                raise SteelCADError('La punta non appoggia sull’altro pezzo.')
            u0, u1 = min(sopra), max(sopra)
            if (u1 - u0) / (n + 1) < w + 2 * c + 2:
                raise SteelCADError(f'{n} linguette da {fmt_mm(w)} non stanno sul tratto dove la punta appoggia '
                                    f'({fmt_mm(round(u1 - u0, 1))} mm): mettine meno o più strette.')
            centro = punta.center()
            bu = (centro - g.origin).dot(xf)
            centri = [centro + xf * (u0 + (u1 - u0) * (k + 1) / (n + 1) - bu) for k in range(n)]
            tb = sb.thickness
            ta = sa.thickness
            Ra, Ta = np.array(ia['R']), np.array(ia['T'])
            Rb, Tb = np.array(ib['R']), np.array(ib['T'])
            a2b = lambda v: Rb.T @ (Ra @ np.array([v.X, v.Y, v.Z]) + Ta - Tb)  # noqa: E731
            dir_b = lambda v: Rb.T @ (Ra @ np.array([v.X, v.Y, v.Z]))  # noqa: E731
            est = bd.Face(pa.result.body.face(nome_est)[0])
            ne, oe = est.normal_at(), est.center()
            sul_est = lambda p: p - ne * (p - oe).dot(ne)  # noqa: E731
            self._non_sotto(ia, 'l’incastro')
            self._non_sotto(ib, 'l’incastro')
            doc_a, doc_b = project_io.load(ia['file']), project_io.load(ib['file'])
            body_a, body_b = doc_a.rebuild().body, doc_b.rebuild().body
            # linguette nel pezzo A
            sk = doc_a.add_sketch({'face': nome_est}, f'Sketch: linguette verso {ib["name"]}')
            pl = plane_of(body_a, nome_est, sk)
            sketch_ops.add_reference_edges(sk, est, pl, body_a.shape)
            for C in centri:
                q = [pl.to_local_coords(sul_est(C + xf * a_ * (w / 2) + dvec * d)) for a_, d in ((-1, -1), (1, -1), (1, tb + sp), (-1, tb + sp))]
                ids = [sk.point(p.X, p.Y) for p in q]
                for pid in ids:
                    sk.constrain('fix', pid)
                for x, y in zip(ids, ids[1:] + ids[:1]):
                    sk.line(x, y)
            doc_a.add_feature('sheet_cut', f'Linguette verso {ib["name"]}', sketch=sk.id, mode='add')
            # asole nel pezzo B
            skb = doc_b.add_sketch({'face': nome_b}, f'Sketch: asole per {ia["name"]}')
            plb = plane_of(body_b, nome_b, skb)
            sketch_ops.add_reference_edges(skb, bd.Face(body_b.face(nome_b)[0]), plb, body_b.shape)
            xb, nb = dir_b(xf), dir_b(nrm)
            for C in centri:
                cb = a2b(C)
                q = [plb.to_local_coords(bd.Vector(*(cb + xb * a_ * (w / 2 + c) + nb * b_ * (ta / 2 + c))))
                     for a_, b_ in ((-1, -1), (1, -1), (1, 1), (-1, 1))]
                ids = [skb.point(p.X, p.Y) for p in q]
                for pid in ids:
                    skb.constrain('fix', pid)
                for x, y in zip(ids, ids[1:] + ids[:1]):
                    skb.line(x, y)
            doc_b.add_feature('sheet_cut', f'Asole per {ia["name"]}', sketch=skb.id)
            for doc in (doc_a, doc_b):
                r = doc.rebuild()
                if r.errors:
                    raise SteelCADError('Gli incastri non si riescono a fare: ' + r.errors[0].message)
            project_io.save(doc_a, ia['file'])
            project_io.save(doc_b, ib['file'])
        except SteelCADError as ex:
            return {'ok': False, 'message': ex.message, 'code': ex.code}
        self._asm_reload()
        # le linguette restano nelle asole: due accoppiamenti faccia su faccia (col gioco) tra un fianco della prima
        # linguetta e la parete dell'asola davanti, e tra la faccia della flangia e l'altra parete. Se il pezzo
        # con le asole cambia, quello con le linguette lo segue.
        w0 = lambda v: Ra @ np.array([v.X, v.Y, v.Z]) + Ta  # noqa: E731
        d0 = lambda v: Ra @ np.array([v.X, v.Y, v.Z])  # noqa: E731
        C0 = centri[0]
        coppie = [(w0(C0 - xf * (w / 2) + dvec * (tb / 2)), -d0(xf), w0(C0 - xf * (w / 2 + c) + dvec * (tb / 2)), d0(xf)),
                  (w0(sul_est(C0) + dvec * (tb / 2)), d0(ne), w0(sul_est(C0) + bd.Vector(*ne) * c + dvec * (tb / 2)), -d0(ne))]
        aggiunti = 0
        for pa_, na_, pb_, nb_ in coppie:
            fa = self._asm_face_at(iid, pa_, na_)
            fb = self._asm_face_at(iidb, pb_, nb_)
            if fa is None or fb is None:
                continue
            mid = self.asm.new_id('M', {m['id'] for m in self.asm.mates})
            self.asm.mates.append({'id': mid, 'type': 'faccia', 'a': fb, 'b': fa, 'offset': c, 'flip': False})
            aggiunti += 1
        self._asm_reload()
        self.asm_dirty = True
        self.scene_version += 1
        extra = f' {aggiunti} accoppiamenti tengono le linguette nelle asole.' if aggiunti else ''
        return _ok(state=self.state(), message=f'{n} linguette su {ia["name"]} e {n} asole su {ib["name"]} (salvati i due '
                   'file dei pezzi; resta la copia .bak).' + extra)

    # ------------------------------------------------------------ scassi dai pezzi che entrano (30/10)
    def _asm_scassi(self, iid: str, face_index, gioco: float):
        """Sulla faccia piana scelta: le sagome dei pezzi che entrano nel pezzo, allargate del gioco.
        Ritorna (nome della faccia, [(nome dell'altro pezzo, faccia 3D nel pezzo)], piano della faccia nel pezzo)."""
        import build123d as bd

        from app import impronte
        f = self._asm_face(iid, face_index)
        if f['kind'] != 'piana' or not f.get('name'):
            raise SteelCADError('Scegli una faccia piana del pezzo da scassare (quella dove entrano gli altri pezzi).')
        i = self.asm.instance(iid)
        part = self.asm_parts[i['file']]
        if getattr(part.result.body, 'sheet', None) is None:
            raise SteelCADError('Gli scassi si fanno su una lamiera.')
        piano = bd.Plane(origin=tuple(f['p']), z_dir=tuple(f['n']))
        Rp, Tp = np.array(i['R'], dtype=float), np.array(i['T'], dtype=float)
        trovate = []
        for j in self.asm.instances:
            if j['id'] == iid or j['file'] not in self.asm_parts:
                continue
            altro = A.placed_shape(self.asm_parts[j['file']], (Rp.T @ np.array(j['R'], dtype=float)).tolist(),
                                   (Rp.T @ (np.array(j['T'], dtype=float) - Tp)).tolist())
            trovate += [(j['name'], s) for s in impronte.penetrazioni(part.shape, altro, piano)]
        return f['name'], trovate, piano

    def _frase_scassi(self, trovate, gioco) -> str:
        misure = {}
        for _, s in trovate:
            b = s.bounding_box().size
            m = [round(v + 2 * gioco, 1) for v in sorted((b.X, b.Y, b.Z), reverse=True)[:2]]
            k = f'{fmt_mm(m[1])} × {fmt_mm(m[0])}'
            misure[k] = misure.get(k, 0) + 1
        chi = sorted({n for n, _ in trovate})
        quali = (f'da {next(iter(misure))}' if len(misure) == 1 else ', '.join(f'{q} da {k}' for k, q in misure.items()))
        return (f'{len(trovate)} scass{"o" if len(trovate) == 1 else "i"} {quali} mm (gioco {fmt_mm(gioco)} per lato), '
                f'per {", ".join(chi)}.')

    def asm_scassi(self, iid: str, face_index, gioco=0.5, prova: bool = False) -> dict:
        """Gli scassi nel pezzo dove entrano gli altri pezzi (le linguette nella piastra): con ``prova`` solo le sagome
        da far vedere (nel mondo) e la frase; senza, il taglio nel file del pezzo (resta la copia .bak)."""
        if self.asm is None:
            return {'ok': False, 'message': 'Non c’è un assieme aperto.'}
        import build123d as bd

        from app import impronte, sketch_ops
        from app.service import _number
        from cad_engine import project_io
        from cad_engine.sketch.face_plane import plane_of
        try:
            c = _number(gioco)
            if c < 0:
                raise SteelCADError('Il gioco non può essere negativo.')
            nome, trovate, piano = self._asm_scassi(iid, face_index, c)
            if not trovate:
                raise SteelCADError('Nessun pezzo entra in questo pezzo: non c’è niente da scassare. (Se le linguette sono '
                                    'appena appoggiate, falle sporgere dentro lo spessore.)')
            i = self.asm.instance(iid)
            R, T = np.array(i['R'], dtype=float), np.array(i['T'], dtype=float)
            if prova:
                anelli = []
                for _, s in trovate:
                    for a in impronte.anelli(s, piano, c):
                        if a[0] == 'cerchio':
                            (x, y), r = a[1], a[2]
                            a = ('poli', [(x + r * np.cos(t), y + r * np.sin(t)) for t in np.linspace(0, 2 * np.pi, 48, endpoint=False)])
                        anelli.append([(R @ np.array(tuple(piano.from_local_coords((x, y)))) + T).tolist() for x, y in a[1]])
                return _ok(anelli=anelli, n=len(trovate), message=self._frase_scassi(trovate, c))
            self._non_sotto(i, 'lo scasso')
            doc = project_io.load(i['file'])
            r0 = doc.rebuild()
            body, prima = r0.body, {e.message for e in r0.errors}        # gli avvisi che il pezzo aveva già
            if nome not in body.names:
                raise SteelCADError('La faccia non si ritrova nel file del pezzo: salvalo e riprova.')
            chi = ', '.join(sorted({n for n, _ in trovate}))
            sk = doc.add_sketch({'face': nome}, f'Sketch: scassi per {chi}')
            pl = plane_of(body, nome, sk)
            sketch_ops.add_reference_edges(sk, bd.Face(body.face(nome)[0]), pl, body.shape)
            for _, s in trovate:
                for a in impronte.anelli(s, pl, c):
                    if a[0] == 'cerchio':
                        pid = sk.point(*a[1])
                        sk.constrain('fix', pid)
                        sk.circle(pid, a[2])
                        continue
                    ids = [sk.point(x, y) for x, y in a[1]]
                    for pid in ids:
                        sk.constrain('fix', pid)
                    for x, y in zip(ids, ids[1:] + ids[:1]):
                        sk.line(x, y)
            doc.add_feature('sheet_cut', f'Scassi per {chi}', sketch=sk.id)
            nuovi = [e.message for e in doc.rebuild().errors if e.message not in prima]
            if nuovi:
                rotto = (re.search(r"l'errore in (\w+)", nuovi[0]) or [None, None])[1]
                if rotto:
                    raise SteelCADError(f'Nel pezzo c’è già un errore in {rotto}: quello che viene dopo non si costruisce. '
                                        f'Apri il pezzo, sistema o togli {rotto}, e riprova.')
                raise SteelCADError('Gli scassi non si riescono a fare: ' + nuovi[0])
            project_io.save(doc, i['file'])
        except SteelCADError as ex:
            return {'ok': False, 'message': ex.message, 'code': ex.code}
        frase = self._frase_scassi(trovate, c)
        self._asm_reload()
        self.asm_dirty = True
        self.scene_version += 1
        return _ok(state=self.state(), message='Fatto: ' + frase[0].lower() + frase[1:] + f' Salvato «{Path(i["file"]).name}» '
                   '(resta la copia .bak); nel pezzo è un taglio che si modifica come gli altri.')

    def _asm_face_at(self, iid, punto, normale):
        """La faccia piana dell'istanza che passa per il punto (nel mondo) con quella normale: riferimento per un
        accoppiamento, o None."""
        import build123d as bd
        from cad_engine.topology.naming import _faces_of
        i = self.asm.instance(iid)
        part = self.asm_parts[i['file']]
        R, T = np.array(i['R']), np.array(i['T'])
        loc = R.T @ (np.asarray(punto) - T)
        nloc = R.T @ np.asarray(normale)
        nloc = nloc / np.linalg.norm(nloc)
        meglio = None
        for f in _faces_of(part.shape):
            inf = A.face_info(part, f)
            if inf['kind'] != 'piana' or np.dot(inf['n'], nloc) < 0.999:
                continue
            if abs(np.dot(loc - np.array(inf['p']), nloc)) > 1e-3:
                continue
            d = bd.Face(f).distance_to(bd.Vector(*loc))
            if d < 1.0 and (meglio is None or d < meglio[0]):
                meglio = (d, inf)
        return {'inst': iid, **meglio[1]} if meglio else None

    def libreria_catalogo(self) -> dict:
        from app import libreria
        return {'ok': True, 'catalogo': libreria.CATALOGO}

    @_in_assieme
    def asm_insert_libreria(self, tipo: str, misura: str, lunghezza=None, foro: dict | None = None, inox: bool = False) -> dict:
        """Un pezzo della libreria (viti, dadi, rondelle, rivetti) nell'assieme. Se foro è un foro cliccato, ci va
        dentro (foro su foro: l'asse; la posizione lungo il foro si sistema con «Faccia su faccia»)."""
        from app import libreria
        try:
            f = libreria.crea(tipo, misura, lunghezza or None, inox=bool(inox))
        except ValueError as ex:
            return {'ok': False, 'message': str(ex)}
        r = self.asm_insert(str(f))
        if not r.get('ok'):
            return r
        nuovo = self.asm.instances[-1]['id']
        msg = f'{libreria.descrizione(tipo, misura, lunghezza or None, bool(inox))}: inserita'
        if foro and foro.get('inst') and foro.get('face') is not None:
            try:
                fr = self._asm_face(foro['inst'], foro['face'])
            except A.AssemblyError:
                fr = None
            seduta = self._siedi_nel_cono(foro, fr, nuovo) if tipo == 'vite_tspei' and fr else None
            if seduta:
                r, fr = seduta, None
                msg += ' seduta nella svasatura (cono su cono)'
            if fr and fr['kind'] == 'cilindrica':
                from cad_engine.topology.naming import _faces_of
                part = self.asm_parts[self.asm.instance(nuovo)['file']]
                cil = [k for k, ff in enumerate(_faces_of(part.shape)) if A.face_info(part, ff)['kind'] == 'cilindrica']
                if cil:
                    r2 = self.asm_add_mate('asse', {'inst': foro['inst'], 'face': foro['face']}, {'inst': nuovo, 'face': cil[0]})
                    if r2.get('ok'):
                        r = r2
                        msg += ' nel foro (per l’altezza: «Faccia su faccia» sotto la testa)'
        r['message'] = msg + '.'
        r['select'] = nuovo
        return r

    # ------------------------------------------------------------ viteria a quantità (28/10)
    # «non stare lì a farlo una alla volta ogni volta»: in tutti i fori uguali del pezzo cliccato (ogni vite nel suo
    # foro e appoggiata sotto la testa, dal lato da cui guardi), o N pezzi affiancati; un solo passo di Annulla.
    def _fori_uguali(self, inst: str, face: int) -> list:
        """I fori del pezzo con lo stesso diametro e la stessa direzione del foro cliccato (quello per primo)."""
        from cad_engine.topology.naming import _faces_of
        part = self.asm_parts[self.asm.instance(inst)['file']]
        facce = list(_faces_of(part.shape))
        f0 = A.face_info(part, facce[int(face)])
        if f0['kind'] != 'cilindrica':
            return [{'inst': inst, 'face': int(face)}]
        from cad_engine.assembly_appoggia import _pezzo
        pz = _pezzo(part)
        d0 = np.array(f0['n'])
        perp = lambda p: np.array(p) - d0 * np.dot(np.array(p), d0)  # noqa: E731 - il punto dell'asse, tolto lo spessore

        def tratto(k, inf):
            # 18/11 (carrello): dove sta il foro lungo l'asse. Due facce sullo stesso asse sono lo stesso foro solo se
            # si toccano lì: i fori uguali sul lato opposto di una scatola stanno sulla stessa linea, ma più in là
            pts = pz.per_faccia.get(k)
            if pts is None or not len(pts):
                q = float(np.dot(inf['p'], d0))
                return q, q
            q = pts @ d0
            return float(q.min()), float(q.max())
        visti, out = [(perp(f0['p']), tratto(int(face), f0))], [{'inst': inst, 'face': int(face)}]
        for k, f in enumerate(facce):
            inf = A.face_info(part, f)
            if inf['kind'] != 'cilindrica' or abs(inf['r'] - f0['r']) > 1e-4 or abs(abs(float(np.dot(inf['n'], d0))) - 1) > 1e-6:
                continue
            q, tr = perp(inf['p']), tratto(k, inf)
            if any(np.linalg.norm(q - a) < 1e-3 and tr[0] <= b[1] + 1e-3 and b[0] <= tr[1] + 1e-3 for a, b in visti):
                continue
            visti.append((q, tr))
            out.append({'inst': inst, 'face': k})
        return out

    def asm_fori_uguali(self, inst: str, face: int) -> dict:
        try:
            return {'ok': True, 'n': len(self._fori_uguali(inst, face))}
        except Exception:  # noqa: BLE001 - è solo un conteggio per la finestra
            return {'ok': True, 'n': 1}

    def _appoggia_testa(self, foro: dict, vite: str, verso=None) -> bool:
        """La vite (asse Y, sotto della testa a y = 0) appoggiata sulla faccia dove si apre il foro: quella girata
        verso chi guarda (verso: la direzione verso la camera, nel mondo)."""
        cima = self._cima_del_pacco(foro, verso)
        if cima is None:
            return False
        import build123d as bd

        from cad_engine.topology.naming import _faces_of
        dove = cima[0]
        iv = self.asm.instance(vite)
        Rv = np.array(iv['R'], dtype=float)
        if float(np.dot(Rv @ np.array([0.0, -1.0, 0.0]), cima[2])) > 0:
            # la vite nel foro a testa in giù (il risolutore la lascerebbe lì, dentro il pezzo): girata prima
            ax = A._perp(np.eye(3)[int(np.argmin(np.abs(cima[2])))], cima[2])
            G = A._rot_axis(ax / np.linalg.norm(ax), math.pi)
            iv['R'] = (G @ Rv).tolist()
            iv['T'] = (G @ (np.array(iv['T'], dtype=float) - cima[1]) + cima[1]).tolist()
        vp = self.asm_parts[iv['file']]
        sotto = [(bd.Face(f).area, k) for k, f in enumerate(_faces_of(vp.shape))
                 if A.face_info(vp, f)['kind'] == 'piana' and abs(A.face_info(vp, f)['n'][1] + 1) < 1e-6
                 and abs(A.face_info(vp, f)['p'][1]) < 1e-6]
        if not sotto:
            return False
        r = self.asm_add_mate('faccia', {'inst': dove[0], 'face': dove[1]}, {'inst': vite, 'face': max(sotto)[1]}, 0)
        return bool(r.get('ok'))

    def _cima_del_pacco(self, foro: dict, verso=None):
        """Il pacco dei pezzi attorno al foro (la staffa sulla piastra, una rondella): la faccia in cima dalla parte
        di «verso» (dove va la testa della vite; col verso contrario: dove va il dado). ((inst, faccia), punto
        sull'asse a quella quota nel mondo, verso fuori nel mondo) o None."""
        import build123d as bd
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        from OCP.GeomAbs import GeomAbs_Plane
        from OCP.gp import gp_Pnt

        from cad_engine.topology.naming import _faces_of
        ip = self.asm.instance(foro['inst'])
        parte = self.asm_parts[ip['file']]
        facce = list(_faces_of(parte.shape))
        fc = facce[int(foro['face'])]
        ad = BRepAdaptor_Surface(fc)
        ax = ad.Cylinder().Axis()
        o = np.array([ax.Location().X(), ax.Location().Y(), ax.Location().Z()])
        d = np.array([ax.Direction().X(), ax.Direction().Y(), ax.Direction().Z()])
        R = ad.Cylinder().Radius()
        capi = [o + d * ad.FirstVParameter(), o + d * ad.LastVParameter()]
        Rm = np.array(ip['R'], dtype=float)
        v = np.array(verso if verso is not None and len(verso) else [0, 0, 1], dtype=float)
        scelte = []
        for k, f in enumerate(facce):
            s2 = BRepAdaptor_Surface(f)
            if s2.GetType() != GeomAbs_Plane:
                continue
            pl = s2.Plane()
            n = np.array([pl.Axis().Direction().X(), pl.Axis().Direction().Y(), pl.Axis().Direction().Z()])
            p0 = np.array([pl.Location().X(), pl.Location().Y(), pl.Location().Z()])
            if abs(abs(float(np.dot(n, d))) - 1) > 1e-6:
                continue
            for c in capi:
                if abs(float(np.dot(c - p0, n))) > 1e-3:
                    continue
                dd = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*c)).Vertex(), f)
                if dd.IsDone() and dd.Value() < R + 0.05:          # la faccia attorno al foro (il centro dista R)
                    nn = bd.Face(f).normal_at(bd.Vector(*c))
                    scelte.append((float(np.dot(Rm @ np.array([nn.X, nn.Y, nn.Z]), v)), k))
        if not scelte:
            return None
        k_pezzo = max(scelte)[1]
        # il pacco (28/10): se sopra c'è un altro pezzo col foro allineato (la staffa sulla piastra, una rondella),
        # la vite appoggia sull'ultimo pezzo in cima, non dentro quello di mezzo
        T = np.array(ip['T'], dtype=float)
        fk = BRepAdaptor_Surface(facce[k_pezzo]).Plane()
        nk = bd.Face(facce[k_pezzo]).normal_at(bd.Vector(*capi[0]))
        su = Rm @ np.array([nk.X, nk.Y, nk.Z])                     # verso fuori dalla faccia, nel mondo
        asse_w = Rm @ o + T
        p0 = Rm @ np.array([fk.Location().X(), fk.Location().Y(), fk.Location().Z()]) + T
        h = float(np.dot(p0 - asse_w, su))                         # la quota della faccia lungo «su»
        dove = (foro['inst'], k_pezzo)
        visti = {foro['inst']}
        for _ in range(8):
            sopra = self._faccia_del_pacco(asse_w, su, h, R, visti)
            if not sopra:
                break
            dove, h = sopra[0], sopra[1]
            visti.add(dove[0])
        return dove, asse_w + su * h, su

    def _faccia_del_pacco(self, asse_w, su, h, R, visti):
        """Sopra la faccia a quota h (lungo «su», dall'asse del foro): un altro pezzo appoggiato lì (una sua faccia piana
        girata verso il basso a quella quota, col foro attorno all'asse) e la sua faccia di sopra. ((inst, faccia), quota)."""
        import build123d as bd
        from OCP.BRepAdaptor import BRepAdaptor_Surface
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        from OCP.GeomAbs import GeomAbs_Plane
        from OCP.gp import gp_Pnt

        from cad_engine.topology.naming import _faces_of
        for i in self.asm.instances:
            if i['id'] in visti or i['file'] not in self.asm_parts:
                continue
            Rm, T = np.array(i['R'], dtype=float), np.array(i['T'], dtype=float)
            facce = list(_faces_of(self.asm_parts[i['file']].shape))
            sotto, sopra = False, []
            for k, f in enumerate(facce):
                ad = BRepAdaptor_Surface(f)
                if ad.GetType() != GeomAbs_Plane:
                    continue
                pl = ad.Plane()
                p0 = Rm @ np.array([pl.Location().X(), pl.Location().Y(), pl.Location().Z()]) + T
                c = asse_w + su * float(np.dot(p0 - asse_w, su))       # dove l'asse buca il piano della faccia
                cl = Rm.T @ (c - T)
                nn = bd.Face(f).normal_at(bd.Vector(*cl))
                n = Rm @ np.array([nn.X, nn.Y, nn.Z])
                if abs(abs(float(np.dot(n, su))) - 1) > 1e-6:
                    continue
                dd = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*cl)).Vertex(), f)
                if not dd.IsDone() or dd.Value() > R + 0.05:            # la faccia non sta attorno all'asse
                    continue
                q = float(np.dot(p0 - asse_w, su))
                if np.dot(n, su) < 0 and abs(q - h) < 0.05:
                    sotto = True                                      # appoggia sulla faccia di prima
                elif np.dot(n, su) > 0 and q > h + 1e-3:
                    sopra.append((q, k))
            if sotto and sopra:
                q, k = min(sopra)
                return (i['id'], k), q
        return None

    def asm_insert_viteria(self, tipo: str, misura: str, lunghezza=None, foro: dict | None = None, opz: dict | None = None) -> dict:
        """opz: {'tutti': in tutti i fori uguali, 'quante': senza foro quante, 'appoggia': sotto la testa, 'verso': [x,y,z],
        'inox': inox A2 invece che zincato}."""
        from app import libreria
        opz = opz or {}
        n0 = len(self.asm_undo)
        prima = self.asm.to_dict()

        def indietro(r):
            self.asm.__dict__.update(A.Assembly.from_dict(prima, self.asm.path).__dict__)
            del self.asm_undo[n0:]
            self._asm_reload()
            self.scene_version += 1
            return {**r, 'state': self.state()}
        try:
            fori = (self._fori_uguali(foro['inst'], foro['face']) if opz.get('tutti') else [foro]) if foro else []
        except Exception:  # noqa: BLE001
            fori = [foro] if foro else []
        try:
            quante = max(1, min(200, int(float(str(opz.get('quante') or 1).replace(',', '.')))))
        except ValueError:
            return {'ok': False, 'message': 'Quante: scrivi un numero.'}
        messi, appoggiate = [], 0
        for k in range(len(fori) or quante):
            fo = fori[k] if fori else None
            r = self.asm_insert_libreria(tipo, misura, lunghezza, fo, bool(opz.get('inox')))
            if not r.get('ok'):
                return indietro(r)
            messi.append(r['select'])
            if fo and opz.get('appoggia', True) and tipo in ('vite_tcei', 'vite_tbei', 'vite_te', 'rivetto', 'inserto') \
                    and 'nel foro' in (r.get('message') or ''):
                try:
                    appoggiate += self._appoggia_testa(fo, r['select'], opz.get('verso'))
                except Exception:  # noqa: BLE001 - se non si appoggia resta nel foro: si sistema a mano
                    pass
        # tutto quello che è stato fatto: un solo passo di Annulla
        nome = libreria.descrizione(tipo, misura, lunghezza or None, bool(opz.get('inox')))
        del self.asm_undo[n0:]
        self.asm_undo.append((f'{len(messi)} × {nome}', prima))
        self.asm_redo.clear()
        self.asm_dirty = True
        msg = f'{len(messi)} × {nome}'
        if fori:
            msg += f' in {len(fori)} {"foro" if len(fori) == 1 else "fori"}'
            if appoggiate:
                msg += f', {"appoggiata" if appoggiate == 1 else f"{appoggiate} appoggiate"} sotto la testa'
        return {'ok': True, 'state': self.state(), 'select': messi[0], 'message': msg + '.'}

    # ------------------------------------------------------------ vite nei fori allineati (03/11, secondo giro)
    # «Foro su foro» e poi la vite: 2 clic (il foro di un pezzo, quello dell'altro) e la vite giusta proposta dal
    # diametro del foro e dallo spessore del pacco, con il dado sotto; Invio e c'è.
    _METRICHE = ('M3', 'M4', 'M5', 'M6', 'M8', 'M10', 'M12', 'M16')

    def _foro_da_clic(self, foro: dict) -> dict:
        """Il foro cliccato: la parete del foro, o (03/11: i fori sono piccoli a schermo) la faccia attorno, vicino
        al bordo del foro (entro 10 mm): allora il foro più vicino al punto cliccato ('pt', nel mondo)."""
        if not foro or foro.get('pt') is None:
            return foro
        i = self.asm.instance(foro['inst'])
        part = self.asm_parts.get(i['file'])
        if part is None:
            return foro
        from cad_engine.assembly_appoggia import _pezzo
        pz = _pezzo(part)
        if foro.get('face') is not None and pz.info(int(foro['face']))['kind'] == 'cilindrica':
            return {'inst': foro['inst'], 'face': int(foro['face'])}
        q = np.array(i['R'], dtype=float).T @ (np.array(foro['pt'], dtype=float) - np.array(i['T'], dtype=float))
        migliore = None
        for k in range(len(pz.facce)):
            inf = pz.info(k)
            if inf['kind'] != 'cilindrica' or inf['r'] > 40:
                continue
            n, c = np.array(inf['n'], dtype=float), np.array(inf['p'], dtype=float)
            pts = pz.per_faccia.get(k)
            if pts is None or not len(pts):
                continue
            t = pts @ n
            if not t.min() - 1.0 <= float(q @ n) <= t.max() + 1.0:      # all'altezza del foro (sulla faccia attorno)
                continue
            d = float(np.linalg.norm(A._perp(q - c, n)))
            if d <= inf['r'] + 10 and (migliore is None or d < migliore[0]):
                migliore = (d, k)
        return {'inst': foro['inst'], 'face': migliore[1]} if migliore else {'inst': foro['inst'], 'face': foro.get('face')}

    def _foro_mondo(self, foro: dict):
        f = self._asm_face(foro['inst'], foro.get('face'))
        if f['kind'] != 'cilindrica':
            raise A.AssemblyError('Clicca dentro il foro (la parete tonda del foro).')
        i = self.asm.instance(foro['inst'])
        R, T = np.array(i['R'], dtype=float), np.array(i['T'], dtype=float)
        return f, R @ np.array(f['p']) + T, R @ np.array(f['n'])

    def _coassiali(self, foro_a: dict, foro_b: dict) -> bool:
        _, pa, na = self._foro_mondo(foro_a)
        _, pb, nb = self._foro_mondo(foro_b)
        return bool(np.linalg.norm(np.cross(na, nb)) < 1e-4 and np.linalg.norm(A._perp(pb - pa, na)) < 0.05)

    def _proposta_vite(self, foro_a: dict, foro_b: dict, verso=None) -> dict:
        from app import libreria
        fa, _, _ = self._foro_mondo(foro_a)
        fb = self._foro_mondo(foro_b)[0] if foro_b else fa
        d = 2 * min(fa['r'], fb['r'])
        adatte = [m for m in self._METRICHE if float(m[1:]) <= d - 0.2]
        if not adatte:
            raise A.AssemblyError(f'Il foro Ø{fmt_mm(round(d, 2))} è troppo piccolo per una vite (da M3 in su).')
        M = adatte[-1]
        tipo = 'vite_te' if M in libreria.TE else 'vite_tcei'
        dado = M in libreria.DADO
        v = np.array(verso if verso is not None and len(verso) else [0, 0, 1], dtype=float)
        cima, fondo = self._cima_del_pacco(foro_a, v), self._cima_del_pacco(foro_a, -v)
        pacco = abs(float(np.dot(cima[1] - fondo[1], cima[2]))) if cima and fondo else 0.0
        if foro_b and not self._si_toccano(foro_a, foro_b, v):   # non ancora uno sull'altro: i due fori, uno dopo l'altro
            pacco = self._lungo_foro(foro_a) + self._lungo_foro(foro_b)
        serve = pacco + (libreria.DADO[M][1] + 2 if dado else 0)
        lunghe = libreria.CATALOGO[tipo]['lunghezze']
        L = next((x for x in lunghe if x >= serve - 1e-6), lunghe[-1])
        testo = f'{libreria.CATALOGO[tipo]["nome"].split(" ISO")[0]} {M}×{L}' + (f' + dado {M}' if dado else '')
        return {'tipo': tipo, 'misura': M, 'L': L, 'dado': dado, 'foro': round(d, 2), 'pacco': round(pacco, 2),
                'corta': L < serve - 1e-6, 'testo': testo}

    def _lungo_foro(self, foro: dict) -> float:
        from cad_engine.assembly_appoggia import _pezzo
        f, _, _ = self._foro_mondo(foro)
        pts = _pezzo(self.asm_parts[self.asm.instance(foro['inst'])['file']]).per_faccia.get(int(foro['face']))
        if pts is None or not len(pts):
            return 0.0
        q = pts @ np.array(f['n'], dtype=float)
        return float(q.max() - q.min())

    def _verso_tra(self, foro_a: dict, foro_b: dict, v):
        """Da che parte del pezzo del foro a sta (o deve andare) il pezzo del foro b, lungo l'asse: se si
        sovrappongono, dalla parte di chi guarda (v)."""
        _, pa, na = self._foro_mondo(foro_a)
        _, pb, _ = self._foro_mondo(foro_b)
        d = float(np.dot(pb - pa, na))
        if abs(d) < (self._lungo_foro(foro_a) + self._lungo_foro(foro_b)) / 2 - 0.01:      # uno dentro l'altro
            return na if float(np.dot(na, v)) >= 0 else -na
        return na if d > 0 else -na

    def _si_toccano(self, foro_a: dict, foro_b: dict, v) -> bool:
        if not self._coassiali(foro_a, foro_b):
            return False
        cima = self._cima_del_pacco(foro_a, self._verso_tra(foro_a, foro_b, v))
        return bool(cima) and cima[0][0] == foro_b['inst']

    def asm_vite_proposta(self, foro: dict, verso=None) -> dict:
        """Per la finestra Viteria con un foro cliccato: la misura giusta per il foro e la lunghezza per il pacco."""
        try:
            return {'ok': True, 'proposta': self._proposta_vite(foro, None, verso)}
        except Exception as ex:  # noqa: BLE001 - è solo un suggerimento
            return {'ok': False, 'message': getattr(ex, 'message', str(ex))}

    @_in_assieme
    def asm_bullone(self, foro_a: dict, foro_b: dict, opz: dict | None = None, prova: bool = False) -> dict:
        """La vite nei due fori cliccati (di due pezzi): con prova solo la proposta (dal diametro del foro e dallo
        spessore del pacco); se no allinea i fori se serve, mette la vite appoggiata sotto la testa dal lato che si
        guarda (opz['verso']) e il dado dall'altra parte. opz: tipo, misura, L, dado (per cambiare la proposta);
        18/11: 'inox' (tutto inox A2), 'rondella' (la rondella sotto il dado)."""
        from app import libreria
        opz = opz or {}
        try:
            foro_a, foro_b = self._foro_da_clic(foro_a), self._foro_da_clic(foro_b)
            if not foro_a or not foro_b or foro_a.get('inst') == foro_b.get('inst'):
                raise A.AssemblyError('Vite nei fori: clic nel foro di un pezzo, poi nel foro dell’altro.')
            prop = self._proposta_vite(foro_a, foro_b, opz.get('verso'))
        except SteelCADError as ex:
            return {'ok': False, 'message': ex.message}
        if prova:
            return {'ok': True, 'proposta': prop, 'allineati': self._coassiali(foro_a, foro_b),
                    'misure': [m for m in self._METRICHE if m in libreria.CATALOGO[prop['tipo']]['misure']],
                    'lunghezze': libreria.CATALOGO[prop['tipo']]['lunghezze']}
        dado = prop['dado'] if opz.get('dado') is None else bool(opz.get('dado'))
        n0 = len(self.asm_undo)
        prima = self.asm.to_dict()

        def indietro(r):
            self.asm.__dict__.update(A.Assembly.from_dict(prima, self.asm.path).__dict__)
            del self.asm_undo[n0:]
            self._asm_reload()
            self.scene_version += 1
            return {**r, 'ok': False, 'state': self.state()}
        v = np.array(opz.get('verso') or [0, 0, 1], dtype=float)
        if not self._coassiali(foro_a, foro_b):
            r = self.asm_add_mate('asse', foro_a, foro_b)
            if not r.get('ok'):
                return indietro(r)
        if not self._si_toccano(foro_a, foro_b, v):
            # i due pezzi uno contro l'altro (la vite li stringe): la faccia attorno al foro di b su quella di a
            dv = self._verso_tra(foro_a, foro_b, v)
            ca, cb = self._cima_del_pacco(foro_a, dv), self._cima_del_pacco(foro_b, -dv)
            if ca and cb:
                r = self.asm_add_mate('faccia', {'inst': ca[0][0], 'face': ca[0][1]}, {'inst': cb[0][0], 'face': cb[0][1]}, 0)
                if not r.get('ok'):
                    return indietro(r)
        prop = self._proposta_vite(foro_a, foro_b, v.tolist())
        tipo = opz.get('tipo') or prop['tipo']
        M = opz.get('misura') or prop['misura']
        L = opz.get('L') or prop['L']
        inox = bool(opz.get('inox'))
        r = self.asm_insert_viteria(tipo, M, L, foro_a, {'appoggia': True, 'verso': v.tolist(), 'inox': inox})
        if not r.get('ok'):
            return indietro(r)
        vite = r['select']
        sotto_dado = ['rondella', 'dado'] if dado and opz.get('rondella') else (['dado'] if dado else [])
        for cosa in sotto_dado:                      # la rondella (se c'è) e poi il dado, uno sull'altro sotto il pacco
            fondo = self._cima_del_pacco(foro_a, -v)
            r = self.asm_insert_libreria(cosa, M, None, foro_a, inox)
            if not r.get('ok'):
                return indietro(r)
            if fondo:
                from cad_engine.topology.naming import _faces_of
                idd = self.asm.instance(r['select'])
                dp = self.asm_parts[idd['file']]
                # la faccia che guarda già verso il pezzo (girato com'è nel foro): niente capovolte
                facce = [k for k, f in enumerate(_faces_of(dp.shape)) if A.face_info(dp, f)['kind'] == 'piana'
                         and float(np.dot(np.array(idd['R']) @ np.array(A.face_info(dp, f)['n']), fondo[2])) < -0.999]
                if facce:
                    self.asm_add_mate('faccia', {'inst': fondo[0][0], 'face': fondo[0][1]}, {'inst': r['select'], 'face': facce[0]}, 0)
        nome = (libreria.descrizione(tipo, M, L, inox).split(' cl.')[0] + (' + rondella' if 'rondella' in sotto_dado else '')
                + (f' + dado {M}' if dado else ''))
        del self.asm_undo[n0:]
        self.asm_undo.append((nome, prima))
        self.asm_redo.clear()
        self.asm_dirty = True
        nomi = {i['id']: i['name'] for i in self.asm.instances}
        return {'ok': True, 'state': self.state(), 'select': vite,
                'message': f'{nome} nei fori di «{nomi.get(foro_a["inst"])}» e «{nomi.get(foro_b["inst"])}».'
                           + ('' if self.asm.warnings else ' Se sposti i pezzi la vite li segue.')}

    def _siedi_nel_cono(self, foro, fr, nuovo):
        """La vite a testa svasata nel foro cliccato: la svasatura (il cono coassiale al foro, o il cono cliccato) con la
        testa conica della vite. Il risultato dell'accoppiamento, o None se il foro non è svasato."""
        from cad_engine.topology.naming import _faces_of
        parte = self.asm_parts[self.asm.instance(foro['inst'])['file']]
        facce = list(_faces_of(parte.shape))
        k_sva = None
        if fr['kind'] == 'conica':
            k_sva = int(foro['face'])
        elif fr['kind'] == 'cilindrica':
            p, n = np.array(fr['p']), np.array(fr['n'])
            for k, f in enumerate(facce):
                inf = A.face_info(parte, f)
                if inf['kind'] != 'conica':
                    continue
                v = np.array(inf['p']) - p
                if abs(abs(np.dot(inf['n'], n)) - 1) < 1e-6 and np.linalg.norm(v - n * np.dot(v, n)) < 1e-3:
                    k_sva = k
                    break
        if k_sva is None:
            return None
        vite = self.asm_parts[self.asm.instance(nuovo)['file']]
        import build123d as bd
        coni = [(bd.Face(f).area, k) for k, f in enumerate(_faces_of(vite.shape)) if A.face_info(vite, f)['kind'] == 'conica']
        if not coni:
            return None
        k_testa = max(coni)[1]                       # la testa: il cono più grande (la punta smussata è un cono piccolo)
        r = self.asm_add_mate('cono', {'inst': foro['inst'], 'face': k_sva}, {'inst': nuovo, 'face': k_testa})
        return r if r.get('ok') else None

    @_in_assieme
    def asm_set_finitura(self, iid: str, campi: dict | None) -> dict:
        """La finitura del pezzo (grezzo, zincato, inox, verniciato RAL): si scrive nel file del pezzo, vale per tutte
        le copie; colora il pezzo nel 3D e va in distinta."""
        from cad_engine import finiture, project_io
        i = self.asm.instance(iid)
        tipo = (campi or {}).get('tipo') or 'grezzo'
        if tipo not in finiture.TIPI:
            return {'ok': False, 'message': f'Finitura «{tipo}» sconosciuta.'}
        ral = str((campi or {}).get('ral') or '').replace('RAL', '').strip()
        if tipo == 'verniciato' and not ral:
            return {'ok': False, 'message': 'Scrivi il colore RAL (es. 7035).'}
        try:
            self._non_sotto(i, 'la finitura')
            doc = project_io.load(i['file'])
            if tipo == 'grezzo':
                doc.meta.pop('finitura', None)
            else:
                doc.meta['finitura'] = {'tipo': tipo, **({'ral': ral} if tipo == 'verniciato' else {})}
            project_io.save(doc, i['file'])
        except SteelCADError as ex:
            return {'ok': False, 'message': ex.message, 'code': ex.code}
        self._asm_reload()
        r = self._asm_change('Finitura', lambda: {'select': iid})
        if r.get('ok'):
            r['message'] = f'«{Path(i["file"]).stem}»: {finiture.testo(doc.meta.get("finitura"))}.'
        return r

    @_in_assieme
    def asm_set_acquisto(self, iid: str, campi: dict | None) -> dict:
        """Il pezzo di questa copia è da comprare (guide, viti, punte…): descrizione, codice, fornitore. Si scrive nel
        file del pezzo (vale per tutte le copie e per tutti gli assiemi). None = torna un pezzo da fare."""
        from cad_engine import project_io
        try:
            i = self.asm.instance(iid)
            self._non_sotto(i, '«da acquistare»')
            doc = project_io.load(i['file'])
            if campi is None:
                doc.meta.pop('acquisto', None)
            else:
                v = {k: str(campi.get(k) or '').strip() for k in ('descrizione', 'codice', 'fornitore')}
                if not v['descrizione']:
                    v['descrizione'] = doc.meta.get('name') or Path(i['file']).stem
                doc.meta['acquisto'] = v
            project_io.save(doc, i['file'])
        except SteelCADError as ex:
            return {'ok': False, 'message': ex.message, 'code': ex.code}
        self._asm_reload()
        r = self._asm_change('Da acquistare' if campi is not None else 'Da fare', lambda: {'select': iid})
        if r.get('ok'):
            r['message'] = (f'«{Path(i["file"]).stem}» è da acquistare: in distinta con codice e fornitore, niente DXF.'
                            if campi is not None else f'«{Path(i["file"]).stem}» torna un pezzo da fare.')
        return r

    def _righe_distinta(self) -> list:
        """La distinta per l'Excel: una riga per pezzo, con quello che serve a chi produce e a chi compra."""
        from cad_engine import finiture
        from app.drawings_service import nome_pezzo
        out = []
        for k, r in enumerate(A.bom(self.asm, self.asm_parts), 1):
            acq = r.get('acquisto')
            p = self.asm_parts.get(r['file'])
            # 03/11: il nome come nelle tavole (dal nome del file se il pezzo si chiama ancora «Lamiera»)
            nome = nome_pezzo(p.doc.meta, getattr(p, 'path', None), r['name']) if p is not None else r['name']
            out.append({'pos': k, 'tipo': 'Acquisto' if acq else 'Produzione',
                        'descrizione': (acq or {}).get('descrizione') or nome, 'codice': (acq or {}).get('codice', ''),
                        'fornitore': (acq or {}).get('fornitore', ''), 'qty': r['qty'], 'file': Path(r['file']).name,
                        'materiale': '' if acq else r['material'], 'spessore': None if acq else r['thickness'],
                        'sviluppo': None if acq or not r['flat'] else r['flat'], 'kg': r['mass_kg'], 'kg_tot': r['mass_tot'],
                        'finitura': '' if acq else finiture.testo(r.get('finitura'))})
        return out

    @_in_assieme
    def asm_export_bom(self, path: str) -> dict:
        """La distinta materiali in Excel: tutto l'assieme, gli acquisti da ordinare, la lamiera da tagliare."""
        from cad_engine.exporters import xlsx
        try:
            righe = self._righe_distinta()
            tutto = [['Pos.', 'Tipo', 'Descrizione', 'Codice', 'Fornitore', 'Q.tà', 'Materiale', 'Spessore mm',
                      'Sviluppo mm', 'Finitura', 'Peso cad. kg', 'Peso tot. kg', 'File']]
            for r in righe:
                tutto.append([r['pos'], r['tipo'], r['descrizione'], r['codice'], r['fornitore'], r['qty'], r['materiale'],
                              r['spessore'], ' × '.join(fmt_mm(round(v, 1)) for v in r['sviluppo']) if r['sviluppo'] else '',
                              r['finitura'], r['kg'], r['kg_tot'], r['file']])
            tutto += [[], ['', '', 'Totale', '', '', sum(r['qty'] for r in righe), '', None, '', '', None,
                           sum(r['kg_tot'] for r in righe)]]
            acq = [r for r in righe if r['tipo'] == 'Acquisto']
            ordine = [['Pos.', 'Descrizione', 'Codice', 'Fornitore', 'Q.tà', 'Ordinato', 'Note']]
            ordine += [[r['pos'], r['descrizione'], r['codice'], r['fornitore'], r['qty'], '', ''] for r in acq]
            gruppi: dict = {}
            for r in righe:
                if r['tipo'] == 'Produzione' and r['sviluppo']:
                    g = gruppi.setdefault((r['materiale'], r['spessore']), {'pezzi': 0, 'm2': 0.0, 'kg': 0.0, 'nomi': []})
                    g['pezzi'] += r['qty']
                    g['m2'] += r['sviluppo'][0] * r['sviluppo'][1] / 1e6 * r['qty']
                    g['kg'] += r['kg_tot']
                    g['nomi'].append(f'{r["qty"]}× {r["descrizione"]}')
            lamiera = [['Materiale', 'Spessore mm', 'Pezzi', 'Sviluppi m² (ingombro)', 'Peso kg', 'Pezzi']]
            lamiera += [[m, t, g['pezzi'], g['m2'], g['kg'], ', '.join(g['nomi'])]
                        for (m, t), g in sorted(gruppi.items(), key=lambda x: (str(x[0][0]), x[0][1] or 0))]
            xlsx.scrivi(path, [('Distinta', tutto, [6, 12, 46, 18, 18, 7, 12, 12, 16, 26, 13, 13, 34], [0]),
                               ('Da acquistare', ordine, [6, 50, 20, 22, 7, 11, 30], [0]),
                               ('Lamiera da tagliare', lamiera, [12, 13, 8, 22, 11, 80], [0])])
        except Exception as ex:  # noqa: BLE001
            return {'ok': False, 'message': f'La distinta non si salva: {ex}'}
        return {'ok': True, 'path': str(path),
                'message': f'Distinta salvata: {len(righe)} righe, {len(acq)} da acquistare ({Path(path).name}).'}

    @_in_assieme
    def asm_export_step(self, path: str) -> dict:
        import build123d as bd
        forme = [A.placed_shape(self.asm_parts[i['file']], i['R'], i['T']) for i in self.asm.instances if i['file'] in self.asm_parts]
        if not forme:
            return {'ok': False, 'message': 'L’assieme è vuoto.'}
        if not Path(path).parent.is_dir():
            return {'ok': False, 'message': f'La cartella {Path(path).parent} non c’è: scegline un’altra.'}
        ok = bd.export_step(bd.Compound(children=forme), path)
        if ok is False or not Path(path).is_file() or Path(path).stat().st_size == 0:
            return {'ok': False, 'message': 'Il file STEP non si è scritto: forse è aperto in un altro programma.'}
        n = sum(1 for _ in A.foglie(self.asm, self.asm_parts))
        return _ok(message=f'STEP dell’assieme salvato: {n} pezzi.', path=path)

    # ------------------------------------------------------------------ aprire un pezzo e tornare
    def asm_open_part(self, iid: str) -> dict:
        if self.asm is None:
            return {'ok': False, 'message': 'Non c’è un assieme aperto.'}
        try:
            i = self.asm.instance(iid)
        except SteelCADError as ex:
            return {'ok': False, 'message': ex.message}
        altri = [(j['file'], j['R'], j['T']) for j in self.asm.instances if j['id'] != iid]
        return self._apri_nel_contesto(i['file'], i['R'], i['T'], altri)

    def _apri_nel_contesto(self, file, R, T, altri) -> dict:
        """Apre un pezzo dell'assieme per modificarlo, con gli altri pezzi attorno in trasparenza (il contesto)."""
        ritorno = (self.asm, self.path, self.asm_undo, self.asm_redo, self.asm_dirty)
        self.asm = None
        r = self.open(file)
        if not r['ok']:
            self.asm, self.path, self.asm_undo, self.asm_redo, self.asm_dirty = ritorno
            return r
        self._asm_ritorno = ritorno
        self._contesto = {'R': [list(map(float, q)) for q in R], 'T': [float(q) for q in T], 'altri': altri}
        self.scene_version += 1
        r['state'] = self.state()
        return r

    @_in_assieme
    def asm_new_part(self, iid: str, face_index, nome: str = '') -> dict:
        """Pezzo nuovo disegnato nell'assieme (21/10, Stefano: «se devo collegare due pezzi con una lamiera»): lo sketch
        sta sul piano della faccia cliccata, con in arancio i bordi di tutti i pezzi che stanno su quel piano (anche
        quelli dell'altro pezzo, per agganciarsi). Il pezzo è un file suo nella cartella dell'assieme; tornando
        all'assieme si salva e si monta da solo al suo posto."""
        import build123d as bd
        from types import SimpleNamespace

        from app import sketch_border
        from cad_engine import project_io, templates
        try:
            if self.path is None:
                raise SteelCADError('Salva prima l’assieme: il pezzo nuovo va nella sua cartella.', code='salva')
            f = self._asm_face(iid, face_index)
            if f['kind'] != 'piana':
                raise SteelCADError('Scegli una faccia piana: il pezzo nuovo si disegna sul suo piano.', code='faccia')
            i = self.asm.instance(iid)
            R, T = np.array(i['R'], dtype=float), np.array(i['T'], dtype=float)
            P = R @ np.array(f['p'], dtype=float) + T
            N = R @ np.array(f['n'], dtype=float)
            N = N / np.linalg.norm(N)
            if abs(N[2]) < 0.9:
                # faccia in piedi (una parete): nello sketch il «su» è il su vero
                y = np.array([0, 0, 1.0]) - N * N[2]
                y = y / np.linalg.norm(y)
                x = np.cross(y, N)
            else:
                a = np.array([1.0, 0, 0]) if abs(N[0]) < 0.9 else np.array([0, 1.0, 0])
                x = a - N * (a @ N)
                x = x / np.linalg.norm(x)
                y = np.cross(N, x)
            nome = (nome or '').strip() or 'Pezzo nuovo'
            cartella = Path(self.path).parent
            p = cartella / f'{nome}.steelcad'
            k = 2
            while p.exists():
                p = cartella / f'{nome} {k}.steelcad'
                k += 1
            materiale = self.asm_parts[i['file']].doc.material if i['file'] in self.asm_parts else 'S235'
            doc = templates.da_zero(p.stem, materiale)
            sk = next(x for x in doc.features if hasattr(x, 'entities'))
            dove = self.asm_parts[i['file']].doc.describe_face(f['name']) if f.get('name') and i['file'] in self.asm_parts else 'la faccia'
            dove = re.sub(r' di "[^"]*"$', '', dove)                    # «la faccia finale di "Piastra"» → «la faccia finale»
            dove = re.sub(r'^(la|il|lo|l’) ', '', dove)
            sk.name = f'Contorno sul piano {"della" if dove.startswith("faccia") else "di"} {dove} di {i["name"]}'
            piano = bd.Plane(origin=tuple(P), x_dir=tuple(x), z_dir=tuple(N))
            bordi = 0
            for j in self.asm.instances:
                pp = self.asm_parts.get(j['file'])
                if pp is None:
                    continue
                mondo = A.placed_shape(pp, j['R'], j['T'])
                bordi += sketch_border.project_edges(sk, SimpleNamespace(shape=mondo.wrapped), None, piano, entro=0.5)
            project_io.save(doc, p)
        except SteelCADError as ex:
            return {'ok': False, 'message': ex.message, 'code': ex.code}
        Rn = np.column_stack([x, y, N])
        altri = [(j['file'], j['R'], j['T']) for j in self.asm.instances]
        r = self._apri_nel_contesto(str(p), Rn.tolist(), P.tolist(), altri)
        if not r.get('ok'):
            return r
        self._asm_nuovo = {'file': str(p), 'R': Rn.tolist(), 'T': P.tolist(), 'nome': p.stem}
        r['sketch'] = sk.id
        r['message'] = (f'Pezzo nuovo «{p.stem}» sul piano della faccia: in arancio i bordi dei pezzi che ci stanno '
                        f'({bordi}). Disegna, crea la lamiera, poi «← Assieme»: si monta da solo.')
        return r

    def asm_back(self) -> dict:
        rit = getattr(self, '_asm_ritorno', None)
        if not rit:
            return {'ok': False, 'message': 'Non c’è un assieme da cui sei arrivato.'}
        nuovo = getattr(self, '_asm_nuovo', None)
        salvato = None
        if self.asm is not None:                       # era aperto un sottoassieme: si salva e si torna
            if self.asm_dirty:
                r = self.save()
                if not r.get('ok'):
                    return r
                salvato = Path(self.path).stem if self.path else None
            self.asm, self.path, self.asm_undo, self.asm_redo, self.asm_dirty = rit
            self._asm_ritorno = None
            self._contesto = None
            self._asm_reload()
            self.scene_version += 1
            return _ok(state=self.state(), **({'message': f'Salvato «{salvato}»: l’assieme ha la modifica.'} if salvato else {}))
        if self.history.dirty and (nuovo or self.path):
            # il pezzo cambiato si salva da solo, come quello nato nell'assieme (02/11: «Salva prima» era un errore
            # rosso proprio dove uno si aspetta di tornare indietro e vedere la modifica)
            salvato = self.path.stem if self.path else None
            r = self.save()
            if not r.get('ok'):
                return r
        if self.history.dirty:
            return {'ok': False, 'code': 'non_salvato', 'message': 'Salva il pezzo prima di tornare all’assieme (l’assieme '
                    'legge il file salvato).'}
        ha_corpo = self.result.body is not None or bool(self.result.structures)
        if self.path is not None and ha_corpo:
            A.ricorda_pezzo(self.path, self.result)     # 18/11: l'assieme prende il pezzo già costruito qui
        self.asm, self.path, self.asm_undo, self.asm_redo, self.asm_dirty = rit
        self._asm_ritorno = None
        self._contesto = None
        self._asm_nuovo = None
        self._asm_reload()
        self.scene_version += 1
        if nuovo and not ha_corpo:
            return _ok(state=self.state(), message=f'«{nuovo["nome"]}» è ancora vuoto: non l’ho messo nell’assieme '
                       '(il file resta nella cartella).')
        if nuovo:
            def fn():
                iid = self.asm.new_id('I', {i['id'] for i in self.asm.instances})
                self.asm.instances.append({'id': iid, 'file': nuovo['file'], 'name': nuovo['nome'],
                                           'R': nuovo['R'], 'T': nuovo['T']})
                return {'select': iid}
            r = self._asm_change(f'Pezzo nuovo {nuovo["nome"]}', fn)
            if r.get('ok'):
                r['message'] = f'«{nuovo["nome"]}» montato al suo posto nell’assieme.'
            return r
        if salvato:
            return _ok(state=self.state(), message=f'Salvato «{salvato}»: l’assieme ha la modifica.')
        return _ok(state=self.state())

    # ------------------------------------------------------------------ stato, scena, selezione
    def _asm_state(self) -> dict:
        asm = self.asm
        nomi = {i['id']: i['name'] for i in asm.instances}
        figli = []
        for i in asm.instances:
            st = 'errore' if any(e['id'] == i['id'] for e in self.asm_errors) else ('fisso' if i.get('fixed') else None)
            part = self.asm_parts.get(i['file'])
            dentro = [] if part is None or part.sotto is None else [
                {'label': n, 'kind': 'sottopezzo', 'ref': i['id'], 'children': [], 'status': None} for _, _, _, _, n in part.figli]
            figli.append({'label': i['name'], 'kind': 'instance', 'ref': i['id'], 'children': dentro, 'status': st,
                          **({'sotto': True, 'chiuso': True} if dentro else {})})
        figli = self._albero_gruppi(figli)
        acc = [{'label': _frase_mate(m, nomi),
                'kind': 'mate', 'ref': m['id'], 'tipo': m['type'], 'children': [], 'status': None} for m in asm.mates]
        if acc:
            figli.append({'label': 'Accoppiamenti', 'kind': 'group', 'ref': None, 'children': acc, 'status': None})
        tree = {'label': asm.name, 'kind': 'assembly', 'ref': None, 'children': figli, 'status': None}
        righe = A.bom(asm, self.asm_parts)
        bom = [{'code': f'P{k + 1}', 'description': (
                    f'Acquisto: {r["acquisto"].get("descrizione") or r["name"]}'
                    + (f' — cod. {r["acquisto"]["codice"]}' if r['acquisto'].get('codice') else '')
                    if r.get('acquisto') else
                    r['name'] + (f', sviluppo {fmt_mm(round(r["flat"][0], 1))} × {fmt_mm(round(r["flat"][1], 1))}' if r['flat'] else '')),
                'qty': r['qty'], 'material': '—' if r.get('acquisto') else r['material'], 'profile': None,
                'thickness_mm': None if r.get('acquisto') else r['thickness'], 'acquisto': bool(r.get('acquisto')),
                'kg_each': r['mass_kg'], 'kg_total': r['mass_tot'], 'file': r['file']} for k, r in enumerate(righe)]
        totale = sum(r['kg_total'] for r in bom)
        gruppi = None
        if any(str(i['file']).endswith(A.EXT) for i in asm.instances):
            def riga(r, k):
                return {'code': k, 'description': r['name'], 'qty': r['qty'], 'material': '' if r.get('sottoassieme') else r['material'],
                        'thickness_mm': r['thickness'], 'kg_each': r['mass_kg'], 'kg_total': r['mass_tot'],
                        'sottoassieme': bool(r.get('sottoassieme')),
                        'figli': [riga(f, f'{k}.{j + 1}') for j, f in enumerate(r.get('figli') or [])]}
            gruppi = [riga(r, f'{"S" if r.get("sottoassieme") else "P"}{k + 1}') for k, r in enumerate(A.bom(asm, self.asm_parts, gruppi=True))]
        nome_pezzo = {r['file']: r['name'] for r in righe}         # il gruppo delle copie nell'albero si chiama come il pezzo
        avvisi = list(getattr(asm, 'warnings', []) or [])
        for f, p in self.asm_parts.items():
            avvisi += [f'{Path(f).stem}: {e}' for e in p.errors]
        # la forma della scena: se non cambia (si è mosso solo qualcosa) l'interfaccia sposta i pezzi che ha già,
        # senza rifarsi mandare tutta la scena (2-3 MB per una cassettiera: era lento riaprire un cassetto)
        forma = '|'.join(f'{i["id"]}:{i["file"]}:{getattr(self.asm_parts.get(i["file"]), "mtime", 0)}' for i in asm.instances)
        pose = {i['id']: [i['R'][0][0], i['R'][0][1], i['R'][0][2], i['T'][0], i['R'][1][0], i['R'][1][1], i['R'][1][2], i['T'][1],
                          i['R'][2][0], i['R'][2][1], i['R'][2][2], i['T'][2], 0, 0, 0, 1] for i in asm.instances}
        return {'mode': 'assembly', 'name': asm.name, 'path': str(self.path) if self.path else None,
                'can_back': bool(getattr(self, '_asm_ritorno', None)),
                'geo': forma, 'poses': pose,
                'dirty': self.asm_dirty, 'undo': [x[0] for x in self.asm_undo[-1:]], 'redo': [x[0] for x in self.asm_redo[-1:]],
                'tree': tree, 'parameters': [], 'errors': self.asm_errors, 'warnings': avvisi,
                'mancanti': [{'file': f, 'name': Path(f).stem, 'n': sum(1 for i in asm.instances if i['file'] == f)}
                             for f in dict.fromkeys(i['file'] for i in asm.instances) if f not in self.asm_parts],
                'ritrovati': list(getattr(self, 'asm_ritrovati', [])),
                'bom': bom, 'bom_kg': totale, 'bom_gruppi': gruppi, 'cutlist': {'rows': [], 'totals': [], 'pieces': 0, 'kg': 0},
                'saldature': self._asm_saldature(),
                'storia': {'passi': [x[0] for x in self.asm_undo] + [x[0] for x in reversed(self.asm_redo)], 'qui': len(self.asm_undo)},
                'info': {'rebuild_ms': round(getattr(self, 'asm_ms', 0), 1), 'rebuilt': len(self.asm_parts), 'cached': 0,
                         'material': '—'},
                'scene_version': self.scene_version, 'dimensions': [], 'sheet': None,
                'instances': [{'id': i['id'], 'name': i['name'], 'file': i['file'], 'fixed': bool(i.get('fixed')),
                               'pezzo': nome_pezzo.get(i['file'])} for i in asm.instances],
                'mate_types': A.MATE_TYPES, 'giunti': self._giunti_stato()}

    # ------------------------------------------------------------ saldature nell'assieme (28/10)
    # «ovunque schiaccio mi da solo errori»: nell'assieme lo strumento cercava gli spigoli di un pezzo solo. Qui si
    # salda dove si salda davvero: tra i pezzi. Ogni spigolo cliccato è dello spigolo di una copia (nel pezzo, con il
    # suo riferimento stabile quando c'è, se no la sua linea): la saldatura segue la copia quando si sposta.
    def _spigolo_del_pezzo(self, part, p):
        import build123d as bd
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        from OCP.gp import gp_Pnt

        from cad_engine.topology.naming import _edges_of
        v = BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(c) for c in p])).Vertex()
        migliore = None
        for e in _edges_of(part.shape):
            dd = BRepExtrema_DistShapeShape(v, e)
            if dd.IsDone() and (migliore is None or dd.Value() < migliore[0]):
                migliore = (dd.Value(), e)
        if migliore is None or migliore[0] > 1.0:
            raise SteelCADError('Clicca proprio sullo spigolo (si accende).', code='spigolo')
        e = migliore[1]
        voce = {}
        body = getattr(part.result, 'body', None)
        if body is not None:
            try:
                voce['ref'] = body.edge_ref(e)
            except Exception:  # noqa: BLE001 - uno spigolo senza nome (di un tubo, di un taglio): si tiene la linea
                pass
        be = bd.Edge(e)
        n = 2 if be.geom_type == bd.GeomType.LINE else 24
        voce['linea'] = [[p.X, p.Y, p.Z] for p in be.positions([k / (n - 1) for k in range(n)])]
        return voce

    def asm_add_saldatura(self, scelti: list, spec: dict) -> dict:
        """scelti: [{'inst': id della copia, 'p': punto cliccato nelle coordinate del pezzo}]."""
        istanze = {i['id']: i for i in self.asm.instances}
        tratti = []
        try:
            for s in scelti or []:
                i = istanze.get((s or {}).get('inst'))
                part = self.asm_parts.get(i['file']) if i else None
                if part is None:
                    raise SteelCADError('Clicca proprio sullo spigolo di un pezzo (si accende).', code='spigolo')
                t = {'inst': i['id'], **self._spigolo_del_pezzo(part, s['p'])}
                if t not in tratti:
                    tratti.append(t)
        except SteelCADError as ex:
            return {'ok': False, 'code': ex.code, 'message': ex.message}
        if not tratti:
            return {'ok': False, 'code': 'spigolo', 'message': 'Scegli almeno uno spigolo.'}
        tipo = (spec or {}).get('tipo') if (spec or {}).get('tipo') in ('angolo', 'V', 'I') else 'angolo'
        a = str((spec or {}).get('a') or '').strip().replace(',', '.')[:10]
        nome = f'Saldatura {"a" + a if tipo == "angolo" and a else tipo}'.strip()
        self.asm_undo.append((nome, self.asm.to_dict()))
        self.asm_redo.clear()
        self.asm.meta['saldature'] = list(self.asm.meta.get('saldature') or []) + [{'tratti': tratti, 'tipo': tipo, 'a': a}]
        self.asm_dirty = True
        return {'ok': True, 'state': self.state(), 'message': f'{nome} su {len(tratti)} '
                f'{"spigolo" if len(tratti) == 1 else "spigoli"}: i metri sono nella distinta.'}

    def asm_del_saldatura(self, i: int) -> dict:
        lista = list(self.asm.meta.get('saldature') or [])
        if not 0 <= int(i) < len(lista):
            return {'ok': False, 'message': 'Saldatura non trovata.'}
        self.asm_undo.append(('Togli saldatura', self.asm.to_dict()))
        self.asm_redo.clear()
        lista.pop(int(i))
        if lista:
            self.asm.meta['saldature'] = lista
        else:
            self.asm.meta.pop('saldature', None)
        self.asm_dirty = True
        return {'ok': True, 'state': self.state()}

    def _asm_saldature(self) -> list:
        """Come _saldature del pezzo: i tratti al loro posto nell'assieme (per vederli) e i metri."""
        import build123d as bd
        import numpy as np
        istanze = {i['id']: i for i in self.asm.instances}
        out = []
        for k, w in enumerate(self.asm.meta.get('saldature') or []):
            linee, lung, persa = [], 0.0, False
            for t in w.get('tratti') or []:
                i = istanze.get(t.get('inst'))
                part = self.asm_parts.get(i['file']) if i else None
                if part is None:
                    persa = True
                    continue
                punti = None
                body = getattr(part.result, 'body', None)
                if t.get('ref') and body is not None:
                    try:
                        es = body.edges(t['ref'])
                    except Exception:  # noqa: BLE001 - lo spigolo non c'è più: si usa la linea di quando è stato cliccato
                        es = []
                    if es:
                        punti = []
                        for e in es:
                            be = bd.Edge(e)
                            n = 2 if be.geom_type == bd.GeomType.LINE else 24
                            punti.append([[p.X, p.Y, p.Z] for p in be.positions([j / (n - 1) for j in range(n)])])
                    else:
                        persa = True
                if punti is None:
                    punti = [t.get('linea') or []]
                R, T = np.array(i['R'], dtype=float), np.array(i['T'], dtype=float)
                for pl in punti:
                    if len(pl) < 2:
                        continue
                    q = np.array(pl, dtype=float) @ R.T + T
                    lung += float(np.linalg.norm(np.diff(q, axis=0), axis=1).sum())
                    linee.append([float(c) for c in q.ravel()])
            out.append({'i': k, 'tipo': w.get('tipo', 'angolo'), 'a': w.get('a', ''), 'm': lung / 1000, 'linee': linee,
                        'persa': persa, 'spigoli': len(w.get('tratti') or [])})
        return out

    def _asm_scene(self) -> dict:
        objs = []
        for i in self.asm.instances:
            part = self.asm_parts.get(i['file'])
            if part is None:
                continue
            m = A.part_mesh(part)
            R, T = i['R'], i['T']
            mat = [R[0][0], R[0][1], R[0][2], T[0], R[1][0], R[1][1], R[1][2], T[1], R[2][0], R[2][1], R[2][2], T[2], 0, 0, 0, 1]
            # «Piastra: la faccia di sopra» (era «Piastra: Piastra: la faccia di sopra di "Piastra"»)
            facce = [{**f, 'label': f'{i["name"]}: ' + (re.sub(r' di "[^"]*"$', '', part.doc.describe_face(f['name'])) if f['name'] else 'faccia')}
                     for f in m['faces']]
            # le marcature laser del pezzo: tratti come gli spigoli, si muovono con lui
            segni = A.segni_laser(part)
            from cad_engine import finiture
            objs.append({'id': i['id'], 'kind': 'instance', 'name': i['name'], 'matrix': mat,
                         'positions': m['positions'], 'indices': m['indices'], 'faces': facce, 'edges': m['edges'],
                         'marks': segni, 'look': finiture.aspetto(part.doc.material, part.doc.meta.get('finitura')),
                         **({'gruppi': m['gruppi']} if m.get('gruppi') else {})})
        return {'version': self.scene_version, 'objects': objs, 'nodes': [], 'bend_edges': []}

    def _ingombro_mondo(self, i) -> np.ndarray | None:
        """L'ingombro della copia nel mondo (min, max), dai punti della sua maglia."""
        part = self.asm_parts.get(i['file'])
        if part is None:
            return None
        P = np.asarray(A.part_mesh(part)['positions'], dtype=float).reshape(-1, 3)
        if not len(P):
            return None
        Q = P @ np.array(i['R'], dtype=float).T + np.array(i['T'], dtype=float)
        return np.array([Q.min(axis=0), Q.max(axis=0)])

    def _dove_sta(self, iid: str) -> dict | None:
        """Dove sta la copia (03/11, Stefano: «Sposta» diceva solo di quanto): l'angolo in basso a sinistra davanti
        del suo ingombro e, se appoggia su un altro pezzo, quanto dista dai suoi bordi."""
        i = self.asm.instance(iid)
        b = self._ingombro_mondo(i)
        if b is None:
            return None
        out = {'min': [round(float(v), 2) for v in b[0]], 'max': [round(float(v), 2) for v in b[1]], 'sotto': None}
        migliore = None
        insieme = set(A.compagni(self.asm, iid))
        for j in self.asm.instances:
            if j['id'] in insieme:
                continue
            c = self._ingombro_mondo(j)
            if c is None or abs(c[1][2] - b[0][2]) > 0.5:
                continue
            sopra = min(b[1][0], c[1][0]) - max(b[0][0], c[0][0]), min(b[1][1], c[1][1]) - max(b[0][1], c[0][1])
            if sopra[0] <= 0 or sopra[1] <= 0:
                continue
            area = sopra[0] * sopra[1]
            if migliore is None or area > migliore[0]:
                migliore = (area, j, c)
        if migliore:
            _, j, c = migliore
            out['sotto'] = {'id': j['id'], 'name': j['name'],
                            'sinistra': round(float(b[0][0] - c[0][0]), 2), 'destra': round(float(c[1][0] - b[1][0]), 2),
                            'davanti': round(float(b[0][1] - c[0][1]), 2), 'dietro': round(float(c[1][1] - b[1][1]), 2)}
        return out

    def _asm_select(self, obj_id: str, face_index=None) -> dict:
        if obj_id == 'assieme':
            return _ok(selection={'kind': 'assembly', 'id': 'assieme', 'title': self.asm.name,
                                  'rows': [['Pezzi', str(len(self.asm.instances))], ['Accoppiamenti', str(len(self.asm.mates))]]})
        if obj_id.startswith('mate='):
            mid = obj_id[5:]
            m = next((x for x in self.asm.mates if x['id'] == mid), None)
            if m is None:
                return {'ok': False, 'message': 'Accoppiamento non trovato.'}
            nomi = {i['id']: i['name'] for i in self.asm.instances}
            err = A.mate_error(m, {i['id']: (np.array(i['R']), np.array(i['T'])) for i in self.asm.instances}, self.asm_parts, self.asm)
            rows = [['Tipo', A.MATE_TYPES[m['type']]], ['Fermo', nomi.get(m['a']['inst'], '?')], ['Si muove', nomi.get(m['b']['inst'], '?')],
                    ['Scarto', '—' if err is None else f'{err:.4f}']]
            return _ok(selection={'kind': 'mate', 'id': mid, 'title': _frase_mate(m, nomi), 'rows': rows,
                                  'def': {'type': m['type'], 'offset': (m.get('offset') or 0) * (m.get('segno') or 1),
                                          'flip': bool(m.get('flip')), 'da': m.get('da'),
                                          'angle': m.get('angle') or 0, 'a': m['a']['inst'], 'b': m['b']['inst'],
                                          'off': bool(m.get('off'))},
                                  **({'giunto': self._giunto_info(m)} if AM.e_giunto(m) else {})})
        i = self.asm.instance(obj_id)
        part = self.asm_parts.get(i['file'])
        rows = [['File', Path(i['file']).name]]
        if part is not None and part.sotto is not None:
            rows += [['Pezzi dentro', str(sum(1 for _ in A.foglie(part.sotto, {str(c[0].path): c[0] for c in part.figli})))]]
        if part is not None:
            pr = A.part_props(part)
            rows += [['Materiale', part.doc.material or '—'], ['Peso', fmt_kg(pr["mass_kg"])],
                     ['Ingombro', ' × '.join(fmt_mm(round(v, 1)) for v in pr['bbox_mm']['size']) + ' mm']]
        sel = {'kind': 'instance', 'id': obj_id, 'title': i['name'], 'rows': rows, 'fixed': bool(i.get('fixed')),
               'acquisto': (part.doc.meta.get('acquisto') if part is not None else None),
               'finitura': (part.doc.meta.get('finitura') if part is not None else None),
               'sottoassieme': bool(part is not None and part.sotto is not None),
               'T': i['T'], 'mates': [m['id'] for m in self.asm.mates if obj_id in (m['a']['inst'], m['b']['inst'])],
               'movimenti': self._movimenti(obj_id), 'dove': self._dove_sta(obj_id),
               'giunti': [g for g in self._giunti_stato() if obj_id in g['mobili']]}
        # lo tengono gli accoppiamenti (spostarlo a mano non serve: il risolutore lo rimette lì); il pezzo fermo no
        sel['tenuto'] = bool(sel['mates']) and obj_id != self._terra()
        insieme = A.compagni(self.asm, obj_id)
        if len(insieme) > 1:                         # bloccato insieme ad altri: lo tengono anche i loro accoppiamenti
            sel['gruppo'] = self._info_gruppo(obj_id)
            sel['tenuto'] = self._terra() not in insieme and any(
                m['a']['inst'] in insieme or m['b']['inst'] in insieme for m in self.asm.mates
                if not (m['a']['inst'] in insieme and m['b']['inst'] in insieme))
        if face_index is not None and part is not None:
            try:
                f = self._asm_face(obj_id, face_index)
                sel['face'] = {'index': face_index, 'kind': f['kind'], 'name': f['name'],
                               'label': part.doc.describe_face(f['name']) if f['name'] else 'faccia'}
                cont = self._asm_tip_contact(obj_id, face_index)
                if cont:
                    sel['tabs_with'] = self.asm.instance(cont[1])['name']
                if f['kind'] == 'piana' and getattr(part.result.body, 'sheet', None) is not None:
                    try:
                        sc = self.asm_scassi(obj_id, face_index, 0.5, prova=True)
                    except Exception:  # noqa: BLE001 - è solo un aiuto: la selezione va avanti senza
                        sc = {}
                    if sc.get('ok'):
                        sel['scassi'] = {'n': sc['n'], 'frase': sc['message'], 'anelli': sc['anelli']}
            except SteelCADError:
                pass
        return _ok(selection=sel)


# 03/11: l'accoppiamento nell'albero in parole, con i due pezzi: «Piastra base su Telaio» (il codice M1 resta interno).
# Prima «M1: faccia su faccia — Piastra bas…», con il codice e tagliato a metà. «a» è il pezzo fermo, «b» quello che si muove.
# 04/11: forme che vanno bene sia al maschile sia al femminile («Piastra in parallelo con Telaio», non «Piastra parallelo
# a…»; «in blocco con», non «bloccato su»); i due «in mezzo» di Appoggia dicono quale coppia di lati (sinistra/destra).
_FRASI_MATE = {'faccia': '{b} su {a}', 'asse': '{b} in asse con {a}', 'distanza': '{b} a distanza da {a}',
               'parallelo': '{b} in parallelo con {a}', 'perpendicolare': '{b} a squadra con {a}', 'angolo': '{b} ad angolo con {a}',
               'tangente': '{b} tangente a {a}', 'centra': '{b} in mezzo a {a}', 'blocca': '{b} in blocco con {a}',
               'spigolo': '{b} spigolo su spigolo con {a}', 'spigolo_faccia': '{b} con lo spigolo su {a}',
               'cono': '{b} cono su cono con {a}', 'testa': '{b} di testa con {a} (a cornice)',
               'cerniera': '{b} in cerniera su {a}', 'guida': '{b} scorre su {a}', 'perno': '{b} sul perno di {a}'}


def _frase_mate(m: dict, nomi: dict) -> str:
    a, b = nomi.get(m['a']['inst'], '?'), nomi.get(m['b']['inst'], '?')
    t = m['type']
    off = (m.get('offset') or 0) * (m.get('segno') or 1)
    if t == 'faccia' and m.get('flip'):
        frase = f'{b} a filo di {a}'
    elif t == 'distanza' and m.get('lato'):            # da «Appoggia»: a quanto dal bordo
        frase = f'{b} a {fmt_mm(off)} mm dal bordo di {a} ({m["lato"]})'
    elif t == 'distanza':
        frase = f'{b} a {fmt_mm(off)} mm da {a}'
    elif t == 'angolo':
        frase = f'{b} a {fmt_mm(round(m.get("angle") or 0, 2))}° con {a}'
    else:
        frase = _FRASI_MATE.get(t, '{b} con {a}').format(a=a, b=b)
        if t == 'centra' and m.get('lato'):
            frase += f' ({m["lato"]})'
        if t in ('faccia', 'tangente', 'centra') and off:
            frase += f', distanza {fmt_mm(off)} mm'
    return frase + (' (sospeso)' if m.get('off') else '')
