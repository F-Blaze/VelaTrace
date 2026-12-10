"""High-speed pair timing rules: delay mismatch and via/layer mismatch inside a differential pair."""
from dataclasses import replace
import json
import os
from pathlib import Path

import pytest

from velatrace.audit_rules import check_pair_skew, check_pair_vias, run_heavy
from velatrace.copper import BoardCopper, Segment, Via, read_copper_file
from velatrace.findings import Severity
from velatrace.models import Component, DesignSnapshot, Pin

FIXTURE = Path(__file__).parent / "fixtures" / "copper" / "hs_board.kicad_pcb"
BENCH = Path(os.environ.get("VELATRACE_BENCH", Path.home() / "Documents" / "VelaTrace-bench"))
LAYERS = ("F.Cu", "B.Cu")


def track(net, length, layer="F.Cu", y=0.0):
    return Segment(net, layer, (0.0, y), (length, y), 0.2, length)


def via(net, x=0.0):
    return Via(net, (x, 0.0), LAYERS)


def board(*items):
    segments = tuple(item for item in items if isinstance(item, Segment))
    vias = tuple(item for item in items if isinstance(item, Via))
    copper = BoardCopper(LAYERS, 1.6, segments, vias, (), frozenset(), {}, {})
    return DesignSnapshot((), "fixture", copper=copper)


def ids(snapshot):
    return sorted(item.rule for item in check_pair_skew(snapshot) + check_pair_vias(snapshot))


def test_long_detour_on_one_line_is_reported_with_lengths_and_estimate():
    (finding,) = check_pair_skew(board(track("USB_D+", 30), track("USB_D-", 5, y=1)))
    assert finding.rule == "hs.pair.skew" and finding.nets == ("USB_D+", "USB_D-")
    assert "30.0 mm" in finding.evidence and "5.0 mm" in finding.evidence and " ps " in finding.evidence
    assert "estimate" in finding.evidence and "generic FR-4" in finding.evidence   # no layer models
    assert "USB" in finding.evidence and "full-speed USB" in finding.evidence
    assert "USB_D+" in finding.fix


def hs_part(ref, value, footprint, nets):
    return Component(ref, value, footprint, tuple(Pin(number, net) for number, net in nets.items()))


def hs_adapter_board(*parts, length=30):
    """A USB pair with a 30 mm / 5 mm skew and different via counts, on the given parts."""
    return replace(board(track("USB_D+", length), track("USB_D-", 5, y=1), via("USB_D+"), via("USB_D+", 1)),
                   components=parts)


def test_pair_that_reaches_only_a_charger_is_not_a_data_pair():
    connector = hs_part("J1", "USB4105", "Connector_USB:USB_C", {"A6": "USB_D+", "A7": "USB_D-"})
    charger = hs_part("U1", "BQ25792RQMR1", "Texas_RQM0029A_VQFN-HR-28", {"6": "USB_D+", "7": "USB_D-"})
    mcu = hs_part("U2", "USB2514B", "Package_DFN_QFN:QFN-36", {"32": "USB_D-", "33": "USB_D+"})  # high-speed hub
    assert ids(hs_adapter_board(connector)) == ["hs.pair.skew", "hs.pair.vias"]
    assert ids(hs_adapter_board(connector, charger)) == []
    assert ids(hs_adapter_board(connector, charger, mcu)) == ["hs.pair.skew", "hs.pair.vias"]
    assert ids(hs_adapter_board(connector, mcu)) == ["hs.pair.skew", "hs.pair.vias"]


def test_full_speed_only_usb_device_pair_is_quiet():
    connector = hs_part("J1", "USB4105", "Connector_USB:USB_C", {"A6": "USB_D+", "A7": "USB_D-"})
    for value in ("STM32G431", "RP2040", "ESP32-S3-WROOM-1", "CH340C", "ATmega32U4-AU", "CP2112", "PCM2912A"):
        fs = hs_part("U2", value, "Package_QFP:LQFP-48", {"32": "USB_D-", "33": "USB_D+"})
        assert ids(hs_adapter_board(connector, fs)) == [], value


def test_full_speed_device_behind_series_resistors_is_found():
    connector = hs_part("J1", "USB4105", "Connector_USB:USB_C", {"A6": "USB_D+", "A7": "USB_D-"})
    r1 = hs_part("R1", "27", "Resistor_SMD:R_0402", {"1": "USB_D+", "2": "/RP_DP"})
    r2 = hs_part("R2", "27", "Resistor_SMD:R_0402", {"1": "USB_D-", "2": "/RP_DM"})
    mcu = hs_part("U2", "RP2040", "Package_DFN_QFN:QFN-56", {"46": "/RP_DM", "47": "/RP_DP"})
    assert ids(hs_adapter_board(connector, r1, r2, mcu)) == []


def test_full_speed_device_behind_esd_array_and_choke_is_found():
    connector = hs_part("J1", "USB4105", "Connector_USB:USB_C", {"A6": "USB_D+", "A7": "USB_D-"})
    # An ESD array by an unknown part number: 6 pins, 4 signal nets, ground and VBUS.
    esd = hs_part("U5", "82400102", "Package_TO_SOT_SMD:SOT-23-6", {"4": "USB_D+", "6": "USB_D-", "3": "/2D+",
                                                                     "1": "/2D-", "2": "GND", "5": "VBUS"})
    choke = hs_part("L4", "744232090", "Inductor_SMD:L_CommonModeChoke", {"1": "/2D+", "2": "/2D-", "3": "/3D+",
                                                                           "4": "/3D-"})
    for value, quiet in (("CP2102N-A02-GQFN20", True), ("USB2514B", False)):
        chip = hs_part("U2", value, "Package_DFN_QFN:QFN-20", {"4": "/3D+", "5": "/3D-", "6": "/RXD", "7": "/TXD",
                                                               "8": "/RST", "9": "/SUSPEND"})
        assert (ids(hs_adapter_board(connector, esd, choke, chip)) == []) is quiet, value


def test_matched_pair_and_small_mismatch_are_quiet():
    assert ids(board(track("USB_D+", 20), track("USB_D-", 19, y=1))) == []


def test_unrouted_or_half_routed_pair_is_not_a_mismatch():
    assert ids(board(track("USB_D+", 30))) == []
    assert ids(board(track("USB_D+", 30), via("USB_D-"))) == []   # a via alone is not routed track


def test_non_high_speed_pair_is_ignored():
    assert ids(board(track("MOTOR_P", 40), track("MOTOR_N", 2, y=1), via("MOTOR_P"), via("MOTOR_P", 1))) == []


def test_netlist_without_copper_gives_nothing():
    assert ids(DesignSnapshot((), "netlist")) == []


def test_layer_change_on_one_line_only_is_reported():
    snapshot = board(track("USB_D+", 10), track("USB_D+", 2, "B.Cu"), via("USB_D+"), via("USB_D+", 1),
                     track("USB_D-", 12, y=1))
    (finding,) = check_pair_vias(snapshot)
    assert finding.rule == "hs.pair.vias" and finding.nets == ("USB_D+", "USB_D-")
    assert "USB_D+: 2 vias, track on B.Cu, F.Cu" in finding.evidence
    assert "USB_D-: 0 vias, track on F.Cu" in finding.evidence


def test_single_extra_via_on_same_layers_is_normal():
    # USB-C: one line usually drops through one via to tie the second pad row.
    snapshot = board(track("USB_D+", 10), track("USB_D+", 1, "B.Cu"), via("USB_D+"),
                     track("USB_D-", 10, y=1), track("USB_D-", 1, "B.Cu", y=1), via("USB_D-"), via("USB_D-", 1))
    assert ids(snapshot) == []


def test_saved_board_layer_mismatch_and_info_severity():
    snapshot = DesignSnapshot((), "fixture", copper=read_copper_file(FIXTURE))
    found = [item for item in run_heavy(snapshot, providers=()) if item.rule.startswith("hs.")]
    assert [item.rule for item in found] == ["hs.pair.vias"]   # D+ on F.Cu and B.Cu, D- on B.Cu only
    assert all(item.severity == Severity.INFO for item in found)   # beta until measured
    skewed = board(track("USB_D+", 30), track("USB_D-", 5, y=1))
    assert [(item.rule, item.severity) for item in run_heavy(skewed, providers=()) if item.rule.startswith("hs.")] \
        == [("hs.pair.skew", Severity.INFO)]


@pytest.mark.skipif(not (BENCH / "seeded" / "KEY_hs_pairs.json").is_file(), reason="VelaTrace-bench not present")
def test_seeded_bench_boards():
    for case in json.loads((BENCH / "seeded" / "KEY_hs_pairs.json").read_text(encoding="utf-8")):
        snapshot = replace(DesignSnapshot((), "bench"), copper=read_copper_file(BENCH / case["board"]))
        assert ids(snapshot) == sorted(case["expected_rules"]), case["id"]


def test_stm32_on_its_pa11_pa12_full_speed_phy_is_quiet():
    connector = hs_part("J3", "USB_C", "Connector_USB:USB_C", {"A6": "USB_D+", "A7": "USB_D-"})
    mcu = Component("U1", "STM32H743ZIT6", "Package_QFP:LQFP-144",
                    (Pin("103", "USB_D-", "PA11"), Pin("104", "USB_D+", "PA12")))
    board_ = replace(board(track("USB_D+", 30), track("USB_D-", 5, y=1), via("USB_D+"), via("USB_D+", 1)),
                     components=(connector, mcu))
    assert ids(board_) == []
    h7 = Component("U1", "STM32H743ZIT6", "Package_QFP:LQFP-144",
                   (Pin("103", "USB_D-", "PB14"), Pin("104", "USB_D+", "PB15")))
    assert ids(replace(board_, components=(connector, h7))) == []   # H7 OTG_HS has only the embedded FS PHY
    hs = Component("U1", "STM32F723IEK6", "Package_BGA:UFBGA-176",
                   (Pin("103", "USB_D-", "PB14"), Pin("104", "USB_D+", "PB15")))
    assert ids(replace(board_, components=(connector, hs))) != []   # F723: embedded high-speed PHY on PB14/PB15


def test_ethernet_pair_via_mismatch_is_not_reported():
    # 10/100 and gigabit line pairs run at 125 MBd through magnetics: a via's skew never matters (round 11, W5500).
    snapshot = board(track("ETH_TXP", 10), track("ETH_TXP", 2, "B.Cu"), via("ETH_TXP"), via("ETH_TXP", 1),
                     track("ETH_TXN", 12, y=1))
    assert check_pair_vias(snapshot) == []


def test_more_full_speed_only_usb_devices_are_quiet():
    connector = hs_part("J1", "USB4105", "Connector_USB:USB_C", {"A6": "USB_D+", "A7": "USB_D-"})
    for value in ("nRF52840-QIAA", "STM32WB55CG", "MCP2200", "FT201XS", "TPS25751D", "PIC32MX270F256B", "MKL26Z64"):
        fs = hs_part("U2", value, "Package_QFP:LQFP-48", {"32": "USB_D-", "33": "USB_D+"})
        assert ids(hs_adapter_board(connector, fs)) == [], value


def test_connector_named_usb1_is_not_the_chip_and_a_module_named_otherwise_is():
    connector = hs_part("USB1", "HRO-TYPE-C-31-M-12", "HRO-TYPE-C-31-M-12", {"6": "USB_D+", "7": "USB_D-"})
    mcu = hs_part("U1", "ATmega32U4-A", "Package_QFP:TQFP-44", {"4": "USB_D+", "3": "USB_D-"})
    module = hs_part("ESP32-S3-1", "ESP32-S3-WROOM-1", "RF_Module:ESP32-S3-WROOM-1U", {"14": "USB_D+", "13": "USB_D-"})
    assert ids(hs_adapter_board(connector, mcu)) == []
    assert ids(hs_adapter_board(connector, module)) == []


def test_full_speed_usb_behind_a_usb_switch_is_quiet():
    # bekantx: TS3USB30E picks STM32 or ESP32-S3 USB; 32blit: 74VHC4053 with its third channel reused as LCD_R4,
    # a BQ24295 charger reading D+/D- for BC1.2, and a USB socket with a U reference.
    connector = hs_part("U$3", "USBMICROB", "32blit:MICROB-USB", {"2": "USB_D-", "3": "USB_D+", "4": "USB_ID", "5": "GND"})
    charger = hs_part("U11", "BQ24295", "Package_DFN_QFN:QFN-24", {"2": "USB_D+", "3": "USB_D-"})
    mux = Component("U8", "74VHC4053AFT", "Package_SO:TSSOP-16", (
        Pin("15", "USB_D+", "Y-COM"), Pin("14", "USB_D-", "X-COM"), Pin("2", "/USB_MAIN_DP", "0Y"),
        Pin("12", "/USB_MAIN_DM", "0X"), Pin("4", "/LCD_R4", "Z-COM"), Pin("11", "/USB_SWAP", "A")))
    mcu = Component("STM32H750", "STM32H750VB", "Package_QFP:LQFP-100", (
        Pin("53", "/USB_MAIN_DM", "PB14"), Pin("54", "/USB_MAIN_DP", "PB15"), Pin("55", "/USB_SWAP", "PD8"),
        Pin("51", "USB_ID", "PB12"), Pin("60", "/LCD_R4", "PD13")))
    assert ids(hs_adapter_board(connector, charger, mux, mcu)) == []
    hub = hs_part("U2", "USB2514B", "Package_DFN_QFN:QFN-36", {"1": "/USB_MAIN_DP", "2": "/USB_MAIN_DM"})
    assert ids(hs_adapter_board(connector, charger, mux, mcu, hub)) == ["hs.pair.skew", "hs.pair.vias"]   # an HS hub behind it
    assert ids(hs_adapter_board(connector, mux)) == ["hs.pair.skew", "hs.pair.vias"]   # nothing behind the switch
    switch = Component("U8", "TS3USB30EDGSR", "Package_SO:TSSOP-10", (
        Pin("4", "USB_D+", "D+"), Pin("6", "USB_D-", "D-"), Pin("2", "/ST_DP", "D1+"), Pin("8", "/ST_DN", "D1-"),
        Pin("1", "/SEL", "S")))
    st = Component("U1", "STM32G0B1KBU6", "Package_DFN_QFN:QFN-32", (
        Pin("22", "/ST_DN", "PA11"), Pin("23", "/ST_DP", "PA12"), Pin("5", "/SEL", "PB0")))
    usb_c = hs_part("J1", "USB4105", "Connector_USB:USB_C", {"A6": "USB_D+", "A7": "USB_D-"})
    assert ids(hs_adapter_board(usb_c, switch, st)) == []


def test_analog_microphone_and_crystal_pairs_are_not_data_pairs():
    from velatrace.copper import NetClassInfo
    for p, n, net_class in (("U2_IN1P", "U2_IN1N", "MIC_DIFF"), ("/ADC_3/MK11_P", "/ADC_3/MK11_N", "Diff_100R"),
                            ("/XTAL_P", "/XTAL_N", "")):
        snapshot = board(track(p, 30), track(n, 5, y=1), via(p), via(p, 1))
        classes = {net: NetClassInfo(net_class) for net in (p, n)} if net_class else {}
        assert ids(replace(snapshot, copper=replace(snapshot.copper, net_classes=classes))) == [], p
    diff = {net: NetClassInfo("DIFF_90") for net in ("/LVDS_A_P", "/LVDS_A_N")}
    snapshot = board(track("/LVDS_A_P", 30), track("/LVDS_A_N", 5, y=1))
    assert ids(replace(snapshot, copper=replace(snapshot.copper, net_classes=diff))) == ["hs.pair.skew"]


def test_board_without_a_layer_list_still_gets_pair_checks():
    # plc77-glitcher: no copper layer list was read, so a via's span came out negative and both pair checks failed.
    snapshot = board(track("USB_D+", 30), track("USB_D-", 5, y=1), Via("USB_D+", (0.0, 0.0), ()))
    snapshot = replace(snapshot, copper=replace(snapshot.copper, layers=()))
    assert ids(snapshot) == ["hs.pair.skew"]
