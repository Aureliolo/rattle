#!/usr/bin/env python3
# Copyright 2027 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""Challenge ten hand-written result properties from rattle/tests on little-endian Linux.

One is a foreign postcondition. The others generalize executable examples; the ABI
fixtures do not declare postconditions. Call C, never the Rattle wrapper. This can
refute a property; no number of passing samples verifies a foreign axiom.
"""

import ctypes as c
from pathlib import Path
import random
import subprocess
import sys
import tempfile


class Point(c.Structure):
    _fields_ = [("x", c.c_float), ("y", c.c_float)]


class Mixed(c.Structure):
    _fields_ = [("weight", c.c_double), ("count", c.c_int32)]


class Large(c.Structure):
    _fields_ = [("data", c.c_uint8 * 21)]


def function(library, name, result, *arguments):
    call = getattr(library, name)
    call.restype = result
    call.argtypes = arguments
    return call


def samples(values, seed):
    libc = c.CDLL(None)
    maths = c.CDLL("libm.so.6")
    swap = function(libc, "htons", c.c_uint16, c.c_uint16)
    absolute = function(libc, "abs", c.c_int, c.c_int)
    scale64 = function(maths, "ldexp", c.c_double, c.c_double, c.c_int)
    scale32 = function(maths, "ldexpf", c.c_float, c.c_float, c.c_int)
    add = function(values, "add_points", Point, Point, Point)
    scale = function(values, "scale", Mixed, Mixed, c.c_int32)
    reverse = function(values, "reversed", Large, Large)
    ninth = function(values, "ninth", c.c_double, *([c.c_double] * 9), c.c_int)
    widen = function(values, "widened", c.c_int64, c.c_int8)
    total = function(values, "total", c.c_uint32, c.POINTER(c.c_uint32), c.c_size_t)
    rng = random.Random(seed)
    for _ in range(1000):
        # name, input, actual result, expected result, deliberately wrong alternative
        x = rng.randrange(65536)
        yield "htons", x, swap(x), x % 256 * 256 + x // 256, x

        # tests/ffi/libc: avoid abs(INT_MIN); powers of two times small integers are exact.
        n = rng.randint(-32768, 32767)
        yield "abs", n, absolute(n), abs(n), n
        power = rng.randint(-12, 12)
        for name, call in (("ldexp", scale64), ("ldexpf", scale32)):
            yield name, (n, power), call(n, power), n * 2.0**power, n * 2.0**-power

        # tests/ffi/values: no signed overflow, no rounding and a live array of the stated size.
        a, b, d, e = (rng.randint(-127, 127) for _ in range(4))
        p = add(Point(a, b), Point(d, e))
        yield "add_points", (a, b, d, e), (p.x, p.y), (a + d, b + e), (a + d, b + d)
        pair = scale(Mixed(a, b), d)
        yield "scale", (a, b, d), (pair.weight, pair.count), (a * d, b * d), (a * d, b)
        data = rng.randbytes(21)
        rev = reverse(Large.from_buffer_copy(data))
        yield "reversed", data, bytes(rev.data), data[::-1], data[-2::-1] + data[-1:]
        args = [rng.randint(-511, 511) for _ in range(9)]
        yield "ninth", (args, b), ninth(*args, b), args[8] * b, args[7] * b
        sign = rng.choice((-1, 1))  # the two valid tags of Sign
        yield "widened", sign, widen(sign), sign, sign % 256
        items = [rng.getrandbits(32) for _ in range(rng.randrange(17))]
        buf = (c.c_uint32 * len(items))(*items)
        yield "total", items, total(buf, len(items)), sum(items) % 2**32, sum(items[:-1]) % 2**32


def main():
    if sys.platform != "linux" or sys.byteorder != "little":
        sys.exit("needs little-endian Linux with glibc (the swap_bytes contract assumes this byte order)")
    seed = 1590
    source = Path(__file__).resolve().parents[2] / "rattle/tests/ffi/values/values.c"
    with tempfile.TemporaryDirectory() as tmp:
        so = Path(tmp) / "values.so"
        subprocess.run(["cc", "-std=c11", "-Werror", "-Wall", "-O2", "-shared", "-fPIC", str(source), "-o", str(so)], check=True)
        rejected = {}
        for name, inputs, actual, expected, mutant in samples(c.CDLL(str(so)), seed):
            if actual != expected:
                sys.exit(f"{name}({inputs!r}): got {actual!r}, expected {expected!r}; seed {seed}")
            rejected[name] = rejected.get(name, 0) + (actual != mutant)
    for name, count in rejected.items():
        print(f"{name}: {count}/1000 inputs refuted the mutant")
    return 0 if all(rejected.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
