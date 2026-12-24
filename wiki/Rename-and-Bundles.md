# Rename and Bundles

The **🏷 Rename / Bundles** tab runs two AquariusProxy station modules from your browser:

- **Renamer** names items at an anvil.
- **BundleMaker** crafts bundles, dyes them and packs them into holders.

Click **👁** on a bot's card, then the **🏷 Rename / Bundles** tab. Use the switch at the top of the tab to pick **Renamer** or **BundleMaker**. The tab remembers your last choice.

The bot needs an AquariusProxy version that has these modules. If it doesn't, the tab says so. If the bot is stopped or its viewer is off, start it and turn the viewer on from the **Map** tab first.

## Renamer

![Renamer panel](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/renamer.png)

The bot takes matching items from nearby chests and renames each stack at an anvil. It pays the levels itself by throwing XP bottles from a nearby chest, then puts the named items in the output chest. Renaming a whole stack costs one level.

### The status bar

The switch turns the Renamer on and off. Next to it, the bot says what it's doing, for example *paused: no anvil within 8 blocks*. Once it finds its station, the line below shows the anvil, output chest and XP chest it's using. **⟳ Status** asks again.

### Rename rules

Each row is a rule: what to rename and the name it gets. Click **✕** to remove a rule.

To add one, pick a kind, type the name (up to 50 characters) and click **＋ Add**:

| Kind | What it renames |
|---|---|
| **One item** | One item type. Start typing and pick from the list. |
| **Shulker boxes** | Shulker boxes of every colour. Their contents and colour stay as they are. |
| **Every item** | Everything in the input chest that no other rule covers. Set an input chest first, or the bot takes from every chest in range. |

Items that already have the right name are skipped. XP bottles and anvils are never renamed.

### Chests and settings

- **Input chest**: the only chest the bot takes items from. Without one, it takes matching items from every chest in range.
- **Output chest**: where named items go. Without one, the bot uses the first empty chest it finds.

Set either chest with **Nearest chest** (the chest or barrel closest to the bot, up to 5 blocks away) or by typing coordinates. **✕** clears it.

| Setting | What it does |
|---|---|
| **Stop after (items)** | Stops after this many items. 0 renames everything. Stacks are never split, so it can go a little over. |
| **Chest search radius** | How far it looks for chests, the anvil and XP bottles. |
| **Pay with XP bottles** | Throws bottles from a nearby chest when it needs levels. |
| **XP bottles to carry** | How many bottles it takes at a time. Spare bottles go back when it's done. |
| **Inventory slots kept free** | Slots it never fills with items to rename. |
| **Pace** | Delays between actions, in ticks. Raise them if the server is laggy. |

## BundleMaker

![BundleMaker panel](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/bundlemaker.png)

The bot crafts bundles from string and leather in its inventory, can dye each one, and packs empty bundles into holder bundles. With **Run from supply chests** on, it takes supplies from chests and fills the output chest round after round.

### The status bar

The switch turns the BundleMaker on and off. Next to it is the bot's progress: bundles crafted, holders packed, holders stored and the round number.

### What to make

| Setting | What it does |
|---|---|
| **Craft bundles** | Crafts a bundle from 1 string and 1 leather. |
| **Pack into holders** | Puts empty bundles inside another bundle, the holder. |
| **Bundles per holder** | How many empty bundles go in each holder. 16 fills it. |
| **Dye every bundle** | Click a colour to dye each new bundle before packing it, using 1 dye per bundle. **✕** turns dyeing off. |
| **Also pack coloured bundles** | Also packs bundles of other colours. When this is off, it packs only plain bundles, or bundles in the dye colour. |

### Automate with chests

Turn on **Run from supply chests** and set the chests. Each chest is set the same way as on the Renamer: **Nearest chest** or typed coordinates.

- **Leather chest** and **String chest** (required): the supplies.
- **Dye chest**: only needed when dyeing. Spare dye goes back here at the end.
- **Output chest** (required): where full holders go.

**Stacks per round** is how many stacks of string and of leather the bot takes each round. It keeps going until the string or leather runs out, then stores what's left and stops.

**Pace** sets the delay between clicks and the wait after each step, in ticks. **Debug details in status** adds extra information to the status, which helps when something gets stuck.

## Bot reply

The box at the bottom shows the bot's answer to the last thing you did, such as a new rule or an error like a missing chest.

## Who can use it

The owner and admins always can. Other users need the **Renamer** or **BundleMaker** permission on that bot to change anything. Set it on the **Users** page.
