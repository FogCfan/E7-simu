# Ethos-U55 de E7 Twin (agent 08) — périphérique Python Renode (IronPython 2.7). NON VERIFIE sous Renode (T1, pas encore branché).
# Chargé comme e7_stub.py via un `script:` inline qui définit avant ce fichier :
#   NPU_CONFIG : registre CONFIG (0x3008 = U55-256 / HP ; 0x2008 = U55-128 / HE — à confirmer, voir E7_FAITS.md)
#   NPU_ID     : registre ID (0x10066001)
#   WORKER_PORT: port TCP local du worker (e7twin.npu_exec.worker, voir WorkerClient.start)
#   MEMS       : [(debut, fin)] des mémoires globales (MRAM, SRAM...) : borne la taille des régions lues
#   ARENA_MAX  : taille maximale lue pour la région 1 (arena TFLM, 2 Mio sur le SDK AIDGE)
#   NPU_CORE   : cœur propriétaire ('m55_hp' / 'm55_he'), pour le journal NPU_JOB
#   NVIC, IRQ_NUMBER : nom du NVIC local (ex. 'nvic_hp') et ligne (55) ; OnGPIO comme e7_mhu.py
# Protocole : texte en lignes, trame = longueur uint32 grand-boutiste (voir e7twin/npu_exec/worker.py).
# Approximation : le job s'exécute de façon synchrone dans l'écriture de CMD ; STATUS/IRQ montent tout de suite
# (le délai virtuel issu des cycles est la tâche T4). Les cycles renvoyés alimentent PMCCNTR.

import clr
clr.AddReference('System')
from System import Array, Byte, Convert
from System.Net.Sockets import TcpClient
from System.Text import Encoding

OFF_ID, OFF_STATUS, OFF_CMD, OFF_RESET = 0x00, 0x04, 0x08, 0x0C
OFF_QBASE, OFF_QBASE_HI, OFF_QREAD, OFF_QCONFIG, OFF_QSIZE = 0x10, 0x14, 0x18, 0x1C, 0x20
OFF_PROT, OFF_CONFIG = 0x24, 0x28
OFF_BASEP = 0x80          # BASEP0-7 : 64 bits chacun, pas de 8
OFF_PMCCNTR_LO, OFF_PMCCNTR_HI = 0x1A0, 0x1A4   # ethosu55_interface.h : NPU_REG_PMCCNTR / _HI

ST_IRQ_RAISED, ST_PARSE_ERR, ST_CMD_END = 1 << 1, 1 << 4, 1 << 5


def _sendframe(stream, text):
    b = Encoding.UTF8.GetBytes(text)
    n = b.Length
    hdr = Array[Byte]([(n >> 24) & 255, (n >> 16) & 255, (n >> 8) & 255, n & 255])
    stream.Write(hdr, 0, 4)
    stream.Write(b, 0, n)
    stream.Flush()


def _readn(stream, n):
    buf = Array.CreateInstance(Byte, n)
    got = 0
    while got < n:
        r = stream.Read(buf, got, n - got)
        if r <= 0:
            raise Exception('worker : connexion fermee')
        got += r
    return buf


def _recvframe(stream):
    h = _readn(stream, 4)
    n = (h[0] << 24) | (h[1] << 16) | (h[2] << 8) | h[3]
    return Encoding.UTF8.GetString(_readn(stream, n))


def _read_mem(addr, size):
    return self.GetMachine().SystemBus.ReadBytes(addr, size)


def _write_mem(addr, data):
    self.GetMachine().SystemBus.WriteBytes(data, addr)


def _regions(base):
    # region 0 = poids (RO) : de BASEP0 a la fin de sa memoire ; region 1 = arena (RW) : ARENA_MAX borne par la memoire
    out = []
    for (i, ro) in ((0, True), (1, False)):
        b = base[i]
        end = [e for (s0, e) in MEMS if s0 <= b < e]
        if not end:
            raise Exception('BASEP%d = 0x%X hors de toute memoire' % (i, b))
        size = end[0] - b
        out.append((i, size if ro else min(size, ARENA_MAX), ro))
    return out


def _now_us():
    return int(self.GetMachine().LocalTimeSource.ElapsedVirtualTime.TotalMicroseconds)


def _irq(level):
    self.GetMachine()['sysbus.' + NVIC].OnGPIO(IRQ_NUMBER, level)


def _call(text):
    if _net['stream'] is None:
        c = TcpClient('127.0.0.1', WORKER_PORT)
        _net['client'], _net['stream'] = c, c.GetStream()
    try:
        _sendframe(_net['stream'], text)
        return _recvframe(_net['stream'])
    except Exception:
        _net['stream'] = None          # reconnexion au job suivant (le worker est relance par la session)
        raise


def _run_job():
    base = [(_regs.get(OFF_BASEP + 8 * i, 0) & 0xFFFFFFFF) | ((_regs.get(OFF_BASEP + 8 * i + 4, 0) & 0xFFFFFFFF) << 32)
            for i in range(8)]
    qbase = (_regs.get(OFF_QBASE, 0) & 0xFFFFFFFF) | ((_regs.get(OFF_QBASE_HI, 0) & 0xFFFFFFFF) << 32)
    cms = _read_mem(qbase, _regs.get(OFF_QSIZE, 0))
    head = ['RUN', 'CONFIG %d' % NPU_CONFIG, 'CMS ' + Convert.ToBase64String(cms)]
    head += ['BASEP %d %x' % (i, b) for i, b in enumerate(base)]
    body = []
    for (i, size, ro) in _regions(base):
        if ro:
            body.append('RO %d %d' % (i, size))
        else:
            body.append('RW %d %d %s' % (i, size, Convert.ToBase64String(_read_mem(base[i], size))))
    resp = _call('\n'.join(head + body))
    if resp == 'NEED RO':
        body += ['RODATA %d %s' % (i, Convert.ToBase64String(_read_mem(base[i], size))) for (i, size, ro) in _regions(base) if ro]
        resp = _call('\n'.join(head + body))
    lines = resp.split('\n')
    if not lines[0].startswith('OK '):
        self.ErrorLog('Ethos-U55 : job refuse par le worker : %s' % lines[0])
        return False, 0, 0, 0.0
    for ln in lines[1:]:
        _, a, b = ln.split(' ')
        _write_mem(int(a, 16), Convert.FromBase64String(b))
    f = lines[0].split(' ')
    return True, int(f[1]), (int(f[2]) if len(f) > 2 else 0), (float(f[3]) if len(f) > 3 else 0.0)


if request.IsInit:
    _regs = {OFF_QREAD: 0}
    _net = {'client': None, 'stream': None}
    _st = {'status': 0, 'cycles': 0}
else:
    off = request.Offset
    if request.IsRead:
        if off == OFF_ID:
            request.Value = NPU_ID
        elif off == OFF_STATUS:
            request.Value = _st['status']
        elif off == OFF_CONFIG:
            request.Value = NPU_CONFIG
        elif off == OFF_QREAD:
            request.Value = _regs.get(OFF_QSIZE, 0) if (_st['status'] & ST_CMD_END) else 0
        elif off == OFF_PROT:
            request.Value = _regs.get(OFF_RESET, 0) & 3
        elif off == OFF_PMCCNTR_LO:
            request.Value = _st['cycles'] & 0xFFFFFFFF
        elif off == OFF_PMCCNTR_HI:
            request.Value = (_st['cycles'] >> 32) & 0xFFFFFFFF
        else:
            request.Value = _regs.get(off, 0)
    else:
        v = request.Value
        if off == OFF_CMD:
            if v & 0x2:                       # clear_irq
                _st['status'] &= ~ST_IRQ_RAISED
                _irq(False)
            if v & 0x1:                       # transition_to_running : lance le job
                t_start = _now_us()
                try:
                    ok, cyc, nops, rms = _run_job()
                except Exception as e:
                    self.ErrorLog('Ethos-U55 : echec du job (%s)' % e)
                    ok, cyc, nops, rms = False, 0, 0, 0.0
                # journal relu par e7twin.sim (NPU_JOB) ; t_end = IRQ de fin (le job est synchrone : temps virtuel nul)
                self.InfoLog('NPU_JOB core=%s t_start_us=%d t_end_us=%d ok=%d ops=%d real_ms=%.1f cycles=%d' % (
                    NPU_CORE, t_start, _now_us(), 1 if ok else 0, nops, rms, cyc))
                _st['cycles'] += cyc
                if ok:
                    _st['status'] = ST_IRQ_RAISED | ST_CMD_END
                else:
                    _st['status'] = ST_IRQ_RAISED | ST_PARSE_ERR   # erreur visible du firmware, jamais un succes silencieux
                _irq(True)
        elif off == OFF_RESET:
            _regs[off] = v
            _st['status'] &= ~(1 << 3)        # reset_status = 0 immediatement
        elif off in (OFF_ID, OFF_STATUS, OFF_CONFIG):
            pass                              # RO
        else:
            _regs[off] = v
