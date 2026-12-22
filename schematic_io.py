"""Schematic files for the Builder tab: read .litematic / vanilla .nbt / Sponge .schem (v1-v3) into one block grid,
write vanilla .nbt structures (what AquariusProxy's builder reads), count materials, and pack a grid for the 3D view.

Pure stdlib. The grid is `size` (x, y, z), a palette of (name, props) and one palette index per cell, cells ordered
y, then z, then x (the 3D view's box order). Palette index 0 is always air.
"""
import array
import collections
import gzip
import io
import json
import math
import os
import struct
import threading
import zlib

EXTS = (".litematic", ".nbt", ".schem", ".schematic")
BUILDABLE = (".litematic", ".nbt", ".schem", ".schematic")
AIR = ("minecraft:air", "minecraft:cave_air", "minecraft:void_air", "minecraft:structure_void")

# names Mojang changed: old -> current (applied before any lookup), and current -> what 1.21.4 calls it
ALIASES = {"minecraft:grass": "minecraft:short_grass", "minecraft:grass_path": "minecraft:dirt_path"}
TO_VERSION = {"1.21.4": {"minecraft:iron_chain": "minecraft:chain"},
              "26.3": {"minecraft:chain": "minecraft:iron_chain"}}

# ------------------------------------------------------------------------------------------------------------ NBT read
END, BYTE, SHORT, INT, LONG, FLOAT, DOUBLE, BYTES, STRING, LIST, COMPOUND, INTS, LONGS = range(13)


class _R:
    def __init__(self, b):
        self.b, self.o = b, 0

    def take(self, n):
        o = self.o
        self.o = o + n
        if self.o > len(self.b):
            raise ValueError("truncated NBT")
        return self.b[o:o + n]

    def u(self, fmt, n):
        return struct.unpack(fmt, self.take(n))[0]

    def string(self):
        n = self.u(">H", 2)
        return self.take(n).decode("utf-8", "replace")

    def payload(self, t, depth=0):
        if depth > 512:
            raise ValueError("NBT nested too deep")
        if t == BYTE:
            return self.u(">b", 1)
        if t == SHORT:
            return self.u(">h", 2)
        if t == INT:
            return self.u(">i", 4)
        if t == LONG:
            return self.u(">q", 8)
        if t == FLOAT:
            return self.u(">f", 4)
        if t == DOUBLE:
            return self.u(">d", 8)
        if t == BYTES:
            n = self.u(">i", 4)
            return self.take(n)
        if t == STRING:
            return self.string()
        if t == LIST:
            et = self.u(">b", 1)
            n = self.u(">i", 4)
            return [self.payload(et, depth + 1) for _ in range(max(0, n))]
        if t == COMPOUND:
            out = {}
            while True:
                tt = self.u(">b", 1)
                if tt == END:
                    return out
                k = self.string()
                out[k] = self.payload(tt, depth + 1)
        if t == INTS:
            n = self.u(">i", 4)
            a = array.array("i")
            a.frombytes(self.take(4 * n))
            if a.itemsize == 4 and struct.pack("=i", 1) != struct.pack(">i", 1):
                a.byteswap()
            return a
        if t == LONGS:
            n = self.u(">i", 4)
            a = array.array("q")
            a.frombytes(self.take(8 * n))
            if struct.pack("=q", 1) != struct.pack(">q", 1):
                a.byteswap()
            return a
        raise ValueError("bad NBT tag %d" % t)


def read_nbt(data):
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    elif data[:1] == b"\x78":
        try:
            data = zlib.decompress(data)
        except zlib.error:
            pass
    r = _R(data)
    t = r.u(">b", 1)
    if t != COMPOUND:
        raise ValueError("not an NBT file")
    r.string()
    return r.payload(COMPOUND)


# ----------------------------------------------------------------------------------------------------------- NBT write
class Tag:
    __slots__ = ("t", "v")

    def __init__(self, t, v):
        self.t, self.v = t, v


def _w(out, t, v):
    if t == BYTE:
        out.write(struct.pack(">b", v))
    elif t == SHORT:
        out.write(struct.pack(">h", v))
    elif t == INT:
        out.write(struct.pack(">i", v))
    elif t == LONG:
        out.write(struct.pack(">q", v))
    elif t == FLOAT:
        out.write(struct.pack(">f", v))
    elif t == DOUBLE:
        out.write(struct.pack(">d", v))
    elif t == BYTES:
        out.write(struct.pack(">i", len(v)))
        out.write(bytes(v))
    elif t == STRING:
        b = v.encode("utf-8")
        out.write(struct.pack(">H", len(b)))
        out.write(b)
    elif t == LIST:
        et, items = v
        out.write(struct.pack(">bi", et if items else END, len(items)))
        for it in items:
            _w(out, et, it.v if isinstance(it, Tag) else it)
    elif t == COMPOUND:
        for k, tag in v.items():
            out.write(struct.pack(">b", tag.t))
            _w(out, STRING, k)
            _w(out, tag.t, tag.v)
        out.write(b"\x00")
    elif t == INTS:
        out.write(struct.pack(">i", len(v)))
        out.write(struct.pack(">%di" % len(v), *v))
    elif t == LONGS:
        out.write(struct.pack(">i", len(v)))
        out.write(struct.pack(">%dq" % len(v), *v))


def write_nbt(root):
    out = io.BytesIO()
    out.write(b"\x0a\x00\x00")
    _w(out, COMPOUND, root)
    return gzip.compress(out.getvalue())


def tagify(v):
    """Re-tag a value read by read_nbt (types guessed: ints as INT, floats as DOUBLE) for block-entity copies."""
    if isinstance(v, Tag):
        return v
    if isinstance(v, bool):
        return Tag(BYTE, int(v))
    if isinstance(v, int):
        return Tag(INT if -2 ** 31 <= v < 2 ** 31 else LONG, v)
    if isinstance(v, float):
        return Tag(DOUBLE, v)
    if isinstance(v, str):
        return Tag(STRING, v)
    if isinstance(v, (bytes, bytearray)):
        return Tag(BYTES, v)
    if isinstance(v, array.array):
        return Tag(INTS if v.typecode == "i" else LONGS, list(v))
    if isinstance(v, dict):
        return Tag(COMPOUND, {k: tagify(x) for k, x in v.items()})
    if isinstance(v, list):
        items = [tagify(x) for x in v]
        return Tag(LIST, (items[0].t if items else END, items))
    return Tag(STRING, str(v))


# --------------------------------------------------------------------------------------------------------- the grid
class TooBig(ValueError):
    pass


MAX_CELLS = 64 * 1024 * 1024
MAX_VIEW_CELLS = 24 * 1024 * 1024


class Grid:
    def __init__(self, sx, sy, sz):
        if sx * sy * sz > MAX_CELLS:
            raise TooBig("%d x %d x %d is too big to preview here (limit %d million cells); it was saved and the bot "
                         "can still load it" % (sx, sy, sz, MAX_CELLS // 1048576))
        self.size = (sx, sy, sz)
        self.palette = [("minecraft:air", {})]
        self._pi = {self._key("minecraft:air", {}): 0}
        n = sx * sy * sz
        self.cells = array.array("H", bytes(2 * n))
        self.tiles = {}            # (x, y, z) -> block entity compound (read form)
        self.entities = []         # [(pos (x,y,z float), block pos (x,y,z), nbt dict)]
        self.data_version = 0
        self.name = ""
        self.author = ""
        self.fmt = ""

    @staticmethod
    def _key(name, props):
        return name + ("[" + ",".join("%s=%s" % kv for kv in sorted(props.items())) + "]" if props else "")

    def pal(self, name, props):
        name = name if ":" in name else "minecraft:" + name
        name = ALIASES.get(name, name)
        if name in AIR:
            return 0
        props = {str(k): str(v) for k, v in (props or {}).items()}
        k = self._key(name, props)
        i = self._pi.get(k)
        if i is None:
            i = self._pi[k] = len(self.palette)
            self.palette.append((name, props))
            if i > 65535 and self.cells.typecode == "H":
                self.cells = array.array("I", self.cells)
        return i

    def idx(self, x, y, z):
        sx, sy, sz = self.size
        return (y * sz + z) * sx + x

    def counts(self):
        c = [0] * len(self.palette)
        for k, v in collections.Counter(self.cells).items():
            c[k] = v
        return c

    def summary(self):
        c = self.counts()
        return {"size": list(self.size), "blocks": sum(c) - c[0], "palette": len(self.palette) - 1,
                "data_version": self.data_version, "name": self.name, "author": self.author, "format": self.fmt,
                "tiles": len(self.tiles), "entities": len(self.entities)}


def _parse_state_string(s):
    """'minecraft:oak_stairs[facing=east,half=top]' -> (name, props)."""
    s = s.strip()
    if "[" in s and s.endswith("]"):
        name, rest = s[:-1].split("[", 1)
        props = {}
        for kv in rest.split(","):
            if "=" in kv:
                k, v = kv.split("=", 1)
                props[k.strip()] = v.strip()
        return name, props
    return s, {}


def _unpack(longs, bits, n):
    """Litematica's tightly packed values (entries may span two longs) -> array of n ints."""
    g = math.gcd(64, bits)
    per, lpg = 64 // g, bits // g
    k = max(1, 512 // (per * bits) or 1)
    per, lpg = per * k, lpg * k
    mask = (1 << bits) - 1
    shifts = [i * bits for i in range(per)]
    lb = array.array("q", longs)
    if struct.pack("=q", 1) != struct.pack("<q", 1):
        lb.byteswap()
    raw = lb.tobytes()
    out = array.array("H" if bits <= 16 else "I")
    step = 8 * lpg
    frm = int.from_bytes
    ext = out.extend
    for o in range(0, len(raw), step):
        big = frm(raw[o:o + step], "little")
        ext([(big >> sh) & mask for sh in shifts])
        if len(out) >= n:
            break
    if len(out) < n:
        out.extend(array.array(out.typecode, bytes(out.itemsize * (n - len(out)))))
    del out[n:]
    return out


def _litematic(root):
    regions = root.get("Regions") or {}
    if not regions:
        raise ValueError("litematic has no regions")
    boxes = []
    for rname, r in regions.items():
        p, s = r.get("Position") or {}, r.get("Size") or {}
        px, py, pz = int(p.get("x", 0)), int(p.get("y", 0)), int(p.get("z", 0))
        sx, sy, sz = int(s.get("x", 0)), int(s.get("y", 0)), int(s.get("z", 0))
        mn = (px + (sx + 1 if sx < 0 else 0), py + (sy + 1 if sy < 0 else 0), pz + (sz + 1 if sz < 0 else 0))
        boxes.append((r, mn, (abs(sx), abs(sy), abs(sz))))
    gmin = [min(b[1][i] for b in boxes) for i in range(3)]
    gmax = [max(b[1][i] + b[2][i] for b in boxes) for i in range(3)]
    g = Grid(*(gmax[i] - gmin[i] for i in range(3)))
    g.fmt = "litematic"
    g.data_version = int(root.get("MinecraftDataVersion", 0))
    meta = root.get("Metadata") or {}
    g.name, g.author = str(meta.get("Name", "")), str(meta.get("Author", ""))
    GX, GY, GZ = g.size
    for r, mn, (sx, sy, sz) in boxes:
        pal = r.get("BlockStatePalette") or []
        gp = [g.pal(e.get("Name", "minecraft:air"), e.get("Properties")) for e in pal]
        longs = r.get("BlockStates")
        n = sx * sy * sz
        if not pal or longs is None or not n:
            continue
        bits = max(2, int(math.ceil(math.log2(len(pal)))) if len(pal) > 1 else 2)
        vals = _unpack(longs, bits, n)
        gp = gp + [0] * ((1 << bits) - len(gp))
        cells = g.cells
        mapped = array.array(cells.typecode, map(gp.__getitem__, vals))
        ox, oy, oz = mn[0] - gmin[0], mn[1] - gmin[1], mn[2] - gmin[2]
        if len(boxes) == 1 and (sx, sy, sz) == (GX, GY, GZ):
            g.cells = cells = mapped
        else:
            for y in range(sy):
                for z in range(sz):
                    dst = ((oy + y) * GZ + oz + z) * GX + ox
                    src = (y * sz + z) * sx
                    row = mapped[src:src + sx]
                    if len(boxes) == 1:
                        cells[dst:dst + sx] = row
                    else:
                        for x in range(sx):
                            if row[x]:
                                cells[dst + x] = row[x]
        for te in r.get("TileEntities") or []:
            x, y, z = int(te.get("x", 0)), int(te.get("y", 0)), int(te.get("z", 0))
            d = {k: v for k, v in te.items() if k not in ("x", "y", "z")}
            g.tiles[(ox + x, oy + y, oz + z)] = d
        for en in r.get("Entities") or []:
            pos = en.get("Pos") or [0, 0, 0]
            p = (float(pos[0]) + ox, float(pos[1]) + oy, float(pos[2]) + oz)
            d = {k: v for k, v in en.items() if k not in ("Pos", "UUID")}
            g.entities.append((p, tuple(int(math.floor(c)) for c in p), d))
    return g


def _structure(root):
    size = [int(v) for v in (root.get("size") or [0, 0, 0])]
    g = Grid(*size)
    g.fmt = "nbt"
    g.data_version = int(root.get("DataVersion", 0))
    pal = root.get("palette")
    if pal is None and root.get("palettes"):
        pal = root["palettes"][0]
    gp = [g.pal(e.get("Name", "minecraft:air"), e.get("Properties")) for e in (pal or [])]
    for b in root.get("blocks") or []:
        pos = b.get("pos") or [0, 0, 0]
        x, y, z = int(pos[0]), int(pos[1]), int(pos[2])
        st = int(b.get("state", 0))
        if 0 <= x < size[0] and 0 <= y < size[1] and 0 <= z < size[2] and 0 <= st < len(gp):
            g.cells[g.idx(x, y, z)] = gp[st]
            if b.get("nbt"):
                g.tiles[(x, y, z)] = b["nbt"]
    for en in root.get("entities") or []:
        pos = en.get("pos") or [0, 0, 0]
        bp = en.get("blockPos") or [int(math.floor(c)) for c in pos]
        g.entities.append(((float(pos[0]), float(pos[1]), float(pos[2])), tuple(int(c) for c in bp), en.get("nbt") or {}))
    return g


def _varints(b, n):
    out = array.array("I", bytes(4 * n))
    i = o = 0
    ln = len(b)
    while i < n and o < ln:
        v, shift = 0, 0
        while True:
            c = b[o]
            o += 1
            v |= (c & 0x7F) << shift
            if not c & 0x80:
                break
            shift += 7
        out[i] = v
        i += 1
    return out


def _sponge(root):
    s = root.get("Schematic", root)
    if "Blocks" in s and isinstance(s.get("Blocks"), (bytes, bytearray)):
        raise ValueError("this is an old pre-1.13 MCEdit .schematic (number ids); open it in a newer tool and save it "
                         "as .schem or .litematic")
    ver = int(s.get("Version", 1))
    sx, sy, sz = int(s.get("Width", 0)) & 0xFFFF, int(s.get("Height", 0)) & 0xFFFF, int(s.get("Length", 0)) & 0xFFFF
    g = Grid(sx, sy, sz)
    g.fmt = "schem v%d" % ver
    g.data_version = int(s.get("DataVersion", 0))
    meta = s.get("Metadata") or {}
    g.name, g.author = str(meta.get("Name", "")), str(meta.get("Author", ""))
    if ver >= 3:
        blk = s.get("Blocks") or {}
        palette, data, bents = blk.get("Palette") or {}, blk.get("Data") or b"", blk.get("BlockEntities") or []
    else:
        palette, data = s.get("Palette") or {}, s.get("BlockData") or b""
        bents = s.get("BlockEntities") or s.get("TileEntities") or []
    if not palette:
        raise ValueError("schematic has no block palette")
    gp = [0] * (max(int(v) for v in palette.values()) + 1)
    for st, i in palette.items():
        nm, pr = _parse_state_string(st)
        gp[int(i)] = g.pal(nm, pr)
    n = sx * sy * sz
    data = bytes(data)
    if len(data) == n and all(b < 128 for b in set(data)):
        vals = data
    else:
        vals = _varints(data, n)
    gp = gp + [0] * max(0, (max(vals) if len(vals) else 0) + 1 - len(gp))
    g.cells = array.array(g.cells.typecode, map(gp.__getitem__, vals))
    if len(g.cells) < n:
        g.cells.extend(array.array(g.cells.typecode, bytes(g.cells.itemsize * (n - len(g.cells)))))
    for be in bents:
        pos = be.get("Pos") or [0, 0, 0]
        d = dict(be.get("Data") or {k: v for k, v in be.items() if k not in ("Pos", "Id")})
        d["id"] = be.get("Id", d.get("id", ""))
        g.tiles[(int(pos[0]), int(pos[1]), int(pos[2]))] = d
    off = s.get("Offset") or [0, 0, 0]
    for en in s.get("Entities") or []:
        pos = en.get("Pos") or [0, 0, 0]
        p = (float(pos[0]) - (off[0] if ver >= 2 else 0), float(pos[1]) - (off[1] if ver >= 2 else 0),
             float(pos[2]) - (off[2] if ver >= 2 else 0))
        d = dict(en.get("Data") or {k: v for k, v in en.items() if k not in ("Pos", "Id")})
        d["id"] = en.get("Id", d.get("id", ""))
        g.entities.append((p, tuple(int(math.floor(c)) for c in p), d))
    return g


def parse_bytes(data, filename):
    fn = filename.lower()
    root = read_nbt(data)
    if fn.endswith(".litematic") or "Regions" in root:
        g = _litematic(root)
    elif "palette" in root or "palettes" in root:
        g = _structure(root)
    else:
        g = _sponge(root)
    return g


_CACHE = {}
_CACHE_LOCK = threading.Lock()


def load(path):
    """Parsed Grid for a file, cached by (path, mtime, size); keeps the 3 most recent."""
    st = os.stat(path)
    key = (os.path.abspath(path), st.st_mtime_ns, st.st_size)
    with _CACHE_LOCK:
        if key in _CACHE:
            _CACHE[key][0] = st.st_mtime
            return _CACHE[key][1]
    with open(path, "rb") as f:
        data = f.read()
    g = parse_bytes(data, path)
    with _CACHE_LOCK:
        _CACHE[key] = [st.st_mtime, g]
        while len(_CACHE) > 3:
            _CACHE.pop(min(_CACHE, key=lambda k: _CACHE[k][0]))
    return g


# --------------------------------------------------------------------------------------------- vanilla .nbt writer
def to_structure_nbt(g, version="1.21.4", data_version=4189):
    ren = TO_VERSION.get(version, {})
    used = {}
    pal_out = []
    blocks = []
    sx, sy, sz = g.size
    cells = g.cells
    for y in range(sy):
        for z in range(sz):
            base = (y * sz + z) * sx
            for x in range(sx):
                v = cells[base + x]
                if not v:
                    continue
                j = used.get(v)
                if j is None:
                    j = used[v] = len(pal_out)
                    name, props = g.palette[v]
                    e = {"Name": Tag(STRING, ren.get(name, name))}
                    if props:
                        e["Properties"] = Tag(COMPOUND, {k: Tag(STRING, pv) for k, pv in props.items()})
                    pal_out.append(Tag(COMPOUND, e))
                b = {"pos": Tag(LIST, (INT, [x, y, z])), "state": Tag(INT, j)}
                te = g.tiles.get((x, y, z))
                if te:
                    b["nbt"] = tagify(te)
                blocks.append(Tag(COMPOUND, b))
    ents = []
    for p, bp, nb in g.entities:
        ents.append(Tag(COMPOUND, {"pos": Tag(LIST, (DOUBLE, list(p))), "blockPos": Tag(LIST, (INT, list(bp))),
                                   "nbt": tagify(nb)}))
    root = {"DataVersion": Tag(INT, data_version), "size": Tag(LIST, (INT, [sx, sy, sz])),
            "palette": Tag(LIST, (COMPOUND, pal_out)), "blocks": Tag(LIST, (COMPOUND, blocks)),
            "entities": Tag(LIST, (COMPOUND, ents))}
    return write_nbt(root)


# ----------------------------------------------------------------------------------------------------- materials
_WALL = {"wall_torch": "torch", "soul_wall_torch": "soul_torch", "redstone_wall_torch": "redstone_torch",
         "copper_wall_torch": "copper_torch"}
_CROP = {"wheat": "wheat_seeds", "carrots": "carrot", "potatoes": "potato", "beetroots": "beetroot_seeds",
         "cocoa": "cocoa_beans", "sweet_berry_bush": "sweet_berries", "melon_stem": "melon_seeds",
         "pumpkin_stem": "pumpkin_seeds", "attached_melon_stem": "melon_seeds",
         "attached_pumpkin_stem": "pumpkin_seeds", "redstone_wire": "redstone", "tripwire": "string",
         "cave_vines": "glow_berries", "cave_vines_plant": "glow_berries", "kelp_plant": "kelp",
         "tall_seagrass": "seagrass", "big_dripleaf_stem": "big_dripleaf", "twisting_vines_plant": "twisting_vines",
         "weeping_vines_plant": "weeping_vines", "bamboo_sapling": "bamboo", "torchflower_crop": "torchflower_seeds",
         "pitcher_crop": "pitcher_pod", "powder_snow": "powder_snow_bucket", "lava": "lava_bucket",
         "water": "water_bucket", "frosted_ice": None, "fire": None, "soul_fire": None, "piston_head": None,
         "moving_piston": None, "bubble_column": None, "nether_portal": None, "end_portal": None,
         "end_gateway": None, "light": None, "barrier": "barrier"}
_COUNT_PROP = {"candles": "candles", "sea_pickle": "pickles", "turtle_egg": "eggs", "pink_petals": "flower_amount",
               "wildflowers": "flower_amount", "leaf_litter": "segment_amount", "snow": "layers"}


def item_for(name, props):
    """(item id, count) a placed block costs, or (None, 0) when it costs nothing / can't be placed."""
    n = name.split(":", 1)[-1]
    if props.get("half") == "upper" and ("door" in n or n in ("tall_grass", "large_fern", "sunflower", "lilac",
                                                                "rose_bush", "peony", "pitcher_plant", "small_dripleaf",
                                                                "tall_seagrass")):
        return None, 0
    if n.endswith("_bed") and props.get("part") == "head":
        return None, 0
    if n in ("water", "lava") and props.get("level", "0") != "0":
        return None, 0
    if n in _CROP:
        it = _CROP[n]
        return (("minecraft:" + it), 1) if it else (None, 0)
    if n in _WALL:
        return "minecraft:" + _WALL[n], 1
    for a, b in (("_wall_hanging_sign", "_hanging_sign"), ("_wall_sign", "_sign"), ("_wall_banner", "_banner"),
                 ("_wall_head", "_head"), ("_wall_skull", "_skull"), ("_wall_fan", "_fan"), ("_wall_torch", "_torch")):
        if n.endswith(a):
            return "minecraft:" + n[:-len(a)] + b, 1
    if n.startswith("potted_"):
        return "minecraft:flower_pot", 1
    if n == "candle_cake" or n.endswith("_candle_cake"):
        return "minecraft:cake", 1
    if n.endswith("_slab") and props.get("type") == "double":
        return name, 2
    for k, p in _COUNT_PROP.items():
        if n == k or (k == "candles" and n.endswith("candle")):
            try:
                return name, max(1, int(props.get(p, 1)))
            except ValueError:
                return name, 1
    return name, 1


def materials(g):
    c = g.counts()
    out = {}
    extra = {}
    for i, (name, props) in enumerate(g.palette):
        if not i or not c[i]:
            continue
        it, k = item_for(name, props)
        if it:
            out[it] = out.get(it, 0) + c[i] * k
        n = name.split(":", 1)[-1]
        if n.startswith("potted_"):
            plant = "minecraft:" + n[len("potted_"):]
            extra[plant] = extra.get(plant, 0) + c[i]
        if n == "candle_cake" or n.endswith("_candle_cake"):
            cd = "minecraft:" + (n[:-len("_cake")] if n != "candle_cake" else "candle")
            extra[cd] = extra.get(cd, 0) + c[i]
    for k, v in extra.items():
        out[k] = out.get(k, 0) + v
    return sorted(([k, v] for k, v in out.items()), key=lambda kv: -kv[1])


# ---------------------------------------------------------------------------------------------- 3D view packing
_TABLES = {}
_TABLES_LOCK = threading.Lock()


def block_table(assets_dir, version):
    """{name: [first id, [[prop, [values]]...], default offset]} from mcassets/<ver>/blocks.json, cached."""
    with _TABLES_LOCK:
        if version in _TABLES:
            return _TABLES[version]
        p = os.path.join(assets_dir, version, "blocks.json")
        with open(p, encoding="utf-8") as f:
            t = json.load(f)
        _TABLES[version] = t
        return t


def state_id(table, version, name, props):
    name = TO_VERSION.get(version, {}).get(name, name)
    e = table.get(name.split(":", 1)[-1])
    if not e:
        return None
    first, plist = e[0], e[1]
    dflt = e[2] if len(e) > 2 else 0
    if not plist:
        return first
    digits = []
    rem = dflt
    for _, vals in reversed(plist):
        digits.append(rem % len(vals))
        rem //= len(vals)
    digits.reverse()
    idx = 0
    for (k, vals), d in zip(plist, digits):
        v = props.get(k)
        j = vals.index(v) if v in vals else d
        idx = idx * len(vals) + j
    return first + idx


def unknown_blocks(g, table, version):
    out = []
    for i, (name, props) in enumerate(g.palette):
        if i and state_id(table, version, name, props) is None:
            out.append(name)
    return sorted(set(out))


def pack_box(g, table, version, ymax=None):
    """3D-view box: ox oy oz (i32) sx sy sz np (u16) palette ids (i32) cells (u16), zlib-deflated."""
    sx, sy, sz = g.size
    if max(sx, sy, sz) > 65535 or sx * sy * sz > MAX_VIEW_CELLS:
        raise ValueError("%d x %d x %d is too big for the 3D view" % (sx, sy, sz))
    ids = []
    for name, props in g.palette:
        s = state_id(table, version, name, props) if name not in AIR else 0
        ids.append(s if s is not None else state_id(table, version, "minecraft:magenta_concrete", {}) or 1)
    if len(ids) > 65535:
        raise ValueError("palette too large for the 3D view")
    head = struct.pack(">iiiHHHH", 0, 0, 0, sx, sy, sz, len(ids)) + struct.pack(">%di" % len(ids), *ids)
    cells = g.cells if g.cells.typecode == "H" else array.array("H", g.cells)
    if ymax is not None and ymax < sy:
        cut = (max(0, ymax) * sz) * sx
        cells = cells[:cut] + array.array("H", bytes(2 * (len(cells) - cut)))
    if struct.pack("=H", 1) != struct.pack(">H", 1):
        cells = array.array("H", cells)
        cells.byteswap()
    co = zlib.compressobj(6)
    return co.compress(head) + co.compress(cells.tobytes()) + co.flush()
