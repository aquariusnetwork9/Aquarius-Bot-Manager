# Aquarius Bot Manager

Run all your [AquariusProxy](https://github.com/aquariusnetwork9/AquariusProxy) and [ZenithProxy](https://github.com/rfresh2/ZenithProxy) bots from one web dashboard. Install it on a Linux VPS or a Windows machine, deploy bots with a click, and start, watch and control them from your browser.

![Aquarius Bot Manager dashboard](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/dashboard.png)

## What it does

- **Start, stop and restart** any bot, or all of them at once. Connect or disconnect a bot from its server with one click.
- **Live console** for each bot, with quick-command buttons and autocomplete.
- **Live viewer**: a 3D view of what the bot sees, with sign text and map art, a live map and its inventory. The textures match the bot's own Minecraft version.
- **AutoCrafter**: tell a bot what to craft and how many, and design banners, shields and firework rockets in your browser. See [[AutoCrafter]].
- **Builder**: upload schematics from your device, see them in 3D with textures up to Minecraft 26.3, check the materials and let the bot build them. See [[Builder]].
- **Rename and Bundles**: rename items at an anvil, and craft, dye and pack bundles, with chests and settings set from your browser. See [[Rename and Bundles]].
- **Cam Wall**: watch several bots' live 3D views at once in a grid you arrange yourself, like a wall of security cameras. See [[Cam Wall]].
- **Discord status board**: a live board of every bot in your own Discord server, kept up to date. See [[Discord]].
- **Control Surface**: toggle modules, change settings and fly the bot from a map. See [[Control Surface]].
- **One-click deploy** of a new bot. It downloads Java and the proxy for you, or the [native build](Usage#java-or-native) that needs no Java.
- **Proxies**: give each bot its own IP, import from Webshare, replace dead proxies automatically and pick the fastest routes to 2b2t. See [[Proxies]].
- **Monitoring**: CPU, memory and disk for the machine and each bot.
- **Sort and filter** the bot list; card colours show who's in game, in queue or offline.
- **Users and share links** with their own permissions. See [[Security]].
- **Routines**: chains of jobs, such as craft, pack and trade, where each one waits for the last. See [Usage](Usage#routines).
- **Timers**: restart crashed bots by themselves, restart on a schedule, and run commands at set times. See [Usage](Usage#timers-and-crash-restart).
- **Phone alerts** through ntfy. See [[Notifications]].
- **Help built in**: every guide, with a search, and a **?** on each page that opens the right one. See [Usage](Usage#help).
- **Themes**: colours, fonts, background image and text size.
- **More than one server?** Run them all from one dashboard. See [[Multi-VPS Controller]].

## Get started

**Windows:** download the repository, double-click **Start Aquarius Bot Manager.bat** and click **Yes**. Your browser opens the setup page.

**Linux:** run the one-line installer from [[Installation]], open the dashboard and create your login.

Then follow the [first steps](Usage#first-steps) on the dashboard, or click **➕ Add Bot** to add your first bot.

## Good to know

Each manager runs the bots on its own machine. To get a different IP for each bot, use [[Proxies]]. To manage several machines, link them with the [[Multi-VPS Controller]]. See [[Architecture and Limitations]] for what it doesn't do.
