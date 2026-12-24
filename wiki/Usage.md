# Usage

![Dashboard](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/dashboard.png)

## The dashboard

Each bot is a **card** showing its status, CPU and memory, with start, stop and restart buttons. The coloured bar on the left tells you its state at a glance: green in game, yellow in queue, orange reconnecting, red offline or crashed, grey stopped.

The **C / D** button connects a running bot to its server (**C**, green) or disconnects it (**D**, red). Disconnecting asks first, because a bot that leaves the queue loses its place. While a bot starts, stops or connects, its buttons show a spinner until it settles.

![A bot card](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/card.png)

Above the cards, **search**, **Filter** and **Sort** narrow down a big list, and stay pinned under the header as you scroll. Your choice is remembered.

The main buttons:

- **🚀 Deploy**: add a new bot. Name it, pick AquariusProxy or ZenithProxy, and it sets everything up.
- **🌐 Proxies**: give bots their own IPs. See [[Proxies]].
- **📁 Files**: browse and edit the bots' files.
- **🖥 Boxes**: your other servers. See [[Multi-VPS Controller]].
- **🔗 Connect**: your dashboard address and a one-click reconnect shortcut.
- **⚙ Settings**: looks, alert levels, console buttons, updates and backups.
- **▶ Start all / ⟳ Restart all**.

Press **Ctrl-K** anywhere to search for a bot or page.

## A bot's drawer

Click **⋯** on a card to open its drawer:

- **Console**: the bot's live console. Type commands, or use the quick buttons (Reconnect, Disconnect, Status; change them in Settings → Console). Suggestions pop up as you type; Tab completes.
- **Config**: the bot's settings as switches and fields. **Save**, or **Save & Restart** to apply them now.
- **Limits**: cap how much memory (and on Linux, CPU) the bot may use.

The **👁** button on a card opens the live viewer: the 3D view, map, inventory, the [[Control Surface]] and the **🛠 Crafter** tab ([[AutoCrafter]]) the **🏗 Builder** tab ([[Builder]]) and the **🏷 Rename / Bundles** tab ([[Rename and Bundles]]). To watch several bots at once, open the **▣ Cam Wall** ([[Cam Wall]]).

![Console](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/console.png)

## Automation

The **Automation** page runs jobs for you: restart a bot every day at 4 AM, send a command every 2 hours, or restart a bot automatically when it crashes. A job can target one bot or all of them, on this server or every linked one.

![Automation](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/automation.png)

## Monitoring

The bar at the top shows the machine's CPU, memory and disk. Each card shows its bot's share. Bars turn yellow, then red, past the levels you set in **Settings → Monitoring**.

## Appearance

**Settings → Appearance** has 11 colour themes, an accent colour, fonts, a background image, text sizes up to 3× and several layouts, including a sidebar. Users and share links can pick their own look from **🎨 Appearance**.

![Appearance](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/appearance.png)

## Closing the browser

Your bots keep running when you close the tab, turn off your PC or lose your connection. Just open the dashboard again.

If you reach it through an SSH tunnel, that tunnel ends when your PC restarts. **🔗 Connect** has a reconnect shortcut you can download: double-click it to open the tunnel and the dashboard together.

If the server itself restarts, the manager and every bot with autostart (★ on its card) come back by themselves.
