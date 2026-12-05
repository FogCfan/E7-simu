# CPI (interface camera) d'Alif — E7 Twin (agent 04), IronPython 2.7 (Renode 1.17).
# Charge comme e7_stub.py via un script genere par e7twin/renode/stubs.py qui definit avant ce fichier :
#   BLOCK, NVICS, IRQ_NUMBER : nom du bloc, NVIC locaux a piloter, ligne (345 = CAM_IRQ)
#   IMAGE  : chemin d'un fichier [largeur u32 BE][hauteur u32 BE][octets gris] ecrit par l'hote (relu si sa date change ;
#            absent : gris uni 0x80)
#   BPP    : octets par pixel ecrits dans le frame buffer (1 : RAW8 suppose, non source — voir FIDELITE.md)
# Modele : a l'ecriture de CAM_CTRL avec START, le « capteur » ecrit d'un coup une trame complete a l'adresse
# CAM_FRAME_ADDR (taille = largeur CAM_VIDEO_FCFG[13:0] x (lignes CAM_VIDEO_FCFG[27:16] + 1) x BPP), puis leve
# CAM_INTR.STOP (snapshot) ou VSYNC (video). Pas de temps de trame, pas de HSYNC/FIFO, pas de port ISP.
# Les registres non modelises sont journalises une fois (pas de zero silencieux).

O_CTRL, O_INTR, O_INTR_ENA, O_FCFG, O_FRAME_ADDR = 0x00, 0x04, 0x08, 0x28, 0x30
C_START, C_SNAPSHOT = 1 << 0, 1 << 4
I_STOP, I_VSYNC = 1 << 0, 1 << 16


def frame_bytes(fcfg, bpp):
    width, rows = fcfg & 0x3FFF, ((fcfg >> 16) & 0xFFF) + 1
    return int(width), int(rows), int(width * rows * bpp)


def make_frame(width, rows, bpp, image):
    """Trame de width*rows*bpp octets : gris uni 0x80, ou `image` = (w, h, octets) re-echantillonne (plus proche voisin)."""
    n = int(width * rows * bpp)
    if not image:
        return bytearray([0x80] * n)    # IronPython 2.7 : pas de bytearray * long
    iw, ih, data = image
    out = bytearray(n)
    for y in range(rows):
        sy = y * ih // rows
        for x in range(width):
            v = data[sy * iw + x * iw // width]
            o = (y * width + x) * bpp
            for k in range(bpp):
                out[o + k] = v
    return out


class Cpi(object):
    def __init__(self, bpp, image, write_mem, warn=None, reload=None):
        # reload() -> None (inchange / illisible) ou nouvelle image (w, h, octets) : appele a chaque capture
        self.bpp, self.image, self.write_mem, self.warn, self.reload = bpp, image, write_mem, warn, reload
        self.regs = {}
        self.intr = 0
        self.frames = 0
        self.last = None                  # (adresse, largeur, lignes) de la derniere trame ecrite (tests)
        self._seen = set()
        self._cache = None

    def level(self):
        return (self.intr & self.regs.get(O_INTR_ENA, 0)) != 0

    def read(self, off):
        if off == O_INTR:
            return self.intr
        if off == O_CTRL:
            return self.regs.get(O_CTRL, 0) & ~(1 << 2)      # BUSY = 0 : la capture est instantanee
        if off not in self.regs:
            self._note(True, off)
        return self.regs.get(off, 0)

    def write(self, off, v):
        if off == O_INTR:
            self.intr &= ~v                                  # ecriture de 1 = acquittement (suppose, non source)
            return
        self.regs[off] = v
        if off == O_CTRL:
            if v & C_START:
                self._capture(bool(v & C_SNAPSHOT))
        elif off not in (O_INTR_ENA, 0x10, 0x14, O_FCFG, 0x2C, O_FRAME_ADDR):
            self._note(False, off)

    def _capture(self, snapshot):
        addr = self.regs.get(O_FRAME_ADDR, 0) & 0xFFFFFFF8
        width, rows, n = frame_bytes(self.regs.get(O_FCFG, 0), self.bpp)
        if not addr or n == 0:
            self._note(False, O_CTRL)
            return
        if self.reload:
            try:
                new = self.reload()
            except Exception as e:
                new = None                    # lecture impossible / tronquee : on garde l'image precedente
                self._note_msg("image camera illisible, image precedente conservee : %s" % e)
            if new is not None:
                self.image = new
        c = self._cache      # trame re-echantillonnee mise en cache : meme image + meme geometrie = memes octets
        if c is None or c[0] is not self.image or c[1:4] != (width, rows, self.bpp):
            c = self._cache = (self.image, width, rows, self.bpp, make_frame(width, rows, self.bpp, self.image))
        self.write_mem(addr, c[4])
        self.frames += 1
        self.last = (addr, width, rows)
        self.intr |= (I_STOP if snapshot else I_VSYNC)

    def _note_msg(self, msg):
        if self.warn and msg not in self._seen:
            self._seen.add(msg)
            self.warn(msg)

    def _note(self, is_read, off):
        if (is_read, off) not in self._seen:
            self._seen.add((is_read, off))
            if self.warn:
                self.warn("registre CPI non modelise (stub %s) : %s offset 0x%X" % (
                    BLOCK, "lecture" if is_read else "ecriture", off))


def parse_image(raw):
    """[w u32 BE][h u32 BE][octets] -> (w, h, octets) ; ValueError si tronque."""
    raw = bytearray(raw)
    if len(raw) < 8:
        raise ValueError("fichier trop court")
    w = (raw[0] << 24) | (raw[1] << 16) | (raw[2] << 8) | raw[3]
    h = (raw[4] << 24) | (raw[5] << 16) | (raw[6] << 8) | raw[7]
    if w <= 0 or h <= 0 or len(raw) - 8 != w * h:
        raise ValueError("fichier tronque (%d octets pour %dx%d)" % (len(raw) - 8, w, h))
    return (w, h, raw[8:])


class ImageFile(object):
    """Suit un fichier de trame : `poll()` renvoie une nouvelle image si la date de modification a change."""
    def __init__(self, path, mtime=None, read=None):
        self.path, self.stamp, self._mtime = path, None, mtime
        self._read = read

    def poll(self):
        if not self.path:
            return None
        st = self._mtime(self.path)
        if st is None or st == self.stamp:
            return None
        img = parse_image(self._read(self.path))     # leve si tronque : stamp inchange, on reessaiera
        self.stamp = st
        return img


def _file_io():
    import clr
    clr.AddReference('System')
    from System.IO import File

    def mtime(path):
        return File.GetLastWriteTimeUtc(path).Ticks if File.Exists(path) else None
    return mtime, lambda path: File.ReadAllBytes(path)


try:
    _ = request
except NameError:
    request = None       # import hors Renode (tests unitaires) : seules les classes/fonctions sont utilisees

if request is not None:
    if request.IsInit:
        import clr
        clr.AddReference('System')
        from System import Array, Byte

        def _wm(addr, data):
            self.GetMachine().SystemBus.WriteBytes(Array[Byte](data), addr)

        _mt, _rd = _file_io()
        _imgf = ImageFile(IMAGE, _mt, _rd)
        try:
            _img0 = _imgf.poll()
        except Exception:
            _img0 = None
        _dev = Cpi(BPP, _img0, _wm, lambda m: self.WarningLog(m), _imgf.poll)
        _irq_state = [False]
    else:
        if request.IsRead:
            request.Value = _dev.read(request.Offset)
        else:
            _dev.write(request.Offset, request.Value)
        _lvl = _dev.level()
        if _lvl != _irq_state[0]:
            _irq_state[0] = _lvl
            for _n in NVICS:
                self.GetMachine()['sysbus.' + _n].OnGPIO(IRQ_NUMBER, _lvl)
