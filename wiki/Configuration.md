# Configuration

You set everything from the dashboard. You never need to edit files by hand.

![Config editor](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/config.png)

## A bot's settings

Open a bot's **⋯ → Config** tab. The bot's own settings appear as switches, numbers and lists, grouped by area, with a search box. Click **Save**, or **Save & Restart** to apply them right away.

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
