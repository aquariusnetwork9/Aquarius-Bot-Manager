# Changelog

Downloads are on the [Releases page](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/releases). Your version shows in the dashboard header.

## v4.3.0 (latest)

**Security**
- Users and share links no longer see a bot's passwords and tokens (Discord token, database and Redis passwords, proxy login, PearlPlus API token). Those fields show blank, saving a config keeps them, and only you can change them.
- A share link or user can only reach the bots they were given. Before, a crafted link could reach another bot's live view and console.
- On Windows the manager's own passwords and tokens (proxy passwords, Webshare key, Discord board token, tunnel tokens) are encrypted on disk with the machine's key. Moving to another machine: use **Settings → System** backup ([guide](Security#passwords-and-tokens)).
- Stronger password hashing; existing logins are upgraded the next time each person logs in.
- Behind a Cloudflare tunnel, the wrong-password lockout counts each visitor separately, and the login cookie is only sent over HTTPS.
- The dashboard can't be shown inside another website's frame.

**Updating on Windows**
- **Update manager now** restarts the manager, so the new version is really running afterwards. Before, it downloaded the update and kept running the old version without saying so. Your bots stay online during the restart.
- Updating also works when the manager's folder belongs to another Windows user than the one it runs as.
- The page reloads by itself once the manager is back, and says so if something went wrong.
- Unzipped the new version over the old one? Opening `Start Aquarius Bot Manager.bat` now switches a running manager to it.

Coming from an older version on Windows: after the update, open `Start Aquarius Bot Manager.bat` once. That's only needed this time.

**Help inside the dashboard** ([guide](Usage#help))
- New **❔ Help** page with every guide from this wiki and the AquariusProxy wiki, with pictures and a search. It works without internet, because the guides come with the manager.
- A small **?** on every page, window, bot tab and Control Surface module opens the matching guide beside what you're doing.
- Users and share links get the guides for the bots, not the ones about running the manager.
- The guides make the manager's folder about 2 MB bigger.

**Alerts from the bots work now** ([guide](Notifications#alerts-from-the-bots))
- Everything you tick under **🔔 My Notifications** arrives. Before, the alerts that come from the bots themselves (combat, queue, blocked logins and more) never did. Needs AquariusProxy 6.2 on the bot.
- Ticking an alert no longer changes the bot's own ntfy settings, and a bot that changed or lost the setting gets it back within a minute.
- The bot's own alerts are back under **⋯ → Config → Notifications**.

**Hints on buttons** ([guide](Usage#help))
- Rest the mouse on a button, icon or option to see what it does. The hints show faster, are easier to read and match your theme. On a phone, press and hold.
- New hints where the name alone doesn't say enough: the icons and colours on the cards, proxy options, user roles, and the icon-only sidebar, which now shows the names of its icons.
- **⟳ Restart all** asks first, and says how many bots would lose their place in the queue.

**Adding ZenithProxy bots is easy now** ([guide](Usage#adding-a-bot))
- **➕ Add Bot** asks nothing in the console anymore. The manager fills in ZenithProxy's own setup, and the live view is on from the start.
- Pick the Minecraft version. 1.21.4 is the default.
- Older ZenithProxy bots get the live view with one click in the viewer window. No plugin to download, no commands to type.
- The native build is only offered where your server can run it.

**Sign in from the card** ([guide](Usage#signing-in-to-minecraft))
- **Sign in with Microsoft** shows the link and the code in a window. No more searching for it in the console.
- Only the bot's own sign-in message counts. Before, a player could write a fake code in chat.
- A bot whose program is waiting for an answer says so on its card, and you answer with buttons.

**Settings stick** ([guide](Configuration#a-bots-settings))
- The **Config** tab shows and saves every setting in the right place. Before, most switches there did nothing.
- A running bot takes most changes without a restart. If one needs a restart, it says so.
- Settings the bot changed itself are no longer overwritten when you save.
- **⟲ Reset settings** replaces **Re-run installer**. It keeps the login, server, proxy, port, whitelist, Discord and database, and has an **Undo**.
- Pressing Enter on an empty line works in the console on Windows.

**First steps** ([guide](Usage#first-steps))
- A new install opens with a short list on the dashboard: add a bot, sign in, connect, look through its eyes. The steps tick themselves off. **Skip** hides the list, and the Help page brings it back.

**Mask coordinates works everywhere** ([guide](Control-Surface#masking-coordinates))
- One button hides coordinates on every page: dashboard, console, config, live viewer, Control Surface, live map, 3D view and Cam Wall. Before, it only covered some boxes on the Control Surface.
- It stays on after a reload and applies to all open tabs.
- The live map hides the world map, grid and highways while coordinates are masked.

**Faster crafting and kit making** (needs AquariusProxy 6.2; nothing to set in ABM)
- The bot crafts and makes kits as fast as 2b2t allows, staying 10% under the click limit that gets players kicked. On 2b2t, 576 iron ingots became blocks in 9 seconds instead of 41.
- Kit Builder: the overview rows now show and edit the bot's real settings (template chest, radius, matching, max kits, partial kits, pausing near players, disconnect when done). Before, they showed sample values. The sample **Pacing** rows are gone.
- Kit Builder's header line shows the bot's real state instead of a sample.
- **💾 Save** no longer says settings are saved locally: settings apply the moment you change them.
- Control Surface links can open a module directly with `&m=<module>`.
- Crafter tab: new **Copy armor trim templates** option. Click the trims you want (or **All**), set how many of each, and the bot copies them all, instead of adding each template by name. Includes the netherite upgrade.

**Auto Enchanter card is live** (the header, station and plan need AquariusProxy 6.2; the settings work now)
- Every setting on the card is the bot's real value and changes it on the spot: scan area, enchantment choices for armor, boots, swords, axes, tools, bows, crossbows, tridents and maces, curses, XP bottles, limits and safety. Before, they were sample values.
- New choice **Build without books it doesn't have**: the bot leaves off enchantments the station has no book for, instead of stopping.
- The header shows what the bot is doing (gathering books, anvil step 3 of 6 on the boots, paused and why, done).
- The station panel shows where it found the gear chest, the anvil, the finished-gear chest, the book chests and the XP bottles.
- **Enchant plan** lists every item type with the enchantments it gets, the anvil levels it costs, and which books the station is missing.
- **⟳ Rescan station** looks at the station without enchanting anything. **▶ Run enchanter** also restarts a paused run.

**Villager Roller** ([guide](Control-Surface#villager-roller)) — new module on the Control Surface (needs AquariusProxy 6.2)
- The bot breaks and replaces a villager's lectern until the villager sells a book you want, buys it once so the trade stays, and goes on to the next villager.
- **Wanted** list: for each book the level, the highest price and how many villagers should sell it, with what it costs and how rare it is. **＋ Popular books** adds twelve common ones, **Lowest prices** and **Any price** set every price at once.
- Other workstations work too, for example a fletching table for stick trades.
- Shows every villager it works on, what it found and where, and the last offers it read.
- When the server doesn't answer a click on a villager, the bot clicks again, and rolls again if it stays silent.
- Villagers that have traded or already sell a max-level book are left alone.

**Villager Trading**
- Every trade in the **Trades** list has its own on/off switch. A trade whose group is off is greyed out and says so.
- When no trade is on, the panel says why the trader stands still. With AquariusProxy 6.2 the bot says it too, in its log and its reply to `trader on`.
- The header shows how many of your trades are on instead of a sample text.

**Native build of AquariusProxy** ([guide](Usage#java-or-native)) (needs AquariusProxy 6.2)
- **➕ Add Bot** and **⇪ Aquarius** (migrate from ZenithProxy) can use the native build: no Java and less memory. It can't load plugin jars.
- **⇄ Native** and **⇄ Java** on a bot's card switch an existing bot. The new build is downloaded before the bot stops, its settings and login stay, and **Roll back** brings the old build back.
- Scanning for existing bots finds native ones too.

**Switching and migrating**
- A bot that was in game goes back in by itself after a switch, a migration or a roll back. A stopped bot stays stopped.
- When the new build doesn't start on your machine, the old one comes back by itself.
- **Roll back** keeps launch settings you changed since the switch, such as the memory limit. The bot's settings at that moment are saved in a `prerollback-…` folder first.
- Migrating from ZenithProxy brings the VillagerTrader plugin's trades along, like PearlPlus's pearls, and turns the live viewer on.

**Routines** ([guide](Usage#routines)) (needs AquariusProxy 6.2)
- New **⋯ → Routines** tab: put jobs in a row, such as craft, go to the storage, build kits, trade. Each step starts when the job before it is done.
- Time limits, what to do when a step fails, rounds with a pause, and a daily start.
- A routine goes on where it was after a disconnect or a restart.

**Sorter** ([guide](Control-Surface#sorter)) (needs AquariusProxy 6.2)
- New module on the Control Surface: the bot puts what it carries into the right chests, by signs, item frames, what's already in them, or rules you type into the panel.
- Empties drop-off chests, can pick up items from the floor, and keeps its own gear.
- **📦 Put away and pack** packs loose items from the chests into shulkers and puts the full ones away.
- Two new steps for routines: **Put things away** and **Put away and pack**.

**Timers and crash restart** ([guide](Usage#timers-and-crash-restart)) — replaces the Automation page
- New ↻ switch on every bot's card: restart the bot by itself after a crash and put it back in game. It gives up after a number of tries you pick and tells you.
- New **⋯ → Timers** tab: a restart schedule that waits until the bot is offline, commands on a timer (every day, every few hours, once, or when something happens), and the times the bot should be online. Commands on a timer need AquariusProxy 6.2.
- The **Automation** page is gone. Its on-crash jobs for this server become the new switch. Other saved jobs keep running; see and delete them in **Settings → System**.

**Jobs on the card** ([guide](Usage#jobs)) (needs AquariusProxy 6.2)
- A bot's card shows what it's working on (crafting, enchanting, building, mining…) and how its last job ended: finished, or stopped early and why, for example "out of oak_log" or "output chest full".
- Two new phone alerts, **Job finished** and **Job stopped early**. They're on if you use phone alerts. Switch them in **Settings → Notifications**, or per bot under **My Notifications**.
- New **Job** filter above the cards, for example to see every bot that stopped early.

**History page** ([guide](Usage#history)) — replaces the Activity page
- **Needs attention**: crashed bots, jobs that stopped early, bots that can't log in or keep failing to get back in, and proxy problems, each with a button to deal with it.
- **Timeline** of the last 30 days: every disconnect with its reason and how long the bot was gone, queue times, deaths, crashes, restarts, jobs, proxy changes, and who started, stopped or changed a bot. Many bots dropping together, for example when the server restarts, are one line.
- Each disconnect says what probably caused it, such as doing nothing for 20 minutes or a proxy plan that ran out, and whether other bots dropped at the same moment. AquariusProxy 6.2 tells the most.
- Filter by bot, type and day. Each bot's drawer has the same list in **⋯ → History**.
- It fills itself from the bots' logs the first time, so the last 30 days are there right away.

**Your own database** ([guide](Database)) (the bots need AquariusProxy 6.2)
- New **🗄 Database** page for the owner and admins: a private database of what your bots see on 2b2t. Chat, joins and leaves, deaths, play sessions, queue times and more.
- ABM sets it up and keeps it running. You pick the username and password, then tick the bots that record. Nothing to install and no Redis needed.
- New installs come with an empty one, switched off until you want it.
- If your bots already record to a database, the page finds it and uses that one.

**2b2t Stats** ([guide](2b2t-Stats))
- New **📊 2b2t Stats** page for the owner and admins. It shows what your database holds: queue and player count over time, player lookup, chat search, deaths and who is online.

**Textured 3D view for every Minecraft version**
- The live 3D view, its pop-out and the [Cam Wall](Cam-Wall) use the textures of the bot's own Minecraft version instead of always 1.21.4.
- If this machine doesn't have them yet, the view says so and owners and admins can build them with one click. It downloads the game files from Mojang and takes a minute or two.
- ZenithProxy bots need the [ABM bridge plugin](https://github.com/aquariusnetwork9/zenith-abm-bridge/releases) for it; the newest version also covers Minecraft 26.

**Fixed**
- Bots were shown with a proxy problem when only their update check had timed out, or when somebody wrote about proxies in chat. A proxy error from before the bot got back in no longer counts either. This also fixes who **Errored only** picks on the Proxies page.
- Building 3D textures from the dashboard on Windows ended as "failed" even when it had worked.
- 💬 Discord page: the bot's picture stays current after you change it in Discord.
- Control Surface: a click could get lost without a message when the bot was just saving its settings, most often when changing several things quickly. The command now goes through, or the panel says that the bot is offline.

## v4.2.0

**Discord status board** ([guide](Discord)) — new 💬 Discord page
- Post a live board of your bots in your own Discord server: in game, in queue, not connected, crashed and stopped, with each bot's own channel linked. It edits itself in place on a timer, from every 30 seconds to every 10 minutes.
- Several boards, each with its own server, channel, title and bots: all of them, the ones linked to that server, or the ones you pick.
- Bring your own Discord bot: paste its token once. The bot shows as online with how many bots are in game and in queue.

**Cam Wall** ([guide](Cam-Wall)) — new page with several bots' live 3D views in a grid, like a wall of security cameras
- Grid from 1 × 1 to 4 × 4. Pick a bot for each slot and drag cameras to swap places.
- Each camera turns and zooms like the POV tab, with 1st person, 3rd person and orbit, and can be made to fill the wall.
- Overlays you can turn on or off one by one: bot name, in-game name, coordinates, dimension, health and food, connection status and a clock.
- Shows why a camera has no picture: offline, not connected, in queue (with the position), no signal or no 3D view.
- Saved layouts, view distance, frame rate, entities on or off, hidden top bar and full screen.
- Open from the sidebar, the header, the Client theme tabs or the command palette. Guests and other users see only their own bots.

**Rename and Bundles** ([guide](Rename-and-Bundles)) — new 🏷 Rename / Bundles tab in the live viewer
- **Renamer**: turn it on or off, add rename rules for one item, all shulker boxes or every item, set the input and output chests, a stop-after count, XP bottle use, free slots and pace.
- **BundleMaker**: turn it on or off, choose crafting, packing, bundles per holder, a dye colour and whether to pack coloured bundles, and set the leather, string, dye and output chests for automatic runs.
- Both show the bot's live status and replies. New **Renamer** and **BundleMaker** user permissions.
- Needs AquariusProxy 6.1.

**Crafter tab** ([guide](AutoCrafter#recolouring-shulker-boxes))
- New **Recolour shulker boxes** target: dye every shulker box in the nearby chests one colour, or a set number. Contents and names are kept, and missing dye is crafted from flowers. Needs AquariusProxy 6.1.

**Builder tab** ([guide](Builder#convert-split-and-build-with-several-bots))
- **Convert** a schematic to .litematic, .schem or .nbt, and **split** a huge one into parts that several bots build together. Series controls show who builds which part, count the materials and reset the parts. Fleet name and a shared schematics folder.
- New settings: fast placing, pause after each block, elytra flying and when to fly, taking just what's needed at the storage, handing back half-used shulkers, crafting what runs out, extra shulkers for the ender chest, and a material check.
- All of these need AquariusProxy 6.1.

**Migrating bots to AquariusProxy**
- Pearls saved by the PearlPlus plugin are carried over into AquariusProxy's built-in PearlPlus.

**Everywhere**
- A browser tab icon on every page, including sign-in and first-run setup, plus home-screen icons.

## v4.1.1

**Schematic Builder** ([guide](Builder)) — new 🏗 Builder tab in the live viewer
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

## v4.1.0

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
