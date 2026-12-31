# Release 0.3.0 (draft, not published)

The number is in five places: `pyproject.toml`, `src/velatrace/__init__.py`, `pcm/metadata.json`, the top
heading of `CHANGELOG.md`, and this file (name and text). `test_plugin_manifest.py` fails when the first four
disagree. The GitHub release must **not** be marked pre-release, and no pre-release may be published before it:
0.2.0's update check offers pre-releases to users.

## Release notes draft (for review)

> **VelaTrace 0.3.0: reads boards with reference points**
>
> **Important fix:** on KiCad 10.0.7 and newer, 0.2.0 stopped with "Missing type mapping for ... ReferencePoint"
> on boards whose footprints contain a reference point, such as many DIP packages, D-sub connectors, buttons and
> through-hole LEDs. **Check design** and **Route board** now read these boards.
>
> **Update:** click **Update** in VelaTrace or in KiCad's Plugin and Content Manager, then restart KiCad. The first
> start needs an internet connection: KiCad downloads a newer `kicad-python`. The VelaTrace button appears when
> that is done.
>
> **Install:** in KiCad open the Plugin and Content Manager, search for VelaTrace, Install, Apply Pending Changes.
> Offline: download `VelaTrace-v0.3.0-pcm.zip` below and use **Install from File...**.
>
> **Also new:**
> - The findings list starts with the result and groups findings by severity. A map of the board marks the parts
>   with findings.
> - The route preview shows your board, its copper and the connections still open, and says whether the copper is a
>   preview, blocked or applied.
> - No green check while KiCad DRC is still running, and old results are marked as old when a check fails, also in
>   a saved report.
> - One Undo after **Approve and apply copper** returns the board to how it was before **Route board**.
> - Schematics with unnumbered pins load, and the message about shared references names the parts.
> - `decoupling.missing` is beta again.
>
> Full list: CHANGELOG.md.
>
> **Known issue:** VelaTrace crashed once while heavy checks were running, on a Mac in a test setup, and it did not
> happen again. The cause is unknown. KiCad kept running and the board was unchanged. If you see it, please open an
> issue.
>
> **Platform:** KiCad 10, tested on Windows only. On the one Mac we tried, VelaTrace did not start. Linux is
> untested.
>
> **Accuracy:** no accuracy figures are published for this version.
>
> Assets: `VelaTrace-v0.3.0-pcm.zip`, `velatrace-demo-v0.3.0.zip`, `SHA256SUMS` (needed by one-click Update).

## Tested on 2026-12-31

One Mac, KiCad 10.0.9, all KiCad settings in scratch folders. **This does not mean macOS is supported.** VelaTrace
started only because a test script cleared `PYTHONHOME` and `PYTHONPATH`, and the path to `kicad-cli` was set by hand.
The window was driven by script. Undo and Save were KiCad's own actions, called over its API. Hashes are of the
`.kicad_pcb`.

| Step | Demo board plus one reference point | `pic_programmer` (KiCad's demo, 63 parts, 7 points) |
|---|---|---|
| Published 0.2.0, Check design | Stops with the ReferencePoint message | Not run. `main` before the fix (`076cd22`), with the same `kicad-python` 0.8.0, stops with it |
| Check design | 23 parts; 1 error, 4 savings, 1 note. File unchanged | 57 parts, 3 notes. File unchanged |
| Route board | 54 of 54 connections, KiCad DRC passed | Refused as documented: its schematic is hierarchical. A copy without copper and schematic: KiCad DRC passed |
| Approve, save | 120 tracks, 6 vias, point still in the file | On that copy: 382 tracks, 3 vias, 7 points still in the file |
| One Undo, save | Same hash as the original | On that copy: same hash as the original |
| Reject with a reason, save | Same hash as the original | Not run |
| Write LCSC to board, save | Only the LCSC fields were added; the point is still in the file with the same id | Same |
| Undo of that, save | Same hash as the original | Same hash as the original |

The part numbers were set by script, because the catalogue was not downloaded; the write used the real button.

**Update rehearsal, same Mac:** the published 0.2.0 package (checksum verified) in KiCad's Plugin Manager folder.
0.2.0's own `install()` got the 0.3.0 zip from a local folder instead of GitHub. Its files then matched the package,
KiCad's record said 0.3.0, and after a restart KiCad replaced `kicad-python` 0.8.0 with 0.9.3 by itself. The board
that 0.2.0 could not read then passed every step of the middle column.

**Automated tests on the Mac:** 2,521 passed, 12 skipped. Run with the real KiCad 10.0.9: 34 passed, none skipped.

**Not tested:** anything on Windows (KiCad 10.0.7 or newer there above all), the Update button against GitHub,
"Install from File", Freerouting, AI features, a live partly routed board.

## Before tagging

Merge, tag, release and store request each need the maintainer's own yes.

1. **Windows, KiCad 10.0.7 or newer, 0.3.0 zip:** Install from File, then Check design on `pic_programmer` and on the
   demo board; on the demo board also Route board, Approve, one Undo, Reject. Adjust "Platform" above, README,
   `docs/install.md` and `pcm/metadata.json` to what was really run.
2. Replace "(unreleased, draft)" in `CHANGELOG.md` with the date.
3. Rebuild from the merged `main`: `python scripts/build_pcm_zip.py --tag v0.3.0 --pcm-version 0.3.0`.
4. Signed tag `v0.3.0`; GitHub release (not pre-release) with the PCM zip, the demo zip and `SHA256SUMS`.

## Update from 0.2.0, right after publishing

On a Windows PC with 0.2.0 installed from the Plugin Manager, KiCad 10:

1. In VelaTrace open the bell, check for updates, click **Update**, confirm. Expected: "restart KiCad".
2. Restart KiCad with an internet connection and open the PCB Editor. Expected: the button returns, the window works,
   and the Plugin Manager lists 0.3.0.
3. Check design on `pic_programmer`. Expected: findings, not the ReferencePoint message.

**If it goes wrong:** remove `SHA256SUMS` from the release. 0.2.0 then refuses one-click Update for it, and nothing
is changed on users' computers.

## KiCad store request (one request for both; prepared only)

At gitlab.com/kicad/addons/metadata, folder `packages/com.github.f-blaze.velatrace/`:

1. `metadata.json`: add the 0.3.0 entry with the real `download_url`, `download_sha256`, `download_size` and
   `install_size` from `dist/metadata-repo.json`, and take over the new description. Keep the 0.1.0, 0.1.1 and 0.2.0
   entries. Platforms stay `windows`.
2. `icon.png`: replace the old icon with `icons/velatrace-64.png` (64 x 64, sha256
   `35cf4fdfd177d5a61d8793f1ebfea2ea5d27d7ce6cfff0c741c0f558a44be8a4`).
