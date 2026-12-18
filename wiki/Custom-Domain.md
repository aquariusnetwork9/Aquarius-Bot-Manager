# Custom Domain

Give your dashboard one easy address, like `bots.example.com`, for you and your users. This uses a free Cloudflare Tunnel: no ports to open, and your server's IP stays hidden.

## You need

- A domain whose DNS is on Cloudflare.
- A dashboard password (it won't go public without one).

## 1. Create the tunnel in Cloudflare

1. In **Cloudflare Zero Trust**, go to **Networks → Tunnels → Create a tunnel**, choose **Cloudflared** and name it.
2. Copy the **tunnel token** (the long text after `--token`). You don't run the command yourself.
3. Add a **Public Hostname**: your address (e.g. `bots.example.com`), service **HTTP**, URL **`127.0.0.1:8765`**.
4. Save. Cloudflare creates the DNS record for you.

## 2. Turn it on in the dashboard

1. Open **👥 Share → Public sharing** and choose **Cloudflare Tunnel (your domain)**.
2. Paste the token and your address, then click **Enable public sharing**.

ABM downloads and runs Cloudflare's tunnel for you. Open `https://bots.example.com` and you're in. The address survives restarts and updates.

## 3. Add your other servers (optional)

Connect them as nodes with the [[Multi-VPS Controller]]. Everyone reaches every server through the same address.

## 4. Invite people

Create logins in **👤 Users**, or send invite or share links. They now point at your address. See [[Security]].

**Extra lock (optional):** add a Cloudflare Access application on your address to require an email code or Google/GitHub sign-in before anyone even sees the login page.

## Troubleshooting

| Problem | Fix |
|---|---|
| "Set a dashboard password first" | Set a login, then try again. |
| Cloudflare error 1033, "tunnel not found" | The token is wrong or the tunnel isn't running. Check the token, and that the tunnel shows **Healthy** in Zero Trust. |
| 502 "bad gateway" | The Public Hostname must point at `127.0.0.1:8765`. |
| The address changed after a restart | You picked **Quick Tunnel**. Use **Cloudflare Tunnel (your domain)**. |
