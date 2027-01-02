# Control Surface

The Control Surface is a live control panel for one bot: every module with an on/off switch, its settings, the bot's health and position, a command box and a map you can click to fly to.

![Control Surface](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/control-v1-mission-control.png)

## Opening it

Click **👁** on a bot's card, go to the **Control** tab and click **⛶ Open full control surface**.

Pick one of three looks from the dropdown at the top: **Mission Control** (the default), **Aurora Glass** or **Console Pro**. Your choice is remembered.

## What you can do

- **Turn modules on and off**, and see which are running.
- **Change a module's settings.** Open a module and use its **⚙ Live configuration** panel. Changes apply to the bot right away. In a module's overview, rows marked with a green **●** show the bot's real values and change them too; the Kit Builder's are all live.
- **Link straight to a module**: add `&m=<module>` to the address, for example `&m=kitmaker`.
- **Edit lists**: villager trades and trade groups, saved elytra trips, pearl stasis spots, kit templates, and item lists (Auto Eat foods, Auto Drop, Auto Miner ores and so on). The **📍** button fills in the coordinates of the block the bot is looking at.
- **Run any console command** and see the result.
- **Watch the bot**: health, food, position, dimension and speed, live.

## Villager Roller

![Villager Roller](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/roller.png)

Rolls new villagers until they sell the books you want. Open **🎲 Villager Roller** in the module list. The bot needs an AquariusProxy version that has the module; if it doesn't, the panel says so.

1. Put unemployed villagers or librarians that have never traded next to a lectern each, and stand the bot within reach of the lecterns. A villager that can't walk away works best.
2. Give the bot an axe, one or two spare lecterns, loose emeralds and a few books.
3. Under **Wanted**, add the books. Set the level, the highest price and how many villagers should sell each one.
4. **⟳ Look for villagers** shows which villagers it would roll, without breaking anything.
5. **▶ Start rolling**.

For every villager the bot reads the offers first. If nothing on the list is there, it breaks the lectern, waits until the villager has lost its job, puts the lectern back and reads the new offers. When it finds something, it buys it once, because a villager that has traded keeps its offers for good. Then it goes on to the next one, and stops when the list is complete or there are no villagers left.

- **Villagers that are safe**: any that have traded, any that already sell something on your list, and any that sell a book at its highest level. **Roll anyway** on such a villager overrides the last one.
- **Only some villagers**: look at a lectern with the bot and click **📍 Only roll the workstation the bot looks at**. Add as many as you like.
- **Trade not bought**: without enough loose emeralds or a book, a find is marked **not locked**. Give the bot what's missing and start it again, and it buys the trade. Don't break that lectern before then.
- **Silent villagers**: 2b2t sometimes doesn't answer a click on a villager. The bot clicks again after 15 ticks, up to 20 times, and then rolls again. Both numbers are under **When the server is slow**.
- **Villager Trader**: the roller waits while the Villager Trader is on.

## Sorter

Puts what the bot carries into the chests around it, each thing where it belongs. Open **🗃️ Sorter** in the module list. The bot needs an AquariusProxy version that has the module; if it doesn't, the panel says so.

![Sorter](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/sorter.png)

1. Put signs or item frames on your chests: `oak logs`, `diamonds, emeralds`, `ores`, `food`, `everything else`. No signs? Type it into the box next to the chest in the panel instead.
2. Stand the bot in the storage room. The panel lists every chest in range and what it's for.
3. **▶ Put things away**.

- **Chests without a sign** get what is already in them. If nothing fits, the bot starts an empty chest. Both can be switched off.
- **Unsorted** on a sign marks a drop-off chest: the bot empties it and puts everything away.
- **Private** keeps the bot out of a chest.
- **The bot keeps** its tools, weapons, armor, totems, rockets, ender chests and one stack of food. Add other items it should hold on to, with a number. `0` puts an item away even if it's gear.
- **Pick up items on the floor within** collects what lies around first.
- If something has no place, the bot keeps it and the report says what and how many.

### Pack into shulkers

**📦 Put away and pack** also packs loose items into shulkers, one kind of item to a shulker. It takes them out of the chests and out of the bot's inventory. Put empty shulkers in a chest or give the bot some.

- By default it only makes full shulkers: 27 stacks of the same item. A lower **Smallest number of stacks** packs less.
- It finishes a shulker that is already partly full of the same item first. Shulkers with a name or with different items are left alone.
- **Leave loose of every item** keeps some stacks out, for example for crafting.
- Under **Packing** you can list the only items it may pack. Things that don't stack, such as potions, are only packed when you list them.
- Full shulkers go to a chest marked `Full shulkers` or `Shulkers`, or back to where the items came from.
- The bot sets the shulker on the floor next to it to fill it. If it is interrupted, it picks that shulker up at the next start.

What you can write on a sign, and how the bot chooses: [Sorter in the AquariusProxy wiki](https://github.com/aquariusnetwork9/AquariusProxy/wiki/Sorter). To sort after a mining trip or a crafting run, use **Put things away** or **Put away and pack** as a step in a [routine](Usage#routines).

## The map

The map is centred on the bot and shows nearby players (blue), mobs (red), animals (green) and items (amber). **Click anywhere** to set an elytra destination, then **▶ Send to Elytra**.

**⛶ Fullscreen** opens a big map of the 2b2t spawn region built from 2b2t.place images, with switches for a grid, the nether highways, obsidian and the bot's own freshly loaded chunks. It follows the bot and changes dimension with it.

![Fullscreen map](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/control-fullscreen-map.png)

## Turning it on for a bot

**AquariusProxy** has it built in. If the viewer says it is offline, click **⚡ Enable viewer + control plane** in the viewer window. **⏻ Disable viewer** turns it off again.

**ZenithProxy** bots made with **➕ Add Bot** have it on from the start. For an older one, click the same button in the viewer window: the manager adds the free [ABM bridge plugin](https://github.com/aquariusnetwork9/zenith-abm-bridge) and restarts the bot. It works with the Java build for Minecraft 1.21.4, 26.3.0 and 26.4.1.

## Safety

- Passwords and tokens are never shown.
- **🙈 Mask coordinates** hides every coordinate on every page, for streaming or screenshots. See [Masking coordinates](#masking-coordinates).
- Users only see and change what their permissions allow.
- Movement and combat modules (e-bounce, Combat Assist, Spawn Patrol) can get an account flagged on anarchy servers. Try them somewhere safe first.

## Masking coordinates

Click **🙈 Mask coordinates** on any page. The button is in the dashboard header, the bot's console window, the live viewer, the Control Surface, the live map, the 3D view and the Cam Wall. **👁 Reveal coordinates** shows them again.

- It covers all pages and tabs in your browser at once and stays on until you turn it off, also after a reload.
- Hidden: the bot's position, coordinates in the console, chat, routines and timers, saved trips, pearls, trades and chests, and coordinate boxes in every form.
- A coordinate box shows dots while you type in it.
- Config and file editors are blurred completely when they contain coordinates.
- The live map hides the world map, grid and highways, because they show where the bot is. The bot's own surroundings stay visible.
- Numbers that only look like coordinates can get covered too.

It changes what your screen shows. Other users and share links still see coordinates, and so do names you typed yourself that give a place away.

## Modules to be careful with

| Module | Watch out for |
|---|---|
| **Elytra Autopilot** | Carry spare elytras, totems and fireworks. A worn elytra breaks e-bounce. |
| **Auto Miner** | Uses the ender chest to store what it mines. Don't carry full shulkers while mining. |
| **Highway Builder** | Clears every block in its path. |
| **Auto Drop** | Throws items away. Check the list. |
| **Auto Armor** | Can swap out your elytra mid-flight. |
| **Active Hours** | Disconnects the bot outside its hours. |
| **Coordinate Privacy** | Can confuse modules that need real coordinates. |
| **Whisper Control** | Anyone on its list can move and command the bot. Keep the list short. |
| **Chat Broadcaster / Auto Reply** | Can get the account muted, or loop with other bots. |
| **Packet Sniffer / Replay Recorder** | Fill the disk quickly. Leave off unless you need them. |
| **Combat Assist / Auto Bow / Spawn Patrol** | Anti-cheat risk. |

The full list of modules and what they do is in the [AquariusProxy wiki](https://github.com/aquariusnetwork9/AquariusProxy/wiki).

The AutoCrafter, the schematic builder, the Renamer and the BundleMaker have their own tabs next to **Control**. See [[AutoCrafter]], [[Builder]] and [[Rename and Bundles]].
