# Discord

The **💬 Discord** page posts a live status board of your bots in your own Discord server and keeps it up to date: who's in game, who's in queue, who isn't connected, who crashed and who's stopped.

> New in v4.2.

Only the owner sees this page. The bot token stays on your machine: it's never sent to the browser.

## Set up the Discord bot

You need a Discord bot of your own for the board. It takes two minutes:

1. Open the **Discord Developer Portal** and click **New Application**. Give it a name, for example "Bot Status".
2. Under **Bot**, press **Reset Token** and copy the token. No privileged intents are needed: leave those switches off.
3. On the **💬 Discord** page, paste the token and press **Save token**. The page shows the bot's name and picture.
4. The bot isn't in any server yet: press **Invite** and add it to your server.

New applications are **Public Bot** in the Developer Portal, so anyone with the invite link can add yours. Turn that off under **Bot** if only you use it.

## Boards

Press **Add** for a board and pick the **server** and **channel** it lives in. Each board has:

- **Title**: the heading on the board.
- **Bots**: every bot, the bots whose own Discord channel (the proxy's Discord option) is in this server, or the bots you pick. With the second choice, new bots show up on their own.
- **Show**: Minecraft names and stopped bots, each on or off.

Then press **Save boards**. You can have several boards, in different servers or channels.

- **Keep the boards up to date**: on, and every board is edited in place on a timer. Off, and nothing is posted.
- **Update every**: 30 seconds to 10 minutes.
- **Post now** updates every board right away.
- **Preview** shows what the board looks like right now.

## What the board shows

- A summary line, then the bots grouped: in game, in queue (by place in the queue), not connected, crashed and stopped.
- Each bot's own Discord channel as a link, if it has one.
- When it was last updated.

The board is one message that gets edited, so the channel doesn't fill up. If someone deletes it, a new one is posted. The Discord bot shows as online, with how many bots are in game, in queue and offline as its status.
