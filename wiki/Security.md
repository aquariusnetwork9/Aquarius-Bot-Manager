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
- Five wrong passwords in 5 minutes locks that address out for a while.

![Login](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/login.png)

## Users

**👤 Users** gives people their own login. Each user gets a role:

| Role | Can |
|---|---|
| **View** | Watch logs, the viewer and settings |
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

## Secrets on disk

Proxy passwords, the Webshare key and tunnel tokens are saved on the machine. They're hidden from casual view, not encrypted, so anyone who can read the manager's files can get them. If the machine is ever compromised, change your Webshare key and tunnel tokens.

## Checklist

- Set a password.
- Keep it private (SSH tunnel) unless you need it public, and use HTTPS when you do.
- Give people the lowest role that does the job.
- Use expiring share links and revoke ones you don't need.
- Leave **System actions** (reboot and OS updates from the dashboard) off unless you use them.
- Keep backups somewhere safe: they contain secrets.
