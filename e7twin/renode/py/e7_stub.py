# Périphérique Python Renode de E7 Twin (agent 04).
# Chargé via `script:` inline généré par e7twin/renode/stubs.py, qui définit avant d'exécuter ce fichier :
#   KIND  : 'regfile' | 'counter' | 'uartdw' | 'hwsem'
#   BLOCK : nom du bloc (clé du modèle de carte)
#   READY : {offset: masque OR-é en lecture}  (bits "ready/locked" que le matériel lèverait seul)
#   FIXED : {offset: valeur} registres RO à valeur constante (regfile ; ex. CDC_HW_VER / CDC_LCNT)
#   FREQ, ROLE : pour KIND == 'counter' (ROLE 'control' | 'read')
# Politique « pas de zéro silencieux » : le 1er accès (lecture ou écriture) à chaque offset est
# journalisé en WARNING, avec le PC du cœur ; la lecture renvoie la dernière valeur écrite.
# FIDELITE.md : tous ces blocs sont des approximations (aucun effet de bord matériel).

if request.IsInit:
    _regs = {}
    _seen = set()
    _sem = {'owner': None, 'count': 0}
else:
    off = request.Offset
    if KIND == 'counter':
        us = self.GetMachine().LocalTimeSource.ElapsedVirtualTime.TotalMicroseconds
        ticks = int(us * FREQ / 1000000.0)
        # contrôle : CNTCR(0) CNTSR(4) CNTCVL(8) CNTCVH(0xC) ; lecture : CNTCVL(0) CNTCVH(4)
        base = 8 if ROLE == 'control' else 0
        if request.IsRead:
            if off == base:
                request.Value = ticks & 0xFFFFFFFF
            elif off == base + 4:
                request.Value = (ticks >> 32) & 0xFFFFFFFF
            elif ROLE == 'control' and off == 4:
                request.Value = (_regs.get(0, 0) & 1)       # CNTSR : reflète CNTCR.EN (approx.)
            else:
                request.Value = _regs.get(off, 0)
        else:
            _regs[off] = request.Value
    elif KIND == 'hwsem':
        # HWSEM Alif (hwsem.h) : REQ(0) ecrire un master_id = demande ; lire = proprietaire courant (0 si libre) ;
        # REL(4) lire = compteur de prises ; ecrire master_id = relache ; RST(8) ecrire 1 = remise a zero.
        # Approximation : le compteur croit a chaque REQ du proprietaire (recursif) ; pas d'arbitrage entre
        # cœurs au-dela de « le 1er arrive est proprietaire » (le vrai HWSEM n'est pas documente ici : FIDELITE.md).
        if request.IsRead:
            if off == 0:
                request.Value = _sem['owner'] if _sem['owner'] is not None else 0
            elif off == 4:
                request.Value = _sem['count']
            else:
                request.Value = 0
        else:
            v = request.Value
            if off == 0:
                if _sem['owner'] is None:
                    _sem['owner'] = v
                    _sem['count'] = 1
                elif _sem['owner'] == v:
                    _sem['count'] += 1
            elif off == 4:
                if _sem['owner'] == v:
                    _sem['count'] -= 1
                    if _sem['count'] <= 0:
                        _sem['owner'] = None
                        _sem['count'] = 0
            elif off == 8 and (v & 1):
                _sem['owner'] = None
                _sem['count'] = 0
    elif KIND == 'uartdw':
        # registres DesignWare APB UART au-dela du NS16550 de Renode (offset absolu = WINDOW + offset)
        a = WINDOW + off
        key = (request.IsRead, a)
        if key not in _seen:
            _seen.add(key)
            self.WarningLog("registre DW UART approxime (stub %s) : %s offset 0x%X" % (
                BLOCK, "lecture" if request.IsRead else "ecriture", a))
        if request.IsRead:
            if a == 0x7C:      # USR : TFNF (bit1) | TFE (bit2) ; BUSY=0 ; RX non modelise (RFNE=0)
                request.Value = 0x06
            else:              # TFL, RFL (0 = FIFO vides), le reste : derniere valeur ecrite
                request.Value = _regs.get(a, 0)
        else:
            _regs[a] = request.Value
    else:
        key = (request.IsRead, off)
        if key not in _seen:
            _seen.add(key)
            self.WarningLog("accès non modélisé (stub %s) : %s offset 0x%X%s" % (
                BLOCK, "lecture" if request.IsRead else "écriture", off,
                "" if request.IsRead else " valeur 0x%X" % request.Value))
        if request.IsRead:
            # FIXED : registres en lecture seule (valeur constante, écritures ignorées à la lecture)
            request.Value = FIXED[off] if off in FIXED else (_regs.get(off, 0) | READY.get(off, 0))
        else:
            _regs[off] = request.Value
