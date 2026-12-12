"""Stingray string identifiers used by resources and procedural generation."""


def id_string64(name: str) -> int:
    """MurmurHash64A of the UTF-8 bytes, excluding the terminator, with seed zero."""
    data = name.encode("utf-8")

    def multiply(n):
        return n * 0xc6a4a7935bd1e995 & 0xffffffffffffffff

    h = multiply(len(data))
    end = len(data) & ~7
    for offset in range(0, end, 8):
        k = multiply(int.from_bytes(data[offset:offset + 8], "little"))
        h = multiply(h ^ multiply(k ^ (k >> 47)))
    if end < len(data):
        h = multiply(h ^ int.from_bytes(data[end:], "little"))
    h = multiply(h ^ (h >> 47))
    return h ^ (h >> 47)
