# Multi-VPS Controller

Run bots on several servers from one dashboard. One manager is the **controller**; your other servers are **nodes** it connects to over SSH.

![Boxes](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/boxes.png)

## Set up a node

On each extra server, install the manager in node mode:

```bash
curl -fsSL https://raw.githubusercontent.com/aquariusnetwork9/Aquarius-Bot-Manager/main/install.sh | ABM_ACCESS=node bash
```

A node stays private; only the controller can reach it.

## Connect it

On the controller, click **🖥 Boxes → Connect a box** and enter the node's SSH login, like `ubuntu@1.2.3.4`.

**DigitalOcean:** save your DigitalOcean API token in the same form, then connect a droplet you already have or create a new one. ABM sets it up as a node for you. Droplets it manages get a **Destroy** button.

![DigitalOcean](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/digitalocean.png)

## Using it

- **Box switcher:** pick a server from the menu at the top. Its full dashboard opens in the same tab.
- **Boxes panel:** every server at a glance, with bots running and load. **Start all**, **Restart all**, **Stop all** and **Update all nodes** work across every server.
- **↻ Reconnect** brings an offline server back.
- **🔗 Connect** has a backup shortcut that opens every server's dashboard directly, in case the controller is down.

Removing a server from the list doesn't stop its bots.

## Security

The controller can control every server, so keep its login on. It stores your DigitalOcean token and node logins. See [[Security]].
