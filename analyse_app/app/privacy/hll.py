"""HyperLogLog — deduplicating travelling patients across regions (Phase 3, Q1).

A patient living in Stockholm and treated in Norrland is in two CDRs. Summing
the two sources' patient counts counts them twice. Phase 1 gives every
pseudonymised patient a study-scoped ``federation_token`` (HMAC of the
canonical national identifier under a shared federation key); the question is
how to count DISTINCT tokens across nodes without any token leaving a node.

A HyperLogLog sketch answers it. Each node hashes its matched patients' tokens
into ``m = 2**p`` small registers and sends only the registers. Registers merge
by element-wise max, so the coordinator's merged sketch is exactly the sketch
of the union, and its estimate is the deduplicated count.

What this is NOT:

- It is not exact. The relative standard error is ``1.04 / sqrt(m)`` — about
  1.6 % at the default ``p = 12``. Results carrying it say "estimated".
- It is not a membership oracle in practice, but it is not nothing either:
  someone who holds a token AND the federation key can see whether that
  token's register is at least as high as the token would set. That is why
  a node attaches a sketch only when it describes at least ``k`` patients,
  and why the federation key never reaches the coordinator.

Pure Python, no dependencies, deterministic: SHA-256 of the token, so every
node hashes the same token to the same register on every run.
"""
from __future__ import annotations

import base64
import hashlib
import math
from dataclasses import dataclass, field
from typing import Iterable

#: Register-index bits. 12 → 4096 registers, ~1.6 % standard error, and a
#: 4 KB payload per node. Must match across nodes for sketches to merge.
DEFAULT_P = 12
MIN_P, MAX_P = 4, 16

#: Bits of the hash used. 64 makes the large-range correction unnecessary for
#: any population this platform will ever count.
_HASH_BITS = 64


class HLLError(ValueError):
    pass


def _alpha(m: int) -> float:
    if m == 16:
        return 0.673
    if m == 32:
        return 0.697
    if m == 64:
        return 0.709
    return 0.7213 / (1.0 + 1.079 / m)


def _hash64(token: str) -> int:
    digest = hashlib.sha256(token.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


@dataclass
class HyperLogLog:
    p: int = DEFAULT_P
    registers: bytearray = field(default=None)  # type: ignore[assignment]

    def __post_init__(self):
        if not (MIN_P <= self.p <= MAX_P):
            raise HLLError(f"p must be between {MIN_P} and {MAX_P}")
        if self.registers is None:
            self.registers = bytearray(1 << self.p)
        elif len(self.registers) != (1 << self.p):
            raise HLLError("register count does not match p")
        else:
            self.registers = bytearray(self.registers)

    @property
    def m(self) -> int:
        return 1 << self.p

    def add(self, token: str) -> None:
        if not token:
            return
        x = _hash64(str(token))
        idx = x >> (_HASH_BITS - self.p)
        rest_bits = _HASH_BITS - self.p
        w = x & ((1 << rest_bits) - 1)
        # Position of the leftmost 1 in the remaining bits, 1-based.
        rho = rest_bits - w.bit_length() + 1
        if rho > self.registers[idx]:
            self.registers[idx] = rho

    def update(self, tokens: Iterable[str]) -> "HyperLogLog":
        for t in tokens:
            self.add(t)
        return self

    def merge(self, other: "HyperLogLog") -> "HyperLogLog":
        """Union, in place. Both sketches must use the same ``p``."""
        if other.p != self.p:
            raise HLLError(
                f"cannot merge sketches with different p ({self.p} vs "
                f"{other.p})")
        regs = self.registers
        for i, r in enumerate(other.registers):
            if r > regs[i]:
                regs[i] = r
        return self

    def estimate(self) -> float:
        m = self.m
        inv = 0.0
        zeros = 0
        for r in self.registers:
            inv += 2.0 ** -r
            if r == 0:
                zeros += 1
        e = _alpha(m) * m * m / inv
        if e <= 2.5 * m and zeros:
            # Small-range correction: linear counting.
            e = m * math.log(m / zeros)
        return e

    def count(self) -> int:
        return int(round(self.estimate()))

    @property
    def relative_error(self) -> float:
        return 1.04 / math.sqrt(self.m)

    # ── wire form ─────────────────────────────────────────────────────

    def to_json(self) -> dict:
        return {"type": "hll", "p": self.p, "hash": "sha256-64",
                "registers": base64.b64encode(bytes(self.registers))
                .decode("ascii")}

    @classmethod
    def from_json(cls, blob: dict) -> "HyperLogLog":
        if not isinstance(blob, dict) or blob.get("type") != "hll":
            raise HLLError("not a HyperLogLog sketch")
        if blob.get("hash") != "sha256-64":
            raise HLLError("sketch uses an unknown hash")
        p = int(blob.get("p", 0))
        try:
            regs = base64.b64decode(blob.get("registers") or "", validate=True)
        except (ValueError, TypeError) as e:
            raise HLLError(f"sketch registers do not decode: {e}") from e
        if any(r > _HASH_BITS - p + 1 for r in regs):
            raise HLLError("sketch register out of range")
        return cls(p=p, registers=bytearray(regs))


def sketch_of(tokens: Iterable[str], p: int = DEFAULT_P) -> HyperLogLog:
    return HyperLogLog(p=p).update(tokens)


def union_estimate(sketches: Iterable[HyperLogLog]) -> int:
    sketches = list(sketches)
    if not sketches:
        return 0
    acc = HyperLogLog(p=sketches[0].p)
    for s in sketches:
        acc.merge(s)
    return acc.count()


__all__ = ["HyperLogLog", "HLLError", "DEFAULT_P", "sketch_of",
           "union_estimate"]
