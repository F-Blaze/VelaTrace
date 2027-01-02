"""Deterministic audit rules: one positive and one negative case per rule, no AI."""
import dataclasses
from decimal import Decimal
from pathlib import Path

import pytest

from velatrace import audit_rules
from velatrace.audit_rules import (is_ground, is_supply_name, i2c_line, parse_resistance,
                                   register_provider, run_rules, summarize)
from velatrace.findings import Finding, Severity
from velatrace.models import Component, DesignSnapshot, Pin
from velatrace.netlist import read_xml_netlist

FIXTURES = Path(__file__).parent / "fixtures" / "audit"


def part(ref, value, footprint, *pins, pos=None, fields=None):
    """pins: (number, net[, name[, electrical_type[, position]]])"""
    made = []
    for row in pins:
        number, net, *rest = row
        name = rest[0] if len(rest) > 0 else ""
        kind = rest[1] if len(rest) > 1 else ""
        at = rest[2] if len(rest) > 2 else None
        made.append(Pin(number, net, name, kind, at))
    return Component(ref, value, footprint, tuple(made), fields or {}, position_mm=pos)


def design(*components):
    return DesignSnapshot(tuple(components), "fixture")


def rules(snapshot, rule_prefix):
    return [item for item in run_rules(snapshot, providers=()) if item.rule.startswith(rule_prefix)]


def exp4_spare(count=2):
    """Unconnected spare pads: ICs in these fixtures have more than the 3 pins that exempt a part from bypass checks."""
    return [(f"9{n}", "", "NC") for n in range(count)]


def ic(ref="U1", *extra, value="MCU", footprint="Package_QFP:LQFP-32", spare=2):
    return part(ref, value, footprint, ("1", "+3V3", "VDD"), ("2", "GND", "GND"), *extra, *exp4_spare(spare))


def cap(ref="C1", a="+3V3", b="GND", value="100nF", pos=None, pin_pos=(None, None)):
    return part(ref, value, "Capacitor_SMD:C_0402", ("1", a, "", "", pin_pos[0]),
                ("2", b, "", "", pin_pos[1]), pos=pos)


def res(ref, a, b, value="4.7k"):
    return part(ref, value, "Resistor_SMD:R_0402", ("1", a), ("2", b))


# --- heuristics -------------------------------------------------------------------------

@pytest.mark.parametrize("net", ["GND", "AGND", "GNDA", "/power/GND", "VSS", "0V"])
def test_ground_names(net):
    assert is_ground(net)


@pytest.mark.parametrize("net,supply", [("+3V3", True), ("/sheet/+5V", True), ("3V3", True),
                                        ("VCC", True), ("VBUS", True), ("3.3V", True),
                                        ("3V3_EN", False), ("VBUS_DET", False), ("GND", False),
                                        ("Net-(U1-VDD)", False), ("SDA", False), ("VOUT", False)])
def test_supply_names(net, supply):
    assert is_supply_name(net) is supply


@pytest.mark.parametrize("net,line", [("SDA", "SDA"), ("I2C1_SDA", "SDA"), ("/io/SCL0", "SCL"),
                                      ("SCLK", None), ("Net-(U1-SDA)", None), ("MOSI", None),
                                      ("SPI_SCL", None), ("SDA_CTRL", None)])
def test_i2c_names(net, line):
    assert i2c_line(net) == line


@pytest.mark.parametrize("text,ohms", [("10k", 10000), ("4k7", 4700), ("4.7kΩ", 4700), ("100R", 100),
                                       ("4R7", Decimal("4.7")), ("0R", 0), ("0", 0), ("1M", 1000000),
                                       ("10m", Decimal("0.010")), ("10 kOhm", 10000), ("10 k", 10000), ("10k 1%", 10000),
                                       ("103", 10000), ("472", 4700), ("000", 0), ("102", 102), ("470", 470), ("511", 511),
                                       ("0603", None), ("0402", None), ("603", None), ("402", 402),
                                       ("R", None), ("DNP", None), ("100nF", None)])
def test_parse_resistance(text, ohms):
    assert parse_resistance(text) == (None if ohms is None else Decimal(ohms))


# --- decoupling -------------------------------------------------------------------------

def test_decoupling_missing_and_present():
    found = rules(design(ic()), "decoupling")
    assert [(f.rule, f.severity, f.refs, f.nets) for f in found] == [
        ("decoupling.missing", Severity.INFO, ("U1",), ("+3V3",))]  # Info and beta rule
    assert found[0].title == "U1 has no decoupling capacitor on +3V3"
    assert found[0].cost_delta > 0
    assert rules(design(ic(), cap()), "decoupling") == []


def test_decoupling_uses_pin_types_when_present():
    typed = part("U1", "SENSOR", "Package_SO:SOIC-8", ("1", "+3V3", "EN", "input"),
                 ("2", "GND", "GND", "power_in"), ("3", "Net-(U1-VDD)", "VDD", "power_in"), *exp4_spare(1))
    found = rules(design(typed, cap("C1", "+3V3", "GND")), "decoupling")
    # EN tied to +3V3 is not a supply pin; the filtered VDD net has no capacitor.
    assert [f.nets for f in found] == [("Net-(U1-VDD)",)]
    assert rules(design(typed, cap("C2", "Net-(U1-VDD)", "GND")), "decoupling") == []


def test_decoupling_skips_modules_and_boards_without_ground_names():
    module = ic(footprint="RF_Module:ESP32-WROOM-32")
    assert rules(design(module), "decoupling") == []
    unnamed = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+3V3"), ("2", "Net-(U1-GND)"))
    assert rules(design(unnamed), "decoupling") == []


def test_decoupling_far_uses_pad_positions():
    near_ic = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+3V3", "VDD", "", (10.0, 10.0)),
                   ("2", "GND", "GND", "", (10.0, 12.0)))
    far = cap(pin_pos=((22.0, 10.0), (23.0, 10.0)))
    found = rules(design(near_ic, far), "decoupling")
    assert [(f.rule, f.severity, f.refs) for f in found] == [("decoupling.far", Severity.INFO, ("U1", "C1"))]  # experimental
    assert "12.0 mm" in found[0].title
    close = cap(pin_pos=((12.0, 10.0), (13.0, 10.0)))
    assert rules(design(near_ic, close), "decoupling") == []
    # Schematic sources have no positions: no distance claims at all.
    assert rules(design(ic(), cap()), "decoupling") == []


def missing(*parts):
    return [(f.refs, f.nets) for f in rules(design(*parts), "decoupling.missing")]


def typed_chip(*pins, ref="U1", value="CHIP"):
    return part(ref, value, "Package_SO:SOIC-8", ("99", "GND", "GND", "power_in"), *pins, *exp4_spare())


def test_decoupling_op_amp_and_mcu_supply_without_a_capacitor_is_still_flagged():
    opamp = typed_chip(("1", "+5V", "V+", "power_in"), ("2", "OUT", "OUT", "output"), value="LM358")
    assert missing(opamp) == [(("U1",), ("+5V",))]
    assert missing(ic()) == [(("U1",), ("+3V3",))]
    assert missing(ic(), cap("C1", "+3V3", "GND", "100nF")) == []


def test_decoupling_pins_that_are_not_supply_inputs_are_ignored():
    # Switch node, enable and reference/charge-pump pins typed power, however they are named.
    chip = typed_chip(("1", "Net-(U1-SW)", "SW_NODE", "power_in"), ("2", "+5V", "~{SHDN}", "power_in"),
                      ("3", "Net-(U1-VREF)", "VREF_OUT", "power_out"), ("4", "Net-(U1-VCP)", "VCP", "power_in"),
                      ("5", "+3V3", "CAP1", "power_in"))
    assert missing(chip) == []
    # An internal-LDO output that is named like a rail still is not a supply input.
    ldo_pin = typed_chip(("1", "+1V8", "VDD_LDO", "power_out"))
    load = part("J1", "Conn", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "+1V8"), ("2", "GND"))
    assert missing(ldo_pin, load) == []


def test_decoupling_ignores_pins_on_return_nets_and_pins_strapped_to_ground():
    protector = typed_chip(("1", "B-", "VM", "power_in"), ("2", "Net-(U1-VCC)", "VCC", "power_in"))
    assert missing(protector, cap("C1", "Net-(U1-VCC)", "B-")) == []
    strapped = typed_chip(("1", "Net-(U1-VDD2)", "VDD2", "power_in"))
    assert missing(strapped, res("R1", "Net-(U1-VDD2)", "GND", "470")) == []
    assert missing(strapped, res("R1", "Net-(U1-VDD2)", "+5V", "470")) == [(("U1",), ("Net-(U1-VDD2)",))]


def test_decoupling_through_series_fuse_or_ferrite_from_a_reservoir():
    reg = typed_chip(("1", "/VIN_P", "VIN", "power_in"))
    reservoir = cap("C1", "/VIN_RAW", value="470uF")
    fuse = part("F1", "2A", "Fuse:Fuse_1206", ("1", "/VIN_RAW"), ("2", "/VIN_P"))
    assert missing(reg, reservoir, fuse) == []
    bead = part("FB1", "BLM18", "Inductor_SMD:L_0603", ("1", "/VIN_RAW"), ("2", "/VIN_P"))
    assert missing(reg, reservoir, bead) == []
    assert missing(reg, fuse) == [(("U1",), ("/VIN_P",))]


def test_decoupling_cap_between_stacked_rails_counts():
    stacked = typed_chip(("1", "+12V", "VDDH", "power_in"), ("2", "+5V", "VDDL", "power_in"))
    assert missing(stacked) == [(("U1",), ("+12V",)), (("U1",), ("+5V",))]
    assert missing(stacked, cap("C1", "+12V", "+5V")) == []


def pixel(ref, rail="+5V", pos=None, footprint="LED_SMD:LED_SK6812MINI"):
    a = lambda n: (pos or {}).get(n)
    return part(ref, "SK6812", footprint, ("1", rail, "VDD", "power_in", a(1)),
                ("2", f"Net-({ref}-DOUT)", "DOUT", "output"), ("3", "GND", "VSS", "power_in"),
                ("4", f"Net-({ref}-DIN)", "DIN", "input"))


def test_addressable_leds_without_any_capacitor_are_one_finding_per_rail():
    # D* and RGB* references alike, found by value or footprint, one finding for the whole rail.
    plain = part("RGB3", "LED_RGB", "LED_SMD:LED_WS2812B_PLCC4_5.0x5.0mm", ("1", "+5V", "VDD"),
                 ("2", "GND", "VSS"), ("3", "Net-(RGB3-DIN)", "DIN"), ("4", "Net-(RGB3-DOUT)", "DOUT"))
    assert missing(pixel("D1"), pixel("D2"), plain) == [(("D1", "D2", "RGB3"), ("+5V",))]
    assert missing(pixel("D1"), pixel("D2"), cap("C1", "+5V")) == []
    assert missing(pixel("D1", "+3V3"), pixel("D2"), cap("C1", "+5V")) == [(("D1",), ("+3V3",))]


def test_addressable_leds_far_from_the_capacitor_are_one_finding_per_rail():
    leds = [pixel(f"D{n}", pos={1: (50.0 * n, 0.0)}) for n in (1, 2)]
    near_d1 = cap("C1", "+5V", pin_pos=((51.0, 0.0), (52.0, 0.0)))
    found = rules(design(*leds, near_d1), "decoupling")
    assert [(f.rule, f.refs) for f in found] == [("decoupling.far", ("D2",))]
    both_far = cap("C1", "+5V", pin_pos=((500.0, 0.0), (501.0, 0.0)))
    found = rules(design(*leds, both_far), "decoupling")
    assert [(f.rule, f.refs, f.nets) for f in found] == [("decoupling.far", ("D1", "D2"), ("+5V",))]


# --- I2C pull-ups -----------------------------------------------------------------------

def bus(*extra):
    return design(ic("U1", ("3", "SDA", "SDA")), ic("U2", ("3", "SDA", "SDA"), value="SENSOR"),
                  cap(), *extra)


def test_i2c_missing_pullup():
    found = rules(bus(), "i2c")
    assert [(f.rule, f.severity, f.nets) for f in found] == [("i2c.pullup.missing", Severity.INFO, ("SDA",))]  # beta rule
    assert rules(bus(res("R1", "SDA", "+3V3")), "i2c") == []


def test_i2c_redundant_pullups_are_a_saving():
    found = rules(bus(res("R1", "SDA", "+3V3"), res("R2", "+3V3", "SDA")), "i2c")
    assert [(f.rule, f.severity, f.refs) for f in found] == [("i2c.pullup.redundant", Severity.SAVING, ("R1", "R2"))]
    assert found[0].cost_delta == Decimal("-0.01")
    assert "2.35 kΩ" in found[0].evidence


def test_i2c_mixed_rails_zero_ohm_and_bad_values():
    mixed = rules(bus(res("R1", "SDA", "+3V3"), res("R2", "SDA", "+5V")), "i2c")
    assert [f.rule for f in mixed] == ["i2c.pullup.mixed_rails"]
    zero = rules(bus(res("R1", "SDA", "+3V3", "0R")), "i2c")
    assert [(f.rule, f.severity) for f in zero] == [("i2c.pullup.zero_ohm", Severity.ERROR)]
    low = rules(bus(res("R1", "SDA", "+3V3", "100")), "i2c")
    assert [f.rule for f in low] == ["i2c.pullup.value"]


def test_i2c_is_silent_when_it_cannot_judge():
    array = part("RN1", "4x4.7k", "Resistor_SMD:R_Array_Convex_4x0603", ("1", "SDA"), ("8", "+3V3"))
    assert rules(bus(array), "i2c") == []
    passthrough = design(part("J1", "Conn", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "SDA"), ("2", "SDA")),
                         part("J2", "Conn", "Connector_PinHeader_2.54mm:PinHeader_1x01", ("1", "SDA")))
    assert rules(passthrough, "i2c") == []
    spi = design(ic("U1", ("3", "SCLK")), ic("U2", ("3", "SCLK"), value="FLASH"), cap())
    assert rules(spi, "i2c") == []


def i2c_mcu(*extra):
    """An MCU with GPIO-named pins whose PB9 drives SDA (a likely I2C master)."""
    return part("U1", "STM32F103", "Package_QFP:LQFP-48", ("1", "+3V3", "VDD"), ("2", "GND", "GND"),
                ("3", "SDA", "PB9"), ("4", "GPIO_A", "PA0"), ("5", "GPIO_B", "PA1"), ("6", "GPIO_C", "PA2"), *extra)


def i2c_sensor(ref="U2", *extra):
    return part(ref, "SHT31", "Package_DFN_QFN:DFN-8", ("1", "+3V3", "VDD"), ("2", "GND", "GND"),
                ("3", "SDA", "SDA"), *extra)


def i2c_jumper(ref, a, b):
    return part(ref, "I2C_PUE", "Jumper:SolderJumper_2_Open", ("1", a, "A"), ("2", b, "B"))


def i2c_header():
    return part("J1", "Conn", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "SDA"), ("2", "GND"))


def test_i2c_pullups_behind_a_jumper_are_not_missing():
    for chain in ((res("R3", "SDA", "Net-(JP1-B)"), i2c_jumper("JP1", "+3V3", "Net-(JP1-B)")),   # bus -> R -> JP -> rail
                  (i2c_jumper("JP1", "SDA", "Net-(JP1-B)"), res("R3", "Net-(JP1-B)", "+3V3"))):  # bus -> JP -> R -> rail
        found = rules(design(i2c_mcu(), i2c_sensor(), cap(), *chain), "i2c")
        assert found == []  # the designer left them optional on purpose (the host provides pull-ups)
    # A zero-ohm link behind the jumper is no pull-up; a real resistor straight to the rail needs no note.
    zero = design(i2c_mcu(), i2c_sensor(), cap(), res("R3", "SDA", "Net-(JP1-B)", "0R"), i2c_jumper("JP1", "+3V3", "Net-(JP1-B)"))
    assert [f.rule for f in rules(zero, "i2c")] == ["i2c.pullup.missing"]
    direct = design(i2c_mcu(), i2c_sensor(), cap(), res("R3", "SDA", "+3V3"), i2c_jumper("JP1", "+3V3", "Net-(JP1-B)"))
    assert rules(direct, "i2c") == []


def test_i2c_without_any_pullup_and_an_onboard_mcu_is_still_missing():
    for extra in ((), (i2c_header(),)):
        found = rules(design(i2c_mcu(), i2c_sensor(), cap(), *extra), "i2c")
        assert [f.rule for f in found] == ["i2c.pullup.missing"]


def test_i2c_bus_of_a_plug_in_board_without_a_master_is_left_to_the_host():
    assert rules(design(i2c_sensor(), cap(), i2c_header()), "i2c") == []
    # The same slave alone with nothing else attached still reads as a missing pull-up.
    assert [f.rule for f in rules(design(i2c_sensor(), i2c_sensor("U3"), cap()), "i2c")] == ["i2c.pullup.missing"]


def test_i2c_named_nets_that_are_spi_are_skipped():
    lcd = part("LCD1", "ST7789", "Display:LCD-SMD", ("1", "SDA", "SDA"), ("2", "SCL", "SCL"), ("3", "CS", "CS"),
               ("4", "DC", "RS"), ("5", "RST", "RES"), ("6", "GND", "GND"))
    spi_pins = ic("U1", ("3", "SDA", "GPIO19"), ("4", "SCL", "GPIO18"), ("5", "CS", "GPIO17"), ("6", "DC", "GPIO21"),
                  ("7", "RST", "GPIO16"))
    assert rules(design(spi_pins, lcd, cap()), "i2c") == []
    # An I2C OLED whose D/C pin is only an address strap and which has just a RES line is still I2C.
    oled = part("U2", "SSD1306", "Package_QFN:QFN-24", ("1", "SDA", "SDA"), ("2", "SCL", "SCL"), ("3", "GND", "D/C"),
                ("4", "RST", "RES"), ("5", "GND", "GND"))
    i2c_pins = ic("U1", ("3", "SDA", "GPIO19"), ("4", "SCL", "GPIO18"), ("5", "RST", "GPIO16"))
    assert {f.rule for f in rules(design(i2c_pins, oled, cap()), "i2c")} == {"i2c.pullup.missing"}
    # A display line shared through a jumper crossover carries the SPI name too: SDA_SCLK, SCL_MOSI.
    dual = design(ic("U1", ("3", "SDA_SCLK", "GPIO14")), ic("U2", ("3", "SDA_SCLK", "SDA"), value="DISPLAY"), cap())
    assert rules(dual, "i2c") == []


# --- LEDs -------------------------------------------------------------------------------

def led(ref, a, k, a_name="A", k_name="K"):
    return part(ref, "Red", "LED_SMD:LED_0603", ("1", k, k_name), ("2", a, a_name))


def test_led_across_rail_without_resistor():
    found = rules(design(led("D1", "+3V3", "GND")), "led")
    assert [(f.rule, f.severity, f.refs) for f in found] == [("led.no_resistor", Severity.ERROR, ("D1",))]
    assert found[0].title.startswith("LED D1 ")   # readers can't see D1 is an LED otherwise
    ok = design(led("D1", "Net-(D1-A)", "GND"), res("R1", "+3V3", "Net-(D1-A)", "1k"))
    assert rules(ok, "led") == []


def test_led_series_chain_is_one_finding():
    chain = design(led("D1", "+5V", "Net-(D1-K)"), led("D2", "Net-(D1-K)", "GND"))
    found = rules(chain, "led")
    assert [(f.severity, f.refs) for f in found] == [(Severity.ERROR, ("D1", "D2"))]


def test_led_on_gpio_without_resistor():
    mcu = ic("U1", ("5", "STATUS", "PA5"))
    found = rules(design(mcu, cap(), led("D1", "STATUS", "GND")), "led")
    assert [(f.severity, f.refs) for f in found] == [(Severity.WARNING, ("D1", "U1"))]
    # Without pin names (PCB/IPC source) the driver pin cannot be judged: stay silent.
    anonymous = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+3V3"), ("2", "GND"), ("5", "STATUS"))
    assert rules(design(anonymous, cap(), led("D1", "STATUS", "GND")), "led") == []


# --- nets and pins ----------------------------------------------------------------------

def test_single_pin_named_net():
    found = rules(design(ic("U1", ("3", "SDA1", "SDA")), cap()), "net")
    assert [(f.rule, f.severity, f.nets) for f in found] == [("net.single_pin", Severity.INFO, ("SDA1",))]
    auto = design(ic("U1", ("3", "unconnected-(U1-NC-Pad3)"), ("4", "Net-(U1-Pad4)")), cap())
    assert rules(auto, "net") == []
    header = design(part("J1", "Conn", "Connector_PinHeader_2.54mm:PinHeader_1x01", ("1", "SPARE")))
    assert [f.severity for f in rules(header, "net")] == [Severity.INFO]


def test_passive_with_one_end_on_no_net_is_reported():
    amp = ic("U1", ("3", "Net-(U1B-+)", "+"), ("5", "/VREF", "REF"))
    parts = [amp, cap(), res("R5", "Net-(U1B-+)", "unconnected-(R5-Pad1)", "47k"),
             res("R9", "/VREF", "unconnected-(R9-Pad2)", "100k"), res("R10", "/VREF", "GND")]
    found = [f for f in rules(design(*parts), "net") if "connects nowhere" in f.title]
    assert [(f.severity, f.refs, f.nets) for f in found] == [   # net.single_pin is a beta rule: shown as Info
        (Severity.INFO, ("R5", "R9"), ("unconnected-(R5-Pad1)", "unconnected-(R9-Pad2)"))]


def test_open_ended_passive_quiet_when_off_board_dnp_or_fully_open():
    amp = ic("U1", ("3", "Net-(U1B-+)", "+"))
    sim = part("R1", "50k", "Resistor_SMD:R_0805", ("1", "unconnected-(R1-Pad1)"), ("2", "Net-(U1B-+)"),
               fields={"exclude_from_board": "yes"})
    dnp = dataclasses.replace(res("R2", "Net-(U1B-+)", "unconnected-(R2-Pad1)"), dnp=True)
    loose = res("R3", "unconnected-(R3-Pad1)", "unconnected-(R3-Pad2)")
    named = res("R4", "Net-(U1B-+)", "SPARE")   # a labelled end is net.single_pin's ordinary case
    found = rules(design(amp, cap(), sim, dnp, loose, named), "net")
    assert [f for f in found if "connects nowhere" in f.title] == []


def test_netlist_reader_marks_parts_excluded_from_the_board(tmp_path):
    xml = tmp_path / "n.xml"
    xml.write_text('<export><components><comp ref="R1"><value>50k</value><footprint>R_0805</footprint>'
                   '<property name="exclude_from_board"/></comp><comp ref="R2"><value>1k</value></comp></components>'
                   '<nets><net code="1" name="A"><node ref="R1" pin="1"/><node ref="R2" pin="1"/></net></nets></export>')
    snap = read_xml_netlist(xml)
    assert [("exclude_from_board" in c.fields) for c in snap.components] == [True, False]


def test_header_labels_naming_standard_pin_functions_are_documentation():
    for label in ("/ID_SCL", "/ID_SDA", "/GPIO4/GPCLK0", "/10"):
        header = design(part("J1", "Conn_02x20", "Connector_PinHeader_2.54mm:PinHeader_2x20", ("28", label)))
        assert rules(header, "net") == [], label
    header = design(part("J1", "Conn_02x20", "Connector_PinHeader_2.54mm:PinHeader_2x20", ("7", "/MOTOR_EN")))
    assert [f.rule for f in rules(header, "net")] == ["net.single_pin"]


def test_single_pin_label_repeating_the_gpio_name_is_documentation():
    for label, pin in (("GP22", "GPIO22"), ("GPIO22", "GPIO22"), ("IO35", "IO35"), ("PB4", "PB4"), ("B4", "PB4")):
        assert rules(design(ic("U1", ("3", label, pin)), cap()), "net") == [], label
    # A functional name on an MCU pin is still a possible dangling label.
    found = rules(design(ic("U1", ("3", "LED3", "PB10")), cap()), "net")
    assert [(f.rule, f.nets) for f in found] == [("net.single_pin", ("LED3",))]
    other_pin = rules(design(ic("U1", ("3", "GPIO22", "GPIO23")), cap()), "net")
    assert [f.rule for f in other_pin] == ["net.single_pin"]


def test_floating_ic_inputs_need_pin_types():
    def chip(kind):
        return part("U1", "LDO", "Package_TO_SOT_SMD:SOT-23-5", ("1", "+5V", "VIN", "power_in"),
                    ("2", "GND", "GND", "power_in"), ("3", "unconnected-(U1-EN-Pad3)", "EN", kind))
    found = rules(design(chip("input")), "pin")
    assert [(f.rule, f.severity, f.refs) for f in found] == [("pin.input_floating", Severity.INFO, ("U1",))]  # beta rule
    assert "EN" in found[0].title
    assert rules(design(chip("input+no_connect")), "pin") == []
    assert rules(design(chip("passive")), "pin")[0].rule == "pin.input_floating"  # loosely typed control pin


def eeprom_or_bridge(value, *pins, mpn=None):
    return part("U1", value, "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", ("1", "+3V3", "VCC", "power_in"),
                ("2", "GND", "GND", "power_in"), *pins, fields={"MPN": mpn} if mpn else None)


def open_input(number, name):
    return (number, f"unconnected-(U1-{name}-Pad{number})", name, "input")


def test_floating_inputs_with_internal_pulls_are_allowed_per_part_family():
    eeprom = eeprom_or_bridge("24C02", open_input("3", "A0"), open_input("4", "A1"), open_input("5", "A2"),
                              open_input("6", "WP"))
    assert rules(design(eeprom), "pin") == []
    by_mpn = eeprom_or_bridge("EEPROM", open_input("3", "A0"), open_input("6", "WP"), mpn="FM24C64B-G")
    assert rules(design(by_mpn), "pin") == []
    modem = [open_input(str(n), name) for n, name in enumerate(["~{CTS}", "~{DSR}", "~{RI}", "~{DCD}", "R232"], 3)]
    assert rules(design(eeprom_or_bridge("CH340C", *modem)), "pin") == []
    # Only the listed pins: another open input of the same part is still reported.
    found = rules(design(eeprom_or_bridge("CH340C", *modem, open_input("9", "RXD"))), "pin")
    assert [(f.rule, f.refs) for f in found] == [("pin.input_floating", ("U1",))] and "RXD" in found[0].title
    assert "A3" in rules(design(eeprom_or_bridge("24C02", open_input("3", "A3"))), "pin")[0].title


def test_floating_inputs_stay_flagged_where_a_pin_must_be_driven():
    reset = part("U1", "AP2112K-3.3", "Package_TO_SOT_SMD:SOT-23-5", ("1", "+5V", "VIN", "power_in"),
                 ("2", "GND", "GND", "power_in"), open_input("3", "EN"))  # STM32 NRST has an internal pull-up
    opamp = part("U1", "LM358", "Package_SO:SOIC-8", ("1", "+5V", "V+", "power_in"), ("2", "GND", "V-", "power_in"),
                 open_input("3", "+"))
    gate = part("U1", "74HC00", "Package_SO:SOIC-14", ("1", "+3V3", "VCC", "power_in"), ("2", "GND", "GND", "power_in"),
                open_input("3", "A"))
    for chip in (reset, opamp, gate):
        assert [f.rule for f in rules(design(chip), "pin")] == ["pin.input_floating"]


def nc_input(number, name=""):
    return (number, f"unconnected-(U1-Pad{number})", name, "input+no_connect")


def quad(value, *pins):
    return part("U1", value, "Package_SO:SOIC-14", ("4", "+5V", "V+", "power_in"), ("11", "GND", "V-", "power_in"),
                ("1", "unconnected-(U1-Pad1)", "", "output+no_connect"), *pins)


def test_unused_opamp_section_with_no_connect_inputs_is_reported():
    found = rules(design(quad("LM324", nc_input("2"), nc_input("3"))), "pin")   # real board: unnamed pins
    assert [(f.rule, f.severity, f.refs) for f in found] == [("pin.input_floating", Severity.INFO, ("U1",))]
    assert "unused amplifier section" in found[0].title
    named = rules(design(quad("OPA2340", nc_input("2", "-"), nc_input("3", "+"))), "pin")
    assert [f.refs for f in named] == [("U1",)]


@pytest.mark.parametrize("value,pins", [
    ("LM386", [nc_input("1", "GAIN"), nc_input("8", "GAIN")]),   # open GAIN pins: datasheet gain of 20
    ("INA240A2", [nc_input("1", "NC")]),
    ("OP07", [nc_input("1", "VOS"), nc_input("8", "VOS")]),
    ("LMH6611", [nc_input("5", "~{DISABLE}")]),
    ("MAX232", [nc_input("10", "T2IN")]),                         # 5 V MAX232: T_IN has internal pull-ups
    ("74HC14", [nc_input("3")]),                                  # unnamed, but not an op-amp family
])
def test_no_connect_inputs_that_may_float_stay_quiet(value, pins):
    assert rules(design(quad(value, *pins)), "pin") == []


# --- duplicates -------------------------------------------------------------------------

def test_identical_parallel_ics():
    twins = design(ic("U1", ("3", "OUT"), ("4", "GND"), value="TMP36", spare=0),
                   ic("U2", ("3", "OUT"), ("4", "GND"), value="TMP36", spare=0), cap())
    found = rules(twins, "duplicate")
    assert [(f.severity, f.refs) for f in found] == [(Severity.SAVING, ("U1", "U2"))]
    on_bus = design(ic("U1", ("3", "SDA"), ("4", "GND"), value="TMP102", spare=0),
                    ic("U2", ("3", "SDA"), ("4", "GND"), value="TMP102", spare=0), cap())
    assert [f.severity for f in rules(on_bus, "duplicate")] == [Severity.WARNING]
    strapped = design(ic("U1", ("3", "SDA"), ("4", "GND"), value="TMP102"),
                      ic("U2", ("3", "SDA"), ("4", "+3V3"), value="TMP102"), cap())
    assert rules(strapped, "duplicate") == []
    parallel_caps = design(ic(), cap("C1"), cap("C2"))
    assert rules(parallel_caps, "duplicate") == []


# --- connectors and values --------------------------------------------------------------

def test_connector_power_protection_note():
    jack = part("J1", "Barrel", "Connector_BarrelJack:BarrelJack", ("1", "VIN"), ("2", "GND"))
    load = ic("U1", ("3", "VIN", "VIN"))
    found = rules(design(jack, load, cap(), cap("C2", "VIN")), "connector")
    assert [(f.severity, f.nets) for f in found] == [(Severity.INFO, ("VIN",))]
    diode = part("D1", "SS14", "Diode_SMD:D_SMA", ("1", "VIN"), ("2", "Net-(D1-K)"))
    assert rules(design(jack, load, cap(), cap("C2", "VIN"), diode), "connector") == []
    regulator = part("U2", "LDO", "Package_TO_SOT_SMD:SOT-23-5", ("1", "VIN", "VIN", "power_in"),
                     ("2", "GND", "GND", "power_in"), ("3", "+3V3", "VOUT", "power_out"))
    header = part("J2", "Out", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "+3V3"), ("2", "GND"))
    driven = [f for f in rules(design(regulator, header, cap(), cap("C2", "VIN")), "connector")]
    assert driven == []


def ldo(out="+3V3"):
    return part("U2", "LDO", "Package_TO_SOT_SMD:SOT-23-5", ("1", "VIN", "VIN", "power_in"),
                ("2", "GND", "GND", "power_in"), ("3", out, "VOUT", "power_out"))


def test_connector_sending_a_rail_out_is_not_a_power_input():
    header = part("J2", "Out", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "+3V3"), ("2", "GND"))
    load = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+3V3", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    assert rules(design(ldo(), header, load, cap(), cap("C2", "VIN")), "connector") == []
    # Module with a power_out pin and no regulator part: the pin produces the rail.
    module = part("U3", "PSU", "Module:PSU", ("1", "+3V3", "3V3", "power_out"), ("2", "GND", "GND", "power_in"))
    assert rules(design(module, header, load, cap()), "connector") == []


def test_debug_connector_is_not_a_power_input():
    swd = part("J3", "Conn_ARM_JTAG_SWD_10", "Connector_PinHeader_1.27mm:PinHeader_2x05",
               ("1", "+3V3"), ("2", "SWDIO"), ("3", "GND"))
    load = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+3V3", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    assert rules(design(swd, load, cap()), "connector") == []


def test_connector_net_fed_through_a_series_resistor_is_driven():
    sensor = part("J4", "Sensor", "Connector_JST:JST_PH_B3B", ("1", "+3V3_S"), ("2", "GND"))
    load = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+3V3_S", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    feed = res("R1", "+3V3", "+3V3_S", "4.7")
    assert rules(design(ldo(), sensor, load, feed, cap(), cap("C2", "+3V3_S")), "connector") == []
    # The same connector with nothing feeding the rail is still a power input.
    assert [f.nets for f in rules(design(sensor, load, cap("C2", "+3V3_S")), "connector")] == [("+3V3_S",)]


def test_screw_terminal_into_a_regulator_without_protection_is_flagged():
    terminal = part("J1", "Screw", "TerminalBlock:TerminalBlock_1x02", ("1", "+12V"), ("2", "GND"))
    reg = part("U2", "LDO", "Package_TO_SOT_SMD:SOT-23-5", ("1", "+12V", "VIN", "power_in"),
               ("2", "GND", "GND", "power_in"), ("3", "+3V3", "VOUT", "power_out"))
    found = rules(design(terminal, reg, cap(), cap("C2", "+12V")), "connector")
    assert [(f.rule, f.nets) for f in found] == [("connector.power_unprotected", ("+12V",))]


@pytest.mark.parametrize("value,pin", [("CH217A", "IN"), ("TPS2115A", "IN1"), ("LM66100", "VIN"),
                                       ("TPS25940", "IN"), ("Load_Switch", "VIN")])
def test_connector_rail_into_a_protecting_ic_is_not_flagged(value, pin):
    usb = part("J1", "USB_A", "Connector_USB:USB_A", ("1", "VBUS"), ("2", "GND"))
    switch = part("U2", value, "Package_TO_SOT_SMD:SOT-23-5", ("1", "VBUS", pin, "power_in"),
                  ("2", "GND", "GND", "power_in"), ("3", "VSW", "OUT", "power_out"))
    load = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "VSW", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    assert rules(design(usb, switch, load, cap("C1", "VBUS")), "connector") == []
    # The same rail into an ordinary regulator is still an unprotected input.
    reg = part("U3", "LDO", "Package_TO_SOT_SMD:SOT-23-5", ("1", "VBUS", "VIN", "power_in"),
               ("2", "GND", "GND", "power_in"), ("3", "VSW", "VOUT", "power_out"))
    assert [f.rule for f in rules(design(usb, reg, load, cap("C1", "VBUS")), "connector")] == [
        "connector.power_unprotected"]


def test_battery_connector_into_a_charger_bat_pin_is_managed_but_its_input_is_not():
    batt = part("J5", "Battery", "Connector_JST:JST_PH_B2B", ("1", "VBAT"), ("2", "GND"))
    charger = part("U4", "Charger", "Package_SO:SOIC-8", ("1", "VBAT", "BAT", "power_out"),
                   ("2", "VBUS", "IN", "power_in"), ("3", "GND", "GND", "power_in"))
    assert rules(design(batt, charger, cap("C1", "VBAT")), "connector") == []
    barrel = part("J6", "Barrel", "Connector_BarrelJack:BarrelJack", ("1", "VBUS"), ("2", "GND"))
    found = rules(design(barrel, charger, cap("C1", "VBAT"), cap("C2", "VBUS")), "connector")
    assert [(f.rule, f.nets) for f in found] == [("connector.power_unprotected", ("VBUS",))]


def test_zero_ohm_short_and_unset_values():
    short = design(ic(), cap(), res("R1", "+3V3", "GND", "0"))
    assert [(f.rule, f.severity) for f in rules(short, "value")] == [("value.zero_ohm_short", Severity.ERROR)]
    jumper = design(ic("U1", ("3", "A"), ("4", "B")), cap(), res("R1", "A", "B", "0R"))
    assert rules(jumper, "value") == []
    unset = design(ic(), cap("C1", value="C"), res("R2", "A", "B", "R"))
    found = rules(unset, "value")
    assert [(f.rule, f.severity, f.refs) for f in found] == [("value.missing", Severity.INFO, ("C1", "R2"))]
    assert rules(design(ic(), cap("C1", value="100nF"), res("R2", "A", "B", "10k"),
                        part("TP1", "~", "TestPoint:TestPoint_Pad_D1.0mm", ("1", "A")),
                        part("H1", "~", "MountingHole:MountingHole_3.2mm_M3", ("1", "")),
                        part("FID1", "~", "Fiducial:Fiducial_1mm_Mask2mm"),
                        part("NT1", "~", "NetTie:NetTie-2_SMD_Pad0.5mm", ("1", "A"), ("2", "B"))), "value") == []


def test_zero_ohm_across_a_crystal():
    xtal = part("Y3", "32.768kHz", "Crystal:Crystal_SMD_3215-2Pin_3.2x1.5mm", ("1", "XTAL_N"), ("2", "XTAL_P"))
    chip = ic("U1", ("3", "XTAL_N", "XTAL_32K_N"), ("4", "XTAL_P", "XTAL_32K_P"))
    found = rules(design(chip, cap(), xtal, res("R9", "XTAL_N", "XTAL_P", "0R")), "value.zero_ohm_short")
    assert [(f.severity, f.refs, f.nets) for f in found] == [(Severity.WARNING, ("R9", "Y3"), ("XTAL_N", "XTAL_P"))]
    for quiet in (res("R9", "XTAL_N", "XTAL_P", "10M"), dataclasses.replace(res("R9", "XTAL_N", "XTAL_P", "0R"), dnp=True),
                  res("R9", "XTAL_N", "GND", "0R")):
        assert rules(design(chip, cap(), xtal, quiet), "value.zero_ohm_short") == []


def values_missing(*parts):
    return [(f.severity, f.refs) for f in rules(design(ic(), cap(), *parts), "value.missing")]


def test_value_missing_covers_more_kinds_and_symbol_names():
    bare = "Package_SO:SOIC-8"
    found = values_missing(
        part("U2", "~", bare, ("1", "A")),
        part("J1", "~", "Connector_RJ:RJ45", ("1", "A")),
        part("K1", "Relay_SPDT", "Relay_THT:Relay", ("1", "A")),
        part("Y1", "Crystal", "Crystal:Crystal_SMD", ("1", "A")),
        part("F1", "Polyfuse", "Fuse:Fuse_1206", ("1", "A")),
        part("FB1", "FerriteBead", "Inductor_SMD:L_0603", ("1", "A")),
        part("R3", "R_Small_US", "Resistor_SMD:R_0402", ("1", "A")),
        part("D2", "D_Schottky", "Diode_SMD:D_SOD-123", ("1", "A")),
        part("R4", "Rset", "Resistor_SMD:R_0402", ("1", "A")),
        part("R5", "Custom_Sym", "Resistor_SMD:R_0402", ("1", "A"), fields={"lib_id": "Device:Custom_Sym"}),
        part("U3", "LM358", bare, ("1", "A"), fields={"lib_id": "Amplifier_Operational:LM358"}))
    assert found == [(Severity.INFO, ("D2", "F1", "FB1", "J1", "K1", "R3", "R4", "R5", "U2", "Y1"))]


def test_value_missing_skips_copper_parts_and_part_number_symbols():
    # Solder jumpers and PCB trace antennas are copper, not orderable parts.
    assert values_missing(
        part("JP1", "SolderJumper_2_Open", "Jumper:SolderJumper-2_P1.3mm_Open", ("1", "A")),
        part("AE1", "Antenna", "footprints:2.4GHz-meander-antenna-v2", ("1", "A")),
        # A connector or switch whose symbol name is its part number / a commodity generic name.
        part("AE2", "KH-5220-A56_U.FL", "otter:KH-5220-A56", ("1", "A"), fields={"lib_id": "otter:KH-5220-A56_U.FL"}),
        part("SW1", "SW_Push", "Button_Switch_SMD:SW_SPST_TL3342", ("1", "A"),
             fields={"lib_id": "Switch:SW_Push"})) == []
    # Still flagged when the value is empty.
    assert values_missing(part("SW2", "~", "Button_Switch_SMD:SW_SPST_TL3342", ("1", "A"))) == [
        (Severity.INFO, ("SW2",))]


def test_value_missing_part_number_symbol_name_is_a_real_value():
    rgb = lambda ref, value, symbol: part(ref, value, "LED_SMD:LED_RGB", ("1", "A"),  # noqa: E731
                                     fields={"lib_id": f"LED:{symbol}"})
    assert values_missing(rgb("D3", "ASMB-MTB0-0A3A2", "ASMB-MTB0-0A3A2"), part(
        "D4", "WS2812B", "LED_SMD:LED_5050", ("1", "A"), fields={"lib_id": "LED:WS2812B"})) == []
    # A generic symbol name left as the value is still missing.
    assert values_missing(rgb("D5", "LED_RGB_Common", "LED_RGB_Common"), rgb("D6", "LED", "LED")) == [
        (Severity.INFO, ("D5", "D6"))]
    assert values_missing(part("RN1", "R_Pack04", "Resistor_SMD:R_Array", ("1", "A"),
                               fields={"lib_id": "Device:R_Pack04"})) == [(Severity.INFO, ("RN1",))]


def test_value_missing_order_code_only_is_softer():
    found = rules(design(ic(), cap(), part("R1", "R_Small", "Resistor_SMD:R_0402", ("1", "A"),
                                           fields={"LCSC": "C12345"}),
                         part("R2", "~", "Resistor_SMD:R_0402", ("1", "A"), fields={"LCSC": "C999"}),
                         part("R3", "10k", "Resistor_SMD:R_0402", ("1", "A"), fields={"LCSC": "C25744"})),
                  "value.missing")
    assert [(f.severity, f.refs) for f in found] == [(Severity.INFO, ("R1", "R2"))]
    assert "only the order code identifies it" in found[0].evidence and "C12345" in found[0].evidence


def test_value_missing_generic_value_with_mpn_or_stock_id_is_fine():
    named = lambda ref, fields: part(ref, "LED", "LED_SMD:LED_0603", ("1", "A"), fields=fields)  # noqa: E731
    assert values_missing(named("D1", {"MPN": "19-217/GHC"}), named("D2", {"UST_ID": "42"}),
                   named("D3", {"Stock": "S-7"})) == []
    assert values_missing(named("D4", {"UST_ID": ""})) == [(Severity.INFO, ("D4",))]
    # An empty value stays missing whatever else identifies the part.
    assert values_missing(part("D5", "~", "LED_SMD:LED_0603", ("1", "A"), fields={"MPN": "19-217"})) == [
        (Severity.INFO, ("D5",))]


def test_coverage_note_when_no_ground_is_named():
    unnamed = design(part("J1", "Conn", "Connector_PinHeader_2.54mm:PinHeader_1x02",
                          ("1", "Net-(J1-Pin_1)"), ("2", "Net-(J1-Pin_2)")))
    assert [f.rule for f in rules(unnamed, "audit")] == ["audit.coverage"]
    assert rules(design(ic(), cap()), "audit") == []


def test_an_open_board_without_pin_names_says_which_checks_were_skipped():
    def chip(ref, name=""):
        return part(ref, "MCU", "Package_QFP:LQFP-48", ("1", "+3V3", name), ("2", "GND", name))
    def note(*parts, source="ipc-pcb"):
        return [(f.title, f.refs) for f in rules(dataclasses.replace(design(*parts), source=source), "audit")]
    assert note(chip("U1"), chip("U2"), cap()) == [("Pin names are missing; the checks that need them were skipped", ("U1", "U2"))]
    assert note(chip("U1", "VDD"), chip("U2")) == [("1 part has no pin names; the checks that need them were skipped", ("U2",))]
    assert note(chip("U1", "VDD"), cap()) == note(cap()) == note(chip("U1"), source="kicad-xml") == []


# --- engine -----------------------------------------------------------------------------

def test_run_rules_sorts_by_severity_and_isolates_failing_providers():
    def extra(snapshot):
        return [Finding("bom.example", Severity.ERROR, "extra provider finding")]

    def broken(snapshot):
        raise RuntimeError("provider bug")

    found = run_rules(design(ic(), led("D1", "+3V3", "GND"), ic("U2", ("3", "SDA1"))),
                      providers=(extra, broken))
    order = [audit_rules.SEVERITY_ORDER[item.severity] for item in found]
    assert order == sorted(order)
    assert "bom.example" in {item.rule for item in found}
    failed = [item for item in found if item.rule == "audit.check_failed"]
    assert failed and "provider bug" in failed[0].evidence and failed[0].severity == Severity.INFO


def test_register_provider_is_one_line(monkeypatch):
    monkeypatch.setattr(audit_rules, "EXTRA_PROVIDERS", [])
    seen = []
    register_provider(lambda snapshot: seen.append(snapshot) or [])
    snapshot = design(ic(), cap())
    run_rules(snapshot)
    assert seen == [snapshot]


def test_summary_line():
    findings = [Finding("a", Severity.ERROR, "x"), Finding("b", Severity.ERROR, "y"),
                Finding("c", Severity.WARNING, "z"),
                Finding("d", Severity.SAVING, "s", cost_delta=Decimal("-0.40")),
                Finding("e", Severity.SAVING, "t", cost_delta=Decimal("-0.02"))]
    assert summarize(findings) == "2 errors · 1 warning · 2 savings · est. $0.42/board saving"
    assert summarize([]) == "No issues found by the built-in checks"


def test_fixture_netlist_flags_the_duplicate_sensor_only():
    found = run_rules(read_xml_netlist(FIXTURES / "necessity.xml"), providers=())
    assert [(f.rule, f.severity, f.refs) for f in found] == [
        ("duplicate.parallel_ic", Severity.SAVING, ("U1", "U2"))]


# --- experimental gate ---------------------------------------------------------------------

def gate_board():
    # U1 has no decoupling cap (experimental) and an unrelated saving-free 'LED on 3V3 to GND' is fine.
    return design(ic(), led("D1", "+3V3", "GND"), ic("U2", ("3", "SDA1")))


def test_gate_experimental_rules_are_the_light_beta_rules():
    assert audit_rules.EXPERIMENTAL_RULES == audit_rules.BETA_RULES - {
        rule for rule in audit_rules.BETA_RULES if rule.startswith(("hs.", "fit.", "pcb."))}
    assert {"decoupling.missing", "i2c.pullup.missing", "net.single_pin", "pin.input_floating"} \
        <= audit_rules.EXPERIMENTAL_RULES
    assert not any(rule.startswith(("hs.", "fit.", "pcb.")) for rule in audit_rules.EXPERIMENTAL_RULES)


def test_gate_run_rules_shows_experimental_by_default_and_can_hide_and_count_them():
    everything = run_rules(gate_board(), providers=())
    assert {item.rule for item in everything} & audit_rules.EXPERIMENTAL_RULES
    hidden = []
    shown = run_rules(gate_board(), providers=(), include_experimental=False, hidden=hidden)
    assert hidden and all(item.rule in audit_rules.EXPERIMENTAL_RULES for item in hidden)
    assert not [item for item in shown if item.rule in audit_rules.EXPERIMENTAL_RULES]
    assert all(item.severity == Severity.INFO for item in hidden)  # same INFO notes as with the flag
    assert sorted(shown + hidden, key=repr) == sorted(everything, key=repr)
    assert run_rules(gate_board(), providers=(), include_experimental=False) == shown  # hidden is optional


def test_gate_other_findings_and_providers_are_unaffected():
    def extra(snapshot):
        return [Finding("bom.example", Severity.WARNING, "extra")]
    found = run_rules(gate_board(), providers=(extra,), include_experimental=False)
    assert [item.severity for item in found if item.rule == "bom.example"] == [Severity.WARNING]
    plain = {item.rule for item in run_rules(gate_board(), providers=(), include_experimental=False)}
    assert {item.rule for item in found} - {"bom.example"} == plain


def test_gate_run_heavy_keeps_beta_notes():
    from test_audit_heavy import skewed
    found = audit_rules.run_heavy(skewed(), providers=())
    assert found and all(item.severity == Severity.INFO for item in found)
    assert any(item.rule == "hs.pair.skew" for item in found)


def test_gate_experimental_note_wording():
    assert audit_rules.experimental_note(3) == "3 beta notes hidden (Setup \u2192 Hide beta checks is on)"
    assert audit_rules.experimental_note(1).startswith("1 beta note hidden")


def test_info_rules_are_always_info_and_breaking_rules_keep_their_severity():
    def emit(rule_names, severity):
        def provider(_snapshot):
            return [Finding(name, severity, name) for name in rule_names]
        return provider
    empty = design()
    info = sorted(audit_rules.INFO_RULES)
    assert {item.severity for item in run_rules(empty, providers=[emit(info, Severity.ERROR)])} == {Severity.INFO}
    assert {item.severity for item in audit_rules.run_heavy(empty, [emit(info, Severity.WARNING)])} == {Severity.INFO}
    kept = [("value.zero_ohm_short", Severity.ERROR), ("led.no_resistor", Severity.WARNING),
            ("net.label_scope", Severity.WARNING)]
    got = run_rules(empty, providers=[lambda _s: [Finding(r, s, r) for r, s in kept]])
    assert sorted((f.rule, f.severity) for f in got) == sorted(kept)
    assert not set(audit_rules.INFO_RULES) & {rule for rule, _ in kept}


def test_far_cap_is_fine_for_op_amps_but_missing_cap_is_not():
    def amp(*extra):
        return part("U1", "TL072", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", ("8", "+12V", "V+", "power_in", (10.0, 10.0)),
                    ("4", "GND", "V-", "power_in", (10.0, 12.0)), ("3", "Net-(U1-+)", "+", "input"),
                    ("2", "Net-(U1--)", "-", "input"), ("1", "OUT", "", "output"), *extra)
    far = cap(a="+12V", pin_pos=((40.0, 10.0), (41.0, 10.0)))
    assert rules(design(amp(), far), "decoupling") == []
    assert [f.rule for f in rules(design(amp()), "decoupling")] == ["decoupling.missing"]


def test_far_cap_is_fine_for_esd_arrays_and_microamp_parts_but_not_an_mcu_or_eeprom():
    def chip(value):
        return part("U1", value, "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", ("8", "+3V3", "VCC", "power_in", (10.0, 10.0)),
                    ("4", "GND", "GND", "power_in", (10.0, 12.0)), ("5", "/SDA", "SDA", "bidirectional"),
                    ("6", "/SCL", "SCL", "input"))
    far = cap(a="+3V3", pin_pos=((40.0, 10.0), (41.0, 10.0)))
    for value in ("USBLC6-2SC6", "ESDR0502N", "MAX17048", "LTC4412"):
        assert rules(design(chip(value), far), "decoupling") == [], value
    for value in ("ATtiny85", "24LC256"):  # an EEPROM write draws milliamps
        assert [f.rule for f in rules(design(chip(value), far), "decoupling")] == ["decoupling.far"], value


def test_regulator_feedback_pin_is_not_a_supply_input():
    driver = part("U1", "MCT8316", "Package_DFN_QFN:QFN-40", ("1", "+12V", "VM", "power_in"),
                  ("2", "GND", "GND", "power_in"), ("3", "/FB", "FB_BK", "power_in"))
    bulk = cap(ref="C2", a="+12V")
    assert rules(design(driver, bulk), "decoupling") == []


def test_slow_parts_get_a_centimetre_but_not_more():
    def chip(value):
        return part("U1", value, "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", ("8", "+3V3", "VCC", "power_in", (10.0, 10.0)),
                    ("4", "GND", "GND", "power_in", (10.0, 12.0)), ("5", "/CANH", "CANH", "bidirectional"),
                    ("6", "/CANL", "CANL", "bidirectional"))
    def at(mm):
        return cap(a="+3V3", pin_pos=((10.0 + mm, 10.0), (11.0 + mm, 10.0)))
    for value in ("DS3231M", "74LVC2G14", "H11L1"):
        assert rules(design(chip(value), at(9.0)), "decoupling") == [], value
        assert [f.rule for f in rules(design(chip(value), at(20.0)), "decoupling")] == ["decoupling.far"], value
    for value in ("ATtiny85", "TJA1042T/3", "SN65HVD230"):  # bus transceivers switch tens of mA: 5 mm as usual
        assert [f.rule for f in rules(design(chip(value), at(9.0)), "decoupling")] == ["decoupling.far"], value


def test_efuse_output_needs_no_cap_but_usb_power_switch_output_does():
    def switch(value):
        return part("U1", value, "Package_TO_SOT_SMD:SOT-23-6", ("5", "+5V_IN", "IN", "power_in"),
                    ("1", "+5V", "OUT", "power_out"), ("2", "GND", "GND", "power_in"), ("3", "/EN", "EN", "input"))
    load = part("J2", "Conn", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "+5V"), ("2", "GND"))
    for value, nets in (("TPS259470A", []), ("TPS22918", []), ("CH217K", [("+5V",)])):
        found = rules(design(switch(value), load, cap(a="+5V_IN")), "decoupling.missing")
        assert [f.nets for f in found] == nets, value


def test_far_cap_quiet_for_sockets_display_modules_microamp_sensors_and_generic_gates():
    def chip(value, footprint="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", extra=4):
        return part("U1", value, footprint, ("8", "+3V3", "VCC", "power_in", (10.0, 10.0)),
                    ("4", "GND", "GND", "power_in", (10.0, 12.0)),
                    *[(str(n), f"/S{n}", f"IO{n}", "bidirectional") for n in range(1, extra + 1)])
    far = cap(a="+3V3", pin_pos=((19.0, 10.0), (20.0, 10.0)))  # 9 mm
    farther = cap(a="+3V3", pin_pos=((40.0, 10.0), (41.0, 10.0)))  # 30 mm
    for comp in (chip("PIC_18_PINS", "Package_DIP:DIP-18_W7.62mm_Socket_LongPads"), chip("LCD_ST7735S_1.8"),
                 chip("BME280"), chip("TPL5010DDC"), chip("NAND", "Package_TO_SOT_SMD:SOT-353", 2), chip("MCP23008-xSO")):
        assert rules(design(comp, far), "decoupling") == [], comp.value
    assert [f.rule for f in rules(design(chip("MCP23008-xSO"), farther), "decoupling")] == ["decoupling.far"]
    assert [f.rule for f in rules(design(chip("ATmega328P"), far), "decoupling")] == ["decoupling.far"]


def test_missing_cap_quiet_for_surge_stopper_input_battery_sense_and_mic94xx_output():
    stopper = part("U2", "LTC4365", "Package_DFN_QFN:DFN-8", ("1", "+12V_RAW", "VIN", "power_in"),
                   ("2", "GND", "GND", "power_in"), ("3", "/GATE", "GATE", "output"), ("4", "/UV", "UV", "input"))
    charger = part("U3", "BQ25792", "Package_DFN_QFN:QFN-29", ("1", "+VBAT", "BAT", "power_out"),
                   ("2", "GND", "GND", "power_in"), ("3", "Net-(U3-BATP)", "BATP", "power_in"), ("4", "/SDA", "SDA", "bidirectional"))
    sense = res("R8", "Net-(U3-BATP)", "+VBAT", "100")
    switch = part("U4", "MIC9409C6", "Package_TO_SOT_SMD:SOT-23-6", ("4", "+3V3", "VIN", "power_in"),
                  ("1", "VSWITCH", "VOUT", "power_in"), ("2", "GND", "GND", "power_in"), ("6", "/CTRL", "EN", "input"))
    load = part("J3", "Screw", "TerminalBlock:TerminalBlock_1x02", ("1", "VSWITCH"), ("2", "GND"))
    found = rules(design(stopper, charger, sense, switch, load, cap(a="+3V3"), cap("C2", "+VBAT")), "decoupling.missing")
    assert found == [], [f.title for f in found]


def test_unconnected_supply_pin_needs_no_decoupling():
    module = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "unconnected-(U1-5V-Pad1)", "5V", "power_in"),
                  ("2", "GND", "GND", "power_in"), *exp4_spare())
    assert rules(design(module), "decoupling") == []


def test_spare_gpio_may_float_but_boot_pins_may_not():
    mcu = eeprom_or_bridge("ATmega32U4", open_input("3", "PE6"), open_input("4", "P0.3"), open_input("5", "GPIO12"))
    assert rules(design(mcu), "pin") == []
    boot = eeprom_or_bridge("STM32F103", open_input("3", "PB2/BOOT1"), open_input("4", "BOOT0"))
    found = rules(design(boot), "pin")
    assert "BOOT0" in found[0].title and "BOOT1" in found[0].title


def test_qwiic_and_fan_ports_are_not_power_entries():
    reg = part("U2", "LDO", "Package_TO_SOT_SMD:SOT-23-5", ("1", "+5V", "VIN", "power_in"),
               ("2", "GND", "GND", "power_in"), ("3", "+3V3", "VOUT", "power_out"))
    def conn(*signals):
        return part("J1", "Conn", "Connector_JST:JST_SH_1x04", ("1", "+5V"), ("2", "GND"),
                    *[(str(n), net) for n, net in enumerate(signals, 3)])
    for port in (conn("/I2C_SDA", "/I2C_SCL"), conn("/FAN_PWM", "/FAN_TACHO")):
        assert rules(design(port, reg, cap("C2", "+5V")), "connector") == []
    found = rules(design(conn("/UART_TX", "/UART_RX"), reg, cap("C2", "+5V")), "connector")
    assert [f.nets for f in found] == [("+5V",)]



def test_i2c_pullup_pair_to_a_switched_rail_counts():
    sda_scl = design(ic("U1", ("3", "SDA", "SDA"), ("4", "SCL", "SCL")), ic("U2", ("3", "SDA", "SDA"), ("4", "SCL", "SCL"),
                     value="SENSOR"), cap(), res("R1", "SDA", "Net-(Q5-D)"), res("R2", "SCL", "Net-(Q5-D)"))
    assert [f.rule for f in rules(sda_scl, "i2c.pullup.missing")] == []
    lone = design(ic("U1", ("3", "SDA", "SDA")), ic("U2", ("3", "SDA", "SDA"), value="SENSOR"), cap(),
                  res("R1", "SDA", "Net-(U1-X)"))  # one resistor to an unknown net is not a pull-up
    assert [f.rule for f in rules(lone, "i2c.pullup.missing")] == ["i2c.pullup.missing"]


def test_rail_selected_by_a_jumper_and_buck_module_headers_are_not_entries():
    buck = part("U3", "TPS62840", "Package_SON:WSON-6", ("1", "+5V", "VIN", "power_in"),
                ("2", "GND", "GND", "power_in"), ("3", "/Vo_Buck", "VOUT", "power_out"))
    sel = part("J5", "Conn_01x03_Pin", "", ("1", "/Vo_Buck"), ("2", "/VCC"), ("3", "/Vo_LDO"))
    mcu = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "/VCC", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    header = part("J6", "Conn_01x02", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "/VCC"), ("2", "GND"))
    assert rules(design(buck, sel, mcu, header, cap("C1", "/VCC")), "connector") == []
    assert [f.refs for f in rules(design(mcu, header, cap("C1", "/VCC")), "connector")] == [("J6",)]
    module = part("M1", "MP1584EN", "Connector_PinHeader_2.54mm:PinHeader_1x04", ("1", "+12V"), ("2", "GND"), ("3", "+5V"))
    load = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+5V", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    assert "M1" not in [ref for f in rules(design(module, load, cap("C1", "+5V")), "connector") for ref in f.refs]


def test_connector_labelled_as_an_output_is_not_a_power_entry():
    mcu = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+BATT", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    for value, quiet in (("Battery_conn_out", True), ("LOAD", True), ("Battery_conn", False)):
        conn = part("J2", value, "Connector_JST:JST_PH_B2B-PH-K_1x02", ("1", "+BATT"), ("2", "GND"))
        assert (rules(design(conn, mcu, cap("C1", "+BATT")), "connector") == []) is quiet, value


def test_value_missing_leds_with_order_code_and_value_named_symbols_are_fine():
    led = part("D1", "LED", "LED_SMD:LED_0603", ("1", "A"), fields={"LCSC": "C2297", "lib_id": "Device:LED"})
    named = part("C1", "20p_0402_C0G_50V", "Capacitor_SMD:C_0402", ("1", "A"),
                 fields={"LCSC": "C1554", "lib_id": "lib:20p_0402_C0G_50V"})
    assert rules(design(ic(), cap(), led, named), "value.missing") == []
    bare = part("C2", "C", "Capacitor_SMD:C_0402", ("1", "A"), fields={"LCSC": "C1554", "lib_id": "Device:C"})
    assert [f.refs for f in rules(design(ic(), cap(), bare), "value.missing")] == [("C2",)]


def test_raspberry_pi_header_3v3_is_the_pis_output_but_5v_is_still_checked():
    reg = part("U2", "LDO", "Package_TO_SOT_SMD:SOT-23-5", ("1", "+3V3", "VIN", "power_in"),
               ("2", "GND", "GND", "power_in"), ("3", "+1V8", "VOUT", "power_out"))
    def hat(net):
        return part("J1", "Raspberry_Pi_2_3", "Connector_PinSocket_2.54mm:PinSocket_2x20", ("1", net), ("6", "GND"))
    assert rules(design(hat("+3V3"), reg, cap("C2", "+3V3")), "connector") == []
    reg5 = part("U2", "LDO", "Package_TO_SOT_SMD:SOT-23-5", ("1", "+5V", "VIN", "power_in"),
                ("2", "GND", "GND", "power_in"), ("3", "+3V3", "VOUT", "power_out"))
    assert [f.nets for f in rules(design(hat("+5V"), reg5, cap("C2", "+5V")), "connector")] == [("+5V",)]


def test_cap_one_jumper_away_decouples():
    chip = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "3V0", "VCC", "power_in"),
                ("2", "GND", "GND", "power_in"), *exp4_spare())
    jumper = part("JP1", "Jumper_3", "Jumper:SolderJumper_3", ("1", "3V0"), ("2", "VMAIN"), ("3", "3V3_AUX"))
    assert rules(design(chip, jumper, cap("C1", "VMAIN")), "decoupling") == []
    assert [f.rule for f in rules(design(chip, jumper), "decoupling")] == ["decoupling.missing"]


def test_many_dangling_labels_on_one_header_become_one_note():
    pins = [(str(n), f"/SIG{n}", f"Pin_{n}") for n in range(1, 9)]
    found = rules(design(part("J1", "Conn_01x08", "Connector_PinHeader_2.54mm:PinHeader_1x08", *pins)), "net.single_pin")
    assert len(found) == 1 and found[0].severity == Severity.INFO and len(found[0].nets) == 8
    few = rules(design(part("J1", "Conn_01x02", "Connector_PinHeader_2.54mm:PinHeader_1x02", *pins[:2])), "net.single_pin")
    assert len(few) == 2


def test_regulator_by_part_number_and_marked_up_battery_pin_drive_their_rails():
    vr = part("VR1", "LM1117MPX-3.3", "My_Library:VREG_LM1117", ("1", "+5V", "VIN", "power_in"),
              ("2", "+3V3", "VOUT_2", "power_in"), ("3", "GND", "GND", "power_in"))
    load = part("U3", "MCU", "Package_QFP:LQFP-32", ("1", "+3V3", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    header = part("J4", "Conn_01x02", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "+3V3"), ("2", "GND"))
    assert rules(design(vr, load, header, cap("C1", "+3V3")), "connector") == []
    charger = part("U1", "MCP73871", "Package_DFN_QFN:QFN-20", ("14", "/VBAT", "V_{BAT}", "power_out"),
                   ("16", "/VBAT", "V_{BAT_SENSE}", "input"), ("5", "GND", "GND", "power_in"))
    battery = part("J2", "JST_PH", "Connector_JST:JST_PH_B2B-PH-K_1x02", ("1", "/VBAT"), ("2", "GND"))
    found = rules(design(charger, load, battery, cap("C2", "/VBAT")), "connector")
    assert [f.nets for f in found] == [("/VBAT",)]  # a battery input stays flagged, without claiming nothing drives it
    assert "nothing on the board drives" not in found[0].evidence and "reversed cell" in found[0].evidence


def test_plugged_in_dev_board_carries_its_own_input_caps():
    def board(value, footprint):
        return part("U1", value, footprint, ("39", "+5VD", "VSYS", "power_in"), ("38", "GND", "GND", "power_in"),
                    ("1", "/TX", "GP0", "bidirectional"), ("2", "/RX", "GP1", "bidirectional"))
    feed = part("J1", "Conn_01x02", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "+5VD"), ("2", "GND"))
    assert rules(design(board("PicoW", "Library:RPi_PicoW_SMD_TH"), feed), "decoupling.missing") == []
    assert rules(design(board("Arduino_Nano_v3.x", "Module:Arduino_Nano"), feed), "decoupling.missing") == []
    chip = board("RP2040", "Package_DFN_QFN:QFN-56-1EP_7x7mm_P0.4mm")
    assert [f.refs for f in rules(design(chip, feed), "decoupling.missing")] == [("U1",)]


def test_mains_inputs_of_an_ac_dc_module_need_no_bypass_cap():
    module = part("U3", "HLK-PM01", "Converter_ACDC:HLK-PM01", ("1", "/AC/L", "AC", "power_in"),
                  ("2", "/AC/N", "AC", "power_in"), ("3", "GND", "-Vo", "power_out"), ("4", "+5V", "+Vo", "power_out"))
    load = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+5V", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    assert [f.nets for f in rules(design(module, load, cap(a="+5V")), "decoupling.missing")] == []


def test_lm2596_out_pin_through_its_inductor_drives_the_rail():
    buck = part("U1", "LM2596S-5.0", "Package_TO_SOT_SMD:TO-263-5", ("1", "+24V", "VIN", "power_in"),
                ("2", "/SW", "OUT", "output"), ("3", "GND", "GND", "power_in"), ("4", "+5V", "FB", "input"))
    coil = part("L1", "33uH", "Inductor_SMD:L_12x12mm", ("1", "/SW"), ("2", "+5V"))
    load = part("J4", "Conn_01x05", "Connector_PinHeader_2.54mm:PinHeader_1x05", ("1", "+5V"), ("2", "GND"))
    mcu = part("U2", "MCU", "Package_QFP:LQFP-32", ("1", "+5V", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    assert "J4" not in [ref for f in rules(design(buck, coil, load, mcu, cap("C1", "+5V")), "connector") for ref in f.refs]


@pytest.mark.parametrize("value", ["1.5KExxA", "ESD5Zxx", "SMBJxxA", "TBD", "tba", "TBC", "???", "BAT54xx"])
def test_value_missing_flags_placeholder_values(value):
    assert values_missing(part("U2", value, "Package_SO:SOIC-8", ("1", "A"))) == [(Severity.INFO, ("U2",))]


@pytest.mark.parametrize("value", ["0x3C", "PinHeader_1x10", "2x2.5mm", "4x4mm", "STM32F103C8T6", "LMx58",
                                   "1.5KE18A", "ESD5ZXX", "TBDX", "MCP6002-ISN",
                                   "MCP6002-xSN", "MCP23008-xSO", "CP2102N-Axx-xQFN20", "24Cxx"])
def test_value_missing_placeholder_quiet_near_misses(value):
    assert values_missing(part("U2", value, "Package_SO:SOIC-8", ("1", "A"))) == []


def test_value_missing_placeholder_with_an_mpn_is_quiet_and_groups_refs():
    assert values_missing(part("U2", "TBD", "Package_SO:SOIC-8", ("1", "A"), fields={"MPN": "LM358"})) == []
    assert values_missing(part("U2", "TBD", "Package_SO:SOIC-8", ("1", "A")),
                          part("U3", "ESD5Zxx", "Package_SO:SOIC-8", ("1", "B"))) == [
        (Severity.INFO, ("U2", "U3"))]


def test_placeholder_template_with_a_jlc_order_code_is_identified():
    ic = part("U2", "nRF52810-QFxx", "Package_DFN_QFN:QFN-48", ("1", "+3V3", "VDD"), fields={"JLCPN": "C141828"})
    assert rules(design(ic, cap()), "value.missing") == []
    tvs = part("D2", "1.5KExxA", "Diode_SMD:D_SMC", ("1", "+12V"), ("2", "GND"))
    assert [f.rule for f in rules(design(tvs, cap()), "value.missing")] == ["value.missing"]
    assert rules(design(tvs, cap()), "value.missing") != [] and rules(design(
        part("D2", "1.5KExxA", "Diode_SMD:D_SMC", ("1", "+12V"), ("2", "GND"), fields={"JLCPN": "C8678"}), cap()),
        "value.missing") == []


def test_ldo_pins_named_output_drive_and_hv_startup_pin_is_not_a_supply():
    ldo = part("IC1", "NCP1117LPST33T3G", "Package_TO_SOT_SMD:SOT-223", ("2", "/VCC_3V3", "OUTPUT_1", "passive"),
               ("3", "/VCC_5V", "INPUT", "passive"), ("1", "GND", "ADJUST/GROUND", "passive"))
    header = part("J1", "Conn_02x10", "Connector_PinHeader_2.54mm:PinHeader_2x10", ("1", "/VCC_3V3"), ("2", "GND"))
    mcu = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "/VCC_3V3", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    assert "J1" not in [r for f in rules(design(ldo, header, mcu, cap("C1", "/VCC_3V3")), "connector") for r in f.refs]
    ctrl = part("U1", "UCC256610", "Package_SO:SOIC-14", ("1", "/HV", "HV", "power_in"), ("2", "+12V", "VCCP", "power_in"),
                ("3", "GND", "GND", "power_in"), ("4", "/X", "LO", "output"))
    feed = res("R1", "/HV", "+400V", "1M")
    assert [f.nets for f in rules(design(ctrl, feed, cap("C1", "+12V")), "decoupling.missing")] == []


def test_generic_symbol_name_with_a_value_is_not_missing():
    from velatrace.audit_rules import _GENERIC_VALUE
    assert _GENERIC_VALUE.fullmatch("R_Small_US") and _GENERIC_VALUE.fullmatch("C_Polarized_Small")
    assert not _GENERIC_VALUE.fullmatch("R_Poti_1K")   # round 13 (seen): a 1k pot named by its value


def test_two_spellings_of_one_rail_are_a_split_rail():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_rail_split
    reg = Component("U3", "AP2112K-3.3", "", (Pin("1", "+5V", "VIN", "power_in"), Pin("5", "+3.3V", "VOUT", "power_out"),
                                              Pin("2", "GND", "GND", "power_in")))
    mcu = Component("U6", "ESP32", "", (Pin("2", "+3V3", "3V3", "power_in"), Pin("1", "GND", "GND", "power_in")))
    caps = (Component("C3", "10u", "", (Pin("1", "+3.3V"), Pin("2", "GND"))),
            Component("C6", "100n", "", (Pin("1", "+3V3"), Pin("2", "GND"))))
    (found,) = check_rail_split(DesignSnapshot((reg, mcu, *caps), "t"))
    assert found.rule == "power.rail_split" and set(found.nets) == {"+3.3V", "+3V3"} and "fed by U3 VOUT" in found.evidence
    link = Component("FB1", "BLM18", "", (Pin("1", "+3.3V"), Pin("2", "+3V3")))
    assert check_rail_split(DesignSnapshot((reg, mcu, *caps, link), "t")) == []
    local = (Component("C1", "1u", "", (Pin("1", "/IMU/Q_3V3"), Pin("2", "GND"))), Component("U1", "X", "", (Pin("1", "/IMU/Q_3V3", "VDD", "power_in"),)),
             Component("C2", "1u", "", (Pin("1", "/P/Q_3V3"), Pin("2", "GND"))), Component("U2", "X", "", (Pin("1", "/P/Q_3V3", "VDD", "power_in"),)))
    assert check_rail_split(DesignSnapshot(local, "t")) == []


def test_regulator_package_letters_against_the_footprint():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_parts import check_mpn_value_mismatch
    pins = (Pin("1", "GND"), Pin("2", "+5V"), Pin("3", "VIN"))
    wrong = Component("U1", "LM1117S-5.0", "lib:TO-220-3_Horizontal_TabDown", pins)
    found = [f for f in check_mpn_value_mismatch(DesignSnapshot((wrong,), "t"))]
    assert [f.title for f in found] == ["U1 LM1117S-5.0 is the TO-263 version but the footprint is TO-220"]
    quiet = (Component("U1", "LM1117MPX-3.3/NOPB", "Package_TO_SOT_SMD:SOT-223-3_TabPin2", pins),
             Component("U2", "LM1117T-5.0", "Package_TO_SOT_THT:TO-220-3_Vertical", pins),
             Component("U3", "LM317", "Package_TO_SOT_SMD:TO-252-2", pins, fields={"MPN": "LM317D2T"}),
             Component("U4", "LM1117-3.3", "Package_TO_SOT_THT:TO-220-3_Vertical", pins),
             Component("U5", "LM2940S-5.0", "Package_TO_SOT_SMD:TO-263-3_TabPin2", pins))
    titles = [f.title for f in check_mpn_value_mismatch(DesignSnapshot(quiet, "t"))]
    assert titles == ["U3 LM317D2T is the TO-263 version but the footprint is TO-252"]


def test_part_field_mpns_and_smd_part_numbers_on_through_hole_footprints():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_parts import check_mpn_value_mismatch
    axial = "Resistor_THT:R_Axial_DIN0207_L6.3mm_D2.5mm_P7.62mm_Horizontal"
    r10 = Component("R10", "330", axial, (Pin("1", "A"), Pin("2", "B")), fields={"Part": "ERJ-6GEYJ471V"})
    r11 = Component("R11", "470", axial, (Pin("1", "A"), Pin("2", "C")), fields={"Part": "ERJ-6GEYJ471V"})
    reg = Component("U2", "L7805", "Package_TO_SOT_THT:TO-220-3_Vertical", (Pin("1", "VIN"), Pin("2", "GND"), Pin("3", "+5V")),
                    fields={"Part": "L7805CDT-TR"})
    found = {f.title for f in check_mpn_value_mismatch(DesignSnapshot((r10, r11, reg), "t"))}
    assert "R10 is labelled 330 Ω but the Part field says 470 Ω" in {t.replace("Ω", "Ω") for t in found} or any(
        t.startswith("R10 is labelled") for t in found)
    assert any(t.startswith("R11 part number ERJ-6GEYJ471V is a surface-mount chip") for t in found)
    assert any(t.startswith("U2 part number L7805CDT-TR is a surface-mount (DPAK/D2PAK) regulator") for t in found)
    ok = Component("U2", "L7805", "Package_TO_SOT_THT:TO-220-3_Vertical", reg.pins, fields={"Part": "L7805CV"})
    smd = Component("R11", "470", "Resistor_SMD:R_0805_2012Metric", r11.pins, fields={"Part": "ERJ-6GEYJ471V"})
    assert check_mpn_value_mismatch(DesignSnapshot((ok, smd), "t")) == []


def test_usb_c_known_by_pins_and_usb_ground_left_open():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.audit_rules import check_usbc_cc
    from velatrace.rules_ratings import check_power_unconnected
    nc = lambda num, name: Pin(num, f"unconnected-(J1-{name}-Pad{num})", name, "power_in+no_connect")
    j1 = Component("J1", "2171820001", "X:MOLEX_2171820001", (
        Pin("A4", "+5V", "VBUS1", "power_in"), Pin("A6", "/D+", "DP1", "bidirectional"), Pin("A7", "/D-", "DN1", "bidirectional"),
        Pin("A5", "/CC1", "CC1", "bidirectional"), Pin("B5", "/CC2", "CC2", "bidirectional"), nc("A1", "GND1"), nc("B12", "GND4")))
    mcu = Component("U1", "ESP32", "", (Pin("1", "GND", "GND", "power_in"), Pin("2", "/D+", "D+", "bidirectional")))
    snap = DesignSnapshot((j1, mcu), "t")
    assert [f.title for f in check_usbc_cc(snap)] == ["J1 USB-C CC pull-down missing on CC1, CC2"]
    assert [f.title for f in check_power_unconnected(snap)] == ["J1 USB ground pins are not connected"]
    wired = Component("J1", j1.value, j1.footprint, tuple(p if not p.name.startswith("GND") else Pin(p.number, "GND", p.name, "power_in")
                                                          for p in j1.pins))
    assert check_power_unconnected(DesignSnapshot((wired, mcu), "t")) == []


def test_qwiic_connector_pin_order():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_qwiic_pinout
    def conn(order, value="Qwiic"):
        return Component("J1", value, "Connector_JST:JST_SH_SM04B-SRSS-TB_1x04-1MP_P1.00mm_Horizontal",
                         tuple(Pin(str(i + 1), net) for i, net in enumerate(order)))
    mcu = Component("U1", "MCU", "", (Pin("1", "/SDA", "SDA"), Pin("2", "/SCL", "SCL"), Pin("3", "GND"), Pin("4", "+3V3")))
    bad = check_qwiic_pinout(DesignSnapshot((conn(["/SCL", "/SDA", "+3V3", "GND"]), mcu), "t"))
    assert [f.rule for f in bad] == ["connector.qwiic_pinout"] and "SDA on pin 2 (should be 3)" in bad[0].evidence
    assert check_qwiic_pinout(DesignSnapshot((conn(["GND", "+3V3", "/SDA", "/SCL"]), mcu), "t")) == []
    # A plain JST-SH header in another order is not claimed to be Qwiic.
    assert check_qwiic_pinout(DesignSnapshot((conn(["/SCL", "/SDA", "+3V3", "GND"], "I2C"), mcu), "t")) == []


def test_p_channel_with_grounded_source_cannot_switch_a_low_side_load():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_p_low_side
    fet = lambda ref, value, s, d: Component(ref, value, "Package_TO_SOT_SMD:SOT-23",
                                             (Pin("1", f"/G{ref}", "G"), Pin("2", s, "S"), Pin("3", d, "D")))
    load = Component("M1", "Motor", "", (Pin("1", "+VBAT"), Pin("2", "/M-")))
    found = check_p_low_side(DesignSnapshot((fet("Q2", "Si2319CDS", "GND", "/M-"), fet("Q3", "Si2319CDS", "GND", "/M2-"), load), "t"))
    assert [(f.rule, f.refs) for f in found] == [("transistor.p_low_side", ("Q2", "Q3"))]
    assert check_p_low_side(DesignSnapshot((fet("Q2", "IRLML6344", "GND", "/M-"), load), "t")) == []      # N-channel
    assert check_p_low_side(DesignSnapshot((fet("Q2", "Si2319CDS", "+VBAT", "/M-"), load), "t")) == []    # high side


def test_internal_regulator_output_left_open():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_power_unconnected
    drv = lambda net: Component("U1", "DRV8825", "", (Pin("4", "VM", "VMA", "power_in"), Pin("14", "GND", "GND", "power_in"),
                                                      Pin("15", net, "V3P3OUT", "power_out")))
    found = check_power_unconnected(DesignSnapshot((drv("unconnected-(U1-V3P3OUT-Pad15)"),), "t"))
    assert [(f.rule, f.refs) for f in found] == [("decoupling.missing", ("U1",))]
    cap = Component("C9", "470n", "", (Pin("1", "/V3P3"), Pin("2", "GND")))
    assert check_power_unconnected(DesignSnapshot((drv("/V3P3"), cap), "t")) == []


def test_huge_capacitor_on_an_ldo_bypass_pin():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_bypass_pin_cap
    ldo = Component("U3", "MIC5219-3.3", "", (Pin("1", "+5V", "IN"), Pin("2", "GND", "GND"), Pin("3", "+5V", "EN"),
                                              Pin("4", "/BP", "BP"), Pin("5", "+3V3", "OUT")))
    cap = lambda value: Component("C2", value, "", (Pin("1", "/BP"), Pin("2", "GND")))
    assert [f.refs for f in check_bypass_pin_cap(DesignSnapshot((ldo, cap("470uF")), "t"))] == [("C2", "U3")]
    assert check_bypass_pin_cap(DesignSnapshot((ldo, cap("470pF")), "t")) == []
    amp = Component("U3", "LM386", "", (Pin("5", "/OUT", "VOUT"), Pin("6", "+9V", "VS"), Pin("7", "/BP", "BYPASS")))
    assert check_bypass_pin_cap(DesignSnapshot((amp, cap("10uF")), "t")) == []


def test_value_and_mpn_naming_different_parts():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_parts import check_mpn_value_mismatch
    diode = lambda ref, value, mpn: Component(ref, value, "Diode_SMD:D_SOD-123", (Pin("1", "A"), Pin("2", "K")), fields={"MPN": mpn})
    found = check_mpn_value_mismatch(DesignSnapshot((diode("D2", "MMSD4148T1G", "CD1206-S01575"),
                                                     diode("D6", "MMSD4148T1G", "CD1206-S01575")), "t"))
    assert [f.refs for f in found] == [("D2", "D6")]
    same = (diode("D4", "B5819W", "1N5819HW-7-F"), diode("D5", "SOD-523_BSD5C051L", "BSD5C051L"), diode("D7", "SS14", "C2480"))
    assert check_mpn_value_mismatch(DesignSnapshot(same, "t")) == []


def test_polarized_symbols_on_ceramic_chip_footprints_are_one_note():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_parts import check_polarized_symbol
    cap = lambda ref, lib, fp: Component(ref, "10u", fp, (Pin("1", "+9V"), Pin("2", "GND")), fields={"lib_id": lib})
    parts = (cap("C1", "Device:C_Polarized", "Capacitor_SMD:C_0805_2012Metric"),
             cap("C4", "Device:C_Polarized", "Capacitor_SMD:C_0805_2012Metric"),
             cap("C5", "Device:C_Polarized", "Capacitor_SMD:CP_Elec_6.3x7.7"), cap("C6", "Device:C", "Capacitor_SMD:C_0805_2012Metric"))
    found = check_polarized_symbol(DesignSnapshot(parts, "t"))
    assert [(f.severity.value, f.refs) for f in found] == [("info", ("C1", "C4"))]


def test_tvs_stand_off_below_the_rail_it_protects():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_tables import check_tvs_standoff
    tvs = lambda value, net: Component("D7", value, "Diode_SMD:D_SMA", (Pin("1", net, "K"), Pin("2", "GND", "A")))
    ldo = Component("U5", "NCP1117", "", (Pin("3", "VIN", "VI"), Pin("2", "5VDC", "VO"), Pin("1", "GND", "GND")))
    oring = Component("D3", "B5819W", "Diode_SMD:D_SOD-123", (Pin("1", "VIN"), Pin("2", "PWRIN")))
    load = Component("C6", "47u", "", (Pin("1", "VIN"), Pin("2", "GND")))
    (found,) = check_tvs_standoff(DesignSnapshot((tvs("SMAJ6.0A", "PWRIN"), ldo, oring, load), "t"))
    assert found.refs == ("D7",) and "PWRIN must be at least 6.3 V" in found.evidence
    assert check_tvs_standoff(DesignSnapshot((tvs("SMAJ15A", "PWRIN"), ldo, oring, load), "t")) == []
    assert [f.refs for f in check_tvs_standoff(DesignSnapshot((tvs("SMBJ5.0A", "+12V"),), "t"))] == [("D7",)]


def test_motor_sense_resistor_package_too_small_for_full_current():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_resistor_power_rating
    def board(driver, ohms, package):
        ic = Component("U1", driver, "", (Pin("6", "/ISA", "ISENA" if driver.startswith("DRV8825") else "AISEN"),
                                          Pin("1", "GND", "GND", "power_in")))
        res = Component("R3", ohms, f"Resistor_SMD:R_{package}_Metric", (Pin("1", "/ISA"), Pin("2", "GND")))
        return [f for f in check_resistor_power_rating(DesignSnapshot((ic, res), "t")) if "motor current" in f.title]
    assert [f.refs for f in board("DRV8825PWPR", "0.1", "0603")] == [("R3", "U1")]
    assert board("DRV8825PWPR", "0.1", "2512") == []
    assert board("DRV8833PWPR", "300m", "1206") == []     # 0.67 A trip: 0.13 W in a 0.25 W part


def test_high_threshold_mosfets_driven_from_a_3v3_gpio():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_circuit import check_level_mismatch
    pico = Component("U1", "PicoW", "", (Pin("27", "/G1", "GPIO21"), Pin("21", "/G2", "GPIO16")))
    fet = lambda ref, value, gate: Component(ref, value, "Package_TO_SOT_THT:TO-92", (Pin("1", "GND", "S"), Pin("2", gate, "G"),
                                                                                      Pin("3", f"/{ref}D", "D")))
    found = [f for f in check_level_mismatch(DesignSnapshot((pico, fet("Q1", "2N7000", "/G1"), fet("Q2", "2N7000", "/G2")), "t"))
             if "GPIO" in f.title]
    assert [f.refs for f in found] == [("Q1", "Q2", "U1")]
    assert not [f for f in check_level_mismatch(DesignSnapshot((pico, fet("Q1", "2N7002", "/G1")), "t")) if "GPIO" in f.title]


def test_i2c_pullups_on_a_switched_rail_with_an_always_on_slave():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.audit_rules import check_i2c_pullups
    mcu = Component("U1", "ESP32-S3-WROOM-1", "", (Pin("1", "3V3", "3V3", "power_in"), Pin("2", "I2C_SDA", "IO8"),
                                                   Pin("3", "I2C_SCL", "IO9"), Pin("4", "/A", "IO1"), Pin("5", "/B", "IO2")))
    accel = Component("U7", "LIS2DH12TR", "", (Pin("1", "3V3", "VDD", "power_in"), Pin("2", "I2C_SDA", "SDA"),
                                               Pin("3", "I2C_SCL", "SCL")))
    codec = Component("U4", "ES8311", "", (Pin("1", "AUDIO_3V3", "VDD", "power_in"), Pin("2", "I2C_SDA", "CDATA"),
                                           Pin("3", "I2C_SCL", "CCLK")))
    switch = Component("Q1", "SI2301CDS", "", (Pin("1", "AUDIO_PWR_N", "G"), Pin("2", "3V3", "S"), Pin("3", "AUDIO_3V3", "D")))
    pulls = (Component("R15", "4.7k", "", (Pin("1", "AUDIO_3V3"), Pin("2", "I2C_SCL"))),
             Component("R16", "4.7k", "", (Pin("1", "AUDIO_3V3"), Pin("2", "I2C_SDA"))))
    found = [f for f in check_i2c_pullups(DesignSnapshot((mcu, accel, codec, switch, *pulls), "t")) if "switched" in f.title]
    assert len(found) == 1 and "U7" in found[0].refs and "Q1" in found[0].refs
    # Only the MCU on the always-on rail: switching the sensor and its pull-ups off together is fine.
    assert not [f for f in check_i2c_pullups(DesignSnapshot((mcu, codec, switch, *pulls), "t")) if "switched" in f.title]


def test_w5500_reserved_pins_must_be_grounded():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_reserved_pins
    chip = lambda net: Component("U2", "W5500", "", (Pin("23", net(23), "RSVD"), Pin("38", net(38), "RSVD"), Pin("1", "GND", "GND")))
    (found,) = check_reserved_pins(DesignSnapshot((chip(lambda n: f"unconnected-(U2-RSVD-Pad{n})"),), "t"))
    assert found.refs == ("U2",) and "reserved pin 23 is" in found.title  # 38-42 stay open in WIZnet's designs
    assert check_reserved_pins(DesignSnapshot((chip(lambda n: "GND"),), "t")) == []


def test_passive_part_number_case_size_differs_from_footprint():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_parts import check_footprint_kind_mismatch
    cap = lambda ref, fp, mpn: Component(ref, "0.1uF", f"Capacitor_SMD:C_{fp}_Metric", (Pin("1", "+3V3"), Pin("2", "GND")),
                                         fields={"TME Part Number": mpn})
    found = check_footprint_kind_mismatch(DesignSnapshot((cap("C3", "0402", "CL10B104KO8NNND"), cap("C11", "0402", "CL10B104KO8NNND"),
                                                          cap("C4", "0603", "CL10B104KO8NNND"), cap("C5", "0603", "GRM188R71C104KA01D")), "t"))
    assert [(f.refs, "is 0603 but the footprint is 0402" in f.title) for f in found] == [(("C3", "C11"), True)]


def test_case_size_read_from_a_symbol_named_after_the_part():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_parts import check_footprint_kind_mismatch
    cap = lambda ref, fp, lib_id, **more: Component(ref, "10uF", f"Capacitor_SMD:C_{fp}_1608Metric",
                                                    (Pin("1", "+3V3"), Pin("2", "GND")), fields={"lib_id": lib_id, **more})
    found = check_footprint_kind_mismatch(DesignSnapshot((
        cap("C1", "0603", "easyeda:CL05A106MP5NUNC"), cap("C2", "0402", "easyeda:CL05B104KO5NNNC"),
        cap("C3", "0603", "Device:C"), cap("C4", "0603", "lib:CL05A106MP5NUNC", MPN="CL10A106MP8NNNC")), "t"))
    # C4: an MPN field wins over the symbol name.
    assert [(f.refs, "symbol name 'CL05A106MP5NUNC'" in f.evidence) for f in found] == [(("C1",), True)]


@pytest.mark.parametrize("ref,value,footprint,fields,hit", [
    ("F1", "1.1A", "Fuse:Fuse_0805_2012Metric", {"MPN": "MF-MSMF110-2"}, True),
    ("F2", "1.1A", "Fuse:Fuse_1812_4532Metric", {"MPN": "MF-MSMF110-2"}, False),
    ("L3", "DFE252012P-4R7M", "Resistor_SMD:R_0805_2012Metric", {}, True),
    ("FB1", "BLM18AG601SN1D", "Inductor_SMD:L_0402_1005Metric", {}, True),
    ("FB2", "BLM18AG601SN1D", "Inductor_SMD:L_0603_1608Metric", {}, False),
    ("L1", "27nH", "Inductor_SMD:L_0603_1608Metric", {"MPN": "LQG15HS27NJ02D"}, True),
    ("L2", "4u7", "Inductor_SMD:L_1008_2520Metric", {"MPN": "DFE252012P-4R7M"}, False)])
def test_bead_inductor_and_ptc_case_size_from_part_number(ref, value, footprint, fields, hit):
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_parts import check_footprint_kind_mismatch
    comp = Component(ref, value, footprint, (Pin("1", "+5V"), Pin("2", "VBUS")), fields=fields)
    assert bool(check_footprint_kind_mismatch(DesignSnapshot((comp,), "t"))) is hit


def test_esp32_module_antenna_variant_differs_from_footprint():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_parts import check_footprint_kind_mismatch
    mod = lambda value, fp: Component("U1", value, f"RF_Module:{fp}", (Pin("1", "GND"),))
    assert len(check_footprint_kind_mismatch(DesignSnapshot((mod("ESP32-WROOM-32", "ESP32-WROOM-32U"),), "t"))) == 1
    assert len(check_footprint_kind_mismatch(DesignSnapshot((mod("ESP32-S3-WROOM-1", "ESP32-S3-WROOM-1U"),), "t"))) == 1
    for value, fp in (("ESP32-S3-WROOM-1U-N16R8", "ESP32-S3-WROOM-1U"), ("ESP32-S3-WROOM-1-N8", "ESP32-S3-WROOM-1"),
                      ("ESP32-WROOM-32E", "ESP32-WROOM-32D")):
        assert check_footprint_kind_mismatch(DesignSnapshot((mod(value, fp),), "t")) == [], value


def test_mlcc_part_number_voltage_code():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_cap_voltage_rating
    cap = lambda ref, value, mpn, rail="+3V3": Component(ref, value, "Capacitor_SMD:C_0603_1608Metric",
                                                         (Pin("1", rail), Pin("2", "GND")), fields={"MPN": mpn})
    from velatrace.rules_parts import check_mpn_value_mismatch
    pair = DesignSnapshot((cap("C15", "10uF 50v", "GRM188R61A106ME69D"), cap("C16", "1uF 50v", "GRM188R61A105KA61D")), "t")
    found = check_mpn_value_mismatch(pair)
    assert [(f.rule, f.refs) for f in found] == [("part.mpn_value_mismatch", ("C15", "C16"))]
    assert check_cap_voltage_rating(pair) == []
    over = check_cap_voltage_rating(DesignSnapshot((cap("C1", "10uF", "GRM188R61A106ME69D", "+12V"),), "t"))
    assert [f.title for f in over] == ["C1 is rated 10 V on the 12 V rail +12V"]
    assert check_cap_voltage_rating(DesignSnapshot((cap("C2", "100nF", "CL10B104KB8NNNC", "+12V"),), "t")) == []


def test_generic_transistor_names_and_dnp_typed_as_a_value():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.audit_rules import check_values
    q = Component("Q1", "Q_PNP_BCE", "Package_TO_SOT_SMD:SOT-23", (Pin("1", "/B", "B"), Pin("2", "+5V", "E"), Pin("3", "/C", "C")),
                  fields={"lib_id": "Device:Q_PNP_BCE"})
    c = Component("C43", "DNP", "Capacitor_SMD:C_0402_1005Metric", (Pin("1", "/ANT"), Pin("2", "GND")))
    found = {f.rule: f.refs for f in check_values(DesignSnapshot((q, c), "t"))}
    assert found.get("value.missing") == ("Q1",) and found.get("value.dnp_not_marked") == ("C43",)


def test_5v_pixel_led_data_straight_from_a_3v3_gpio():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_circuit import check_level_mismatch
    mcu = Component("U2", "ESP32-WROOM-32", "", (Pin("1", "+3V3", "3V3", "power_in"), Pin("2", "/LED", "IO21")))
    led = lambda vdd: Component("D7", "WS2812B", "LED_SMD:LED_WS2812B_PLCC4_5.0x5.0mm",
                                (Pin("1", vdd, "VDD"), Pin("3", "GND", "VSS"), Pin("4", "/DIN", "DIN"), Pin("2", "/DOUT", "DOUT")))
    res = Component("R9", "470", "", (Pin("1", "/LED"), Pin("2", "/DIN")))
    pixel = lambda snap: [f for f in check_level_mismatch(snap) if "takes its data" in f.title]
    assert [f.refs for f in pixel(DesignSnapshot((mcu, led("+5V"), res), "t"))] == [("D7", "U2")]
    assert pixel(DesignSnapshot((mcu, led("+3V3"), res), "t")) == []


def test_5v_pixel_led_data_from_a_header_pulled_up_to_3v3():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_circuit import check_level_mismatch
    led = Component("D11", "SK6812", "LED_SMD:LED_SK6812_PLCC4_5.0x5.0mm_P3.2mm",
                    (Pin("1", "+5V", "VDD"), Pin("3", "GND", "VSS"), Pin("4", "/DIN", "DIN"), Pin("2", "/DOUT", "DOUT")))
    conn = Component("J5", "Conn_01x10", "Connector_PinHeader_2.54mm:PinHeader_1x10_P2.54mm_Vertical",
                     (Pin("9", "/DIN"), Pin("1", "+3V3"), Pin("2", "+5V"), Pin("10", "GND")))
    reg = Component("U1", "AP2112K-3.3", "", (Pin("1", "+5V", "VIN", "power_in"), Pin("5", "+3V3", "VOUT", "power_out")))
    pull = lambda rail: Component("R7", "10k", "", (Pin("1", rail), Pin("2", "/DIN")))
    pixel = lambda *parts: [f for f in check_level_mismatch(DesignSnapshot((led, conn, reg, *parts), "t"))
                            if "takes its data" in f.title]
    assert [(f.refs, f.severity) for f in pixel(pull("+3V3"))] == [(("D11", "R7", "J5"), Severity.INFO)]
    assert pixel(pull("+5V")) == []   # pulled to the LED rail: an open-drain driver reaches 5 V
    buffer = Component("U4", "74AHCT1G125", "", (Pin("4", "/DIN", "Y", "output"), Pin("5", "+5V", "VCC", "power_in")))
    assert pixel(pull("+3V3"), buffer) == []


def test_5v_avr_on_an_i2c_bus_pulled_up_only_to_3v3():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_circuit import check_level_mismatch
    avr = lambda vcc: Component("U6", "ATmega328PB-A", "", (
        Pin("4", vcc, "VCC", "power_in"), Pin("18", "Net-(U6-AVCC)", "AVCC", "power_in"), Pin("5", "GND", "GND", "power_in"),
        Pin("27", "IC_SDA", "PC4", "bidirectional"), Pin("28", "IC_SCL", "PC5", "bidirectional")))
    expander = Component("U2", "MCP23017", "", (Pin("9", "3.3VDC", "VDD", "power_in"), Pin("13", "IC_SDA", "SDA"),
                                                 Pin("12", "IC_SCL", "SCK")))
    pulls = lambda rail: (Component("R16", "4k7", "", (Pin("1", rail), Pin("2", "IC_SCL"))),
                          Component("R17", "4k7", "", (Pin("1", rail), Pin("2", "IC_SDA"))))
    found = lambda *parts: [f for f in check_level_mismatch(DesignSnapshot(parts, "t")) if "I2C bus" in f.title]
    assert [(f.refs, f.nets, f.severity) for f in found(avr("5VDC"), expander, *pulls("3.3VDC"))] == [
        (("U6", "R17", "R16"), ("IC_SDA", "IC_SCL"), Severity.INFO)]
    assert found(avr("+3V3"), expander, *pulls("+3V3")) == []
    assert found(avr("+5V"), expander, *pulls("+5V")) == []
    shifter = Component("Q1", "BSS138", "", (Pin("1", "3.3VDC", "G"), Pin("2", "IC_SDA", "S"), Pin("3", "SDA_5V", "D")))
    assert [f.nets for f in found(avr("+5V"), expander, *pulls("+3V3"), shifter)] == [("IC_SCL",)]


def test_vdc_suffixed_rails_have_a_voltage():
    from velatrace.bom import is_power, rail_voltage
    assert rail_voltage("3.3VDC") == Decimal("3.3") and rail_voltage("/12VDC") == 12 and is_power("5VDC")
    assert rail_voltage("VDC") is None


def test_5v_hc_logic_inputs_straight_from_a_3v3_gpio():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_circuit import check_level_mismatch
    mcu = Component("U1", "ESP32-WROOM-32D", "", (Pin("1", "+3V3", "3V3", "power_in"), Pin("2", "/L1", "IO16"),
                                                 Pin("3", "/Q", "IO17")))
    chip = lambda value, vcc: Component("U5", value, "", (
        Pin("20", vcc, "VCC", "power_in"), Pin("2", "/L1", "A0", "tri_state"), Pin("9", "/Q", "QH", "tri_state")))
    hc = lambda snap: [f for f in check_level_mismatch(snap) if f.refs[0] == "U5"]
    assert [(f.refs, f.nets) for f in hc(DesignSnapshot((mcu, chip("74HC245", "+5V")), "t"))] == [(("U5", "U1"), ("+5V", "/L1"))]
    assert hc(DesignSnapshot((mcu, chip("74HCT245", "+5V")), "t")) == []   # TTL thresholds
    assert hc(DesignSnapshot((mcu, chip("74HC245", "+3V3")), "t")) == []


def test_li_ion_charger_bat_pin_does_not_excuse_an_unprotected_battery_connector():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.audit_rules import check_connector_protection
    conn = Component("J2", "JST_PH_2", "Connector_JST:JST_PH_S2B-PH-K_1x02_P2.00mm_Horizontal", (Pin("1", "VBAT"), Pin("2", "GND")))
    def board(chip, pin):
        ic = Component("U1", chip, "", (Pin("3", "VBAT", pin, "power_in"), Pin("2", "GND", "GND", "power_in")))
        load = Component("U2", "ESP32-C3", "", (Pin("1", "VBAT", "VDD", "power_in"), Pin("2", "GND", "GND", "power_in")))
        return check_connector_protection(DesignSnapshot((conn, ic, load), "t"))
    assert [f.refs[0] for f in board("TP4056", "BAT")] == ["J2"]
    assert board("DS3231M", "VBAT") == []     # an RTC's backup pin manages its coin cell


def test_capacitors_whose_second_end_meets_nothing():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_power_unconnected
    mcu = Component("U1", "RP2040", "", (Pin("1", "+3.3V", "IOVDD", "power_in"), Pin("2", "GND", "GND", "power_in")))
    cap = lambda ref, far: Component(ref, "100n", "", (Pin("1", "+3.3V"), Pin("2", far)))
    found = [f for f in check_power_unconnected(DesignSnapshot((mcu, cap("C13", "Net-(C13-Pad2)"), cap("C14", "Net-(C13-Pad2)")), "t"))
             if "to nothing" in f.title]
    assert [f.refs for f in found] == [("C13", "C14")]
    assert not [f for f in check_power_unconnected(DesignSnapshot((mcu, cap("C13", "GND"), cap("C14", "GND")), "t"))
                if "to nothing" in f.title]


def test_li_ion_charger_bat_pin_without_a_capacitor():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_power_unconnected
    chg = Component("U2", "TP4056", "", (Pin("5", "/BATT+", "BAT", "power_out"), Pin("4", "+5V", "VCC", "power_in"),
                                         Pin("3", "GND", "GND", "power_in")))
    conn = Component("J8", "BATT", "", (Pin("1", "/BATT+"), Pin("2", "GND")))
    bare = [f for f in check_power_unconnected(DesignSnapshot((chg, conn), "t")) if "BAT has no capacitor" in f.title]
    assert [f.refs for f in bare] == [("U2",)]
    cap = Component("C5", "4.7u", "", (Pin("1", "/BATT+"), Pin("2", "GND")))
    assert not [f for f in check_power_unconnected(DesignSnapshot((chg, conn, cap), "t")) if "BAT has no capacitor" in f.title]


def test_1117_ldo_with_too_little_output_capacitance():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_power import check_reg_out_cap_missing
    ldo = Component("U5", "AMS1117-3.3", "Package_TO_SOT_SMD:SOT-223-3_TabPin2",
                    (Pin("3", "+5V", "VI", "power_in"), Pin("2", "+3V3", "VO", "power_out"), Pin("1", "GND", "GND", "power_in")))
    load = Component("U1", "MCU", "", (Pin("1", "+3V3", "VDD", "power_in"), Pin("2", "GND", "GND", "power_in")))
    cap = lambda ref, value: Component(ref, value, "", (Pin("1", "+3V3"), Pin("2", "GND")))
    small = check_reg_out_cap_missing(DesignSnapshot((ldo, load, cap("C9", "100n"), cap("C34", "100n")), "t"))
    assert [f.title for f in small] == ["U5 (AMS1117-3.3) has only 0.2 µF on its output +3V3"]
    assert check_reg_out_cap_missing(DesignSnapshot((ldo, load, cap("C9", "100n"), cap("C10", "22u")), "t")) == []


def test_stm32_vdda_under_1uf():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_power_unconnected
    mcu = Component("U1", "STM32H743IITx", "", (Pin("39", "VDDA", "VDDA", "power_in"), Pin("1", "GND", "VSS", "power_in")))
    cap = lambda ref, value: Component(ref, value, "", (Pin("1", "VDDA"), Pin("2", "GND")))
    vdda = lambda *parts: [f for f in check_power_unconnected(DesignSnapshot((mcu, *parts), "t")) if "VDDA has only" in f.title]
    assert [f.refs for f in vdda(cap("C34", "100n"))] == [("U1",)]
    assert vdda(cap("C34", "100n"), cap("C35", "1u")) == []


def test_linear_charger_input_under_1uf():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_power_unconnected
    chg = Component("U2", "TP4056", "", (Pin("4", "+5V", "V_{CC}", "power_in"), Pin("3", "GND", "GND", "power_in"),
                                         Pin("5", "BAT", "BAT", "power_out")))
    bat = Component("C9", "10u", "", (Pin("1", "BAT"), Pin("2", "GND")))
    cap = lambda ref, value, b="GND": Component(ref, value, "", (Pin("1", "+5V"), Pin("2", b)))
    small = lambda *parts: [f for f in check_power_unconnected(DesignSnapshot((chg, bat, *parts), "t"))
                            if "input has only" in f.title]
    assert [(f.refs, f.severity) for f in small(cap("C3", "0.1uF"))] == [(("U2",), Severity.INFO)]
    assert small(cap("C3", "0.1uF"), cap("C1", "10u")) == []
    assert small(cap("C3", "0.1uF"), cap("C1", "10u", b="SHIELD")) == []   # unknown return: not judged


def test_internal_regulator_pin_under_its_datasheet_minimum():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_power_unconnected
    drv = Component("U3", "TMC2209-LA", "", (Pin("8", "/5VOUT", "5VOUT", "power_out"), Pin("1", "GND", "GND", "power_in")))
    cap = lambda value: Component("C15", value, "", (Pin("1", "/5VOUT"), Pin("2", "GND")))
    small = lambda c: [f for f in check_power_unconnected(DesignSnapshot((drv, c), "t")) if "datasheet asks" in f.title]
    assert [f.refs for f in small(cap("100n"))] == [("U3",)]
    assert small(cap("4.7u")) == []


def test_load_sharing_p_fet_is_not_reverse_polarity_protection():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.audit_rules import check_connector_protection
    conn = Component("J1", "JST_PH_2", "Connector_JST:JST_PH_S2B-PH-K_1x02_P2.00mm_Horizontal", (Pin("1", "VBAT"), Pin("2", "GND")))
    load = Component("U2", "ESP32-C3", "", (Pin("1", "VSYS", "VDD", "power_in"), Pin("2", "GND", "GND", "power_in")))
    chg = Component("U1", "TP4056", "", (Pin("5", "VBAT", "BAT", "power_out"), Pin("4", "+5V", "VCC", "power_in"),
                                         Pin("3", "GND", "GND", "power_in")))
    fet = lambda gate: Component("Q1", "AO3401A", "Package_TO_SOT_SMD:SOT-23", (Pin("1", gate, "G"), Pin("2", "VSYS", "S"),
                                                                               Pin("3", "VBAT", "D")))
    supply = Component("J5", "USB", "", (Pin("1", "+5V", "VBUS"), Pin("2", "GND", "GND")))
    found = lambda gate: [f for f in check_connector_protection(DesignSnapshot((conn, load, chg, fet(gate), supply), "t"))
                          if f.refs[0] == "J1"]
    assert found("+5V")                       # gated from VBUS: a load-sharing switch
    assert not found("GND")                   # gate to ground: the standard reverse-polarity P-FET


def test_module_and_regulator_capacitors_only_need_to_be_within_12mm():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.audit_rules import check_decoupling
    def board(value, distance):
        part = Component("U6", value, "PCM_Espressif:ESP32-S3-WROOM-1", (Pin("2", "+3V3", "3V3", "power_in", (0.0, 0.0)),
                                                                     Pin("1", "GND", "GND", "power_in", (0.0, 1.0))))
        cap = Component("C4", "10u", "Capacitor_SMD:C_0805", (Pin("1", "+3V3", position_mm=(distance, 0.0)),
                                                             Pin("2", "GND", position_mm=(distance, 1.0))))
        return [f.rule for f in check_decoupling(DesignSnapshot((part, cap), "t"))]
    assert board("ESP32-S3-WROOM-1", 28.7) == ["decoupling.far"]
    assert board("ESP32-S3-WROOM-1", 8.0) == []      # within 12 mm is fine for a module


@pytest.mark.parametrize("value,distance,hit", [("ESP32-S3-WROOM-1", 28.7, True), ("ESP32-S3-WROOM-1", 8.0, False),
                                                ("RaspberryPi_Pico", 28.7, False)])
def test_espressif_module_on_an_rf_module_footprint_judged_on_distance(value, distance, hit):
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.audit_rules import check_decoupling
    module = Component("U6", value, "RF_Module:ESP32-S3-WROOM-1", (Pin("2", "+3V3", "3V3", "power_in", (0.0, 0.0)),
                                                                Pin("1", "GND", "GND", "power_in", (0.0, 1.0))))
    cap = Component("C4", "10u", "Capacitor_SMD:C_0805", (Pin("1", "+3V3", position_mm=(distance, 0.0)),
                                                         Pin("2", "GND", position_mm=(distance, 1.0))))
    far = [f.refs for f in check_decoupling(DesignSnapshot((module, cap), "t")) if f.rule == "decoupling.far"]
    assert far == ([("U6", "C4")] if hit else [])


def test_required_supply_pins_left_open():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_power_unconnected
    gnss = lambda net: Component("U13", "MAX-M10S", "", (Pin("8", "+3V3", "VCC", "power_in"), Pin("1", "GND", "GND", "power_in"),
                                                          Pin("6", net, "V_BCKP", "power_in")))
    open_ = [f for f in check_power_unconnected(DesignSnapshot((gnss("unconnected-(U13-V_BCKP-Pad6)"),), "t")) if "left open" in f.title]
    assert [f.refs for f in open_] == [("U13",)]
    assert not [f for f in check_power_unconnected(DesignSnapshot((gnss("+3V3"),), "t")) if "left open" in f.title]


def test_usb_uart_internal_3v3_joined_to_a_regulator_output():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_power_unconnected
    ftdi = lambda vcc: Component("U4", "FT231XQ-R", "", (Pin("1", vcc, "VCC", "power_in"), Pin("2", "3V3OUT", "3V3OUT", "power_out"),
                                                          Pin("3", "GND", "GND", "power_in")))
    ldo = Component("U5", "AMS1117-3.3", "", (Pin("1", "+5V", "VI", "power_in"), Pin("2", "3VP", "VO", "power_out"),
                                              Pin("3", "GND", "GND", "power_in")))
    link = Component("R9", "0R", "", (Pin("1", "3V3OUT"), Pin("2", "3VP")))
    fight = lambda vcc: [f for f in check_power_unconnected(DesignSnapshot((ftdi(vcc), ldo, link), "t")) if "own 3.3 V" in f.title]
    assert [f.refs for f in fight("VBUS")] == [("U4", "U5")]
    assert fight("+3V3") == []


@pytest.mark.parametrize("regulator,hit", [("NCP1117-5.0_SOT223", True), ("LM7805", True), ("AMS1117-3.3", False),
                                           ("AP2112K-3.3TRG1", False)])
def test_driver_internal_3v3_on_a_rail_held_at_another_voltage(regulator, hit):
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_power_unconnected
    drv = Component("U3", "DRV8825", "", (Pin("15", "VCC", "V3P3OUT", "passive"), Pin("14", "GND", "GND", "power_in")))
    reg = Component("U2", regulator, "", (Pin("3", "VIN", "VI", "power_in"), Pin("2", "VCC", "VO", "power_out"),
                                          Pin("1", "GND", "GND", "power_in")))
    hits = [f for f in check_power_unconnected(DesignSnapshot((drv, reg), "t")) if "held at" in f.title]
    assert [(f.rule, f.refs) for f in hits] == ([("net.output_contention", ("U3", "U2"))] if hit else [])


def test_5v_usb_uart_driving_an_esp32_rx():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_circuit import check_level_mismatch
    ch = lambda vcc: Component("U2", "CH340C", "", (Pin("16", vcc, "VCC", "power_in"), Pin("2", "/TXD", "TXD", "output"),
                                                    Pin("8", "GND", "GND", "power_in")))
    esp = Component("U4", "ESP32-WROOM-32", "", (Pin("34", "/TXD", "RXD0/IO3", "input"), Pin("1", "GND", "GND", "power_in")))
    level = lambda vcc: [f for f in check_level_mismatch(DesignSnapshot((ch(vcc), esp), "t")) if "logic" in f.title]
    assert [f.refs for f in level("+5V")] == [("U2", "U4")]
    assert level("+3V3") == []


def test_esp32_c3_boot_straps_without_pull_ups():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_tables import check_strap_pins
    c3 = Component("U3", "ESP32-C3-WROOM-02-H4", "", (Pin("1", "+3V3", "3V3", "power_in"), Pin("16", "/IO2", "IO2"),
                                                       Pin("7", "/IO8", "IO8"), Pin("2", "GND", "GND", "power_in")))
    hdr = Component("J5", "Header", "", (Pin("1", "/IO8"), Pin("2", "/IO2")))
    pull = lambda ref, net: Component(ref, "10k", "", (Pin("1", "+3V3"), Pin("2", net)))
    assert [f.rule for f in check_strap_pins(DesignSnapshot((c3, hdr), "t"))] == ["mcu.strap_pins"]
    assert check_strap_pins(DesignSnapshot((c3, hdr, pull("R1", "/IO2"), pull("R2", "/IO8")), "t")) == []


def test_to92_numbered_bjt_symbol_on_a_sot23_footprint():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_parts import check_pinout_mismatch
    q = lambda names: Component("Q1", "S8050", "Package_TO_SOT_SMD:SOT-23", tuple(Pin(str(i + 1), f"/N{i}", n) for i, n in enumerate(names)))
    assert [f.refs for f in check_pinout_mismatch(DesignSnapshot((q("EBC"),), "t"))] == [("Q1",)]
    assert check_pinout_mismatch(DesignSnapshot((q("BEC"),), "t")) == []


def test_generic_value_named_by_a_part_or_manufacturer_field():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.audit_rules import check_values
    led = lambda fields: Component("D1", "LED", "LED_SMD:LED_0805_2012Metric", (Pin("1", "/A"), Pin("2", "GND")), fields=fields)
    missing = lambda fields: [f for f in check_values(DesignSnapshot((led(fields),), "t")) if f.rule == "value.missing"]
    assert missing({}) and missing({"Manufacturer": "Lite-On"})        # a maker's name does not name the part
    assert not missing({"MANUFACTURER": "LTST-C170GKT"}) and not missing({"Part": "30R090UU"})


def test_value_missing_skips_empty_connectors_and_bom_excluded_parts():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.audit_rules import check_values
    term = Component("J1", "~", "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-1,5-2_1x02_P5.00mm", (Pin("1", "/A"), Pin("2", "GND")))
    ign = Component("D9", "LED", "LED_THT:LED_D3.0mm", (Pin("1", "/B"), Pin("2", "GND")), fields={"JLCPCB_IGNORE": "true"})
    dual = Component("D8", "LED_Dual_AKA", "LED_THT:LED_D5.0mm-3", (Pin("1", "/C"), Pin("2", "GND")), fields={"Mfr Part Nr": "WP59EGW"})
    assert [f for f in check_values(DesignSnapshot((term, ign, dual), "t")) if f.rule == "value.missing"] == []


def test_magnetic_buzzer_switched_without_a_flyback_diode():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_flyback_missing
    bz = Component("BZ1", "Buzzer 5V HYG-8503A", "", (Pin("1", "+5V", "+"), Pin("2", "/BZ", "-")))
    q = Component("Q1", "2N7002", "Package_TO_SOT_SMD:SOT-23", (Pin("1", "/G", "G"), Pin("2", "GND", "S"), Pin("3", "/BZ", "D")))
    found = lambda *extra: [f.refs for f in check_flyback_missing(DesignSnapshot((bz, q, *extra), "t"))]
    assert found() == [("BZ1", "Q1")]
    assert found(Component("D5", "1N4148", "", (Pin("1", "+5V", "K"), Pin("2", "/BZ", "A")))) == []
    piezo = Component("BZ1", "PS1240", "", bz.pins)
    assert check_flyback_missing(DesignSnapshot((piezo, q), "t")) == []


def test_low_side_output_terminals_without_flyback_diodes():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_flyback_missing
    q = Component("Q1", "AO3400A", "Package_TO_SOT_SMD:SOT-23", (Pin("1", "/G1", "G"), Pin("2", "GND", "S"), Pin("3", "/OUT1_GND", "D")))
    term = lambda value: Component("J2", value, "TerminalBlock_Phoenix:X", (Pin("1", "+12V"), Pin("2", "/OUT1_GND")))
    notes = lambda value, *extra: [f.severity.value for f in check_flyback_missing(DesignSnapshot((q, term(value), *extra), "t"))]
    assert notes("OUT1") == ["info"]
    assert notes("OUT1", Component("D1", "SS14", "", (Pin("1", "+12V", "K"), Pin("2", "/OUT1_GND", "A")))) == []
    assert notes("Remote button") == ["info"]      # the drain net name says OUT


def test_many_supply_pin_groups_sharing_few_capacitors():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.audit_rules import check_decoupling
    corners = [(0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)]
    ic = Component("U4", "RP2040", "", tuple(Pin(str(i + 1), "+3V3", "IOVDD", "power_in", xy) for i, xy in enumerate(corners))
                   + (Pin("9", "GND", "GND", "power_in", (5.0, 5.0)),))
    cap = lambda ref, xy: Component(ref, "100n", "", (Pin("1", "+3V3", position_mm=xy), Pin("2", "GND", position_mm=(xy[0], xy[1] + 1))))
    sparse = lambda *caps: [f for f in check_decoupling(DesignSnapshot((ic, *caps), "t")) if "supply-pin groups have no capacitor" in f.title]
    assert [f.refs for f in sparse(cap("C1", (1.0, 1.0)))] == [("U4",)]
    assert sparse(*(cap(f"C{i}", (x + 1, y + 1)) for i, (x, y) in enumerate(corners))) == []


def test_usb_data_lines_without_esd():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_usb_esd
    conn = Component("J1", "USB_C_Receptacle_USB2.0", "Connector_USB:USB_C_Receptacle_GCT_USB4085",
                     (Pin("A6", "/D+", "D+"), Pin("A7", "/D-", "D-"), Pin("A4", "VBUS", "VBUS")))
    mcu = lambda value: Component("U1", value, "", (Pin("1", "/DP", "USB_DP"), Pin("2", "/DM", "USB_DM")))
    r = lambda ref, a, b: Component(ref, "27", "Resistor_SMD:R_0402_1005Metric", (Pin("1", a), Pin("2", b)))
    board = lambda *extra, value="RP2040": check_usb_esd(DesignSnapshot((conn, mcu(value), r("R1", "/D+", "/DP"),
                                                                         r("R2", "/D-", "/DM"), *extra), "t"))
    assert [(f.rule, f.refs) for f in board()] == [("usb.esd_missing", ("J1", "U1"))]
    esd = Component("U2", "USBLC6-2SC6", "Package_TO_SOT_SMD:SOT-23-6", (Pin("1", "/D+", "I/O1"), Pin("3", "/D-", "I/O2")))
    assert board(esd) == []
    assert board(value="BQ25792") == []   # a charger reads D+/D- only to detect the source


def test_1117_fed_from_a_charger_output_that_follows_the_battery():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_tables import check_ldo_dropout
    charger = Component("U1", "MCP73871", "", (Pin("1", "+5V", "OUT", "power_out"), Pin("2", "VBAT", "VBAT")))
    fuse = Component("F2", "PTC 500mA", "Fuse:Fuse_0805_2012Metric", (Pin("1", "+5V"), Pin("2", "Net-(F2-Pad2)")))
    ldo = lambda value: Component("VR1", value, "", (Pin("3", "Net-(F2-Pad2)", "VIN", "power_in"),
                                                      Pin("2", "+3V3", "VOUT", "power_out"), Pin("1", "GND", "GND")))
    found = lambda value: [f.refs for f in check_ldo_dropout(DesignSnapshot((charger, fuse, ldo(value)), "t"))
                           if "follows the battery" in f.title]
    assert found("LM1117MPX-3.3") == [("VR1", "U1")]
    assert found("AP2112K-3.3") == []


def test_lp2985_output_below_its_2u2_minimum():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_power import check_reg_out_cap_missing
    ldo = Component("U3", "LP2985-3.3", "", (Pin("1", "+5V", "VIN", "power_in"), Pin("5", "+3V3", "VOUT", "power_out"),
                                             Pin("2", "GND", "GND", "power_in")))
    cap = lambda value: Component("C4", value, "Capacitor_SMD:C_0603_1608Metric", (Pin("1", "+3V3"), Pin("2", "GND")))
    small = lambda value: [f.refs[0] for f in check_reg_out_cap_missing(DesignSnapshot((ldo, cap(value)), "t")) if "only" in f.title]
    assert small("1uF") == ["U3"]
    assert small("2.2uF") == []


def test_stm32_pc13_sourcing_an_led():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_circuit import check_backup_pin_source
    mcu = Component("U1", "STM32F407VGTx", "", (Pin("7", "/LED1", "PC13"), Pin("8", "/LED2", "PA5"), Pin("9", "GND", "VSS")))
    res = lambda ref, pin_net, led_net: Component(ref, "1k", "Resistor_SMD:R_0603_1608Metric", (Pin("1", pin_net), Pin("2", led_net)))
    led = lambda ref, a, k: Component(ref, "LED_Red", "LED_SMD:LED_0603_1608Metric", (Pin("2", a, "A"), Pin("1", k, "K")))
    found = lambda *parts: [f.refs for f in check_backup_pin_source(DesignSnapshot((mcu, *parts), "t"))]
    assert found(res("R16", "/LED1", "/A1"), led("D8", "/A1", "GND"), res("R17", "/LED2", "/A2"), led("D9", "/A2", "GND")) == [("U1", "D8")]
    assert found(res("R16", "/LED1", "/K1"), led("D8", "+3V3", "/K1")) == []   # sinking is fine


def test_switch_transistors_and_catch_diodes_are_not_input_protection():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.audit_rules import _PROTECTION_VALUE, _Design, _protects
    assert not _PROTECTION_VALUE.search("PBSS4032NT") and not _PROTECTION_VALUE.search("SS8050")
    assert _PROTECTION_VALUE.search("SS34")
    fet = Component("Q1", "IRFZ44N", "", (Pin("1", "/G", "G"), Pin("2", "+12V", "D"), Pin("3", "/SW", "S")))
    catch = Component("D1", "SS34", "", (Pin("1", "+12V", "K"), Pin("2", "/SW", "A")))
    series = Component("D2", "SS34", "", (Pin("1", "+12V_IN", "A"), Pin("2", "+12V", "K")))
    shunt = Component("D3", "1N4007", "", (Pin("1", "+12V", "K"), Pin("2", "GND", "A")))
    design = _Design(DesignSnapshot((fet, catch, series, shunt), "t"))
    assert not _protects(design, fet, {"+12V"}) and not _protects(design, catch, {"+12V"})
    assert _protects(design, series, {"+12V_IN"}) and _protects(design, shunt, {"+12V"})
    assert not _protects(design, series, {"+12V"})   # an OR-ing diode from another source protects nothing here


def test_esp32_boot_strap_capacitor_racing_en():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.findings import Severity
    from velatrace.rules_tables import check_strap_pins
    esp = Component("U1", "ESP32-WROOM-32", "", (Pin("25", "/IO0", "IO0"), Pin("3", "/EN", "EN"), Pin("2", "+3V3", "3V3", "power_in")))
    two = lambda ref, value, a, b: Component(ref, value, "", (Pin("1", a), Pin("2", b)))
    en = (two("R1", "10k", "+3V3", "/EN"), two("C1", "1uF", "/EN", "GND"))   # 10 ms
    slow = lambda strap_cap: [f.severity for f in check_strap_pins(DesignSnapshot(
        (esp, *en, two("R2", "10k", "+3V3", "/IO0"), two("C2", strap_cap, "/IO0", "GND")), "t")) if "boot strap" in f.title]
    assert slow("1uF") == [Severity.WARNING]     # 10 ms, as slow as EN
    assert slow("470nF") == [Severity.INFO]      # 4.7 ms: margin only
    assert slow("100nF") == []                   # 1 ms: settles well before EN
    assert slow("1nF") == []


def test_usb_shell_left_unconnected():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_usb_shield
    conn = lambda shell: Component("J1", "USB_C_Receptacle_USB2.0", "Connector_USB:USB_C_Receptacle_GCT_USB4085",
                                   (Pin("A4", "VBUS", "VBUS"), Pin("A1", "GND", "GND"), Pin("S1", shell, "SHIELD")))
    assert [f.refs for f in check_usb_shield(DesignSnapshot((conn("unconnected-(J1-SHIELD-PadS1)"),), "t"))] == [("J1",)]
    assert check_usb_shield(DesignSnapshot((conn("GND"),), "t")) == []


def test_bulk_ceramic_in_a_tiny_case_on_5v():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_cap_dc_bias
    cap = lambda value, fp, rail: Component("C1", value, fp, (Pin("1", rail), Pin("2", "GND")))
    found = lambda *a: [f.refs for f in check_cap_dc_bias(DesignSnapshot((cap(*a),), "t"))]
    assert found("10uF", "Capacitor_SMD:C_0402_1005Metric", "+5V") == [("C1",)]
    assert found("10uF", "Capacitor_SMD:C_0805_2012Metric", "+5V") == []
    assert found("10uF", "Capacitor_SMD:C_0402_1005Metric", "+3V3") == []
    assert found("1uF", "Capacitor_SMD:C_0402_1005Metric", "+5V") == []


def test_stepper_driver_charge_pump_flying_cap():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_power import check_bootstrap_cap_missing
    drv = lambda cpo, cpi: Component("U3", "TMC2209-LA", "", (Pin("4", cpo, "CPO"), Pin("5", cpi, "CPI"), Pin("1", "GND", "GND", "power_in")))
    cap = Component("C5", "22nF", "Capacitor_SMD:C_0603_1608Metric", (Pin("1", "/CPO"), Pin("2", "/CPI")))
    found = lambda *parts: [f.refs for f in check_bootstrap_cap_missing(DesignSnapshot(parts, "t")) if "charge-pump" in f.title]
    assert found(drv("", "")) == [("U3",)]
    assert found(drv("/CPO", "/CPI"), cap) == []


def test_stm32_vref_plus_with_only_a_capacitor():
    from velatrace.models import Component, DesignSnapshot, Pin
    from velatrace.rules_ratings import check_power_unconnected
    mcu = lambda vref: Component("U1", "STM32G474CBTx", "", (Pin("20", vref, "VREF+", "power_in"), Pin("21", "+3V3A", "VDDA", "power_in"),
                                                           Pin("1", "+3V3", "VDD", "power_in"), Pin("2", "GND", "VSS", "power_in")))
    cap = lambda net: Component("C8", "100n", "Capacitor_SMD:C_0402_1005Metric", (Pin("1", net), Pin("2", "GND")))
    vref = lambda net: [f.refs for f in check_power_unconnected(DesignSnapshot((mcu(net), cap(net)), "t")) if "VREF+" in f.title]
    assert vref("Net-(U1-VREF+)") == [("U1", "C8")]
    assert vref("+3V3A") == []   # shared with VDDA


def test_dnp_connector_is_not_a_power_entry():
    import dataclasses
    jack = part("J1", "Conn_01x02", "Connector_JST:JST_PH_B2B-PH-K_1x02_P2.00mm_Vertical", ("1", "+12V"), ("2", "GND"))
    load = ic("U1", ("3", "+12V", "VIN", "power_in"))
    assert rules(design(jack, load), "connector.power_unprotected")
    assert rules(design(dataclasses.replace(jack, dnp=True), load), "connector.power_unprotected") == []


def test_flagged_open_pins_that_must_be_tied_by_part_family():
    pic = part("U6", "PIC18F458-I/P", "Package_DIP:DIP-40_W15.24mm", ("11", "+5V", "VDD", "power_in"),
               ("12", "GND", "VSS", "power_in"), ("38", "unconnected-(U6-RB5/PGM-Pad38)", "RB5/PGM", "bidirectional+no_connect"))
    rs = part("U5", "MAX3232", "Package_SO:SOIC-16", ("16", "+3V3", "VCC", "power_in"), ("15", "GND", "GND", "power_in"),
              ("10", "unconnected-(U5-T2IN-Pad10)", "T2IN", "input+no_connect"))
    hits = {f.refs: f for f in rules(design(pic, rs), "pin.input_floating") if "left open" in f.title}
    assert set(hits) == {("U6",), ("U5",)} and all(f.severity == Severity.INFO for f in hits.values())


def test_max232_with_internal_pull_ups_and_tied_pgm_are_quiet():
    old = part("U3", "MAX232", "Package_SO:SOIC-16", ("16", "+5V", "VCC", "power_in"), ("15", "GND", "GND", "power_in"),
               ("10", "unconnected-(U3-T2IN-Pad10)", "T2IN", "input+no_connect"))
    pic = part("U6", "PIC16F877A", "Package_DIP:DIP-40_W15.24mm", ("11", "+5V", "VDD", "power_in"),
               ("12", "GND", "VSS", "power_in"), ("36", "PGM", "RB3/PGM", "bidirectional"))
    pull = part("R1", "10k", "Resistor_SMD:R_0603_1608Metric", ("1", "PGM"), ("2", "GND"))
    assert [f for f in rules(design(old, pic, pull), "pin.input_floating") if "left open" in f.title] == []


def _f103(boot0_parts, pb2="unconnected-(U3-PB2-Pad28)"):
    mcu = part("U3", "STM32F103RDTx", "Package_QFP:LQFP-64_10x10mm_P0.5mm", ("1", "+3V3", "VBAT", "power_in"),
               ("31", "GND", "VSS", "power_in"), ("60", "BOOT0", "BOOT0", "input"), ("28", pb2, "PB2", "bidirectional"))
    return design(mcu, *boot0_parts)


def test_stm32f1_boot1_open_with_switchable_boot0_is_info():
    switch = [res("R16", "BOOT0", "SWB", "10k"), part("SW1", "SW_Push", "Button:SW_PUSH_6mm", ("1", "SWB"), ("2", "+3V3"))]
    hits = [f for f in rules(_f103(switch), "pin.input_floating") if "BOOT1" in f.title]
    assert [(f.refs, f.severity) for f in hits] == [(("U3",), Severity.INFO)]


def test_stm32f1_boot1_quiet_when_boot0_is_held_low_or_boot1_is_wired():
    assert not [f for f in rules(_f103([res("R16", "BOOT0", "GND", "10k")]), "pin.input_floating") if "BOOT1" in f.title]
    switch = [res("R16", "BOOT0", "SWB", "10k"), part("SW1", "SW_Push", "Button:SW_PUSH_6mm", ("1", "SWB"), ("2", "+3V3")),
              res("R17", "PB2", "GND", "10k")]
    assert not [f for f in rules(_f103(switch, pb2="PB2"), "pin.input_floating") if "BOOT1" in f.title]


def test_efuse_pgth_left_open_is_info():
    efuse = part("U3", "LM73100RPWR", "Package_SON:WQFN-16", ("1", "VIN", "IN", "power_in"), ("2", "GND", "GND", "power_in"),
                 ("4", "unconnected-(U3-PGTH-Pad4)", "PGTH", "input+no_connect"))
    assert [f.refs for f in rules(design(efuse), "pin.input_floating") if "left open" in f.title] == [("U3",)]


def _translator(dir_net, oe_net="GND", value="SN74LVC8T245PWR"):
    pins = [("1", "+1V8", "VCCA", "power_in"), ("24", "+3V3", "VCCB", "power_in"), ("12", "GND", "GND", "power_in"),
            ("2", dir_net, "DIR", "input"), ("22", oe_net, "~{OE}", "input"),
            ("3", "D0", "A1", "bidirectional"), ("6", "unconnected-(U3-A4-Pad6)", "A4", "bidirectional"),
            ("21", "Q0", "B1", "bidirectional"), ("18", "unconnected-(U3-B4-Pad18)", "B4", "bidirectional")]
    u3 = part("U3", value, "Package_SO:TSSOP-24_4.4x7.8mm_P0.65mm", *pins)
    mcu = part("U1", "STM32G0", "Package_QFP:LQFP-48", ("1", "D0"), ("2", "+1V8", "VDD", "power_in"))
    conn = part("J1", "Conn_01x02", "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical", ("1", "Q0"), ("2", "GND"))
    return design(u3, mcu, conn)


def test_fixed_direction_translator_with_open_input_side_is_info():
    hits = [f for f in rules(_translator("+1V8"), "pin.input_floating") if "inputs left open" in f.title]
    assert [(f.refs, f.severity) for f in hits] == [(("U3",), Severity.INFO)]
    assert "A4" in hits[0].title and "B4" not in hits[0].title
    hits = [f for f in rules(_translator("GND"), "pin.input_floating") if "inputs left open" in f.title]
    assert "B4" in hits[0].title and "A4" not in hits[0].title


def test_translator_quiet_when_driven_dir_disabled_or_bus_hold():
    assert not [f for f in rules(_translator("DIR_CTL"), "pin.input_floating") if "inputs left open" in f.title]
    assert not [f for f in rules(_translator("+1V8", oe_net="+3V3"), "pin.input_floating")
                if "inputs left open" in f.title]
    assert not [f for f in rules(_translator("+1V8", value="SN74LVCH8T245"), "pin.input_floating")
                if "inputs left open" in f.title]


def _c3(io8_parts, io2_parts):
    mod = part("U3", "ESP32-C3-WROOM-02-H4", "RF_Module:ESP32-C3-WROOM-02", ("1", "+3V3", "3V3", "power_in"),
               ("9", "GND", "GND", "power_in"), ("7", "IO8", "IO8", "bidirectional"), ("16", "IO2", "IO2", "bidirectional"))
    return design(mod, *io8_parts, *io2_parts)


def test_esp32c3_straps_without_pull_ups_are_info():
    header = part("J5", "Conn_01x02", "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical", ("1", "GND"), ("2", "IO8"))
    series = res("R16", "IO2", "MISO", "50")
    hits = [f for f in rules(_c3([header], [series]), "pin.input_floating") if "strapping" in f.title]
    assert [(f.refs, f.severity) for f in hits] == [(("U3",), Severity.INFO)]
    assert "IO8, IO2" in hits[0].title


def test_esp32c3_straps_quiet_with_pull_ups_or_a_driver():
    pulled = _c3([res("R5", "IO8", "+3V3", "10k")], [res("R9", "IO2", "+3V3", "10k")])
    assert not [f for f in rules(pulled, "pin.input_floating") if "strapping" in f.title]
    led_driver = part("U4", "SSD1306", "Package_SO:SOIC-8", ("1", "IO8", "SDA", "bidirectional"), ("2", "+3V3", "VDD", "power_in"))
    driven = _c3([led_driver], [res("R9", "IO2", "+3V3", "10k")])
    assert not [f for f in rules(driven, "pin.input_floating") if "strapping" in f.title]
