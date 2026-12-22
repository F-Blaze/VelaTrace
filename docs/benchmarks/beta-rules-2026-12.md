# Beta rules on held-out boards (2026-12)

> **Update, 2026-12-22:** `decoupling.missing` is back in `BETA_RULES`. A later held-out round, on the released 0.2.0
> code, did not confirm round D's result. That round is not part of this page; its results will be published
> separately. The text below is kept as written at the time.

Question: can `decoupling.missing`, `i2c.pullup.missing`, `net.single_pin`, `pin.input_floating` and
`connector.usbc_cc_missing` leave `BETA_RULES`? The bar set before measuring: **at least 80% precision on boards
the rules were not tuned on, with at least 20 ruled findings**. Result after nine held-out measurements: **`decoupling.missing` passes in round D (92 / 107 = 86%) and leaves
beta; the other four stay beta.** Latest numbers: `pin.input_floating` 43% (round I; 67-70% in rounds E, F and H), `net.single_pin` 49% (round I; 57% in round G, 65% in round E),
`i2c.pullup.missing` 14% and `connector.usbc_cc_missing` 0 of 1 (round C).

## Method

- **Boards.** Public KiCad 6+ projects from GitHub search (pushed 2025-03 to 2026-11, not forks), shuffled with a
  fixed seed, one project per owner, excluding every repository and owner used in earlier benchmark rounds.
  Only KiCad text files were cloned; netlists were exported with `kicad-cli` 10.0.6 under a throwaway
  `KICAD_CONFIG_HOME`. Projects with fewer than 8 parts or no KiCad 6+ root schematic were skipped.
- **Two rounds, each held out from the fixes it measures.**
  - Round A: 300 boards. Measures the first set of fixes (escape-label sheets [dropped, see below], datasheet-allowed floating
    inputs, dev-board decoupling), which were found on the older seen boards only.
  - Round B: 327 different boards. Measures the second set of fixes, which were found by studying round A's
    rulings. Round A is therefore tuning data for round B's code and is not reused for its numbers.
  - Round C: 360 more boards (no owner shared with A or B). Measures the third set of fixes, found by studying
    round B's rulings. Its root schematic is the project whose sheet no other sheet uses, so a sub-sheet is no
    longer exported on its own (the cause of round B's 4 `wrong` net.single_pin rulings).
  - Round D: 360 more boards (no owner shared with A-C). Measures a fourth set of `decoupling.missing` fixes found
    from round C's rulings; only `decoupling.missing` findings were ruled.
  - Round E: the same 360 round-D boards, whose `net.single_pin` and `pin.input_floating` findings had not been
    ruled or looked at. Measures fixes to those two rules found from round C's rulings.
  - Round F: 360 more boards from an earlier search window (pushed 2023-06 to 2025-02, no owner shared with any
    earlier round). Measures `pin.input_floating` fixes found from round E's rulings; only its findings were ruled.
  - Round G: round F's 360 boards again, for `net.single_pin`, whose findings there had not been ruled. Measures
    `net.single_pin` fixes found from round E's rulings.
  - Round H: 347 more boards from a third search window (pushed 2022-01 to 2023-05, no owner shared with any
    earlier round). Measures `pin.input_floating` fixes found from round F's rulings; only its findings were ruled.
  - Round I: 350 more boards (no owner shared with any earlier round). Measures the part-facts table, built from
    the false positives of rounds E-H, on both `net.single_pin` and `pin.input_floating`. Its method differs; see
    the round I section.
- **Audit.** The light audit with experimental rules on, without PCB positions (none of the five rules uses
  them). Each round ran the code before the fixes and after them; the union of both versions' findings for the
  five rules was ruled once.
- **Rulings.** Every finding was ruled (no sampling) by blind Claude Opus reviewers, ten batches of about 30
  findings per round, grouped by board. Reviewers saw the finding text, the board's netlist and schematic files,
  and their datasheet knowledge; they did not see which code version produced a finding or any other ruling.
  Verdicts: `real` (a problem the designer would want to know about), `acceptable` (true but fine or intended),
  `wrong` (the claim is false), `unsure`.
- **Precision** = real / (real + acceptable + wrong). The 95% interval is Wilson's. "Board-weighted" averages
  each board's precision so that one board with many findings counts once. Findings are counted the way the
  tool reports them, so an I2C bus missing both pull-ups is two findings.

## Results

Code before = `106aa83`; round A after = `5aed7f1` (first fixes); round B after = `13d21c6` (both sets).

| Rule | Round A after: real / ruled | Round B before | Round B after: real / ruled (boards) | 95% CI | Board-weighted |
|---|---|---|---|---|---|
| `decoupling.missing` | 45 / 82 = 55% | 37 / 81 = 46% | 37 / 74 = **50%** (45) | 39-61% | 61% |
| `i2c.pullup.missing` | 10 / 34 = 29% (2 unsure) | 6 / 18 = 33% | 6 / 18 = **33%** (9) | 16-56% | 30% |
| `net.single_pin` | 70 / 93 = 75% | 52 / 105 = 50% | 50 / 98 = **51%** (34) | 41-61% | 50% |
| `pin.input_floating` | 56 / 66 = 85% | 26 / 70 = 37% | 25 / 67 = **37%** (32) (1 unsure) | 27-49% | 48% |
| `connector.usbc_cc_missing` | 4 / 5 | 4 / 5 | 4 / 5 (5) | - | - |

One round-B finding (an `i2c.pullup.missing` one) came back without a ruling and is left out.
`connector.usbc_cc_missing` did not change between versions, so both rounds can be pooled: 8 / 10 = 80%, 95% CI
49-94%. That is too few findings for the bar.

`pin.input_floating` fell from 85% in round A to 37% in round B. In round A one board held 24 of its 66
findings, all real; in round B one board held 19, all acceptable (unfitted LEDs). Single rounds of about 300 boards are not
stable for these rules, so the result is read as "below the bar", not as a precise rate.

What the round-B fixes changed on round B: 13 acceptable findings removed and 3 real ones lost (an nRF24
breakout's mislabelled SPI clock, which counts as documentation now that the breakout is a module, and an
expander interrupt label inside a group of six dangling labels).

**Dropped after measuring.** Both "after" columns include a first-round change that stopped reporting parts
with six or more dangling labels (on the seen boards all three such groups had been ruled acceptable). On the
held-out boards it removed 8 real groups (round A 7: label sheets whose MCU side was never wired, round B 1)
against about 9 acceptable ones, so it was taken out before submitting; those parts are reported as one
grouped note again. Recounted from the same rulings without it, `net.single_pin` is 77 / 105 = 73% on round A
(the before code) and 51 / 101 = 50% on round B; still far below the bar.

## Round C (decisive)

Code before = `106aa83`; after = `ef560cd` (all three sets of fixes). 306 findings on 119 boards, all ruled.

| Rule | Before: real / ruled | After: real / ruled (boards) | 95% CI | Board-weighted |
|---|---|---|---|---|
| `decoupling.missing` | 55 / 81 = 68% | 51 / 70 = **73%** (57) | 61-82% | 75% |
| `i2c.pullup.missing` | 2 / 16 = 12% | 2 / 14 = **14%** (7) | 4-40% | 14% |
| `net.single_pin` | 64 / 146 = 44% | 63 / 93 = **68%** (38) | 58-76% | 68% |
| `pin.input_floating` | 29 / 58 = 50% | 29 / 46 = **63%** (29) | 49-75% | 67% |
| `connector.usbc_cc_missing` | 0 / 1 | 0 / 1 | - | - |

The fixes removed 64 acceptable and 8 wrong findings and dropped 6 real ones: four `decoupling.missing` findings
on NSi6651A gate drivers that the schematic marks DNP and excluded from the board (skipped on purpose), an unused
XIAO 3V3 output whose label hinted at a 5 V pull-up mistake, and a W5500 finding that now names only pin 23
(still reported). `connector.usbc_cc_missing` over all three rounds: 8 of 11 real; too few for the bar.

## Round D: decoupling.missing

Code before = `106aa83`; after = `623a4f9` (the round-C stack plus breakout boards drawn as U parts, capacitors on
reused footprints, SDA/STDBY pins typed power, hot-swap inputs). 118 findings on 54 boards, all ruled.

| | Real / ruled | Precision | 95% CI |
|---|---|---|---|
| Before any fix | 92 / 117 | 79% | 70-85% |
| **After** | **92 / 107** | **86%** | 78-91% |
| After, board-weighted (46 boards) | - | 83% | - |
| After, without the board holding 28 findings (all real) | 64 / 79 | 81% | 71-88% |

The fixes removed 8 acceptable and 2 wrong findings and no real one. Every view is at or above 80% with far
more than 20 findings, so `decoupling.missing` leaves `BETA_RULES`; it stays an Info finding (`INFO_RULES`).
Two cautions: the 95% lower bound is below 80%, and the code before any fix already scored 79% on these boards
(round C's before score was 68%), so this round was easier than C. The remaining false positives are modules
and breakouts that still read as ICs, and symbols that type signal pins as power.

## Round E: net.single_pin and pin.input_floating

Code before = `106aa83`; after = `26a01a2` (round D's code plus Morpho/LaunchPad template headers and more
datasheet-allowed open inputs: ULN2003/TBD627xx, CP2102N RSTb, ESP32 SENSOR_VP/VN, RTL8201 TXD2/3, BTS7960 IS).
216 findings on 74 boards, all ruled.

| Rule | Before: real / ruled | After: real / ruled (boards) | 95% CI | Other views |
|---|---|---|---|---|
| `net.single_pin` | 74 / 150 = 49% | 73 / 112 = **65%** (36) | 56-73% | 57% without the board holding 21 findings |
| `pin.input_floating` | 34 / 65 = 52% | 32 / 46 = **70%** (30) | 55-81% | board-weighted 77%; 82% without the largest board |

Neither reaches 80%, so both stay beta. One reviewer marked four `pin.input_floating` rulings (open EN pins on
MPM3833C regulators) acceptable on design intent without a datasheet fact; counted as real they give 36 / 46 =
78%, still below the bar. Two broader `net.single_pin` changes (labels naming a pin's alternate function,
underscore-split template labels) were dropped before measuring because they hid real unconnected nets on
rounds A and B.

## Round F: pin.input_floating

Code before = `106aa83`; after = `e4d500f` (round E's code plus DRV8833 inputs, BQ24072/4 ITERM/TMR and ATmega48-328
ADC6/ADC7, each checked against the datasheet). 100 findings on 65 boards, all ruled.

| | Real / ruled | Precision | 95% CI |
|---|---|---|---|
| Before any fix | 57 / 97 | 59% | 49-68% |
| **After** | **57 / 81** | **70%** | 60-79% |
| After, board-weighted (51 boards) | - | 70% | - |
| After, without the board holding 21 findings | 40 / 60 | 67% | 54-77% |

The fixes removed 16 acceptable findings and no real one, but the rule stays at 70%, as in round E: the remaining
acceptable findings are spread over many part-specific datasheet allowances (internal pull-ups and pull-downs,
optional functions) that a netlist cannot show, so `pin.input_floating` stays beta.

## Round G: net.single_pin

Code before = `106aa83`; after = `ad09aaa` (round F's code plus labels repeating a whole port-style pin name and
mounting-hole nets). 188 findings on 55 boards, all ruled.

| | Before: real / ruled | After: real / ruled | After, 95% CI |
|---|---|---|---|
| All boards | 97 / 187 = 52% | 97 / 170 = **57%** | 50-64% |
| Without a board whose repository lacks a sub-sheet file (its netlist drops 48 sheets: 23 `wrong`) | 97 / 164 = 59% | 97 / 147 = 66% | 58-73% |
| Also without the board holding 36 findings (all real) | 61 / 128 = 48% | 61 / 111 = 55% | 46-64% |

The fixes removed 17 acceptable findings and no real one; the rule stays beta. Across rounds C, E and G it sits
at 55-68%: most remaining acceptable findings are labels a designer left on a spare pin on purpose, which a
netlist cannot tell from a forgotten connection without reading the sheet notes. Two further changes were tried
and dropped because they hid real findings or contradicted a tested design rule (splitting pin names at
underscores; treating every label on a Pi/Arduino header as documentation).

## Round H: pin.input_floating

Code before = `106aa83`; after = `a413e02` (round G's code plus NC/DNC pins typed input, inputs that reach a solder
jumper, part numbers found only in the footprint name, MCP2515 TXnRTS, SHT3x nRESET, SPX3819 BYP). 80 findings on
53 boards, all ruled.

| | Real / ruled | Precision | 95% CI |
|---|---|---|---|
| Before any fix | 41 / 79 | 52% | 41-63% |
| **After** | **41 / 61** | **67%** | 55-78% |
| After, board-weighted (39 boards) | - | 72% | - |

The fixes removed 17 acceptable and 2 wrong findings and no real one. Three independent rounds (E, F, H) now put
`pin.input_floating` at 67-70%; it stays beta. A blanket skip for bipolar TTL parts was tried on round F's data and
dropped because it hid unconnected 74LS573/245 enables.

## Round I: net.single_pin and pin.input_floating with part facts

The change measured: a table of datasheet facts (`src/velatrace/part_facts.py`) for pins the netlist cannot
explain, such as regulator enables that float to on, motor-driver inputs with internal pull-downs, and outputs
that some symbols type as inputs. Each entry has a datasheet source. The table was built from the
missing-part-knowledge false positives of rounds E-H. A second change makes `pin.input_floating` treat a DNP
plug-in module as fitted by hand. Code before = `2cc8f94` (round H's code); after = `adbb062`.

How round I differs from rounds A-H:

- **Exporter.** Netlists came from `kicad-cli` 7.0.11, the only version installable here, so only boards whose
  root schematic is KiCad 6/7 format (version stamp up to 20230121) were eligible.
- **Search.** Two query sets: the 2019-2021 push window gave only 21 such boards, so a second set searched code
  for KiCad 6/7 format stamps.
- **Filters.** Fixed before any finding was seen: a KiCad 6/7 root schematic, every sub-sheet file present, and
  at least 8 parts.
- **Boards.** 834 boards passed. The first 350 in the shuffled order (seed 16) were audited; the other 484 are
  kept unaudited as a reserve for a later round.
- **Reader failures.** 14 of the 350 failed the netlist reader (unannotated parts and similar) and give no
  findings, as in earlier rounds.
- **Reviewer access.** Reviewers had the netlist and the KiCad source files.

All 319 findings were ruled, in 11 batches.

| Rule | Version | Real / ruled (boards) | Precision | 95% CI | Board-weighted |
|---|---|---|---|---|---|
| `net.single_pin` | before | 129 / 262 (68) | 49% | 43-55% | 30% |
| `net.single_pin` | **after** | **129 / 262** (68) | **49%** | 43-55% | 30% |
| `pin.input_floating` | before | 24 / 57 (38) | 42% | 30-55% | 41% |
| `pin.input_floating` | **after** | **24 / 56** (38) | **43%** | 31-56% | 41% |

No finding was ruled `unsure`. Neither rule meets the bar, so both stay beta.

- **The part facts barely fired on fresh boards.** They removed one acceptable `pin.input_floating` finding and
  changed no `net.single_pin` finding. On the ruled boards of rounds A-H, where the table was built, they removed
  21 acceptable and 2 wrong `pin.input_floating` findings (239 / 305 to 239 / 287 real) and 3 `net.single_pin`
  findings, and lost no real finding. A table of named parts covers the parts it was built from and few others.
- **`pin.input_floating`.**
  - All 7 `wrong` rulings are outputs that the symbol types as inputs: FT230X CBUS, IS32LT3954 FAULTB, W6100
    XSCO, 74HC4060 Q outputs (two boards), and the DOUT of the last addressable LED in a chain (two boards).
  - The 25 acceptable rulings are spread over about 20 parts, each with its own datasheet allowance: WS2811 SET,
    TCA9800 EN, ISD1820 FT, unused ATmega ADC6/ADC7, unused MCP3008 channels, Si4684 optional I2S, and others.
  - Also acceptable: dev-board and module symbols (NodeMCU, ESP32-S3 DevKit, CY8CKIT-059, Elite-C, HC-05) whose
    pins the module itself handles, and a documentation-only sheet.
  - Without the 7 wrong rulings the rule would be 24 / 49 = 49% (36-63%), still far below 80%.
- **`net.single_pin`.**
  - No ruling was `wrong`. Of the 133 acceptable rulings, most are deliberate labels: 89 reasons mention spare,
    unused, reserved or optional pins, and 59 mention connector or header pins.
  - One board holds 35 findings, all real. Without it the rule is 94 / 227 = 41% (35-48%).
  - The board-weighted 30% means most boards' labels are mostly acceptable.

**Round H, `net.single_pin` (secondary view).** Round H ruled only `pin.input_floating`. Its 87 `net.single_pin`
findings on 30 boards were ruled now, blind, with the netlist only: round H's source files are not in the bench.
The result is 26 / 86 = 30% after (22-41%), 26 / 87 before, with no `wrong` ruling. These boards were not used to
build the part facts. Reviewers without the schematic sheets cannot read sheet notes, so this view is weaker
than a full round and is not used for the bar.

**Reading.** After each round's fixes, rounds C-I put the two rules between 43% and 70% on fresh boards, and round I is the low
end for both. Part-by-part datasheet knowledge does not close the gap to 80%. Most remaining false positives are
either a designer's intent that only the schematic sheet states (spare labels, header templates) or symbol pin
types that are wrong (outputs typed as inputs). Neither can be read from the netlist with the current approach.

## Remaining causes seen in round B

- `decoupling.missing` (24 acceptable, 13 wrong): plug-in boards the new module patterns do not name (ProMicro,
  BLE Micro Pro, LOLIN D32, LM2596/MT3608 buck modules, HLK-PM03 mains module, an OLED module); pins a symbol
  types `power_in` that are not supplies (DDR3 address pins of an Allwinner A13, PMIC switch nodes named L1-L3,
  motor-driver IPROPI current-sense outputs, an LCD contrast pin, module VDD_EXT/AVDD outputs); and placeholder or
  library-style capacitor values the STM32 VDDA check cannot read ('C', 'C_1UF_0603').
- `i2c.pullup.missing` (12 acceptable): the bus leaves through a cable or header to a sensor breakout or another
  board that carries the pull-ups, often stated only in a sheet note. Reviewers rule the same shape real on
  other boards, so the netlist alone does not separate them.
- `net.single_pin` (44 acceptable, 4 wrong): Arduino-shield and Pi-header template labels on connector pins,
  pin-name labels on every pin of an MCU or module, unused relay NC contacts, hierarchical sheets exported on
  their own, and reference drawings marked `exclude_from_board`. The 4 wrong rulings come from netlists
  exported from a root sheet that leaves other sheets of the project out (a benchmark artefact).
- `pin.input_floating` (37 acceptable, 5 wrong): 19 come from one board whose daisy-chained addressable LEDs
  are all DNP; the rule does not skip unfitted parts, which is a plain bug to fix next. The rest are inputs
  that datasheets allow open (LM386 GAIN, 555 CV, TPS61088 MODE, XU316 TRST_N), unused module functions, symbols
  placed on mechanical footprints, and AC-coupled amplifier inputs read as open (wrong).

## Next steps

Round C's fixes (DNP/off-board parts, power modules, unreadable VDDA values, template headers) came from
round B and moved every rule up on round C, but each round so far has found new false-positive families, and
single rounds of about 300 boards swing by tens of points. `decoupling.missing` is closest (73%, upper bound
82%). A rule should leave beta only after a fresh round measures it at the bar; round C's rulings are now
tuning data.

Bench files: `VelaTrace-bench/fresh15/` (manifests, worklists, blind batches, rulings, `tools/score.py`). Round
I: `boards_i/`, `MANIFEST_i.csv`, `to_rule_i.csv`, `versions_i.csv`, `batches_i/`, `rulings_i/`,
`RULING_BRIEF_I.md`, `score_stageI.md`, `tools/score_i.py`. Its unaudited reserve is in `reserve_j/` and
`MANIFEST_j_reserve.csv`. The round H `net.single_pin` view uses the `_hsp` suffix.
