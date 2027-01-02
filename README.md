# VelaTrace

**Catch small PCB mistakes before you order. A free KiCad 10 plugin.**

[![License: MIT](https://img.shields.io/github/license/F-Blaze/VelaTrace)](LICENSE)
[![CI](https://img.shields.io/github/actions/workflow/status/F-Blaze/VelaTrace/ci.yml?branch=main&label=CI)](https://github.com/F-Blaze/VelaTrace/actions/workflows/ci.yml)
[![KiCad 10](https://img.shields.io/badge/KiCad-10%20(Windows%2C%20macOS)-314cb0)](https://www.kicad.org/)
[![Release](https://img.shields.io/github/v/release/F-Blaze/VelaTrace)](https://github.com/F-Blaze/VelaTrace/releases/latest)

<p align="center">
  <img src="docs/hero.gif" alt="VelaTrace checking a small demo board in KiCad 10: finds an LED with no resistor and a capacitor value written two ways, the fix, a re-check, then routing the board" width="820">
</p>
<p align="center"><sub>Recorded on the demo board in <a href="examples/velatrace-demo">examples/velatrace-demo</a>, which has deliberately planted issues. Waiting time is cut; the route took about 10 seconds.</sub></p>

## Why I built this

I ordered boards with mistakes I had missed. Each one cost me a re-order.

So I made a button. Click **Check design** and in about a second you get a short list of things to look at, with the evidence and a suggested fix. It only reads your board. No account, no key, no network.

## What it has found

- On one open-source board: **48 capacitors** labelled "10u" that all carried the part number of a **1 µF** part.
- On another: **7 resistors** of different values sharing **one 1 k part number**.

The second kind of find needs the optional JLCPCB parts list. I have tried it on three boards so far.

## What it checks

- LEDs with no series resistor.
- I2C pull-up problems.
- Duplicated chips, 0 Ω shorts, unset values.
- Power and polarity: missing regulator, VCAP and bootstrap capacitors, reversed LEDs and capacitors, MOSFET wiring, divider voltages, LDO dropout, rail-name mismatches, unprotected power connectors.
- MCU and USB: strap/boot pins, crystal load capacitors, swapped D+/D−, missing USB-C CC resistors, two outputs driving one net.
- Footprint fit: pad count, pitch, pin order and mounting type checked against the part number (optional lookup).
- Messy part values (`100n` vs `0.1uF` vs `100nF`).
- Wrong or out-of-stock JLCPCB part numbers (optional parts list).
- Early high-speed checks (experimental, opt-in): timing differences between paired lines and missing return paths, shown as notes. Full-speed USB (12 Mbit/s) is no longer held to high-speed rules.

Some checks are marked **beta** (not yet shown to be right at least 80% of the time on fresh test boards); they show as Info notes tagged "beta", and **Setup > Hide beta checks** hides them.

Full list: [docs/behavior-and-limits.md](docs/behavior-and-limits.md#built-in-audit-checks). You can also save a shareable offline report: [docs/report.md](docs/report.md).

## Install in 3 steps

You need KiCad 10 on Windows or macOS (tested on one Apple silicon Mac). On a Mac keep KiCad's own Python: [why](docs/install.md#troubleshooting).

1. In KiCad open the **Plugin and Content Manager**, search for **VelaTrace**, click **Install**, then **Apply Pending Changes**. Without the Plugin Manager (offline, or an older KiCad index), download the file ending in `-pcm.zip` from the [latest release](https://github.com/F-Blaze/VelaTrace/releases/latest) and use **Install from File...**. (If you installed earlier with `git clone`, delete that `plugins/VelaTrace` folder first.)
2. When KiCad asks to enable the KiCad API, click **Yes**. (Missed it? **Preferences > Plugins**, tick **Enable KiCad API**.)
3. Open the PCB Editor. The first start installs about 300 MB of Python packages (about 4 minutes for me), then a VelaTrace button appears. Click it, then **Check design**.

No button? **Preferences > Plugins**, right-click VelaTrace, **Recreate Plugin Environment**. More help: [docs/install.md](docs/install.md).

## Try it safely

Open the demo board in [examples/velatrace-demo](examples/velatrace-demo) (also on the release page). It has mistakes planted on purpose. The check only reads your board, so nothing changes.

## Routing (optional)

VelaTrace also has its own router, **Vela-routing**, for small boards. Click **Route board** and you get a preview on the board, then KiCad's design check (DRC) runs on it. If you like it, click **Approve** and the copper is added in one step. One **Undo** takes it back.

How it works: [docs/VELA_ROUTING.md](docs/VELA_ROUTING.md).

Before routing, see [Details](#details) for the few settings it needs. Try it on a disposable copy first.

## Honest limits

- Some checks are marked **beta** (shown as Info notes, Setup can hide them) and the opt-in heavy checks are **experimental**: they are wrong more often than the rest.
- **KiCad 10 only**, tested on Windows and on **one** Apple silicon Mac. Intel Macs and Linux are untested.
- It is a first pass, not a design review. It won't catch every problem a reviewer would, and some findings will be wrong. Treat every result as a hint.
- No accuracy figures are published for this version.
- I built it with AI help. That is exactly why I measure it on boards it has never seen.

## Feedback

Found a wrong or missing finding? Please file an [audit false positive](https://github.com/F-Blaze/VelaTrace/issues/new?template=audit_false_positive.yml) report. Bugs and ideas are welcome too.

## Privacy

No account, no telemetry, no backend. **Check design** runs on your computer and sends nothing.

VelaTrace is not offline-only, though. It goes online for update checks (once you say yes, at most once a day), and when you click one of the optional features: AI explanations and JLCPCB parts data. If you're offline, nothing breaks. The update check just runs again the next time you open VelaTrace with a connection. Everything it contacts and sends is listed in [docs/privacy.md](docs/privacy.md).

## Other tools worth a look

- [KiCadRoutingTools](https://github.com/drandyhaas/KiCadRoutingTools): its own router, differential pairs, length matching, BGA/QFN fanout.
- [kicad-happy](https://github.com/aklofas/kicad-happy): datasheet-aware design review.
- [kicad-jlcpcb-tools](https://github.com/Bouni/kicad-jlcpcb-tools): a mature JLCPCB workflow. VelaTrace's JLCPCB part is newer and narrower.

## Contributing

Contributions, forks and bug reports are welcome. Start with [CONTRIBUTING.md](CONTRIBUTING.md) and the [good first issues](https://github.com/F-Blaze/VelaTrace/labels/good%20first%20issue). Security reports: [SECURITY.md](SECURITY.md). I maintain this alone, with no response-time guarantee.

## License

[MIT](LICENSE), including Vela-routing. **Route board** no longer runs Freerouting (GPLv3). The old Freerouting adapter and its MIT launcher `WarmRouter.java` stay in the repo for research benchmarks only and load a separately downloaded, unmodified Freerouting JAR. Whether the two form a combined work is an open question I am reviewing; this README makes no legal claim either way.

The optional JLCPCB data files carry no licence statement, and the live lookup uses an undocumented JLCPCB website endpoint. See [docs/jlcpcb.md](docs/jlcpcb.md) and [docs/bom.md](docs/bom.md).

## Details

**More docs:** [UI guide](docs/ui.md), [behavior and limits](docs/behavior-and-limits.md), [write safety](docs/write-safety.md), [JLCPCB parts](docs/jlcpcb.md), [BOM tidy-ups](docs/bom.md).

**Before routing.** Save the board and project once. Enable the **User.9** layer for previews. Set every KiCad DRC check to at least *Warning* (VelaTrace refuses to route while any is *Ignore*; KiCad's defaults ignore five). Routing needs a `kicad-cli` that matches the running editor exactly, patch version included; if it is not found, enter its path in **Setup**. It routes only placed, unrouted boards (one track width and clearance for all nets, no differential pairs, no BGA fanout) and refuses anything else. Dense boards often end as a partial route you can reject. **Approve anyway** applies a route that failed DRC, after a confirmation. DRC-clean does not mean electrically correct. Steps: [docs/install.md](docs/install.md).

**Optional AI explanations.** Bring your own key (Gemini or any OpenAI-compatible endpoint) in **Setup**. Token counts and a hard call budget are shown first; the key stays in memory. Setup values: [docs/install.md](docs/install.md).

**Accuracy.** No accuracy figures are published for this version. Earlier measurements of older versions, rated by AI agents (Claude Opus) and not by human experts, are kept as history in [docs/benchmarks](docs/benchmarks); they do not describe this version.

**JLCPCB parts list.** Opt-in download of about 181 MB (800 MB on disk), from the public data of the kicad-jlcpcb-tools project. It gives an offline table with tier, stock and price, flags mismatched LCSC numbers, writes the LCSC field to the board in one undoable step, and exports JLCPCB BOM, placement and Gerber files. It cannot edit the schematic (a KiCad 10 limit).

**Tested on** KiCad 10.0.4 and 10.0.6 on Windows, and on KiCad 10.0.9 on one Apple silicon Mac (macOS 27) with KiCad's own Python 3.9, on two boards. Intel Macs and Linux are untested. To run the UI on fake data: `pip install -e '.[dev]'` then `python -m velatrace --demo`. Tests: `python -m pytest` (no key or KiCad needed).
