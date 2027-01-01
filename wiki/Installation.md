# Installation

You need one machine that will run all your bots: a **Windows** PC or server, or a **Linux** VPS (Ubuntu or Debian).

## Windows

1. On GitHub, click **Code → Download ZIP** and unzip it where you want the manager to live, for example `C:\Aquarius\Aquarius-Bot-Manager`.
2. Double-click **Start Aquarius Bot Manager.bat** and click **Yes** when Windows asks.
3. Wait a minute while it downloads what it needs. Your browser then opens the setup page.
4. Create your login. The setup page installs Java for the bots and offers **Start at boot**, so the manager comes back by itself after a restart.

To open the manager again later, double-click the same file.

The first start also prepares an empty [database](Database) in the background. It stays switched off until you want it.

## Linux

Connect to your VPS and run:

```bash
curl -fsSL https://raw.githubusercontent.com/aquariusnetwork9/Aquarius-Bot-Manager/main/install.sh | sudo bash
```

It installs everything, starts the dashboard and asks how you want to reach it:

- **SSH tunnel** (recommended): the dashboard stays private. The installer prints the exact line to connect.
- **Public HTTPS**: reach it from anywhere with a bookmark. Give it a domain name for a proper certificate.

The manager starts by itself every time the VPS boots. Its first start also prepares an empty [database](Database), switched off until you want it.

## First login

The first time you open the dashboard, it asks you to create a login. Do that before anything else.

![First-run setup](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/setup.png)

There's a **Skip** button that runs the dashboard with no login. Only use it if nobody else can reach the machine.

The dashboard then shows the [first steps](Usage#first-steps): add a bot, sign in, connect.

## Updating

- **Linux:** Settings → System → **Update manager now** in the dashboard. An "update available" badge shows when there's a new version. Running the installer again works too.
- **Windows:** download the new ZIP and unzip it over the old folder. Your bots, login and settings are kept. Then double-click the start file again: it restarts the manager on the new version, and your bots stay online. If you got the manager with Git, **Update manager now** works too.
