# Builder

The **Builder** tab runs a bot's schematic builder from your browser. Upload a schematic from your computer or phone, look at it in 3D, check what materials it needs, then tell the bot where to build it and watch it go up.

> New in v4.1.1.

![Builder tab](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/builder.png)

## Opening it

Click **👁** on a bot's card, then the **🏗 Builder** tab.

You can upload, preview and delete schematics on any bot. To build, the bot needs AquariusProxy with the Litematica builder, its viewer on and control turned on.

## Uploading schematics

Drop files on the upload box, or click it to pick them from your device. They're saved in the bot's schematics folder, ready to build.

| File | What happens |
|---|---|
| **.litematic** (Litematica) | Saved as is. The bot builds it. |
| **.nbt** (structure block) | Saved as is. The bot builds it. |
| **.schem** (WorldEdit, Sponge) | Saved, and a copy is made as **.nbt** so the bot can build it. |
| **.schematic** | Same as .schem if it was saved by a newer tool. Very old pre-1.13 MCEdit files aren't supported: open them in a newer tool and save them as .schem or .litematic. |

Files up to 64 MB. If a name is already taken, the new file gets a number added. **✕** deletes a file from the bot.

## 3D preview

Click a schematic to see it in 3D with real Minecraft textures, for every block up to Minecraft 26.3.

![3D preview, layer by layer](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/builder-preview.png)

- **Drag** to turn it, **right-drag** or **Shift-drag** to move it, the **wheel** to zoom.
- The **layer slider** shows the build up to a layer, the way it will go up. **▼ ▲** step one layer at a time, **Only** shows just that layer, **All** shows everything again.
- **Click a block** to see exactly what it is: its name, position, layer and state (which way it faces, and so on).
- **⛶** opens the preview in its own tab.
- The **textures** menu switches between the 26.3 textures and the 1.21.4 ones the bot's server uses.

Under the preview you see the size, the number of blocks, who made it and how many signs, chests and other block entities it has. If it uses blocks that don't exist in Minecraft 1.21.4, a warning lists them: the bot can't place those.

Very big schematics (over about 24 million cells, air included) are too big to show in 3D. They still upload and the bot can still build them.

**First time on a new install:** if the 26.3 textures aren't there yet, the owner sees a **Build 26.3 textures** button. It downloads the game files from Mojang and makes the textures on your machine in a minute or two. Nothing to install.

## Materials

![Materials and build settings](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/builder-2.png)

Every item the build needs, with:

- **Need**: how many in total.
- **Has**: how many the bot is carrying.
- **Missing**: what you still have to bring, in red.
- **As stacks**: the missing amount as shulkers and stacks of 64.

**Copy missing** puts the missing items on your clipboard as a shopping list. The table counts what the bot carries, not what's in chests.

## Building

- **Load** puts the selected schematic in the builder.
- **Build origin**: where the schematic's lowest corner goes. **Bot's position** uses where the bot stands now, or type the coordinates and click **Set**.
- **▶ Start**, **❚❚ Pause** and **■ Stop**. The switch at the top arms or disarms the builder.
- The bar at the top shows how many blocks are placed, how many were skipped, the speed and the time left.

Settings:

- **Out of a material**: **pause** and send an alert, or **continue** and skip those blocks.
- **Skip missing blocks**: while paused for materials, skip the next few missing blocks, or all of them.
- **Scaffold block**: the block the bot climbs on. It's removed at the end.
- **Reach**: how far the bot places blocks, 2 to 6.
- **Storage area**: two corners of the room with your materials. Without one, the bot uses chests near the build.
- **Empties chest**: where empty shulkers go.
- **Shulkers carried per trip**, **Take from loose chest stacks**, **Take from shulkers** and **Ender chest overflow**.
- **Search radius**: how far it looks for chests when no storage area is set.

New in v4.2 (needs AquariusProxy 6.1):

- **Fast placing**: plain blocks go down several at a time, about three times faster.
- **Pause after each block**: for blocks placed one at a time. Lower is faster.
- **Fly with an elytra** and **Fly when**: fly with an elytra and rockets instead of climbing on scaffold, when the spot is at least that far away or that far up. For big builds that stand on the ground, use 200 and 64.
- **Take just what's needed at the storage**: when it needs only a little from a shulker, it opens the shulker at the storage and leaves it there for others.
- **Hand back half-used shulkers**: on each trip it puts back shulkers it needs less than half of, after taking its share.
- **Craft what runs out**: makes planks from logs, and stairs, doors and the like, from what it carries. Give it a crafting table.
- **Extra shulkers per trip**: with ender chest overflow on, how many extra shulkers go in its ender chest. It needs an ender chest and a silk-touch pickaxe.
- **Material check**: compares what's left to build with what's in storage, and with what the other bots carry on a shared build. It lists anything short.

## Convert, split and build with several bots

New in v4.2. Needs AquariusProxy 6.1.

- **Convert selected**: saves a copy of the selected file as .litematic, .schem or .nbt.
- **Split selected**: cuts a huge build into parts that several bots can share. Set the blocks per part (about 3,000 to 6,000 works well). You can leave out natural terrain, list extra blocks to leave out, or split only an area. **Progress** shows how far it got.
- **Series**: pick the parts folder and click **Use on this bot** on every bot that should help. **Status** shows which bot builds which part, **Materials** counts everything the whole build needs, and **Reset** makes every part free again.
- **Fleet name** and **Schematics folder**: give each bot its own name and all of them the same folder.

Set the build origin once, on one bot. Give every bot the same storage area, then press **▶ Start** on each.

How well it goes depends mostly on how many different blocks the build uses. Big, simple builds like floors, walls and signs go fast with several bots. Big, detailed builds work but take hours: about 3 hours for a 64,000-block castle with 10 bots. Small builds are best left to one bot. See [what to expect](https://github.com/aquariusnetwork9/AquariusProxy/wiki/Litematica#what-to-expect) on the AquariusProxy wiki for tips.

## Ghost in the live 3D view

**👻 Ghost in 3D** opens the POV tab with the loaded schematic drawn where it will be built:

- **blue** for blocks still to place,
- **red** where a different block is in the way.

![Ghost of the build in the live 3D view](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/builder-ghost.png)

The **Ghost** button in the 3D view turns it on and off. The corner shows how many blocks are left to place and how many are wrong.

## Who can use it

The owner and admins always can. Other users need the **Schematic Builder** permission on that bot to upload, delete or run the builder. Set it on the **Users** page. Anyone who can view the bot can look at the files, the preview and the materials.
