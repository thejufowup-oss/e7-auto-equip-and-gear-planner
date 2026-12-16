# Third-party notices

The MIT licence in [LICENSE](LICENSE) covers the E7 Gear Planner's own code and
documentation only. This project also contains or uses the following, each
under its own terms.

## Epic Seven game data and pictures

Character, artifact, set, imprint and exclusive-equipment data, and the
portraits and icons embedded in `app/E7 Gear Planner.html`, come from the game
Epic Seven and belong to **Smilegate**. They are included only so the planner
can recognise and display what you own. They are not covered by the MIT
licence, and this project is not affiliated with or endorsed by Smilegate.

The banner picture at the top of the README (`docs/banner.png`) is Epic Seven
artwork and also belongs to Smilegate; it is not covered by the MIT licence.

The screenshots in `docs/screenshots` show the planner with a made-up account;
the character portraits, icons and illustration in them are Smilegate's.

Character illustrations and artifact art are not bundled: the planner loads
them from [e7codex.com](https://e7codex.com) when they are shown.

## Fribbels' Epic 7 Optimizer

The stat formulas, set bonuses, gear score and gem (modification) tables follow
[Fribbels' Epic 7 Optimizer](https://github.com/fribbels/Fribbels-Epic-7-Optimizer).
The planner reimplements them in its own code; no code from that project is
included. The planner reads the files that Fribbels' optimizer saves
(`gear.txt`, `autosave.json`). This project is not affiliated with Fribbels.

## Barlow Semi Condensed (font)

`app/fonts/BarlowSemiCondensed-*.ttf`, used for the character sheet picture on PCs
without Segoe UI. The planner itself uses Arial, Segoe UI and Calibri, which are part of
Windows and are not included. Copyright 2017 The Barlow Project Authors. Licensed under the SIL Open
Font License 1.1: see [app/fonts/OFL.txt](app/fonts/OFL.txt).

## numpy and Pillow

The installers in `app/deps` (in the release zip) are unmodified copies from
[PyPI](https://pypi.org), bundled so the planner can be set up without an
internet connection.

- **numpy**: BSD 3-Clause licence, <https://numpy.org>. The licence text is
  inside each `.whl` file.
- **Pillow**: MIT-CMU licence, <https://python-pillow.org>. The licence text is
  inside each `.whl` file.
