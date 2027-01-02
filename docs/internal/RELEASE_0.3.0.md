# Release 0.3.0 (draft, not published)

The number is in five places: `pyproject.toml`, `src/velatrace/__init__.py`, `pcm/metadata.json`, the top
heading of `CHANGELOG.md`, and this file (name and text). `test_plugin_manifest.py` fails when the first four
disagree. The GitHub release must **not** be marked pre-release, and no pre-release may be published before it:
0.2.0's update check offers pre-releases to users.

## Release notes draft (for review)

> **VelaTrace 0.3.0: reads boards with reference points, runs on macOS**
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
> **macOS:** VelaTrace now runs on a Mac. Keep KiCad's own Python: another one chosen in **Preferences → Plugins** does
> not start, because of a fault in KiCad (https://gitlab.com/kicad/code/kicad/-/issues/26014).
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
> **Known issue:** VelaTrace crashed once while heavy checks were running, on a Mac in a test setup with Python 3.11. It
> did not happen again, also not in 12 runs on KiCad's own Python. The trigger is unknown. KiCad kept running and the
> board was unchanged. If you see it, please open an issue.
>
> **Known limit:** on an open board, VelaTrace gets the pads from KiCad without their pin names and pin types. Checks
> that need them stay silent there, for example the ones marked "Schematic only" in `docs/behavior-and-limits.md`. For
> the full set of checks, check the saved schematic too: choose **Schematic file…** in the list left of
> **Check design**, click **Check design** and pick your project's main `.kicad_sch` file. Save the schematic first. A
> fix is planned for the next version.
>
> **Platform:** KiCad 10. Tested on one Apple silicon Mac (KiCad 10.0.9) [and on Windows: fill in after the Windows
> test below, or say "earlier versions were tested on Windows"]. Intel Macs and Linux are untested.
>
> **Accuracy:** no accuracy figures are published for this version.
>
> Assets: `VelaTrace-v0.3.0-pcm.zip`, `velatrace-demo-v0.3.0.zip`, `SHA256SUMS` (needed by one-click Update).

## Mac acceptance test, 2026-12-31: passed

One Mac (Apple M6, macOS 27.3.1), KiCad 10.0.9, settings in scratch folders. KiCad was started through macOS as the Dock
does it, with no wrapper script and no path set by hand. Real mouse clicks in KiCad and in the VelaTrace window.

| Step | Result |
|---|---|
| PCM zip through **Install from File...** | Installed, no platform warning; **Yes** to the KiCad API question |
| Open the PCB Editor | KiCad built the environment with its own Python 3.9.13: kicad-python 0.9.3, numpy 2.0.2, PySide6 6.10.2; the button appeared |
| Demo board plus one reference point: Check design | 23 parts; 1 error, 4 savings, 1 note |
| Heavy checks, 12 times, 9 part questions each, answered by mouse or Escape | Every run finished, same process, no crash report |
| Route board, KiCad DRC | Preview shown, DRC passed; `kicad-cli` was found inside `KiCad.app` |
| Reject with a reason | Preview gone: 0 tracks, 54 connections open |
| Route again, Approve | 120 tracks, 6 vias, 0 connections open |
| One Undo in KiCad | 0 tracks, 0 vias, 54 connections open |
| Close VelaTrace | Process ended, no crash report |
| KiCad restarted, `pic_programmer` (KiCad's demo): Check design, heavy checks | 57 parts, 3 notes; 10 part questions; finished, no crash report |

The saved boards were unchanged afterwards. When another window was clicked while VelaTrace asked about a part, the
question went behind it; a click on VelaTrace brought it back.

The tested zip was built before the last wording changes. The code in it is the same as in this branch.

## Scripted test, 2026-12-31, same Mac

Done before 0.3.0 ran on KiCad's own Python: with Python 3.11, and a test script that cleared `PYTHONHOME` and
`PYTHONPATH`. The window was driven by script. Hashes are of the `.kicad_pcb`.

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

**Automated tests on the Mac:** 2,513 passed and 23 skipped with KiCad's own Python 3.9.13 (10 of the skipped
need `shapely` 2.1.1, which has no version for 3.9; the plugin does not ship it); 2,524 passed and 12 skipped with
Python 3.11. Run with the real KiCad 10.0.9: 34 passed, none skipped. GitHub now also runs the suite on macOS with
Python 3.9 and on Windows.

## Scripted test on Windows, 2027-01-01

On GitHub's Windows Server 2025 machines with KiCad 10.0.9 and scratch settings
([run](https://github.com/F-Blaze/VelaTrace/actions/runs/53208888644)). KiCad built the environment itself (Python
3.11.18). A script drove the VelaTrace window against the open PCB Editor.

| Board | Published 0.2.0 | This branch |
|---|---|---|
| Demo board | 23 parts read | 23 parts; 1 error, 4 savings, 1 note |
| Demo board plus one reference point | Stops with the ReferencePoint message | Same findings. Route, KiCad DRC passed, approve (120 tracks, 6 vias); one Undo, a reject, and an Undo of the LCSC write each gave the original file back |
| `pic_programmer` (KiCad's demo) | Stops with the ReferencePoint message | 57 parts, 3 notes |

The saved boards were unchanged by Check design. The tests that need a real KiCad: 34 passed, none skipped.

This does not replace the laptop test: no PCM zip, toolbar button, real mouse, update or heavy checks, and the machines
have no graphics card, so KiCad drew in software.

**Not tested:** 0.3.0 on a normal Windows PC (see the scripted test above), Intel Macs (all packages exist for them, nothing was run), Linux, the Update button
against GitHub, Freerouting, AI features, a live partly routed board.

## Before tagging

Merge, tag, release and store request each need the maintainer's own yes.

1. Do the Windows test below on the final build. Then adjust "Platform" above, `CHANGELOG.md`, README,
   `docs/install.md` and `pcm/metadata.json` to what was really run.
2. Replace "(unreleased, draft)" in `CHANGELOG.md` with the date.
3. Rebuild from the merged `main`: `python scripts/build_pcm_zip.py --tag v0.3.0 --pcm-version 0.3.0`.
4. Signed tag `v0.3.0`; GitHub release (not pre-release) with the PCM zip, the demo zip and `SHA256SUMS`.

## Windows test (last step, on the laptop)

Needs: KiCad **10.0.7 or newer** (Help → About), an internet connection, and in one folder, for example `C:\vt`:
`VelaTrace-v0.3.0-pcm.zip` and `SHA256SUMS` of the final build, and `VelaTrace-v0.2.0-pcm.zip` from the
[0.2.0 release](https://github.com/F-Blaze/VelaTrace/releases/tag/v0.2.0). Check the new zip with
`Get-FileHash C:\vt\VelaTrace-v0.3.0-pcm.zip` against `SHA256SUMS`.

Work only on **copies**: copy `examples/velatrace-demo`, and KiCad's demo `pic_programmer`
(`C:\Program Files\KiCad\10.0\share\kicad\demos\pic_programmer`), into `C:\vt`. Write down the KiCad version and
the result of every step. Stop at the first step that goes wrong, and take a screenshot.

**A. The fault in 0.2.0**

1. Plugin and Content Manager: note the installed VelaTrace version. If it is not 0.2.0, uninstall it, apply, then
   **Install from File...** with the 0.2.0 zip. Say **Yes** to the KiCad API question.
2. Open the `pic_programmer` copy in the PCB Editor, wait for the VelaTrace button, click it, **Check design**.
   Expected: it stops with "Missing type mapping for ... ReferencePoint". If it does not, note the KiCad version: the
   release notes then need a correction.

**B. One-click Update, rehearsed without a public release**

3. Save this as `C:\vt\update.py`. It runs 0.2.0's own updater, but takes the files from `C:\vt` instead of GitHub:

   ```python
   import sys
   from pathlib import Path
   here = Path(__file__).parent
   sys.path.insert(0, str(Path(sys.argv[1]) / "src"))
   import velatrace
   from velatrace import self_update
   base = "https://github.com/F-Blaze/VelaTrace/releases/download/v0.3.0/"
   def local(url, limit, sink, deadline):
       sink((here / url.rsplit("/", 1)[1]).read_bytes())
   info = {"latest": "v0.3.0", "download_url": base + "VelaTrace-v0.3.0-pcm.zip", "checksums_url": base + "SHA256SUMS"}
   print("updater of", velatrace.__version__)
   print("installed", self_update.install(info, here / "work", download=local, progress=print))
   ```

4. Close VelaTrace, leave KiCad open, and run in PowerShell (folders of a standard installation; adjust if yours differ):

   ```powershell
   $py = "$env:LOCALAPPDATA\KiCad\10.0\python-environments\com.fblaze.velatrace\Scripts\python.exe"
   $plugin = "$([Environment]::GetFolderPath('MyDocuments'))\KiCad\10.0\3rdparty\plugins\com_github_f-blaze_velatrace"
   & $py C:\vt\update.py $plugin
   ```

   Expected: "updater of 0.2.0", then "installed 0.3.0".
5. Close KiCad completely, start it, open the PCB Editor. Expected: the button returns, and the Plugin Manager lists
   0.3.0. `& $py -m pip list` shows kicad-python 0.9.3, numpy 2.3.5, PySide6_Essentials 6.10.2.
6. `pic_programmer` copy: **Check design**. Expected: findings instead of the ReferencePoint message.

This does not test the download from GitHub or the Update button itself. That is the next section, after publishing.

**C. Clean install of 0.3.0**

7. Uninstall VelaTrace in the Plugin Manager, apply, close KiCad. Delete the folder
   `%LOCALAPPDATA%\KiCad\10.0\python-environments\com.fblaze.velatrace`. Start KiCad, **Install from File...** with the
   0.3.0 zip, open the PCB Editor, and wait for the button.

**D. Full run on the `velatrace-demo` copy**

8. **Check design**. Expected: 23 parts; 1 error, 4 savings, 1 note.
9. **Run heavy checks**, 10 times. **Skip** the part questions. Expected: it finishes, and the window stays open.
10. **Route** page, **Route board**. Expected: a preview on the board and "KiCad DRC passed". If routing refuses because
    DRC checks are ignored, or User.9 is off, follow "After install" in `docs/install.md`.
11. Type a reason, **Reject**. Expected: the preview is gone, and KiCad shows 0 tracks.
12. **Route board** again, **Approve and apply copper**. Expected: tracks on the board, 0 unrouted.
13. One **Ctrl+Z** in KiCad. Expected: 0 tracks, 0 vias again.
14. **Audit** page: choose **Schematic file…** in the list left of **Check design**, click **Check design**, and pick
    `velatrace-demo.kicad_sch` in the same copy. Expected, as on the Mac: "23 parts checked · saved file"; 1 error,
    4 savings, 2 notes. The note that the board check does not show is "U1 has no decoupling capacitor on +5V".
15. Hover the page buttons: the tooltips say Ctrl, not Cmd. Close VelaTrace: no error message.

**E. `pic_programmer` copy**

16. Choose **Open PCB** in the list again. **Check design**, **Run heavy checks**. Expected: both finish.
17. Close KiCad without saving. Report: Windows and KiCad version, steps passed, screenshots of anything unexpected.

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
   entries. Platforms: `windows` and `macos`
   for 0.3.0; the older entries stay `windows`.
2. `icon.png`: replace the old icon with `icons/velatrace-64.png` (64 x 64, sha256
   `35cf4fdfd177d5a61d8793f1ebfea2ea5d27d7ce6cfff0c741c0f558a44be8a4`).
