# Usage

![Dashboard](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/dashboard.png)

## The dashboard

Each bot is a **card** showing its status, CPU and memory, with start, stop and restart buttons. The coloured bar on the left tells you its state at a glance: green in game, yellow in queue, orange reconnecting, red offline or crashed, grey stopped.

The **C / D** button connects a running bot to its server (**C**, green) or disconnects it (**D**, red). Disconnecting asks first, because a bot that leaves the queue loses its place. While a bot starts, stops or connects, its buttons show a spinner until it settles.

![A bot card](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/card.png)

Above the cards, **search**, **Filter** and **Sort** narrow down a big list, and stay pinned under the header as you scroll. Your choice is remembered.

The main buttons:

- **➕ Add Bot**: add a new bot. Name it, pick AquariusProxy or ZenithProxy, and it sets everything up. See [Adding a bot](#adding-a-bot).
- **🌐 Proxies**: give bots their own IPs. See [[Proxies]].
- **📁 Files**: browse and edit the bots' files.
- **🖥 Boxes**: your other servers. See [[Multi-VPS Controller]].
- **🔗 Connect**: your dashboard address and a one-click reconnect shortcut.
- **⚙ Settings**: looks, alert levels, console buttons, updates and backups.
- **▶ Start all / ⟳ Restart all / ■ Stop all**. Restart all also starts bots that were stopped. Restart all and Stop all ask first.
- **❔ Help**: all guides, and a **?** on every page. See [Help](#help).

Press **Ctrl-K** anywhere to search for a bot or page.

## Adding a bot

1. Click **➕ Add Bot**, type a name and pick **AquariusProxy** or **ZenithProxy**.
2. For ZenithProxy, pick the Minecraft version. 1.21.4 is already chosen, and it's the one for 2b2t.
3. Pick the [build](#java-or-native) if there's a choice, then click the button at the bottom.
4. When it's done, start the bot and [sign in](#signing-in-to-minecraft).

There's nothing else to answer: the manager fills in the program's own setup, gives the bot a free port and turns on the live view. The first start takes up to a minute, because the bot downloads its files.

The live view works for ZenithProxy 1.21.4, 26.3.0 and 26.4.1 with the Java build. The form says so when your choice can't have it.

![Add a bot](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/deploy.png)

## Signing in to Minecraft

A bot without an account has a **Sign in with Microsoft** button on its card.

1. Click it. The bot gets a code from Microsoft, which takes a few seconds.
2. Click **Open Microsoft's page**, enter the code and sign in with the account the bot should play on.
3. Go back to the dashboard. It says who signed in, and the bot joins its server.

The code works for about 15 minutes. After that, click **Get a new code**. Your password goes to Microsoft only, the manager never sees it. People who can only view a bot don't see the code.

The button also comes back when a saved sign-in runs out.

![Sign in to Minecraft](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/sign-in.png)

## When a bot asks something

If a card says **Waiting for your answer**, the bot's program has a question and doesn't go on until you answer it. Click **Answer it** on the card: you see the question, with buttons for the answers. This mostly happens with bots you set up by hand.

## First steps

A new install starts with a short list on the dashboard:

1. Add your first bot.
2. Start it and sign in to Minecraft.
3. Connect it to the server.
4. Look through its eyes in the live viewer.

Each step has a button that takes you there, and ticks itself off when it's done. **Skip** hides the list. To see it again, open **❔ Help** and click **Show the first steps** at the bottom of the list of guides.

![First steps](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/first-steps.png)

## Help

**❔ Help** has every guide from this wiki and the [AquariusProxy wiki](https://github.com/aquariusnetwork9/AquariusProxy/wiki), with a search over all of them. The guides come with the manager, so they match your version and work without internet. The link at the end of each guide opens the newest version online.

The small **?** next to a title opens the right guide in a panel beside the page, so you can read and click at the same time. You find it on every page and window, in a bot's drawer and viewer, and on each [[Control Surface]] module. **Esc** closes it.

For a quick answer, rest the mouse on a button, icon or option: a short hint says what it does. On a phone, press and hold it. Holding doesn't press the button.

Users and share links see the guides for the bots. Guides about running the manager are only listed for the owner and admins.

![The Help page](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/help.png)

## Jobs

A card shows what its bot is working on, for example crafting, enchanting, building or mining, and how the last job ended:

- **✔ finished** (green): the bot did what you asked. The line goes away after a day.
- **⚠ stopped early** (orange): something needs you. The line says why, for example materials ran out or the output chest is full, and stays until you close it with **×**.
- **⏸ waiting**: the bot goes on by itself, for example when villagers restock.

Point at the line for details. **Filter → Job** finds every bot that's working, finished or stopped early. To hear about it on your phone, see [[Notifications]]. Needs the next AquariusProxy release.

## History

**🕘 History** in the sidebar shows what happened while you weren't looking. Only the owner and admins see it.

![History](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/history.png)

**Needs attention** at the top lists bots that need you now: crashed, a job stopped early, can't log in, keeps failing to get back in, or a proxy problem. The buttons take you to the fix.

The timeline below keeps 30 days:

- **Connection**: each disconnect with its reason, how long the bot was gone and how often it tried, and how long it waited in the queue. When many bots drop together, they're one line. Click **show** to open it.
- **The small line below a disconnect** says what probably caused it, and whether other bots dropped within the same 20 seconds. If they did, it's the server or your internet. If only one bot dropped, it's more likely its proxy. It's a best guess, because 2b2t doesn't give the real reason. Up-to-date AquariusProxy bots tell the most. See [what the messages mean](https://github.com/aquariusnetwork9/AquariusProxy/wiki/Disconnects).
- **Deaths & crashes**: also restarts and failed logins.
- **Jobs**: finished, or stopped early and why. See [Jobs](#jobs).
- **Proxies**: replaced proxies and new proxy logins.
- **People**: who started, stopped, connected or changed a bot in the dashboard, and who took control of it in game. Commands are counted but never stored, because they can contain passwords.

Click a bot's name to see only that bot, or open **⋯ → History** on its card. The history is a file next to `instances.json` (`instances.json.history.db`). Delete it while the manager is stopped to start over.

## A bot's drawer

Click **⋯** on a card to open its drawer:

- **Console**: the bot's live console. Type commands, or use the quick buttons (Reconnect, Disconnect, Status; change them in Settings → Console). Suggestions pop up as you type; Tab completes.
- **Config**: the bot's settings as switches and fields. **Save**, or **Save & Restart**. See [[Configuration]].
- **Limits**: cap how much memory (and on Linux, CPU) the bot may use.

The **👁** button on a card opens the live viewer: the 3D view, map, inventory, the [[Control Surface]], the **🛠 Crafter** tab ([[AutoCrafter]]), the **🏗 Builder** tab ([[Builder]]) and the **🏷 Rename / Bundles** tab ([[Rename and Bundles]]). To watch several bots at once, open the **▣ Cam Wall** ([[Cam Wall]]).

![Console](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/console.png)

### 3D textures

The 3D view uses the textures of the bot's own Minecraft version. When this machine doesn't have them yet, you see a basic view with a note, and an owner or admin can build them with one click. It downloads the game files from Mojang (about 100 MB) and takes a minute or two, once per version.

## Java or native

AquariusProxy comes in two builds. Both have the same modules and settings. ZenithProxy has a native build too, but only for Linux and without the live view.

| Build | Good for |
|---|---|
| **Java** | Everything, including extra plugin jars. |
| **Native** | Less memory per bot, and no Java needed. It can't load plugin jars. |

Pick one under **Build** when you deploy a bot. To change it later, click **⇄ Native** or **⇄ Java** next to the version on the bot's card. The new build is downloaded first, then the bot stops, switches, and starts again if it was running. A bot that was in game goes back in by itself; one in the 2b2t queue loses its place. Its settings and login stay. If the new build doesn't start on your machine, the old one comes back by itself. If something else looks wrong, **Roll back** in the same window brings the old build back.

A bot's card says **native** next to its version when it runs that build.

ZenithProxy's native build needs a processor from about 2013 or later and Ubuntu 22.04 or newer. If your server can't run it, Add Bot uses Java and tells you why.

## Routines

A routine runs jobs one after the other, and each step starts when the job before it is done. For example: craft torches, go to the storage, build kits, go to the villagers, trade.

Open it with **⋯ → Routines** on the bot's card.

![Routines](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/routines.png)

1. Type a name and click **New routine**.
2. Pick a step and click **Add**. Repeat for every step.
3. Click **Start**. The page shows which step the bot is on, and so does its card.

**Steps**: go to a place, craft, enchant, build kits, make bundles, rename, refill gear, scan the stash, trade, roll villagers, mine, build, wait, log out, or any other command. The jobs use the settings from the Control Surface, so set those up first. Places are the bot's own waypoints: `waypoints add storage` saves the spot it stands on.

For each step you can set:
- a time limit: the job is switched off after that time and the next step starts. Useful for mining, which may never end by itself.
- what happens if it fails: stop the routine, or go on with the next step.

**How often**: once, a number of rounds, or until you stop it, with a pause between rounds. **Every day at** starts it by itself.

- After a disconnect or a restart of the bot, the routine goes on where it was.
- If the bot dies, or you switch the job off yourself, the routine stops.
- One routine runs at a time, and it only starts when no other job is running.
- **Skip step** goes on with the next step, **▶** next to a step starts from there.

Routines need the next AquariusProxy release and the bot's live viewer on. In Discord or the console they are the bot's `routine` command.

## Timers and crash restart

Every bot has its own **Timers** tab: **⋯ → Timers**.

![Timers](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/timers.png)

- **Restart after a crash**: if the bot's program dies, the manager starts it again and puts it back in game. You pick how many times in a row it tries. You get an alert each time, and another one when it gives up. The ↻ on the bot's card is the same switch. A bot you stopped, or shut down with `shutdown`, stays down.
- **Restart on a schedule**: pick a time and the days. The manager waits until the bot is offline before it restarts it, so the bot never loses its place in the queue.
- **Commands on a timer**: every day at a time, every few minutes, hours or days, once, or when something happens, such as the bot getting in game or dying. The bot runs these itself, also when the manager is closed. They are the same as its `tasks` command. Needs the next AquariusProxy release.
- **Online at set times**: the bot queues early enough to be in game at the times you pick.

The first two belong to the manager and work for every bot. The other two need the bot running with its live viewer on.

## Monitoring

The bar at the top shows the machine's CPU, memory and disk. Each card shows its bot's share. Bars turn yellow, then red, past the levels you set in **Settings → Monitoring**.

## Appearance

**Settings → Appearance** has 11 colour themes, an accent colour, fonts, a background image, text sizes up to 3× and several layouts, including a sidebar. Users and share links can pick their own look from **🎨 Appearance**.

![Appearance](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/appearance.png)

## Closing the browser

Your bots keep running when you close the tab, turn off your PC or lose your connection. Just open the dashboard again.

If you reach it through an SSH tunnel, that tunnel ends when your PC restarts. **🔗 Connect** has a reconnect shortcut you can download: double-click it to open the tunnel and the dashboard together.

If the server itself restarts, the manager and every bot with autostart (★ on its card) come back by themselves.
