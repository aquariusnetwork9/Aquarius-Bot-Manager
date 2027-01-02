# AutoCrafter

The **Crafter** tab runs a bot's AutoCrafter from your browser. You tell it what to make and how many, and the bot crafts until it has that many. It pulls ingredients from nearby chests and puts the finished items where you choose. Banners, shields and firework rockets have their own designers, so you can draw what you want instead of typing it.

![Crafter tab](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/crafter.png)

## Opening it

Click **👁** on a bot's card, then the **🛠 Crafter** tab.

The bot needs an AquariusProxy version that has the AutoCrafter module. If it doesn't, the tab says so. If the bot is stopped or its viewer is off, start it and turn the viewer on from the **Map** tab first.

## The status bar

The switch at the top turns the AutoCrafter on and off. Next to it, the bot says what it's doing right now, for example *crafting banner aquarius (11/16)*. **⟳ Status** asks again.

## Targets

Each row is something the bot keeps in stock. Change the number to change how many it makes, or click **✕** to remove it. **Clear all** removes every target.

To add one, pick a kind from the dropdown and fill in the form:

| Kind | What it makes |
|---|---|
| **Item** | Anything with a crafting recipe. Start typing and pick from the list. **Plan (dry run)** shows the steps and what it would use; **Recipes** lists the ways to make it. |
| **Banner** / **Shield** | A banner or shield from one of your saved designs. |
| **Firework rockets** | Rockets from one of your saved firework designs. |
| **Dyed leather** | Leather armor in any mix of up to 8 dyes. The form shows the colour you'll get. |
| **Decorated pot** | A pot with a sherd or brick on each side. |
| **Copies of carried map / book** | Copies of a map or written book the bot is carrying. |
| **Tipped arrows** | Arrows from a lingering potion the bot is carrying. |
| **Potion** | Any potion, as a drinkable, splash or lingering bottle. The form shows the brewing steps. Uses a brewing stand. |
| **Armor trim** | Trims a piece of armor with the pattern and material you pick. Uses a smithing table. |
| **Copy armor trim templates** | Copies of any trim templates you pick, and the netherite upgrade, in one go. See below. |
| **Zoom out / Lock carried map** | Done once, then the target removes itself. |
| **Repair damaged copies** | Combines damaged copies of an item into one, or every damaged item at once. Done once. Enchanted items are left alone. |
| **Recolour shulker boxes** | Dyes shulker boxes from the nearby chests one colour, all of them or a set number. Done once. See below. |

![Adding targets, and the saved banner and firework designs](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/crafter-2.png)

## Recolouring shulker boxes

Pick **Recolour shulker boxes (once)**, click a colour, then choose **All of them** or **How many** and click **＋ Add**.

![Recolouring shulker boxes](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/crafter-recolor.png)

- The bot takes shulker boxes of other colours out of the nearby chests, dyes them and puts them back where they came from. If **Finished items go to** is set to a chest or shulker boxes, they go to the output chest instead.
- What's inside each box and its name stay the same.
- It uses one dye per box. If it runs short, it crafts the dye from what the chests hold, such as flowers.
- The bot's own shulker boxes are never touched.
- The row shows the colour and **all** or the count. It removes itself when the job is done.

## Copying armor trim templates

Pick **Copy armor trim templates**, click the templates you want (or **All**), set **of each** and click **＋ Add**. Each picked template becomes its own row.

- A copy takes 7 diamonds, one template of that trim and its block, such as cobblestone for Sentry or netherrack for Rib. Hover a template to see its block.
- The bot needs at least one of each template, in its inventory or a source chest. Templates already in the output chest aren't used.
- It stops when the output holds that many of each. The original templates end up in the output with the copies.
- Trims it has no template for are skipped and named in the status. So are trims the source chests already hold enough of.
- Needs an AquariusProxy build that supports it; otherwise the form says so.

## Speed

The bot crafts as fast as 2b2t allows, with nothing to set. 2b2t kicks a player who makes 80 inventory clicks inside 4 seconds, so the bot keeps 10% under that. A full grid of 64s crafts a whole stack at once. On 2b2t it turned 576 iron ingots into blocks in 9 seconds instead of 41.

## Output and settings

- **Finished items go to**: the bot's **inventory**, an output **chest**, or **shulker** boxes that are then put in the chest.
- **Output chest**: **Nearest chest** picks the chest or barrel nearest the bot, within 5 blocks. You can also type its coordinates.
- **Pull ingredients from nearby chests** and the **search radius** in blocks.
- **Inventory slots kept free**, so the bot always has room to pick things up.
- **Craft missing intermediates**: makes the in-between parts too, like planks and sticks from logs.
- **Place a carried crafting table** when there isn't one nearby.
- **Use stonecutter + smithing table**: lets it use a stonecutter for stairs and walls, and a smithing table for netherite upgrades.
- **Plain rocket flight**: the flight time for plain rockets.
- **Recheck every**: how often it checks the counts again. 0 stops once every target is met.
- **Never use an ingredient below**: keeps a minimum of an item, so the bot won't craft away your last diamonds.

## Banner designer

Click **＋ Design a banner**, or **Edit** on a saved design.

![Banner designer](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/banner-designer.png)

- Pick a **base colour**, then **＋ Add layer** up to 6 layers. Click a layer to change its colour and pattern, and use the arrows to reorder it.
- The preview shows the banner and the matching shield as they'll look in game.
- **Materials** lists everything the first banner needs. Patterns marked ◆ also need a banner pattern item. The bot keeps it and makes it if it can.
- **Import** takes a design or a `/give` command. **From bot** copies the banner the bot is holding.
- **Copy** and **Copy /give** put the design on your clipboard.
- Give it a **name**, tick the bots to save it to, and click **Save design**. One design can go to several bots at once.

**Copy carried banner** on the Crafter tab saves the banner the bot is holding without opening the designer. **Banner** or **Shield** under a saved design fills in the add form for it.

## Firework designer

Click **＋ Design a rocket**, or **Edit** on a saved one.

![Firework designer](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/firework-designer.png)

Pick the **flight duration**, then add stars. Each star has a shape, colours, an optional fade colour, and trail or twinkle. A rocket has 9 crafting slots, and the counter shows how many you've used. Save it to one or more bots. **Craft** next to a saved design fills in the add form: type how many and click **＋ Add**.

## Bot reply

The box at the bottom shows the bot's answer to the last thing you did, such as a plan or an error like a missing ingredient.

## Who can use it

The owner and admins always can. Other users need the **AutoCrafter** permission on that bot to change anything. Set it on the **Users** page.
