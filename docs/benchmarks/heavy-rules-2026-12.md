# Heavy checks measured on held-out boards (2026-12)

**Run heavy checks** adds high-speed layout checks (`hs.*`) and footprint-fit checks (`fit.*`) to the light
audit. This page records how often they were right on boards never used to tune them, and how reliably they
ran. Code: commit a49b4ad on `feat/heavy-stable`.

## Result

No `hs.*` or `fit.*` rule reached the 80% bar, so all of them stay experimental: they are shown as Info notes
under a line that says so.

| Rule | Real | Acceptable | Wrong | n | Precision | 95% CI | Boards | Board-weighted |
|---|---|---|---|---|---|---|---|---|
| `hs.return.no_plane` | 11 | 18 | 2 | 31 | 35% | 21–53% | 18 | 25% |
| `hs.return.via` | 8 | 20 | 0 | 28 | 29% | 15–47% | 10 | 9% |
| `hs.pair.vias` | 1 | 29 | 0 | 30 | 3% | 1–17% | 11 | 9% |
| `hs.pair.skew` | 1 | 3 | 0 | 4 | 25% | 5–70% | 3 | 33% |
| `fit.pad_count` | 1 | 4 | 4 | 9 | 11% | 2–44% | 8 | 12% |
| `fit.pin_order` | 0 | 4 | 0 | 4 | 0% | 0–49% | 1 | 0% |
| `fit.pitch`, `fit.layout`, `fit.mount_type` | – | – | – | 0 | not measured | – | 0 | – |

Precision is real / (real + acceptable + wrong). Board-weighted precision averages each board's share, so one
board with many findings counts once. `fit.unverified` lists the parts that could not be checked; it claims no
defect and is not rated.

### Why each rule stays experimental
- **hs.\*:** the findings' facts were nearly always true (2 of 93 wrong), but reviewers judged most of them
  harmless for the signal actually on the line. The commonest reasons: full-speed USB (12 Mbit/s) from a chip
  the check did not recognise as full-speed only (STM32H7/G0 behind a USB switch, V-USB, PIO-USB), analog
  microphone pairs and crystal nets named like differential pairs, an NFC antenna, unused SD lines, and short
  runs on breakout boards. The board file does not say how fast a line runs, so the checks cannot tell these
  apart from a USB high-speed, HDMI or PCIe pair, where reviewers did rule them real.
- **fit.pad_count:** 4 of 9 were wrong. USB-C footprints that split each combined GND/VBUS pad into two
  halves, and XT30/XT60 footprints whose plated support legs are unnumbered, were counted differently from the
  part. One real case: shell holes left non-plated where the part needs soldered legs.
- **fit.pin_order:** 4 findings on one relay; the numbering differed from the LCSC drawing, but the KiCad
  symbol and footprint agree with each other, so the wiring is right.
- **fit.pitch / layout / mount_type:** no finding on the held-out boards; the sample of looked-up parts was small
  (see Method).

## Reliability

- 1,055 held-out boards (largest file 20.8 MB, 10 over 10 MB): no crash, no failed check, no time-limit stop.
  Checks took a median of 0.8 s per board (95th percentile 5.9 s, slowest 28 s), excluding part lookups.
- Live in KiCad 10.0.6 over the IPC API, on copies of boards with an isolated KiCad configuration:
  an 11.4 MB keyboard board took 46 s from Check design to heavy results, an 8.4 MB 6-layer board 52 s. Both
  board files were byte-identical afterwards, and with **Cached only** nothing was sent.
- Found and fixed while testing (see the branch's commits): KiCad text of more than 2,000,000 tokens was
  refused, and the copper read had a 2 s IPC timeout, so on large boards the `hs.*`/`pcb.*` checks silently
  did not run (a 15.5 MB board failed at 2 s and read in 40 s with the new 120 s limit); the heavy checks now
  stop at 120 s and say which did not finish; a failed copper read is shown as a note; part lookups ask at
  most 10 "which part is this?" questions per run (one answer covers all parts with the same value and
  footprint) instead of one per part.

## Method

- **Boards:** public KiCad projects from the bench's fresh rounds C, D and F (1,055 boards whose root schematic
  has a `.kicad_pcb` beside it). These rules were tuned only on rounds A and B (601 boards); C, D and F were
  never looked at for them before the run.
- **As the plugin sees a board:** parts, pads, nets, fields and pin names come from the `.kicad_pcb` (as the
  IPC read gives them), copper from the same file, and the schematic comparison from the exported netlist.
- **Part lookups:** EasyEDA started answering HTTP 403 to sustained lookups, so the fit checks used the parts
  looked up before that (130 parts with pad data) plus 15 held-out boards looked up at 1 request per second
  before the 403s returned. This is the main limit on the fit sample.
- **Rulings:** 106 findings (fit.unverified excluded), shuffled into 5 batches, each ruled by a separate
  reviewer model (Claude Opus) that saw only the findings, the board files and read-only tools printing the raw
  routed geometry and the footprint-vs-part pad tables. It did not see the code or other rulings.
  Verdicts: real, acceptable (true but harmless), wrong (the claim is false), unsure (none used).
- Bench files (private): `VelaTrace-bench/heavy16/` (to_rule.csv, batches/, rulings/, RULING_BRIEF_H16.md,
  tools/score16.py).

A later round needs new boards: rounds C, D and F are now tuning data for these rules.
