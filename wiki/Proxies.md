# Proxies

A proxy gives a bot its own IP address, so many bots on one machine don't all look like the same player to the server. Open **🌐 Proxies** in the dashboard.

![Proxies](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/proxies.png)

## Set one bot's proxy

Each bot has a row: **host, port, username, password**. Fill it in and click **Save**, or **⟳** to save and restart the bot. Leave the password blank to keep the one already saved.

## Give proxies to many bots

Paste a list of proxies, one per line, choose the bots and how to hand them out:

- **Best ping · unique IP**: the fastest route to 2b2t first, and no two bots share an IP. The best choice for 2b2t.
- **Random · unique IP**: a different IP for every bot.
- **Round-robin**, **Random** or **Same to all**.

The **Errored** button picks only the bots whose proxy is failing.

## Import from Webshare

If you buy proxies from [Webshare](https://www.webshare.io/), ABM can pull them in for you.

1. Copy your API key from Webshare's dashboard (**API** page) and paste it in.
2. Pick the **plan type**: **Static Residential** looks like a home connection and gets flagged less; **Datacenter** is cheaper. Click **Refresh plans** to see what your account has.
3. Pick how the proxies log in: **User / pass** (works anywhere) or **IP-authorized** (add this machine's IP in Webshare first).
4. **Count** shows how many you'd get. **Import & assign** hands them out.

Tick **Save token** so you don't have to paste it again.

## Dead proxies are replaced automatically

Webshare swaps out IPs from time to time, and a bot on a dead IP just keeps failing. The **Live proxy fixer** checks every few minutes and gives a dead proxy's bot a working one from your plan that no other bot uses.

- A bot that is connected (in queue or in game) is **never restarted** for this. It waits until it disconnects, so it never loses its place.
- Each swap shows on the bot's card and can send you an alert.
- **Use every Webshare plan as one pool** lets a bot get an IP from any of your plans, not just its own.

To fix things by hand, **Scan** shows which bots have proxy errors and **Re-import & fix** replaces their proxies.

## Route ping to 2b2t

Some proxies reach 2b2t in 40 ms, some take 120 ms or more, and a few can't reach it at all. **Route ping** measures every proxy's real route to 2b2t and makes sure ABM always hands out the best free one.

- A bot's IP is only changed when the IP is the problem: before it starts, or right after it gets dropped twice through the same proxy. Never while it's in queue or in game, and never just for a slightly better ping.
- Each bot card shows its route ping: green under 70 ms, yellow under 120 ms, red above, or **⚠ route failing**.
- Bots with priority queue connect directly, without a proxy. Turn this on with the **2b2t proxy policy** switch.

## Good to know

- With **IP-authorized** Webshare, anything running on this machine can use your proxies. Use **User / pass** if that matters.
- Proxies don't make a bot undetectable. Follow the server's rules and your proxy provider's terms.
