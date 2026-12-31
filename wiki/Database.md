# Database

Your bots can record what they see on 2b2t into your own private database: public chat, who joins and leaves, deaths, play sessions, queue times and length, player count and server restarts. Only the owner and admins see the page, **🗄 Database** in the sidebar.

![Database](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/database.png)

It needs the next AquariusProxy release on the bots that record.

## Switch it on

1. Open **🗄 Database**. Pick a username and a password, or click **Make one**. Write the password down if you want to open the database with other programs.
2. Click **Switch on**. On an older install the button says **Create database**, and ABM first downloads PostgreSQL (about 50 MB).
3. Tick two or three bots under **Bots that record** and click **Apply**. Running bots don't restart.
4. See the results on the [2b2t Stats](2b2t-Stats) page.

New installs already have an empty database prepared. It's switched off and uses no memory until you switch it on. It takes about 150 MB on disk, and running about 50 MB of memory. To install without it on Linux, set `ABM_DATABASE=no` for the installer.

## Good to know

- The bots record while they're in game on 2b2t, not in the queue.
- Everything is saved once, however many bots record. One bot writes at a time, and another takes over when it leaves or crashes.
- The database only answers on the machine itself. Nobody else can reach it.
- The bots' login can add entries and read them. It can't change or delete what was recorded, except the list of who is online now.
- ABM keeps it running and starts it with the manager. **Switch off** stops it and keeps everything. The same bots go on when you switch it on again.
- **Change login** gives the new login to the bots at once.
- **Delete…** removes everything that was recorded, for good.

## Open it with other programs

Any PostgreSQL program works, for example DBeaver or `psql`, on the same machine. Use the address, username and database name the page shows.

## Back it up

The backup in **Settings → System** doesn't contain it. Click **Switch off**, copy the folder `database` next to `instances.json`, and switch it on again. On Linux with the manager running as root it's `/var/lib/aquarius-bot-manager/database`.

## Use a database you already have

If your bots already record to one, the page finds it. **Use this database** connects the page to it and changes nothing.

For another server, open **I already have a database** and enter its address and login. ABM checks them and can create the tables. The bots always use the database named `postgres`.

Choose how the bots take turns:

- **the database itself**: needs nothing else. All recording bots need the next AquariusProxy release.
- **a Redis server**: also works with older AquariusProxy versions and ZenithProxy.

All bots on one database must use the same choice, or everything is saved twice. ABM checks this when you connect.

## Machines it runs on

Windows, and Linux from Ubuntu 22.04 or Debian 12. On older Linux you can still connect to a database that runs elsewhere. Each of your [servers](Multi-VPS-Controller) has its own Database page.
