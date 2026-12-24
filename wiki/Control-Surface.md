# Control Surface

The Control Surface is a live control panel for one bot: every module with an on/off switch, its settings, the bot's health and position, a command box and a map you can click to fly to.

![Control Surface](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/control-v1-mission-control.png)

## Opening it

Click **👁** on a bot's card, go to the **Control** tab and click **⛶ Open full control surface**.

Pick one of three looks from the dropdown at the top: **Mission Control** (the default), **Aurora Glass** or **Console Pro**. Your choice is remembered.

## What you can do

- **Turn modules on and off**, and see which are running.
- **Change a module's settings.** Open a module and use its **⚙ Live configuration** panel. Changes apply to the bot right away. In a module's overview, rows marked with a green **●** show the bot's real values and change them too; the Kit Builder's are all live, including **Fast pace**.
- **Link straight to a module**: add `&m=<module>` to the address, for example `&m=kitmaker`.
- **Edit lists**: villager trades and trade groups, saved elytra trips, pearl stasis spots, kit templates, and item lists (Auto Eat foods, Auto Drop, Auto Miner ores and so on). The **📍** button fills in the coordinates of the block the bot is looking at.
- **Run any console command** and see the result.
- **Watch the bot**: health, food, position, dimension and speed, live.

## The map

The map is centred on the bot and shows nearby players (blue), mobs (red), animals (green) and items (amber). **Click anywhere** to set an elytra destination, then **▶ Send to Elytra**.

**⛶ Fullscreen** opens a big map of the 2b2t spawn region built from 2b2t.place images, with switches for a grid, the nether highways, obsidian and the bot's own freshly loaded chunks. It follows the bot and changes dimension with it.

![Fullscreen map](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/control-fullscreen-map.png)

## Turning it on for a bot

**AquariusProxy** has it built in. If the viewer says it is offline, click **⚡ Enable viewer + control plane** in the viewer window. **⏻ Disable viewer** turns it off again.

**ZenithProxy** needs the free [ABM bridge plugin](https://github.com/aquariusnetwork9/zenith-abm-bridge/releases). Put the jar in the bot's `plugins` folder, restart the bot, then type `abmBridge on` and `abmBridge control on` in its console.

## Safety

- Passwords and tokens are never shown.
- **🙈 Mask coordinates** blurs every coordinate, for streaming or screenshots.
- Users only see and change what their permissions allow.
- Movement and combat modules (e-bounce, Combat Assist, Spawn Patrol) can get an account flagged on anarchy servers. Try them somewhere safe first.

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
