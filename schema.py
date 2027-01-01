"""
The settings a bot's Config tab shows by name (AquariusProxy and ZenithProxy share this layout).

SCHEMA: category -> path of a group in the bot's config.json -> field -> spec. Every path is the real one in config.json
(modules live under client.extra): the page only draws a field that exists in the bot's own file, so a wrong or outdated
path here is hidden instead of saving a value the bot never reads. Everything that isn't listed shows under "All other
settings".

Group keys starting with "_": _label (title), _on (the field its header switch flips, default "enabled").
Field spec: type bool | int | float | string | enum | list, label, help, unit, options, min, max, secret.
"""


def _b(label, help=None):
    return dict({"type": "bool", "label": label}, **({"help": help} if help else {}))


def _n(label, unit=None, min=None, max=None, help=None, type="int"):
    s = {"type": type, "label": label}
    for k, v in (("unit", unit), ("min", min), ("max", max), ("help", help)):
        if v is not None:
            s[k] = v
    return s


def _s(label, help=None, secret=False):
    s = {"type": "string", "label": label}
    if help:
        s["help"] = help
    if secret:
        s["secret"] = True
    return s


def _e(label, options, help=None):
    return dict({"type": "enum", "label": label, "options": options}, **({"help": help} if help else {}))


_X = "client.extra."
_NTFY = "notifications.ntfy"


def _alert(label):
    return {"_label": label, "enabled": {"type": "bool", "label": "Send these"},
            "priority": _n("Priority", min=1, max=5, help="5 rings even when the phone is quiet"),
            "tags": _s("Emoji names", "ntfy shows them before the title")}


_ON = {"type": "bool", "label": "On"}

SCHEMA = {
    "Connection": {
        "client.server": {"_label": "Server it plays on", "address": _s("Address"), "port": _n("Port", min=1, max=65535)},
        "client.connectionProxy": {
            "_label": "Proxy (the bot's own IP)", "enabled": _ON,
            "type": _e("Type", ["SOCKS5", "SOCKS4", "HTTP"]), "host": _s("Host"), "port": _n("Port", min=1, max=65535),
            "user": _s("User"), "password": _s("Password", secret=True)},
        "client": {"_label": "Connecting", "_on": "",
                   "autoConnect": _b("Connect as soon as the bot starts"),
                   "extra.autoConnectOnLogin": _b("Connect when a player joins the bot"),
                   "maxPlaytimeReconnect": _b("Reconnect after a set time in game"),
                   "maxPlaytimeReconnectMins": _n("Time in game before that", "min", 1)},
        _X + "autoReconnect": {"_label": "Auto Reconnect", "enabled": _ON, "delaySeconds": _n("Wait before each try", "s", 0),
                               "maxAttempts": _n("Tries before it gives up", min=0)},
        "server.bind": {"_label": "Joining the bot from your game", "port": _n(
            "Port", min=1024, max=65535, help="The port you connect to from Minecraft. Needs a restart")},
        "server.extra.whitelist": {"_label": "Who may join the bot", "_on": "enable", "enable": _b("Only listed players"),
                                   "autoAddClient": _b("Always let the bot's own account in"),
                                   "kickmsg": _s("Message for everyone else")},
    },
    "Staying alive": {
        _X + "autoEat": {"_label": "Auto Eat", "enabled": _ON,
                         "healthThreshold": _n("Eat at this health or less", "of 20", 0, 20),
                         "hungerThreshold": _n("Eat at this hunger or less", "of 20", 0, 20),
                         "warning": _b("Warn when it has no food"), "allowUnsafeFood": _b("Allow food that can hurt"),
                         "mode": _e("Which food", ["ALL", "WHITELIST", "BLACKLIST"])},
        _X + "autoTotem": {"_label": "Auto Totem", "enabled": _ON, "inGame": _b("Also while you play on it"),
                           "healthThreshold": _n("Hold a totem at this health or less", "of 20", 0, 20),
                           "totemPopAlert": _b("Alert when a totem pops"), "noTotemsAlert": _b("Alert when it runs out")},
        _X + "autoRespawn": {"_label": "Auto Respawn", "enabled": _ON, "delayMillis": _n("Wait first", "ms", 0)},
        _X + "autoArmor": {"_label": "Auto Armor", "enabled": _ON},
        _X + "autoMend": {"_label": "Auto Mend", "enabled": _ON},
        _X + "utility.actions.autoDisconnect": {
            "_label": "Auto Disconnect", "enabled": _ON,
            "healthDisconnect": _b("Leave on low health"), "health": _n("Low health is", "of 20", 0, 20),
            "onTotemPop": _b("Leave when a totem pops and few are left"), "minTotemsRemaining": _n("Few means fewer than", min=0),
            "onUnknownPlayerInVisualRange": _b("Leave when a stranger comes near"),
            "thunder": _b("Leave during thunderstorms"), "whilePlayerConnected": _b("Also while you play on it"),
            "autoClientDisconnect": _b("Leave when you leave"), "cancelAutoReconnect": _b("Stay away afterwards",
                                                                                            "Auto Reconnect doesn't bring it back")},
    },
    "Anti-AFK": {
        _X + "antiafk": {"_label": "Anti-AFK", "enabled": _ON,
                         "actions.walk": _b("Walk"), "actions.walkDistance": _n("How far", "blocks", 1),
                         "actions.safeWalk": _b("Never walk off an edge"), "actions.rotate": _b("Look around"),
                         "actions.swingHand": _b("Swing its hand"), "actions.jump": _b("Jump"), "actions.sneak": _b("Sneak")},
        _X + "antiKick": {"_label": "Kick you for being AFK", "enabled": _ON,
                          "playerInactivityKickMins": _n("After standing still for", "min", 1),
                          "minWalkDistance": _n("Moving less than this counts as still", "blocks", 0)},
        _X + "sessionTimeLimit": {"_label": "Session time limit warnings", "enabled": _ON},
    },
    "Combat": {
        _X + "killAura": {"_label": "Kill Aura", "enabled": _ON,
                          "targetPlayers": _b("Attack players"), "targetHostileMobs": _b("Attack hostile mobs"),
                          "targetNeutralMobs": _b("Attack neutral mobs"), "targetCustom": _b("Attack the custom list"),
                          "attackDelayTicks": _n("Time between hits", "ticks", 0), "tpsSync": _b("Slow down with server lag"),
                          "raycast": _b("Only hit what it can see"), "switchWeapon": _b("Take out a weapon first"),
                          "weaponType": _e("Weapon", ["ANY", "SWORD", "AXE"]),
                          "weaponMaterial": _e("Weapon material", ["ANY", "DIAMOND", "NETHERITE"]),
                          "priority": _e("Who first", ["NONE", "NEAREST"])},
        _X + "spawnPatrol": {"_label": "Spawn Patrol", "enabled": _ON, "maxPatrolRange": _n("How far from the goal", "blocks", 1),
                             "targetOnlyNakeds": _b("Only players without armor"), "targetAttackers": _b("Hit back at attackers"),
                             "ignoreFriends": _b("Leave friends alone"), "nether": _b("Go through the nether")},
        _X + "spook": {"_label": "Spook (stares at players)", "enabled": _ON,
                       "spookTargetingMode": _e("At whom", ["VISUAL_RANGE", "NEAREST"])},
    },
    "Alerts": {
        _X + "visualRange": {"_label": "Players coming near", "enabled": _ON, "enterAlert": _b("Alert when one arrives"),
                             "leaveAlert": _b("Alert when one leaves"), "logoutAlert": _b("Alert when one logs out"),
                             "ignoreFriends": _b("Not for friends"), "replayRecording": _b("Record a replay")},
        _X + "stalk": {"_label": "Stalk (alerts when listed players join or leave)", "enabled": _ON},
        _X + "queueWarning": {"_label": "Near the front of the queue", "enabled": _ON},
    },
    "Chat": {
        _X + "chat": {"_label": "What you see in its chat", "enabled": _ON, "hideChat": _b("Hide chat"),
                      "hideWhispers": _b("Hide whispers"), "hideDeathMessages": _b("Hide death messages"),
                      "showConnectionMessages": _b("Show who joins and leaves"),
                      "insertClickableLinks": _b("Make links clickable")},
        _X + "autoReply": {"_label": "Auto Reply", "enabled": _ON, "message": _s("Answer to whispers"),
                           "cooldownSeconds": _n("At most one per player every", "s", 0)},
        _X + "spammer": {"_label": "Spammer", "enabled": _ON, "messages": {"type": "list", "label": "Messages"},
                         "delayTicks": _n("Time between messages", "ticks", 1), "randomOrder": _b("Random order"),
                         "appendRandom": _b("Add random letters"), "whisper": _b("As whispers"),
                         "whilePlayerConnected": _b("Also while you play on it")},
    },
    "Discord": {
        "discord": {"_label": "The bot's own Discord bot", "_on": "enable", "enable": _ON,
                    "token": _s("Token", secret=True), "channelId": _s("Channel ID"),
                    "accountOwnerRoleId": _s("Role ID that may control it"),
                    "notificationMentionRoleId": _s("Role ID it pings"),
                    "reportCoords": _b("Show coordinates"), "manageProfileImage": _b("Set its picture"),
                    "manageNickname": _b("Set its name"), "manageDescription": _b("Set its description"),
                    "managePresence": _b("Set its status line"), "ignoreOtherBots": _b("Ignore other bots")},
        "discord.chatRelay": {"_label": "Chat relay", "_on": "enable", "enable": _ON, "channelId": _s("Channel ID"),
                              "publicChats": _b("Public chat"), "whispers": _b("Whispers"), "serverMessages": _b("Server messages"),
                              "deathMessages": _b("Death messages"), "connectionMessages": _b("Who joins and leaves"),
                              "mentionRoleOnWhisper": _b("Ping on a whisper"),
                              "mentionRoleOnNameMention": _b("Ping when its name is said"),
                              "sendMessages": _b("Send what you write there to the game")},
    },
    "Notifications": {
        _NTFY: {"_label": "The bot's own phone alerts (ntfy)", "enabled": {"type": "bool", "label": "On"},
                "server": _s("Server"), "topic": _s("Topic", "Hard to guess: whoever knows it can read the alerts")},
        _NTFY + ".visualRange": _alert("Players coming into view"), _NTFY + ".online": _alert("Connected"),
        _NTFY + ".offline": _alert("Disconnected"), _NTFY + ".proxyEvent": _alert("Failed logins"),
        _NTFY + ".jobFinished": _alert("Job finished"), _NTFY + ".jobStopped": _alert("Job stopped early"),
        _NTFY + ".combat": _alert("Combat and safety"), _NTFY + ".queue": _alert("Queue"),
        _NTFY + ".security": _alert("Blocked logins"), _NTFY + ".proxyAccess": _alert("Who joins and leaves the bot"),
        _NTFY + ".accountAlert": _alert("Microsoft sign-in needed"), _NTFY + ".maintenance": _alert("Updates and plugins"),
    },
    "Limits": {
        _X + "actionLimiter": {"_label": "What players on the bot may do", "enabled": _ON,
                               "allowMovement": _b("Move"), "movementDistance": _n("How far from home", "blocks", 0),
                               "allowInventory": _b("Use the inventory"), "allowEnderChest": _b("Open the ender chest"),
                               "allowBlockBreaking": _b("Break blocks"), "allowUseItem": _b("Use items"),
                               "allowInteract": _b("Use blocks and entities"), "allowChat": _b("Chat"),
                               "allowServerCommands": _b("Server commands and whispers"), "allowRespawn": _b("Respawn")},
        "server.loginRateLimiter": {"_label": "Limit how often players can join", "enabled": _ON,
                                    "rateLimitSeconds": _n("Once every", "s", 0)},
        "server.packetRateLimiter": {"_label": "Kick players who send too much", "enabled": _ON},
    },
}
