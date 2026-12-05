# I2C DesignWare (maitre) + capteur esclave simule — E7 Twin (agent 04), IronPython 2.7 (Renode 1.17).
# Charge comme e7_stub.py via un script genere par e7twin/renode/stubs.py qui definit avant ce fichier :
#   BLOCK       : nom du bloc ('i2c1')
#   SLAVES      : {adresse 7 bits: 'sensor'} ; toute autre adresse recoit un NACK (TX_ABRT, source 7B_ADDR_NOACK)
#   SENSOR_REGS : {adresse de registre 16 bits: octet} contenu initial du capteur (ex. chip ID ARX3A0 0x3000 = 0x0353)
#   NVICS, IRQ_NUMBER : noms des NVIC locaux a piloter (ex. ['nvic_hp']) et ligne (133)
# Modele : pas de temps de bus (le transfert est instantane), FIFO TX toujours vide, FIFO RX = octets lus.
# Protocole capteur : registres 16 bits adresses sur 16 bits (grand-boutiste), auto-incrementes ; ecriture =
# [adresse hi, lo, donnees...] ; lecture = ecriture de l'adresse (sans STOP) puis commandes READ.
# Approximation (FIDELITE.md) : pas d'horloge SCL, pas d'arbitrage, pas de DMA, mode esclave non modelise,
# le capteur est un « magasin d'octets » : aucune de ses fonctions (exposition, streaming) n'est emulee.

I_RX_UNDER, I_RX_FULL, I_TX_EMPTY, I_TX_ABRT, I_STOP_DET = 1 << 0, 1 << 2, 1 << 4, 1 << 6, 1 << 9
O_CON, O_TAR, O_DATA, O_INTR_STAT, O_INTR_MASK, O_RAW, O_RX_TL, O_TX_TL = 0x00, 0x04, 0x10, 0x2C, 0x30, 0x34, 0x38, 0x3C
O_CLR_INTR, O_CLR_RX_UNDER, O_CLR_TX_ABRT, O_CLR_STOP_DET = 0x40, 0x44, 0x54, 0x60
O_ENABLE, O_STATUS, O_TXFLR, O_RXFLR, O_ABRT_SRC, O_ENABLE_STATUS = 0x6C, 0x70, 0x74, 0x78, 0x80, 0x9C
CMD_READ, CMD_STOP = 1 << 8, 1 << 9


class DwI2c(object):
    def __init__(self, slaves, sensor_regs, warn=None):
        self.slaves = dict(slaves)
        self.mem = dict(sensor_regs)      # octet par adresse de registre capteur
        self.regs = {}                    # registres ecrits (relus tels quels)
        self.rx = []
        self.raw_latched = 0              # bits latches : STOP_DET, TX_ABRT, RX_UNDER
        self.abrt_src = 0
        self.wbuf = []                    # octets ecrits depuis le dernier START
        self.ptr = 0                      # pointeur de registre capteur
        self.pending_write = False
        self.nak = False
        self.log = []                     # [(tar, 'w'|'r', adresse_registre, n_octets)] pour les tests
        self.warn = warn
        self._seen = set()

    # --- helpers -----------------------------------------------------------------------------------------
    def enabled(self):
        return bool(self.regs.get(O_ENABLE, 0) & 1)

    def _flush_write(self):
        """Termine l'ecriture en cours : [adresse hi, lo, donnees...] -> pointeur + ecritures de registres."""
        w, self.wbuf = self.wbuf, []
        if len(w) >= 2:
            self.ptr = ((w[0] & 0xFF) << 8) | (w[1] & 0xFF)
            data = w[2:]
            for i, b in enumerate(data):
                self.mem[(self.ptr + i) & 0xFFFF] = b & 0xFF
            if data:
                self.log.append((self.regs.get(O_TAR, 0) & 0x3FF, 'w', self.ptr, len(data)))
                self.ptr = (self.ptr + len(data)) & 0xFFFF
        self.pending_write = False

    def raw(self):
        r = self.raw_latched
        if self.enabled():
            r |= I_TX_EMPTY                                    # FIFO TX toujours vide (transfert instantane)
        if len(self.rx) > (self.regs.get(O_RX_TL, 0) & 0xFF):  # RX_FULL : niveau > seuil (RX_TL + 1 entrees)
            r |= I_RX_FULL
        return r

    def intr_stat(self):
        return self.raw() & self.regs.get(O_INTR_MASK, 0)

    # --- acces registres ---------------------------------------------------------------------------------
    def read(self, off):
        if off == O_DATA:
            if self.rx:
                return self.rx.pop(0)
            self.raw_latched |= I_RX_UNDER
            return 0
        if off == O_RAW:
            return self.raw()
        if off == O_INTR_STAT:
            return self.intr_stat()
        if off == O_STATUS:
            # TFNF (bit1) | TFE (bit2) toujours ; RFNE (bit3) si octets a lire ; ACTIVITY/MASTER_ACT = 0 (instantane)
            return 0x06 | (0x08 if self.rx else 0)
        if off == O_TXFLR:
            return 0
        if off == O_RXFLR:
            return len(self.rx)
        if off == O_ENABLE_STATUS:
            return self.regs.get(O_ENABLE, 0) & 1             # IC_EN recopie IC_ENABLE (pas de latence modelisee)
        if off == O_ABRT_SRC:
            return self.abrt_src
        if O_CLR_INTR <= off <= 0x68 and off % 4 == 0:        # CLR_* : lire efface (renvoie 0)
            if off == O_CLR_INTR:
                self.raw_latched = 0
                self.abrt_src = 0
                self.nak = False
            elif off == O_CLR_TX_ABRT:
                self.raw_latched &= ~I_TX_ABRT
                self.abrt_src = 0
                self.nak = False
            elif off == O_CLR_STOP_DET:
                self.raw_latched &= ~I_STOP_DET
            elif off == O_CLR_RX_UNDER:
                self.raw_latched &= ~I_RX_UNDER
            return 0
        self._note(True, off)
        return self.regs.get(off, 0)

    def write(self, off, v):
        if off == O_DATA:
            self._data_cmd(v)
            return
        if off == O_ENABLE and not (v & 1):
            self._flush_write()
            self.rx = []
        if off in (O_RAW, O_INTR_STAT, O_STATUS, O_TXFLR, O_RXFLR, O_ENABLE_STATUS, O_ABRT_SRC):
            return                                             # registres en lecture seule
        self.regs[off] = v
        if off not in (O_CON, O_TAR, O_INTR_MASK, O_RX_TL, O_TX_TL, O_ENABLE):
            self._note(False, off)

    def _data_cmd(self, v):
        if not self.enabled():
            return
        tar = self.regs.get(O_TAR, 0) & 0x3FF
        if self.nak:                                           # apres TX_ABRT le FIFO TX est vide : commandes ignorees
            return
        if tar not in self.slaves:
            self.nak = True
            self.wbuf = []
            self.raw_latched |= I_TX_ABRT
            self.abrt_src = 1                                   # ABRT_7B_ADDR_NOACK
            return
        if v & CMD_READ:
            if self.wbuf:
                self._flush_write()                             # adresse de registre puis restart + lecture
            b = self.mem.get(self.ptr, 0)
            self.rx.append(b)
            self.ptr = (self.ptr + 1) & 0xFFFF
            self.log.append((tar, 'r', (self.ptr - 1) & 0xFFFF, 1))
        else:
            self.wbuf.append(v & 0xFF)
            self.pending_write = True
        if v & CMD_STOP:
            if self.wbuf:
                self._flush_write()
            self.raw_latched |= I_STOP_DET

    def _note(self, is_read, off):
        key = (is_read, off)
        if key not in self._seen:
            self._seen.add(key)
            if self.warn:
                self.warn("registre I2C non modelise (stub %s) : %s offset 0x%X" % (
                    BLOCK, "lecture" if is_read else "ecriture", off))


try:
    _ = request
except NameError:
    request = None       # import hors Renode (tests unitaires) : seule la classe est utilisee

if request is not None:
    if request.IsInit:
        _dev = DwI2c(SLAVES, SENSOR_REGS, lambda m: self.WarningLog(m))
        _irq_state = [False]
    else:
        if request.IsRead:
            request.Value = _dev.read(request.Offset)
        else:
            _dev.write(request.Offset, request.Value)
        _lvl = _dev.intr_stat() != 0
        if _lvl != _irq_state[0]:
            _irq_state[0] = _lvl
            for _n in NVICS:
                self.GetMachine()['sysbus.' + _n].OnGPIO(IRQ_NUMBER, _lvl)
