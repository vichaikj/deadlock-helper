"""Reads cached_hero_builds.kv3, where Deadlock keeps the last build used on each hero.

shortcut: reads only the "LastUsedBuilds" list of Valve's binary KV3 version 5; anything else raises ValueError.
"""
import struct

HEADER = 120


def lz4(src, size):
    """Unpacks one LZ4 block."""
    out, at = bytearray(), 0

    def length(n):
        nonlocal at
        more = n == 15
        while more:
            n += src[at]
            more = src[at] == 255
            at += 1
        return n
    while at < len(src):
        token = src[at]
        at += 1
        n = length(token >> 4)
        out += src[at:at + n]
        at += n
        if at >= len(src):
            break  # the last sequence has no copy
        back = src[at] | src[at + 1] << 8
        at += 2
        if not 0 < back <= len(out):
            raise ValueError("Damaged LZ4 data.")
        for _ in range(length(token & 15) + 4):  # byte by byte: the copy may overlap itself
            out.append(out[-back])
    if len(out) != size:
        raise ValueError("Damaged LZ4 data.")
    return bytes(out)


def ints_at(offset, bytes1, bytes2):
    """Where the 4-byte values start: after the 1-byte and 2-byte ones, each group being aligned."""
    end = offset + bytes1
    if bytes2:
        end += end % 2 + bytes2 * 2
    return end + -end % 4


def last_used(data):
    """{hero class name: build ID}. Raises ValueError, IndexError or struct.error if the file is not as expected."""
    if data[:4] != b"\x05\x33VK" or struct.unpack_from("<I", data, 20)[0] != 1:
        raise ValueError("Unknown build file format.")
    bytes1, _, _, type_count = struct.unpack_from("<4I", data, 28)
    bytes2 = struct.unpack_from("<I", data, 64)[0]
    size1, packed1, size2, packed2, b1, b2, b4, b8, _, objects = struct.unpack_from("<10I", data, 72)
    first = lz4(data[HEADER:HEADER + packed1], size1)
    second = lz4(data[HEADER + packed1:HEADER + packed1 + packed2], size2)

    count = struct.unpack_from("<I", first, ints_at(0, bytes1, bytes2))[0]
    names = [n.decode("utf-8") for n in first[:bytes1].split(b"\0")[:count]]
    children = struct.unpack_from(f"<{objects}I", second)[1]  # 0 is the root, 1 its first member
    start = ints_at(objects * 4, b1, b2)
    values = iter(struct.unpack_from(f"<{b4}i", second, start))
    end = start + b4 * 4
    if b8:
        end += -end % 8 + b8 * 8
    types = second[end:end + type_count]

    if types[0] != 9 or types[1] != 9 or names[next(values)] != "LastUsedBuilds":
        raise ValueError("Unknown build file layout.")
    out = {}
    for kind in types[2:2 + children]:
        hero = names[next(values)]
        if kind == 11:  # 32-bit integer
            out[hero] = next(values)
        elif kind != 15:  # 15 is zero: no build used
            raise ValueError("Unknown build file layout.")
    return out
