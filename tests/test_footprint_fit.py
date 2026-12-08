"""Footprint fit: EasyEDA pad parser, pad-set comparison, IPC pad offsets and the seeded bench board."""
from dataclasses import replace
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from velatrace.easyeda import MAX_PADS, RealPad, RealPart, parse_component
from velatrace.findings import Severity
from velatrace.footprint_fit import compare, fit3_generic_header, fit_candidates, kicad_pads
from velatrace.ipc import KiCadReader
from velatrace.models import Component, DesignSnapshot, Pin

FIXTURES = Path(__file__).parent / "fixtures" / "fit"
BENCH = Path(os.environ.get("VELATRACE_BENCH", Path.home() / "Documents" / "VelaTrace-bench"))


def load(code):
    return json.loads((FIXTURES / f"{code}.json").read_text(encoding="utf-8"))


def real(code):
    return parse_component(load(code))


def rules(pads, part, ref="U1"):
    return [item.rule for item in compare(ref, pads, part)]


def row(count, pitch=2.54, tht=True):
    return [(str(i + 1), pitch * i, 0.0, tht) for i in range(count)]


# KiCad PinHeader_2x03_P2.54mm_Vertical: odd pins left, even pins right, pin 1 at the origin.
HEADER_2X3 = [(str(i + 1), 2.54 * (i % 2), 2.54 * (i // 2), True) for i in range(6)]


def soic(pins=8, pitch=1.27, tht=False, row=2.475):
    """KiCad SOIC-8_3.9x4.9mm_P1.27mm (pins=14: SOIC-14_3.9x8.7mm): pins down the left, then up the right."""
    side = pins // 2
    half = pitch * (side - 1) / 2
    return ([(str(i + 1), -row, -half + pitch * i, tht) for i in range(side)]
            + [(str(i + side + 1), row, half - pitch * i, tht) for i in range(side)])


def soic8(pitch=1.27, tht=False):
    return soic(8, pitch, tht)


def two_pads(half):
    """A 2-pad footprint (diode, buzzer) with its pad centres half apart from the origin."""
    return [("1", -half, 0.0, False), ("2", half, 0.0, False)]


# KiCad library pads of the megadesk parts (footprint frame), as read from the bench board.
TO252_2 = [("1", -5.04, -2.28, False), ("3", -5.04, 2.28, False), ("2", 1.26, 0.0, False)] + [
    ("2", x, y, False) for x in (-0.415, 2.935) for y in (-1.525, 1.525)]     # split tab, one number
SOT89_3 = [("1", -1.95, -1.5, False), ("2", -1.863, 0.0, False), ("3", -1.95, 1.5, False)]  # pad 2: custom tab
FFC_10 = [(str(i + 1), -4.5 + i, 0.0, False) for i in range(10)]           # F1004-H-10-20G-R pins
FFC_MOUNT = [("0", -7.0, 3.1, False), ("0", 7.0, 3.1, False)]


def spacing(pads):
    """Smallest distance between two pads, rounded to 0.001 mm."""
    return round(min(math.dist((a.x_mm, a.y_mm), (b.x_mm, b.y_mm))
                     for i, a in enumerate(pads) for b in pads[i + 1:]), 3)


# ---- parser ----

def test_parser_reads_pads_in_mm_from_the_origin():
    header = real("C65114")
    assert (header.lcsc, header.title, header.source) == ("C65114", "Header-Male-2.54_2x3", "easyeda")
    assert header.package == "HDR-TH_6P-P2.54-V-M-R2-C3-S2.54-1"
    assert len(header.pads) == 6 and spacing(header.pads) == 2.54 and all(p.through_hole for p in header.pads)
    pin1 = next(p for p in header.pads if p.number == "1")
    assert (pin1.x_mm, pin1.y_mm) == (-2.54, 1.27)
    soic = real("C7593")
    assert len(soic.pads) == 8 and spacing(soic.pads) == 1.27 and not any(p.through_hole for p in soic.pads)
    assert len(real("C124378").pads) == 4 and spacing(real("C124378").pads) == 2.54
    qfn = real("C2040")
    assert len(qfn.pads) == 57 and spacing(qfn.pads) == 0.4 and not any(p.through_hole for p in qfn.pads)
    areas = {p.number: p.area_mm2 for p in real("C16106").pads}    # SOT-89: the tab is 10 x a pin
    assert areas["1"] == areas["3"] == pytest.approx(1.06, abs=0.01) and areas["2"] == pytest.approx(10.2, abs=0.1)


def test_malformed_pad_records_are_ignored():
    data = load("C7593")
    good = data["result"]["packageDetail"]["dataStr"]["shape"]
    junk = ["PAD~RECT~nan~0~1~1~1~~9~0", "PAD~RECT~inf~0~1~1~1~~9~0", "PAD~RECT~1e300~0~1~1~1~~9~0",
            "PAD~RECT~x~0~1~1~1~~9~0", "PAD~RECT~0~0~1~1~1~~~0", "PAD~RECT~0~0", "PAD", "PAD~", 7, None,
            ["PAD"], "TRACK~1~2", "PAD~RECT~0~0~1~1~1~~9~-nan"]
    data["result"]["packageDetail"]["dataStr"]["shape"] = good + junk
    assert parse_component(data) == real("C7593")


def test_unusable_responses_give_none():
    assert parse_component({}) is None and parse_component({"result": 5}) is None
    assert parse_component({"result": {"packageDetail": {"dataStr": {"head": {}, "shape": []}}}}) is None
    for broken in ({"x": "a", "y": 0}, {"x": float("nan"), "y": 0}, None):
        data = load("C7593")
        data["result"]["packageDetail"]["dataStr"]["head"] = broken
        assert parse_component(data) is None
    data = load("C7593")
    data["result"]["packageDetail"]["dataStr"]["shape"] = ["TRACK~1"]
    assert parse_component(data) is None
    data["result"]["packageDetail"]["dataStr"]["shape"] = ["PAD~RECT~0~0~1~1~1~~1~0"] * (MAX_PADS + 1)
    assert parse_component(data) is None


# ---- comparison ----

def test_mic_case_two_rows_of_three_on_a_row_of_six():
    found = compare("MK1", row(6), real("C65114"))
    assert [item.rule for item in found] == ["fit.layout"]
    assert found[0].refs == ("MK1",) and "1 × 6" in found[0].title and "2 × 3" in found[0].title


def test_right_header_footprint_has_no_findings():
    assert compare("J1", HEADER_2X3, real("C65114")) == []


def test_soic_matches_in_any_orientation():
    assert rules(soic8(), real("C7593")) == []     # the part is the library footprint turned 90 degrees
    part = real("C7593")
    mirrored = replace(part, pads=tuple(replace(p, x_mm=-p.x_mm, y_mm=-p.y_mm) for p in part.pads))
    assert rules(soic8(), mirrored) == []


def test_every_fixture_fits_itself_turned_but_not_mirrored():
    for code in ("C65114", "C7593", "C2040", "C124378", "C614879", "C152207"):
        part = real(code)
        turned = [(p.number, -p.y_mm, p.x_mm, p.through_hole) for p in part.pads]
        mirrored = [(p.number, -p.x_mm, p.y_mm, p.through_hole) for p in part.pads]
        assert rules(turned, part) == [], code
        # A mirror-image pinout is wrong, except for a single row where a mirror equals a turn.
        assert rules(mirrored, part) == ([] if code == "C124378" else ["fit.pin_order"]), code


def test_swapped_pin_numbers_are_a_pin_order_warning():
    pads = [("8" if n == "1" else "1" if n == "8" else n, x, y, t) for n, x, y, t in soic8()]
    (finding,) = compare("U1", pads, real("C7593"))
    assert (finding.rule, finding.severity) == ("fit.pin_order", Severity.WARNING)
    assert "pad 1" in finding.evidence and "pin 8" in finding.evidence


def test_mount_type_count_and_pitch():
    assert rules(soic8(tht=True), real("C7593")) == ["fit.mount_type"]
    assert rules(soic8()[:7], real("C7593")) == ["fit.pad_count"]
    (finding,) = compare("U1", soic8(pitch=1.0), real("C7593"))
    assert finding.rule == "fit.pitch" and "1.00 mm" in finding.evidence and "1.27 mm" in finding.evidence


def test_only_the_most_fundamental_mismatch_is_reported():
    # Wrong count, wrong mounting, wrong layout and wrong numbers at once: count wins.
    assert rules(row(5, tht=False), real("C65114")) == ["fit.pad_count"]
    assert rules(row(6, tht=False), real("C65114")) == ["fit.mount_type"]


def test_shared_numbers_count_once_and_unnumbered_pads_are_left_out():
    qfn = real("C2040")
    thermal = [(p.number, p.x_mm, p.y_mm, False) for p in qfn.pads]
    ep = next(p for p in thermal if p[0] == "57")
    vias = [("57", ep[1] + dx, ep[2] + dy, False) for dx in (-1, 1) for dy in (-1, 1)]
    assert rules(thermal + vias, qfn) == []
    assert rules(thermal + [("", 9.0, 9.0, True)], qfn) == []


def test_package_only_part_checks_count_and_mount_type_and_says_so():
    part = RealPart("C9", "Header 6P", "", pin_count=6, through_hole=True)
    (finding,) = compare("J1", row(4), part)
    assert finding.rule == "fit.pad_count" and "could not" not in finding.evidence
    assert "not available" in finding.evidence
    assert rules(row(6, tht=False), part) == ["fit.mount_type"]
    assert rules(row(6), part) == [] and rules(HEADER_2X3, part) == []   # layout is not claimed


# ---- library differences that are not wrong parts (megadesk, LCSC parts captured 2026-10-21) ----

def test_row_spacing_may_differ_but_pin_pitch_may_not():
    # Same packages, other land patterns: rows 4.95 mm apart in KiCad, 5.60 / 5.41 mm at LCSC.
    assert rules(soic(14), real("C614879")) == [] and rules(soic8(), real("C152207")) == []
    # Two-pad parts: the pad spacing is the land pattern (SOD-123F 2.8 vs 3.3 mm, buzzer 8.7 vs 8.0 mm).
    assert rules(two_pads(1.4), real("C353288")) == [] and rules(two_pads(4.35), real("C391035")) == []
    # A different package still differs: narrow SOIC on a wide-SOIC land pattern (rows 9.3 mm apart),
    # SOD-123F on SOD-323 pads (2.1 mm), the buzzer on pads 11 mm apart, and a 1.2 mm pitch.
    assert rules(soic(8, row=4.65), real("C152207")) == ["fit.pitch"]
    assert rules(two_pads(1.05), real("C353288")) == ["fit.pitch"]
    assert rules(two_pads(5.5), real("C391035")) == ["fit.pitch"]
    (finding,) = compare("U3", soic(14, pitch=1.2), real("C614879"))
    assert finding.rule == "fit.pitch" and "0.15 mm along a row" in finding.evidence


def test_tab_pad_is_left_out_of_layout_and_positions():
    assert rules(SOT89_3, real("C16106")) == []     # KiCad anchors the tab by the pins, LCSC mid-tab
    assert rules(TO252_2, real("C116325")) == []
    # A DPAK footprint that numbers its tab 3 (leads 1, 2) against a part whose tab is 2: the leads are compared
    # as leads, not a lead against the tab (round 11, HSU30N20 C42376812 on TO-252-3).
    part = RealPart("C42376812", "HSU30N20", "TO-252-2", (RealPad("2", -3.424, 0.0, False, 35.96, "D"),
                    RealPad("3", 3.424, -2.286, False, 4.2, "S"), RealPad("1", 3.424, 2.286, False, 4.2, "G")), "easyeda")
    dpak = [("1", -4.05, -2.286, False, (2.6, 1.06)), ("2", -4.05, 2.286, False, (2.6, 1.06)),
            ("3", 2.5, 0.0, False, (5.7, 5.632))]
    assert compare("Q1", dpak, part) == []
    # SOT-23 pads (1 and 2 on one side, 3 opposite) are still not a SOT-89.
    sot23 = [("1", -0.9375, -0.95, False), ("2", -0.9375, 0.95, False), ("3", 0.9375, 0.0, False)]
    assert rules(sot23, real("C16106")) == ["fit.pitch"]     # three pads: caught by position, not row count
    # The tab still counts: a SOT-89 footprint without it has too few pads.
    assert rules(SOT89_3[::2], real("C16106")) == ["fit.pad_count"]


def test_mounting_pads_are_left_out_on_both_sides():
    part = real("C668117")             # 10 pins, mounting tabs numbered 11 and 12
    assert rules(FFC_10 + FFC_MOUNT, part) == []
    assert rules(FFC_10 + [("MP", x, y, t) for _, x, y, t in FFC_MOUNT], part) == []
    assert rules(FFC_10 + [("", x, y, t) for _, x, y, t in FFC_MOUNT], part) == []
    # Without mounting pads in the footprint the tabs have nowhere to go.
    assert rules(FFC_10, part) == ["fit.pad_count"]
    # Small extra pins are never taken for mounting pads: 9 pins + mounting pads vs the 10-pin part.
    assert rules(FFC_10[:9] + FFC_MOUNT, part) == ["fit.pad_count"]
    # An exposed pad is matched by number, not dropped: a QFN footprint without it has too few pads.
    qfn = real("C2040")
    assert rules([(p.number, p.x_mm, p.y_mm, False) for p in qfn.pads if p.number != "57"], qfn) == ["fit.pad_count"]


# ---- holdout3 boards (round 3, 2026-10-23; SEEN data now): KiCad pads from the board, LCSC pads as cached ----

def cached(code, title, pads):
    """A part as the cache stores it: [number, x, y, through_hole, area] per pad."""
    from velatrace.part_lookup import _from_row
    return _from_row(code, {"title": title, "package": "", "pads": pads})


USB_C_ROW = {"A1": -3.25, "B12": -3.25, "A4": -2.45, "B9": -2.45, "B8": -1.75, "A5": -1.25, "B7": -0.75,
             "A6": -0.25, "A7": 0.25, "B6": 0.75, "A8": 1.25, "B5": 1.75, "A9": 2.45, "B4": 2.45, "A12": 3.25, "B1": 3.25}
HRO_TYPE_C_31 = ([(n, x, -4.045, False) for n, x in USB_C_ROW.items()]       # A1/B12 etc. stacked
                 + [("SH", x, y, True) for x in (-4.32, 4.32) for y in (-3.13, 1.05)])
C165948 = cached("C165948", "TYPE-C-31-M-12", [
    [n, x, -2.4741, False, 0.78 if len(n) > 3 else 0.39] for n, x in (
        ("A1B12", -3.2), ("A4B9", -2.4), ("B8", -1.75), ("A5", -1.25), ("B7", -0.75), ("A6", -0.25),
        ("A7", 0.25), ("B6", 0.75), ("A8", 1.25), ("B5", 1.75), ("B4A9", 2.4), ("B1A12", 3.2))]
    + [[n, x, y, True, 2.3] for n, x, y in (("1", 4.3251, -1.7057), ("2", 4.3251, 2.4741),
                                           ("3", -4.3251, 2.4741), ("4", -4.3251, -1.7057))])


def jst(pins, mp, part_pins, part_mp, area=(0.93, 2.16)):
    """2-pin JST with 2 mounting pads: KiCad pads 1, 2, MP, MP and the LCSC part's 1-4."""
    return ([("1", -1 * pins[0], pins[1], False), ("2", pins[0], pins[1], False)]
            + [("MP", x * mp[0], mp[1], False) for x in (-1, 1)],
            cached("C1", "JST", [["1", -part_pins[0], part_pins[1], False, area[0]],
                                 ["2", part_pins[0], part_pins[1], False, area[0]],
                                 ["3", part_mp[0], part_mp[1], False, area[1]],
                                 ["4", -part_mp[0], part_mp[1], False, area[1]]]))


def test_mounting_and_shield_pads_count_on_both_sides():
    assert rules(HRO_TYPE_C_31, C165948, "J2") == []                     # H005: 16 + 4 SH vs A1B12 ... + shell 1-4
    assert rules([p for p in HRO_TYPE_C_31 if p[0] != "SH"], C165948) == ["fit.pad_count"]
    cases = [jst((0.5, -2.0), (1.8, 1.875), (0.5, -1.9375), (1.8, 1.9375)),     # H009 SM02B-SRSS-TB
             jst((1.0, -2.85), (3.35, 2.9), (1.0, -2.9251), (3.35, 2.9251), (3.8, 5.1)),   # H013/H014 S2B-PH-SM4
             jst((1.0, 0.5), (3.4, -1.75), (-1.0, -1.1565), (-3.35, 1.1565), (6.0, 6.12))]  # H017 B2B-PH-SM4, turned
    for pads, part in cases:
        assert rules(pads, part) == []
        assert rules(pads[:2], part) == ["fit.pad_count"]               # tabs with nowhere to go


def test_repeated_pad_numbers_are_separate_legs():
    # H018/H019: SW_Push_1P1T_NO_CK_KSC6xxJ numbers its 4 legs 1, 1, 2, 2; the TS-1187A has 1-4.
    ksc6 = [(n, x, y, False) for n, y in (("1", -2.0), ("2", 2.0)) for x in (-2.9, 2.9)]
    ts1187a = cached("C318884", "TS-1187A-B-A-B", [[str(i + 1), x, y, False, 0.75]
                                                  for i, (y, x) in enumerate((y, x) for y in (-1.85, 1.85) for x in (-3.0, 3.0))])
    assert rules(ksc6, ts1187a, "SW1") == [] and compare("SW1", ksc6, ts1187a, {"1": "NRST", "2": "GND"}) == []
    assert rules(ksc6[::2], ts1187a) == ["fit.pad_count"]


K3_1270 = [("1", -1.875, -1.0, False), ("2", -1.875, 1.0, False), ("3", -1.875, 3.0, False),
           ("4", 1.875, -3.15, True), ("5", 1.875, 3.15, True)]
C145857 = cached("C145857", "K3-1270S-F2", [["3", -1.6125, -1.0011, False, 2.25], ["2", -1.6125, 1.0004, False, 2.25],
                                           ["1", -1.6123, 3.0004, False, 2.25], ["4", 1.6125, 3.151, True, 1.96],
                                           ["5", 1.6125, -3.151, True, 1.96]])


def test_rows_a_hair_apart_are_not_a_layout_difference():
    # H015/H016: posts at 3.15 mm next to a pin at 3.0 mm cluster as one row in KiCad, two at LCSC.
    nets = {"1": "Net-(BOOT0-Pad1)", "2": "+3.3V", "3": "Net-(U16-BOOT0)",
            "4": "unconnected-(BOOT0-Pad4)", "5": "unconnected-(BOOT0-Pad5)"}
    # Pins 1 and 3 do swap, but on this SPDT slide switch that only flips the positions: no layout or pin-order finding.
    assert compare("BOOT0", K3_1270, C145857, nets) == []
    assert rules(row(5, tht=False), C145857) == ["fit.layout"]                     # a real layout difference still is one


def header_2x9():
    """PinSocket_2x09 (odd pins at x 0, even at -2.54) and the PM254-2-09 part, whose rows are the mirror image."""
    pads = [(str(i + 1), -2.54 * (i % 2), 2.54 * (i // 2), True) for i in range(18)]
    part = cached("C2897429", "PM254-2-09-W-8.5", [[str(i + 1), -10.16 + 2.54 * (i // 2), 1.27 if i % 2 == 0 else -1.27,
                                                    True, 2.89] for i in range(18)])
    return pads, part


def test_mirrored_pinout_that_joins_the_same_nets_is_harmless():
    pads, part = header_2x9()
    paired = {str(i + 1): f"N{i // 2}" for i in range(18)}               # H001/H002: P8, P10 wire 2k-1 with 2k
    assert rules(pads, part) == ["fit.pin_order"]                       # nets unknown: still a mirror image
    assert compare("P8", pads, part, paired) == []
    paired["1"] = "unconnected-(P8-Pin_1-Pad1)"
    assert compare("P8", pads, part, paired) == []                      # pin 1 unconnected: swapping it changes nothing
    paired["1"] = "N9"
    assert [f.rule for f in compare("P8", pads, part, paired)] == ["fit.pin_order"]
    # A real mirror-image pinout on distinct nets is still caught.
    soic_part = real("C7593")
    mirrored = [(p.number, -p.x_mm, p.y_mm, p.through_hole) for p in soic_part.pads]
    assert [f.rule for f in compare("U1", mirrored, soic_part, {str(n): f"N{n}" for n in range(1, 9)})] == ["fit.pin_order"]


def test_mirrored_pot_with_an_unconnected_end_pin_is_harmless():
    # A trimmer wired as a rheostat leaves pin 1 open; the part numbers its legs the other way round.
    pot = cached("C1", "TRIMMER", [["3", 0.0, 0.0, True, 2.0], ["2", 2.54, -2.0, True, 2.0], ["1", 5.08, 0.0, True, 2.0]])
    pads = [("1", 0.0, 0.0, True), ("2", 2.54, -2.0, True), ("3", 5.08, 0.0, True)]
    assert [f.rule for f in compare("RV1", pads, pot, {"1": "", "2": "W", "3": "B"})] == []
    assert [f.rule for f in compare("RV1", pads, pot, {"1": "unconnected-(RV1-Pad1)", "2": "W", "3": "B"})] == []
    assert [f.rule for f in compare("RV1", pads, pot, {"1": "A", "2": "W", "3": "B"})] == ["fit.pin_order"]


def test_sot23_land_pattern_and_tab_names_are_not_misfits():
    sot23 = [("1", -0.9375, -0.95, False), ("2", -0.9375, 0.95, False), ("3", 0.9375, 0.0, False)]
    bss138 = cached("C52895", "BSS138", [["1", 1.2351, 0.95, False, 0.642], ["2", 1.2351, -0.95, False, 0.642],
                                         ["3", -1.2351, 0.0, False, 0.642]])
    assert rules(sot23, bss138, "Q2") == []                              # H010-H012: rows 1.875 vs 2.47 mm
    # H004: KiCad TO-263-2 calls the tab 2, LCSC 4. A real 1/3 swap is still a swap.
    to263 = [("1", -7.65, -2.54, False), ("2", 1.5, 0.0, False), ("3", -7.65, 2.54, False)]
    lm317 = cached("C12848", "LM317D2TR4G", [["4", 0.0, -4.7564, False, 87.9], ["1", -2.54, 4.7564, False, 7.6],
                                             ["3", 2.54, 4.7564, False, 7.6]])
    assert rules(to263, lm317, "U7") == []
    assert rules([({"1": "3", "3": "1"}.get(n, n), x, y, t) for n, x, y, t in to263], lm317) == ["fit.pin_order"]


def test_bottom_side_pads_must_be_read_unmirrored():
    # H007: U3 (RSM0032A, B.Cu). The board file stores a bottom footprint's pads mirrored; read as
    # IPC gives them (x negated) the footprint fits, read raw it looks like a mirror image.
    library = ([(str(1 + i), -2.0575, -1.4 + 0.4 * i) for i in range(8)] + [(str(9 + i), -1.4 + 0.4 * i, 2.0574) for i in range(8)]
               + [(str(17 + i), 2.0573, 1.4 - 0.4 * i) for i in range(8)] + [(str(25 + i), 1.4 - 0.4 * i, -2.0574) for i in range(8)])
    part = cached("C179743", "BQ40Z50RSMR-R1", [[n, x, y, False, 0.17] for n, x, y in library] + [["33", 0.0, 0.0, False, 1.96]])
    stored = [(n, x, -y, False) for n, x, y in library] + [("33", 0.0, 0.0, True), ("33", 0.0, 0.0, False)]
    assert [f.title for f in compare("U3", stored, part)] == ["U3 footprint is a mirror image of C179743 BQ40Z50RSMR-R1"]
    assert rules([(n, -x, y, t) for n, x, y, t in stored], part) == []


def test_cached_rows_with_and_without_pad_area():
    from velatrace.part_lookup import _from_row, _row
    part = real("C16106")
    assert _from_row("C16106", _row(part, "2026-10-21T00:00:00Z")) == part
    old = {"title": "T", "package": "P", "pads": [["1", 0.0, 0.0, False], ["2", 1.0, 0.0, False]]}
    assert [p.area_mm2 for p in _from_row("C1", old).pads] == [0.0, 0.0]


# ---- parts to look up ----

def test_fit_candidates_skip_passives_and_parts_without_pads():
    def comp(ref, footprint="Package_SO:SOIC-8", value="X", offset=(0.0, 0.0), number="1"):
        return Component(ref, value, footprint, (Pin(number, "N", offset_mm=offset),))
    snapshot = DesignSnapshot((comp("U1"), comp("R1", "Resistor_SMD:R_0402"), comp("C1", "Capacitor_SMD:C_0402"),
                               comp("L1", "Inductor_SMD:L_0805"), comp("FB1", "Inductor_SMD:L_0603"),
                               comp("U2", ""), comp("U3", number=""), comp("U4", offset=None),
                               comp("J1", "Connector_PinHeader_2.54mm:PinHeader_1x01_P2.54mm_Vertical")), "fixture")
    assert [item.reference for item in fit_candidates(snapshot)] == ["U1", "J1"]
    assert kicad_pads(snapshot.components[0]) == [("1", 0.0, 0.0, None)]


# ---- pad areas ----

def fit_part(*pads):
    """A RealPart from (number, x, y, area) records."""
    return RealPart("C1", "Part", "PKG", tuple(RealPad(n, x, y, False, area) for n, x, y, area in pads))


def fit_sized(pads, size):
    """KiCad pads (number, x, y, tht) with one (width, height) each."""
    return [(n, x, y, t, size) for n, x, y, t in pads]


# KiCad TDSON-8-1 (5 x 6 power SON): pins 1-4 down the left, one merged drain pad "5".
FIT_SON_PINS = [(str(i + 1), -2.9, -1.905 + 1.27 * i) for i in range(4)]
FIT_SON = ([(n, x, y, False, (0.85, 0.5)) for n, x, y in FIT_SON_PINS] + [("5", 1.05, 0.0, False, (4.55, 4.41))])
FIT_SON_PART = fit_part(*[(n, x, y, 0.5) for n, x, y in FIT_SON_PINS],
                        *[(str(5 + i), 2.9, -1.905 + 1.27 * i, 0.5) for i in range(4)], ("9", 0.5, 0.0, 18.0))


def test_part_pads_inside_one_merged_footprint_pad_are_not_a_pad_count_finding():
    assert rules([p[:4] for p in FIT_SON], FIT_SON_PART) == ["fit.pad_count"]    # sizes unknown: as before
    assert rules(FIT_SON, FIT_SON_PART) == []
    # A drain pad too small to reach the drain pins: not a merged pad.
    assert rules(FIT_SON[:4] + [("5", 1.05, 0.0, False, (1.0, 1.0))], FIT_SON_PART) == ["fit.pad_count"]


def test_seven_pad_part_on_a_three_pad_footprint_is_still_a_pad_count_finding():
    three = fit_sized([("1", -2.25, 0.0, False), ("2", 0.75, 0.0, False), ("3", 2.25, 0.0, False)], (0.7, 1.1))
    part = fit_part(("1", -2.25, 0.0, 1.0), ("2", 0.75, 0.0, 1.0), ("3", 2.25, 0.0, 1.0),
                    *[(str(4 + i), x, y, 1.0) for i, (x, y) in enumerate([(-3.8, 2), (3.8, 2), (-3.8, -2), (3.8, -2)])])
    assert rules(three, part) == ["fit.pad_count"]


def test_mounting_pads_sharing_a_number_are_counted_one_by_one():
    """A tact switch's four "MP" pads, two on each side less than 2.5 mm apart, are four pads."""
    mount = [("MP", x, y, False, (1.0, 0.7)) for x in (-3.8, 3.8) for y in (-0.65, 1.55)]
    pins = [("1", -2.2, -1.43, False, (0.6, 1.1)), ("2", 0.75, -1.43, False, (0.7, 1.1)), ("3", 2.25, -1.43, False, (0.7, 1.1))]
    part = fit_part(("1", -2.25, -1.49, 1.8), ("2", 0.75, -1.49, 1.8), ("3", 2.25, -1.49, 1.8),
                    ("4", 3.8, -0.78, 1.0), ("5", 3.8, 1.49, 1.0), ("6", -3.8, 1.49, 1.0), ("7", -3.8, -0.78, 1.0))
    assert rules(pins + mount, part) == []
    assert rules(pins + mount[:2], part) == ["fit.pad_count"]                    # no mounting pads on one side


def test_longer_toes_that_still_land_on_the_footprint_pads_are_not_a_pitch_finding():
    """SOD-123F pads (centres 1.4 mm out, 1.1 mm wide) for a SOD-123FL part (centres 1.735 out)."""
    pads = fit_sized(two_pads(1.4), (1.1, 1.1))
    assert rules(two_pads(1.4), fit_part(("1", -1.735, 0.0, 1.4), ("2", 1.735, 0.0, 1.4))) == ["fit.pitch"]
    assert rules(pads, fit_part(("1", -1.735, 0.0, 1.4), ("2", 1.735, 0.0, 1.4))) == []
    assert rules(pads, fit_part(("1", -2.5, 0.0, 1.4), ("2", 2.5, 0.0, 1.4))) == ["fit.pitch"]     # SMA: off the pads


def test_mic_case_is_still_a_layout_finding_with_pad_sizes():
    assert rules(fit_sized(row(6), (1.7, 1.7)), real("C65114")) == ["fit.layout"]


# ---- pin order of paired pads ----

FIT_TACT = [("1", -2.1, -1.07, False), ("2", -2.1, 1.07, False), ("3", 2.1, -1.07, False), ("4", 2.1, 1.07, False)]
FIT_TACT_PART = fit_part(("1", -2.1, -1.07, 0.7), ("2", 2.1, -1.07, 0.7), ("3", -2.1, 1.07, 0.7), ("4", 2.1, 1.07, 0.7))


def test_four_pads_on_two_nets_two_each_are_not_a_pin_order_finding():
    assert rules(FIT_TACT, FIT_TACT_PART) == ["fit.pin_order"]
    pairs = {"1": "SIG", "2": "GND", "3": "SIG", "4": "GND"}
    assert compare("SW1", FIT_TACT, FIT_TACT_PART, pairs) == []
    # Distinct nets, or an unconnected pair: the numbering matters.
    assert [f.rule for f in compare("SW1", FIT_TACT, FIT_TACT_PART, {"1": "A", "2": "B", "3": "C", "4": "D"})] == ["fit.pin_order"]
    assert [f.rule for f in compare("SW1", FIT_TACT, FIT_TACT_PART, {"1": "A", "2": "A", "3": "B", "4": "C"})] == ["fit.pin_order"]


def test_spdt_switch_with_its_throws_swapped_is_not_a_pin_order_finding():
    pads = [("1", -2.0, 0.0, False), ("2", 0.0, 0.0, False), ("3", 2.0, 0.0, False), ("4", -3.5, 1.6, False)]
    part = fit_part(("1", 2.0, 0.0, 0.7), ("2", 0.0, 0.0, 0.7), ("3", -2.0, 0.0, 0.7), ("4", -3.5, 1.6, 0.7))
    nets = {"1": "/BAT", "2": "/VSYS", "3": "/OFF", "4": "GND"}
    assert compare("PWR1", pads, part, nets) == []
    assert [f.rule for f in compare("J3", pads, part, nets)] == ["fit.pin_order"]  # not a switch: numbering matters


def test_numbering_differs_but_every_pad_has_the_right_function_is_not_a_pin_order_finding():
    # WS2812B-2020 (LCSC C52917434: 1 DO, 2 GND, 3 DI, 4 VDD) on a footprint numbered like the
    # 5050 symbol (1 VDD, 2 DOUT, 3 VSS, 4 DIN) and drawn by function, as on a real board.
    part = real("C52917434")
    assert [(p.number, p.name) for p in sorted(part.pads, key=lambda p: p.number)] == [
        ("1", "DO"), ("2", "GND"), ("3", "DI"), ("4", "VDD")]
    pads = [("1", 0.745, -0.66, False), ("2", 2.575, -0.66, False), ("3", 2.575, -1.76, False), ("4", 0.745, -1.76, False)]
    nets = {"1": "+5V", "2": "/D1", "3": "GND", "4": "/D0"}
    assert [f.rule for f in compare("D1", pads, part, nets)] == ["fit.pin_order"]          # no names: numbers only
    names = {"1": "VDD", "2": "DOUT", "3": "VSS", "4": "DIN"}
    assert compare("D1", pads, part, nets, names=names) == []
    swapped = {"1": "VDD", "2": "DIN", "3": "VSS", "4": "DOUT"}                              # data in/out reversed
    assert [f.rule for f in compare("D1", pads, part, nets, names=swapped)] == ["fit.pin_order"]


# ---- IPC offsets ----

def _reader_snapshot(angle, layer, pads):
    from kipy.board_types import FootprintInstance, Pad
    from kipy.geometry import Angle, Vector2
    fp = FootprintInstance()
    fp.position = Vector2.from_xy(10_000_000, 20_000_000)
    fp.orientation = Angle.from_degrees(angle)
    fp.layer = layer
    fp.reference_field.text.value = "J3"
    for number, x, y, drill in pads:
        pad = Pad()
        pad.number = number
        pad.position = Vector2.from_xy(round(x * 1e6), round(y * 1e6))
        pad.padstack.drill.diameter = Vector2.from_xy(round(drill * 1e6), round(drill * 1e6))
        fp.definition.add_item(pad)
    board = SimpleNamespace(get_footprints=lambda: [fp], get_enabled_layers=lambda: [], name="")
    client = SimpleNamespace(get_version=lambda: SimpleNamespace(major=10, minor=0, patch=6),
                             get_board=lambda: board)
    return KiCadReader(client).read_board()


def test_ipc_pad_offsets_undo_footprint_rotation_and_side():
    from kipy.proto.board.board_types_pb2 import BoardLayer
    # Footprint at (10, 20) turned 90: a pad 2.54 below the origin in its own frame sits 2.54 to the right.
    pads = [("1", 10, 20, 1.0), ("2", 12.54, 20, 0.0), ("", 10, 22.54, 0.0)]
    pins = _reader_snapshot(90, BoardLayer.BL_F_Cu, pads).components[0].pins
    assert [pin.position_mm for pin in pins][1] == pytest.approx((12.54, 20))
    assert pins[0].offset_mm == pytest.approx((0, 0)) and pins[1].offset_mm == pytest.approx((0, 2.54))
    assert [pin.through_hole for pin in pins] == [True, False, False]
    # Back side: the library frame is mirrored left-right.
    back = _reader_snapshot(0, BoardLayer.BL_B_Cu, [("1", 12.54, 20, 0.0)]).components[0].pins[0]
    assert back.offset_mm == pytest.approx((-2.54, 0))
    # An unnumbered pad is passed on too: compare() counts it as a mounting pad.
    assert kicad_pads(Component("J3", "", "L:F", tuple(pins))) == [
        ("1", pytest.approx(0, abs=1e-9), pytest.approx(0, abs=1e-9), True),
        ("2", pytest.approx(0, abs=1e-9), pytest.approx(2.54), False),
        ("", pytest.approx(-2.54), pytest.approx(0, abs=1e-9), False)]


def test_ipc_pad_size_is_the_copper_box_in_the_footprint_frame():
    from kipy.board_types import FootprintInstance, Pad
    from kipy.geometry import Angle, Vector2
    from velatrace.ipc import _pin
    fp = FootprintInstance()
    fp.orientation = Angle.from_degrees(90)
    pad = Pad()
    pad.padstack.copper_layers[0].size = Vector2.from_xy(1_000_000, 500_000)
    pad.padstack.angle = Angle.from_degrees(90)           # pad angles are board-absolute: not turned in the footprint
    assert _pin(fp, pad, False).size_mm == pytest.approx((1.0, 0.5))
    pad.padstack.angle = Angle.from_degrees(0)            # turned a quarter against the footprint
    assert _pin(fp, pad, False).size_mm == pytest.approx((0.5, 1.0))
    assert kicad_pads(Component("U1", "", "L:F", (replace(_pin(fp, pad, False), offset_mm=(0, 0)),)))[0][4] == pytest.approx((0.5, 1.0))
    # No copper layer (a paste-only pad): the size stays unknown.
    del pad.padstack._proto.copper_layers[:]
    assert _pin(fp, pad, False).size_mm is None


def test_ipc_non_plated_hole_is_not_a_pad():
    # auraforge J1: a USB-C footprint whose four shell holes are NPTH cannot solder the part's plated shell legs.
    from kipy.board_types import FootprintInstance, Pad
    from kipy.geometry import Vector2
    from kipy.proto.board.board_types_pb2 import PadType
    from velatrace.ipc import _pin
    pad = Pad()
    pad.padstack.drill.diameter = Vector2.from_xy(650_000, 650_000)
    assert _pin(FootprintInstance(), pad, False).offset_mm is not None
    pad.pad_type = PadType.PT_NPTH
    assert _pin(FootprintInstance(), pad, False).offset_mm is None


def test_ipc_missing_pad_fields_leave_fit_data_unknown():
    from kipy.board_types import FootprintInstance
    from kipy.geometry import Vector2
    from velatrace.ipc import _pin
    fp = FootprintInstance()
    bare = SimpleNamespace(number="1", net=SimpleNamespace(name="N"), position=Vector2.from_xy(0, 0))
    pin = _pin(fp, bare, False)
    assert pin.through_hole is None and pin.number == "1" and pin.position_mm == (0, 0)


# ---- seeded bench board ----

def bench_pads(board_file, reference):
    """Pads of one footprint in its own frame, from the saved board (absolute pads un-rotated)."""
    from velatrace.candidate import read_board
    from velatrace.sexpr import children
    from velatrace.vela_board import load_board
    _, root = read_board(board_file)
    for fp in children(root, "footprint"):
        if any(len(p) > 2 and p[1] == "Reference" and p[2] == reference for p in children(fp, "property")):
            at = children(fp, "at")[0]
            fx, fy, turn = float(at[1]), float(at[2]), math.radians(float(at[3]) if len(at) > 3 else 0.0)
            break
    result = []
    for pad in load_board(board_file).pads:
        if pad.ref == reference and pad.number:
            dx, dy = pad.x - fx, pad.y - fy   # KiCad turns y-down points x' = x cos + y sin
            result.append((pad.number, dx * math.cos(turn) - dy * math.sin(turn),
                           dx * math.sin(turn) + dy * math.cos(turn), pad.drill > 0))
    return result


@pytest.mark.skipif(not (BENCH / "seeded" / "KEY_fit.json").is_file(), reason="VelaTrace-bench not present")
def test_seeded_bench_boards():
    for case in json.loads((BENCH / "seeded" / "KEY_fit.json").read_text(encoding="utf-8")):
        (ref,) = case["refs"]
        found = rules(bench_pads(BENCH / case["board"], ref), real("C65114"), ref)
        assert found == case["expected_rules"], case["id"]


def test_package_only_part_that_states_its_rows_gets_a_layout_check():
    stated = RealPart("", "EXAMPLE-2X3-HDR", "", source="digikey", pin_count=6, through_hole=True, rows=2)
    found = compare("J1", row(6), stated)
    assert [item.rule for item in found] == ["fit.layout"]
    assert "part 2 × 3" in found[0].title and "pad positions were not compared" in found[0].evidence
    assert rules(HEADER_2X3, stated) == []
    assert rules(row(6), replace(stated, rows=1)) == []
    assert rules(row(6), replace(stated, rows=0)) == []        # no row count: nothing to compare
    assert rules(row(6), replace(stated, rows=4)) == []        # 6 pins cannot be 4 rows: ignore the hint


# ---- round 5: anchors, generic headers, shared USB-C pads ----

def test_custom_corner_pads_anchored_off_the_part_pad_centre_are_not_a_layout_finding():
    """BQ25792 QFN-29 whose corner pads are a 0.15 mm anchor plus a polygon: the anchors sit up to 0.4 mm
    from the part pads' centres (the pad areas overlap) while every other pad lines up."""
    data = json.loads((FIXTURES / "qfn29_custom_corners.json").read_text(encoding="utf-8"))
    pads = [(n, x, y, tht, tuple(size)) for n, x, y, tht, size in data["kicad"]]
    part = fit_part(*data["part"])
    assert rules(pads, part) == []
    corners = {"1", "9", "16", "24"}
    far = fit_part(*[(n, x + (1.5 if n in corners else 0.0), y, a) for n, x, y, a in data["part"]])
    assert rules(pads, far) != []       # polygons nowhere near the anchors: still a misfit


def test_generic_pin_header_mirror_is_not_a_pin_order_finding():
    pads, part = header_2x9()
    assert rules(pads, part) == ["fit.pin_order"]
    assert compare("P8", pads, part, generic_header=True) == []
    # A generic header is symmetric, but a SOIC mirrored on distinct nets stays wrong for any flag.
    soic_part = real("C7593")
    mirrored = [(p.number, -p.x_mm, p.y_mm, p.through_hole) for p in soic_part.pads]
    assert [f.rule for f in compare("U1", mirrored, soic_part, {str(n): f"N{n}" for n in range(1, 9)})] == ["fit.pin_order"]
    # Pad count and layout of a header are still checked.
    assert [f.rule for f in compare("P8", pads[:12], part, generic_header=True)] == ["fit.pad_count"]


def test_generic_header_footprints_are_recognised():
    def comp(ref, footprint, value):
        return Component(ref, value, footprint)
    for footprint, value in (("Connector_PinHeader_2.54mm:PinHeader_2x07_P2.54mm_Vertical", "Conn_02x07_Odd_Even"),
                             ("Connector_PinSocket_2.54mm:PinSocket_1x04_P2.54mm_Vertical", "Conn"),
                             ("Tiny:CONN_PIN_HEADER_2x07_P2.54mm_Vertical_SMD", "CONN_PIN_HEADER_02x07"),
                             ("Connector_Generic:Conn_01x04", "Conn_01x04")):
        assert fit3_generic_header(comp("J3", footprint, value)), footprint
    for footprint, value in (("Connector_USB:USB_C_Receptacle_HRO_TYPE-C-31-M-12", "USB_C"),
                             ("Connector_JST:JST_SH_SM03B-SRSS-TB_1x03-1MP_P1.00mm_Horizontal", "SWD"),
                             ("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", "NE555")):
        assert not fit3_generic_header(comp("J1", footprint, value)), footprint


def test_usb_c_with_shared_wide_pads_fits_the_per_contact_part():
    """16-pin USB-C: KiCad stacks A1/B12, A4/B9, A9/B4, A12/B1 on four wide pads and has four shell slots;
    the part draws every contact (and 0/1/2/3 for the shell)."""
    def wide(a, b, x):
        return [(a, x, -3.744, False, (0.6, 1.3)), (b, x, -3.744, False, (0.6, 1.3))]
    mid = [("B8", -1.75), ("A5", -1.25), ("B7", -0.75), ("A6", -0.25), ("A7", 0.25), ("B6", 0.75), ("A8", 1.25), ("B5", 1.75)]
    pads = (wide("A1", "B12", -3.2) + wide("A4", "B9", -2.4) + wide("A9", "B4", 2.4) + wide("A12", "B1", 3.2)
            + [(n, x, -3.744, False, (0.3, 1.3)) for n, x in mid]
            + [("S1", sx, y, True, (1.2, 1.9)) for sx in (-4.325, 4.325) for y in (-2.976, 1.204)])
    contacts = [("A1", -3.35), ("B12", -3.05), ("A4", -2.55), ("B9", -2.25), *mid, ("B4", 2.25), ("A9", 2.55),
                ("B1", 3.05), ("A12", 3.35)]
    part = fit_part(*[(n, x, -2.474, 0.39) for n, x in contacts],
                    ("0", -4.325, -1.706, 2.4), ("3", -4.325, 2.474, 2.2), ("1", 4.325, -1.706, 2.4), ("2", 4.325, 2.474, 2.2))
    assert rules(pads, part) == []


def test_cut_header_strip_and_optional_die_pad_are_not_pad_count_findings():
    """Round 12 (seen): 7 pins cut from a 40-pin break-away strip; an SHT40 footprint without the optional die pad."""
    strip = fit_part(*[(str(i + 1), i * 2.54, 0.0, 1.0) for i in range(40)])
    strip = replace(strip, title="Header-Male-2.54_1x40")
    seven = fit_sized([(str(i + 1), i * 2.54, 0.0, True) for i in range(7)], (1.7, 1.7))
    assert rules(seven, strip) == []
    sht40 = RealPart("C2848306", "SHT40-AD1B-R3", "DFN-4", tuple(RealPad(n, x, y, False, a, nm) for n, x, y, a, nm in (
        ("1", -0.6774, -0.4, 0.2121, "SDA"), ("2", -0.6774, 0.4, 0.2121, "SCL"), ("3", 0.6774, 0.4, 0.2121, "VDD"),
        ("4", 0.6774, -0.4, 0.2121, "VSS"), ("5", 0.0, 0.0, 0.44, "EP"))), "easyeda")
    four = [("1", -0.7, -0.4, False, (0.5, 0.3)), ("2", -0.7, 0.4, False, (0.5, 0.3)),
            ("3", 0.7, 0.4, False, (0.5, 0.3)), ("4", 0.7, -0.4, False, (0.5, 0.3))]
    assert compare("U5", four, sht40) == []
    assert [f.rule for f in compare("U5", four, replace(sht40, title="LIS3DH"))] == ["fit.pad_count"]


def test_pin_names_with_alternatives_and_uart_index_match():
    from velatrace.footprint_fit import _same_function
    assert _same_function("GPIO3/RXD", "RXD0") and _same_function("~{RST}", "RST")
    assert not _same_function("GPIO1/TXD", "RXD0") and not _same_function("TXD", "RXD")


def test_same_number_pads_that_do_not_touch_are_two_pads():
    from velatrace.footprint_fit import _group
    switch = [("1", -1.225, -0.9, False, (0.75, 1.8)), ("1", 1.225, -0.9, False, (0.75, 1.8)), ("2", 0.0, -0.9, False, (0.6, 1.8))]
    assert len(_group(switch)) == 3                       # a tact switch's two "1" terminals
    split = [("1", 0.0, 0.0, False, (1.0, 1.0)), ("1", 0.9, 0.0, False, (1.0, 1.0))]
    assert len(_group(split)) == 1                        # one pad drawn as two overlapping shapes


def test_cage_pads_count_as_mounting_pads():
    from velatrace.footprint_fit import _mechanical, _group
    assert all(_mechanical(pad) for pad in _group([("CAGE", 0.0, 0.0, True, (2.0, 2.0))]))


def test_usb_c_split_gnd_vbus_halves_are_one_pad_each():
    # amogusrp2040, mk18: A1/B12 and A4/B9 (and B1/A12, B4/A9) drawn as two abutting 0.3 mm halves.
    signal = {"B8": -1.75, "A5": -1.25, "B7": -0.75, "A6": -0.25, "A7": 0.25, "B6": 0.75, "A8": 1.25, "B5": 1.75}
    merged = {"A1B12": -3.2, "A4B9": -2.4, "B4A9": 2.4, "B1A12": 3.2}
    shell = [("1", 4.325, -1.706, True, 2.4), ("2", 4.325, 2.474, True, 2.16), ("3", -4.325, 2.474, True, 2.16),
             ("4", -4.325, -1.706, True, 2.4)]
    part = RealPart("C165948", "TYPE-C-31-M-12", "USB-C", tuple(
        [RealPad(k, x, -2.474, False, 0.39) for k, x in signal.items()]
        + [RealPad(k, x, -2.474, False, 0.78) for k, x in merged.items()] + [RealPad(*pad) for pad in shell]))
    halves = {"A1": -3.35, "B12": -3.05, "A4": -2.55, "B9": -2.25, "B4": 2.25, "A9": 2.55, "B1": 3.05, "A12": 3.35}
    pads = ([(k, x, -2.474, False, (0.3, 1.3)) for k, x in {**signal, **halves}.items()]
            + [(n, x, y, True, (1.2, 2.0)) for n, x, y, _, _ in shell])
    assert rules(pads, part, "USBC1") == []
    apart = [(k, x, y, tht, (0.2, 1.3) if k in halves else size) for k, x, y, tht, size in pads]   # 0.1 mm gap
    assert rules(apart, part, "USBC1") == ["fit.pad_count"]   # halves that do not touch are separate pads


def test_xt30_with_unnumbered_support_legs_and_plus_minus_numbering_fits():
    # mes4-carrier-ec J5: KiCad pad 1 is +, EasyEDA pad 1 is -; the support legs are unnumbered plated holes.
    part = RealPart("C431092", "XT30PW-M", "CONN-TH_XT30PW-M", (
        RealPad("1", -2.5, -5.0, True, 6.25, "-"), RealPad("2", 2.5, -5.0, True, 6.25, "+"),
        RealPad("3", 5.5, 5.0, True, 3.24, "3"), RealPad("4", -5.5, 5.0, True, 3.24, "4")))
    pads = [("", -5.5, 5.0, True, (1.8, 1.8)), ("", 5.5, 5.0, True, (1.8, 1.8)),
            ("1", 2.5, -5.0, True, (3.0, 3.0)), ("2", -2.5, -5.0, True, (3.0, 3.0))]
    assert [f.rule for f in compare("J5", pads, part, {"1": "+24V", "2": "GND"})] == []
    assert [f.rule for f in compare("J5", pads, part, {"1": "GND", "2": "+24V"})] == ["fit.pin_order"]   # reversed
    assert [f.rule for f in compare("J5", pads[2:], part, {"1": "+24V", "2": "GND"})] == ["fit.pad_count"]   # no legs
