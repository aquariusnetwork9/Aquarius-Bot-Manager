# Configuration

You set everything from the dashboard. You never need to edit files by hand.

![Config editor](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/config.png)

## A bot's settings

Open a bot's **⋯ → Config** tab. The bot's own settings appear as switches, numbers and lists, grouped by area, with a search box. Settings without a name of their own are under **All other settings** at the bottom, and the search finds them too.

- **Save**: a running bot with its live viewer on takes most changes right away. If some need a restart, the message under the buttons says so.
- **Save & Restart**: saves and restarts the bot, so everything applies. A bot in the 2b2t queue loses its place.
- A bot without the live viewer only takes changes while it starts, so use **Save & Restart** there.

What the bot changed itself in the meantime stays as it is.

### Start over with the settings

**⟲ Reset settings**, in the bot's console window, puts everything back to default. The bot keeps its Minecraft login, server, proxy, port, whitelist, Discord and database. Modules, friends, pearls, waypoints and trades are reset. **Undo** brings the old settings back.

## Adding bots

- **➕ Add Bot** sets up a brand-new bot.
- **+ New instance** adds a bot folder you already have.
- **⟲ Scan existing** finds bots you started by hand and takes them over.

## Start with the machine

The **★** on a card means the bot starts automatically when the machine boots. Bots made with Add Bot have it on already. The manager itself starts at boot on Linux, and on Windows if you ticked **Start at boot** during setup.

## Memory and CPU limits

The **Limits** tab caps how much a bot can use, so one runaway bot can't slow down the rest. Memory limits work everywhere; CPU limits work on Linux only.

![Limits](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/limits.png)

## Backups

**Settings → System** downloads a backup of your manager setup and restores it. The backup contains passwords and tokens, so keep it somewhere safe. It's also how you move the manager to another machine: on Windows the saved passwords and tokens only open on the machine that saved them, and the backup carries them over.

## Other settings

Everything else lives in **⚙ Settings**: appearance, monitoring alert levels, console buttons and notifications.
