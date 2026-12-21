# Changelog

Downloads are on the [Releases page](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/releases). Your version shows in the dashboard header.

## v4.1.1-dev (test build)

Not a release. For testing only.

**Schematic Builder** (new 🏗 Builder tab in the live viewer)
- **Upload schematics from your device** straight into the bot's schematics folder: drag and drop or pick files. Takes .litematic, .nbt, .schem and Sponge .schematic; .schem files are converted to .nbt so the bot can build them.
- **Textured 3D preview** of any schematic with Minecraft textures up to 26.3: turn, zoom and move around it, step through it layer by layer or show one layer at a time, and click a block to see exactly what it is.
- **Materials list**: everything the build needs, what the bot carries, what's missing and how many stacks or shulkers that is. Copy the missing items as a shopping list.
- **Build controls**: load a file, set the origin (the bot's position or typed coordinates), start, pause, stop, skip missing blocks, scaffold block, reach, storage area, empties chest, shulkers per trip and restock options, with a progress bar and time left.
- **Ghost in the live 3D view**: the loaded schematic shows where it will be built, blue for blocks still to place and red where a different block is in the way.
- Warns when a schematic uses blocks that don't exist in 1.21.4.
- The owner can build the 26.3 textures from the Builder tab with one click; nothing to install.

**Live viewer**
- Stairs, walls and other rotated blocks now line their textures up the way the game does.
- Block items (stairs, slabs, planks, grass...) show as small 3D blocks in inventories and lists, like in the game.

**Dashboard**
- Tighter header spacing; the Client theme header no longer shows a scrollbar.

## v4.1.0 (latest)

**AutoCrafter** ([guide](AutoCrafter))
- New **Crafter** tab in the live viewer for bots with the AquariusProxy AutoCrafter: turn it on or off, pick what to craft and how many, choose the output chest, source chests, free slots and crafting stations, and keep a minimum of any ingredient.
- **Banner designer**: pick a base colour and up to 6 patterns with a live preview of the banner and shield, see the dyes you need, import a design or a /give command, copy a banner the bot is holding, and save the design to several bots at once.
- **Firework designer**, plus forms for potions, armor trims, maps, books, tipped arrows, dyed leather, pots and repairs.

**Live viewer**
- The **3D view** shows sign text and map art in item frames (needs the matching AquariusProxy update).
- The inventory only reloads when something in it changes.

**Dashboard**
- Bot cards have a **Connect / Disconnect** button and show a spinner while a bot changes state.
- The search, Filter and Sort bar stays pinned under the header while you scroll.
- Long Minecraft names shrink to fit their card.
- Users who aren't admins see machine and bot usage as percentages.
- The dashboard uses less CPU: hidden tabs stop refreshing and cards update in place.
- Bot CPU use now shows correctly on Windows.
- Restarting the manager no longer starts bots you stopped.
- Account skins load more reliably.

## v4.0.15

**Windows**
- Runs on Windows with no command line: double-click the start file, click **Yes**, and set up the rest in your browser. Python and Java download by themselves, and it can start at boot.

**Dashboard**
- **Sort and filter** the bot list by status, connection, route, account and more.
- **Card colours** show each bot's state: green in game, yellow in queue, orange reconnecting, red offline, grey stopped.
- Each card shows the **Minecraft account** the bot plays as.
- The bot count stays in the header instead of scrolling away.
- Two bigger text sizes, **Bigger** and **HUGE**.
- Users and share links can pick their own **theme, layout and text size**.
- **Add Plugin** button: install a plugin on a bot from a link.
- Queue positions stay current without typing into the bot's console.

**Live viewer**
- **Textured 3D view** of what the bot sees, with real mobs, players, skins, armor and items, in first person, third person or a free camera.
- **Inventory actions**: click armor to put it on or take it off; right-click any item to equip, swap, hold or drop it.
- Enchantment glint and armor trims show on items.
- **Console autocomplete** for commands as you type.
- **Pearl Stasis** shows the bot's real pearls by player, with Load, Add and Delete.

**Proxies**
- **Live proxy fixer** replaces dead proxies automatically, and tests that each proxy's login works.
- **Route ping** measures every proxy's real route to 2b2t and always hands out the fastest free one.
- A bot's IP is only changed when it got kicked for something it couldn't avoid, and never while it's in queue or in game.
- A bot that keeps getting dropped through the same proxy gets a new one right after the drop.
- Webshare import tells **Static Residential** and **Datacenter** plans apart, with an option to use every plan as one pool.
- Your own proxies can be listed, are handed out first and are never swapped away.
- A bot that loses priority queue goes back to its own proxy right away.

**Fixes**
- Connection state now comes from the bot's real connection, so bots no longer show the wrong online/offline state.
- New bots each get their own port instead of all using the default.
- A restart no longer leaves a connected bot offline.

## v4.0.0

- **🔔 My Notifications**: each person picks which bots and alerts they get, on their own phone topic.
- Bots can send **22 kinds of alerts** (combat, queue, proxy security, account and more), up from 4.
- Phone alerts through **ntfy** replace Discord. Discord still works as an option; Apprise adds Telegram, Slack and others.
- Use your own ntfy server.
- The box switcher is a proper dropdown, and offline boxes reconnect before switching.
- Dropdowns follow your theme.

## Earlier versions

- **3.x**: the Control Surface with live module settings, list editors for trades, trips, pearls and kits, the fullscreen satellite map, ZenithProxy support through a plugin, one-click migrate from ZenithProxy to AquariusProxy, user accounts with roles and per-module permissions, share links, and public sharing through Cloudflare, Tailscale or ngrok.
- **2.x**: the live viewer with a map and first-person view.
- **1.x**: the first release, then Webshare import, proxy health checks, self-update, backups, the Multi-VPS controller, themes, sidebar layouts, the command palette and Automation.
