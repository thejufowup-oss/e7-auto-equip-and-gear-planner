# E7 Gear Planner

![E7 Gear Planner banner: an Epic Seven character lying in the snow](docs/banner.png)

A gear planner for Epic Seven based off of Fribbels with built-in auto-equip and batch account gearing.

This app will click your game window with emulated clicks (the same method as E7 Secret Shop Auto Refresher) and swap your gear.

An unofficial fan tool for **Epic Seven on PC (Windows)**. It isn't affiliated
with Smilegate or with Fribbels' optimizer.

## Two ways to use it

The first time you open it, you choose one. You can switch any time from the
top bar.

**Fribbels mode.** For people who already plan their gear in
[Fribbels' Epic 7 Optimizer](https://github.com/fribbels/Fribbels-Epic-7-Optimizer)
and only want the auto-equip. Load your gear, make your changes in Fribbels,
load the file it saves, and the planner shows every change by character and
slot, then equips them in the game. A history lets you step back through
changes, or put back single pieces.

**Full planner.** Everything:

- **Best builds** for any stat, within the targets, sets and gear you choose
- **Optimizer** laid out like Fribbels: filters, options, substat priority and sets across the top, a dense results table, and the picked build underneath
- **Starts where you left off**: the last config you saved or loaded, with an optional autosave when you close it
- **Add new characters, artifacts and EEs** that came out after this version, typed in or read from a screenshot
- **Community builds** for every character, with suggested starting points for new releases
- **Gem suggestions**: what each build could reach with one changed substat per piece
- **Equip in the game**: finds each piece, checks it matches exactly and equips it, with a test run that equips nothing
- **Artifacts too**: equips the chosen artifact from your spare artifacts, or replaces the one that is on
- **Equipment Storage**: reads the gear you keep in storage, uses it in builds, and takes a piece out before equipping it
- **Safety guard**: every click is checked first, so the bridge can never lock or unlock a piece or press sell, extract, store, reset, Modify, Enhance or Manage; it stops at once if a locked piece ever shows as unlocked
- **Export for Fribbels**: saves your gear as the game has it now, artifacts included, as a file Fribbels loads with Importer › Load all optimizer data
- **Batches**: queue several characters, fill slots others lose, swap single pieces
- **Choose pieces yourself** from the equipment card, with filters for up to four substats
- **Scans from the game**: your whole inventory, new gear only, artifacts, exclusive equipment, or one character's gear, artifact, EE and stats
- **Needs checking**: a list of anything the planner wasn't sure it read right
- **Gear history** with step back and put back
- **Character sheet** picture laid out like the game's Hero Info screen
- Light and dark themes, and display and accessibility options

## Screenshots

The screenshots use a made-up account: random characters and random gear.

**Fribbels mode**: what will change, what changed, and the history of changes

![Fribbels mode](docs/screenshots/fribbels-mode.png)

**First open**: choose how you want to use it

![Choosing a mode](docs/screenshots/mode-choice.png)

**Full planner**: a character with their gear, artifact and exclusive equipment

![Character panel and equipment](docs/screenshots/planner-character.png)

**Best builds** within your targets and sets

![Best builds](docs/screenshots/best-builds.png)

**Explore** every build, sorted and filtered like Fribbels' optimizer, with the picked build docked at the bottom

![Explore every build](docs/screenshots/explore.png)

**Characters**: pick who to plan

![Characters](docs/screenshots/characters.png)

**Choosing a piece** for a slot, with substat filters

![Piece chooser](docs/screenshots/piece-chooser.png)

## Requirements

- Windows 10 or 11
- Epic Seven for PC (STOVE)
- Microsoft Edge (part of Windows) or Chrome, for the planner's window
- [Python 3](https://www.python.org/downloads/): the start-up script offers to install it

numpy and Pillow are installed the first time you start it: from `app/deps` in the release zip, or downloaded if you cloned the repository.

## Getting started

1. Download the zip from the latest [release](../../releases/latest) (or clone this repository) and unzip it somewhere permanent.
2. Double-click **`Start E7 planner.bat`**.
   - The first time, it checks for Python and installs numpy and Pillow.
   - Accept the administrator prompt. It starts the *bridge*, which reads and
     clicks in the game window. The game runs as administrator, so the bridge must too.
   - The planner opens in its own window.
3. Load your gear: load `gear.txt` from Fribbels' optimizer, or, with the game
   open, press **Scan game › Read your inventory**.
4. For auto-equip, open **Help › Auto-equip setup** in the planner. It checks the
   helper, the bridge and the game step by step.

Keep the game window 16:9 and at least 1280 × 720, and keep your mouse pointer
off it while the bridge works. **F8** stops a run.

The full guide is in `app/User Guide.html`, and is also under **Help › Guide**
in the planner.

## Updating

From version 3.6, the planner updates itself. When a new release is out, an
**Update** button appears next to the version number. It shows what's new, and
nothing is downloaded until you press **Update and restart**. The release zip is
only installed if its SHA-256 checksum matches `SHA256SUMS.txt` in the release.
Your gear, scans and settings are kept, the replaced files go into a `previous`
folder, and if the new version doesn't start, the old one is put back.

The planner checks for a new version when it opens. Turn that off under
**Settings › Check for updates automatically**; **Help › Check for updates**
still works. On 3.5 or older, download the new zip and unzip it over your folder.

## How it works

| Part | What it is | What it does |
|---|---|---|
| Planner | `app/E7 Gear Planner.html`, one self-contained page | All planning: character data, stat maths, build searches, the interface |
| Helper | `app/planner_helper.py`, listening on `127.0.0.1:8765` | Connects the page to your PC: reads gear files, starts scans and equips, reads inventory screenshots |
| Bridge | `app/bridge/e7_bridge.py` | Reads the game window (Windows' built-in OCR) and sends clicks to it, without moving your mouse pointer |

- **No accounts and no tracking.** The helper only accepts requests from the same PC.
- **Nothing about you is sent anywhere.** The only internet use is downloading
  character illustrations and artifact art from e7codex.com, checking this
  repository's releases on GitHub for a new version (can be turned off), downloading
  an update when you choose to, and the optional Fribbels capture, which uses
  Fribbels' own decoding service.
- **It never edits the game or its files.** It doesn't read or change game
  memory and doesn't decode game traffic itself. It only reads what's on screen and
  clicks, as you would. It never changes gems, enhances or sells anything.
- Your data stays on your PC: in the app folder (`inventory.json`, `icons.json`,
  scan screenshots) and in a settings file in `%LOCALAPPDATA%\E7 Gear Planner`.

`app/How it runs locally.html` explains every connection and file in detail.

## Project layout

```
Start E7 planner.bat        starts the bridge and the helper, then opens the planner's window
app/
  E7 Gear Planner.html      the planner (HTML, CSS and JavaScript in one file)
  planner_helper.py         local helper
  updater.py                checks for, verifies and installs updates from this repository's releases
  VERSION                   the version number the updater compares
  inv_reader.py             reads inventory screenshots
  inv_templates.json        picture templates for the reader
  fribbels_convert.py       converts inventory reads to Fribbels' gear format
  sheet_render.py           draws the character sheet when the browser can't
  fonts/                    Barlow Semi Condensed (SIL OFL)
  deps/                     numpy and Pillow installers (release zip only)
  bridge/
    e7_bridge.py            reads and clicks in the game window
    digit_templates.json    digit shapes for reading numbers
    windows_ocr.ps1         Windows' built-in text recognition
    Start bridge.bat
  User Guide.html
  How it runs locally.html
```

The planner page has no build step: its JavaScript is plain, readable code
inside the HTML file, next to the embedded game data and icons.

## Disclaimer

This is an unofficial fan project. Epic Seven and its data, characters and
artwork belong to Smilegate. Scanning and equipping work by reading and clicking
the game window. Check the game's terms of service before using automated
features. Use it at your own risk.

## Licence

The planner's own code and documentation are under the [MIT licence](LICENSE).
Game data, the bundled font and the Python packages have their own terms: see
[THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
