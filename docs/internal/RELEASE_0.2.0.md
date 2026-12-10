# Release 0.2.0 (draft, not published)

Version 0.2.0 everywhere: `pyproject.toml`, `velatrace.__version__`, PCM entry `0.2.0` with status
`stable`, tag `v0.2.0`. The GitHub release must **not** be marked pre-release.

## Release notes draft (for review)

> **VelaTrace 0.2.0: the first stable version**
>
> VelaTrace is a free KiCad 10 plugin that checks your board for small mistakes before you order it,
> and routes small boards with a preview, a DRC check and one-step undo.
>
> **Install:** in KiCad open the Plugin and Content Manager, search for VelaTrace, Install, Apply
> Pending Changes. Offline: download `VelaTrace-v0.2.0-pcm.zip` below and use **Install from File...**.
> Already installed? Click **Update** in the Plugin Manager.
>
> **What's new:** 23 new checks (4 on the PCB layout), fewer wrong findings, router choice on the
> Route tab, an opt-in update check, and one-click Update. Full list: CHANGELOG.md.
>
> **Labelled parts:** four checks are marked *beta* (`i2c.pullup.missing`, `net.single_pin`,
> `pin.input_floating`, `connector.usbc_cc_missing`). They show as Info notes tagged "beta";
> **Setup → Hide beta checks** leaves them out. **Run heavy checks** and the Freerouting/KRT router
> choices are *experimental* and opt-in.
>
> **Platform:** KiCad 10, tested on Windows only. Linux and macOS are untested.
>
> **Accuracy:** a measured table for this version will be added here before publishing.
>
> Found a wrong finding or a missed mistake? Please open an issue with the board (or a small
> excerpt) and what you expected.
>
> Assets: `VelaTrace-v0.2.0-pcm.zip`, `velatrace-demo-v0.2.0.zip`, `SHA256SUMS` (needed by
> one-click Update, #112).

## Fresh-install test (2026-12-09, Windows 11, KiCad 10.0.4)

Built from this branch at the version-bump commit: `python scripts/build_pcm_zip.py --tag v0.2.0
--pcm-version 0.2.0`. Zip sha256 `e6e3515d34a9d014aef9d753391cc1ea9f682e36a67eb66e811424e67178dfed`,
418,604 bytes. **This zip is a test build from `main` + version bump; rebuild after the PRs merge.**

KiCad started with `KICAD_CONFIG_HOME`, `KICAD_DOCUMENTS_HOME` and `KICAD_CACHE_HOME` pointing at
empty scratch folders (first-run wizard shown; Plugin Manager listed 0 installed packages). The
real config and the git clone in `Documents\KiCad\10.0\plugins\VelaTrace` were not used.

| Step | Result |
|---|---|
| Plugin Manager → Install from File | Installed to `3rdparty/plugins/com_github_f-blaze_velatrace`; "Enable KiCad API?" prompt shown, Yes |
| Open demo board (copy from `velatrace-demo-v0.2.0.zip`) in PCB Editor | Python environment built: kicad-python 0.8.0, PySide6-Essentials 6.10.2, numpy 2.3.5 (1-2 minutes) |
| VelaTrace button | Present in the PCB Editor toolbar; window opens |
| First start | "Check for updates automatically?" asked once (answered No) |
| Check design | 23 parts checked: 1 error (D1 across +3V3/GND, no series resistor), 4 savings (pull-up values, 100nF written 2 ways, 2 SDA and 2 SCL pull-ups), 7 Info (6 JLCPCB Basic-part suggestions, D2 has no value) |
| Board file | Unchanged (same hash before and after) |
| Installed version | `velatrace.__version__ == "0.2.0"` |

Not covered: the merged release (the PR changes are not in this build), Route board, heavy checks,
one-click Update, Linux and macOS.

## Before tagging

1. Merge #74, then #110 and #108 → #109 (their base is #74's head branch; retarget to `main`),
   #111 → #112, and #113; then rebase this branch on `main`.
2. Full test suite and ruff on the merged `main`.
3. Rebuild the zip, repeat the fresh-install test, update the hash above.
4. Final accuracy measurement; add the table to the README and these notes.
5. Signed tag `v0.2.0`, GitHub release (not pre-release) with the three assets.
6. Update MR !745 at gitlab.com/kicad/addons/metadata with the 0.2.0 entry (real sha256/sizes).
