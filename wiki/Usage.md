# Usage

![Dashboard](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/dashboard.png)

## The dashboard

Each bot is a **card** showing its status, CPU and memory, with start, stop and restart buttons. The coloured bar on the left tells you its state at a glance: green in game, yellow in queue, orange reconnecting, red offline or crashed, grey stopped.

The **C / D** button connects a running bot to its server (**C**, green) or disconnects it (**D**, red). Disconnecting asks first, because a bot that leaves the queue loses its place. While a bot starts, stops or connects, its buttons show a spinner until it settles.

![A bot card](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/card.png)

Above the cards, **search**, **Filter** and **Sort** narrow down a big list, and stay pinned under the header as you scroll. Your choice is remembered.

The main buttons:

- **🚀 Deploy**: add a new bot. Name it, pick AquariusProxy or ZenithProxy, and it sets everything up. For AquariusProxy you can also pick the [build](#java-or-native).
- **🌐 Proxies**: give bots their own IPs. See [[Proxies]].
- **📁 Files**: browse and edit the bots' files.
- **🖥 Boxes**: your other servers. See [[Multi-VPS Controller]].
- **🔗 Connect**: your dashboard address and a one-click reconnect shortcut.
- **⚙ Settings**: looks, alert levels, console buttons, updates and backups.
- **▶ Start all / ⟳ Restart all**.

Press **Ctrl-K** anywhere to search for a bot or page.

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
- **Deaths & crashes**: also restarts and failed logins.
- **Jobs**: finished, or stopped early and why. See [Jobs](#jobs).
- **Proxies**: replaced proxies and new proxy logins.
- **People**: who started, stopped, connected or changed a bot in the dashboard, and who took control of it in game. Commands are counted but never stored, because they can contain passwords.

Click a bot's name to see only that bot, or open **⋯ → History** on its card. The history is a file next to `instances.json` (`instances.json.history.db`). Delete it while the manager is stopped to start over.

## A bot's drawer

Click **⋯** on a card to open its drawer:

- **Console**: the bot's live console. Type commands, or use the quick buttons (Reconnect, Disconnect, Status; change them in Settings → Console). Suggestions pop up as you type; Tab completes.
- **Config**: the bot's settings as switches and fields. **Save**, or **Save & Restart** to apply them now.
- **Limits**: cap how much memory (and on Linux, CPU) the bot may use.

The **👁** button on a card opens the live viewer: the 3D view, map, inventory, the [[Control Surface]], the **🛠 Crafter** tab ([[AutoCrafter]]), the **🏗 Builder** tab ([[Builder]]) and the **🏷 Rename / Bundles** tab ([[Rename and Bundles]]). To watch several bots at once, open the **▣ Cam Wall** ([[Cam Wall]]).

![Console](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/console.png)

### 3D textures

The 3D view uses the textures of the bot's own Minecraft version. When this machine doesn't have them yet, you see a basic view with a note, and an owner or admin can build them with one click. It downloads the game files from Mojang (about 100 MB) and takes a minute or two, once per version.

## Java or native

AquariusProxy comes in two builds. Both have the same modules and settings.

| Build | Good for |
|---|---|
| **Java** | Everything, including extra plugin jars. |
| **Native** | Less memory per bot, and no Java needed. It can't load plugin jars. |

Pick one under **Build** when you deploy a bot. To change it later, click **⇄ Native** or **⇄ Java** next to the version on the bot's card. The new build is downloaded first, then the bot stops, switches, and starts again if it was running. A bot that was in game goes back in by itself; one in the 2b2t queue loses its place. Its settings and login stay. If the new build doesn't start on your machine, the old one comes back by itself. If something else looks wrong, **Roll back** in the same window brings the old build back.

A bot's card says **native** next to its version when it runs that build.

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
