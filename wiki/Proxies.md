# Proxies

Proxies are how this tool gives each bot its **own outbound IP** while they all share one VPS. (This is the alternative to running one bot per server — see **[[Architecture and Limitations]]**.) Every proxy edit is written into that bot's `client.connection.proxy` block in its `config.json` and takes effect on restart.

Open **🌐 Proxies** in the dashboard. The tools: a per-bot editor, bulk assign/rotate, Webshare import, a **health & auto-fix** panel that detects and replaces dead IPs, the automatic **live proxy fixer**, and **route ping**, which measures every proxy's route to 2b2t and hands out the best ones.

![Proxies panel](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/proxies.png)
*Per-bot host / port / user / password rows, plus the collapsible **Bulk assign / rotate** and **Import from Webshare** tools.*

---

## 1. Per-bot editor (manual)

Each proxy-capable bot is a row: **host · port · user · password**, with **Save** and **⟳** (save & restart).

- Username/password are optional — fill them for authenticated proxies (most paid proxies need them).
- **Blank password = keep the existing one** (the password is never displayed back, for security, so blank means "leave it").
- **Clearing the username removes the saved credentials** (drops auth entirely).
- A 🔒 on a row means credentials are set (hover shows the username).

CLI:
```bash
abm proxy bot1 --host 1.2.3.4 --port 1080
```

> Note: a manual save sets host/port/credentials but does **not** flip `proxy.enabled`. If the bot's proxy was disabled, enable it in the Config editor (`client.connection.proxy.enabled`). The bulk and Webshare tools enable it for you.

---

## 2. Bulk assign / rotate

Paste a list of proxies (one per line) and spread them across many bots at once.

- **Round-robin** — cycle the list across the selected bots (bot1→proxy1, bot2→proxy2, …).
- **Random** — give each bot a random proxy from the list (unique when the list is at least as long as the target set).
- **Same to all** — point every selected bot at the first proxy.
- **Random · unique IP** — a distinct IP per bot that no other bot holds.
- **Best ping · unique IP** — the same, but the best measured route to 2b2t first (see section 6; proxies it hasn't measured come after the good ones).
- Entries may carry credentials: `host:port`, `host:port:user:pass`, or `user:pass@host:port`.
- The **Errored** button selects only the bots whose console currently shows proxy errors (see *Proxy health* below), so you can reassign just the broken ones from a pasted list.

CLI:
```bash
abm proxybulk --list "1.2.3.4:1080,5.6.7.8:1080" --targets all --mode roundrobin --restart
abm proxybulk --list "..." --targets errored --mode random --restart   # fix only broken bots
```

---

## 3. Import from Webshare (API)

If your proxies come from a [Webshare](https://www.webshare.io/) subscription, **🌐 Proxies → Import from Webshare** pulls the live list straight from their API and round-robins it across your bots — no copy-paste.

**Steps:**
1. Get your API token from the Webshare dashboard → **API**.
2. Paste it into the token field. Pick the **plan type** (below) and the **auth model**. Optionally filter by **Countries** (e.g. `US,CA`) and **Valid only**.
3. **Count** previews how many would import (changes nothing). **Import & assign** writes them.

### Plan type

A Webshare account can hold more than one plan at once — commonly a large shared **Datacenter** plan (`default`) alongside a smaller, dedicated **Static Residential** plan (`isp`). This matters because `/proxy/list/` on Webshare's API **silently returns the datacenter plan by default** if no plan is specified — there's no error, you just get the wrong pool. Datacenter-range IPs are exactly what anti-bot systems on most game servers flag as hosting/VPN traffic, while static residential IPs look like a real home connection.

The **Plan type** card above the import panel lets you choose explicitly instead of guessing:

- **Static Residential** / **Datacenter** — click **Refresh plans** to pull your account's live plan list (via Webshare's `/subscription/plan/` endpoint); ABM auto-selects the matching active plan's id for you. The plan list below the toggles shows every plan on the account with its subtype, id, proxy count, and status, so you can confirm which one you're about to pull from.
- **Custom plan ID** — type a plan id directly (useful if your account has more than one plan of the same subtype, or a plan Webshare doesn't label cleanly).

Whichever is selected feeds the `plan_id` used by both **Count** and **Import & assign**.

CLI:
```bash
abm webshare plans                 # list this account's plans with subtype/status/count
abm webshare count  --plan-id 12220387
abm webshare import --plan-id 12220387 --auth userpass
```

### The two auth models

| Model | What it writes | When to use |
|-------|----------------|-------------|
| **User / pass** | each proxy's `host:port` **and** its username + password | Anywhere. No whitelisting needed. The password lands in `config.json`. |
| **IP-authorized** | `host:port` only, and **wipes** any stale credentials | First add this **VPS's public IP** to Webshare → **IP Authorization**. Then the proxies need no credentials. |

Each imported proxy is **enabled** and set to type **HTTP**. The target set is shared with the Bulk panel.

CLI:
```bash
abm webshare count  --token <KEY>                              # how many would import
abm webshare import --token <KEY> --auth userpass --save-token --restart
abm webshare import --auth ip --countries US,CA                # reuses the saved token
```

The token can also come from the `WEBSHARE_TOKEN` environment variable.

### Saving the token
**Save token** stores it under `settings.webshare` in `instances.json`, **base64-obfuscated** so it's not eyeball-plaintext. ⚠️ **This is obfuscation, not encryption** — anyone who can read `instances.json` can recover it. See **[[Security]]**.

---

## 4. Proxy health & auto-fix

Webshare (and other providers) periodically **remove proxy IPs** — for performance, abuse, or plan changes. When that happens a bot keeps trying its now-dead IP and spews proxy errors in its console while making no progress. The **Proxy health & auto-fix** panel (top of **🌐 Proxies**) finds and fixes these in one place.

- **Scan** reads each running bot's console and flags the ones showing proxy errors, with the matching line as **evidence** so you can confirm it's a real proxy fault (not just a transient hiccup).
- **Re-import & fix (Webshare)** pulls a fresh proxy list from your Webshare subscription and reassigns it to the chosen bots, then restarts them so the new IP takes effect. Choose:
  - **Fix scope** — **Errored only** (default), **Selected** (the chips below), or **All**.
  - **Assign** — **Best ping** (default: free IPs no other bot holds, best measured route to 2b2t first, see section 6), **Random**, or **Round-robin**.

It reuses the Webshare token + auth model from the *Import from Webshare* panel (a saved token is reused when the field is blank). To fix from a **pasted list** instead of Webshare, click **Errored** in the Bulk panel and apply with **Random** + *Restart after*.

**Tuning detection.** Errors are matched against a default set of patterns covering the common "proxy refused / timed out / unreachable / failed to connect" wordings. If your proxies word their errors differently, add your own to `settings.proxy_health.patterns` (a list of regexes) in `instances.json` — the scan's evidence line tells you the exact text to match.

CLI:
```bash
abm proxyhealth                                              # list bots with proxy errors
abm webshare import --targets errored --mode random --restart   # re-import + fix the broken ones
```

---

## 5. Live proxy fixer (automatic)

Section 4 fixes dead proxies when you click. The **Live proxy fixer** does the same thing on its own, so a bot whose proxy IP died is back online in minutes instead of whenever someone looks.

**How it keeps cost low**

- Every 5 minutes (`scan_min`) it reads each running bot's console for proxy errors — a local read, **no network**.
- About once an hour (`sweep_min`, minimum 10) it asks Webshare for the plan's proxy list: **one request per 100 proxies** (a 300-proxy plan is 3 requests, a few tens of KB). It also does this early — at most every `evidence_cooldown_min` (10) — when a console shows a *new* proxy error; an old error line left in the scrollback never triggers a call.
- A bot's proxy is replaced only if it is really dead: Webshare marks it **invalid**, or a TCP probe cannot reach it, or it is **not in the plan and** the console is erroring. A healthy proxy from another provider is left alone.

**What it does to a dead one**

- Picks a **valid proxy from the same plan** that **no other bot holds** (preferring the old proxy's country), writes it with its credentials (or host:port only if `auth` is `ip`), and **restarts the bot** if it was running. Stopped bots with autostart are fixed but not started; dormant bots are never touched.
- **A bot that is connected right now (in a queue or in game) is never restarted for a fix.** Its proxy evidently works for it, and a restart would cost its queue place. The fix waits (the card says so) and happens once the bot disconnects and can't get back in. The same goes for a login update.
- Never fixes the same bot twice within `bot_cooldown_min` (15), replaces at most `max_per_run` (10) per pass, and says so loudly if the plan has no free proxy left.
- If you keep a proxy pool on the Proxies page, it is refreshed from the live list. Each replacement raises a `watchdog` notification and is recorded in the card's history.

**Which plan?** `plan_id` can be pinned; otherwise the first run picks the active plan that already holds most of your bots' proxies and remembers it, so the fixer never quietly moves a fleet between Datacenter and Static Residential.

**One pool instead (`mix_plans`).** If you don't mind which plan an IP comes from, tick **Use every Webshare plan as one pool** in the Live proxy fixer card. Every active plan then counts as one pool, and a bot gets the best free IP of *any* plan type, Datacenter or Static Residential. The same applies everywhere ABM hands out a proxy: fixer replacements, the 2b2t prio policy, the pre-start route check, moves off a bad route, and ticket-bot deploys (which then ignore `settings.bot_api.proxy_plan_id`). With it off (the default), a bot only ever gets an IP of its own plan type.

```
abm proxyfix status
abm proxyfix dryrun            # show what it would change, change nothing
abm proxyfix run               # check now and fix
abm proxyfix enable [--plan-id N] [--sweep-min 60] [--scan-min 5] [--no-restart]
abm proxyfix disable
```

It runs inside `abm serve`, so the manager must be running. Needs a saved Webshare token (or `WEBSHARE_TOKEN` in the manager's environment).

With **Route ping** (section 6) turned on, a replacement is the best-ranked free proxy of the same plan type (of any plan type, with one pool) rather than a random one of the old proxy's country.

---

## 6. Route ping to 2b2t (automatic)

Every Webshare proxy works, but they are not equal. Measured from the host to 2b2t, the typical proxy is about 80 ms, the best are 40–55 ms, the slowest 10% are 120 ms or more, and now and then one accepts its login but can't reach the server at all. **Route ping** measures this for every proxy and hands out the best ones. Turn it on in **🌐 Proxies → Route ping to 2b2t**.

**How it measures.** A real Minecraft server-list ping is sent *through* each proxy to 2b2t, using the proxy's own login, and the ping/pong round trip is timed: host → proxy → 2b2t and back, the same path the bot's packets take. Your direct line is measured the same way (that's what prio bots use). One reading is noisy, so a route is judged on the **median of its recent readings** and on whether any recent reading failed.

- Every proxy on the account's active plans: every 6 hours (about half a minute for 300 proxies).
- The proxies your active 2b2t bots use, the 8 most promising free ones, up to 8 never-measured ones (a new plan, or IPs Webshare just swapped, are known within the hour instead of at the next full round), and your direct line: every 15 minutes.
- Each reading moves about 13 KB of proxy bandwidth (2b2t's server-list reply), roughly 1 GB a month in total.
- If your direct line fails too while most proxies fail, the round is thrown away: that's your internet or 2b2t being down, not the proxies.

**What it does with the numbers** (only bots whose server is 2b2t):

- **Every proxy ABM hands out is the best free one**: live fixer replacements, the 2b2t prio policy, Webshare imports and re-imports set to **Best ping** (now the default there), **Best ping · unique IP** in Bulk assign, and bots created by the ticket bot.
- **A bot's IP is changed only when the IP is the problem, and only when the bot has nothing to lose** (the rule: change it only after the bot got kicked for something it couldn't avoid, and then at most once per queue session). It is never changed while the bot is in a queue or in game, and never just to get a better ping.
- **Right before a bot starts**, its proxy gets a fresh check. If it can't reach 2b2t right now, keeps failing, or failed a recent check, the bot is switched first. It's starting anyway, so this costs no extra restart.
- **Right after a bot keeps getting dropped** (if *Give a running bot a new proxy when it keeps getting dropped or can't connect* is ticked). Some proxies pass every check and still cut the bot's connection every 15 to 45 minutes, so it never gets through the queue. Once a minute ABM reads each running 2b2t bot's console (locally, no network). When a bot is dropped **twice through the same proxy within 3 hours** (connection reset, timed out or closed), it gets the best free proxy right after the drop, while it's at the back of the queue anyway. What doesn't count:
  - one drop on its own (every proxy has the odd one);
  - a drop that hit two or more other bots at the same moment: that's 2b2t or your internet, not the proxy;
  - a drop more than 5 minutes ago (by then the bot is in a new queue session);
  - a disconnect by hand, a 2b2t restart or kick, "logging in too fast", or a proxy refusing the login (the live fixer handles that).

  At most once an hour per bot, never while a player is connected to it. The new IP starts its own count. Each bot's row in the card shows how often it was dropped through its proxy in the last 3 hours.
- **A running bot whose route keeps failing while it can't connect** gets another proxy (same switch): after two checks in a row, at most one such move every 15 minutes, never the same bot again within 6 hours. A bot that is connected through its proxy is never moved for failed readings: its connection is working.
- **Faster-proxy swaps are off.** With `speed_swaps` on, ABM also switches a bot at its start when its proxy is **25 ms or more slower** than the best free one, and moves a running bot whose route stays at **150 ms or more** while a free proxy does under half that. Both change a working IP for a few milliseconds, and the running move also costs the bot its queue place, which is why they're off by default.
- **A refused login** where Webshare lists a different one for that proxy is the bot's problem, not the proxy's. The proxy keeps its good standing, and the bot keeps its IP and gets Webshare's login.
- Prio bots stay direct (the **2b2t proxy policy** switch in the Live proxy fixer card: prio accounts connect direct, every other 2b2t account through a proxy); their card shows the direct line's ping. A bot that gains or loses prio while it is connected is switched only once it disconnects, gets dropped, or next starts, so it keeps its place. A bot that loses prio goes back to its old proxy only if that proxy is still on one of the account's active Webshare plans; otherwise it gets the best free one.

Each bot card shows its route ping next to the connection state (green under 70 ms, yellow under 120 ms, red above, or **⚠ route failing**). The card in the Proxies window shows your direct line, the proxy pool's spread, the best free proxy right now, every 2b2t bot's route with a note on what will happen to it, and the recent switches with their reasons. Switches also raise a `watchdog` notification.

Measurements are kept in `instances.json.routerank.json` next to the manager's config. It holds no logins or passwords. Settings live under `settings.route_rank` in `instances.json`: `full_h` (6), `quick_min` (15), `top_n` (8), `auto_move` (on), `drop_count` (2), `drop_window_min` (180), `drop_fresh_min` (5), `drop_cooldown_min` (60), `speed_swaps` (off), `upgrade_ms` (25) and `bad_ms` (150) for speed swaps, `move_gap_min` (15), `bot_cooldown_h` (6), and `exclude`, a list of bot names it must never touch.

## How proxies relate to IP bans

Running many bots from a single VPS IP is an easy pattern for a server to detect and ban. Proxies give each bot a distinct exit IP. **IP-authorized** Webshare mode whitelists your VPS IP, which means *any* process on that VPS (and anyone who shares that IP) can use your proxy pool — prefer **user/pass** if that matters to you.

> Proxies do not make bot activity undetectable, and they don't change the rules of whatever server you connect to. Make sure your use complies with that server's rules and your proxy provider's terms.
