# Aquarius Bot Manager

<p align="center">
  <a href="https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/releases"><img src="https://img.shields.io/github/v/release/aquariusnetwork9/Aquarius-Bot-Manager?label=release&color=blue" alt="Latest release"/></a>
  <img src="https://img.shields.io/badge/Minecraft-1.21.4-brightgreen.svg" alt="Minecraft 1.21.4"/>
  <a href="https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/releases"><img src="https://img.shields.io/github/downloads/aquariusnetwork9/Aquarius-Bot-Manager/total.svg?label=downloads&color=success" alt="Downloads"/></a>
  <a href="https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/stargazers"><img src="https://img.shields.io/github/stars/aquariusnetwork9/Aquarius-Bot-Manager?label=stars&style=flat" alt="Stars"/></a>
  <a href="https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/commits/main"><img src="https://img.shields.io/github/last-commit/aquariusnetwork9/Aquarius-Bot-Manager" alt="Last commit"/></a>
  <img src="https://img.shields.io/badge/python-3.8+_stdlib_only-3776AB.svg" alt="Python stdlib only"/>
  <img src="https://img.shields.io/badge/platform-Linux_%7C_Windows-informational.svg" alt="Linux | Windows"/>
</p>

**Aquarius Bot Manager (ABM)** is a control plane for a whole host — or a whole *fleet* of hosts — of **[AquariusProxy](https://github.com/aquariusnetwork9/AquariusProxy)** and **[ZenithProxy](https://github.com/rfresh2/ZenithProxy)** bots, driven from a CLI and a web UI. Install the manager, deploy proxies, then monitor and operate them.

- **Linux:** each bot runs in its own tmux session. Pure Python stdlib + tmux — no pip installs, no Docker.
- **Windows:** double-click `Start Aquarius Bot Manager.bat`. It downloads its own Python and Java into the manager's folder and runs the bots as background processes — no command line, no installer.

AquariusProxy is a ZenithProxy fork, so they share the same launch model and config structure; this manager drives either (or a custom fork) on the same host.

> 📖 **Install guides, the full CLI/feature reference, and configuration live on the [Aquarius Bot Manager Wiki](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki).** This README is just an overview of what's here. Read **[Security](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Security)** before exposing the dashboard to anything but your own machine.

![Aquarius Bot Manager dashboard](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/dashboard.png)

*One card per bot (status, live CPU/RAM, start/stop/restart) under a host gauge strip; bulk lifecycle, Add Bot, Proxies, Files, Boxes, Share, Users and Settings are one click away. Full screenshot tour in the [wiki](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki).*

---

## Contents

- [What's new in 4.3](#whats-new-in-43)
- [What's new in 4.2](#whats-new-in-42)
- [What's new in 4.1](#whats-new-in-41)
- [What's new in 4.0](#whats-new-in-40)
- [What it does](#what-it-does)
- [Quick start](#quick-start)
- [CLI](#cli)
- [Files](#files)
- [Security](#security)
- [Development](#development)

---

## What's new in 4.3

The current release is **v4.3.0**. Full notes are on the **[Changelog](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Changelog)**.

- **Routines**: put a bot's jobs in a row, such as craft, go to the storage, build kits, trade. They go on after a disconnect or a restart. [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage#routines)
- **Timers and crash restart**: restart a bot by itself after a crash, on a schedule, or run commands on a timer. This replaces the Automation page. [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage#timers-and-crash-restart)
- **History page**: what needs attention, and the last 30 days of disconnects with their likely cause, deaths, crashes and jobs. This replaces the Activity page. [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage#history)
- **Your own database and 2b2t Stats**: a private database of what your bots see on 2b2t, set up for you, and a page to search it. [Database →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Database) · [Stats →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/2b2t-Stats)
- **Java or native**: run AquariusProxy without Java and with less memory, and switch a bot over and back from its card. [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage#java-or-native)
- **Adding bots and signing in** without the console: ZenithProxy bots are set up for you, and the Microsoft sign-in code shows on the card. [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage#adding-a-bot)
- **Help inside the dashboard**: every guide with a search, a **?** on every page, hints on buttons, and a First steps list for new installs. [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage#help)
- **Sorter** and **Villager Roller** panels, and a working **Auto Enchanter** card, on the Control Surface. [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Control-Surface)
- **Security**: users and share links never see a bot's passwords and tokens, and can only reach their own bots. Update if you share bots. [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Security)

Routines, jobs on the card, the Sorter, the Villager Roller, the native build and recording to the database need AquariusProxy 6.2.

<p align="center">
  <img src="https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/history.png" alt="History page" width="49%"/>
  <img src="https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/stats.png" alt="2b2t Stats page" width="49%"/>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/routines.png" alt="Routines" width="49%"/>
  <img src="https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/timers.png" alt="Timers and crash restart" width="49%"/>
</p>

---

## What's new in 4.2

Full notes are on the **[Changelog](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Changelog)**.

- **Discord status board**: a live board of every bot in your own Discord server, edited in place: in game, in queue, not connected, crashed and stopped. Bring your own Discord bot. [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Discord)
- **Cam Wall**: several bots' live 3D views at once, in a grid you arrange yourself. [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Cam-Wall)
- **Builder tab for big builds**: convert schematics, split a huge one into parts that several bots build together, and set AquariusProxy 6.1's new builder options (fast placing, elytra flying, storage and crafting options, material check). [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Builder)
- **Rename and Bundles**: a new viewer tab for AquariusProxy's Renamer and BundleMaker, and shulker box recolouring in the Crafter tab. [Guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Rename-and-Bundles)
- Migrating a bot to AquariusProxy now brings over the pearls saved by the PearlPlus plugin.
- A browser tab icon on every page.

The new Builder, Renamer, BundleMaker and recolouring options need AquariusProxy 6.1.

---

## What's new in 4.1

### Schematic Builder (4.1.1)

[Builder guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Builder)

A new **🏗 Builder** tab in the live viewer runs AquariusProxy's schematic builder:

- **Upload schematics from your device** into the bot's schematics folder: .litematic, .nbt and .schem (WorldEdit). .schem files are converted to .nbt so the bot can build them.
- **Textured 3D preview** with Minecraft textures for every block up to 26.3. Step through it layer by layer, or show one layer at a time, and click any block to see exactly what it is.
- **Materials list**: what the build needs, what the bot carries and what's missing, as stacks and shulkers, with a shopping list to copy.
- **Build controls**: load, set the origin, start, pause, stop, skip missing blocks, scaffold block, storage area, empties chest and restock options, with progress and time left.
- **Ghost in the live 3D view**: the build drawn where it will stand, blue for blocks still to place and red where something else is in the way.

![Builder tab](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/builder.png)

<p align="center">
  <img src="https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/builder-preview.png" alt="3D preview, layer by layer" width="49%"/>
  <img src="https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/builder-ghost.png" alt="Ghost of the build in the live 3D view" width="49%"/>
</p>

### AutoCrafter (4.1.0)

A new **🛠 Crafter** tab in the live viewer runs AquariusProxy's AutoCrafter. Tell a bot what to keep in stock and it crafts until it has that many, pulling ingredients from nearby chests and storing the results in an output chest or shulker boxes. It covers anything with a crafting recipe, plus banners, shields, firework rockets, potions, armor trims, dyed leather, decorated pots, map and book copies, tipped arrows and one-shot repairs. It needs an AquariusProxy version with the AutoCrafter module; the tab tells you if a bot doesn't have it yet. [AutoCrafter guide →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/AutoCrafter)

![Crafter tab](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/crafter.png)

### Banner and firework designers

Draw a banner with up to 6 layers and see the banner and shield as they'll look in game, with the dyes and pattern items it needs. Import a design or a `/give` command, copy the banner a bot is holding, and save one design to many bots at once. The firework designer does the same for rockets: flight time, star shapes, colours, fades, trails and twinkles.

<p align="center">
  <img src="https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/banner-designer.png" alt="Banner designer" width="49%"/>
  <img src="https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/firework-designer.png" alt="Firework designer" width="49%"/>
</p>

### Dashboard and viewer

- **Connect / Disconnect** button on every card, and a spinner while a bot changes state.
- The search, Filter and Sort bar stays pinned under the header.
- Less CPU in the browser and on the server: hidden tabs stop refreshing and cards update in place.
- The 3D view shows sign text and map art in item frames.
- Bot CPU use shows correctly on Windows, and restarting the manager no longer starts bots you stopped.

---

## What's new in 4.0

| Feature | What it adds |
| --- | --- |
| **Windows, no command line** | Double-click start file, browser setup wizard, private Python + Java, start at boot via a scheduled task, memory caps via Job Objects. [Installation →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Installation#windows) |
| **Live viewer** | A textured 3D view of what the bot sees (1st/3rd person and orbit, real mob models), a live map, and the bot's inventory: equip armor, right-click item actions, enchantment glint and armor trims. Needs AquariusProxy's viewer feed. |
| **Proxy health and route ping** | A live proxy fixer that finds and replaces dead IPs, Webshare plan types (Static Residential vs Datacenter), your own proxy pool, and route ping, which measures every proxy's route to 2b2t and hands out the best ones. A bot's IP changes only after a kick it couldn't avoid, never while it is connected. [Proxies →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Proxies) |
| **Dashboard sort & filter** | Search, one Filter menu and a Sort menu over the bot cards; each card's colour shows its state, and it shows the Minecraft account it plays as. |
| **Console autocomplete & Add Plugin** | The console suggests commands and their arguments as you type; one button installs a plugin from a `.jar` link. |
| **Appearance for everyone** | Users and share links can pick their own theme and layout; text sizes up to 3×. |
| **My Notifications** | Each person picks their own per-bot alerts on one personal ntfy topic; 22 AquariusProxy event types; self-hostable ntfy. Discord is optional. [Notifications →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Notifications) |

Still here from 3.x: the Live Control Surface, shareable guest links, public sharing through a tunnel menu, named user accounts with roles and per-module permissions, and the multi-VPS controller.

---

## What it does

A quick map of the surface — each links to its wiki page for the full guide.

- **Lifecycle & console** — start / stop / restart (per bot or all), a live console with quick-command presets and autocomplete, and a structured config/module editor with a raw-JSON fallback. [Usage →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage)
- **Add bots** — one click stands up a new AquariusProxy / ZenithProxy / custom-fork bot: ABM downloads that fork's launcher, unzips it, and registers it (the launcher self-bootstraps Java + the jar). [Configuration →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Configuration)
- **Proxies** — a host/port/user/pass editor with **bulk / best-ping** assignment, one-click **Webshare** import, a live proxy fixer and route ping to 2b2t. [Proxies →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Proxies)
- **Monitoring & caps** — whole-host and per-bot CPU/RAM/disk gauges with alert thresholds, plus enforced per-bot memory/CPU caps (cgroups on Linux; memory caps via Job Objects on Windows).
- **Jailed file manager** — browse / edit / rename / delete files (incl. upload/download and cross-box transfer), realpath-jailed to an allowlist of roots.
- **Access control** — shareable guest links, named user accounts with roles + per-bot scopes, and per-user fine-grained module/console/lifecycle permissions. [Security →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Security)
- **Multi-VPS controller** — drive your other boxes from one tab over SSH tunnels; DigitalOcean connect / provision / destroy. [Multi-VPS Controller →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Multi-VPS-Controller)
- **History** — 30 days of disconnects with reasons, queue times, deaths, crashes, jobs, proxy changes and who did what, plus a list of what needs you now. [Usage →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage#history)
- **Database** — a private PostgreSQL database of what your bots see on 2b2t (chat, joins, deaths, queue and play times). ABM sets it up, you pick the login and which bots record. [Database →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Database)
- **2b2t Stats** — what the database holds: queue and player count over time, player lookup, chat search, deaths, who is online. [2b2t Stats →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/2b2t-Stats)
- **Jobs** — each card shows what its bot is working on and how the last job ended: finished, or stopped early and why, with phone alerts. [Usage →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage#jobs)
- **Routines** — chains of jobs per bot (craft, travel, pack, trade, mine and more), each step waiting for the last one. [Usage →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage#routines)
- **Timers & crash restart** — per bot: restart after a crash, a restart schedule that waits until the bot is offline, commands on a timer and online times. [Usage →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage#timers-and-crash-restart)
- **Appearance** — themes, a custom background image, density, selectable fonts, and a selectable sidebar (icon rail / full / command center, left or right) with dedicated Fleet, History and per-bot Telemetry pages and a ⌘K command palette.
- **Self-update & backup** — in-place `git pull` self-update (bots untouched) with an "update available" badge and an optional daily timer; portable config backup/restore.
- **Help** — every guide from both wikis inside the dashboard, with a search, and a **?** on each page that opens the right one. A fresh install starts with a short list of first steps. [Usage →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage#help)
- **Live viewer** — a textured 3D view, a live map and the bot's inventory for AquariusProxy bots.
- **Builder** — upload schematics, preview them in 3D, check materials and run the bot's builder; a ghost of the build in the live 3D view. [Builder →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Builder)
- **AutoCrafter** — the Crafter tab sets what a bot crafts and where it goes, with banner, shield and firework designers. [AutoCrafter →](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/AutoCrafter)

---

## Quick start

### Linux

On a fresh Ubuntu box, **one command** installs everything (deps, the manager, systemd units, lingering for resource caps), starts the web UI, and prints the exact line to reach it:

```bash
curl -fsSL https://raw.githubusercontent.com/aquariusnetwork9/Aquarius-Bot-Manager/main/install.sh | sudo bash
```

It asks how you want to reach the UI:

- **SSH tunnel** (default, most secure) — stays on `127.0.0.1`; the installer prints a ready-to-paste `ssh -L … you@<your-ip>` line. Paste it on your computer, open `http://localhost:8765`.
- **Public HTTPS** — fronts the manager with Caddy so you just open `https://<vps>` (a domain gets a trusted cert).

There's **no CLI password step** — the first time you open the UI it walks you through creating your login, then you click **➕ Add Bot** to add your first bot. That's the whole flow.

➡️ **Manual install, scripted/non-interactive flags, `cloud-init`, node-mode, and the access modes are on the [Installation wiki page](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Installation).**

**Requirements:** `python3` (3.8+) and `tmux` (`sudo apt install tmux`). No other dependencies; the installer also adds `python3-psutil` for a fuller process view.

### Windows

1. Download this repository (**Code → Download ZIP**) and unzip it where the manager should live.
2. Double-click **`Start Aquarius Bot Manager.bat`** and click **Yes** when Windows asks.
3. The first start downloads a private Python and opens `http://127.0.0.1:8765` in your browser. The setup wizard creates your login, installs Java for the bots and offers **start at boot**.

Nothing is typed into a command line. Tested on Windows Server 2022. ➡️ [Windows install on the wiki](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Installation#windows).

---

## CLI

Everything in the UI has a headless `abm` equivalent. A taste:

```bash
abm list                       # roster + status
abm start bot1                 # or: all      (also: stop / restart / logs)
abm deploy bot1 --source aquarius   # stand up a new proxy (or: zenith / --repo owner/repo)
abm proxybulk --list "1.2.3.4:1080,5.6.7.8:1080" --mode roundrobin --restart
abm webshare import --token <KEY> --auth userpass --save-token --restart
abm node add box2 ubuntu@1.2.3.4    # register another VPS over an SSH tunnel
abm selfupdate                 # update the manager in place (bots untouched)
abm serve --host 127.0.0.1 --port 8765   # run the web UI
```

➡️ **Full command reference on the [Usage wiki page](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Usage).**

---

## Files

- `manager.py` — the program (CLI + web server, single source of truth)
- `route_rank.py` — route ping: measures each proxy's route to 2b2t and ranks them
- `bot_history.py` — History page: outages from the bots' logs, crashes, jobs, proxy changes and who did what
- `bot_database.py` — Database page: runs or connects to the PostgreSQL database the bots record into
- `bot_stats.py` — 2b2t Stats page: reads that database
- `bot_api.py` — read-only bot API (`/api/bot/...`) for status boards
- `platform_win.py` — the Windows process supervisor (background bots, scheduled task, Job Objects)
- `Start Aquarius Bot Manager.bat` / `bootstrap_win.ps1` — the Windows start file and its first-run bootstrap
- `mcassets_build.py` — bakes block/item textures for the 3D view from a Minecraft client jar
- `mcassets_fetch.py` — downloads a version's game files from Mojang and builds its textures, from the Builder tab
- `schematic_io.py` — reads .litematic / .nbt / .schem, converts to .nbt, counts materials (Builder tab)
- `schema.py` — the named settings of the Config tab, with their real place in a bot's `config.json`
- `bot_setup.py` — bot setup without questions: ZenithProxy versions and launcher settings, its live view plugin, the Microsoft sign-in and saving settings without losing the bot's own
- `abm` — short CLI wrapper (`abm restart bot1`)
- `control/` — the Live Control Surface, 3D view, Crafter tab (`abm-crafter.js`), Builder tab (`abm-builder.js`), Routines tab (`abm-routines.js`) and Timers tab (`abm-timers.js`), History page (`abm-history.js`), Database page (`abm-database.js`) and 2b2t Stats page (`abm-stats.js`), Help (`abm-help.js`), First steps (`abm-start.js`) and the tooltips (`abm-tips.js`) served by the manager
- `help/` — the guides the Help page shows, built from both wikis by `help_build.py` (rerun it when a wiki changes; needs `markdown-it-py` and `pillow`)
- `fleet.py` — **experimental** multi-droplet fleet controller (DigitalOcean); `abmfleet` is its wrapper
- `install.sh` / `cloud-init.yaml` — fresh-VPS installer + first-boot provisioning template
- `aquarius-bot-manager*.service` — systemd units (web UI + boot autostart, Linux)
- `instances.example.json` / `nodes.example.json` — config + node-registry examples

---

## Security

Dashboard access (for the owner or an admin user) is **equivalent to a shell on the box** — it runs commands inside bots, edits configs, deploys code, and browses files. Scoped roles, guest links, and per-user permissions *do* limit what a given person can reach, but the owner/admin do not.

By default the manager binds **`127.0.0.1`** and is reached over an SSH tunnel. Set a password, and if you expose it, use HTTPS. Public sharing refuses to turn on without a login. **Read the [Security wiki page](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Security) in full before exposing the dashboard.**

---

## Development

`manager.py` is a single stdlib-only file (CLI + a `ThreadingHTTPServer` whose SPA is an embedded HTML/JS string). No build step. On Windows it switches to `platform_win.py` for process control (`IS_WINDOWS`), which needs `psutil`.

```bash
python3 manager.py serve --host 127.0.0.1 --port 8765   # run the web UI locally
python3 -m py_compile manager.py                        # syntax check
python3 test_proxyfix.py . && python3 test_route_rank.py . && python3 test_history.py . && python3 test_bot_setup.py .   # proxy fixer, route ping, history, bot setup
```

The VPSes track `main` and update via `abm selfupdate` (`git pull --ff-only` + a `KillMode=process` restart, so bots survive). Tagged **[Releases](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/releases)** are cut for downloaders.

See **[Architecture & Limitations](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/wiki/Architecture-and-Limitations)** for the design and the honest list of what it does *not* do.
