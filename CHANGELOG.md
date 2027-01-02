# Changelog

## 0.3.0 (unreleased, draft)

The most important change: VelaTrace now reads boards whose footprints contain a reference point. On
KiCad 10.0.7 and newer, 0.2.0 stopped on them.

VelaTrace now also runs on macOS. This version was tested on one Apple silicon Mac with KiCad 10.0.9;
earlier versions on Windows with KiCad 10.0.4 and 10.0.6. Intel Macs and Linux are
untested. No accuracy figures are published for this version.

### Known issues
- VelaTrace crashed once while heavy checks were running, on a Mac in a test setup with
  Python 3.11, and it did not happen again, also not in 12 runs on KiCad's own Python. It crashed inside
  PySide, not in a line of VelaTrace; the trigger is unknown. KiCad kept running and the board was unchanged.
- macOS: keep KiCad's own Python. Any other Python chosen in KiCad does not start, because of a fault in
  KiCad ([KiCad issue 26014](https://gitlab.com/kicad/code/kicad/-/issues/26014)).

### Changed
- **Check design** on an open board now uses pin names and electrical types, as it already did for a schematic.
  Many checks need them and were silent on an open board until now: floating inputs, unpowered pins, USB,
  crystals and more. VelaTrace reads them from the saved board file, without changing it, and only for pads whose
  reference, number and net still match the open board. If parts have none (board never saved, or never updated from
  the schematic), one note says so and what to do. Expect more findings on a board you checked before.
- `net.output_contention`, `power.rail_voltage_mismatch`, `power.vcap_missing` and `power.mounting_hole_rail` are
  beta now: shown as Info notes and hidden with the other beta checks. `net.output_contention` counts only chips and
  modules as drivers.
- A resistor value of `103` is read as the marking for 10 kΩ, and a package size such as `0603` no longer as ohms. A
  pin named for a voltage range, such as `VCC(2.7-5.5V)`, no longer counts as naming one voltage.
- `decoupling.missing` is beta again: a later round on fresh boards did not confirm that it meets the
  80% bar. Its findings still show as Info notes, now tagged "beta", and **Setup → Hide beta checks**
  hides them. What the check reports has not changed.
- The findings list starts with the result, groups findings in one panel per severity, and sets the fix
  apart from the evidence. Severity headings are readable in the light theme. Findings can be reached with
  Tab, opened with Enter or Space, and have names for screen readers.
- Less motion: the light that followed the pointer over cards, the staggered card fade and the shimmer on
  the status line are gone, and Ctrl+1 / Ctrl+2 switch pages at once. Animations are also off when Windows'
  "Animation effects" are off.
- The Route page starts with the router and **Route board** in one row, like the Audit page. The approve
  and reject row appears only when there is a preview, and **Approve anyway…** only when DRC errors block
  a complete route.
- After **Check design** on an open board, a map of the board marks the parts with findings. Point at or
  open a finding to see its parts named; click a marked part to open its finding.
- The route preview shows your board: pads, board edge, unrouted connections, vias, and copper in the
  layer colours of KiCad's default theme, all at one scale. A line under it always says whether the copper
  is a preview, blocked, or applied. Applied copper stays in view; the line says that an Undo in KiCad
  is not shown there.
- While Vela-routing works, one bar per round shows how many nets are still in conflict.
- A small star button at the top of the window opens VelaTrace's GitHub page in your browser.

### Fixed
- **Check design** and **Route board** now read boards whose footprints contain a reference point, such
  as many DIP packages, D-sub connectors, buttons and through-hole LEDs. On KiCad 10.0.7 and newer they
  stopped with "Missing type mapping for ... ReferencePoint". This needed a newer `kicad-python` (0.9.3).
- macOS: VelaTrace runs on KiCad's own Python 3.9. Before, the button never appeared. Python 3.11 and
  newer, as in KiCad for Windows, keep the same `numpy` and `PySide6`.
- macOS: **Route board** finds `kicad-cli` inside `KiCad.app` when KiCad was started from the Dock.
  Tooltips name the Cmd key.
- The window no longer shows a green check while KiCad DRC is still running, or beside a route that DRC
  blocked. It keeps working until DRC answers, then says "KiCad DRC passed", "Blocked: 3 DRC errors" or
  "Incomplete: 5 connections missing". A finished design check shows no check mark at all. The status
  line no longer stays on "Checking DRC…" when DRC answers while another job is ending.
- The route drawing marks every connection that is still open. After KiCad DRC it draws exactly the ones
  KiCad reports; before, a net with some copper showed no line for its missing part.
- Notifications no longer cover the buttons and the status line below the findings.
- JLCPCB table: the dashes for missing values were black on a dark background. Setup: section titles line
  up, text no longer touches the edge of its field, and Save is highlighted. "Approve anyway…" is easier
  to read.
- When **Check design** fails, results of an earlier check are now marked as old and the reason is shown
  next to them. Before, an old "No issues found" stayed on screen as if it were current. A failed heavy
  check after that adds its own reason and no longer replaces this note, and **Save report** writes the
  same warning at the top of the file.
- One Undo after **Approve and apply copper** now returns the board to how it was before **Route
  board**. Before, it removed the copper but drew the dashed preview lines again, and saving kept
  them in the board file.
- **Check design** now loads a schematic or netlist whose symbols have pins without a number. Before,
  one such pin refused the whole design ("Netlist contains a node without a reference or pin
  number."). KiCad's netlist can leave some of these pins out, so checks for open, single or undriven
  pins skip them and a note names the parts.
- Routing still refuses a board whose schematic has such pins, now with a message that names the
  parts and says to number the pins.
- A schematic or netlist where several parts use the same reference is still refused, but the message
  now names those references and says what to do. Before, it said "Netlist contains duplicate or
  conflicting pin membership."
- **Check design** on an open board now says why it stops instead of "Design needs uniquely referenced
  components.": it names references used by several parts and says what to do on a panel, counts parts
  without a reference, or says that no part is connected to a net.
- Findings no longer show an empty pin number for an unnumbered pad or pin.

## 0.2.0 (2026-12-10)

First stable version. VelaTrace is no longer marked alpha: the version is a plain 0.2.0, and the
KiCad Plugin Manager lists it as stable. Tested on Windows with KiCad 10 only; Linux and macOS
are untested. Accuracy for 0.2.0 will be measured on fresh boards and published after the release.

Some parts are still marked inside VelaTrace and in the docs:
- **Beta checks:** checks not yet shown to be precise enough on fresh boards, among them
  `i2c.pullup.missing`, `net.single_pin`, `pin.input_floating` and `connector.usbc_cc_missing`,
  show as Info notes tagged "beta". **Setup → Hide beta checks** leaves them out. The full list
  is in docs/behavior-and-limits.md.
- **Experimental:** the opt-in **Run heavy checks** (`hs.*` high-speed and `fit.*` footprint-fit
  rules), and the Freerouting router choice. Vela-routing stays the default router.

### New
- 23 new checks for common PCB mistakes, 4 of them on the PCB layout (#74).
- `decoupling.missing` is no longer beta (#110).
- A part-facts table with datasheet sources for internal pull-ups and pins that may stay open (#110).
- Heavy checks run within a time limit, handle large boards and only read the board (#108, #109).
- Choose the router on the Route tab: Vela-routing (default), Freerouting (experimental); KRT is listed but runs on benchmark boards only (#113). Stable/experimental chips in the menu (#115).
- Opt-in update check with a bell menu and toast (#77, #78). A failed check retries the next time
  VelaTrace opens with a connection (#111).
- One-click **Update**: downloads the release zip, checks its SHA-256 and installs it the way the
  Plugin Manager does, then asks you to restart KiCad (#112).
- New demo GIF (#76) and a blue icon (#75).

### Fixed
- Fewer wrong findings from the beta checks: inputs a datasheet says may stay open, dev boards,
  breakouts and modules, switch-node and gate-drive pins, reset pull-ups, I2C arrays, I2S, TVS
  parts, template headers, mounting holes and parts not fitted (#110).
- Fewer false alarms from the heavy checks: USB through switches and muxes, microphone and crystal
  pairs, NFC antenna coils, USB-C pads split in two halves, NPTH holes (#108, #109).
- A Qt crash in the test suite on CI (#110).

### Changed
- The README no longer says "offline by default": update checks (after you say yes) and the
  features you click go online. Nothing breaks offline (#111).
- Setup's "Hide experimental checks" is now "Hide beta checks" (#110).
- Old accuracy figures from earlier versions are gone from the README, the docs, the listing and the
  app; the earlier measurements stay as history in docs/benchmarks.

## 0.1.0-alpha.3 and earlier

See the [GitHub releases](https://github.com/F-Blaze/VelaTrace/releases).
