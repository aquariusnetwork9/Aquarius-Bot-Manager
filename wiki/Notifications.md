# Notifications

Get alerts on your phone through [ntfy](https://ntfy.sh): free, and no account needed.

## Set it up

1. Install the **ntfy** app on your phone.
2. In the dashboard, open **⚙ Settings → Notifications**. A private topic name is made for you.
3. In the ntfy app, subscribe to that topic, or scan the QR code.
4. Turn **Enabled** on, click **Save**, then **Send test**.

You now get the manager's own alerts: crashed bots that were restarted, scheduled restarts, bots going offline or coming back, and [jobs](Usage#jobs) that finished or stopped early.

## Alerts from the bots

AquariusProxy bots notice things the manager can't see:

- **World:** players coming into view, leaving or logging out nearby.
- **Connection:** connected, disconnected (with the likely cause), failed logins.
- **Combat and safety:** attacked, died, low health logout, totem popped, out of totems or food.
- **Queue:** in the game, priority queue gained or lost, near the front of the queue.
- **Proxy security:** a blocked player tried to join your bot.
- **Proxy access:** someone joined or left your bot, or watches it.
- **Account:** Microsoft wants you to approve the login. The code itself is only in the bot's console.
- **Maintenance:** an update is ready, or a plugin failed to load.

Some of them need the bot's own feature switched on: Auto Totem for the totem alerts, Auto Eat for food, Queue Warning for the queue position.

The same disconnect or failed login is sent once every 10 minutes at most, so a bot that can't get in doesn't flood your phone.

## My Notifications

The **🔔 My Notifications** page lets each person (you, each user, each share link) tick exactly which bots and alerts *they* want. Everyone gets their own topic and scans its QR code once. If someone loses access to a bot, its alerts stop for them automatically. Admins can **🔕 Mute** anyone.

Nothing has to be set up on the bot, and it doesn't need a restart. A bot that is too old for these alerts says so on the page; update it and they start by themselves.

A bot can also send its alerts to a topic of its own, for people who don't use the manager: **⋯ → Config → Notifications**.

## Your own ntfy server

The free ntfy.sh limits how many alerts you can send. With lots of bots, run your own ntfy server ([how to install it](https://docs.ntfy.sh/install/)) and put its address in the **Server** field. Everything moves over at once.

## Telegram, Slack, Discord and others

- **Telegram, Pushover, Slack and more:** click **📦 Install Apprise** in the Notifications tab, then paste the address for your app.
- **Discord:** paste a webhook address under **Legacy: Discord webhook**.
