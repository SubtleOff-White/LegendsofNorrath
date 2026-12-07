"""Legends of Norrath wire format (reverse engineered from LegendsOfNorrath.dll).

Framing:   4-byte big-endian payload length, then the payload.
Payload:   one serialized command object.  Each class level of the object
           writes a header (compact classID, compact version) followed by
           its own fields, base classes first; classID is always the most
           derived class's ID.
Compact int (stream methods at 0x100978c0 write / 0x10097620 read):
           byte0 = low nibble | neg<<4 | extraBytes<<5, then extraBytes
           little-endian bytes holding value>>4.  neg means the stored
           value is the bitwise NOT of the real one.
String:    compact length, then the bytes, then a NUL.
"""
import json
import os
import struct

_IDS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "class_ids.json")
CLASS_NAMES = {int(k): v[0] for k, v in json.load(open(_IDS)).items()}
CLASS_IDS = {v: k for k, v in CLASS_NAMES.items()}


class Writer:
    def __init__(self):
        self.buf = bytearray()

    def int(self, v):
        v &= 0xFFFFFFFF
        neg = 0
        if (~v & 0xFFFFFFFF) < v:
            v = ~v & 0xFFFFFFFF
            neg = 1
        low, rest = v & 0xF, v >> 4
        extra = bytearray()
        while rest and len(extra) < 4:
            extra.append(rest & 0xFF)
            rest >>= 8
        self.buf.append(low | neg << 4 | len(extra) << 5)
        self.buf += extra
        return self

    def bool(self, b):
        return self.int(1 if b else 0)

    def str(self, s):
        data = s.encode("latin-1") if isinstance(s, str) else bytes(s)
        self.int(len(data))
        self.buf += data + b"\0"
        return self

    def header(self, class_id, version=1):
        return self.int(class_id).int(version)

    def frame(self):
        return struct.pack(">I", len(self.buf)) + bytes(self.buf)


class Reader:
    def __init__(self, data):
        self.data, self.pos = bytes(data), 0

    def int(self):
        b = self.data[self.pos]
        self.pos += 1
        v, neg, n = b & 0xF, b & 0x10, b >> 5
        for i in range(n):
            v += self.data[self.pos] << (4 + 8 * i)
            self.pos += 1
        return (~v & 0xFFFFFFFF) if neg else v

    def str(self):
        n = self.int()
        s = self.data[self.pos:self.pos + n]
        self.pos += n + 1  # skip NUL
        return s.decode("latin-1")

    def header(self):
        return self.int(), self.int()

    def left(self):
        return len(self.data) - self.pos


def class_name(class_id):
    return CLASS_NAMES.get(class_id, f"class#{class_id}")


def peek_class(payload):
    """Class ID of a payload (first header)."""
    return Reader(payload).int()


def read_frames(buf):
    """Split a byte buffer into complete payloads; returns (payloads, rest)."""
    out = []
    while len(buf) >= 4:
        n = struct.unpack(">I", buf[:4])[0]
        if len(buf) < 4 + n:
            break
        out.append(buf[4:4 + n])
        buf = buf[4 + n:]
    return out, buf


# --------------------------------------------------------------------------
# Generic object decoding (for logging what the client sends)
# --------------------------------------------------------------------------
VALUE_TYPES = {1: "bool", 2: "int", 3: "str"}


def read_value_data(r):
    """ValueData (22): header, type, flag, value.  Decoded types: 1 bool,
    2 int, 3 str, 6 list of ints, 7 list of strings, 13 int->int map,
    14 int->ValueData map (count, then key + nested ValueData).  9 is a
    nullable object (not handled yet)."""
    r.header()
    vtype, flag = r.int(), r.int()
    if vtype in (1, 2):
        v = r.int()
        return bool(v) if vtype == 1 else v
    if vtype == 3:
        return r.str()
    if vtype == 6:
        return [r.int() for _ in range(r.int())]
    if vtype == 7:
        return [r.str() for _ in range(r.int())]
    if vtype == 8:
        return [read_value_data(r) for _ in range(r.int())]
    if vtype == 13:
        return {r.int(): r.int() for _ in range(r.int())}
    if vtype == 14:
        return {r.int(): read_value_data(r) for _ in range(r.int())}
    raise ValueError(f"ValueData type {vtype} not decoded (flag {flag})")


VALUE_DATA = 22


def write_value_data(w, vtype, payload):
    """ValueData (22, v4): header, type, an int the reader ignores, payload.
    Types: 1 bool, 2 int, 3 str, 6 list of ints, 7 list of strings, 8 list of
    ValueData, 13 int->int
    map (count, then key/value pairs)."""
    w.header(VALUE_DATA, 4).int(vtype).int(0)
    if vtype in (1, 2):
        w.int(int(payload))
    elif vtype == 3:
        w.str(payload)
    elif vtype == 6:
        w.int(len(payload))
        for v in payload:
            w.int(v)
    elif vtype == 7:
        w.int(len(payload))
        for v in payload:
            w.str(v)
    elif vtype == 8:
        # list of serialized objects (count, then each object; the reader
        # makes it from its class ID).  Here: (vtype, payload) ValueData pairs.
        w.int(len(payload))
        for t, v in payload:
            write_value_data(w, t, v)
    elif vtype == 13:
        w.int(len(payload))
        for k, v in payload.items():
            w.int(k).int(v)
    else:
        raise ValueError(f"ValueData type {vtype} not encodable yet")
    return w


def write_nullable_value(w, vtype, payload):
    """Nullable object pointer (0 = object follows) holding a ValueData."""
    if payload is None:
        return w.int(1)
    return write_value_data(w.int(0), vtype, payload)


def read_property_set(r):
    """PropertySet (23): header, count, (key int, ValueData) pairs."""
    r.header()
    return {r.int(): read_value_data(r) for _ in range(r.int())}


def read_nullable(r):
    """Nullable object pointer: int 1 = null, 0 = object follows."""
    if r.int():
        return None
    cid = Reader(r.data[r.pos:]).int()
    if cid == 23:
        return read_property_set(r)
    raise ValueError(f"nullable object of class {cid} not decoded")


def read_lobby_fields(r, version):
    """Lobby (103) fields after its header(s): 5 nullable objects, 5 lists
    (keys 1..5, element objects), parentID, groupID, lobbyType; v2+ a blob
    (not decoded), v3+ two ints."""
    objs = [read_nullable(r) for _ in range(5)]
    lists = []
    for _ in range(5):
        n = r.int()
        if n:
            raise ValueError("non-empty Lobby list not decoded")
        lists.append([])
    lobby = dict(objects=objs, lists=lists, parent=r.int(), group=r.int(), type=r.int())
    if version >= 2:
        lobby["blob"] = r.blob() if hasattr(r, "blob") else None
    return lobby
