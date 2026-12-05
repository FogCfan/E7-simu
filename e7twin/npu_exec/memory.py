"""Mémoire abstraite de l'exécuteur Ethos-U : un bus d'octets + les régions BASEP.

L'exécuteur ne voit que `Bus.read/write(adresse, ...)`. Plus tard, un adaptateur
branchera ces deux méthodes sur la mémoire de Renode (`sysbus.ReadBytes/WriteBytes`)
sans toucher au reste. `SparseBus` sert aux tests et au worker hors Renode.
"""
from __future__ import annotations

from typing import Protocol, Sequence


class Bus(Protocol):
    def read(self, address: int, size: int) -> bytes: ...
    def write(self, address: int, data: bytes) -> None: ...


class BusFault(Exception):
    """Accès hors de toute plage mappée (équivaut à un bus abort sur la carte)."""


class SparseBus:
    """Quelques segments (base, octets) ; tout accès doit tenir dans un segment."""

    def __init__(self):
        self.segments: list[tuple[int, bytearray]] = []

    def map(self, base: int, data: bytes | int) -> bytearray:
        buf = bytearray(data) if not isinstance(data, int) else bytearray(data)
        self.segments.append((base, buf))
        return buf

    def _find(self, address: int, size: int) -> tuple[bytearray, int]:
        for base, buf in self.segments:
            if base <= address and address + size <= base + len(buf):
                return buf, address - base
        raise BusFault(f"accès 0x{address:x}+{size} hors de toute plage")

    def read(self, address: int, size: int) -> bytes:
        buf, off = self._find(address, size)
        return bytes(buf[off:off + size])

    def write(self, address: int, data: bytes) -> None:
        buf, off = self._find(address, len(data))
        buf[off:off + len(data)] = data


class Regions:
    """Les 8 régions BASEP : adresse absolue = BASEP[region] + décalage."""

    def __init__(self, bus: Bus, bases: Sequence[int] = ()):
        self.bus = bus
        self.bases = list(bases) + [0] * (8 - len(bases))
        self.shram: bytearray | None = None    # SHRAM interne du NPU (tables LUT), posée par l'Executor

    def set_base(self, region: int, address: int) -> None:
        self.bases[region] = address

    def address(self, region: int, offset: int) -> int:
        return self.bases[region & 7] + offset

    def read(self, region: int, offset: int, size: int) -> bytes:
        return self.bus.read(self.address(region, offset), size)

    def write(self, region: int, offset: int, data: bytes) -> None:
        self.bus.write(self.address(region, offset), bytes(data))
