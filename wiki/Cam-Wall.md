# Cam Wall

The **Cam Wall** shows the live 3D views of several bots at once, in a grid, like a wall of security cameras. Each camera is the same textured 3D view as the **POV** tab in the live viewer, so you can turn, zoom and switch the camera just like there.

![Cam Wall with six cameras](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/camwall.png)

## Opening it

Click **▣ Cam Wall** in the sidebar. It's also in the classic header, in the Client theme's tabs and in the command palette (⌘K / Ctrl+K). It opens in its own browser tab, so you can keep it on a second screen.

The first time you open it, the wall fills itself with up to 9 of your bots that have a 3D view.

Anyone who can log in can use the Cam Wall. Guests and users who aren't admins only see the bots they have access to.

## Which bots can be shown

A bot needs the textured 3D view, and the viewer turned on (in the **Map** tab of the live viewer). AquariusProxy has it built in; ZenithProxy bots get it from the [ABM bridge plugin](https://github.com/aquariusnetwork9/zenith-abm-bridge/releases). Each camera uses the textures of its bot's own Minecraft version. If those are missing on this machine, open that bot's live viewer once and [build them there](Usage#3d-textures). Bots without it show **NO 3D FEED** and are marked *no 3D feed* in the camera list.

## Setting up the grid

- **Grid**: pick the number of columns and rows, from 1 × 1 up to 4 × 4 (16 cameras).
- **＋ Add camera** in an empty slot opens the list of your bots. Type to search, then click a bot. Each bot shows whether it has a 3D view, is stopped, or is already on the wall.
- **✕** on a camera takes it off the wall.

If you make the grid smaller, cameras in the slots that no longer fit move into empty slots. Any that still don't fit are hidden until you make the grid bigger again.

![Picking a bot for an empty slot](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/camwall-picker.png)

## Moving cameras around

Hover over a camera and drag its **⠿ Move** button onto another slot. The two swap places. You can also drop a camera on an empty slot. The views keep running while you move them, they don't reload.

## Turning the camera

Hover over a camera to show its buttons:

| Button | What it does |
|---|---|
| **1st** | First person, through the bot's eyes. |
| **3rd** | Third person, behind the bot. |
| **Orbit** | Circles around the bot. Dragging the view also switches to orbit. |
| **⟲** | Resets the orbit camera. |
| **⛶** | Makes this camera fill the wall. Click it again or press **Esc** to go back. |
| **✕** | Takes the camera off the wall. |

Drag the view to turn it and use the mouse wheel to zoom, the same as in the POV tab. The keys **1** to **9** also make that slot's camera big.

![One camera filling the wall](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/camwall-big.png)

## Overlays

**Overlays** in the top bar turns each piece of text on the cameras on or off:

- **Bot name**: the bot's name in ABM.
- **In-game name**: the Minecraft account it plays as.
- **Coordinates** and **Dimension** (Overworld, Nether or End).
- **Health & food**.
- **Connection status**: Online, In queue with the position, Not connected or Stopped.
- **Clock**: the date and time, like a camera recording.

**Hide all** gives you clean views with no text. **Show all** turns everything back on.

![The Overlays menu](https://raw.githubusercontent.com/wiki/aquariusnetwork9/Aquarius-Bot-Manager/camwall-overlays.png)

## When a camera has no picture

A camera covers its view with a message that says why:

| Message | What it means |
|---|---|
| **OFFLINE** | The bot is stopped or crashed. |
| **NOT CONNECTED** | The proxy is running, but the bot isn't on the server. |
| **IN QUEUE** | The bot is waiting in the server queue. Its position is shown. |
| **NO SIGNAL** | The bot stopped sending world data. |
| **NO 3D FEED** | The bot has no textured 3D view (see [Which bots can be shown](#which-bots-can-be-shown)). |

Cameras come back by themselves when the bot does.

## Top bar

| Setting | What it does |
|---|---|
| **Layouts** | Save the current grid under a name and load it again later, for example *prio bots* or *highway crew*. |
| **View** | How far around each bot the world is drawn: 32, 48 or 64 blocks. |
| **FPS** | Frame rate of each camera. Lower it if your computer struggles with many cameras. The camera you make big always runs at full speed. |
| **Entities** | Shows or hides mobs, players and items. |
| **⌃** | Hides the top bar. A faint **Show bar** button stays at the top of the screen to bring it back. |
| **⛶** | Full screen. |

The grid, overlays, settings and saved layouts are remembered in your browser. Another browser or computer starts with its own wall.

## Tips

- With 9 or more cameras, an **FPS** of 10 to 15 and a **View** of 32 or 48 keep things smooth on most computers.
- Blocks look exactly like they do in the POV tab, with the same textures on every block of a kind and no random rotations.
