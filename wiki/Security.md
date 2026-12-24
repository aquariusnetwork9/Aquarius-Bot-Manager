# Security

Read this before anyone but you can reach the dashboard.

## Dashboard access is full control

Anyone with an owner or admin login can type commands into every bot, change their settings, deploy new software, and read and edit the bots' files, which contain passwords. Treat an admin login like the keys to the machine.

## Keep it private unless you need it public

The dashboard only answers on the machine itself by default. Ways to reach it:

- **SSH tunnel** (recommended): private and encrypted.
- **Public HTTPS**: reachable from anywhere. Always use a strong password.
- **Never** open it to the internet without HTTPS: your password would travel in plain text.

## Logins

- The first visit asks you to create the owner login.
- Logins last 7 days. Restarting the manager logs everyone out.
- Five wrong passwords in 5 minutes locks that address out for a while. Behind a Cloudflare tunnel this counts each visitor's own address, so one person guessing can't lock everyone out.
- Passwords are stored as slow, salted hashes, never as the password itself. Older hashes are made stronger the next time that person logs in.

![Login](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/login.png)

## Users

**👤 Users** gives people their own login. Each user gets a role:

| Role | Can |
|---|---|
| **View** | Watch logs, the viewer and settings (never passwords or tokens) |
| **Operate** | Also start, stop and restart, use the console and switch modules |
| **Config** | Also change settings, proxies and limits |
| **Admin** | Everything, like the owner |

You can limit a user to certain bots, and with **Permissions** pick exactly which modules they can use or change, and whether they get the console. Send an **invite link** and they set their own password. Changes apply immediately.

## Share links

**👥 Share** makes a link that opens chosen bots at a chosen role, with no account. Set an expiry. **Revoke** or **Revoke all** takes access away instantly. Only share links over HTTPS.

## Public sharing

For a link to work for someone else, the dashboard needs a public address. The **Public sharing** card in **👥 Share** sets one up for you:

| Option | You need | Address |
|---|---|---|
| **Cloudflare Quick Tunnel** | Nothing | Changes on restart |
| **Tailscale Funnel** | Free Tailscale account | Stays the same |
| **ngrok** | Free ngrok account | Stays the same |
| **Cloudflare Tunnel** | Your own domain on Cloudflare | Your domain. See [[Custom Domain]] |
| **My own domain** | Your own HTTPS setup | Your domain |

It won't turn on without a password.

## Passwords and tokens

- **Users and share links never see them.** A bot's Discord token, database passwords, proxy login and API tokens show blank for everyone but the owner and admins. Saving a bot's settings keeps them, and only the owner and admins can change them.
- **Encrypted on disk (Windows).** The manager's own passwords and tokens (proxy passwords, the Webshare key, the Discord board token, tunnel tokens, node logins) are encrypted with this machine's key. A copy of the file can't be read on any other machine. On Linux they're saved readable only by the manager's account.
- **The bots' own files are not encrypted.** Each bot keeps its Discord token, proxy login and Minecraft login in its own folder.
- **Moving to another machine:** download a backup in **Settings → System** and restore it on the new machine. The backup holds the passwords and tokens unencrypted, so keep it safe. Copying the manager's folder by hand doesn't carry them over: run `manager.py secrets decrypt` first, with the manager stopped.
- If the machine is ever compromised, change your Webshare key and tunnel tokens.

## Checklist

- Set a password.
- Keep it private (SSH tunnel) unless you need it public, and use HTTPS when you do.
- Give people the lowest role that does the job.
- Use expiring share links and revoke ones you don't need.
- Leave **System actions** (reboot and OS updates from the dashboard) off unless you use them.
- Keep backups somewhere safe: they contain secrets.
