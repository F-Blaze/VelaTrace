"""High-speed return-path checks: missing reference plane and layer change without a return via."""
from dataclasses import replace
import json
import os
from pathlib import Path
import unittest

from velatrace.audit_rules import check_return_plane, check_return_vias, run_heavy
from velatrace.copper import BoardCopper, FilledZone, Segment, Via, read_copper_file
from velatrace.findings import Severity
from velatrace.models import Component, DesignSnapshot, Pin
from velatrace.vela_electrical import LayerModel

FIXTURE = Path(__file__).parent / "fixtures" / "copper" / "hs_board.kicad_pcb"
BENCH = Path(os.environ.get("VELATRACE_BENCH", "C:/Users/Owner/Documents/VelaTrace-bench"))
FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
SQUARE = ((0, 0), (20, 0), (20, 20), (0, 20))


def seg(net, layer, start, end):
    import math
    return Segment(net, layer, start, end, 0.2, math.dist(start, end))


def model(name, kind):
    return LayerModel(name, kind, 0.2, None, 4.2, True)


def two_layer(kind, net="USB_D+"):
    return BoardCopper(("F.Cu", "B.Cu"), 1.6, (seg(net, "F.Cu", (0, 0), (10, 0)),), (), (), frozenset(),
                       {"F.Cu": model("F.Cu", kind), "B.Cu": model("B.Cu", kind)}, {})


def four_layer(*extra_vias, in2_net="GND"):
    """USB_D+ goes F.Cu -> B.Cu through a via at (5, 5); In1/In2 are planes filled with GND / in2_net."""
    kinds = {"F.Cu": "microstrip", "In1.Cu": "plane", "In2.Cu": "plane", "B.Cu": "microstrip"}
    return BoardCopper(
        FOUR, 1.6,
        (seg("USB_D+", "F.Cu", (0, 5), (5, 5)), seg("USB_D+", "B.Cu", (5, 5), (15, 5)),
         seg("USB_D-", "F.Cu", (0, 6), (4, 6))),   # its partner line, so USB_D+ is one line of a pair
        (Via("USB_D+", (5, 5), FOUR), *extra_vias),
        (FilledZone("GND", "In1.Cu", SQUARE), FilledZone(in2_net, "In2.Cu", SQUARE)),
        frozenset({"In1.Cu", "In2.Cu"}), {name: model(name, kind) for name, kind in kinds.items()}, {})


def snap(copper, *components):
    return DesignSnapshot(tuple(components), "fixture", copper=copper)


def hs_part(ref, value, footprint, nets):
    return Component(ref, value, footprint, tuple(Pin(number, net) for number, net in nets.items()))


def cap(ref, a, b, at):
    return Component(ref, "100nF", "Capacitor_SMD:C_0402", (Pin("1", a, position_mm=at), Pin("2", b, position_mm=at)))


class NoPlaneTests(unittest.TestCase):
    def test_unreferenced_layer_is_reported_with_length(self):
        found = check_return_plane(snap(two_layer("unreferenced")))
        self.assertEqual([f.rule for f in found], ["hs.return.no_plane"])
        self.assertEqual(found[0].nets, ("USB_D+",))
        self.assertIn("F.Cu 10.0 mm", found[0].evidence)
        self.assertIn("refill", found[0].evidence)

    def test_referenced_layer_and_crystal_nets_pass(self):
        self.assertEqual(check_return_plane(snap(two_layer("microstrip"))), [])
        self.assertEqual(check_return_plane(snap(two_layer("unreferenced", "XTAL_IN"))), [])

    def test_no_copper_means_no_findings(self):
        self.assertEqual(check_return_plane(snap(None)), [])
        self.assertEqual(check_return_vias(snap(None)), [])

    def test_local_fill_on_other_side_counts(self):
        # Round 4 (openshock): no layer is a plane, but a stored GND fill on B.Cu covers the route.
        def board(*fills):
            return replace(two_layer("unreferenced"), zones=fills)
        self.assertEqual(check_return_plane(snap(board(FilledZone("GND", "B.Cu", SQUARE)))), [])
        # A 6 mm break in the fill is below GAP_MM (8 mm): a pour cut near pads is normal.
        self.assertEqual(check_return_plane(snap(board(FilledZone("GND", "B.Cu", ((-1, -1), (4, -1), (4, 1), (-1, 1)))))), [])
        # A fill on the track's own layer is not a reference.
        own = check_return_plane(snap(board(FilledZone("GND", "F.Cu", SQUARE))))
        self.assertIn("no reference plane under it", own[0].title)


def usb_over(*fills, vias=(), nets=("USB_D+", "USB_D-")):
    """USB_D+ / USB_D- on F.Cu from x=0 to 40 (y=5 / 6), referenced to the In1.Cu plane."""
    kinds = {"F.Cu": "microstrip", "In1.Cu": "plane", "In2.Cu": "plane", "B.Cu": "microstrip"}
    return BoardCopper(FOUR, 1.6, (seg(nets[0], "F.Cu", (0, 5), (40, 5)), seg(nets[1], "F.Cu", (0, 6), (40, 6))),
                       vias, fills, frozenset({"In1.Cu", "In2.Cu"}),
                       {name: model(name, kind) for name, kind in kinds.items()}, {})


def with_hole(x0, x1, y0, y1):
    """Plane outline -1..41 x 0..10 with a rectangular hole bridged in from y=0, as KiCad saves it."""
    return FilledZone("GND", "In1.Cu", ((-1, 0), (x0, 0), (x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0),
                                        (x0, 0), (41, 0), (41, 10), (-1, 10)))


class PlaneGapTests(unittest.TestCase):   # issue #62
    def test_full_fill_passes(self):
        self.assertEqual(check_return_plane(snap(usb_over(FilledZone("GND", "In1.Cu", ((-1, 0), (41, 0), (41, 10), (-1, 10)))))), [])

    def test_gap_is_reported_with_its_length(self):
        found = check_return_plane(snap(usb_over(FilledZone("GND", "In1.Cu", ((-1, 0), (10, 0), (10, 10), (-1, 10))),
                                                 FilledZone("GND", "In1.Cu", ((30, 0), (41, 0), (41, 10), (30, 10))))))
        self.assertEqual([f.nets for f in found], [("USB_D+", "USB_D-")])   # one finding per pair
        self.assertIn("USB_D+ / USB_D- (usb) run 20.0 mm", found[0].title)
        self.assertIn("10.25, 5.00 mm", found[0].evidence)

    def test_bridged_hole_under_one_line(self):
        found = check_return_plane(snap(usb_over(with_hole(14, 26, 4.6, 5.4))))
        self.assertEqual([f.nets for f in found], [("USB_D+",)])
        self.assertIn("runs 12.0 mm", found[0].title)
        self.assertEqual(check_return_plane(snap(usb_over(with_hole(18, 23, 4.6, 5.4)))), [])  # 5 mm: below GAP_MM

    def test_antipad_at_own_via_passes(self):
        self.assertEqual(check_return_plane(snap(usb_over(with_hole(19.6, 20.4, 4.6, 5.4),
                                                          vias=(Via("USB_D+", (20, 5), FOUR),)))), [])

    def test_plane_by_layer_type_without_fill_is_trusted(self):
        self.assertEqual(check_return_plane(snap(usb_over())), [])

    def test_a_ground_zone_saved_unfilled_makes_plane_coverage_unknown(self):
        from dataclasses import replace as _replace
        gap = usb_over(FilledZone("GND", "In1.Cu", ((-1, 0), (10, 0), (10, 10), (-1, 10))))
        connector = hs_part("J1", "USB4105", "Connector_USB:USB_C", {"A6": "USB_D+", "A7": "USB_D-"})
        base = snap(gap, connector)
        self.assertEqual(len(check_return_plane(base)), 1)
        stale = _replace(base, copper=_replace(base.copper, unfilled_nets=frozenset({"GND"})))
        self.assertEqual(check_return_plane(stale), [])

    def test_usb_cc_and_ethernet_centre_taps_are_not_fast_lines(self):
        from velatrace.audit_rules import _SLOW_LINE
        for name in ("USBCC1", "CC2", "USB_CC1", "SBU1", "ETH_CT_RD", "ETH_CT"):
            self.assertTrue(_SLOW_LINE.search(name), name)
        for name in ("USB_D+", "ETH_TX+", "VCC", "CTRL", "SD_CLK"):
            self.assertFalse(_SLOW_LINE.search(name), name)

    def test_charger_only_pair_is_not_a_data_pair(self):
        gap = usb_over(FilledZone("GND", "In1.Cu", ((-1, 0), (10, 0), (10, 10), (-1, 10))))
        connector = hs_part("J1", "USB4105", "Connector_USB:USB_C", {"A6": "USB_D+", "A7": "USB_D-"})
        charger = hs_part("U1", "BQ25792RQMR1", "Texas_RQM0029A_VQFN-HR-28", {"6": "USB_D+", "7": "USB_D-"})
        esd = hs_part("D1", "USBLC6-2SC6", "Package_TO_SOT_SMD:SOT-23-6", {"1": "USB_D+", "3": "USB_D-"})
        self.assertEqual(check_return_plane(snap(gap, connector, charger, esd)), [])
        self.assertEqual(len(check_return_plane(snap(gap, connector))), 1)             # no IC: still a pair
        # The same pair reaching an MCU as well is a data pair, whatever else is on it.
        hub = hs_part("U2", "USB2514B", "Package_DFN_QFN:QFN-36", {"13": "USB_D-", "14": "USB_D+"})  # high-speed
        self.assertEqual(len(check_return_plane(snap(gap, connector, charger, hub))), 1)
        # Full-speed-only USB (12 Mbit/s) works without a plane under it: not reported, however long the gap.
        mcu = hs_part("U2", "ESP32-S3", "RF_Module:ESP32-S3-WROOM-1", {"13": "USB_D-", "14": "USB_D+"})
        self.assertEqual(check_return_plane(snap(gap, connector, mcu)), [])

    def test_chip_select_lines_are_not_return_path_checked(self):
        gap = usb_over(FilledZone("GND", "In1.Cu", ((-1, 0), (10, 0), (10, 10), (-1, 10))), nets=("QSPI_SS", "QSPI_SCLK"))
        found = check_return_plane(snap(gap))
        self.assertEqual([f.nets for f in found], [("QSPI_SCLK",)])

    def test_antenna_matching_nets_sit_over_a_deliberate_keepout(self):
        gap = usb_over(FilledZone("GND", "In1.Cu", ((-1, 0), (10, 0), (10, 10), (-1, 10))), nets=("RF_P", "RF_OUT"))
        antenna = hs_part("A1", "PCB loop 40x40", "NFC_PCB_Loop_40x40_4T", {"1": "LOOP_A", "2": "RF_OUT"})
        match = hs_part("R27", "2.7R", "Resistor_SMD:R_1206_3216Metric", {"1": "RF_P", "2": "LOOP_A"})
        shunt = hs_part("C36", "100pF", "Capacitor_SMD:C_0805_2012Metric", {"1": "RF_P", "2": "GND"})
        self.assertEqual(len(check_return_plane(snap(gap, shunt, match))), 2)          # no antenna: a gap is a gap (two nets, not a pair)
        self.assertEqual(check_return_plane(snap(gap, antenna, match, shunt)), [])      # RF_OUT on the antenna, RF_P via R27


class ReturnViaTests(unittest.TestCase):
    def test_layer_change_without_ground_via(self):
        found = check_return_vias(snap(four_layer(Via("GND", (10, 5), FOUR))))   # 5 mm away: too far
        self.assertEqual([f.rule for f in found], ["hs.return.via"])
        self.assertIn("5.00, 5.00 mm", found[0].title)
        self.assertIn("GND", found[0].title)

    def test_ground_via_3_5_mm_away_passes(self):
        self.assertEqual(check_return_vias(snap(four_layer(Via("GND", (8.5, 5), FOUR)))), [])

    def test_close_ground_via_passes(self):
        self.assertEqual(check_return_vias(snap(four_layer(Via("GND", (6, 5), FOUR)))), [])

    def test_ground_via_must_reach_both_planes(self):
        blind = Via("GND", (6, 5), ("F.Cu", "In1.Cu"))
        self.assertEqual(len(check_return_vias(snap(four_layer(blind)))), 1)

    def test_different_plane_nets_need_a_capacitor(self):
        copper = four_layer(Via("GND", (6, 5), FOUR), in2_net="+3V3")
        # No pad positions (netlist parts): cannot judge, stays silent.
        self.assertEqual(check_return_vias(snap(copper)), [])
        far = check_return_vias(snap(copper, cap("C1", "GND", "+3V3", (18, 18))))
        self.assertEqual(len(far), 1)
        self.assertIn("stitching capacitor", far[0].fix)
        self.assertEqual(check_return_vias(snap(copper, cap("C1", "GND", "+3V3", (6, 6)))), [])

    def test_fixture_board_is_clean(self):
        # Referenced layers, and the /USB_D+ through via only has F.Cu track on it: no layer change.
        snapshot = snap(read_copper_file(FIXTURE))
        self.assertEqual(check_return_plane(snapshot) + check_return_vias(snapshot), [])

    def test_rules_run_as_info(self):
        findings = run_heavy(snap(four_layer()), providers=())
        rules = {f.rule: f.severity for f in findings if f.rule.startswith("hs.return")}
        self.assertEqual(rules, {"hs.return.via": Severity.INFO})
        findings = run_heavy(snap(two_layer("unreferenced")), providers=())
        self.assertIn(("hs.return.no_plane", Severity.INFO), {(f.rule, f.severity) for f in findings})


@unittest.skipUnless((BENCH / "seeded" / "KEY_hs_return.json").is_file(), "VelaTrace-bench not present")
class BenchBoardTests(unittest.TestCase):
    def test_seeded_boards(self):
        for entry in json.loads((BENCH / "seeded" / "KEY_hs_return.json").read_text(encoding="utf-8")):
            with self.subTest(entry["id"]):
                snapshot = snap(read_copper_file(BENCH / entry["pcb"]))
                rules = {f.rule for f in check_return_plane(snapshot) + check_return_vias(snapshot)}
                self.assertTrue(set(entry["expected_rules"]) <= rules, rules)
                self.assertFalse(set(entry.get("absent_rules", ())) & rules, rules)


if __name__ == "__main__":
    unittest.main()


# ---- USB lines named after MCU pins (doorlink: /GPIO19, /U5_IO2 ...) ----

def hs2_usb_board(layer_kind="unreferenced", nets=("/U5_IO2", "/GPIO20")):
    """A D+ line on F.Cu through a 22 R series resistor, B.Cu without ground fill."""
    segs = (seg(nets[0], "F.Cu", (0, 0), (20, 0)), seg(nets[1], "F.Cu", (20, 0), (40, 0)))  # 20 mm each: past the full-speed limit
    return BoardCopper(("F.Cu", "B.Cu"), 1.6, segs, (), (), frozenset(),
                       {"F.Cu": model("F.Cu", layer_kind), "B.Cu": model("B.Cu", layer_kind)}, {})


def hs2_parts(antenna=False):
    parts = [Component("J2", "USB_C", "Connector_USB:USB_C", (Pin("A6", "/U5_IO2", name="D+"),)),
             Component("R34", "22", "Resistor_SMD:R_0603", (Pin("1", "/U5_IO2"), Pin("2", "/GPIO20"))),
             Component("U1", "USB3320C", "Package_DFN_QFN:QFN-32", (Pin("14", "/GPIO20", name="USB_D+"),))]   # HS PHY
    if antenna:
        parts.append(Component("AE1", "Antenna", "RF:Antenna", (Pin("1", "/U5_IO2"),)))
    return parts


class UsbPinTests(unittest.TestCase):
    def test_nets_named_after_mcu_pins_are_found_by_their_pin_names_through_the_series_resistor(self):
        found = check_return_plane(snap(hs2_usb_board(), *hs2_parts()))
        self.assertEqual(sorted(f.nets[0] for f in found), ["/GPIO20", "/U5_IO2"])
        self.assertIn("USB data", found[0].title)

    def test_without_usb_pin_names_nothing_is_guessed(self):
        plain = [Component("R34", "22", "Resistor_SMD:R_0603", (Pin("1", "/U5_IO2"), Pin("2", "/GPIO20")))]
        self.assertEqual(check_return_plane(snap(hs2_usb_board(), *plain)), [])

    def test_full_ground_fill_and_antenna_nets_stay_silent(self):
        full = replace(hs2_usb_board(), zones=(FilledZone("GND", "B.Cu", ((-1, -5), (45, -5), (45, 5), (-1, 5))),))
        self.assertEqual(check_return_plane(snap(full, *hs2_parts())), [])
        self.assertEqual(check_return_plane(snap(hs2_usb_board(), *hs2_parts(antenna=True))), [])


class ClockGuessTests(unittest.TestCase):
    """Round 6: a net named CLK is a fast clock only with a source behind it (ck4_ helpers)."""

    @staticmethod
    def ck4_fast(net, *components):
        from velatrace.audit_rules import _fast_nets
        return _fast_nets(snap(two_layer("unreferenced", net), *components))

    def test_ck4_sideband_suffix_is_not_a_clock(self):
        from velatrace.copper import interface_guess
        for net in ["/PCIe_CLK_nREQ", "PCIE_CLKREQ#", "CLK_REQ#", "CLK_EN", "CLK_OE"]:
            self.assertIsNone(interface_guess(net), net)
        self.assertEqual(interface_guess("CLK_N"), "clock")

    def test_ck4_gpio_clock_into_shift_register_is_not_fast(self):
        gpio = Component("U1", "ESP8266", "Module:ESP", (Pin("1", "/CLK", "GPIO14"),))
        shift = Component("U2", "74HC595", "Package_SO:SOIC-16", (Pin("11", "/CLK", "SRCLK"),))
        self.assertEqual(self.ck4_fast("/CLK", gpio, shift), {})
        self.assertEqual(check_return_plane(snap(two_layer("unreferenced", "/CLK"), gpio, shift)), [])

    def test_ck4_clock_pin_of_non_logic_ic_or_crystal_source_is_fast(self):
        phy = Component("U3", "LAN8720A", "Package_DFN_QFN:QFN-24", (Pin("5", "CLK_25M", "XTAL1"),))
        self.assertEqual(self.ck4_fast("CLK_25M", phy), {"CLK_25M": "clock"})
        osc = Component("X1", "25MHz", "Oscillator:Oscillator_SMD", (Pin("3", "CLK_25M"),))
        self.assertEqual(self.ck4_fast("CLK_25M", osc), {"CLK_25M": "clock"})
        xtal = Component("Y1", "25MHz", "Crystal:Crystal_SMD_3225", (Pin("1", "CLK_25M"),))
        self.assertEqual(self.ck4_fast("CLK_25M", xtal), {"CLK_25M": "clock"})
        self.assertEqual(self.ck4_fast("CLK_25M"), {})   # no source evidence at all


class NotFastTests(unittest.TestCase):
    def test_control_lines_port_pins_and_unused_nets_are_not_fast(self):
        from velatrace.copper import interface_guess
        for net in ("ETH_INT_N", "ETH_RX_TERM", "/PHY_RST", "SD_CD", "SD_DAT1_UNUSED", "USB_ID", "ETH_LED1", "RF0", "RF12",
                    "/ETH_MDIO", "HDMI_PWR"):
            self.assertIsNone(interface_guess(net), net)
        for net, interface in (("ETH_RX_N", "ethernet"), ("RF_IN1", "rf"), ("SD_DAT1", "sdio/sd"), ("ANT1", "rf")):
            self.assertEqual(interface_guess(net), interface, net)

    def test_usb_socket_pins_on_a_net_the_designer_named_otherwise_are_not_usb(self):
        from velatrace.audit_rules import _usb_pin_nets
        socket = hs_part("J4", "USB-A", "Connector_USB:USB_A", {"2": "/KBD_DATA", "3": "/KBD_CLK"})
        usb_socket = Component("J4", "USB-A", "Connector_USB:USB_A", (Pin("2", "/KBD_DATA", "D-"), Pin("3", "/KBD_CLK", "D+")))
        mcu_pins = Component("J1", "USB-C", "Connector_USB:USB_C", (Pin("A6", "/GPIO20", "D+"), Pin("A7", "Net-(J1-D-)", "D-")))
        self.assertEqual(_usb_pin_nets(snap(None, socket)), set())        # no pin names: nothing to go on
        self.assertEqual(_usb_pin_nets(snap(None, usb_socket)), set())    # PS/2 on a USB-A socket
        self.assertEqual(_usb_pin_nets(snap(None, mcu_pins)), {"/GPIO20", "Net-(J1-D-)"})


class FastNetOnPlaneTests(unittest.TestCase):
    def test_full_speed_usb_across_an_inner_plane_is_quiet(self):
        from velatrace.rules_copper import check_fast_net_on_plane
        kinds = {"F.Cu": "microstrip", "In1.Cu": "plane", "In2.Cu": "plane", "B.Cu": "microstrip"}
        copper = BoardCopper(FOUR, 1.6, (seg("USB_D+", "In2.Cu", (0, 5), (15, 5)), seg("USB_D-", "In2.Cu", (0, 6), (15, 6))),
                             (), (FilledZone("GND", "In1.Cu", SQUARE), FilledZone("+3V3", "In2.Cu", SQUARE)),
                             frozenset({"In1.Cu", "In2.Cu"}), {name: model(name, kind) for name, kind in kinds.items()}, {})
        connector = hs_part("J1", "USB4105", "Connector_USB:USB_C", {"A6": "USB_D+", "A7": "USB_D-"})
        hub = hs_part("U2", "USB2514B", "Package_DFN_QFN:QFN-36", {"32": "USB_D-", "33": "USB_D+"})
        mcu = hs_part("U2", "RP2040", "Package_DFN_QFN:QFN-56", {"47": "USB_D-", "46": "USB_D+"})
        self.assertEqual([f.rule for f in check_fast_net_on_plane(snap(copper, connector, hub))], ["hs.return.no_plane"])
        self.assertEqual(check_fast_net_on_plane(snap(copper, connector, mcu)), [])


class ReturnViaGroupingTests(unittest.TestCase):
    def test_several_vias_of_one_net_give_one_finding_listing_them(self):
        copper = four_layer()
        copper = replace(copper, segments=copper.segments + (seg("USB_D+", "B.Cu", (15, 5), (15, 15)),
                                                             seg("USB_D+", "F.Cu", (15, 15), (19, 15))),
                         vias=copper.vias + (Via("USB_D+", (15, 15), FOUR),))
        (found,) = check_return_vias(snap(copper))
        self.assertIn("at 2 places", found.title)
        self.assertIn("5.00, 5.00 mm", found.evidence)
        self.assertIn("15.00, 15.00 mm", found.evidence)


class SlowNamesTests(unittest.TestCase):
    def test_a_usb_net_class_does_not_make_uart_or_supply_nets_fast(self):
        from velatrace.audit_rules import _fast_nets
        from velatrace.copper import NetClassInfo, interface_guess
        for net in ("/RX_TX", "UART_TX", "TXD", "/TX_RX", "CTS"):
            self.assertIsNone(interface_guess(net, "USB"), net)
        self.assertEqual(interface_guess("/BRIDGE_A", "USB"), "usb")
        usb = NetClassInfo("USB")
        copper = replace(two_layer("unreferenced", "+5V_USB"), net_classes={"+5V_USB": usb})
        self.assertEqual(_fast_nets(snap(copper)), {})


class ReturnViaScopeTests(unittest.TestCase):
    def test_single_ended_sd_lines_and_ethernet_pairs_are_not_return_via_checked(self):
        for net, partner in (("SD_CLK", None), ("ETH_TX_P", "ETH_TX_N")):
            copper = four_layer()
            renamed = tuple(replace(item, net=net) if item.net == "USB_D+" else item for item in copper.segments)
            renamed = tuple(replace(item, net=partner) if item.net == "USB_D-" and partner else item for item in renamed
                            if item.net != "USB_D-" or partner)
            copper = replace(copper, segments=renamed, vias=(Via(net, (5, 5), FOUR),))
            self.assertEqual(check_return_vias(snap(copper)), [], net)


class FullSpeedPinNameTests(unittest.TestCase):
    def test_a_full_speed_chip_found_by_pin_names_is_quiet(self):
        parts = hs2_parts()
        parts[2] = Component("U1", "ESP32-S3", "Package_DFN_QFN:QFN-56", (Pin("14", "/GPIO20", name="USB_D+"),))
        self.assertEqual(check_return_plane(snap(hs2_usb_board(), *parts)), [])


class NotADataLineTests(unittest.TestCase):
    def test_nfc_loop_between_the_tag_coil_pins_is_an_antenna(self):
        # nfcwchsao: the /ANT net is the 13.56 MHz loop itself, from NT3H2211 LA to LB; no plane may sit under it.
        tag = Component("U1", "NT3H2211", "Package_SO:SO-8", (Pin("1", "/ANT", name="LA"), Pin("8", "/ANT", name="LB")))
        self.assertEqual(check_return_plane(snap(two_layer("unreferenced", "/ANT"), tag)), [])
        module = Component("U1", "ESP32-C3-MINI-1", "RF_Module:ESP32-C3-MINI-1", (Pin("1", "/ANT", name="ANT"),))
        self.assertEqual(len(check_return_plane(snap(two_layer("unreferenced", "/ANT"), module))), 1)   # a real RF feed

    def test_sd_line_with_no_chip_on_it_is_static(self):
        # example-pcb: SD_DAT1 joins only the card socket, a 47k pull-up and a TVS (card in 1-bit/SPI mode).
        socket = Component("J2", "microSD", "Connector_Card:microSD", (Pin("8", "SD_DAT1"),))
        pullup = Component("R14", "47k", "Resistor_SMD:R_0603", (Pin("1", "SD_3V3"), Pin("2", "SD_DAT1")))
        tvs = Component("D6", "PESD5V0U2BT", "Package_TO_SOT_SMD:SOT-23", (Pin("1", "SD_DAT1"), Pin("3", "GND")))
        self.assertEqual(check_return_plane(snap(two_layer("unreferenced", "SD_DAT1"), socket, pullup, tvs)), [])
        series = Component("R9", "22", "Resistor_SMD:R_0402", (Pin("1", "SD_DAT1"), Pin("2", "/MCU_DAT1")))
        mcu = Component("U1", "STM32F405RGT6", "Package_QFP:LQFP-64", (Pin("1", "/MCU_DAT1", name="PC9"),))
        found = check_return_plane(snap(two_layer("unreferenced", "SD_DAT1"), socket, pullup, tvs, series, mcu))
        self.assertEqual([f.nets for f in found], [("SD_DAT1",)])   # driven through its series resistor
        self.assertEqual(len(check_return_plane(snap(two_layer("unreferenced", "SD_DAT1")))), 1)   # no parts: unknown
