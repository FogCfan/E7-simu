"""Command stream Ethos-U55 : payload « COP1 », décodage des commandes, état des registres.

Format (docs/SPIKE_NPU.md §2.4, `ethos_u55_regs.py` de Vela) : mots de 32 bits ;
bits 0-9 = opcode, bit 14 = commande `cmd1` (suivie d'un mot de charge utile),
bits 16-31 = paramètre. Les `NPU_SET_*` mémorisent l'état ; les `NPU_OP_*` déclenchent
une opération avec l'état courant. Les tables ci-dessous sont copiées de Vela 5.2
(ethos_u55_regs.py) pour ne pas dépendre de Vela à l'exécution.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Iterator

COP_FOURCC = 0x31504F43  # "COP1"

CMD0 = {
    0x000: "OP_STOP", 0x001: "OP_IRQ", 0x002: "OP_CONV", 0x003: "OP_DEPTHWISE", 0x005: "OP_POOL", 0x006:
    "OP_ELEMENTWISE", 0x010: "OP_DMA_START", 0x011: "OP_DMA_WAIT", 0x012: "OP_KERNEL_WAIT", 0x013:
    "OP_PMU_MASK", 0x100: "SET_IFM_PAD_TOP", 0x101: "SET_IFM_PAD_LEFT", 0x102: "SET_IFM_PAD_RIGHT", 0x103:
    "SET_IFM_PAD_BOTTOM", 0x104: "SET_IFM_DEPTH_M1", 0x105: "SET_IFM_PRECISION", 0x107: "SET_IFM_UPSCALE",
    0x109: "SET_IFM_ZERO_POINT", 0x10a: "SET_IFM_WIDTH0_M1", 0x10b: "SET_IFM_HEIGHT0_M1", 0x10c:
    "SET_IFM_HEIGHT1_M1", 0x10d: "SET_IFM_IB_END", 0x10f: "SET_IFM_REGION", 0x111: "SET_OFM_WIDTH_M1", 0x112:
    "SET_OFM_HEIGHT_M1", 0x113: "SET_OFM_DEPTH_M1", 0x114: "SET_OFM_PRECISION", 0x115: "SET_OFM_BLK_WIDTH_M1",
    0x116: "SET_OFM_BLK_HEIGHT_M1", 0x117: "SET_OFM_BLK_DEPTH_M1", 0x118: "SET_OFM_ZERO_POINT", 0x11a:
    "SET_OFM_WIDTH0_M1", 0x11b: "SET_OFM_HEIGHT0_M1", 0x11c: "SET_OFM_HEIGHT1_M1", 0x11f: "SET_OFM_REGION",
    0x120: "SET_KERNEL_WIDTH_M1", 0x121: "SET_KERNEL_HEIGHT_M1", 0x122: "SET_KERNEL_STRIDE", 0x123:
    "SET_PARALLEL_MODE", 0x124: "SET_ACC_FORMAT", 0x125: "SET_ACTIVATION", 0x126: "SET_ACTIVATION_MIN", 0x127:
    "SET_ACTIVATION_MAX", 0x128: "SET_WEIGHT_REGION", 0x129: "SET_SCALE_REGION", 0x12d: "SET_AB_START", 0x12f:
    "SET_BLOCKDEP", 0x130: "SET_DMA0_SRC_REGION", 0x131: "SET_DMA0_DST_REGION", 0x132: "SET_DMA0_SIZE0",
    0x133: "SET_DMA0_SIZE1", 0x180: "SET_IFM2_BROADCAST", 0x181: "SET_IFM2_SCALAR", 0x185:
    "SET_IFM2_PRECISION", 0x189: "SET_IFM2_ZERO_POINT", 0x18a: "SET_IFM2_WIDTH0_M1", 0x18b:
    "SET_IFM2_HEIGHT0_M1", 0x18c: "SET_IFM2_HEIGHT1_M1", 0x18d: "SET_IFM2_IB_START", 0x18f: "SET_IFM2_REGION",
}

CMD1 = {
    0x000: "SET_IFM_BASE0", 0x001: "SET_IFM_BASE1", 0x002: "SET_IFM_BASE2", 0x003: "SET_IFM_BASE3", 0x004:
    "SET_IFM_STRIDE_X", 0x005: "SET_IFM_STRIDE_Y", 0x006: "SET_IFM_STRIDE_C", 0x010: "SET_OFM_BASE0", 0x011:
    "SET_OFM_BASE1", 0x012: "SET_OFM_BASE2", 0x013: "SET_OFM_BASE3", 0x014: "SET_OFM_STRIDE_X", 0x015:
    "SET_OFM_STRIDE_Y", 0x016: "SET_OFM_STRIDE_C", 0x020: "SET_WEIGHT_BASE", 0x021: "SET_WEIGHT_LENGTH",
    0x022: "SET_SCALE_BASE", 0x023: "SET_SCALE_LENGTH", 0x024: "SET_OFM_SCALE", 0x025: "SET_OPA_SCALE", 0x026:
    "SET_OPB_SCALE", 0x030: "SET_DMA0_SRC", 0x031: "SET_DMA0_DST", 0x032: "SET_DMA0_LEN", 0x033:
    "SET_DMA0_SKIP0", 0x034: "SET_DMA0_SKIP1", 0x080: "SET_IFM2_BASE0", 0x081: "SET_IFM2_BASE1", 0x082:
    "SET_IFM2_BASE2", 0x083: "SET_IFM2_BASE3", 0x084: "SET_IFM2_STRIDE_X", 0x085: "SET_IFM2_STRIDE_Y", 0x086:
    "SET_IFM2_STRIDE_C", 0x090: "SET_WEIGHT1_BASE", 0x091: "SET_WEIGHT1_LENGTH", 0x092: "SET_SCALE1_BASE",
    0x093: "SET_SCALE1_LENGTH",
}


class CmsError(ValueError):
    pass


@dataclass
class Cop:
    """Payload du tenseur ethos-u (premier entrée de l'opérateur custom)."""
    config: int | None = None
    id: int | None = None
    cms: tuple[int, ...] = ()


def parse_cop(payload: bytes) -> Cop:
    if len(payload) % 4:
        raise CmsError("payload COP1 : taille non multiple de 4")
    words = struct.unpack(f"<{len(payload) // 4}I", payload)
    if not words or words[0] != COP_FOURCC:
        raise CmsError("FourCC COP1 absent")
    cop, i = Cop(), 1
    while i < len(words):
        w = words[i]
        action, reserved, data = w & 0xFF, (w >> 8) & 0xFF, w >> 16
        if action == 1:  # OPTIMIZER_CONFIG : mot d'action, CONFIG, ID
            cop.config, cop.id = words[i + 1], words[i + 2]
            i += 3
        elif action == 2:  # COMMAND_STREAM : longueur sur 24 bits
            n = (reserved << 16) | data
            cop.cms = tuple(words[i + 1:i + 1 + n])
            if len(cop.cms) != n:
                raise CmsError("command stream tronquée")
            i += 1 + n
        elif action == 5:  # NOP
            i += 1
        else:
            raise CmsError(f"action de driver inconnue {action}")
    if not cop.cms:
        raise CmsError("pas de command stream dans le payload")
    return cop


@dataclass
class OpContext:
    """Une opération `NPU_OP_*` avec l'état des registres au moment du lancement."""
    name: str                 # ex. "OP_CONV"
    param: int                # paramètre du NPU_OP (mode pool/élémentaire, indice de wait…)
    r0: dict[str, int] = field(default_factory=dict)   # NPU_SET_* sur 16 bits
    r1: dict[str, int] = field(default_factory=dict)   # NPU_SET_* sur 48 bits (param<<32 | charge utile)

    def p(self, name: str, default: int = 0) -> int:
        """Paramètre 16 bits d'un `NPU_SET_*` (cmd0)."""
        return self.r0.get(name, default)

    def a(self, name: str, default: int = 0) -> int:
        """Valeur 48 bits d'un `NPU_SET_*` (cmd1)."""
        return self.r1.get(name, default)


def iter_ops(cms) -> Iterator[OpContext]:
    """Parcourt la command stream et rend chaque `NPU_OP_*` avec un instantané de l'état."""
    r0: dict[str, int] = {}
    r1: dict[str, int] = {}
    i, n = 0, len(cms)
    while i < n:
        w = cms[i]
        code, param = w & 0x3FF, w >> 16
        if w & 0x4000:
            if i + 1 >= n:
                raise CmsError("commande cmd1 sans charge utile")
            name = CMD1.get(code)
            if name is None:
                raise CmsError(f"cmd1 inconnue 0x{code:x}")
            r1[name] = (param << 32) | cms[i + 1]
            i += 2
            continue
        name = CMD0.get(code)
        if name is None:
            raise CmsError(f"cmd0 inconnue 0x{code:x}")
        i += 1
        if name.startswith("OP_"):
            yield OpContext(name, param, dict(r0), dict(r1))
            if name == "OP_STOP":
                return
        else:
            r0[name] = param


def signed(value: int, bits: int) -> int:
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >> (bits - 1) else value
