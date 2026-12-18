# Changelog

Release history for Aquarius Bot Manager. Downloads are on the [Releases page](https://github.com/aquariusnetwork9/Aquarius-Bot-Manager/releases); the version is also shown in the dashboard header and via `abm --version`.

## v4.0.15 — *latest*

- **Runs natively on Windows, with no command line.** Double-click `Start Aquarius Bot Manager.bat`, click **Yes** once, and everything else happens in your browser. The first start downloads a private Python and Java into the manager's folder, then opens the dashboard and the setup wizard, where you create your login and can turn on **start at boot** (a Windows scheduled task). Bots run as background processes instead of tmux sessions. Stop types the bot's own `shutdown` command first, a crashed bot shows as **crashed**, and per-bot memory caps use Windows Job Objects (CPU caps are Linux only). Linux installs work as before.
- **Linux no longer needs psutil.** Port checks and deploys work on a stdlib-only Python again, as the README promises; the installer now adds `python3-psutil` anyway for the full socket and process view.
- **Sort and filter the bots on the dashboard.** A bar above the cards has a search box (name, account, software version), one **Filter** menu and a **Sort** menu. In Filter, tick any mix of status, connection (in game, in queue, reconnecting, restarting, offline), proxy software, route (direct, through a proxy, failing or flaky, not measured), autostart and account. Ticks in the same group add bots; ticks in different groups narrow them down. Each option shows how many bots it would match. Sort by status, queue position, ping, name, account, software, CPU, memory or autostart, and reverse it with the arrow. Bots with no value for the sort always go last. Your choice is saved in your browser, and **✕ Clear** goes back to the default.
- **Card colours show each bot's state.** The bar on the left of each card is green in game, yellow in queue, orange reconnecting, red offline or crashed, and grey when stopped or no account is signed in.
- **The instance count stays at the top.** "25 instances · 24 running ● live" now sits in the header, so it doesn't scroll away.
- **Live viewer inventory: equip armor, right-click menu, glint and trims.** In the Control tab, click a piece of armor (or an elytra) to put it on, and click a worn piece to take it off. Right-click any item for more: equip, put in or swap into the offhand, hold a hotbar slot, drop one, or drop the whole stack (asks first). It needs control turned on for the bot.
  - Enchanted items shine with the real moving enchantment glint, and so do items that always shine, like enchanted golden apples, enchanted books and bottles o' enchanting.
  - Armor trims show in the trim's material colour. This needs the bot's proxy to send trim data (AquariusProxy with the viewer trim update).
  - Fixed: the enchanted golden apple, compass, clock, crossbow and a few other items showed an empty slot.
- **Console autocomplete.** The bot console and the live viewer's command box suggest command names and aliases as you type, then each next word from the command's usage (for example `inventory` → `drop` → `stack`). Tab completes, ↑↓ choose, Esc closes. It needs the bot's viewer to be on, since that is where the command list comes from.

- **Textured 3D view of what the bot sees.** The POV tab now shows the bot's surroundings with real Minecraft block textures, as if you were logged in yourself. It needs a bot on AquariusProxy with the `/viewer/blocks` feed; other bots keep the old basic view.
  - 1st person, 3rd person and a free orbit camera (drag to turn, scroll to zoom). The camera stops at walls instead of going inside them. **⛶** opens it full screen in a new tab.
  - Mobs have their real models and skins: piglins, zombies, skeletons, creepers, endermen, spiders, farm animals, villagers, iron golems, ghasts, blazes, slimes and more. They show the armor and items they hold.
  - The bot and other players wear their own skins, armor, elytra and held items. For older proxies, the bot's skin comes from Mojang and its gear from the inventory feed.
  - Dropped items spin on the ground, XP orbs glow by size, and arrows, pearls and other projectiles fly. Chests, ender chests, shulker boxes, beds, signs and item frames are drawn too.
  - The block and item textures are baked once from your own 1.21.4 client jar with `mcassets_build.py` and are only served to logged-in users. Player skins are fetched once and cached.
- **Fleet status for the Discord status board.** New read-only `GET /api/bot/fleet` lists every bot's process state, in-game or queue position, prio flag, account and Discord channel.
- **Queue positions stay current for bots that don't log chat, without touching their console.** ABM reads the position from the bot's own server-list entry (the same "In Queue [pos / total]" line a player sees in the multiplayer screen). It no longer types `status` into the console. Bots with "log pings" on show one short ping line each time, so ABM asks those only every 5 minutes; with it off, every 30 seconds.
- **Users can change everything about their own look.** The 🎨 Appearance window for users and share links now has the layout choices too: Graphite or Client, the sidebar style (off, icon rail, full or command center), left or right, and the console style. It keeps the theme, accent, font, text size and background.
  - Users now see the same card layout as the owner by default: the sidebar with a full-width card grid, instead of one narrow column.
  - **Reset to default** goes back to a snapshot of the owner's look. The first snapshot is taken automatically. The owner can take a new one with **Use my saved look as the default** in Settings → Appearance. Changing the owner's own look doesn't change other people's default until then.
  - The sidebar only shows what a user can open: Dashboard and Notifications. The host gauges are hidden for users, since they could only show "?".
  - Fixed: with the sidebar off, the dashboard shrank to one narrow column.
- **A bot that loses prio gets its own IP right away.** With "prio bots go direct" on, a bot that ABM put on a direct connection and that loses prio is moved back onto its reserved proxy straight away. Before, it waited until its next disconnect.
  - **In the queue:** it is restarted onto its proxy at once. It has only just joined the normal queue, so it loses almost nothing.
  - **In game:** its proxy is switched on live through the console. It keeps playing, and its next reconnect uses its own IP.
  - **Faster checks:** the prio loss is acted on the first time it is seen, and the prio check runs every 30 seconds instead of 60.
- **Your own proxies are recognised by their address too.** A bot set up with an own proxy server's raw address instead of its proxy name is now counted as using that IP. That IP is never handed to another bot, and the bot is never moved off it.

## v4.0.14-test

- **Two new text sizes: Bigger and HUGE.** The text size choice in Appearance now goes Compact · Normal · Large · **Bigger** · **HUGE**. It's in the users' 🎨 Appearance window and in the owner's Settings → Appearance.
  - Bigger shows the whole dashboard at twice the normal size: text, buttons, cards and the top bar. HUGE shows it at three times the size.
  - Pop-up windows keep their normal size, so the Appearance window always fits on screen and you can switch back.
  - Large is unchanged, so nobody's current view changes.
- **Pearl Stasis lists the bot's real pearls.** The Pearl Stasis page on the control surface now shows every pearl the bot keeps, grouped by player, with the coordinates and which pearl is each player's default.
  - **▶ Load** pulls a pearl, **🗑** deletes one, and **＋** adds one. They use the bot's own `pp load`, `pp del` and `pp add` commands.
  - The **▶ Load pearl** button at the top asks which player, then loads that player's default pearl (or their only pearl if they have no default).
  - The **⤓ Drop** and **💾 Save** buttons were removed from Pearl Stasis. They never did anything.
  - The header shows the real count, for example "10 pearls · 5 players · default “Base”".
  - **Live configuration** now shows the bot's Auto load and Auto detect settings.
  - Pearl coordinates are hidden too when you click 🙈 Mask coordinates.
  - Bots without the per-player pearl list keep the old Pearl locations list.

## v4.0.13-test

- **Users pick their own look.** People who log in with a user account or a share link now get a **🎨 Appearance** button in the top bar. They can choose a theme, accent colour, font, text size and a background picture.
  - It only changes their own view. The owner's look and other people's views stay the same.
  - A user account keeps its choice on every device. A share link's choice is kept for everyone who uses that link.
  - Until they pick something, they see the look the owner set in Settings → Appearance. Before this version they always saw the plain default look. **Reset to default** brings back the owner's look.
  - The owner and admin users still set the shared look in Settings → Appearance.

## v4.0.12-test

- **Your own proxy pool, handed out before Webshare.** `settings.own_pool` lists your own proxies (host, port, login, label). ABM hands them out before any Webshare proxy: in live fixer replacements, the 2b2t prio policy, pre-start picks and ticket-bot deploys.
  - A working own proxy beats even a faster Webshare one; a failing one goes last.
  - They're written as SOCKS5 with their own login.
  - They're never swapped away from a bot.
  - They keep working when Webshare is down or empty.
  - A proxy a bot already uses, under its pool name or as the server's raw address and port, isn't offered again, and neither is one a planned proxy points at.
  - Several proxies on one server each get their own host name (for example through the hosts file), because ABM treats a host as one IP.

## v4.0.11-test

- **Your own proxies are never swapped.** List their hosts in `settings.route_rank.own_hosts`, for example a proxy server of your own. A bot on one of them is never moved to another proxy:
  - the drop watch skips it;
  - the live fixer leaves it alone, even if it looks dead;
  - the prio policy always counts it as the bot's own proxy to go back to.

  Instead, when such a bot keeps failing to connect through it, you get a `watchdog` alert. That means 3 failed attempts in 10 minutes while not connected, and not after a manual disconnect. The alert repeats at most hourly, and a second message says when the bot is connected again. The Route ping card shows "your own proxy — never swapped" on those bots.

## v4.0.10-test

- **Each bot card shows the Minecraft account it plays as** (⛏ under the bot's name), read from the bot's config. A bot that hasn't signed in yet says *no account signed in*.

## v4.0.9-test

- **Planned proxies.** A proxy can be planned for a bot (`settings.proxy_planned`), for example one of your own IPs. ABM puts it on at the first moment it costs the bot nothing:
  - a stopped bot gets it written right away and uses it at its next start;
  - a running bot that isn't connected is switched right away;
  - a bot that was just dropped is switched while it's at the back of the queue anyway.

  A bot in a queue or in game keeps waiting, and so does one you disconnected by hand. The **Live proxy fixer** card lists what's waiting and why, and what was switched. The drop watch leaves a bot with a planned proxy alone.

## v4.0.8-test

- **A bot's IP is only changed when it got kicked for something it couldn't avoid, and at most once per queue session.** ABM no longer restarts a bot that is connected (in a queue or in game) to change its proxy: the live fixer, the 2b2t prio policy and route ping now wait until it disconnects, so it never loses its place for a proxy change. A dead proxy still gets replaced as soon as the bot can't get back in.
- **New: a new proxy right after a bot keeps getting dropped.** Some proxies pass every check (the login works, 2b2t answers, the ping is fine) and still cut the bot's connection every 15 to 45 minutes, so it never gets through the queue. ABM now reads each running 2b2t bot's console every minute, locally with no network. When a bot is dropped twice through the same proxy within 3 hours (connection reset, timed out or closed), it gets the best free proxy right after the drop, while it's at the back of the queue anyway. A drop that hit other bots at the same moment (2b2t or your internet) doesn't count, nor does one disconnect on its own, a disconnect by hand, a 2b2t restart, a rate limit or a refused proxy login. At most once an hour per bot, never while a player is on it. It's part of **Give a running bot a new proxy when it keeps getting dropped or can't connect** in **Proxies → Route ping to 2b2t**. See **[[Proxies]]** section 6.
- **Route ping no longer changes a working IP just to get a better ping.** Bots still get the best free proxy whenever they need a new one, but a working proxy is no longer swapped at a start for being 25 ms slower, and a running bot is no longer restarted for a slow route. Both are still available with `settings.route_rank.speed_swaps`.
- **2b2t prio policy: a stored proxy that is no longer on the Webshare account isn't turned back on.** When a bot loses prio, it goes back to its old proxy only if that proxy is still on one of the account's active plans. Otherwise it gets a fresh one, so it doesn't land on a cancelled plan's IP or another provider's.

## v4.0.7-test

- **One pool across Webshare plans (optional).** New switch in **Proxies → Live proxy fixer**: *Use every Webshare plan as one pool*. On, every active plan counts as one pool and a bot gets the best free IP of any plan type, Datacenter or Static Residential: in fixer replacements, the 2b2t prio policy, the pre-start route check, moves off a bad route and ticket-bot deploys. Off (the default), a bot only ever gets an IP of its own plan type, as before. See **[[Proxies]]** section 5.
- **Route ping: new IPs are measured within the hour.** Each 15-minute check now also measures up to 8 never-measured IPs, so a new plan, or IPs Webshare just swapped, can be handed out on their real ping long before the next 6-hourly full check.

## v4.0.6-test

- **Route ping: every proxy's real route to 2b2t is measured, and bots get the best ones.** A Minecraft server-list ping is sent through each proxy (and over the direct line) and the round trip is timed, so ABM knows each proxy's ping to 2b2t and whether it gets through at all. Every proxy ABM hands out is now the best free one: live fixer replacements, the 2b2t prio policy, Webshare imports (**Best ping**, the new default), bulk assign (**Best ping · unique IP**) and ticket-bot deploys. A bot about to start is switched first if its proxy can't reach 2b2t, keeps failing, or is 25 ms+ slower than the best free one. A running bot is moved only off a clearly bad proxy (keeps failing while the bot can't connect, or 150 ms+ when a free one does under half), one bot per 15 minutes, never while a player is on it. A refused login where Webshare lists another one keeps the bot's IP and switches it to Webshare's login. Bot cards show their route ping; **Proxies → Route ping to 2b2t** shows the direct line, the pool and every bot's route. All proxies are checked every 6 hours and the ones in use every 15 minutes, about 13 KB each. See **[[Proxies]]** section 6.
- **Live proxy fixer:** a replacement is never a proxy that another part of ABM handed out moments earlier.

## v4.0.5-test

- **Bots no longer drop out of the manager after a restart (Windows).** The old helper could exit a moment after its replacement started and delete the new helper's pid file, leaving a live bot shown as stopped or crashed, unreachable by Stop, and open to a second copy being started on top of it. Stop now waits for the helper to exit, a helper only removes its own pid file, a slow helper is no longer treated as dead, and a bot that has lost its pid file is found again automatically.
- **Dashboard connection state now comes from the bot's real network connection.** Whether a bot is connected is read from the operating system's socket table, and the console is only used to tell queue from in-game. This fixes connected bots showing Offline, in-game bots stuck on an old queue position, and disconnected bots still showing Online. Bots retrying now show **Reconnecting…**, with the reason if their proxy is refusing them. Dashboard polls can no longer overlap and repaint older data.
- **The live proxy fixer now tests the proxy login.** A proxy with an open port and a dead login used to count as healthy. Each active proxy now gets a real login attempt on every sweep, and a refused login gets the proxy replaced. All active Webshare plans are listed, and a replacement stays on the bot's plan type: Static Residential bots stay on Static Residential, and nothing moves onto it by itself.
- **A restart no longer leaves a connected bot offline.** Bots with `autoConnect` off are told to `connect` again once the restart finishes, if they were connected before it.

## v4.0.4-test

- **Live proxy fixer.** Dead proxy IPs are now found and replaced automatically instead of waiting for someone to notice a bot sitting offline. A free console check every 5 minutes (no network) watches running bots for proxy errors; a Webshare list check runs about once an hour (roughly one small API request per 100 proxies in the plan) or sooner — never more than every 10 minutes — when a bot reports a *new* proxy error. A proxy is only replaced when it is actually dead (Webshare marks it invalid, or it is unreachable, or it is unlisted *and* erroring); the replacement is a valid proxy from the same plan that no other bot holds, preferring the old proxy's country, and a running bot is restarted so it comes back on the new IP. Dormant bots are never touched, a bot is never fixed twice within 15 minutes, and at most 10 are replaced per pass. Turn it on in **Proxies → Live proxy fixer**, or `abm proxyfix enable`; `abm proxyfix dryrun` shows what it would do without changing anything.
- The proxy-error scan now works on any platform (it asked tmux directly before).

## v4.0.3-test

- **Webshare import now distinguishes Static Residential (ISP) plans from shared Datacenter plans.** A Webshare account can hold more than one plan at once, and the raw `/proxy/list/` API silently returns the shared datacenter pool if no plan is specified — no error, just the wrong IPs, which are exactly what anti-bot systems on most game servers flag. The **🌐 Proxies** dashboard's Import-from-Webshare panel gets a new **Plan type** card: toggle Static Residential / Datacenter / Custom plan ID, **Refresh plans** to pull the account's live plan list (id, subtype, proxy count, status) via Webshare's `/subscription/plan/` endpoint, and the matching active plan is auto-selected for both **Count** and **Import & assign**. New CLI: `abm webshare plans`.

## v4.0.2-test

- **Each new bot gets its own client port.** Deploy picks a random free port from 25600–29999 instead of the proxy's default 25565, checked against every bot's configured ports and anything already listening. A port you already customized is kept if it's free.

## v4.0.1-test

- **Add Plugin.** A button on a bot's Console tab installs a plugin from a `.jar` link using the proxy's own `plugin download` command, then restarts the bot only if the download succeeded.

## v4.0.0

Consolidates everything below since v3.21.1 (most of it previously unreleased) plus a new
notification system that makes Discord fully optional, not just "no longer required."

- **🔔 My Notifications — per-person alert routing.** A new dashboard page where each person
  (owner, a named user, or a guest share link) picks exactly which bot + event *they* personally
  want, delivered to **one personal ntfy topic** generated the first time they open the page —
  scan its QR once, everything opted into afterward shows up on the same subscription. This is
  **server-side filtering**, not a shared firehose: the manager relays each bot's raw events and
  only forwards a copy to people who opted in to that specific bot + event, so two people on the
  same fleet can have entirely different alert sets on entirely different phones. Access
  revocation is automatic (pull someone's bot access and their personal alerts for it stop on the
  next event, no cleanup step) and admins get a direct **🔕 Mute** button on top of that. Server
  and Topic show as separate copyable fields (plus a tap-to-open `ntfy://` deep link) so a manual
  subscription can't end up broken by pasting the combined link into the wrong field. Alerts are
  tagged with the bot's **in-game name**, not just its ABM instance name. A paced send queue with
  429 retry smooths bursty sends instead of dropping them. See **[[Notifications#my-notifications]]**.
- **Per-bot event catalog: 4 → 22 events.** New categories — **combat/safety** (attacked, death,
  health-auto-disconnect, totem popped, out of totems, out of food), **proxy security** (blocked
  whitelist/blacklist attempts), **queue** (fully online, priority status, warnings), **account**
  (Microsoft device-code login), **proxy access** (client/spectator connect-disconnect on *your*
  proxy), **maintenance** (update available, plugin load failure) — near-Discord-parity for
  everything event-bus-driven. The 18 new events default off; the original 4 keep defaulting on.
  Requires AquariusProxy 5.13.2+ for the new categories.
- **Self-hosted ntfy support.** Every ntfy config (fleet topic, per-bot topics, personal topics)
  points at any server via one setting. Documented recipe: native apt/systemd install, the
  `server.yml` settings worth changing, fronting it with a Cloudflare Tunnel or Tailscale Funnel
  (no domain needed), and a real gotcha found setting this up live — Cloudflare hard-blocks
  Python's default `urllib` User-Agent (error 1010) behind a tunnel; ABM's sends now set an
  explicit one. Removes ntfy.sh's rate limit (60 request burst, ~1/5s replenish) for a busy fleet.
  See **[[Notifications#self-hosting-ntfy]]**.
- **Theme-aware `<select>` styling, platform-wide.** Native dropdowns everywhere now follow the
  active theme instead of falling back to browser-default (often white) chrome on dark presets.
- **Push notifications via ntfy, replacing Discord as the required alerting path** (the foundation
  this release builds on). A **Settings → Notifications** tab: a generated, per-box ntfy topic (no
  account needed — scan the QR or paste the topic into the app), per-event priority/tags for jobs,
  watchdog restarts, and a bot's process going offline/coming back, and an optional **Apprise**
  fanout (Telegram/Pushover/Slack/etc — installs on demand, never a hard dependency). The existing
  Discord webhook still works, filed under "Legacy" — a real error message instead of a raw
  traceback when `pip` is missing, auto-install of `python3-pip` via System actions, and a PEP 668
  externally-managed-environment workaround for installing Apprise all shipped as follow-ups.
- **Bots now notify on process offline/online even without a watchdog job configured.**
  Previously, crash detection only fired with an `on_crash` watchdog job for that specific bot —
  the scheduler now diffs every instance's status each tick and fires regardless.
- **AquariusProxy's own alerts (visual range, MC connect/disconnect) go straight to ntfy too**, no
  Discord required — bot's **Config** tab under Notifications. Requires AquariusProxy 5.12.3+.
- **The Graphite box chip is a real switcher, not just a shortcut to the Boxes panel.** An in-place
  dropdown — current box + every linked box with a live online/offline dot — replaces jumping
  straight to the full Boxes modal, with the modal demoted to a **🖥 Fleet…** entry at the bottom.
  The Client theme's pill switcher shares the same logic. See **[[Multi-VPS Controller]]**.
- **No more dead-end "Open" buttons.** An offline box now reconnects its tunnel first and only
  switches once that succeeds. The controller's own row in the Boxes panel gets a working **Open**
  too, so there's always a way back to it.
- **Fix: the box switcher wasn't actually hidden from guests/non-admin users** in the Graphite
  sidebar — the chip and nav link rendered for everyone (requests still 403'd server-side, but the
  controls shouldn't have been visible at all). Now `owner-only`-gated in the sidebar.
- **Fix: the manager's self-update could silently fail to restart.** `abm selfupdate` reported
  success even when passwordless-sudo restart wasn't configured, leaving the old code running with
  no indication anything was wrong. Now checks sudo access first and reports a clear error.
- **New wiki page: [[Custom Domain]]** — wiring one address to your whole fleet via a Cloudflare
  Tunnel.
- Copy pass across Settings, Automation, the README, and the wiki making explicit that Discord is
  now a fully optional legacy fallback — nothing in the notification system depends on it.

## v3.21.1

- **Client theme (beta) — a tab-based dashboard layout, opt-in.** A second visual theme alongside today's dashboard (now labeled **Graphite**). Pick it in **Settings → Appearance**: a top tab bar (Dashboard / Fleet / Activity / Automation) replaces the sidebar, the rest of the toolbar collapses into a **⋯ overflow menu**, and a themed **box switcher** appears next to the brand for owners/admins managing more than one box. The Console tab gets its own visual style under Client — **Threaded Log**, **Message Feed** (Discord-like grouping), or **Status Deck** — picked from the same Appearance panel, rendered over the same real console output (best-effort line classification: a misclassified line only changes which visual lane it lands in, never the text). Accent color, font pairing, and background image are shared between both themes. Defaults to **Graphite** on every box — nothing changes until you switch it on. The 48-module Control Surface keeps its existing v1/v2/v3 styles for now; a matching Client style is a fast-follow.
- **Appearance settings now propagate across the fleet.** Saving a theme/layout change on the controller pushes it to every registered node in the background, so the whole fleet renders the same look instead of each box needing to be set individually.

## v3.21.0

- **The Console tab now renders color and clickable links.** The live console tail was plain text — colored log output came through as raw ANSI escape junk (or got silently stripped), and URLs were inert. Color/bold formatting now renders as it would in a real terminal, and `http(s)://` links are clickable (opens in a new tab). Applies to both the bot drawer's Console tab and the Telemetry page's mini console. Log text is HTML-escaped before any of this runs, so console content — which includes live, untrusted 2b2t chat — can't inject markup.
- **You can now send a bare Enter.** The console command bar silently refused to send an empty line, so there was no way to accept a bracketed default in an interactive prompt (e.g. a launcher's first-run setup wizard asking for a port) the way you can in a real terminal. An empty box + Enter/Send now sends a plain Enter keypress.
- **"⟲ Re-run installer" button in the Console tab.** For when a bot's first-run setup wizard got answered wrong or was interrupted: backs up `config.json` (timestamped, in the bot's own folder) and restarts the bot so the wizard runs again. The Minecraft account (`mc_auth_cache.json`) and the jar are left untouched. Owner-only, confirmation required.

## v3.20.1

- **Spatial map: per-bot "explored chunks" recorder.** The fullscreen map now records a persistent, Xaero-style trail of everywhere a bot has actually rendered — polling the bot's existing `/viewer/map.png`, composited into a per-bot 512px tile pyramid on disk (void stays unrecorded). A **record** toggle gates new writes; playback always shows what's already saved, so switching it off just stops growing the trail. Right-click the map for **Go here / Copy coords / Add waypoint / Measure**, and waypoints persist per bot. No bot/jar changes — everything lives ABM-side. Needs `python3-pil` (installed automatically by `install.sh`; a missing Pillow just makes the recorder a no-op).
- **Users & share links can now grant access to bots on other nodes.** The bot picker in the Users and Share-link modals only ever listed bots on the local box, so there was no way to check a remote node's bot as an explicit per-user or per-share target — even though the "@node" label was already supported. It now pulls the full fleet (controller + every registered node) the same way the Fleet view does, so remote bots show up as `name @node` and can be picked directly. "All bots" is unchanged and still covers local bots only.

## v3.20.0

- **The item-list pickers are now live and editable.** The populated chip + dropdown pickers on **Action Limiter** (illegal items), **Auto Eat** (food list), **Auto Miner** (ore targets), and **Auto Drop** (drop list) were a read-only mockup — the "+ add item" dropdown did nothing. They now bind to the bot's **real config field**: each shows the bot's actual list and **adding/removing an item persists immediately** to the running bot (gated by the per-module **config** permission; read-only without it). Requires **AquariusProxy 5.12.2+** — its `/control/config` op API now handles string **Set** fields (`itemsBlacklist`, `foods`) and list **remove-by-value**, which it previously couldn't edit at all. Older bots / unmapped fields stay read-only.

## v3.19.1

- **Action Limiter no longer pre-lists "illegal" items.** The module's illegal-items picker shipped with 13 items (command blocks, barrier, spawner, bedrock, debug stick, …) pre-selected — but 2b2t (anarchy) allows basically any item, and the bot's real blacklist defaults empty. The card now starts with **no illegal items listed**; the catalog stays in the **+ add illegal item** dropdown for anyone who deliberately wants to restrict one.

## v3.19.0

- **Fullscreen world map, rebuilt as a live satellite map.** The ⛶ Fullscreen map is now a full Leaflet slippy-map with a **"satellite" base layer** rendered from the [2b2t.place](https://2b2t.place) tile snapshot of the greater-spawn region — pan and **zoom out to Xaero World-Map scale** (the whole ±500k spawn area) or in to ~1 block/pixel. A **Layers** panel toggles **Satellite** terrain, an **Obsidian** overlay, **New chunks**, the bot's own **Live render**, a world-aligned **Grid**, and **Highways** (Xaero-style vector lines for the 8 nether roads — axes + diagonals from origin). The map **follows the bot** (unlocks on drag; ⌖ Recenter re-locks), keeps the live entity overlay + click-to-set-an-Elytra-destination, and switches dimension with the bot (Overworld / Nether / End).
  - **The ~24 TB snapshot is never stored on your VPS.** Tiles are fetched on demand the first time they scroll into view and kept in a **hard-capped LRU disk cache** (default 64 MB via `ABM_TILECACHE_MB`; `0` = pure pass-through) — so a panned-over area is instant, the cache can't grow unbounded, and void tiles are negative-cached. The tile proxy (`/api/map/tile/…`) is SSRF-guarded and served by whichever box your browser is on; `?tilesrc=direct` bypasses the VPS and pulls tiles straight to the browser.

## v3.18.0

- **Kit Maker — a live kit builder + reusable kit library.** Build shulker-kit templates right in the Control Surface: a visual slot grid, an item picker from the real item catalog, independent **per-slot enchant matching** (e.g. silk-touch vs fortune pickaxe), and a green **"kits buildable" estimate** from your current stock. Templates save to a **kit library** and get assigned to the bot's Kit Maker module — no more building a physical example kit by hand.
- **Proxies: random-unique assignment** — bulk-assign every bot a **distinct** random proxy (no collisions) in one click.
- *v3.18.1–3.18.2* — fixes to the villager trade-builder modal (builder singletons exposed on `window`; the modal no longer sticks on a librarian).

## v3.15.0 – v3.15.1

- **Villager trade groups — shared supply, self-refill & park.** Group several trades so they **share one input-supply profile** (give-chests, restock thresholds, carry caps, overflow) while each keeps its own output chest. An emerald-**earner** member (sells items for emeralds) funds the group: when a group runs low the spender detours to the earner, and when every trade is exhausted the bot **parks in place** instead of wandering, then auto-resumes once the chests are refilled. The Control Surface gains a **Groups manager** (repurposing the old left panel) and a group selector on the trade form. **v3.15.1** adds bulk-adding existing trades to a group via a member checklist. Also fixes the trade builder so buildable outputs like **bookshelves / glass / clocks** (not just enchanted books) are selectable.

## v3.14.0 – v3.14.2

- **Stand up AquariusProxy bots cleanly — viewer & control plane on by default.** The deploy/migrate path now **places and pins the bot's jar from `api.github.com`**, so a fresh AquariusProxy bot never dies with "jar not found" (the `github.2b2t.vc` mirror only serves rfresh2 repos). New bots come up with the **live viewer + control plane enabled by default** (`--no-viewer` opts out), plus a **one-click viewer toggle** on each bot card.
- **v3.14.1** — the viewer-enable button is now reliable and reports success/failure honestly instead of silently no-op'ing.
- **v3.14.2** — **fix garbled POV at far-out bases:** the first-person POV renderer uses a **floating origin**, so the WebGL view no longer falls apart at the large coordinates typical of a real base.

## v3.13.0

- **Fix: the ⛶ Fullscreen map errored for every bot.** The fullscreen button opened `control-v4-spatial-map.html`, which was only ever a design mockup — it was never shipped into the control assets (so it 404'd) and the button used a relative URL with no bot id. There's now a **real, live fullscreen map**: it reads `?inst=<bot>`, renders that bot's actual bot-centred map tile with a live entity overlay + vitals from the 20 Hz feed, supports zoom, and **click-to-set-an-Elytra-destination** (▶ Send to Elytra) — all per-bot through the same relay. The ⛶ buttons now open it for the correct bot, and it shows a clear "viewer offline" hint if the bot isn't in-game.

## v3.12.0

- **New: `abm viewer <name> on` — one-command setup to make a bot viewable/controllable.** Enabling a bot's Live Map + control surface used to mean hand-editing its `config.json` and picking a port that didn't clash with other bots on the box. Now `abm viewer <bot> on` does it: it **auto-assigns the next free viewer port** (so co-located bots never collide), enables `server.viewer.enabled` + `control`, binds loopback, and restarts the bot. `abm viewer <bot> off` disables it; `--no-control` makes it view-only; `--no-restart` writes config without restarting. (The bot is stopped before its config is edited so it can't overwrite the change on shutdown.)

## v3.11.2

- **Fix: a bot without its own viewer showed *another* bot's live map / control feeds.** The viewer port resolver defaulted every bot to `2998`, so any bot whose viewer wasn't enabled (or that shared the default port) got routed to whichever bot actually owns `2998` — its Live Map, vitals, and control surface silently showed the *wrong* bot. Now a bot whose viewer is disabled resolves to **no port** and correctly reads **"Viewer offline"** instead. To actually view/control a second bot on the same box, enable its viewer on a **unique** `server.viewer.port` (two bots can't share one) — the "Viewer offline" panel spells out the steps.

## v3.11.1

- **Fix: the 📍 "use look target" button did nothing.** ABM's control relay forwards a fixed allow-list of bot endpoints, and the new `/control/lookingat` wasn't on it — so the request 404'd at the relay before ever reaching the bot. Added it; the button now works (bot must be in-game).

## v3.11.0

- **Edit entries, not just add/delete.** Every trade / saved trip / pearl now has an **✎ edit** button that opens the same form pre-filled with its current values; saving overwrites it in place (the villager builder reverse-maps a stored trade — profession, items, output, book enchant — back into the validated picker). *(Needs AquariusProxy 5.9.1+ for editing **pearl** locations in place.)*
- **📍 "use the block the bot is looking at" for every coordinate.** Next to each x/y/z field (chest positions, pearl interact-block, trip destination) there's a 📍 button — aim the bot at the block and click it to fill the coordinates from the bot's crosshair instead of typing them. Backed by the bot's new `GET /control/lookingat` (a 96-block raycast). If the bot isn't in-game or nothing's in its crosshair, it tells you.

## v3.10.0

- **The control surface's "add an entry" buttons actually work now.** Three lists in Mission Control were drawn but never wired — clicking **＋ New trade** (Villager Trading), **＋ New trip** (Elytra Autopilot), or **＋ Add pearl** (Pearl Stasis) did nothing. They now open a real form and write straight to the bot's live config:
  - **Villager trades** — a guided builder (profession → give → receive, validated against the real Java-Edition trade catalog so you can't configure an offer the bot would wait on forever) plus the supply/output **chest coordinates**, restock thresholds, and per-trade limits. Librarian book trades map the chosen enchantment to the correct registry id automatically. The running trader is told its list changed so a new trade takes effect mid-run.
  - **Saved Elytra trips** — name + destination (overworld or nether); the nether leg is projected automatically for a direct open-nether flight.
  - **Pearl-stasis locations** — name + the interact-block coordinates.
  - Each list now shows the bot's **real, live entries** (not the old mock preview) with a per-row **🗑 delete**. Everything is gated by the existing per-module **config** permission and works in all three themes.
- **Requires AquariusProxy 5.9.0+** (the bot exposes new add/remove operations on its `/control/config` API). Older bots still show the lists read-only.

## v3.9.0

- **Elytra pitstop & goal-stop controls** surfaced in the Elytra Autopilot card (logout / set-spawn at an intermediate geofence or at the destination).

## v3.8.0

- **ZenithProxy bots get the full live dashboard, via a plugin.** AquariusProxy bots already get the live map, POV viewer, inventory/vitals, module toggles, command runner, and live config editing built in. Now ZenithProxy bots can get the *same* surface by dropping in the new **[`zenith-abm-bridge`](https://github.com/aquariusnetwork9/zenith-abm-bridge)** plugin — no fork switch required. Install the jar, run `abmBridge on` (and `abmBridge control on` to allow command/config writes), and the bot's Live Map / control surface light up in ABM exactly like an AquariusProxy bot. The bridge is **loopback-bound, disabled by default, and write-gated**; ABM relays it over its own authenticated tunnel.
- **Auto-detect the bridge port.** ABM now resolves a bot's viewer port from the bridge's `plugins/config/abm-bridge.json` too (AquariusProxy uses `server.viewer.port`); both default to `2998`, so a freshly-installed bridge is found with zero config. The viewer's "offline" hint now tells you how to enable it for *either* fork.

## v3.7.1

- **Fix: Tailscale Funnel guidance (no more "command timed-out").** Tailscale Funnel needs a **one-time tailnet enablement** beyond signing in — ABM wasn't surfacing that step and instead showed a confusing *command timed-out*. The Funnel attempt now runs detached (so a slow first HTTPS-cert provisioning never blocks or leaves stuck processes), and when the tailnet hasn't enabled Funnel the Share panel shows a direct **"Enable Funnel"** link. Click it once (in your Tailscale admin) and the address goes live automatically. *(The Cloudflare Quick Tunnel remains the zero-setup option if you just want a public link now.)*
- **Fix: invite links warn when they're private.** Like share links, the one-time invite link now warns if it points at a `localhost`/private address — turn on **Public sharing** first so the invitee can actually open it.

## v3.7.0

- **One-click "Migrate to AquariusProxy".** Any bot detected as **ZenithProxy** now shows an **⇪ Aquarius** button on its card (owner/admin). It converts the bot to AquariusProxy **in place, keeping its `config.json` and Minecraft account** (`mc_auth_cache.json`): it stops the bot, **backs up** `config.json` / `mc_auth_cache.json` / `launch_config.json` / `launch` / the jar to a `premigrate-…` folder, repoints the launcher to `aquariusnetwork9/AquariusProxy` (keeping the valid version), **swaps the `launch` binary** for the Aquarius launcher (the step that actually makes it stick), and restarts. A dialog shows the steps + a live log and warns that external plugin jars won't load on AquariusProxy (many have baked-in equivalents). A **Roll back** button restores the backup if anything looks off. Works on remote-box bots too.

## v3.6.0

- **Fine-grained per-user permissions — owners decide exactly what each user can do.** On top of the role tiers, open **👤 Users → Permissions** on any operate/config user to control, per user:
  - **Which modules** they can **use** (see + toggle on/off) and **configure** (the ⚙ live-config panel) — a per-module matrix grouped by category, or "all modules".
  - Whether they get the **free-form console** (typing arbitrary bot commands) at all.
  - Whether they can **start / stop / restart** bots.
  - It's **enforced on the server**, not just hidden: a user without the console grant can only send exact module on/off toggles for modules they're allowed to use (anything richer is refused); config writes are checked per module; lifecycle and out-of-scope actions are blocked. The control surface also hides what a user can't touch. Permissions only *restrict* within a user's role; clearing them returns to the role default. Changes apply live (no re-login). Admins and the owner are unaffected.
- **Fix (important): bot Start / Stop / Restart was broken.** A variable introduced in v3.4.0 shadowed the internal `restart` action, so the per-bot and "all" start/stop/restart buttons threw a 500 (your bots were unaffected — only the buttons failed). Fixed.

## v3.5.0

- **Named user accounts with roles (multi-user RBAC).** Beyond the single owner login and anonymous share links, you can now give people their **own username + password** with a role and a set of bots — open **👤 Users** (owner/admin only). Roles: **View** (read-only) · **Operate** (+ start/stop/restart, console commands, module toggles) · **Config** (+ edit settings / live config) · **Admin** (full control — a second owner who can also manage users). Each non-admin user is **scoped to the bots you pick** (or fleet-wide), enforced on every request exactly like share links — out-of-scope bots return 404, owner-only actions return 403.
  - **Two ways to add people:** create a user directly (set their password), or generate a **one-time invite link** with a preset role + bots — they open it, choose their own password, and they're in (no password handoff). Invites can carry a preset username and an expiry.
  - **Live control:** change a user's role, **disable** (instant lockout), **reset their password** (signs out their other sessions), or **delete** them — all take effect immediately, even mid-session. Passwords are stored as salted **PBKDF2** hashes, never plaintext; the owner account stays separate and always full-access.
  - `manager.py`-only — the proxy bots are untouched. See **[Security → Named user accounts](Security#named-user-accounts)**.

## v3.4.2

- **Fix: choosing/enabling a tunnel provider could time out** (Tailscale especially). Two causes, both fixed: (1) the install (a tens-of-MB download) and the Tailscale start (`tailscaled` + `tailscale up` + funnel) ran **synchronously in the web request**, so the browser gave up before they finished — both now run in the **background** and the panel shows live "setting up… / waiting for sign-in…" progress; (2) with a remote box selected in the switcher, the public-sharing call was being **proxied to that node** (with a short timeout) instead of staying on the dashboard you're actually exposing — public-sharing requests are now always controller-local.

## v3.4.1

- **Public sharing: pick from a dropdown, and ABM installs the provider for you.** The provider list is now a **dropdown** that reveals a single card for whatever you choose (instead of five stacked option boxes). And when you pick a provider that needs a helper installed, **ABM downloads and sets it up automatically — no root, no manual steps**:
  - **Cloudflare** (quick & domain) → fetches `cloudflared`; **ngrok** → fetches the ngrok binary; **Tailscale** → downloads the static binaries and runs it in **userspace** (so it needs no root and no system service), then shows you a one-time **sign-in link** and brings the funnel up automatically once you've signed in.
  - There's a manual **Set up** button as a fallback/retry, and **Custom URL** stays install-free (you supply the address).

## v3.4.0

- **Public sharing is now a menu of providers — pick whatever fits.** The Share panel's **Public sharing** card lets you choose *how* your dashboard gets a public HTTPS address, so a guest link works for anyone:
  - **Cloudflare Quick Tunnel** — no account, no domain, one click (the v3.3 default). URL re-rolls on reboot.
  - **Tailscale Funnel** — free, sign in once on the VPS; a **stable** `https://<machine>.<tailnet>.ts.net` with a valid cert that **survives reboots**. The best set-and-forget option if you don't own a domain.
  - **ngrok** — free account + authtoken; reserve one free static `*.ngrok-free.app` domain and the address stays put across restarts.
  - **Cloudflare Tunnel (your domain)** — paste a Zero-Trust tunnel token + your public hostname for a **stable custom domain**.
  - **My own domain / reverse proxy** — already serving the dashboard behind Caddy/nginx? Just tell ABM the URL; it runs nothing and builds links from it.
  - Secrets (tokens/authtokens) are obfuscated at rest, never returned to the browser, and only re-sent when you type a new one. Still refuses to expose a no-login dashboard. Switching providers cleanly tears the old one down; managed tunnels are still **adopted across manager restarts** so the URL only changes on the provider's own terms (e.g. a quick-tunnel reboot). See **[Security → Public sharing](Security#public-sharing)**.

## v3.3.1

- **Public sharing: the tunnel URL now stays stable.** The Cloudflare quick tunnel runs detached and ABM **adopts** the running tunnel across manager updates/restarts instead of respawning it — so the public address (and therefore your share links) only changes on an actual VPS reboot or crash, not every time the manager restarts. Teardown is also more reliable. *(No domain needed — this is the no-account, no-domain option. For a URL that survives even reboots without a domain, use the new Tailscale-Funnel provider in v3.4.0.)*

## v3.3.0

- **One-click public sharing for guest links.** Guest links only work for people who can reach the dashboard — which, on the default SSH-tunnel setup, is just you. The Share panel now has a **Public sharing** toggle: flip it on and ABM spins up a **Cloudflare quick tunnel** (downloads `cloudflared`, runs it, no account/domain/cert) to give the dashboard a public HTTPS address. Every link you create then uses that address, so someone who's never touched your VPS can click it and land straight in, scoped to their bots. Requires a dashboard password (it refuses to expose an open/no-login dashboard). The quick-tunnel URL is **ephemeral** (changes if the tunnel restarts), so generate links fresh; a stable named-tunnel mode is coming.

## v3.2.3

- **Fix:** the sidebar (full layout) now scrolls instead of clipping its bottom nav items on short windows. Completes the modal/scroll audit started in v3.2.2 — modals, drawer, logs, lists, control tab and sidebar all scroll their overflow now.

## v3.2.2

- **Fix:** modals now scroll instead of clipping. A tall modal (e.g. the Share panel with many bots + an audit log) was capped at the window height and its cards got squished — buttons and content cut off with no way to scroll to them. The modal's cards no longer shrink, so the modal scrolls and everything is reachable. Applies to all modals (Settings/Files/Proxies too).

## v3.2.1

- **Fix:** the **👥 Share** button was only in the classic header — it's now also in the sidebar nav and quick-action menu, so it shows in the full (sidebar) layout too. Still owner-only.

## v3.2.0

- **Shareable-link guest access (tiered).** Hand someone a single URL that lets them operate **only the bots you choose**, at a capability tier — **View** (read-only) / **Operate** (+ start/stop/restart + console commands) / **Config** (+ edit settings). No guest accounts, no password handout. Open the **👥 Share** panel (owner header) to create a link (pick bots — including bots on remote boxes — a capability, and an expiry), copy it **once** (only its hash is stored), and share it. Manage or **revoke** links anytime; **Revoke all** kills every active link instantly.
  - **Security:** the grant is re-checked on **every request**, so expiry/revoke/scope-edits take effect immediately — even for a guest who's already in. Out-of-scope bots return 404 (indistinguishable from missing); guests can never list/switch boxes, see node credentials, or touch fleet/owner settings (delete, rename, deploy, proxies, system are owner-only). Redemption is rate-limited; the link travels over whatever transport the manager is exposed on, so use an HTTPS access mode before sharing externally. Recent guest activity is shown in the Share panel.
  - The control surface honors the same tiers (a View guest sees a read-only ⚙ Live configuration and no command runner). `manager.py`-only — the proxy bots are untouched.

## v3.1.0

- **Live configuration editing in the Control Surface.** Each module now has a **⚙ Live configuration** panel that reads the bot's *real* config and writes single fields back to the running bot instantly (toggles, numbers, text), persisted to its config — no restart. Powered by new bot-side endpoints `GET /control/config` (the live tree with **all secrets redacted** — auth/proxy/discord/db passwords + tokens are never exposed) and `POST /control/config` `{path,value}` (sets one field by dot-path; secret paths are refused). The friendly mockup subcards stay as a read-only overview above it. Requires a bot on **AquariusProxy 5.7.0+** with `server.viewer.control=true`.

## v3.0.0

- **Live Control Surface (Mission Control).** Each bot gets a front-facing cockpit at **`/control?inst=<name>`** (open it from the viewer drawer's **Control → ⛶ Open full control surface**) — every module, the world map, vitals, and a command palette on one page. It's served by the manager and relayed over the same authenticated, loopback-only tunnel as the live viewer, so nothing the bot serves is exposed.
  - **Live:** module status dots + **enable toggles**, per-module action buttons, **vitals** (health / food / position / dimension / speed from the ~20 Hz SSE feed), a **command runner**, and an interactive **Live Map** — a real bot-centred map tile with an entity overlay where you **click to set an Elytra destination** (`fly trip <dim> <x> <z>`).
  - **Three appearances**, switchable from the top bar and remembered: **Mission Control** (`v1`, default), **Aurora Glass** (`v2`), **Console Pro** (`v3`) — all share the same live data and the same Live Map.
  - Per-module **settings subcards are read-only previews** for now (honest in-UI banner); live config editing arrives in **v3.1** with the `/control/config` API. Pearl-pins-on-the-map and the trade-list editor follow after.
  - New full guide with screenshots and a **48-module reference (warnings & caveats per module)**: **[[Control Surface]]**.
  - Requires the bot's `server.viewer.enabled` **and** `server.viewer.control` to be `true` (with `control:false` it's a read-only viewer).

## v2.0 – v2.2 — live viewer & first-person POV

- **Per-bot live viewer** — a 2D world map that follows the bot (map / pan / overlays) plus an offline first-person **POV** rendered with raw WebGL (ambient occlusion + fog + selectable 32/48/64 render range; no textures by design). Streamed at ~20 Hz over SSE with per-bot viewer-port auto-detection.
- **Control tab (cockpit precursor)** in the per-bot drawer — vitals, inventory/armor with real MC item icons, module toggles, and an ElytraPilot flight panel. v3.0.0 promotes this to the full standalone Control Surface.

## v1.7.0

- **Automation: pick the target bot from a dropdown.** The "Target bot" field on the Automation page is now a dropdown of every bot on the selected box — **running or not** — plus an **All bots** option, instead of a free-text name. It tracks the **Box** selector: choosing a connected box lists that box's bots, and **All boxes** collapses to just *All bots*. No more typos in bot names.
- **10 selectable fonts.** A new **Font** picker in **Settings → Appearance** swaps the whole UI's display + monospace pairing: **Aquarius** (default · Sora / Space Mono), **System** (no web fetch), **Inter**, **Roboto**, **Rounded** (Nunito / Fira Code), **Grotesk** (Space Grotesk / IBM Plex Mono), **Terminal** (all-mono), **Geometric** (Poppins / Source Code Pro), **Classic** (Work Sans / Ubuntu Mono), and **Editorial** (Libre Franklin / Spline Sans Mono). The choice previews live, persists in `settings.theme.font`, lazy-loads its Google Font, and is also settable via `abm settings --font <name>`.

## v1.6.0

- **Automation — scheduled actions + an on-crash watchdog.** A new **Automation** page (stored in `settings.schedules`) runs jobs on the controller every ~30 s:
  - **Time schedules** — cron (`0 4 * * *`), `every:30m` / `every:2h`, or `daily:HH:MM`.
  - **On-crash watchdog** — auto-restart a crashed bot up to *N* times with a cooldown, then back off.
  - **Actions** — restart / start / stop / send a console command (e.g. `fly resupplyspares`), against one bot or all.
  - **Cross-box** — target this box, a specific connected box, or **all boxes** (runs over the controller's node tunnels).
  - **Discord notifications** — an optional webhook pinged when a job runs/fails or the watchdog restarts a bot.
  - Add / enable / disable / delete jobs and **Run now** from the UI; jobs ride along with config backup/restore.

## v1.5.1

- **Fixed: a connected box could show "offline" in the Fleet view while it was actually reachable.** After a manager restart (e.g. `abm selfupdate`), the previous SSH tunnel was orphaned but kept holding the loopback port, so the new managed tunnel couldn't bind — the supervisor then reported the box as down and couldn't self-heal if the orphan later died. The tunnel supervisor now reaps any stale/orphaned tunnel on the port before spawning, so boxes reconnect cleanly after every restart (and zombie `ssh` children are reaped).
- **The command-center search bar now works** — press **⌘K** (Ctrl-K) anywhere to open a command palette that searches bots on this box *and* on every connected box, then jumps to a bot's telemetry/console or any page.

## v1.5.0

- **Selectable sidebar navigation** — choose a layout in **Settings → Appearance**: the classic header (*off*), a compact **icon rail**, a **full** labeled sidebar with pinned live CPU / memory / disk vitals, or a **command center** with a search palette, a live crash alert and a live bot roster — each **left- or right-oriented**. Defaults to the full sidebar on the left; switch back to the classic header anytime (nothing is removed).
- **Fleet page** — a full-page multi-box overview: per-box health gauges and bot counts (offline boxes included), fleet totals, and a table of the bots on this box. Promotes the Boxes status view to a first-class page.
- **Activity & alerts page** — a live snapshot across the box: crashes, resource-threshold breaches, and proxy-console issues, with at-a-glance counts. (A persistent historical event log is coming next.)
- **Telemetry page** — per-bot detail: live status / CPU / memory / process tiles, a live CPU chart, and an embedded console tail, with a bot switcher. Open it by clicking a bot in the Fleet table or the command-center roster.
- **Automation page** *(preview)* — the planned layout for scheduled actions and auto-recovery is visible as a preview; the scheduler backend lands in a later release.
- **Console log fix** — each instance's live console is now its own scroll area, so a long log no longer clips the top/bottom or pushes the command bar off-screen, and the command bar stays pinned. Scrolling up **pauses** auto-follow (so you can read back) and a **"jump to latest"** pill returns you to the live tail.

## v1.4.0

- **Multi-VPS controller** — one manager can drive your other boxes. Each other box runs the same manager in lightweight **node mode** (`ABM_ACCESS=node`, bound to `127.0.0.1`), reached over a self-healing **controller-managed SSH tunnel** — nodes are never exposed publicly. See **[[Multi-VPS Controller]]**.
  - **🖥 Boxes** panel: connect a box by pasting `user@host`, list/remove boxes, and a live **Fleet view** (reachable, bots running, host load/mem) with fleet-wide **Start / Restart / Stop all** and **Update all nodes**.
  - **In-page box switcher** — a sticky top bar reverse-proxies any connected box's full native dashboard into the same browser tab (console, config, files, everything); no extra tunnel or tab.
  - **DigitalOcean** — save a token, then **connect existing droplets** or **provision a new 1GB node-mode droplet** (auto-uploads the controller's SSH key + cloud-init install), and **Destroy** DO-backed boxes.
  - **All-boxes launcher** under 🔗 Connect — one script that tunnels into every box on distinct local ports (direct-access fallback).
  - CLI: `abm node list|add|remove|test`.
- **"Update available" indicator** — the 🔄 self-update button now shows a badge when the box is behind its upstream (a quiet `git fetch`, no pull).
- **Config backup & restore** — download a portable bundle of a box's configs (instances + node registry) and restore it later (a timestamped pre-restore snapshot is saved first). Settings → System.
- **Theming** — six new presets (`obsidian`, `forest`, `rose`, `ocean`, `gold`, `sand`), a **custom background image** with a dim slider, a **density** control (comfortable / compact / spacious), and one-click accent **colour swatches**.

## v1.3.0

- **Proxy health & auto-fix** — scans each running bot's console for proxy errors (dead / Webshare-removed IPs) and shows which bots are broken (with the matching console line as evidence). One click re-imports fresh IPs from Webshare and reassigns them to the broken bots, then restarts. Fix scope: **errored only**, selected, or all; assignment: **random**, round-robin, or same. Detection patterns are tunable in the config (`settings.proxy_health.patterns`). New `Errored` quick-select in the bulk panel; new CLI `abm proxyhealth`, plus `--mode random` and `--targets errored` on `abm proxybulk` / `abm webshare`.
- **Self-update / auto-update** — update the manager in place with **`abm selfupdate`** (`git pull` + restart, no reinstall) or the **🔄 Update manager** button in Settings → System. Enable **`abm autoupdate on`** (or the "Auto-update daily" toggle) to install a systemd timer that keeps it current automatically.
- **Safe restarts** — the systemd units now set `KillMode=process`, so restarting the manager (including `abm selfupdate`) only stops the manager process and never tears down the running bot `tmux` sessions, even when bots share the service's cgroup.

## v1.2.0

- **Webshare proxy import** — one-click import of a whole [Webshare](https://www.webshare.io/) proxy subscription, supporting both auth models (per-proxy user/pass and IP-authorized). See **[[Proxies]]**.
- **Per-bot proxy credentials** — the proxy editor now carries host / port / username / password per bot, not just host:port.
- **Reconnect-friendly UX** — bots and the dashboard survive your browser closing or your PC rebooting; a **Connect** panel hands you a one-click reconnect shortcut.
- **Experimental [[Fleet (DigitalOcean)]] controller** (`fleet.py` / `abmfleet`) — a multi-droplet layer for the one-bot-per-server model: provision droplets via the DigitalOcean API and manage their agents from one controller. Experimental, opt-in, separate from the single-host base manager.
- Full wiki documentation + UI screenshots.

## v1.1.0

- **Browser-first onboarding** — create your login in the browser on first run via an in-app setup wizard; the installer is smarter about access modes (SSH tunnel vs. exposed HTTPS) and prints the exact next step.

## v1.0.0 — first release

- Rebranded from **ZenithProxy Manager** to **Aquarius Bot Manager** (CLI `zp` → `abm`, env `ZP_*` → `ABM_*` with legacy fallback, tmux prefix `zp_` → `abm_`, systemd units, `/opt/aquarius-bot-manager`). Manages **AquariusProxy and ZenithProxy** (and custom forks).
- **VPS control plane** (built in five phases):
  - **Monitoring** — host gauge strip (CPU / memory / disk) + per-bot CPU% and RAM, with alert thresholds.
  - **Enforced resource limits** — per-bot memory/CPU caps via systemd user scopes (cgroups).
  - **Jailed file manager** — browse/edit configs within an allowlist of roots.
  - **One-click deployer** — stand up a new AquariusProxy / ZenithProxy / custom-fork bot from the official launcher, which self-bootstraps Java and the jar.
  - **Fresh-VPS installer** + `cloud-init.yaml` for first-boot provisioning.
- CLI (`abm`) + pure-stdlib web UI: lifecycle (start/stop/restart/logs, one or all), live console with editable command presets, structured config editor with raw-JSON fallback, bulk / round-robin proxy assignment, and a login/session auth layer.
- Pure Python standard library + `tmux` — no pip, no Docker, no database.
