#!/usr/bin/env python3
"""Builds help/ (the guides inside the dashboard) from the two wikis. Run it before a release; ABM itself only serves
the result, so installs need none of this.

    pip install markdown-it-py pillow
    python help_build.py <folder of the ABM wiki> <folder of the AquariusProxy wiki>

help/index.json    titles, groups and headings, read when the help opens
help/search.json   the text of every section, read at the first search
help/pages/*.html  one guide each: abm-<Page>.html and ap-<Page>.html
help/img/*.webp    the wiki's screenshots, 1200 px wide
"""
import html, json, os, re, shutil, sys
from markdown_it import MarkdownIt

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "help")
ONLINE = {"abm": "https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki",
          "ap": "https://github.com/aquariusnetwork9/AquariusProxy/wiki"}
RAW = "https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/"
# (group, [page or (page, title)]). A page that isn't listed lands in "More", so a new wiki page can't get lost.
GROUPS = [
    ("Start here", ["abm-Usage", "abm-Installation", "ap-FAQ", "ap-Disconnects"]),
    ("Your bots", ["abm-Control-Surface", "abm-AutoCrafter", "abm-Builder", "abm-Rename-and-Bundles", "abm-Cam-Wall",
                   "abm-Notifications", "abm-Configuration"]),
    ("What a bot can do", ["ap-AquariusMiner", "ap-Sorter", "ap-VillagerTrader", "ap-VillagerRoller", "ap-KitMaker", "ap-Regear",
                           "ap-Enchanter", "ap-AutoCrafter", "ap-Litematica", "ap-HighwayBuilder", "ap-ElytraPilot",
                           "ap-Movement-and-Transport", "ap-PearlPlus", "ap-PearlDrop", "ap-Built-in-Plugins"]),
    ("Sharing a bot", ["ap-Discord-Bot-Setup", "ap-PearlChannel", "ap-WhisperControl", "ap-ProxyBridge", "ap-Access-Control"]),
    ("Stash shop", ["ap-OrderSystem", "ap-StashScanner", "ap-OrderFiller"]),
    ("Commands", ["ap-Command-Reference", "ap-Commands-Everyday", "ap-Commands-Modules", "ap-Commands-AquariusProxy",
                  "ap-Commands-Discord", "ap-Commands-Admin", "ap-Entity-Names"]),
    ("Running the manager", ["abm-Proxies", "abm-Security", "abm-Discord", "abm-Database", "abm-2b2t-Stats",
                             "abm-Multi-VPS-Controller", "abm-Custom-Domain", "abm-Architecture-and-Limitations"]),
    ("What's new", ["abm-Changelog", "ap-Whats-New"]),
]
TITLES = {"abm-Usage": "The dashboard", "abm-AutoCrafter": "Crafter tab", "abm-Builder": "Builder tab",
          "abm-Rename-and-Bundles": "Rename / Bundles tab", "abm-Configuration": "Bot settings and limits",
          "abm-Installation": "Installing and updating", "abm-Changelog": "Bot Manager changes",
          "ap-Whats-New": "AquariusProxy changes", "ap-FAQ": "Common questions", "ap-Home": "About AquariusProxy",
          "ap-Installation": "AquariusProxy without the manager", "abm-Home": "About the Bot Manager",
          "abm-Discord": "Discord status board", "ap-6b6t-Support": "6b6t support"}
# Pages about things only the owner and admins can open. Users and share links don't get them listed.
OWNER = {"abm-Installation", "abm-Proxies", "abm-Security", "abm-Discord", "abm-Database", "abm-2b2t-Stats",
         "abm-Multi-VPS-Controller", "abm-Custom-Domain", "abm-Architecture-and-Limitations", "abm-Changelog", "abm-Home",
         "ap-Installation", "ap-Access-Control", "ap-Discord-Bot-Setup", "ap-PearlChannel", "ap-Commands-Admin", "ap-Commands-Discord",
         "ap-Plugin-Development"}


def slug(text, seen):
    s = re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")
    n = seen.get(s, 0)
    seen[s] = n + 1
    return s if not n else f"{s}-{n}"


def plain(inline):
    return "".join(c.content for c in inline.children if c.type in ("text", "code_inline")).strip()


def main():
    dirs = {"abm": sys.argv[1], "ap": sys.argv[2]}
    from PIL import Image
    src = {}
    for w, d in dirs.items():
        for f in sorted(os.listdir(d)):
            if f.endswith(".md") and not f.startswith("_"):
                with open(os.path.join(d, f), encoding="utf-8") as fh:
                    src[f"{w}-{f[:-3]}"] = fh.read().replace("\r\n", "\n")
    shutil.rmtree(OUT, ignore_errors=True)
    os.makedirs(os.path.join(OUT, "pages"))
    os.makedirs(os.path.join(OUT, "img"))
    md = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])
    titles, heads, search, links, problems = {}, {}, [], [], []

    def image(url):
        name = url[len(RAW):] if url.startswith(RAW) else url
        path = os.path.join(dirs["abm"], os.path.basename(name))
        out = os.path.splitext(os.path.basename(name))[0] + ".webp"
        dest = os.path.join(OUT, "img", out)
        if not os.path.isfile(path):
            problems.append(f"picture not found: {url}")
            return None
        if not os.path.isfile(dest):
            im = Image.open(path).convert("RGB")
            im.thumbnail((1200, 10000))
            im.save(dest, "WEBP", quality=75, method=6)
        return out, Image.open(dest).size

    def target(page, href):
        """The help page a link leads to ("ap-Sorter#pack"), or None for a real outside link."""
        for w, base in ONLINE.items():
            if href == base or href.startswith(base + "/") or href.startswith(base + "#"):
                rest = href[len(base):].lstrip("/")
                name, _, a = rest.partition("#")
                return f"{w}-{name or 'Home'}" + (f"#{a}" if a else "")
        if re.match(r"[a-z]+:", href):
            return None
        name, _, a = href.partition("#")
        return (f"{page.split('-', 1)[0]}-{name}" if name else page) + (f"#{a}" if a else "")

    for page, text in src.items():
        text = re.sub(r"\[\[([^\]|]+)\]\]", lambda m: f"[{m[1]}]({m[1].replace(' ', '-')})", text)
        toks, seen, sec, titled = md.parse(text), {}, None, False
        heads[page] = []
        i = 0
        while i < len(toks):
            t = toks[i]
            if t.type == "heading_open":
                name, a = plain(toks[i + 1]), None
                a = slug(name, seen)
                if t.tag == "h1" and not titled:      # the help shows the title itself
                    titled, titles[page] = True, TITLES.get(page, name)
                    sec = [page, "", titles[page], ""]
                    search.append(sec)
                    del toks[i:i + 3]
                    continue
                t.attrSet("id", a)
                heads[page].append([a, name, int(t.tag[1])])
                sec = [page, a, name, ""]
                search.append(sec)
                i += 3
                continue
            if t.type == "inline":
                for c in t.children:
                    if c.type == "link_open":
                        to = target(page, c.attrs["href"])
                        if to:
                            links.append((page, to))
                            c.attrs = {"href": "#", "data-help": to}
                        else:
                            c.attrs.update(target="_blank", rel="noopener")
                    elif c.type == "image":
                        got = image(c.attrs["src"])
                        if got:
                            c.attrs.update(src=f"/help/img/{got[0]}", width=str(got[1][0]), height=str(got[1][1]), loading="lazy")
                if sec is not None:
                    sec[3] += " " + "".join(c.content if c.type in ("text", "code_inline") else " " for c in t.children if c.type != "image")
            elif t.type in ("fence", "code_block") and sec is not None:
                sec[3] += " " + t.content
            i += 1
        body = md.renderer.render(toks, md.options, {})
        body = body.replace("<table>", '<div class="hlp-tw"><table>').replace("</table>", "</table></div>")
        with open(os.path.join(OUT, "pages", page + ".html"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
    for page, to in links:
        p, _, a = to.partition("#")
        if p not in src or (a and a not in {h[0] for h in heads[p]}):
            problems.append(f"{page}: link to {to} leads nowhere")

    listed = {p for _, ps in GROUPS for p in ps}
    groups = GROUPS + [("More", sorted((p for p in src if p not in listed), key=lambda p: titles[p].lower()))]
    index = {"groups": [], "online": ONLINE}
    for g, pages in groups:
        rows = [{"id": p, "t": titles[p], "h": [h for h in heads[p] if h[2] < 4], **({"own": 1} if p in OWNER else {})}
                for p in pages if p in src or problems.append(f"no such page: {p}")]
        index["groups"].append({"g": g, "p": rows})
    dump = lambda name, d: open(os.path.join(OUT, name), "w", encoding="utf-8", newline="\n").write(
        json.dumps(d, ensure_ascii=False, separators=(",", ":")))
    dump("index.json", index)
    dump("search.json", [[p, a, t, re.sub(r"\s+", " ", x).strip()] for p, a, t, x in search])
    size = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(OUT) for f in fs)
    print(f"{len(src)} guides, {len(os.listdir(os.path.join(OUT, 'img')))} pictures, {size / 1024:.0f} KB")
    for p in problems:
        print("PROBLEM", p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
