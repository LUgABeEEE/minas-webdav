# SPDX-License-Identifier: Apache-2.0
"""XXH3-64, pure standard library.

Why this exists
---------------
The device computes XXH3-64 for any file on the pool
(``POST /cgi-bin/luci/filemgr/xxHashsum``). Comparing a local hash against that
answer verifies an upload **without downloading it again**, which is the
difference between a 300 MB re-read and one RPC.

Only the 64-bit variant, seed 0, is implemented — exactly what the device
answers. The algorithm is the public xxHash specification; it is reproduced
here so the toolkit keeps its "standard library only" promise.

Layout of this module: one 64-byte secret, the short-input paths (0–16,
17–128, 129–240 bytes), then the striped long path, each translated literally
from the specification so the constants stay auditable.
"""

from __future__ import annotations

PRIME32_1 = 0x9E3779B1
PRIME32_2 = 0x85EBCA77
PRIME32_3 = 0xC2B2AE3D
PRIME64_1 = 0x9E3779B185EBCA87
PRIME64_2 = 0xC2B2AE3D27D4EB4F
PRIME64_3 = 0x165667B19E3779F9
PRIME64_4 = 0x85EBCA77C2B2AE63
PRIME64_5 = 0x27D4EB2F165667C5

MASK64 = 0xFFFFFFFFFFFFFFFF

#: The XXH3 default secret (192 bytes), exactly as published in xxHash.
K_SECRET_BYTES = bytes(
    (
        0xB8,
        0xFE,
        0x6C,
        0x39,
        0x23,
        0xA4,
        0x4B,
        0xBE,
        0x7C,
        0x01,
        0x81,
        0x2C,
        0xF7,
        0x21,
        0xAD,
        0x1C,
        0xDE,
        0xD4,
        0x6D,
        0xE9,
        0x83,
        0x90,
        0x97,
        0xDB,
        0x72,
        0x40,
        0xA4,
        0xA4,
        0xB7,
        0xB3,
        0x67,
        0x1F,
        0xCB,
        0x79,
        0xE6,
        0x4E,
        0xCC,
        0xC0,
        0xE5,
        0x78,
        0x82,
        0x5A,
        0xD0,
        0x7D,
        0xCC,
        0xFF,
        0x72,
        0x21,
        0xB8,
        0x08,
        0x46,
        0x74,
        0xF7,
        0x43,
        0x24,
        0x8E,
        0xE0,
        0x35,
        0x90,
        0xE6,
        0x81,
        0x3A,
        0x26,
        0x4C,
        0x3C,
        0x28,
        0x52,
        0xBB,
        0x91,
        0xC3,
        0x00,
        0xCB,
        0x88,
        0xD0,
        0x65,
        0x8B,
        0x1B,
        0x53,
        0x2E,
        0xA3,
        0x71,
        0x64,
        0x48,
        0x97,
        0xA2,
        0x0D,
        0xF9,
        0x4E,
        0x38,
        0x19,
        0xEF,
        0x46,
        0xA9,
        0xDE,
        0xAC,
        0xD8,
        0xA8,
        0xFA,
        0x76,
        0x3F,
        0xE3,
        0x9C,
        0x34,
        0x3F,
        0xF9,
        0xDC,
        0xBB,
        0xC7,
        0xC7,
        0x0B,
        0x4F,
        0x1D,
        0x8A,
        0x51,
        0xE0,
        0x4B,
        0xCD,
        0xB4,
        0x59,
        0x31,
        0xC8,
        0x9F,
        0x7E,
        0xC9,
        0xD9,
        0x78,
        0x73,
        0x64,
        0xEA,
        0xC5,
        0xAC,
        0x83,
        0x34,
        0xD3,
        0xEB,
        0xC3,
        0xC5,
        0x81,
        0xA0,
        0xFF,
        0xFA,
        0x13,
        0x63,
        0xEB,
        0x17,
        0x0D,
        0xDD,
        0x51,
        0xB7,
        0xF0,
        0xDA,
        0x49,
        0xD3,
        0x16,
        0x55,
        0x26,
        0x29,
        0xD4,
        0x68,
        0x9E,
        0x2B,
        0x16,
        0xBE,
        0x58,
        0x7D,
        0x47,
        0xA1,
        0xFC,
        0x8F,
        0xF8,
        0xB8,
        0xD1,
        0x7A,
        0xD0,
        0x31,
        0xCE,
        0x45,
        0xCB,
        0x3A,
        0x8F,
        0x95,
        0x16,
        0x04,
        0x28,
        0xAF,
        0xD7,
        0xFB,
        0xCA,
        0xBB,
        0x4B,
        0x40,
        0x7E,
    )
)

SECRET = K_SECRET_BYTES

SECRET_SIZE_MIN = 136
SECRET_CONSUME_RATE = 8
STRIPE_LEN = 64
ACC_NB = 8
SECRET_MERGEACCS_START = 11
SECRET_LASTACC_START = 7
MIDSIZE_MAX = 240
MIDSIZE_STARTOFFSET = 3
MIDSIZE_LASTOFFSET = 17


def _rotl64(x: int, r: int) -> int:
    return ((x << r) | (x >> (64 - r))) & MASK64


def _swap64(x: int) -> int:
    return int.from_bytes(x.to_bytes(8, "little"), "big")


def _read64(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 8], "little")


def _read32(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset : offset + 4], "little")


def _secret64(offset: int) -> int:
    return _read64(SECRET, offset)


def _mul128_fold64(a: int, b: int) -> int:
    product = a * b
    return ((product & MASK64) ^ (product >> 64)) & MASK64


def _avalanche(h: int) -> int:
    """XXH3 final avalanche (used everywhere except the 0- and 1–3-byte paths)."""
    h ^= h >> 37
    h = (h * 0x165667919E3779F9) & MASK64
    h ^= h >> 32
    return h


def _xxh64_avalanche(h: int) -> int:
    """XXH64 avalanche — XXH3 reuses it for the shortest inputs."""
    h ^= h >> 33
    h = (h * PRIME64_2) & MASK64
    h ^= h >> 29
    h = (h * PRIME64_3) & MASK64
    h ^= h >> 32
    return h


def _rrmxmx(h: int, length: int) -> int:
    h ^= _rotl64(h, 49) ^ _rotl64(h, 24)
    h = (h * 0x9FB21C651E98DF25) & MASK64
    h ^= (h >> 35) + length
    h = (h * 0x9FB21C651E98DF25) & MASK64
    return h ^ (h >> 28)


def _mix16b(data: bytes, data_off: int, secret_off: int) -> int:
    lo = _read64(data, data_off)
    hi = _read64(data, data_off + 8)
    return _mul128_fold64(
        lo ^ _secret64(secret_off),
        hi ^ _secret64(secret_off + 8),
    )


def _len_1to3(data: bytes) -> int:
    length = len(data)
    combined = (data[0] << 16) | (data[length >> 1] << 24) | (data[length - 1] << 0) | (length << 8)
    bitflip = _read32(SECRET, 0) ^ _read32(SECRET, 4)
    keyed = (combined ^ bitflip) & MASK64
    return _xxh64_avalanche(keyed)


def _len_4to8(data: bytes) -> int:
    length = len(data)
    input1 = _read32(data, 0)
    input2 = _read32(data, length - 4)
    bitflip = (_secret64(8) ^ _secret64(16)) & MASK64
    input64 = input2 + (input1 << 32)
    keyed = (input64 ^ bitflip) & MASK64
    return _rrmxmx(keyed, length)


def _len_9to16(data: bytes) -> int:
    length = len(data)
    bitflip1 = (_secret64(24) ^ _secret64(32)) & MASK64
    bitflip2 = (_secret64(40) ^ _secret64(48)) & MASK64
    input_lo = _read64(data, 0) ^ bitflip1
    input_hi = _read64(data, length - 8) ^ bitflip2
    acc = (length + _swap64(input_lo) + input_hi + _mul128_fold64(input_lo, input_hi)) & MASK64
    return _avalanche(acc)


def _len_17to128(data: bytes) -> int:
    length = len(data)
    acc = (length * PRIME64_1) & MASK64
    if length > 32:
        if length > 64:
            if length > 96:
                acc += _mix16b(data, 48, 96) + _mix16b(data, length - 64, 112)
            acc += _mix16b(data, 32, 64) + _mix16b(data, length - 48, 80)
        acc += _mix16b(data, 16, 32) + _mix16b(data, length - 32, 48)
    acc += _mix16b(data, 0, 0) + _mix16b(data, length - 16, 16)
    return _avalanche(acc & MASK64)


def _len_129to240(data: bytes) -> int:
    length = len(data)
    acc = (length * PRIME64_1) & MASK64
    rounds = length // 16
    for i in range(8):
        acc = (acc + _mix16b(data, 16 * i, 16 * i)) & MASK64
    acc = _avalanche(acc)
    for i in range(8, rounds):
        acc = (acc + _mix16b(data, 16 * i, 16 * (i - 8) + MIDSIZE_STARTOFFSET)) & MASK64
    acc = (acc + _mix16b(data, length - 16, SECRET_SIZE_MIN - MIDSIZE_LASTOFFSET)) & MASK64
    return _avalanche(acc)


def _accumulate_512(acc: list[int], data: bytes, data_off: int, secret_off: int) -> None:
    for i in range(ACC_NB):
        data_val = _read64(data, data_off + 8 * i)
        data_key = data_val ^ _secret64(secret_off + 8 * i)
        acc[i ^ 1] = (acc[i ^ 1] + data_val) & MASK64
        # The reference multiplies the two 32-bit halves of the keyed value —
        # not the key by a secret word. Getting this wrong still produces a
        # plausible-looking hash, so it is easy to ship broken.
        acc[i] = (acc[i] + (data_key & 0xFFFFFFFF) * (data_key >> 32)) & MASK64


def _scramble(acc: list[int], secret_off: int) -> None:
    """Mix the accumulators; the reference feeds the *tail* of the secret here."""
    for i in range(ACC_NB):
        acc[i] ^= acc[i] >> 47
        acc[i] ^= _secret64(secret_off + 8 * i)
        acc[i] = (acc[i] * PRIME32_1) & MASK64


def _merge_accs(acc: list[int], secret_off: int, start: int) -> int:
    result = start
    for i in range(4):
        result = (
            result
            + _mul128_fold64(
                acc[2 * i] ^ _secret64(secret_off + 16 * i),
                acc[2 * i + 1] ^ _secret64(secret_off + 16 * i + 8),
            )
        ) & MASK64
    return _avalanche(result)


def _hash_long(data: bytes) -> int:
    length = len(data)
    acc = [PRIME32_3, PRIME64_1, PRIME64_2, PRIME64_3, PRIME64_4, PRIME32_2, PRIME64_5, PRIME32_1]
    stripe_len = STRIPE_LEN
    # The block size follows the length of the *secret actually in use*
    # (192 bytes by default), not SECRET_SIZE_MIN. Using 136 here silently
    # changes every digest above 1024 bytes.
    nb_stripes_per_block = (len(SECRET) - stripe_len) // SECRET_CONSUME_RATE
    block_len = stripe_len * nb_stripes_per_block
    nb_blocks = (length - 1) // block_len

    for block in range(nb_blocks):
        base = block * block_len
        for stripe in range(nb_stripes_per_block):
            _accumulate_512(acc, data, base + stripe * stripe_len, stripe * SECRET_CONSUME_RATE)
        _scramble(acc, len(SECRET) - stripe_len)

    nb_stripes = ((length - 1) - block_len * nb_blocks) // stripe_len
    base = nb_blocks * block_len
    for stripe in range(nb_stripes):
        _accumulate_512(acc, data, base + stripe * stripe_len, stripe * SECRET_CONSUME_RATE)

    # Last (partial) stripe sits at the very end of the input, against the tail
    # of the secret minus LASTACC_START (7) — the spec's extra offset.
    _accumulate_512(acc, data, length - stripe_len, len(SECRET) - stripe_len - SECRET_LASTACC_START)
    return _merge_accs(acc, SECRET_MERGEACCS_START, (length * PRIME64_1) & MASK64)


def xxh3_64(data: bytes, seed: int = 0) -> int:
    """XXH3 64-bit digest of ``data``.

    Only seed 0 is used by this project (what the device answers); other seeds
    take the long-input path in the reference implementation, which is not
    reproduced here — a non-zero seed raises instead of silently disagreeing.
    """
    if seed != 0:
        raise ValueError("only seed 0 is implemented")
    length = len(data)
    if length <= 16:
        if length > 8:
            return _len_9to16(data)
        if length >= 4:
            return _len_4to8(data)
        if length > 0:
            return _len_1to3(data)
        return _xxh64_avalanche((_secret64(56) ^ _secret64(64)) & MASK64)
    if length <= 128:
        return _len_17to128(data)
    if length <= MIDSIZE_MAX:
        return _len_129to240(data)
    return _hash_long(data)


def xxh3_64_hex(data: bytes) -> str:
    """Lowercase hex digest, the form the device returns."""
    return f"{xxh3_64(data):016x}"
