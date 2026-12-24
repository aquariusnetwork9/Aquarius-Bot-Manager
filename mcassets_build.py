"""Bake Minecraft block models + textures into a compact bundle for the textured 3D viewer.

Reads the official client jar (block models, blockstates, textures) and the vanilla data-generator
`blocks.json` report (block-state id -> block name + properties), then writes, into an output folder:

  models.json    {"tex": [texture names], "anim": [frame counts], "models": [[quad...]...],
                  "state": [model index per state id (-1 = nothing to draw)], "flags": [...], "tint": [...]}
  textures.json  {texture name: base64 PNG}

Each quad is a flat list: 4 x (x, y, z, u, v)  (block-local 0..1 / texture-local 0..1), then
texture index, cullface (0..5 or -1), shade (0/1), tintindex (-1 or >=0).
Faces: 0=down 1=up 2=north 3=south 4=west 5=east (vanilla Direction order).

Mojang's textures are copyrighted: the output is generated locally from the user's own jar and only served
to logged-in dashboard users. Never commit the output folder.

Usage:  python mcassets_build.py <client.jar> <blocks.json> <out_dir> [version]
"""
import base64
import json
import math
import os
import sys
import zipfile

FACES = ["down", "up", "north", "south", "west", "east"]
FACE_NORMAL = {"down": (0, -1, 0), "up": (0, 1, 0), "north": (0, 0, -1),
               "south": (0, 0, 1), "west": (-1, 0, 0), "east": (1, 0, 0)}

# Translucent (alpha-blended) render layer. Everything else is opaque/cutout (alpha-tested).
TRANSLUCENT = ("water", "ice", "slime_block", "honey_block", "nether_portal", "stained_glass",
               "tinted_glass", "bubble_column")
# Blocks that never hide their neighbours even when shaped as a full cube.
NON_OCCLUDING = ("leaves", "glass", "ice", "slime_block", "honey_block", "spawner", "barrier",
                 "beacon", "mangrove_roots", "powder_snow", "trial_spawner", "vault", "copper_grate",
                 "scaffolding", "chorus", "iron_bars", "frogspawn", "light")

# Entity textures (mob skins, block-entity textures, armor, orbs...) packed by the browser into the entity part of the
# atlas at their native size. Exact names, then whole folders (prefixes).
ENTITY_TEXTURES = ("entity/piglin/zombified_piglin", "entity/piglin/piglin", "entity/piglin/piglin_brute",
                   "entity/zombie/zombie", "entity/zombie/husk", "entity/zombie/drowned",
                   "entity/player/wide/steve", "entity/player/slim/alex",
                   "entity/skeleton/skeleton", "entity/skeleton/wither_skeleton", "entity/skeleton/stray",
                   "entity/skeleton/bogged", "entity/creeper/creeper", "entity/enderman/enderman",
                   "entity/spider/spider", "entity/spider/cave_spider", "entity/cow/cow", "entity/cow/red_mooshroom",
                   "entity/pig/pig", "entity/sheep/sheep", "entity/sheep/sheep_fur", "entity/chicken",
                   "entity/villager/villager", "entity/wandering_trader", "entity/iron_golem/iron_golem",
                   "entity/ghast/ghast", "entity/blaze", "entity/slime/slime", "entity/slime/magmacube",
                   "entity/experience_orb", "entity/projectiles/arrow", "entity/projectiles/spectral_arrow",
                   "entity/equipment/wings/elytra")
ENTITY_TEXTURE_DIRS = ("entity/chest/", "entity/shulker/shulker", "entity/bed/", "entity/equipment/humanoid/",
                       "entity/equipment/humanoid_leggings/")
SIGN_WOODS = ("oak", "spruce", "birch", "jungle", "acacia", "dark_oak", "mangrove", "cherry", "bamboo", "crimson",
              "warped", "pale_oak")
COLORS = ("white", "orange", "magenta", "light_blue", "yellow", "lime", "pink", "gray", "light_gray", "cyan",
          "purple", "blue", "brown", "green", "red", "black")
FACING4 = {"south": 0, "west": 1, "north": 2, "east": 3}
FACING6 = {"down": 0, "up": 1, "north": 2, "south": 3, "west": 4, "east": 5}

GRASS = 0x91BD59
FOLIAGE = 0x77AB2F
TINTS = {
    "grass_block": GRASS, "short_grass": GRASS, "tall_grass": GRASS, "fern": GRASS, "large_fern": GRASS,
    "potted_fern": GRASS, "sugar_cane": GRASS, "pink_petals": GRASS,
    "oak_leaves": FOLIAGE, "jungle_leaves": FOLIAGE, "acacia_leaves": FOLIAGE, "dark_oak_leaves": FOLIAGE,
    "mangrove_leaves": 0x92C648, "vine": FOLIAGE, "spruce_leaves": 0x619961, "birch_leaves": 0x80A755,
    "lily_pad": 0x208030, "water": 0x3F76E4, "water_cauldron": 0x3F76E4, "bubble_column": 0x3F76E4,
    "attached_pumpkin_stem": 0xE0C71C, "attached_melon_stem": 0xE0C71C,
}


def rl(name, kind):
    """'minecraft:block/stone' or 'block/stone' -> zip path."""
    if ":" in name:
        ns, path = name.split(":", 1)
    else:
        ns, path = "minecraft", name
    if kind == "model":
        return "assets/%s/models/%s.json" % (ns, path)
    if kind == "blockstate":
        return "assets/%s/blockstates/%s.json" % (ns, path)
    return "assets/%s/textures/%s.png" % (ns, path)


def short_tex(name):
    return name.split(":", 1)[-1]


class Baker:
    def __init__(self, jar):
        self.z = zipfile.ZipFile(jar)
        self.names = set(self.z.namelist())
        self.model_cache = {}
        self.tex_index = {}
        self.tex_list = []
        self.anim = []

    def read_json(self, path):
        if path not in self.names:
            return None
        return json.loads(self.z.read(path))

    def model(self, name):
        """Fully inherited model: {'textures': {...}, 'elements': [...], 'ao': bool}."""
        key = name if ":" in name else "minecraft:" + name
        if key in self.model_cache:
            return self.model_cache[key]
        raw = self.read_json(rl(key, "model")) or {}
        if "parent" in raw:
            base = self.model(raw["parent"])
            tex = dict(base["textures"])
            elements = base["elements"]
            ao = base["ao"]
        else:
            tex, elements, ao = {}, None, True
        tex.update({k: (v.get("sprite", "") if isinstance(v, dict) else v) for k, v in raw.get("textures", {}).items()})
        if "elements" in raw:
            elements = raw["elements"]
        if "ambientocclusion" in raw:
            ao = bool(raw["ambientocclusion"])
        m = {"textures": tex, "elements": elements, "ao": ao}
        self.model_cache[key] = m
        return m

    def resolve_tex(self, textures, ref, depth=0):
        while ref.startswith("#") and depth < 12:
            ref = textures.get(ref[1:], "")
            depth += 1
        return ref or None

    def tex_id(self, name):
        name = short_tex(name)
        if name not in self.tex_index:
            self.tex_index[name] = len(self.tex_list)
            self.tex_list.append(name)
            meta = self.read_json(rl(name, "texture") + ".mcmeta")
            frames = 1
            if meta and "animation" in meta:
                frames = 0      # unknown until the browser sees the image height; 0 = "animated strip"
            self.anim.append(frames)
        return self.tex_index[name]

    # ------------------------------------------------------------------ geometry
    @staticmethod
    def rot_point(p, origin, axis, angle, rescale):
        a = math.radians(angle)
        c, s = math.cos(a), math.sin(a)
        x, y, z = p[0] - origin[0], p[1] - origin[1], p[2] - origin[2]
        if axis == "x":
            y, z = y * c - z * s, y * s + z * c
        elif axis == "y":
            x, z = x * c + z * s, -x * s + z * c
        else:
            x, y = x * c - y * s, x * s + y * c
        if rescale and angle % 90:
            k = 1.0 / math.cos(math.radians(abs(angle)))
            if axis == "x":
                y, z = y * k, z * k
            elif axis == "y":
                x, z = x * k, z * k
            else:
                x, y = x * k, y * k
        return [x + origin[0], y + origin[1], z + origin[2]]

    @staticmethod
    def rot_euler(p, origin, r):
        x, y, z = p[0] - origin[0], p[1] - origin[1], p[2] - origin[2]
        a = math.radians(float(r.get("z", 0)))
        c, s = math.cos(a), math.sin(a)
        x, y = x * c - y * s, x * s + y * c
        a = math.radians(float(r.get("y", 0)))
        c, s = math.cos(a), math.sin(a)
        x, z = x * c + z * s, -x * s + z * c
        a = math.radians(float(r.get("x", 0)))
        c, s = math.cos(a), math.sin(a)
        y, z = y * c - z * s, y * s + z * c
        return [x + origin[0], y + origin[1], z + origin[2]]

    @staticmethod
    def lock_uv(p, face):
        x, y, z = p
        return {"down": (x, 1 - z), "up": (x, z), "north": (1 - x, 1 - y), "south": (x, 1 - y),
                "west": (z, 1 - y), "east": (1 - z, 1 - y)}[face]

    @staticmethod
    def rot_variant(p, vx, vy):
        """Blockstate rotation: x first (around X), then y (around Y), both clockwise looking from +axis... the
        vanilla convention is a rotation of -angle; done about the block centre."""
        x, y, z = p[0] - 0.5, p[1] - 0.5, p[2] - 0.5
        for _ in range((vx // 90) % 4):
            y, z = z, -y          # blockstate x=90 turns the model's top to face north (piston facing=north)
        for _ in range((vy // 90) % 4):
            x, z = -z, x          # y rotation by 90 clockwise seen from above (north -> east)
        return [x + 0.5, y + 0.5, z + 0.5]

    @staticmethod
    def rot_dir(d, vx, vy):
        n = FACE_NORMAL[d]
        x, y, z = n
        for _ in range((vx // 90) % 4):
            y, z = z, -y
        for _ in range((vy // 90) % 4):
            x, z = -z, x
        for k, v in FACE_NORMAL.items():
            if v == (x, y, z):
                return k
        return d

    @staticmethod
    def face_corners(f, t, face):
        """4 corners (x,y,z in 0..16) of an element face, in the vanilla vertex order matching uv corners:
        (u0,v0) (u0,v1) (u1,v1) (u1,v0)."""
        x0, y0, z0 = f
        x1, y1, z1 = t
        return {
            "down":  [(x0, y0, z1), (x0, y0, z0), (x1, y0, z0), (x1, y0, z1)],
            "up":    [(x0, y1, z0), (x0, y1, z1), (x1, y1, z1), (x1, y1, z0)],
            "north": [(x1, y1, z0), (x1, y0, z0), (x0, y0, z0), (x0, y1, z0)],
            "south": [(x0, y1, z1), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1)],
            "west":  [(x0, y1, z0), (x0, y0, z0), (x0, y0, z1), (x0, y1, z1)],
            "east":  [(x1, y1, z1), (x1, y0, z1), (x1, y0, z0), (x1, y1, z0)],
        }[face]

    @staticmethod
    def default_uv(f, t, face):
        x0, y0, z0 = f
        x1, y1, z1 = t
        return {
            "down": [x0, 16 - z1, x1, 16 - z0], "up": [x0, z0, x1, z1],
            "north": [16 - x1, 16 - y1, 16 - x0, 16 - y0], "south": [x0, 16 - y1, x1, 16 - y0],
            "west": [z0, 16 - y1, z1, 16 - y0], "east": [16 - z1, 16 - y1, 16 - z0, 16 - y0],
        }[face]

    def bake_model(self, name, vx=0, vy=0, uvlock=False):
        m = self.model(name)
        quads = []
        for el in (m["elements"] or []):
            f, t = el["from"], el["to"]
            rot = el.get("rotation")
            for face, fd in el.get("faces", {}).items():
                if face not in FACE_NORMAL:
                    continue
                tex = self.resolve_tex(m["textures"], fd.get("texture", ""))
                if not tex:
                    continue
                uv = fd.get("uv") or self.default_uv(f, t, face)
                u0, v0, u1, v1 = [c / 16.0 for c in uv]
                uvs = [(u0, v0), (u0, v1), (u1, v1), (u1, v0)]
                r = (int(fd.get("rotation", 0)) // 90) % 4
                uvs = uvs[r:] + uvs[:r]
                pts = []
                for c in self.face_corners(f, t, face):
                    p = [c[0] / 16.0, c[1] / 16.0, c[2] / 16.0]
                    if rot:
                        o = [v / 16.0 for v in rot.get("origin", [8, 8, 8])]
                        if "axis" in rot:
                            p = self.rot_point(p, o, rot["axis"], rot.get("angle", 0), rot.get("rescale", False))
                        else:
                            p = self.rot_euler(p, o, rot)
                    p = self.rot_variant(p, vx, vy)
                    pts.append(p)
                if uvlock and (vx % 360 or vy % 360):
                    nd = self.rot_dir(face, vx, vy)
                    lu = [self.lock_uv(pp, nd) for pp in pts]
                    us, vs = [a for a, _ in lu], [b for _, b in lu]
                    span_u, span_v = max(us) - min(us), max(vs) - min(vs)
                    if span_u > 1e-6 and span_v > 1e-6:
                        uvs = lu
                cull = fd.get("cullface")
                cull_i = FACES.index(self.rot_dir(cull, vx, vy)) if cull in FACE_NORMAL else -1
                q = []
                for p, (u, v) in zip(pts, uvs):
                    q += [round(p[0], 4), round(p[1], 4), round(p[2], 4), round(u, 4), round(v, 4)]
                q += [self.tex_id(tex), cull_i, 0 if el.get("shade") is False else 1, int(fd.get("tintindex", -1))]
                quads.append(q)
        return quads

    @staticmethod
    def is_full_cube(quads):
        """6 culled faces each covering a whole side of the unit cube = this state hides neighbours' faces."""
        axis_of = {0: 1, 1: 1, 2: 2, 3: 2, 4: 0, 5: 0}
        seen = set()
        for q in quads:
            d = q[21]
            if d < 0:
                continue
            cs = [q[0:20:5], q[1:20:5], q[2:20:5]]
            ax = axis_of[d]
            others = [i for i in range(3) if i != ax]
            if all(min(cs[i]) <= 0.001 and max(cs[i]) >= 0.999 for i in others):
                seen.add(d)
        return len(seen) == 6


def matches(when, props):
    if "OR" in when:
        return any(matches(w, props) for w in when["OR"])
    if "AND" in when:
        return all(matches(w, props) for w in when["AND"])
    for k, v in when.items():
        if str(props.get(k)) not in str(v).split("|"):
            return False
    return True


def variant_match(key, props):
    if key in ("", "normal"):
        return True
    for kv in key.split(","):
        k, _, v = kv.partition("=")
        if str(props.get(k)) != v:
            return False
    return True


def block_entity(short, props):
    """Blocks whose look comes from an entity renderer: [kind, entity texture, a, b] or None."""
    f4 = FACING4.get(props.get("facing"), 0)
    if short in ("chest", "trapped_chest"):
        t = {"single": 0, "left": 1, "right": 2}.get(props.get("type", "single"), 0)
        base = "entity/chest/" + ("normal" if short == "chest" else "trapped")
        return ["chest", base + ("", "_left", "_right")[t], f4, t]
    if short == "ender_chest":
        return ["chest", "entity/chest/ender", f4, 0]
    if short.endswith("shulker_box"):
        color = short[:-len("_shulker_box")] if short != "shulker_box" else ""
        return ["shulker", "entity/shulker/shulker" + ("_" + color if color else ""),
                FACING6.get(props.get("facing"), 1), 0]
    if short.endswith("_bed") and short[:-4] in COLORS:
        return ["bed", "entity/bed/" + short[:-4], f4, 1 if props.get("part") == "head" else 0]
    for w in SIGN_WOODS:
        if short == w + "_sign":
            return ["sign", "entity/signs/" + w, int(props.get("rotation", 0)), 0]
        if short == w + "_wall_sign":
            return ["sign", "entity/signs/" + w, f4, 1]
    return None


def find_item_model(node):
    """1.21.4 item definition -> (model name or None). Takes the plain/fallback branch of selects/conditions."""
    if not isinstance(node, dict):
        return None
    t = str(node.get("type", "")).split(":")[-1]
    if t == "model":
        return node.get("model")
    if t == "special":
        return node.get("base")
    for k in ("fallback", "on_false", "on_true"):
        if k in node:
            r = find_item_model(node[k])
            if r:
                return r
    for k in ("models", "cases", "entries"):
        for c in node.get(k) or []:
            r = find_item_model(c.get("model", c) if isinstance(c, dict) else c)
            if r:
                return r
    return None


def bake_items(b, models, model_idx):
    """item name -> ["s", layer tex ids...] (flat sprite) or ["m", model index] (block-shaped)."""
    def chain(name, depth=0):
        key = name if ":" in name else "minecraft:" + name
        raw = b.read_json(rl(key, "model")) or {}
        out = [key.split(":", 1)[1]]
        if "parent" in raw and depth < 16:
            out += chain(raw["parent"], depth + 1)
        return out
    items = {}
    pre = "assets/minecraft/items/"
    for pth in sorted(n for n in b.names if n.startswith(pre) and n.endswith(".json")):
        name = pth[len(pre):-5]
        mdl = find_item_model((b.read_json(pth) or {}).get("model"))
        if not mdl:
            continue
        ch = chain(mdl)
        m = b.model(mdl)
        if "builtin/generated" in ch:
            layers = []
            for i in range(4):
                t = b.resolve_tex(m["textures"], "#layer%d" % i)
                if not t:
                    break
                layers.append(b.tex_id(t))
            if layers:
                items[name] = ["s"] + layers
                continue
        if m["elements"]:
            quads = b.bake_model(mdl)
            if quads:
                key = json.dumps(quads, separators=(",", ":"))
                if key not in model_idx:
                    model_idx[key] = len(models)
                    models.append(quads)
                items[name] = ["m", model_idx[key]]
                continue
        t = b.resolve_tex(m["textures"], "#particle")
        if t:
            items[name] = ["s", b.tex_id(t)]
    return items


def name_table(blocks):
    """block name -> [first state id, [[property, [values...]] ...]] with properties in id order (sorted by name)."""
    out = {}
    for bname, bdef in blocks.items():
        props = bdef.get("properties", {})
        first = min(s["id"] for s in bdef["states"])
        dflt = next((s["id"] for s in bdef["states"] if s.get("default")), first) - first
        out[bname.split(":", 1)[1]] = [first, [[k, props[k]] for k in sorted(props)], dflt]
    return out


def main(jar, report, out, version="1.21.4"):
    b = Baker(jar)
    try:
        _bake(b, report, out, version)
    finally:
        b.z.close()        # Windows can't delete the downloaded jar afterwards while it is still open


def _bake(b, report, out, version):
    blocks = json.load(open(report))
    nstates = 1 + max(s["id"] for v in blocks.values() for s in v["states"])
    state_model = [-1] * nstates
    flags = [0] * nstates      # bit0 occludes, bit1 translucent, bit2 water, bit3 lava, bit4 no-AO, bits8..11 level
    tint = [-1] * nstates
    models, model_idx = [], {}
    be = {}                    # state id -> [kind, entity texture, a, b] for blocks drawn like entities (chests...)
    for bname, bdef in blocks.items():
        short = bname.split(":", 1)[1]
        bs = b.read_json(rl(bname, "blockstate"))
        for st in bdef["states"]:
            props = st.get("properties", {})
            parts = []
            if bs and "variants" in bs:
                for key, val in bs["variants"].items():
                    if variant_match(key, props):
                        parts.append(val[0] if isinstance(val, list) else val)
                        break
            elif bs and "multipart" in bs:
                for case in bs["multipart"]:
                    if "when" not in case or matches(case["when"], props):
                        a = case["apply"]
                        parts.append(a[0] if isinstance(a, list) else a)
            quads = []
            noao = False
            for p in parts:
                quads += b.bake_model(p["model"], int(p.get("x", 0)), int(p.get("y", 0)), bool(p.get("uvlock")))
                noao = noao or not b.model(p["model"])["ao"]
            f = 0
            if quads and Baker.is_full_cube(quads) and not any(k in short for k in NON_OCCLUDING):
                f |= 1
            if any(k in short for k in TRANSLUCENT):
                f |= 2
            if short in ("water", "bubble_column") or props.get("waterlogged") == "true" or \
                    short in ("kelp", "kelp_plant", "seagrass", "tall_seagrass"):
                f |= 4
            if short == "lava":
                f |= 8
            if noao:
                f |= 16
            if "level" in props and short in ("water", "lava"):
                f |= (int(props["level"]) & 15) << 8
            flags[st["id"]] = f
            k = None if quads else block_entity(short, props)
            if k:
                be[st["id"]] = k
            if short in TINTS:
                tint[st["id"]] = TINTS[short]
            elif short == "redstone_wire":
                p = int(props.get("power", 0)) / 15.0
                tint[st["id"]] = (int(255 * (0.3 + 0.7 * p)) << 16) | (int(255 * max(0, p * p * 0.7 - 0.5)) << 8)
            elif short in ("pumpkin_stem", "melon_stem"):
                a = int(props.get("age", 0))
                tint[st["id"]] = ((a * 32) << 16) | ((255 - a * 8) << 8) | (a * 4)
            if not quads:
                continue
            key = json.dumps(quads, separators=(",", ":"))
            if key not in model_idx:
                model_idx[key] = len(models)
                models.append(quads)
            state_model[st["id"]] = model_idx[key]
    for extra in ("block/water_still", "block/water_flow", "block/lava_still", "block/lava_flow",
                  "block/item_frame", "block/glow_item_frame"):
        b.tex_id(extra)
    items = bake_items(b, models, model_idx)
    textures = {}
    ent_names = list(ENTITY_TEXTURES)
    for pth in sorted(b.names):
        if pth.startswith("assets/minecraft/textures/entity/") and pth.endswith(".png"):
            nm = pth[len("assets/minecraft/textures/"):-4]
            if any(nm.startswith(d) for d in ENTITY_TEXTURE_DIRS) or \
                    (nm.startswith("entity/signs/") and nm.count("/") == 2):
                ent_names.append(nm)
    ent_names = [n for n in dict.fromkeys(ent_names)]
    for name in ent_names:                # entity textures (not part of the block slot list)
        pth = rl(name, "texture")
        if pth in b.names:
            textures[name] = base64.b64encode(b.z.read(pth)).decode("ascii")
    for name in b.tex_list:
        p = rl(name, "texture")
        if p in b.names:
            textures[name] = base64.b64encode(b.z.read(p)).decode("ascii")
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "models.json"), "w") as fh:
        json.dump({"version": version, "blocks": name_table(blocks), "tex": b.tex_list, "anim": b.anim, "models": models,
                   "state": state_model, "flags": flags, "tint": tint, "be": be, "items": items,
                   "ent": [n for n in ent_names if n in textures]}, fh, separators=(",", ":"))
    with open(os.path.join(out, "blocks.json"), "w") as fh:
        json.dump(name_table(blocks), fh, separators=(",", ":"))
    with open(os.path.join(out, "textures.json"), "w") as fh:
        json.dump(textures, fh, separators=(",", ":"))
    print("states %d, unique models %d, textures %d (%d block slots), items %d, block entities %d" % (
        nstates, len(models), len(textures), len(b.tex_list), len(items), len(be)))


if __name__ == "__main__":
    main(*sys.argv[1:5])
