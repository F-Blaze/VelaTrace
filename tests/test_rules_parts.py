"""Part-consistency rules: each fires every time the mistake is on the board and stays quiet otherwise."""
import dataclasses
from decimal import Decimal

import pytest

from test_audit_rules import design, part, rules
from velatrace.findings import Severity
from velatrace.rules_parts import _E96, _E_SERIES, _nearest_e96


def found(prefix, *parts):
    return [(f.rule, f.refs) for f in rules(design(*parts), prefix)]


def passive(ref, value, footprint, **fields):
    return part(ref, value, footprint, ("1", "A"), ("2", "B"), fields=fields)


def r(ref="R1", value="10k", footprint="Resistor_SMD:R_0402_1005Metric", **fields):
    return passive(ref, value, footprint, **fields)


def c(ref="C1", value="100nF", footprint="Capacitor_SMD:C_0402_1005Metric", **fields):
    return passive(ref, value, footprint, **fields)


def dnp(comp):
    return dataclasses.replace(comp, dnp=True)


# --- part.mpn_value_mismatch ------------------------------------------------------------------

MISMATCH = "part.mpn_value_mismatch"


@pytest.mark.parametrize("value,mpn", [
    ("100k", "RC0402FR-07100RL"),      # real board: R19
    ("2k2", "RK73H1ETTP1001F"),        # real board: R707
    ("4.7k", "RC0402FR-0710KL"),
    ("1k", "RC0603FR-074K7L"),
    ("1k", "RK73B1ETTP103J"),
    ("1k", "0603WAF1002T5E"),
    ("10k", "0603WAF4702T5E"),
    ("10k", "ERJ-3EKF1001V"),
    ("22k", "ERJ-2GEJ103X"),
])
def test_resistor_value_disagreeing_with_mpn_fires(value, mpn):
    comp = r(value=value, MPN=mpn)
    hits = rules(design(comp), MISMATCH)
    assert [(f.rule, f.severity, f.refs) for f in hits] == [(MISMATCH, Severity.WARNING, ("R1",))]
    assert "MPN" in hits[0].evidence and mpn in hits[0].evidence


@pytest.mark.parametrize("value,mpn,field", [
    ("13p", "MC0603N330J500CT", "PartNo"),   # real board: crystal cap
    ("10nF", "0805B104K500NT", "Manufacturer_Part_Number"),
    ("1uF", "CL10A106KP8NNNC", "MPN"),
    ("1uF", "GRM188R71H104KA93D", "Manufacturer Part Number"),
    ("1uF", "CC0603KRX7R9BB104", "MPN"),
    ("22pF", "CL05C1R5CB5NNNC", "MPN"),
    ("10u", "GRM21BR61E475KA12L", "MPN"),
])
def test_capacitor_value_disagreeing_with_mpn_fires(value, mpn, field):
    assert found(MISMATCH, c(value=value, **{field: mpn})) == [(MISMATCH, ("C1",))]


def test_description_value_disagreement_fires():
    assert found(MISMATCH, r(value="10k", Description="Resistor 1K 1% 0402 1/16W")) == [(MISMATCH, ("R1",))]
    assert found(MISMATCH, c(value="1uF", Description="Capacitor 100nF 50V X7R")) == [(MISMATCH, ("C1",))]


@pytest.mark.parametrize("value,mpn", [
    ("100", "RC0402FR-07100RL"), ("100R", "RC0402FR-07100RL"), ("10k", "RC0402FR-0710KL"),
    ("4k7", "RC0402FR-074K7L"), ("4.7k 1%", "RC0603FR-074K7L"), ("1M", "RC0402FR-071ML"),
    ("1k", "RK73H1ETTP1001F"), ("1k", "RK73B1ETTP102J"), ("49.9", "RK73H1ETTP49R9F"),
    ("10k", "0603WAF1002T5E"), ("47", "0603WAF47R0T5E"), ("10k", "ERJ-3EKF1002V"),
    ("10k", "ERJ-2GEJ103X"),
])
def test_resistor_matching_mpn_is_quiet(value, mpn):
    assert found(MISMATCH, r(value=value, MPN=mpn)) == []


@pytest.mark.parametrize("value,mpn", [
    ("10uF", "CL10A106KP8NNNC"), ("10uF/10V", "CL10A106KP8NNNC"), ("10u", "CL10A106KP8NNNC"),
    ("1.5pF", "CL05C1R5CB5NNNC"), ("100n 0402", "GRM188R71H104KA93D"), ("100nF", "CC0603KRX7R9BB104"),
    ("33pF", "MC0603N330J500CT"), ("33p", "0603N330J500CT"), ("0.1uF", "0805B104K500NT"),
])
def test_capacitor_matching_mpn_is_quiet(value, mpn):
    assert found(MISMATCH, c(value=value, MPN=mpn)) == []


@pytest.mark.parametrize("mpn", ["XYZ-123", "RC0402FR-07100RLX", "RK73H1ETTP100", "ABC1002", "~", "",
                                 "GRM188R71H104", "CL10A106", "RC0402FR-07"])
def test_unknown_or_truncated_mpn_is_quiet(mpn):
    assert found(MISMATCH, r(value="2k2", MPN=mpn)) == []
    assert found(MISMATCH, c(value="2.2uF", MPN=mpn)) == []


def test_mpn_of_the_other_kind_is_quiet():
    assert found(MISMATCH, r(value="2k2", MPN="GRM188R71H104KA93D")) == []
    assert found(MISMATCH, c(value="2.2uF", MPN="RC0402FR-07100RL")) == []


@pytest.mark.parametrize("comp", [
    r(value="2.2k", Description="-55℃~+155℃ 100mW 1kΩ 75V Thick Film Resistor ±1% ±100ppm/℃ 0603 Chip Resistor"),
    c(value="470nF", Description="Capacitor SMD 0603 100NF X7R 10% 50V"),
    r(value="10", Description="100mW Thick Film Resistors 75V ±1% ±200ppm/℃ 100Ω 0603 Chip Resistor")])
def test_distributor_description_with_another_value_fires(comp):
    assert found(MISMATCH, comp) == [(MISMATCH, (comp.reference,))]


@pytest.mark.parametrize("comp", [
    r(value="1k", Description="-55℃~+155℃ 100mW 1kΩ 75V Thick Film Resistor ±1% 0603 Chip Resistor"),
    c(value="100nF", Description="Capacitor SMD 0603 100NF X7R 10% 50V"),
    c(value="0.1uF", Description="50V 100nF X7R ±10% 0603 Multilayer Ceramic Capacitors MLCC"),
    r(value="1k", Description="Resistor network 4x 1kΩ or 10kΩ"),           # two values: unclear
    c(value="1uF", Description="Capacitor for 100Ω resistor RC filter 10nF"),  # names both kinds
    r(value="22", Description="Thick film resistor array, 0603")])            # no value at all
def test_distributor_description_agreeing_or_unclear_is_quiet(comp):
    assert found(MISMATCH, comp) == []


def test_mismatch_quiet_for_dnp_unparsable_value_and_vague_description():
    assert found(MISMATCH, dnp(r(value="100k", MPN="RC0402FR-07100RL"))) == []
    assert found(MISMATCH, r(value="RC0402FR-07100RL", MPN="RC0402FR-07100RL")) == []
    assert found(MISMATCH, r(value="", MPN="RC0402FR-07100RL")) == []
    assert found(MISMATCH, c(value="1uF", Description="Unpolarized capacitor")) == []
    assert found(MISMATCH, c(value="1uF", Description="CAP CER 100nF 16V")) == []
    assert found(MISMATCH, r(value="1k", Description="Resistor 1K 1% 0402")) == []
    assert found(MISMATCH, c(value="1uF", Description="Resistor 100K")) == []  # wrong kind word: not our call


# --- part.footprint_kind_mismatch -------------------------------------------------------------

FP = "part.footprint_kind_mismatch"


@pytest.mark.parametrize("footprint", ["Resistor_SMD:R_0402_1005Metric", "Resistor_THT:R_Axial_DIN0207", "R_0402",
                                       "Resistor_SMD:Whatever"])
def test_capacitor_on_resistor_footprint_fires(footprint):
    hits = rules(design(c("C1", footprint=footprint), c("C2", footprint=footprint)), FP)
    assert [(f.rule, f.severity, f.refs) for f in hits] == [(FP, Severity.INFO, ("C1", "C2"))]


@pytest.mark.parametrize("footprint", ["Capacitor_SMD:C_0603_1608Metric", "Capacitor_THT:CP_Radial_D5.0mm_P2.00mm",
                                       "C_0402", "CP_Elec_6.3x5.4", "Capacitor_SMD:Anything"])
def test_resistor_on_capacitor_footprint_fires(footprint):
    assert found(FP, r("R5", footprint=footprint)) == [(FP, ("R5",))]


def test_ipc_land_names_count_as_resistor_and_capacitor():
    assert found(FP, c("C12", "10u", "Custom:RESC3216X125N")) == [(FP, ("C12",))]
    assert found(FP, c("C1", "100nF", "gimbal:CAPC1608X90N")) == []


def q(ref, value, footprint, **fields):
    return part(ref, value, footprint, ("1", "G"), ("2", "S"), ("3", "D"), fields=fields)


@pytest.mark.parametrize("value", ["2N7002", "BSS138", "SS8050", "MMBT3904LT1G"])
def test_sot23_part_on_sc70_footprint_fires(value):
    hits = rules(design(q("Q1", value, "Package_TO_SOT_SMD:SOT-323_SC-70")), FP)
    assert [(f.severity, f.refs) for f in hits] == [(Severity.WARNING, ("Q1",))]


@pytest.mark.parametrize("value,footprint", [("2N7002W", "Package_TO_SOT_SMD:SOT-323_SC-70"),
                                             ("BSS138W", "Package_TO_SOT_SMD:SOT-323_SC-70"),
                                             ("2N7002", "Package_TO_SOT_SMD:SOT-23")])
def test_sc70_variant_or_sot23_footprint_is_quiet(value, footprint):
    assert found(FP, q("Q1", value, footprint)) == []


@pytest.mark.parametrize("value,footprint,hit", [
    ("BAS40-05", "Diode_SMD:TO252__DPAK__1", True), ("BAV99", "Diode_SMD:D_SOD-123", True),
    ("USBLC6-2SC6", "Package_SO:SOIC-8_5.3x5.3mm_P1.27mm", True), ("2N7002", "Package_TO_SOT_THT:TO-92_Inline", True),
    ("BAS40-05", "Package_TO_SOT_SMD:SOT-23", False), ("USBLC6-2SC6", "Package_TO_SOT_SMD:SOT-23-6", False),
    ("BAT54W", "Diode_SMD:D_SOD-123", False), ("BAV99", "MyLib:BAV99", False)])
def test_sot23_part_on_another_package_footprint(value, footprint, hit):
    hits = found(FP, part("D2", value, footprint, ("1", "A"), ("2", "K"), ("3", "K")))
    assert bool(hits) is hit


@pytest.mark.parametrize("value,footprint,hit", [
    ("TPSMC30CA", "Diode_SMD:DIONM5436X244N", True), ("SMBJ15A", "Diode_SMD:D_SMA", True),
    ("SMAJ5.0A", "Diode_SMD:D_SMA", False), ("P6SMB15CA", "Diode_SMD:D_SMB", False),
    ("SMCJ24A", "Diode_SMD:D_SMC", False), ("SMBJ15A", "Diode_SMD:D_SMA-SMB_Universal_Handsoldering", False)])
def test_tvs_on_wrong_do214_size(value, footprint, hit):
    assert bool(found(FP, part("D7", value, footprint, ("1", "K"), ("2", "A")))) is hit


@pytest.mark.parametrize("ref,lib_id,value,footprint", [
    ("Rprog1", "Device:R", "3.3K", "Diode_SMD:D_SOD-123"),
    ("F1", "Device:Fuse_Small", "0.5A", "Diode_SMD:D_0805_2012Metric"),
    ("C9", "Device:C_Small", "1u", "LED_SMD:LED_0603_1608Metric"),
    ("L2", "Device:L", "10u", "Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal")])
def test_passive_symbol_on_diode_footprint_fires(ref, lib_id, value, footprint):
    hits = rules(design(passive(ref, value, footprint, lib_id=lib_id)), FP)
    assert [(f.severity, f.refs) for f in hits] == [(Severity.INFO, (ref,))]


@pytest.mark.parametrize("lib_id,footprint", [
    ("Device:D", "Diode_SMD:D_SOD-123"), ("Device:LED", "LED_SMD:LED_0603_1608Metric"),
    ("Device:R", "Resistor_SMD:R_0603_1608Metric"), ("Device:Fuse", "Fuse:Fuse_0805_2012Metric"),
    ("Device:D_Schottky", "Diode_SMD:D_SMA"), ("", "Diode_SMD:D_SOD-123")])
def test_diode_footprint_on_diode_or_unknown_symbol_is_quiet(lib_id, footprint):
    assert found(FP, passive("X1", "1k", footprint, lib_id=lib_id)) == []


def test_fixed_passive_on_trimmer_footprint_fires_once_per_board():
    parts = [passive(f"C{n}", "10n", "Capacitor_SMD:C_Trimmer_Murata_TZC3", lib_id="Device:C") for n in (1, 2)]
    parts.append(passive("R1", "10k", "Potentiometer_SMD:Potentiometer_Bourns_3314J_Vertical", lib_id="Device:R"))
    hits = rules(design(*parts), FP)
    assert [(f.severity, f.refs) for f in hits] == [(Severity.INFO, ("C1", "C2", "R1"))]
    assert "trimmer footprint" in hits[0].title


@pytest.mark.parametrize("lib_id,footprint", [
    ("Device:C_Trim", "Capacitor_SMD:C_Trimmer_Murata_TZC3"), ("Device:R_Potentiometer", "Potentiometer_THT:Bourns_3386P"),
    ("Device:L", "Potentiometer_THT:Bourns_3386P"), ("Device:C", "Capacitor_SMD:C_0603_1608Metric")])
def test_adjustable_symbol_or_other_footprint_is_quiet_for_trimmer_land(lib_id, footprint):
    assert [f for f in rules(design(passive("X1", "10n", footprint, lib_id=lib_id)), FP) if "trimmer" in f.title] == []


def test_dnp_passive_on_diode_footprint_is_quiet():
    assert found(FP, dnp(passive("R1", "1k", "Diode_SMD:D_SOD-123", lib_id="Device:R"))) == []


def test_both_directions_make_one_finding_per_kind():
    hits = rules(design(c("C1", footprint="R_0402"), r("R1", footprint="C_0402")), FP)
    assert sorted(f.refs for f in hits) == [("C1",), ("R1",)]


@pytest.mark.parametrize("comp", [
    c("C1"), r("R1"), c("C2", footprint="Capacitor_SMD:CP_Elec_4x5.4"), c("C3", footprint="Capacitor_THT:C_Disc_D3.0mm"),
    c("C4", footprint="Package_SO:SOIC-8"), c("C5", footprint="Custom:0402"), r("R2", footprint="Custom:0402"),
    c("C6", footprint="MyLib:Chip_0402"), r("R3", footprint=""),
    passive("L1", "10uH", "Resistor_SMD:R_0402"), passive("FB1", "BLM", "Capacitor_SMD:C_0402"),
])
def test_correct_or_generic_footprint_is_quiet(comp):
    assert found(FP, comp) == []


# --- part.polarized_symbol --------------------------------------------------------------------

POLAR = "part.polarized_symbol"


@pytest.mark.parametrize("lib_id", ["Device:C", "Device:C_Small", "C", "Device:C_US"])
def test_tantalum_mpn_on_non_polar_symbol_fires(lib_id):
    hits = rules(design(c(value="10uF", lib_id=lib_id, MPN="TAP106K016SCS")), POLAR)
    assert [(f.rule, f.severity, f.refs) for f in hits] == [(POLAR, Severity.WARNING, ("C1",))]


@pytest.mark.parametrize("mpn", ["TAJA106K016RNJ", "TAP106K016SCS", "T491B106K016AT", "T495D107M010ATE100",
                                 "293D106X9016B2TE3", "F931A106MAA"])
def test_each_tantalum_series_fires(mpn):
    assert found(POLAR, c(lib_id="Device:C", MPN=mpn)) == [(POLAR, ("C1",))]


@pytest.mark.parametrize("fields", [{"Description": "Tantalum capacitor 10uF"}, {"Description": "Aluminium electrolytic 100uF"},
                                    {"Description": "Aluminum Electrolytic Capacitor"}, {"MPN": "Electrolytic 47uF"}])
def test_polarized_words_fire(fields):
    assert found(POLAR, c(lib_id="Device:C", **fields)) == [(POLAR, ("C1",))]


def test_polarized_footprint_with_a_non_polar_symbol():
    for fp in ("Capacitor_SMD:CP_Elec_6.3x5.4", "Capacitor_Tantalum_SMD:CP_EIA-3528-21_Kemet-B", "Capacitor_SMD:C_Elec_5x5.4"):
        reversed_ = part("C1", "220uF", fp, ("1", "GND"), ("2", "+12V"), fields={"lib_id": "Device:C"})
        assert [(f.severity, f.refs) for f in rules(design(reversed_), POLAR)] == [(Severity.WARNING, ("C1",))], fp
        right = part("C1", "220uF", fp, ("1", "+12V"), ("2", "GND"), fields={"lib_id": "Device:C"})
        # Right only by luck of pin numbering: the schematic shows no + side.
        assert [(f.severity, f.refs) for f in rules(design(right), POLAR)] == [(Severity.INFO, ("C1",))], fp


@pytest.mark.parametrize("comp", [
    c(value="220uF", lib_id="Device:C"),                                             # ceramic 220 uF exists
    c(value="220uF", lib_id="Device:C", MPN="GRM32ER60J227ME05L"),
    c(lib_id="Device:C_Polarized", MPN="TAP106K016SCS"),
    c(lib_id="Device:CP", MPN="TAP106K016SCS"),
    c(lib_id="Device:CP_Small", footprint="Capacitor_SMD:CP_Elec_4x5.4"),
    c(MPN="TAP106K016SCS"),                                                          # PCB source: no lib_id
    c(lib_id="Device:C", MPN="TPS62160"),                                            # TI regulator, not a tantalum part
    c(lib_id="Device:C", Description="Unpolarized capacitor"),
    c(lib_id="Device:C", Description="Non-polar aluminium electrolytic"),
    c(lib_id="Device:C", Description="Bipolar electrolytic"),
    c(lib_id="Device:C", footprint="Capacitor_SMD:C_0805_2012Metric", MPN="GRM21BR61E106KA73L"),
    r("R1", lib_id="Device:R", MPN="TAP106K016SCS"),
])
def test_polarized_symbol_quiet_on_correct_parts(comp):
    assert found(POLAR, comp) == []


# --- part.diode_type_mismatch -----------------------------------------------------------------

DIODE = "part.diode_type_mismatch"


def diode(value, lib_id, ref="D1"):
    return passive(ref, value, "Diode_SMD:D_SOD-123", lib_id=lib_id)


@pytest.mark.parametrize("value", ["1N4007", "1N4001", "1N4148", "1N4148W", "1N5408", "BAV99", "US1M", "S1J", "M7",
                                   "1n4007", "1N4007-T", "US1B-13-F"])
@pytest.mark.parametrize("lib_id", ["Device:D_Schottky", "Device:D_Schottky_Small"])
def test_schottky_symbol_on_silicon_part_fires(value, lib_id):
    hits = rules(design(diode(value, lib_id)), DIODE)
    assert [(f.rule, f.severity, f.refs) for f in hits] == [(DIODE, Severity.WARNING, ("D1",))]


@pytest.mark.parametrize("value", ["1N4007", "1N4148", "SS14", "SS34", "1N5819", "B5819", "1N5822", "1N4148W"])
def test_zener_symbol_on_non_zener_part_fires(value):
    assert found(DIODE, diode(value, "Device:D_Zener")) == [(DIODE, ("D1",))]


@pytest.mark.parametrize("comp", [
    diode("SS14", "Device:D_Schottky"), diode("1N5819", "Device:D_Schottky"), diode("BAT54", "Device:D_Schottky"),
    diode("1N4007", "Device:D"), diode("1N4148", "Device:D_Small"), diode("BZX84C5V1", "Device:D_Zener"),
    diode("1N4733A", "Device:D_Zener"), diode("5V1", "Device:D_Zener"), diode("MBR0530", "Device:D_Schottky"),
    diode("S1", "Device:D_Schottky"),
    diode("1N4007", ""), passive("D2", "1N4007", "Diode_SMD:D_SOD-123"),
])
def test_diode_type_quiet_on_matching_or_unknown_parts(comp):
    assert found(DIODE, comp) == []


# --- value.nonstandard ------------------------------------------------------------------------

NONSTD = "value.nonstandard"


def test_series_tables():
    assert len(_E96) == 96 and {str(v) for v in (_E96[0], _E96[1], _E96[-1])} == {"1.00", "1.02", "9.76"}
    assert {Decimal(x) for x in ("1.02", "4.99", "2.74", "3.32", "6.81", "2.4", "1.01")} <= _E_SERIES
    assert not {Decimal(x) for x in ("2.73", "3.75", "2.5")} & _E_SERIES
    assert _nearest_e96(Decimal("2.73")) == Decimal("2.74")


@pytest.mark.parametrize("value", ["2.73K", "375", "25k", "2k73", "27.3k", "2.5k", "47.1", "9.99k", "5k", "50", "6k"])
def test_nonstandard_resistor_fires(value):
    hits = rules(design(r("R1", value=value), r("R2", value=value)), NONSTD)
    assert [(f.rule, f.severity, f.refs) for f in hits] == [(NONSTD, Severity.INFO, ("R1", "R2"))]


def test_groups_per_value_and_names_the_nearest_e96():
    hits = rules(design(r("R1", value="2.73k"), r("R2", value="2.73k"), r("R3", value="375"), r("R4", value="4.99k")),
                 NONSTD)
    assert sorted(f.refs for f in hits) == [("R1", "R2"), ("R3",)]
    assert "2.74" in next(f for f in hits if f.refs == ("R1", "R2")).evidence


@pytest.mark.parametrize("value", ["4.99k", "2.74k", "10.2k", "1.00k", "100", "4k7", "10k", "1M", "2k", "0",
                                   "0R", "3.3", "1.1k", "9.76M", "0.01", "20M", "100k 1%", "49.9", "100R", "10", "TBD"])
def test_standard_or_out_of_scope_value_is_quiet(value):
    assert found(NONSTD, r("R1", value=value)) == []


def test_nonstandard_quiet_for_dnp_non_resistors_and_orderable_mpn():
    pot = part("R10", "50k", "Potentiometer_THT:Potentiometer_Alps_RK09K_Single_Vertical", ("1", "A"), ("2", "W"), ("3", "B"))
    assert found(NONSTD, pot) == []   # 1-2-5 pot value
    assert found(NONSTD, dataclasses.replace(pot, value="9k")) == [(NONSTD, ("R10",))]
    assert found(NONSTD, dnp(r("R1", value="2.73k"))) == []
    assert found(NONSTD, c(value="2.73k")) == []
    assert found(NONSTD, r("R1", value="2.5k", MPN="RK73H1ETTP2501F")) == []  # orderable as given
    assert found(NONSTD, r("R1", value="2.5k", MPN="RK73H1ETTP1001F")) == [(NONSTD, ("R1",))]


@pytest.mark.parametrize("value,footprint,hit", [
    ("470uF", "Capacitor_SMD:C_0603_1608Metric", True), ("1000u", "Capacitor_SMD:C_1206_3216Metric", True),
    ("100uF", "Capacitor_SMD:C_1206_3216Metric", False), ("470pF", "Capacitor_SMD:C_0603_1608Metric", False),
    ("470uF", "Capacitor_SMD:CP_Elec_8x10", False), ("470uF", "Capacitor_Tantalum_SMD:CP_EIA-7343-31_Kemet-D", False)])
def test_capacitance_too_large_for_a_chip_land(value, footprint, hit):
    hits = rules(design(part("C2", value, footprint, ("1", "BP"), ("2", "GND"))), NONSTD)
    assert [(f.severity, f.refs) for f in hits] == ([(Severity.WARNING, ("C2",))] if hit else [])


def test_description_tolerance_is_not_a_value():
    r = part("R1", "10k", "Resistor_SMD:R_0603_1608Metric", ("1", "A"), ("2", "B"),
             fields={"MPN": "ERJ-3EKF1002V", "Description": "Resistor 1 %, 0603"})
    assert rules(design(r), "part.mpn_value_mismatch") == []
    wrong = part("R1", "2k2", "Resistor_SMD:R_0603_1608Metric", ("1", "A"), ("2", "B"),
                 fields={"Description": "Resistor 1K 1% 0603"})
    assert [f.rule for f in rules(design(wrong), "part.mpn_value_mismatch")] == ["part.mpn_value_mismatch"]


def test_spice_model_or_part_number_label_in_value_is_reported():
    spice = part("FB1", 'Ferrite_Bead model="BLM18" type="L"', "Inductor_SMD:L_0603_1608Metric", ("1", "A"), ("2", "B"))
    label = part("P1", "Part # 1234-ABC", "Connector:Conn_01x02", ("1", "A"), ("2", "B"))
    hits = rules(design(spice, label, dataclasses.replace(label, reference="P2")), NONSTD)
    assert [(f.severity, f.refs) for f in hits] == [(Severity.INFO, ("FB1", "P1", "P2"))]
    assert "SPICE" in hits[0].evidence


@pytest.mark.parametrize("value", ["10k", "BLM18PG221SN1", "Conn_01x02", "USB_C_Receptacle", "TYPE-C", "Model 3"])
def test_ordinary_value_text_is_not_reported_as_a_label(value):
    assert [f for f in rules(design(part("P1", value, "Connector:Conn_01x02", ("1", "A"), ("2", "B"))), NONSTD)
            if "other text" in f.title] == []
    assert rules(design(dnp(part("P1", "Part # 1", "Connector:Conn_01x02", ("1", "A"), ("2", "B")))), NONSTD) == []


@pytest.mark.parametrize("value,symbol,hit", [
    ("DMG2305UX", "Transistor_FET:AO3400A", True), ("PBSS4032NT", "Transistor_FET:DMN6075S", True),
    ("AO3401", "Device:Q_NMOS_GSD", True), ("2N7002", "Device:Q_NMOS_GSD", False),
    ("AO3400A", "Transistor_FET:AO3400A", False), ("BSS84", "Device:Q_PMOS_GSD", False), ("XYZ123", "Device:Q_NPN_BEC", False)])
def test_transistor_value_and_symbol_of_different_type(value, symbol, hit):
    q = part("Q1", value, "Package_TO_SOT_SMD:SOT-23", ("1", "G"), ("2", "S"), ("3", "D"), fields={"lib_id": symbol})
    assert bool([f for f in rules(design(q), "part.mpn_value_mismatch") if "symbol" in f.title]) is hit


@pytest.mark.parametrize("value,mpn,hit", [("600R@100MHz", "BLM21PG600SN1D", True), ("1k @ 100MHz", "BLM18BD121SN1D", True),
                                           ("120R@100MHz", "BLM18PG121SN1D", False), ("Ferrite Bead", "BLM18PG121SN1D", False)])
def test_blm_bead_value_against_impedance_code(value, mpn, hit):
    fb = part("FB1", value, "Inductor_SMD:L_0805_2012Metric", ("1", "A"), ("2", "B"), fields={"MPN": mpn})
    assert bool(rules(design(fb), "part.mpn_value_mismatch")) is hit


@pytest.mark.parametrize("value,footprint,hit", [("24C02C/P", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", True),
                                                 ("24LC256-I/SN", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", False),
                                                 ("MCP1700T-3302E/TT", "Package_TO_SOT_SMD:SOT-23", False),
                                                 ("24C02C/P", "MyLib:EEPROM", False)])
def test_microchip_package_suffix_against_footprint(value, footprint, hit):
    u = part("U3", value, footprint, ("1", "A"), ("2", "B"))
    assert bool(rules(design(u), "part.mpn_value_mismatch")) is hit


@pytest.mark.parametrize("value,footprint,hit", [("10u", "Capacitor_SMD:C_01005_0402Metric", True),
                                                 ("470uF", "Capacitor_SMD:C_0603_1608Metric", True),
                                                 ("100nF", "Capacitor_SMD:C_01005_0402Metric", False),
                                                 ("22uF", "Capacitor_SMD:C_0603_1608Metric", False),
                                                 ("470uF", "Capacitor_SMD:CP_Elec_8x10", False)])
def test_capacitance_too_large_for_the_case(value, footprint, hit):
    assert bool(rules(design(c("C2", value, footprint)), "part.mpn_value_mismatch")) is hit


def test_screw_terminal_symbol_on_pin_header_footprint_is_info():
    j2 = part("J2", "Screw_Terminal_01x04", "Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical",
              ("1", "A"), ("2", "B"), fields={"lib_id": "Connector:Screw_Terminal_01x04"})
    hits = [f for f in rules(design(j2), FP) if "screw-terminal" in f.title]
    assert [(f.severity, f.refs) for f in hits] == [(Severity.INFO, ("J2",))]


@pytest.mark.parametrize("lib_id,footprint", [
    ("Connector:Screw_Terminal_01x02", "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-1,5-2_1x02_P5.00mm_Horizontal"),
    ("Connector:Conn_01x02_Pin", "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-1,5-2_1x02_P5.00mm_Horizontal"),
    ("Connector:Conn_01x02_Pin", "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical")])
def test_matching_connector_symbol_and_footprint_is_quiet(lib_id, footprint):
    j = part("J1", "X", footprint, ("1", "A"), ("2", "B"), fields={"lib_id": lib_id})
    assert [f for f in rules(design(j), FP) if "screw-terminal" in f.title] == []


@pytest.mark.parametrize("ref,value,mpn,hit", [
    ("LDO1", "LDO_LDLN050PU33R", "LD39200DPUR", True), ("FPC3", "FPC_0545482072", "0545481072", True),
    ("DI1", "Diode_PESD5V0U2BT-Q", "BZX84C6V2-7-F", True), ("FPC5", "FPC_0545481072", "0545481072", False),
    ("VS3", "VS_STM1813LWX7F", "STM1813LWX7F", False), ("J2", "JST_S3B-XH-2.54", "S3B-XH-A-1(LF)(SN)", False),
    ("BT1", "BATTERY_COIN12MM", "BAT-HLD-012-SMT", False), ("U4", "LDO_AP2112", "AP2112K-3.3TRG1", False)])
def test_category_prefixed_value_against_the_mpn_field(ref, value, mpn, hit):
    comp = part(ref, value, "Package_TO_SOT_SMD:SOT-23", ("1", "A"), ("2", "B"), fields={"Manufacturer_Part_Number": mpn})
    hits = [f for f in rules(design(comp), MISMATCH) if "carries the full part number" in f.evidence]
    assert [(f.severity, f.refs) for f in hits] == ([(Severity.WARNING, (ref,))] if hit else [])


def test_ca45_tantalum_code_against_the_value():
    tant = lambda value, code: part("C4", value, "Capacitor_Tantalum_SMD:CP_EIA-3528-21_Kemet-B", ("1", "A"), ("2", "B"),
                                    fields={"Part Number": code})
    assert found(MISMATCH, tant("10uFx16V", "CA45-B010K107T")) == [(MISMATCH, ("C4",))]   # 107 = 100 uF
    assert found(MISMATCH, tant("22u", "CA45-B016K226T")) == []


@pytest.mark.parametrize("value,footprint,hit", [
    ("G5LE-14-CF DC24", "Relay_THT:Relay_SPDT_Finder_40.11", True), ("40.52", "Relay_THT:Relay_DPDT_Omron_G5V-2", True),
    ("G5RL-1A-E-HR DC5", "Relay_THT:Relay_SPST_Omron_G2RL-1A-E", False), ("Relay_SPDT", "Relay_THT:Relay_SPDT_Finder_36.11", False),
    ("SRD-05VDC-SL-C", "Relay_THT:Relay_SPDT_SANYOU_SRD_Series_Form_C", False)])
def test_relay_value_and_footprint_from_different_makers(value, footprint, hit):
    relay = part("K1", value, footprint, ("1", "A"), ("2", "B"))
    assert bool([f for f in rules(design(relay), MISMATCH) if "relay footprint" in f.title]) is hit


@pytest.mark.parametrize("value,footprint,fields,hit", [
    ("1N4007", "Diode_SMD:D_SMA", {}, True), ("FR107", "Diode_SMD:D_SMA_Handsoldering", {}, True),
    ("1N4007", "Diode_SMD:D_SMA", {"MPN": "1N4007"}, True),
    ("1N4004", "Diode_SMD:D_SMA", {"LCSC": "C433394"}, False),        # LCSC sells 1N4004G in SMA
    ("1N4007", "Diode_SMD:D_SMA", {"MPN": "M7"}, False), ("M7", "Diode_SMD:D_SMA", {}, False),
    ("1N4007", "Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal", {}, False),
    ("1N4007", "Diode_SMD:D_SOD-123F", {}, False), ("1N4148", "Diode_SMD:D_SMA", {}, False)])
def test_axial_rectifier_name_on_a_do214_land(value, footprint, fields, hit):
    diode = part("D1", value, footprint, ("1", "K"), ("2", "A"), fields=fields)
    assert bool([f for f in rules(design(diode), MISMATCH) if "on an SM" in f.title]) is hit


@pytest.mark.parametrize("bridge,diode,hit", [("L298N", "1N4007", True), ("L298N", "UF4007", False),
                                              ("L293D", "1N4007", False), ("L298N", "SS34", False)])
def test_bare_h_bridge_with_standard_recovery_clamps(bridge, diode, hit):
    u5 = part("U5", bridge, "Package_TO_SOT_THT:TO-220-15_P2.54x2.54mm_StaggerOdd_Lead4.58mm_Vertical",
              ("2", "OUT_A", "OUT1"), ("3", "OUT_B", "OUT2"), ("4", "VM", "Vs", "power_in"), ("8", "GND", "GND", "power_in"))
    clamps = [part(f"D{n}", diode, "Diode_THT:D_DO-41_SOD81_P10.16mm_Horizontal", ("1", "VM" if n % 2 else net), ("2", net if n % 2 else "GND"))
              for n, net in ((3, "OUT_A"), (4, "OUT_A"), (5, "OUT_B"), (6, "OUT_B"))]
    hits = [f for f in rules(design(u5, *clamps), "part.diode_type_mismatch") if "output clamps" in f.title]
    assert [(f.severity, f.refs) for f in hits] == ([(Severity.INFO, ("U5", "D3", "D4", "D5", "D6"))] if hit else [])


@pytest.mark.parametrize("value,footprint,dnp,want", [
    ("10M/0402(NC)", "Resistor_SMD:R_0603_1608Metric", True, Severity.INFO),
    ("100n 0805", "Capacitor_SMD:C_0603_1608Metric", False, Severity.WARNING),
    ("100n 0603", "Capacitor_SMD:C_0603_1608Metric", False, None),
    ("RC0402FR-0710KL", "Resistor_SMD:R_0603_1608Metric", False, None),   # a part number: _package_size_mismatch
    ("10k", "Resistor_SMD:R_0603_1608Metric", False, None)])
def test_case_size_written_in_the_value_against_the_footprint(value, footprint, dnp, want):
    comp = dataclasses.replace(part("R1", value, footprint, ("1", "A"), ("2", "B")), dnp=dnp)
    hits = [f.severity for f in rules(design(comp), "part.footprint_kind_mismatch") if "Value '" in f.title]
    assert hits == ([want] if want else [])
