# Architecture and Limitations

## How it's built

Each manager runs the bots **on its own machine**. The usual setup is many bots on one decent server, with a [proxy](Proxies) for each bot so they all have different IPs. That's cheaper than one server per bot.

If you do have several servers, install the manager on each and link them with the [[Multi-VPS Controller]] to run them all from one dashboard.

## Limitations

- **Linux or Windows only**, not macOS.
- **On Windows**, CPU limits aren't enforced (memory limits are), and the one-line installer, HTTPS mode and DigitalOcean server creation are Linux only.
- **Admins can do everything.** Other users and share links can be limited. See [[Security]].
- **A bot's own files aren't encrypted**, and on Linux the manager's saved passwords and tokens aren't either. See [[Security]].
- **It runs the bots; it isn't the bot.** How a bot plays (pathfinding, modules, anti-AFK) is up to AquariusProxy or ZenithProxy.
- **Alert levels are per machine.** Each server's dashboard shows its own.

## Sizing

All bots on a machine share it, so size it for all of them plus some room to spare.

- Give each bot a memory limit so one can't starve the others.
- Watch the gauges at the top. If they're often in the red, move some bots to another server or get a bigger one.
