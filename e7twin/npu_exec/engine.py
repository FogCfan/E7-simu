"""Boucle d'exécution de la command stream : état des registres, DMA, dispatch des opérations."""
from __future__ import annotations

from dataclasses import dataclass, field

from .cms import Cop, OpContext, iter_ops, parse_cop
from .memory import Regions
from .ops_conv import run_conv
from .ops_depthwise import run_depthwise
from .ops_elementwise import UnsupportedElementwise, run_elementwise
from .ops_lut import DMA_INTERNAL, shram_size
from .ops_pool import run_pool


class UnsupportedOp(NotImplementedError):
    """Opération connue du matériel mais pas encore exécutée (voir docs/SPIKE_NPU.md §6)."""


@dataclass
class RunStats:
    ops: dict[str, int] = field(default_factory=dict)
    dma_bytes: int = 0
    stopped: bool = False


def run_dma(ctx: OpContext, mem: Regions) -> int:
    """NPU_OP_DMA_START : copie 1D d'octets d'une région vers une autre."""
    if ctx.p("SET_DMA0_SIZE0") or ctx.p("SET_DMA0_SIZE1"):
        raise UnsupportedOp("DMA 2D (SIZE0/SIZE1 non nuls)")
    n = ctx.a("SET_DMA0_LEN") & 0xFFFFFFFF
    data = mem.read(ctx.p("SET_DMA0_SRC_REGION") & 7, ctx.a("SET_DMA0_SRC"), n)
    if ctx.p("SET_DMA0_DST_REGION") & DMA_INTERNAL:        # vers la SHRAM interne : table LUT (ops_lut.py)
        dst = ctx.a("SET_DMA0_DST") & 0xFFFFFFFF
        if dst + n > len(mem.shram):
            raise UnsupportedOp(f"DMA vers SHRAM hors limites ({dst:#x}+{n})")
        mem.shram[dst:dst + n] = data
        return n
    mem.write(ctx.p("SET_DMA0_DST_REGION") & 7, ctx.a("SET_DMA0_DST"), data)
    return n


class Executor:
    """Exécute une command stream, de façon synchrone et dans l'ordre du flux.

    Les attentes (KERNEL_WAIT/DMA_WAIT) sont des no-ops : l'exécution séquentielle donne le
    résultat voulu par Vela pour un flux sans course de données.
    """

    def __init__(self, mem: Regions, config: int = 0x3008):
        self.mem = mem
        self.config = config
        self.macs_per_cc = config & 0xF
        self._wcache: dict = {}
        mem.shram = bytearray(shram_size(config))

    def run_cop(self, payload: bytes) -> RunStats:
        cop = parse_cop(payload)
        if cop.config is not None:
            self.config, self.macs_per_cc = cop.config, cop.config & 0xF
            if len(self.mem.shram) != shram_size(cop.config):
                self.mem.shram = bytearray(shram_size(cop.config))
        return self.run_cms(cop.cms)

    def run_cms(self, cms) -> RunStats:
        st = RunStats()
        for ctx in iter_ops(cms):
            label = ctx.name
            st.ops[label] = st.ops.get(label, 0) + 1
            if ctx.name == "OP_STOP":
                st.stopped = True
            elif ctx.name == "OP_CONV":
                run_conv(ctx, self.mem, self.macs_per_cc, self._wcache)
            elif ctx.name == "OP_DEPTHWISE":
                run_depthwise(ctx, self.mem, self.macs_per_cc, self._wcache)
            elif ctx.name == "OP_POOL":
                run_pool(ctx, self.mem)
            elif ctx.name == "OP_ELEMENTWISE":
                try:
                    run_elementwise(ctx, self.mem)
                except UnsupportedElementwise as e:
                    raise UnsupportedOp(str(e)) from e
            elif ctx.name == "OP_DMA_START":
                st.dma_bytes += run_dma(ctx, self.mem)
            elif ctx.name in ("OP_DMA_WAIT", "OP_KERNEL_WAIT", "OP_PMU_MASK", "OP_IRQ"):
                pass
            else:
                raise UnsupportedOp(f"{ctx.name} (param {ctx.param}) : tâche T5")
        return st
