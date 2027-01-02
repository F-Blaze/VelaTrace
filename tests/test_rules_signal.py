"""Signal-mistake rules: crystal load capacitors, swapped USB D+/D-, output contention. Fire every time, stay quiet otherwise."""
import pytest

from velatrace.findings import Severity

from test_audit_rules import cap, design, exp4_spare, part, res, rules

XTAL_FP = "Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm"


def mcu(xin="OSC_IN", xout="OSC_OUT", value="STM32F103", ref="U1"):
    return part(ref, value, "Package_QFP:LQFP-48", ("5", "XI", xin), ("6", "XO", xout),
                ("1", "+3V3", "VDD"), ("2", "GND", "GND"), *exp4_spare())


def xtal2(ref="Y1", value="8MHz", a="XI", b="XO"):
    return part(ref, value, "Crystal:Crystal_SMD_3215-2Pin_3.2x1.5mm", ("1", a), ("2", b))


def xtal4(ref="Y1", value="8MHz"):
    return part(ref, value, XTAL_FP, ("1", "XI"), ("2", "GND"), ("3", "XO"), ("4", "GND"))


def crystal_found(*parts):
    return [(f.refs, f.nets) for f in rules(design(*parts), "crystal.load_caps_missing")]


def both_caps():
    return [cap("C1", "XI", "GND", "12pF"), cap("C2", "XO", "GND", "12pF")]


# --- crystal.load_caps_missing ------------------------------------------------------------------

@pytest.mark.parametrize("xin,xout", [
    ("OSC_IN", "OSC_OUT"), ("XIN", "XOUT"), ("XI", "XO"), ("PH0-OSC_IN(PH0)", "PH1-OSC_OUT(PH1)"),
    ("PC14-OSC32_IN", "PC15-OSC32_OUT"), ("XTAL1", "XTAL2"), ("XTAL_N", "XTAL_P"), ("PB6/XTAL1/TOSC1", "PB7/XTAL2/TOSC2"),
    ("XTAL_32K_P", "XTAL_32K_N"), ("OSC1", "OSC2"), ("OSC32_IN", "OSC32_OUT"), ("~{XIN}", "XOUT"), ("XTALI", "XTALO"),
    ("P1.00/XL1", "P1.01/XL2"), ("XC1", "XC2"), ("PF0", "PF1"), ("XTA", "XTB")])
def test_crystal_without_caps_fires_for_each_pin_spelling(xin, xout):
    assert crystal_found(mcu(xin, xout), xtal2()) == [(("Y1", "U1"), ("XI", "XO"))]


def test_crystal_four_pin_without_caps_fires():
    assert crystal_found(mcu(), xtal4()) == [(("Y1", "U1"), ("XI", "XO"))]


def test_crystal_x_prefix_fires():
    assert crystal_found(mcu(), xtal2("X1")) == [(("X1", "U1"), ("XI", "XO"))]


def test_crystal_with_one_cap_reports_only_the_other_net():
    assert crystal_found(mcu(), xtal2(), cap("C1", "XI", "GND", "12pF")) == [(("Y1", "U1"), ("XO",))]
    assert crystal_found(mcu(), xtal4(), cap("C2", "XO", "GND", "12pF")) == [(("Y1", "U1"), ("XI",))]


def test_crystal_cap_across_the_crystal_is_not_a_load_cap():
    assert crystal_found(mcu(), xtal2(), cap("C1", "XI", "XO", "12pF")) == [(("Y1", "U1"), ("XI", "XO"))]


@pytest.mark.parametrize("crystal", [xtal2(), xtal4()])
def test_crystal_with_both_caps_is_quiet(crystal):
    assert crystal_found(mcu(), crystal, *both_caps()) == []


def test_crystal_with_a_dnp_load_cap_is_quiet():
    dnp = cap("C1", "XI", "GND", "12pF")
    dnp = type(dnp)(dnp.reference, dnp.value, dnp.footprint, dnp.pins, dnp.fields, dnp=True)
    assert crystal_found(mcu(), xtal2(), dnp, cap("C2", "XO", "GND", "12pF")) == []


def test_active_oscillator_is_quiet():
    osc = part("Y1", "OSC 8MHz", "Oscillator:Oscillator_SMD_3225-4Pin", ("1", "+3V3", "OE"), ("2", "GND", "GND"),
               ("3", "XI", "OUT", "output"), ("4", "+3V3", "VDD", "power_in"))
    assert crystal_found(mcu(), osc) == []
    # A 4-pad part valued like an oscillator, even with plain passive pins and no supply pin.
    assert crystal_found(mcu(), part("Y1", "TCXO-26MHz", XTAL_FP, ("1", "XI"), ("2", "GND"), ("3", "GND"),
                                     ("4", "XO"))) == []
    assert crystal_found(mcu(), part("Y1", "8MHz", XTAL_FP, ("1", "XI", "OUT", "output"), ("2", "GND"), ("3", "XO"),
                                     ("4", "GND"))) == []


def test_ceramic_resonator_with_built_in_caps_is_quiet():
    resonator = part("Y1", "8MHz", "Crystal:Resonator_SMD_muRata_CSTxExxV-3Pin_3.0x1.1mm",
                     ("1", "XI"), ("2", "GND"), ("3", "XO"))
    assert crystal_found(mcu(), resonator) == []
    assert crystal_found(mcu(), part("Y1", "CSTCE8M00G55-R0", "Crystal:Crystal_SMD_3Pin", ("1", "XI"), ("2", "GND"),
                                     ("3", "XO"))) == []


@pytest.mark.parametrize("rtc", ["PCF8563", "DS1307", "RV-3028-C7", "PCF85063A", "MCP7940N"])
def test_watch_crystal_on_an_rtc_with_internal_caps_is_quiet(rtc):
    chip = part("U2", rtc, "Package_SO:SOIC-8", ("1", "XI", "OSCI"), ("2", "XO", "OSCO"), ("3", "+3V3", "VDD"),
                ("4", "GND", "GND"), *exp4_spare())
    assert crystal_found(chip, xtal2(value="32.768kHz")) == []
    # The same chip with an 8 MHz crystal is not the watch case.
    assert len(crystal_found(chip, xtal2(value="8MHz"))) == 1


def test_watch_crystal_on_an_mcu_still_fires():
    assert crystal_found(mcu("PC14-OSC32_IN", "PC15-OSC32_OUT"), xtal2(value="32.768kHz")) == [
        (("Y1", "U1"), ("XI", "XO"))]


@pytest.mark.parametrize("soc", ["nRF54L15", "BM15x", "EFR32BG22"])
def test_soc_with_internal_load_caps_is_quiet(soc):
    assert crystal_found(mcu("XL1", "XL2", value=soc), xtal2(value="32.768kHz")) == []


def test_crystal_quiet_when_not_on_oscillator_pins_or_without_ground_or_on_a_module():
    other = part("U1", "MCU", "Package_QFP:LQFP-48", ("5", "XI", "PA0"), ("6", "XO", "PA1"), ("1", "+3V3", "VDD"),
                 ("2", "GND", "GND"), *exp4_spare())
    assert crystal_found(other, xtal2()) == []
    half = part("U1", "MCU", "Package_QFP:LQFP-48", ("5", "XI", "XIN"), ("6", "XO", "PA1"), ("1", "+3V3", "VDD"),
                ("2", "GND", "GND"), *exp4_spare())
    assert crystal_found(half, xtal2()) == []
    assert crystal_found(mcu(), xtal2("Y1", "8MHz", "XI", "GND")) == []
    module = part("U1", "ESP32-WROOM", "RF_Module:ESP32-WROOM-32", ("5", "XI", "XIN"), ("6", "XO", "XOUT"))
    assert crystal_found(module, xtal2()) == []
    no_ground = part("U1", "MCU", "Package_QFP:LQFP-48", ("5", "XI", "XIN"), ("6", "XO", "XOUT"), *exp4_spare())
    assert crystal_found(no_ground, xtal2()) == []


def test_crystal_series_damping_resistor_net_is_quiet():
    assert crystal_found(mcu(), xtal2(a="XI", b="XO2"), res("R1", "XO", "XO2", "100")) == []


# --- usb.dp_dn_swapped --------------------------------------------------------------------------

def usb_ic(dp_net, dm_net, dp="DP", dm="DM", ref="U1", value="STM32F072"):
    return part(ref, value, "Package_QFP:LQFP-48", ("1", dp_net, dp), ("2", dm_net, dm), ("3", "+3V3", "VDD"),
                ("4", "GND", "GND"), *exp4_spare())


def usb_conn(dp_net, dm_net, dp="D+", dm="D-", ref="J1"):
    return part(ref, "USB_B_Micro", "Connector_USB:USB_Micro-B_Molex", ("2", dm_net, dm), ("3", dp_net, dp),
                ("5", "GND", "GND"))


def usb_found(*parts):
    return [(f.refs, f.nets) for f in rules(design(*parts), "usb.dp_dn_swapped")]


@pytest.mark.parametrize("net,pin", [("USB_DP", "DM"), ("USB_D+", "D-"), ("D+", "DN"), ("DP", "USB_DM"),
                                     ("D_P", "D-"), ("/usb/USB_DP", "USB_D-"), ("USB1_DP", "DMINUS")])
def test_ic_side_swap_fires(net, pin):
    assert usb_found(usb_ic("OTHER", net, dp="X1", dm=pin)) == [(("U1",), (net,))]


@pytest.mark.parametrize("net,pin", [("USB_DM", "DP"), ("USB_D-", "D+"), ("D-", "DP"), ("DM", "USB_DP"),
                                     ("D_N", "D+"), ("DN", "DP")])
def test_net_named_minus_on_a_plus_pin_fires(net, pin):
    assert usb_found(usb_ic(net, "OTHER", dp=pin, dm="X1")) == [(("U1",), (net,))]


def test_connector_side_swap_fires():
    assert usb_found(usb_conn("USB_DM", "USB_DP")) == [(("J1",), ("USB_DM",)), (("J1",), ("USB_DP",))]
    assert usb_found(usb_conn("USB_DP", "USB_DM", dp="D-", dm="D+")) == [(("J1",), ("USB_DM",)), (("J1",), ("USB_DP",))]


def test_connector_dplus_and_ic_dminus_on_an_unnamed_net_fire():
    swapped = usb_ic("Net-(J1-D+)", "Net-(J1-D-)", dp="DM", dm="DP")
    assert [f.refs for f in rules(design(usb_conn("Net-(J1-D+)", "Net-(J1-D-)"), swapped),
                                  "usb.dp_dn_swapped")] == [("J1", "U1"), ("J1", "U1")]


def test_correct_wiring_is_quiet():
    straight = (usb_conn("USB_DP", "USB_DM"), usb_ic("USB_DP", "USB_DM"))
    assert usb_found(*straight) == []
    assert usb_found(usb_conn("Net-(J1-D+)", "Net-(J1-D-)"), usb_ic("Net-(J1-D+)", "Net-(J1-D-)")) == []
    assert usb_found(usb_conn("D+", "D-"), usb_ic("D+", "D-", dp="PA12/USB_DP", dm="PA11/USB_DM")) == []


def test_usb_c_double_row_and_hub_variants_are_quiet():
    c = part("J1", "USB_C", "Connector_USB:USB_C_Receptacle", ("A6", "D+", "D+"), ("B6", "D+", "D+"),
             ("A7", "D-", "D-"), ("B7", "D-", "D-"), ("A12", "GND", "GND"))
    assert usb_found(c, usb_ic("D+", "D-", dp="DP1", dm="DM1")) == []


def test_esd_array_pins_and_neutral_names_are_quiet():
    esd = part("U3", "USBLC6-2SC6", "Package_TO_SOT_SMD:SOT-23-6", ("1", "USB_DP", "IO1"), ("3", "USB_DM", "IO2"),
               ("2", "GND", "GND"))
    assert usb_found(esd, usb_ic("USB_DP", "USB_DM")) == []
    tvs = part("D1", "TPD2E001", "Package_TO_SOT_SMD:SOT-23-6", ("1", "USB_DP", "D-"), ("2", "USB_DM", "D+"))
    assert usb_found(tvs, usb_ic("USB_DP", "USB_DM")) == []
    assert usb_found(usb_ic("USB_DP", "USB_DM", dp="PA12", dm="PA11")) == []
    assert usb_found(usb_ic("USB_DP", "USB_DM", dp="1D+", dm="1D-")) == []


def test_charger_strap_of_dplus_to_dminus_on_one_connector_is_quiet():
    assert usb_found(usb_conn("DCP", "DCP")) == []


def test_non_usb_dp_names_are_quiet():
    display = part("U1", "SEVENSEG", "Package_DIP:DIP-16", ("1", "DP_AUX_N", "DP"), ("2", "X", "DM"), *exp4_spare())
    assert usb_found(display) == []


# --- net.output_contention ----------------------------------------------------------------------

def driver(ref, net, pin="Y", kind="output", value="74HC04", unit_pins=()):
    return part(ref, value, "Package_SO:SOIC-14", ("1", net, pin, kind), *unit_pins, ("7", "GND", "GND", "power_in"),
                ("14", "+3V3", "VCC", "power_in"))


def contention(*parts):
    return [(f.refs, f.nets) for f in rules(design(*parts), "net.output_contention")]


def test_two_push_pull_outputs_on_one_net_fire():
    assert contention(driver("U1", "SIG"), driver("U2", "SIG")) == [(("U1", "U2"), ("SIG",))]
    assert contention(driver("U1", "SIG", "Q"), driver("U2", "SIG", "OUT"), driver("U3", "SIG", "1Y")) == [
        (("U1", "U2", "U3"), ("SIG",))]
    assert contention(driver("U1", "Net-(U1-Y)"), driver("U2", "Net-(U1-Y)", "Q", "output+no_connect")) == [
        (("U1", "U2"), ("Net-(U1-Y)",))]


def test_only_chips_and_modules_count_as_drivers():
    slots = [part(ref, "ISA", "Connector_PCBEdge:BUS_AT", ("28", "ALE", "ALE", "output")) for ref in ("J1", "J2")]
    keys = [part(ref, "Key", "Button_Switch_Keyboard:SW", ("1", "COL1", "Col", "output")) for ref in ("SW1", "SW2")]
    clocks = [part(ref, "50MHz", "Oscillator:SMD", ("3", "CLK", "OUT", "output")) for ref in ("X1", "X2")]
    assert contention(*slots, *keys, *clocks) == []
    assert contention(*slots, driver("U1", "ALE")) == []
    module = part("U2", "ESP32-WROOM-32", "RF_Module:ESP32-WROOM-32", ("35", "TX", "TXD0", "output"))
    assert contention(module, driver("U1", "TX")) == [(("U1", "U2"), ("TX",))]


def test_output_against_inputs_is_quiet():
    assert contention(driver("U1", "SIG"), driver("U2", "SIG", "A", "input"), driver("U3", "SIG", "B", "input")) == []


@pytest.mark.parametrize("kind", ["open_collector", "open_emitter", "tri_state", "bidirectional", "power_out",
                                  "passive", "unspecified"])
def test_other_driver_types_are_quiet(kind):
    assert contention(driver("U1", "SIG"), driver("U2", "SIG", "Y", kind)) == []
    assert contention(driver("U1", "SIG", kind=kind), driver("U2", "SIG", kind=kind)) == []


def test_multi_unit_ic_wired_in_parallel_is_quiet():
    gates = part("U1", "74HC04", "Package_SO:SOIC-14", ("2", "SIG", "1Y", "output"), ("4", "SIG", "2Y", "output"),
                 ("7", "GND", "GND", "power_in"), ("14", "+3V3", "VCC", "power_in"))
    assert contention(gates) == []


def test_outputs_behind_a_series_resistor_are_different_nets_and_quiet():
    assert contention(driver("U1", "A"), driver("U2", "B"), res("R1", "A", "B", "100")) == []


def test_wired_or_flag_lines_and_pull_ups_are_quiet():
    assert contention(driver("U1", "IRQ", "INT"), driver("U2", "IRQ", "ALERT")) == []
    assert contention(driver("U1", "SIG"), driver("U2", "SIG"), res("R1", "SIG", "+3V3", "10k")) == []


def test_output_pins_on_supply_or_ground_nets_are_quiet():
    assert contention(driver("U1", "+3V3", "VOUT"), driver("U2", "+3V3", "VOUT")) == []


def test_dnp_driver_is_quiet():
    off = driver("U2", "SIG")
    off = type(off)(off.reference, off.value, off.footprint, off.pins, off.fields, dnp=True)
    assert contention(driver("U1", "SIG"), off) == []


def test_wch_usb_chip_with_internal_load_caps_is_quiet():
    """A CH334-class hub or CH340-class bridge has on-chip crystal load capacitors."""
    import velatrace.rules_signal as rs
    assert rs._INTERNAL_CAPS.search("CH334F") and rs._INTERNAL_CAPS.search("CH340C")
    assert not rs._INTERNAL_CAPS.search("STM32F103") and not rs._INTERNAL_CAPS.search("ATCH3400")


# --- bus.polarity_swapped -----------------------------------------------------------------------

def can_ic(h_net, l_net, h="CANH", l="CANL", ref="U1", value="TCAN1044"):
    return part(ref, value, "Package_SO:SOIC-8", ("7", h_net, h), ("6", l_net, l), ("3", "+5V", "VCC"),
                ("2", "GND", "GND"), ("1", "TXD_NET", "TXD"), ("4", "RXD_NET", "RXD"))


def can_conn(h_net="/CAN_H", l_net="/CAN_L"):
    return part("J2", "Conn_01x02", "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical",
                ("1", h_net, "1"), ("2", l_net, "2"))


def bus_found(*parts):
    return [(f.severity, f.refs, f.nets) for f in rules(design(*parts), "bus.polarity_swapped")]


def test_can_swapped_lines_fire_once_per_transceiver_with_the_connector():
    hits = rules(design(can_ic("/CAN_L", "/CAN_H"), can_conn()), "bus.polarity_swapped")
    assert [(f.severity, f.refs, f.nets) for f in hits] == [
        (Severity.ERROR, ("U1", "J2"), ("/CAN_L", "/CAN_H"))]
    assert "pin 7 (CANH) on CAN_L" in hits[0].evidence and "pin 6 (CANL) on CAN_H" in hits[0].evidence


@pytest.mark.parametrize("h_net,l_net,h,l", [("CANL", "CANH", "CANH", "CANL"), ("CAN_L", "CAN_H", "CAN_H", "CAN_L"),
                                             ("CAN-", "CAN+", "CANH", "CANL"), ("CAN1_L", "CAN1_H", "CANH1", "CANL1"),
                                             ("CANH", "CANL", "CANL", "CANH")])
def test_can_swap_fires_for_each_spelling(h_net, l_net, h, l):
    assert len(bus_found(can_ic(h_net, l_net, h=h, l=l))) == 1


def test_can_one_swapped_pin_fires_when_the_other_net_is_named():
    assert len(bus_found(can_ic("/CAN_L", "/CAN_L"))) == 1


def test_can_correct_wiring_and_ambiguous_names_are_quiet():
    assert bus_found(can_ic("/CAN_H", "/CAN_L"), can_conn()) == []
    assert bus_found(can_ic("CANH_CANL_BUS", "CAN_BUS_B")) == []  # both tokens in one name, and none
    assert bus_found(can_ic("BUS_P", "BUS_N")) == []
    assert bus_found(can_ic("/CAN_L", "/CAN_H", h="TXD1", l="RXD1")) == []  # pins not named for the bus


def test_can_single_swapped_pin_next_to_an_unnamed_net_is_quiet():
    assert bus_found(can_ic("/CAN_L", "Net-(U1-CANL)")) == []


def test_can_esd_choke_and_connector_pins_are_quiet():
    esd = part("U3", "ESDCAN24", "Package_TO_SOT_SMD:SOT-23", ("1", "/CAN_H", "CANL"), ("2", "/CAN_L", "CANH"),
               ("3", "GND", "GND"))
    choke = part("U4", "ACT45B-510", "Inductor_SMD:L_Choke", ("1", "/CAN_H", "CANL"), ("2", "/CAN_L", "CANH"))
    conn = part("J3", "CAN_Conn", "Connector_PinHeader_2.54mm:PinHeader_1x03", ("1", "/CAN_H", "CANL"),
                ("2", "/CAN_L", "CANH"), ("3", "GND", "GND"))
    assert bus_found(esd, choke, conn, can_ic("/CAN_H", "/CAN_L")) == []


def rs485_ic(a_net, b_net, a="A", b="B", ref="U2", value="MAX485"):
    return part(ref, value, "Package_SO:SOIC-8", ("6", a_net, a), ("7", b_net, b), ("1", "RXD_NET", "RO"),
                ("2", "RE_NET", "~{RE}"), ("3", "DE_NET", "DE"), ("4", "TXD_NET", "DI"), ("8", "+5V", "VCC"),
                ("5", "GND", "GND"))


@pytest.mark.parametrize("a_net,b_net", [("RS485_B", "RS485_A"), ("/RS485B", "/RS485A"), ("485_B", "485_A")])
def test_rs485_swapped_lines_fire(a_net, b_net):
    assert bus_found(rs485_ic(a_net, b_net)) == [(Severity.ERROR, ("U2",), (a_net, b_net))]


def test_rs485_single_swapped_pin_next_to_an_unnamed_net_is_quiet():
    assert bus_found(rs485_ic("RS485_B", "Net-(U2-B)")) == []


def test_rs485_correct_wiring_ambiguous_names_and_other_pin_names_are_quiet():
    assert bus_found(rs485_ic("RS485_A", "RS485_B")) == []
    assert bus_found(rs485_ic("/A", "/B")) == []  # bare A/B net names are too ambiguous
    assert bus_found(rs485_ic("RS485_B", "RS485_A", a="A1", b="B1")) == []
    assert bus_found(rs485_ic("RS485_B", "RS485_A", a="Y", b="Z")) == []
    assert bus_found(rs485_ic("RS485_B", "RS485_A", a="", b="")) == []
    assert bus_found(rs485_ic("RS485_AB", "RS485_A_B")) == []


def test_rs485_a_b_pins_without_transceiver_control_pins_are_quiet():
    mux = part("U5", "74HC157", "Package_SO:SOIC-16", ("1", "RS485_B", "A"), ("2", "RS485_A", "B"),
               ("8", "GND", "GND"), ("16", "+5V", "VCC"))
    assert bus_found(mux) == []


def test_shared_spi_miso_is_not_contention():
    from test_audit_rules import design, part, rules
    a = part("U7", "MCP2518FD", "Package_SO:SOIC-14", ("1", "/SPI_MISO", "SDO", "output"), ("2", "/CS1", "~{CS}", "input"))
    b = part("U9", "MCP2518FD", "Package_SO:SOIC-14", ("1", "/SPI_MISO", "SDO", "output"), ("2", "/CS2", "~{CS}", "input"))
    assert rules(design(a, b), "net.output_contention") == []
    c = part("U7", "74HC04", "Package_SO:SOIC-14", ("2", "/X", "Y1", "output"))
    d = part("U9", "74HC04", "Package_SO:SOIC-14", ("2", "/X", "Y1", "output"))
    assert [f.rule for f in rules(design(c, d), "net.output_contention")] == ["net.output_contention"]


# --- usb.dp_dn_swapped through a flow-through ESD array -------------------------------------------

def usblc(l1, l6, l3, l4, value="USBLC6-2SC6"):
    return part("U9", value, "Package_TO_SOT_SMD:SOT-23-6", ("1", l1, "I/O1"), ("2", "GND", "GND"),
                ("3", l3, "I/O2"), ("4", l4, "I/O2"), ("5", "VBUS", "VBUS"), ("6", l6, "I/O1"))


def test_swap_through_usblc6_fires():
    conn = usb_conn("A_DP", "A_DM")
    chip = usb_ic("C_DP", "C_DM")  # the array crosses the lines: D+ lands on the chip's DM pin
    esd = usblc("A_DP", "C_DM", "A_DM", "C_DP")
    assert sorted(usb_found(conn, esd, chip)) == [(("J1", "U1"), ("A_DM", "C_DP")), (("J1", "U1"), ("A_DP", "C_DM"))]


def test_straight_through_usblc6_is_quiet():
    conn = usb_conn("A_DP", "A_DM")
    assert usb_found(conn, usblc("A_DP", "C_DP", "A_DM", "C_DM"), usb_ic("C_DP", "C_DM")) == []


def test_non_flow_through_esd_array_does_not_join_nets():
    srv = part("U9", "SRV05-4", "Package_TO_SOT_SMD:SOT-23-6", ("1", "A_DP", "IO1"), ("6", "C_DM", "IO4"),
               ("3", "A_DM", "IO2"), ("4", "C_DP", "IO3"), ("2", "GND", "GND"))
    assert usb_found(usb_conn("A_DP", "A_DM"), srv, usb_ic("C_DM", "C_DP")) == []


# --- uart.tx_to_tx ------------------------------------------------------------------------------

def uart_chip(ref, net, pin, value="CH340K", extra=()):
    return part(ref, value, "Package_SO:SOIC-16", ("1", net, pin), ("2", "GND", "GND"), *extra, *exp4_spare())


def uart_found(*parts):
    return [(f.refs, f.nets) for f in rules(design(*parts), "uart.tx_to_tx")]


@pytest.mark.parametrize("a,b", [("TXD", "U0TXD"), ("TX", "TXD0"), ("UART1_TX", "PA9/USART1_TX"),
                                 ("RXD", "U0RXD"), ("RX", "UART0_RX")])
def test_same_direction_uart_pins_fire(a, b):
    assert uart_found(uart_chip("U1", "N", a), uart_chip("U2", "N", b, "ESP32-C3")) == [(("U1", "U2"), ("N",))]


def test_tx_to_tx_through_a_1k_series_resistor_fires():
    found = uart_found(uart_chip("U1", "A", "TXD", "CP2104"), res("R4", "A", "B", "1k"),
                       uart_chip("U2", "B", "TXD0", "ESP32"))
    assert found == [(("U1", "U2"), ("A", "B"))]


def test_crossed_uart_is_quiet():
    assert uart_found(uart_chip("U1", "A", "TXD"), uart_chip("U2", "A", "RXD", "ESP32"),
                      uart_chip("U3", "B", "RXD"), uart_chip("U4", "B", "TXD0", "ESP32")) == []


def test_uart_tx_quiet_cases():
    mcu = uart_chip("U2", "N", "TXD0", "ESP32")
    assert uart_found(uart_chip("U1", "N", "TXD", "TJA1050"), mcu) == []  # CAN transceiver
    assert uart_found(uart_chip("U1", "N", "TXD", "THVD1450"), mcu) == []  # RS-485
    assert uart_found(uart_chip("U1", "CAN_TX", "TXD"), uart_chip("U2", "CAN_TX", "TXD0", "ESP32")) == []
    assert uart_found(uart_chip("U1", "A", "TXD"), res("R1", "A", "B", "10k"), uart_chip("U2", "B", "TXD0")) == []
    assert uart_found(uart_chip("U1", "N", "TX_EN"), uart_chip("U2", "N", "TXEN", "ESP32")) == []
    assert uart_found(uart_chip("U1", "N", "RTS/TX"), mcu) == []
    conn = part("J2", "Conn", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "N", "TXD"), ("2", "GND", "GND"))
    assert uart_found(uart_chip("U1", "N", "TXD"), conn) == []  # connectors are not judged


def test_two_receivers_on_one_transmitter_or_connector_are_quiet():
    tx = uart_chip("U1", "N", "TXD")
    assert uart_found(tx, uart_chip("U2", "N", "RXD", "ESP32"), uart_chip("U3", "N", "RX", "STM32")) == []
    conn = part("J2", "Conn", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "N", "TXD"), ("2", "GND", "GND"))
    assert uart_found(conn, uart_chip("U2", "N", "RXD"), uart_chip("U3", "N", "RX", "STM32")) == []


def test_large_uart_series_resistors_fire_once_per_board():
    bridge = part("U10", "CH340C", "Package_SO:SOIC-16", ("2", "A", "TXD"), ("3", "D", "RXD"), ("1", "GND", "GND"),
                  *exp4_spare())
    esp = part("U6", "ESP32-WROOM-32", "RF_Module:ESP32-WROOM-32", ("34", "B", "RXD0/IO3"), ("35", "C", "TXD0/IO1"),
               ("1", "GND", "GND"), *exp4_spare())
    hits = rules(design(bridge, esp, res("R5", "A", "B", "81K"), res("R6", "C", "D", "81K")), "uart.tx_to_tx")
    assert [(f.severity, f.refs, f.nets) for f in hits] == [
        (Severity.WARNING, ("R5", "U10", "U6", "R6"), ("A", "B", "C", "D"))]


@pytest.mark.parametrize("ohms", ["4.7k", "22k", "0"])
def test_ordinary_uart_series_resistor_is_quiet(ohms):
    assert uart_found(uart_chip("U1", "A", "TXD"), res("R1", "A", "B", ohms), uart_chip("U2", "B", "RXD0", "ESP32")) == []


def test_large_resistor_between_shared_or_non_uart_nets_is_quiet():
    header = part("J2", "Conn", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "A", "TXD"), ("2", "GND", "GND"))
    shared = (uart_chip("U1", "A", "TXD"), header, res("R1", "A", "B", "100k"), uart_chip("U2", "B", "RXD0", "ESP32"))
    assert uart_found(*shared) == []
    assert uart_found(uart_chip("U1", "A", "TXD"), res("R1", "A", "B", "100k"), uart_chip("U2", "B", "IO5", "ESP32")) == []


def test_unfed_receivers_on_one_net_fire():
    assert uart_found(uart_chip("U1", "N", "RXD"), uart_chip("U2", "N", "RX", "STM32"),
                      res("R1", "N", "+3V3", "10k")) == [(("U1", "U2"), ("N",))]


# --- crystal.load_caps_value --------------------------------------------------------------------

def value_found(*parts):
    return [(f.severity, f.refs) for f in rules(design(*parts), "crystal.load_caps_value")]


def caps2(a="12pF", b="12pF"):
    return [cap("C1", "XI", "GND", a), cap("C2", "XO", "GND", b)]


@pytest.mark.parametrize("a,b,bad", [("100pF", "100pF", ("C1", "C2")), ("2.2pF", "2.2pF", ("C1", "C2")),
                                     ("22pF", "100pF", ("C2",)), ("0.1uF", "22pF", ("C1",)), ("47.1pF", "22pF", ("C1",))])
@pytest.mark.parametrize("crystal", [xtal2, xtal4])
def test_crystal_load_cap_value_fires(crystal, a, b, bad):
    assert value_found(mcu(), crystal(), *caps2(a, b)) == [(Severity.WARNING, ("Y1", *bad))]


@pytest.mark.parametrize("a,b", [("22pF", "22pF"), ("6pF", "33pF"), ("47pF", "47pF"), ("4pF", "4pF"), ("12pF", "15pF")])
def test_crystal_load_cap_value_quiet_in_range(a, b):
    assert value_found(mcu(), xtal2(), *caps2(a, b)) == []


def test_crystal_load_cap_value_quiet_for_oscillators_and_unclear_caps():
    osc = part("Y1", "OSC 8MHz", "Oscillator:Oscillator_SMD_3225-4Pin", ("1", "+3V3", "OE"), ("2", "GND", "GND"),
               ("3", "XI", "OUT", "output"), ("4", "+3V3", "VDD", "power_in"))
    assert value_found(mcu(), osc, *caps2("100pF", "100pF")) == []
    assert value_found(mcu(), part("Y1", "8MHz", XTAL_FP, ("1", "XI", "OUT", "output"), ("2", "GND"),
                                   ("3", "XO"), ("4", "+3V3", "VDD", "power_in")), *caps2("100pF", "100pF")) == []
    # not to ground, only one side, DNP, unparsable, or two capacitors on a pin
    assert value_found(mcu(), xtal2(), cap("C1", "XI", "XO", "100pF"), cap("C2", "XO", "XI", "100pF")) == []
    assert value_found(mcu(), xtal2(), cap("C1", "XI", "GND", "100pF")) == []
    dnp = cap("C1", "XI", "GND", "100pF")
    dnp = type(dnp)(dnp.reference, dnp.value, dnp.footprint, dnp.pins, dnp.fields, dnp=True)
    assert value_found(mcu(), xtal2(), dnp, cap("C2", "XO", "GND", "100pF")) == []
    assert value_found(mcu(), xtal2(), *caps2("~", "100pF")) == []
    assert value_found(mcu(), xtal2(), *caps2("100pF", "100pF"), cap("C3", "XI", "GND", "10pF")) == []


def test_crystal_load_cap_value_low_frequency_crystals():
    assert value_found(mcu(), xtal2(value="455kHz"), *caps2("100pF", "100pF")) == []
    assert len(value_found(mcu(), xtal2(value="32.768kHz"), *caps2("100pF", "100pF"))) == 1


# --- bus.polarity_swapped on a D-sub 9 CAN connector --------------------------------------------

DSUB_FP = "Connector_Dsub:DSUB-9_Male_Horizontal_P2.77x2.84mm_EdgePinOffset9.90mm_Housed_MountingHolesOffset11.32mm"


def db9(p2, p7, value="DB9", footprint=DSUB_FP, count=9):
    nets = {"2": p2, "7": p7, "3": "GND"}
    return part("J4", value, footprint, *[(str(n), nets.get(str(n), "")) for n in range(1, count + 1)])


@pytest.mark.parametrize("p2,p7", [("/CAN_H", "/CAN_L"), ("CANH", "CANL"), ("CAN1_H", "CAN1_L")])
def test_dsub_can_swapped_fires(p2, p7):
    hits = rules(design(db9(p2, p7)), "bus.polarity_swapped")
    assert [(f.severity, f.refs) for f in hits] == [(Severity.ERROR, ("J4",))]


@pytest.mark.parametrize("value,fp", [("DE9", "Connector:X"), ("Conn", "Connector_Dsub:DSUB-9_Female_Horizontal"),
                                      ("D-Sub DE-9", "Connector:X")])
def test_dsub_can_swapped_fires_for_each_spelling(value, fp):
    assert len(bus_found(db9("/CAN_H", "/CAN_L", value=value, footprint=fp))) == 1


@pytest.mark.parametrize("p2,p7", [("/CAN_L", "/CAN_H"), ("/CAN_L", ""), ("", "/CAN_L"), ("/CAN_H", "/GPIO"),
                                   ("/CAN_H", "/CAN_H"), ("/CAN_H", "/CAN_L_CAN_H"), ("/TX", "/RX"), ("", "")])
def test_dsub_can_correct_or_unlabelled_is_quiet(p2, p7):
    assert bus_found(db9(p2, p7)) == []


def test_dsub_can_quiet_for_other_connectors():
    assert bus_found(db9("/CAN_H", "/CAN_L", value="DB15", footprint="Connector_Dsub:DSUB-15_Female", count=15)) == []
    assert bus_found(db9("/CAN_H", "/CAN_L", value="Conn", footprint="Connector_PinHeader_2.54mm:PinHeader_1x09")) == []


def test_transistor_array_terminals_typed_output_are_not_contention():
    from test_audit_rules import design, part, rules
    bridge = part("U3", "CP2102N", "Package_DFN_QFN:QFN-24", ("1", "/DTR", "DTR", "output"))
    pair = part("U6", "LBC847BDW1T1G", "Package_TO_SOT_SMD:SOT-363", ("1", "/DTR", "E1", "output"),
                ("2", "/EN", "C1", "output"))
    assert rules(design(bridge, pair), "net.output_contention") == []


def _jst(order, value="Conn_01x04", footprint="Connector_JST:JST_SH_BM04B-SRSS-TB_1x04-1MP_P1.00mm_Vertical", **fields):
    return part("J1", value, footprint, *[(str(n), net) for n, net in enumerate(order, 1)], fields=fields or None)


def _qwiic(*parts):
    return [f for f in rules(design(*parts), "bus.polarity_swapped") if "Qwiic" in f.title]


def test_qwiic_connector_with_i2c_off_pins_3_and_4_fires():
    named = _jst(("SCL", "SDA", "", "GND"), value="PRT-14417")
    assert [(f.refs, f.severity) for f in _qwiic(named)] == [(("J1",), Severity.WARNING)]
    mirrored = _jst(("SCL", "SDA", "+3V3", "GND"))
    assert [f.refs for f in _qwiic(mirrored)] == [("J1",)]


def test_qwiic_standard_or_other_jst_sh_orders_are_quiet():
    assert _qwiic(_jst(("GND", "+3V3", "SDA", "SCL"), value="Qwiic")) == []
    assert _qwiic(_jst(("SDA", "SCL", "GND", "+3V3"))) == []  # a bare JST SH part number is not a Qwiic claim
    assert _qwiic(_jst(("TX4", "RX4", "+5V", "GND"))) == []


def _reset_net(supervisor="SGM809B-MXN3LG", header=True, series=False):
    sup = part("U3", supervisor, "Package_TO_SOT_SMD:SOT-23", ("1", "GND", "GND", "power_in"),
               ("2", "SUPOUT" if series else "RESET", "~{RESET}", "output"), ("3", "+5V", "VCC", "power_in"))
    mcu = part("U2", "ATtiny13A-SS", "Package_SO:SOIC-8", ("1", "RESET", "~{RESET}/PB5", "input"),
               ("8", "+5V", "VCC", "power_in"), ("4", "GND", "GND", "power_in"))
    parts = [sup, mcu]
    if header:
        parts.append(part("J2", "AVR-ISP-6", "Connector_PinHeader_2.54mm:PinHeader_2x03_P2.54mm_Vertical",
                          ("5", "RESET"), ("6", "GND")))
    if series:
        parts.append(res("R1", "SUPOUT", "RESET", "1k"))
    return design(*parts)


def test_push_pull_supervisor_on_programmed_reset_is_info():
    hits = [f for f in rules(_reset_net(), "net.output_contention") if "programmer" in f.title]
    assert [(f.refs, f.severity) for f in hits] == [(("U3", "U2", "J2"), Severity.INFO)]


def test_supervisor_quiet_without_header_open_drain_or_with_series_resistor():
    for net in (_reset_net(header=False), _reset_net("MAX803LEXR"), _reset_net(series=True)):
        assert not [f for f in rules(net, "net.output_contention") if "programmer" in f.title]
