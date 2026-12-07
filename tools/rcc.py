#!/usr/bin/env python3
"""Read Qt resource bundles (.rcc, format version 1, Qt 4) such as the
client's cards.rcc (card art), foil.rcc, effects.rcc, resources.rcc.

Layout (all big-endian): "qres", version, tree offset, data offset, names
offset.  Tree nodes are 14 bytes: name offset (u32), flags (u16: 1 =
compressed, 2 = directory), then for a directory child count (u32) + first
child index (u32), for a file country (u16), language (u16), data offset
(u32).  Names: u16 length, u32 hash, UTF-16BE characters.  Data: u32 size,
then the bytes; compressed entries are qCompress output (u32 uncompressed
size + a zlib stream).  The client's bundles are obfuscated: every file's
bytes are XORed with 0x73 (JPEG ff d8 -> 8c ab); read() undoes that.

usage: rcc.py FILE.rcc [PATTERN]          list files (path, size)
       rcc.py FILE.rcc PATH OUTFILE       extract one file"""
import fnmatch, mmap, struct, sys, zlib

XOR = 0x73
_UNXOR = bytes(b ^ XOR for b in range(256))


# File nodes also carry a QLocale (country, language): the client's bundles hold
# French (37) and German (42) variants of ~170 images each (product boxes, packs,
# tutorial buttons, ...) beside the default (1 = C).  Qt picks the variant for the
# running locale; we pick `lang` (default: the C / English one), the rest stay in
# self.variants[path] = {language: (data offset, compressed)}.
LANG_C, LANG_FRENCH, LANG_GERMAN = 1, 37, 42


class Rcc:
    def __init__(self, path, lang=LANG_C):
        self.f = open(path, "rb")
        self.m = mmap.mmap(self.f.fileno(), 0, access=mmap.ACCESS_READ)
        magic, ver, self.tree, self.data, self.names = struct.unpack(">4sIIII", self.m[:20])
        if magic != b"qres" or ver != 1:
            raise ValueError(f"{path}: not a version 1 rcc")
        self.lang = lang
        self.files = {}          # path -> (data offset, compressed), the `lang` variant (else C, else any)
        self.files_lang = {}
        self.variants = {}       # path -> {language: (data offset, compressed)} for every variant
        self._walk(0, "")

    def _name(self, off):
        n = struct.unpack(">H", self.m[self.names + off:self.names + off + 2])[0]
        s = self.names + off + 6
        return self.m[s:s + 2 * n].decode("utf-16-be")

    def _walk(self, index, prefix):
        o = self.tree + 14 * index
        name_off, flags = struct.unpack(">IH", self.m[o:o + 6])
        name = "" if index == 0 else self._name(name_off)
        path = f"{prefix}/{name}" if index else ""
        if flags & 2:
            count, first = struct.unpack(">II", self.m[o + 6:o + 14])
            for i in range(first, first + count):
                self._walk(i, path)
        else:
            lang = struct.unpack(">H", self.m[o + 8:o + 10])[0]
            entry = (struct.unpack(">I", self.m[o + 10:o + 14])[0], bool(flags & 1))
            self.variants.setdefault(path, {})[lang] = entry
            rank = lambda l: 0 if l == self.lang else 1 if l == LANG_C else 2
            if path not in self.files or rank(lang) <= rank(self.files_lang[path]):
                self.files[path] = entry
                self.files_lang[path] = lang

    def read(self, path, xor=True):
        off, compressed = self.files[path]
        p = self.data + off
        size = struct.unpack(">I", self.m[p:p + 4])[0]
        b = self.m[p + 4:p + 4 + size]
        b = zlib.decompress(b[4:]) if compressed else bytes(b)
        return b.translate(_UNXOR) if xor else b

    def size(self, path):
        p = self.data + self.files[path][0]
        return struct.unpack(">I", self.m[p:p + 4])[0]


def main(argv):
    if not argv:
        print(__doc__)
        return
    r = Rcc(argv[0])
    if len(argv) == 3:
        open(argv[2], "wb").write(r.read(argv[1]))
        return
    pat = argv[1] if len(argv) > 1 else "*"
    try:
        for p in sorted(r.files):
            if fnmatch.fnmatch(p, pat):
                print(p, r.size(p))
    except BrokenPipeError:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])
