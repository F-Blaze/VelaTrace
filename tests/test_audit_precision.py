"""Precision fixes from the benchmark adjudication: small synthetic snapshots modelled on real
board cases (no third-party netlists). Each fix has a still-fires and a now-silent case."""
from decimal import Decimal

import pytest

from velatrace.audit_rules import parse_resistance
from velatrace.findings import Severity

from test_audit_rules import cap, design, exp4_spare, ic, led, part, res, rules


# --- parse_resistance -------------------------------------------------------------------

@pytest.mark.parametrize("text,ohms", [("2,2k", 2200), ("4,7k", 4700), ("2,2 kΩ", 2200), ("10 kΩ", 10000),
                                       ("100Ω", 100), ("0.2mR", Decimal("0.0002")), ("1,5", Decimal("1.5")), ("10k, 1%", 10000),
                                       ("100,1%", None), ("4R7", Decimal("4.7")), ("2,2nF", None)])
def test_parse_resistance_european_and_unit_forms(text, ohms):
    assert parse_resistance(text) == (None if ohms is None else Decimal(ohms))


# --- led.no_resistor --------------------------------------------------------------------

def test_led_resistor_on_shared_rail_does_not_count_as_series():
    # Seeded case: series R removed, LED now straight across +3V3/GND; other loads' resistors
    # on +3V3 used to silence the rule.
    pullup = res("R1", "+3V3", "SDA")
    found = rules(design(ic(), cap(), pullup, led("D1", "+3V3", "GND")), "led")
    assert [(f.severity, f.refs) for f in found] == [(Severity.ERROR, ("D1",))]
    series = design(ic(), cap(), pullup, led("D1", "Net-(D1-A)", "GND"), res("R2", "+3V3", "Net-(D1-A)", "1k"))
    assert rules(series, "led") == []


def test_led_zero_ohm_series_link_is_not_a_limiter():
    mcu = ic("U1", ("5", "STATE_LED", "GPIO25"))
    zero = design(mcu, cap(), led("D1", "STATE_LED", "Net-(D1-K)"), res("R9", "Net-(D1-K)", "GND", "0"))
    found = rules(zero, "led")
    assert [(f.severity, f.refs) for f in found] == [(Severity.WARNING, ("D1", "R9", "U1"))]
    real = design(mcu, cap(), led("D1", "STATE_LED", "Net-(D1-K)"), res("R9", "Net-(D1-K)", "GND", "330"))
    assert rules(real, "led") == []


def test_led_gpio_drive_with_cathode_on_ground_shared_with_resistors():
    mcu = ic("U1", ("5", "BLUE_LED", "P0.12"))
    found = rules(design(mcu, cap(), res("R1", "Net-(U1-X)", "GND"), led("D1", "BLUE_LED", "GND")), "led")
    assert [f.severity for f in found] == [Severity.WARNING]


def test_led_on_current_sink_driver_pin_is_fine():
    driver = ic("U2", ("5", "Net-(D1-K)", "OUT0"), value="TLC5947")
    assert rules(design(driver, cap(), led("D1", "+5V", "Net-(D1-K)")), "led") == []


# --- decoupling.missing -----------------------------------------------------------------

def typed_ic(ref, *pins, value="CHIP"):
    """pins: (number, net, name, type); GND pin added."""
    return part(ref, value, "Package_SO:SOIC-8", ("99", "GND", "GND", "power_in"), *pins, *exp4_spare())


def decoupling(*parts):
    return [(f.refs, f.nets) for f in rules(design(*parts), "decoupling.missing")]


def test_switch_node_and_enable_pins_typed_power_are_not_rails():
    buck = typed_ic("U1", ("1", "+5V", "VIN", "power_in"), ("2", "Net-(L1-Pad1)", "SW", "power_out"),
                    ("3", "BUCK-EN", "EN", "power_in"), ("4", "Net-(U1-DCC)", "DCC", "power_out"),
                    ("5", "Net-(U1-LX)", "LX", "power_out"))
    assert decoupling(buck, cap("C1", "+5V")) == []
    assert decoupling(buck) == [(("U1",), ("+5V",))]


def test_power_out_counts_only_on_a_named_rail_that_feeds_something():
    ldo = typed_ic("U1", ("1", "VIN", "VIN", "power_in"), ("2", "+3V3", "VOUT", "power_out"))
    load = part("J1", "Conn", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "+3V3"), ("2", "GND"))
    assert decoupling(ldo, cap("C1", "VIN"), load) == [(("U1",), ("+3V3",))]
    pump = typed_ic("U1", ("1", "VIN", "VIN", "power_in"), ("2", "Net-(U1-VS+)", "VS+", "power_out"),
                    ("3", "unconnected-(U1-Vref-Pad5)", "Vref", "power_out+no_connect"))
    assert decoupling(pump, cap("C1", "VIN"), cap("C2", "Net-(U1-VS+)", "+5V")) == []


def test_cap_through_fuse_ferrite_or_shunt_decouples():
    reg = typed_ic("U1", ("1", "/IN_P", "VI", "power_in"))
    bulk = cap("C1", "Net-(C1-Pad1)", value="2200uF")
    fuse = part("F1", "1A", "Fuse:Fuse_1206", ("1", "Net-(C1-Pad1)"), ("2", "/IN_P"))
    assert decoupling(reg, bulk, fuse) == []
    bead = part("FB1", "600R@100MHz", "Inductor_SMD:L_0603", ("1", "Net-(C1-Pad1)"), ("2", "/IN_P"))
    assert decoupling(reg, bulk, bead) == []
    shunt = res("R1", "Net-(C1-Pad1)", "/IN_P", "0.2mR")
    assert decoupling(reg, bulk, shunt) == []
    real_r = res("R1", "Net-(C1-Pad1)", "/IN_P", "10")
    assert decoupling(reg, bulk, real_r) == [(("U1",), ("/IN_P",))]


def test_cap_to_the_ics_own_power_or_ground_pin_net_decouples():
    stacked = typed_ic("U1", ("1", "/VDD1_0", "VDD1", "power_in"), ("2", "/VDD2_0", "VDD2", "power_in"))
    assert decoupling(stacked, cap("C1", "/VDD1_0", "/VDD2_0"), cap("C2", "/VDD2_0")) == []
    dw01 = part("U5", "DW01A", "Package_TO_SOT_SMD:SOT-23-6", ("6", "B-", "GND", "power_in"),
                ("5", "Net-(U5-VCC)", "VCC", "power_in"), *exp4_spare())
    assert decoupling(dw01, cap("C7", "Net-(U5-VCC)", "B-"), cap("C9", "+BATT")) == []
    assert decoupling(dw01, cap("C9", "+BATT")) == [(("U5",), ("Net-(U5-VCC)",))]


def test_battery_nets_and_strapped_or_bias_pins_are_not_rails():
    mod = typed_ic("U1", ("1", "bat+", "BAT+", "power_in"))
    cell = part("BT1", "LiPo", "Battery:BatteryHolder", ("1", "bat+"), ("2", "GND"))
    assert decoupling(mod, cell) == []
    efuse = typed_ic("U1", ("1", "Net-(U1-VDD_EFUSE)", "VDD_EFUSE", "power_in"))
    assert decoupling(efuse, res("R34", "Net-(U1-VDD_EFUSE)", "GND", "22R")) == []
    vint = typed_ic("U3", ("26", "VINT", "VINT", "power_in"))
    assert decoupling(vint, res("R28", "VINT", "LDO1SET", "2k2")) == []
    rc_filter = typed_ic("U1", ("1", "Net-(U1-AVDD)", "AVDD", "power_in"))
    assert decoupling(rc_filter, res("R1", "+3V3", "Net-(U1-AVDD)", "10")) == [(("U1",), ("Net-(U1-AVDD)",))]


def test_addressable_leds_are_checked_like_ics():
    def pixel(ref):
        return part(ref, "SK6812MINI-E", "LED_SMD:LED_SK6812MINI", ("1", "+5V", "VDD", "power_in"),
                    ("2", "Net-(D1-DOUT)", "DOUT", "output"), ("3", "GND", "VSS", "power_in"),
                    ("4", "DIN", "DIN", "input"))
    assert decoupling(pixel("D1"), pixel("D2")) == [(("D1", "D2"), ("+5V",))]
    assert decoupling(pixel("D1"), pixel("D2"), cap("C1", "+5V")) == []


# --- net.single_pin / net.label_scope ---------------------------------------------------

def test_single_pin_skips_no_connect_and_dangling_outputs():
    def one(kind):
        return rules(design(ic("U1", ("3", "/STATUS", "GPIO23", kind)), cap()), "net")
    assert [f.severity for f in one("bidirectional")] == [Severity.INFO]
    assert one("bidirectional+no_connect") == []
    assert one("output") == [] and one("power_out") == []


def test_label_split_across_scopes_is_reported_once():
    soc = ic("U1", ("3", "NMI", "NMI", "input"))
    pmic = ic("U3", ("7", "/Power/NMI", "IRQ", "output"), value="AXP209")
    pull = res("R1", "/Power/NMI", "+3V3")
    found = rules(design(soc, pmic, pull, cap()), "net")
    assert [(f.rule, f.severity, f.nets) for f in found] == [
        ("net.label_scope", Severity.WARNING, ("NMI", "/Power/NMI"))]
    # Repeated sheets whose same-named labels all dangle are plain single-pin nets.
    twins = design(ic("U1", ("3", "/A/OUT", "IN1")), ic("U2", ("3", "/B/OUT", "IN1")), cap())
    assert {f.rule for f in rules(twins, "net")} == {"net.single_pin"}


def test_many_dangling_labels_on_one_part_are_grouped():
    pins = [(str(n), f"MIPI_D{n}", f"D{n}") for n in range(3, 10)]
    found = rules(design(ic("U1", *pins), cap()), "net")
    assert [(f.rule, f.severity, len(f.nets)) for f in found] == [("net.single_pin", Severity.INFO, 7)]
    few = rules(design(ic("U1", *pins[:4]), cap()), "net")
    assert [f.severity for f in few] == [Severity.INFO] * 4


# --- pin.input_floating -----------------------------------------------------------------

def test_floating_inputs_skip_trim_pins_esd_arrays_and_displays():
    def chip(value, footprint, pin_name):
        return part("U1", value, footprint, ("1", "+5V", "V+", "power_in"), ("2", "GND", "V-", "power_in"),
                    ("8", "unconnected-(U1-X-Pad8)", pin_name, "input"))
    assert rules(design(chip("OP07", "Package_SO:SOIC-8", "VOS")), "pin") == []
    assert rules(design(chip("USBLC6-4", "Package_TO_SOT_SMD:SOT-23-6", "IO2")), "pin") == []
    assert rules(design(chip("D168K", "Display_7Segment:D1X8K", "DP")), "pin") == []
    assert [f.refs for f in rules(design(chip("OP07", "Package_SO:SOIC-8", "IN+")), "pin")] == [("U1",)]



def test_floating_inputs_the_datasheet_allows_stay_quiet():
    def chip(value, pin_name):
        return part("U1", value, "Package_DFN_QFN:QFN-40", ("1", "+5V", "VCC", "power_in"),
                    ("2", "GND", "GND", "power_in"), ("8", "unconnected-(U1-X-Pad8)", pin_name, "input"))
    assert rules(design(chip("TPS70933DBVR", "EN")), "pin") == []  # internal 300 nA pull-up
    assert rules(design(chip("DRV8316CT", "SLEW")), "pin") == []  # four-level pin, Hi-Z is a level
    assert rules(design(chip("BQ76952PFB", "TS3")), "pin") == []
    assert [f.refs for f in rules(design(chip("DRV8316CT", "nSLEEP")), "pin")] == [("U1",)]
    assert [f.refs for f in rules(design(chip("TPS7A0233", "EN")), "pin")] == [("U1",)]


def test_plugin_boards_are_modules_and_their_labels_are_documentation():
    kit = part("U1", "ESP32-DevKitC-32E", "Custom:ESP32_DevKitC", ("1", "USB_5V", "5V", "power_in"),
               ("2", "GND", "GND", "power_in"), ("3", "/TXD", "TX0", "bidirectional"),
               ("4", "unconnected-(U1-EN-Pad4)", "EN", "input"))
    assert rules(design(kit, cap()), "decoupling") == [] and rules(design(kit, cap()), "pin") == []
    assert [f for f in rules(design(kit, cap()), "net.single_pin") if "U1" in f.refs] == []
    pill = part("U2", "BluePill_STM32F103C8", "Custom:BluePill", ("1", "+3V3", "3V3", "power_out"),
                ("2", "GND", "GND", "power_in"))
    assert [f for f in rules(design(pill, cap()), "net.single_pin") if "U2" in f.refs] == []


def test_switch_node_and_gate_drive_pins_are_not_supplies():
    chip = part("U1", "TMC5160", "Package_QFP:TQFP-48", ("1", "+24V", "VS", "power_in"), ("2", "GND", "GND", "power_in"),
                ("3", "/HA1", "HA1", "power_in"), ("4", "/SMPSLX", "VLXSMPS", "power_in"),
                ("5", "/X", "X", "input"), ("6", "/Y", "Y", "input"))
    gate = part("R1", "10", "Resistor_SMD:R_0402", ("1", "/HA1"), ("2", "/G1"))
    coil = part("L1", "2.2uH", "Inductor_SMD:L_0805", ("1", "/SMPSLX"), ("2", "/VFB"))
    found = rules(design(chip, gate, coil, cap(a="+24V")), "decoupling.missing")
    assert [f.nets for f in found] == []


def test_reset_pins_with_internal_pull_ups_may_float():
    def chip(value, pin_name):
        return part("U1", value, "Package_QFP:LQFP-48", ("1", "+3V3", "VDD", "power_in"),
                    ("2", "GND", "VSS", "power_in"), ("7", "unconnected-(U1-X-Pad7)", pin_name, "input"))
    assert rules(design(chip("STM32G030F6P6", "NRST")), "pin") == []
    assert rules(design(chip("RP2040", "RUN")), "pin") == []


def test_i2c_pullup_in_a_resistor_array_i2s_lines_and_tvs_parts():
    mcu = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+3V3", "VDD", "power_in"), ("2", "GND", "GND", "power_in"),
               ("3", "/SDA", "PB7", "bidirectional"), ("4", "/SCL", "PB6", "bidirectional"),
               ("5", "/I2S_SDA", "PA1", "bidirectional"))
    sensor = part("U2", "BME280", "Package_LGA:LGA-8", ("1", "+3V3", "VDD", "power_in"), ("2", "GND", "GND", "power_in"),
                  ("3", "/SDA", "SDI", "bidirectional"), ("4", "/SCL", "SCK", "input"))
    array = part("R4", "2.2k", "Resistor_SMD:R_Cat16-4", ("1", "/SCL"), ("8", "+3V3"), ("2", "/SDA"), ("7", "+3V3"),
                 ("3", "/X"), ("6", "+3V3"), ("4", "/Y"), ("5", "+3V3"))
    assert rules(design(mcu, sensor, array, cap()), "i2c.pullup.missing") == []
    assert {f.nets[0] for f in rules(design(mcu, sensor, cap()), "i2c.pullup.missing")} == {"/SDA", "/SCL"}
    tvs = part("U9", "PESD3V3L2BT", "Package_TO_SOT_SMD:SOT-23", ("1", "/SDA"), ("2", "/SCL"), ("3", "GND"))
    plug = part("J1", "Conn_01x04", "Connector_JST:JST_SH_SM04B", ("1", "/SDA"), ("2", "/SCL"), ("3", "GND"), ("4", "+3V3"))
    assert rules(design(tvs, plug, cap()), "i2c.pullup.missing") == []



def test_unfitted_or_off_board_parts_and_optional_pins_do_not_float():
    def chip(value, pin_name, **kw):
        c = part("U1", value, "Package_SO:SOIC-8", ("1", "+5V", "VCC", "power_in"), ("2", "GND", "GND", "power_in"),
                 ("3", "unconnected-(U1-X-Pad3)", pin_name, "input"), **kw)
        return c
    from dataclasses import replace
    dnp = replace(chip("74HC14", "A"), dnp=True)
    drawing = chip("74HC14", "A", fields={"exclude_from_board": "yes"})
    assert rules(design(dnp), "pin") == [] and rules(design(drawing), "pin") == []
    assert rules(design(chip("LM386N-1", "GAIN")), "pin") == [] and rules(design(chip("NE555P", "CV")), "pin") == []
    assert [f.refs for f in rules(design(chip("74HC14", "A")), "pin")] == [("U1",)]


def test_power_modules_unfitted_chips_and_unreadable_caps_are_not_judged():
    from dataclasses import replace
    from velatrace.audit_rules import part_kind
    buck = part("U2", "LM2596_module", "Custom:BUCK_4PIN", ("1", "+12V", "IN+"), ("2", "GND", "IN-"),
                ("3", "+5V", "OUT+"), ("4", "GND", "OUT-"))
    opamp = part("U3", "LM321", "Package_TO_SOT_SMD:SOT-23-5", ("1", "/O", "OUT"), ("3", "/A", "IN+"), ("4", "/B", "IN-"),
                 ("5", "+5V", "V+"), ("2", "GND", "V-"))
    assert part_kind(buck) == "module" and part_kind(opamp) == "ic"
    hlk = part("U4", "HLK-PM03", "Custom:HLK", ("1", "/L", "AC/L", "power_in"), ("2", "/N", "AC/N", "power_in"),
               ("3", "GND", "-Vo", "power_out"), ("4", "+3V3", "+Vo", "power_out"))
    assert [f for f in rules(design(hlk, cap(a="+3V3")), "decoupling.missing") if "/L" in f.nets] == []
    mcu = part("U1", "STM32F405RGT6", "Package_QFP:LQFP-64", ("1", "+3V3", "VDD", "power_in"),
               ("2", "GND", "VSS", "power_in"), ("13", "/VA", "VDDA", "power_in"), ("3", "/X", "PA0", "bidirectional"))
    placeholder = part("C9", "C_1UF_0603", "Capacitor_SMD:C_0603", ("1", "/VA"), ("2", "GND"))
    assert [f.title for f in rules(design(mcu, placeholder, cap()), "decoupling.missing") if "VDDA" in f.title] == []
    chip = part("U5", "74HC14", "Package_SO:SOIC-14", ("14", "+5V", "VCC", "power_in"), ("7", "GND", "GND", "power_in"),
                ("1", "/A", "A", "input"), ("2", "/Y", "Y", "output"))
    feed = part("J1", "Conn_01x02", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "+5V"), ("2", "GND"))
    assert rules(design(replace(chip, dnp=True), feed), "decoupling.missing") == []
    assert [f.refs for f in rules(design(chip, feed), "decoupling.missing")] == [("U5",)]


def test_shield_templates_header_supplies_relay_nc_and_drawings_are_not_dangling():
    shield = part("J1", "Arduino_Power", "Connector_PinSocket_2.54mm:PinSocket_1x08", ("1", "/IOREF"), ("2", "/RESET"),
                  ("3", "+3V3"), ("4", "+5V"), ("5", "GND"), ("6", "/VIN"))
    load = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+5V", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    relay = part("K1", "G5LE-1", "Relay_THT:Relay_SPDT_Omron-G5LE-1", ("1", "/COIL"), ("2", "GND"), ("3", "/COM"),
                 ("4", "/K1_NC", "NC"), ("5", "/LAMP", "NO"))
    drawing = part("U9", "PAM8403", "Package_SO:SOIC-16", ("1", "/INL", "INL", "input"), fields={"exclude_from_board": "yes"})
    found = rules(design(shield, load, relay, drawing, cap(a="+5V")), "net.single_pin")
    assert {f.nets[0] for f in found} == {"/COIL", "/COM", "/LAMP"}  # only the genuinely dangling relay nets
    board_link = part("J6", "Conn_02x10_Odd_Even", "Connector_PinHeader_2.54mm:PinHeader_2x10_P2.54mm_Vertical",
                      ("19", "+15V_IN"), ("20", "GND"))  # a plain header: its unused supply input is still reported
    assert [f.nets for f in rules(design(board_link, load, cap(a="+5V")), "net.single_pin")] == [("+15V_IN",)]


def test_breakouts_mistyped_bus_pins_and_caps_on_led_pads():
    from velatrace.audit_rules import part_kind
    oled = part("U2", "SSD1306", "spo2:SSD1306", ("1", "+5V", "VCC", "power_in"), ("2", "GND", "GND", "power_in"),
                ("3", "/SDA", "SDA"), ("4", "/SCL", "SCL"))
    sonar = part("U3", "HC-SR04", "", ("1", "+5V", "VCC"), ("2", "/T", "TRIG"), ("3", "/E", "ECHO"), ("4", "GND", "GND"))
    ldo = part("U4", "AMS1117-3.3", "MyLib:SOT223", ("1", "GND", "GND"), ("2", "+3V3", "VOUT"), ("3", "+5V", "VIN"))
    chip = part("U5", "SSD1306", "Package_DFN_QFN:QFN-24", ("1", "+3V3", "VDD"), ("2", "GND", "VSS"),
                ("3", "/SDA", "SDA"), ("4", "/SCL", "SCL"))
    assert [part_kind(c) for c in (oled, sonar, ldo, chip)] == ["module", "module", "ic", "ic"]
    assert part_kind(part("C12", "470n", "LED_SMD:LED_0603_1608Metric", ("1", "+3V3"), ("2", "GND"))) == "capacitor"
    adc = part("IC1", "AD7747", "Package_SO:TSSOP-16", ("1", "+3V3", "VDD", "power_in"), ("2", "GND", "GND", "power_in"),
               ("16", "/SDA", "SDA", "power_in"), ("15", "/SCL", "SCL", "input"))
    pull = part("R9", "4.7k", "Resistor_SMD:R_0402", ("1", "/SDA"), ("2", "+3V3"))
    assert [f.nets for f in rules(design(adc, pull, cap()), "decoupling.missing")] == []


def test_more_inputs_the_datasheet_allows_open():
    def chip(value, pin_name):
        return part("U1", value, "Package_SO:SOIC-16", ("1", "+5V", "VCC", "power_in"), ("2", "GND", "GND", "power_in"),
                    ("5", "unconnected-(U1-X-Pad5)", pin_name, "input"))
    for value, name in (("ULN2003A", "I5"), ("CP2102N-A02", "~{RSTb}"), ("ESP32-WROOM-32E", "SENSOR_VP"),
                        ("RTL8201F", "TXD2"), ("BTS7960", "L_IS"), ("DRV8833PWPR", "BIN1"), ("BQ24074RGTR", "TMR"),
                        ("ATmega328P-AU", "ADC6")):
        assert rules(design(chip(value, name)), "pin") == [], value
    assert [f.refs for f in rules(design(chip("ULN2003A", "COM")), "pin")] == [("U1",)]


def test_morpho_and_launchpad_headers_are_templates():
    morpho = part("J1", "CN10", "Footprints:morphoPinSocket_2x19", ("1", "+5V"), ("2", "VDDA"), ("3", "GND"))
    tiva = part("TIVA13", "Conn_02x10_Top_Bottom", "Connector_PinSocket_2.54mm:PinSocket_2x10", ("11", "+VBUS"), ("2", "GND"))
    load = part("U1", "MCU", "Package_QFP:LQFP-32", ("1", "+3V3", "VDD", "power_in"), ("2", "GND", "GND", "power_in"))
    assert rules(design(morpho, tiva, load, cap()), "net.single_pin") == []
    plain = part("J1", "Conn_01x04", "Connector_PinHeader_2.54mm:PinHeader_1x04", ("1", "+12V_IN"), ("2", "GND"))
    assert [f.nets for f in rules(design(plain, load, cap()), "net.single_pin")] == [("+12V_IN",)]


def test_port_pin_echo_and_mounting_hole_nets():
    mcu = part("U1", "RP2040", "Package_DFN_QFN:QFN-56", ("1", "+3V3", "IOVDD", "power_in"), ("2", "GND", "GND", "power_in"),
               ("40", "GPIO27_ADC1", "GPIO27_ADC1", "bidirectional"), ("41", "/WIRED", "GPIO28_ADC2", "bidirectional"))
    hole = part("R9", "0R", "Resistor_SMD:R_0402", ("1", "/MountingHole_4"), ("2", "GND"))
    found = rules(design(mcu, hole, cap()), "net.single_pin")
    assert [f.nets for f in found] == [("/WIRED",)]  # a label that is not the pin's own name is still reported


def test_nc_pins_ttl_parts_solder_jumpers_and_footprint_part_numbers():
    def chip(value, pin_name, footprint="Package_SO:SOIC-16"):
        return part("U1", value, footprint, ("1", "+5V", "VCC", "power_in"), ("2", "GND", "GND", "power_in"),
                    ("5", "unconnected-(U1-X-Pad5)", pin_name, "input"))
    for value, name in (("HMC5883L", "NC"), ("MCP2515", "~{TX0RTS}"),
                        ("SHT30-DIS", "~{RESET}"), ("SPX3819M5-L-3-3", "BYP")):
        assert rules(design(chip(value, name)), "pin") == [], value
    assert rules(design(chip("~", "CV", "555_Badge:ICM7555-PDIP")), "pin") == []
    assert [f.refs for f in rules(design(chip("74LS573", "LE")), "pin")] == [("U1",)]  # TTL controls still checked
    led = part("D2", "WS2812B", "LED_SMD:LED_WS2812B_PLCC4", ("1", "+5V", "VDD", "power_in"), ("3", "GND", "VSS", "power_in"),
               ("4", "/DIN2", "DIN", "input"), ("2", "/DOUT2", "DOUT", "output"))
    from dataclasses import replace
    bridge = replace(part("JP4", "SolderJumper_2_Open", "Jumper:SolderJumper-2_P1.3mm_Open_Pad1.0x1.5mm",
                          ("1", "/DIN2"), ("2", "/D1OUT")), dnp=True)
    assert rules(design(led, bridge, cap(a="+5V")), "pin") == []

# --- connector.power_unprotected --------------------------------------------------------

def header(ref, *nets, value="Conn", footprint="Connector_PinHeader_2.54mm:PinHeader_1x04"):
    return part(ref, value, footprint, *[(str(n), net) for n, net in enumerate(nets, 1)])


def connector(*parts):
    return [(f.refs, f.nets) for f in rules(design(*parts), "connector")]


def test_rail_made_on_board_behind_ferrite_or_buck_inductor_is_an_output():
    ldo = typed_ic("U1", ("1", "+5V", "VIN", "power_in"), ("2", "+3V3", "VOUT", "power_out"))
    bead = part("FB1", "600R@100MHz", "Inductor_SMD:L_0603", ("1", "+3V3"), ("2", "+3.3VA"))
    adc = typed_ic("U2", ("1", "+3.3VA", "VDDA", "power_in"))
    assert connector(ldo, bead, adc, header("J2", "+3.3VA", "GND")) == []
    buck = typed_ic("U3", ("1", "+5V", "VIN", "power_in"), ("2", "Net-(L1-Pad1)", "SW", "power_out"))
    coil = part("L1", "3.3uH", "Inductor_SMD:L_1210", ("1", "Net-(L1-Pad1)"), ("2", "+3V3"))
    mcu = typed_ic("U4", ("1", "+3V3", "VDD", "power_in"))
    assert connector(buck, coil, mcu, header("J4", "+3V3", "GND")) == []
    switch = typed_ic("U5", ("1", "+5V", "IN", "power_in"), ("2", "+5V_OTG", "OUT", "output"))
    assert connector(switch, typed_ic("U6", ("1", "+5V_OTG", "VBUS", "power_in")),
                     header("J5", "+5V_OTG", "GND")) == []


def test_boost_input_through_its_inductor_is_still_an_input():
    boost = typed_ic("U6", ("1", "+12V", "VIN", "power_in"), ("2", "Net-(L1-Pad2)", "SW", "power_out"))
    coil = part("L1", "100uH", "Inductor_SMD:L_1210", ("1", "+12V"), ("2", "Net-(L1-Pad2)"))
    assert connector(boost, coil, header("J1", "+12V", "GND")) == [(("J1",), ("+12V",))]


def test_power_entry_on_several_connectors_is_one_finding_led_by_the_biggest():
    load = typed_ic("U1", ("1", "VBUS", "VDD", "power_in"))
    usb = header("J1", "VBUS", "GND", "D+", "D-", "CC1", "CC2", footprint="Connector_USB:USB_C_Receptacle")
    socket = header("J3", "VBUS", "GND", value="Ext_Cap")
    assert connector(load, usb, socket) == [(("J1", "J3"), ("VBUS",))]


def test_not_power_entries_are_skipped():
    load = typed_ic("U1", ("1", "Net-(J2-VDD)", "VDD", "power_in"))
    card = part("J2", "Micro_SD_Card", "Connector_Card:microSD_HC_Hirose_DM3AT", ("4", "Net-(J2-VDD)", "VDD", "power_in"),
                ("6", "GND", "VSS", "power_in"))
    assert connector(load, card) == []
    nc = part("J3", "USB_C", "Connector_USB:USB_C", ("A4", "VBUS"), ("B4", "unconnected-(J3-VBUS-PadB4)", "VBUS", "power_in"),
              ("A1", "GND"))
    fused = part("F1", "500mA", "Fuse:Fuse_1206", ("1", "VBUS"), ("2", "+5V"))
    assert connector(nc, fused, typed_ic("U1", ("1", "+5V", "VDD", "power_in"))) == []
    divider = design(res("R4", "+3V3", "/1.2V", "1.2k"), res("R5", "/1.2V", "/0.65V", "820"),
                     header("J2", "/1.2V", "/0.65V", "GND"))
    assert rules(divider, "connector") == []


def test_isolated_converter_minus_counts_as_return():
    conv = typed_ic("U7", ("2", "/mornsun_Vin", "Vin", "input"), ("1", "/mornsun_minus", "GND", "input"))
    block = header("J5", "/mornsun_minus", "/mornsun_Vin", footprint="Connector_Phoenix_MSTB:MSTBA_2")
    ldo = typed_ic("U6", ("3", "/mornsun_Vin", "VI", "power_in"))
    assert connector(conv, ldo, block) == [(("J5",), ("/mornsun_Vin",))]


def test_battery_socket_on_a_charger_battery_pin_is_managed_by_the_charger():
    pmic = typed_ic("U1", ("1", "+BATT", "VBAT", "power_out"), ("2", "VBUS", "VBUS", "power_in"))
    socket = header("J4", "+BATT", "GND", value="JST_PH_2")
    assert connector(pmic, socket) == []
    # The same net reaching a regulator input instead of a battery pin is still a power entry.
    reg = typed_ic("U2", ("1", "+BATT", "VIN", "power_in"), ("2", "+3V3", "VOUT", "power_out"))
    assert connector(reg, socket) == [(("J4",), ("+BATT",))]


# --- I2C pull-ups -----------------------------------------------------------------------

def i2c_found(*parts):
    return [(f.rule, f.severity) for f in rules(design(cap(), *parts), "i2c")]


def test_missing_pullup_on_plug_in_board_is_info_but_on_board_controller_still_warns():
    eeprom = ic("U1", ("3", "/SDA", "SDA"), value="24C02")
    host = header("J1", "/SDA", "GND", "+3V3")
    assert i2c_found(eeprom, host) == []  # no master on this board: the host supplies the pull-ups
    mcu = ic("U2", ("5", "/SDA", "GPIO21"), value="ESP32-S3")
    # Beta rule: run_rules shows it as a note until a benchmark round proves it.
    assert i2c_found(eeprom, mcu, host) == [("i2c.pullup.missing", Severity.INFO)]
    # Two-device on-board bus relying on MCU internal pull-ups: still a warning (user decision).
    gauge = ic("U6", ("3", "BAT_I2C_SDA", "SDA"), value="MAX17048")
    nrf = ic("U1", ("5", "BAT_I2C_SDA", "P0.04"), value="nRF52840")
    found = rules(design(cap(), gauge, nrf), "i2c")
    assert [(f.severity, "internal pull-ups" in f.fix) for f in found] == [(Severity.INFO, True)]


def compute_module(net="/IO/SDA"):
    return part("Module301", "ComputeModule5", "CM5:CM5", ("58", net, "GPIO2"), ("1", "GND", "GND"))


def test_board_pullup_in_parallel_with_known_module_pullup():
    sensor = ic("U1", ("6", "/IO/SDA", "SDA"), value="LIS3DH")
    found = rules(design(cap(), sensor, compute_module(), res("R501", "/IO/SDA", "+3V3", "2k2")), "i2c")
    assert [(f.rule, f.severity, f.refs) for f in found] == [
        ("i2c.pullup.combined", Severity.WARNING, ("R501", "Module301"))]
    assert "990 Ω" in found[0].title
    assert i2c_found(sensor, compute_module(), res("R501", "/IO/SDA", "+3V3", "10k")) == []
    # The module's pull-ups alone are enough: no "missing" finding.
    assert i2c_found(sensor, compute_module()) == []


def test_pi_header_pullups_with_moderate_hat_pullup_are_fine():
    hat = part("J2", "Raspberry_Pi", "RaspberryPi:HAT_connector", ("3", "SDA", "SDA/GPIO2"), ("6", "GND"))
    rtc = ic("U1", ("5", "SDA", "SDA"), value="MCP7940N")
    assert i2c_found(hat, rtc, res("R1", "SDA", "+3V3", "5k1")) == []
    assert i2c_found(hat, rtc, res("R1", "SDA", "+3V3", "1k5")) == [("i2c.pullup.combined", Severity.WARNING)]


def test_controller_alone_on_a_breakout_header_has_its_pullups_off_board():
    mcu = ic("U1", ("5", "SDA", "GPIO21"), value="STM32")
    breakout = part("J1", "HEADER", "Connector_PinSocket_2.54mm:PinSocket_1x12", ("1", "SDA"), ("2", "PA1"),
                    ("3", "PA2"), ("4", "PA3"), ("5", "PA4"), ("6", "GND"))
    assert i2c_found(mcu, breakout) == []
    i2c_port = part("J2", "I2C", "Connector_PinHeader_2.54mm:PinHeader_1x02", ("1", "SDA"), ("2", "GND"))
    assert i2c_found(mcu, i2c_port) == [("i2c.pullup.missing", Severity.INFO)]


def test_pullup_behind_series_resistor_or_analog_switch_counts():
    mcu = ic("U1", ("5", "SCL", "GPIO22"), value="AVR")
    slave = ic("U2", ("3", "SCL", "SCL"), value="SENSOR")
    assert [f for f, _ in i2c_found(mcu, slave)] == ["i2c.pullup.missing"]
    # 1k series resistor to a node that has the pull-up (level-shifter MOSFET side)
    shifted = [res("R1", "SCL", "Net-(Q1-D)", "1k"), res("R2", "Net-(Q1-D)", "+3V3", "10k")]
    assert i2c_found(mcu, slave, *shifted) == []
    # a 100k series resistor is not a link
    assert i2c_found(mcu, slave, res("R1", "SCL", "Net-(Q1-D)", "100k"), shifted[1]) != []
    # small switch/translator IC joining two SCL nets, pull-up on the far side
    switch = part("U3", "SN74LVC1G3157", "Package_TO_SOT_SMD:SOT-363", ("1", "SCL_EXT", "B2"), ("2", "GND", "GND"),
                  ("3", "SCL", "B1"), ("5", "+3V3", "VCC"))
    far = [res("R3", "SCL_EXT", "+3V3", "4.7k")]
    assert i2c_found(mcu, slave, switch, *far) == []
    assert i2c_found(mcu, slave, switch) != []  # no pull-up anywhere: still reported


def test_txs_translator_has_internal_pullups_and_odd_named_rail_counts():
    mcu = ic("U1", ("5", "SDA_1V8", "GPIO22"), value="AVR")
    txs = part("U6", "TXS0102DQMR", "TXS0102DQ:IC_TXS0102DQMR", ("3", "SDA_1V8", "A2"), ("6", "SDA", "B2"))
    assert i2c_found(mcu, txs) == []
    # pull-up to a rail that is not named like a supply but feeds an IC's VDD pin
    slave = ic("U2", ("3", "SDA", "SDA"), value="SENSOR")
    sensor_rail = part("U4", "AFE", "Package_QFN:QFN-24", ("1", "FING_V", "VDD"), ("2", "GND", "GND"))
    assert i2c_found(mcu, slave, res("R1", "SDA", "FING_V"), sensor_rail) == []
    assert [f for f, _ in i2c_found(mcu, slave, res("R1", "SDA", "FING_V"))] == ["i2c.pullup.missing"]


# --- round 2: module rails, board interfaces, unused sideband/debug pins -----------------

def test_dev_board_socket_is_a_module_not_an_ic_to_decouple():
    kit = lambda footprint: part("U1", "ESP32-DevKitC", footprint, ("1", "+3V3", "VDD"), ("2", "GND", "GND"), *exp4_spare())
    assert decoupling(kit("Package_QFP:LQFP-32")) == [(("U1",), ("+3V3",))]
    assert decoupling(kit("PCM_Espressif:ESP32-DevKitC")) == []
    assert decoupling(kit("Vendor:Radio_Module_Castellated")) == []


def test_fpc_and_wide_signal_interfaces_are_not_power_entries():
    load = typed_ic("U1", ("1", "+5V", "VDD", "power_in"))
    assert connector(load, header("J1", "+5V", "GND")) == [(("J1",), ("+5V",))]
    assert connector(load, header("J1", "+5V", "GND", footprint="Connector_FFC-FPC:Hirose_FH12-6S")) == []
    wide = header("J1", "+5V", "GND", *[f"/S{n}" for n in range(12)])
    assert connector(load, wide) == []
    assert connector(load, header("J1", "+5V", "GND", *[f"/S{n}" for n in range(8)])) == [(("J1",), ("+5V",))]


def test_usbc_sideband_and_debug_or_flag_pins_may_stay_open():
    usbc = lambda pin: part("J1", "USB_C", "Connector_USB:USB_C", ("A8", "/SBU1", pin), ("A1", "GND"), ("A12", "GND"))
    assert [f.rule for f in rules(design(usbc("CC1")), "net")] == ["net.single_pin"]
    assert rules(design(usbc("SBU1")), "net") == []

    def chip(pin_name):
        return part("U1", "SENSOR", "Package_SO:SOIC-8", ("1", "+5V", "V+", "power_in"), ("2", "GND", "V-", "power_in"),
                    ("8", "unconnected-(U1-X-Pad8)", pin_name, "input"))
    assert [f.refs for f in rules(design(chip("IN+")), "pin")] == [("U1",)]
    for name in ("SWCLK", "PA13-SWDIO", "DRDY", "INT1"):
        assert rules(design(chip(name)), "pin") == []


# --- part facts (part_facts.PART_FACTS) -------------------------------------------------

def test_part_facts_entries_cite_a_source_and_use_known_kinds():
    from velatrace.part_facts import KINDS, PART_FACTS
    for fact in PART_FACTS:
        assert fact.kind in KINDS and fact.pins and len(fact.source) > 20, fact.part.pattern


def _open_input_chip(value, pin_name, footprint="Package_SO:SOIC-16"):
    return part("U1", value, footprint, ("1", "+5V", "VCC", "power_in"), ("2", "GND", "GND", "power_in"),
                ("5", "unconnected-(U1-X-Pad5)", pin_name, "input"))


@pytest.mark.parametrize("value,name", [
    ("TPS5430DDAR", "ENA"), ("TPS5430DDAR", "EN"), ("ESP32-WROOM-32E", "I34"), ("TPS54331DR", "EN"), ("LM2596S-5.0", "ON/~{OFF}"), ("MP1584EN", "EN"),
    ("ATmega328P-AU", "PC6/~{RESET}"), ("ATtiny85-20SU", "PB5/~{RESET}"), ("FT232RL", "OSCI"), ("FT232RL", "~{RESET}"),
    ("CH340C", "XI"), ("DS3231M", "~{RST}"), ("A4988", "MS1"), ("DRV8825PWP", "~{ENBL}"), ("TB6612FNG", "PWMA"),
    ("AM26LS33ACDR", "A2"), ("W5500", "PMODE0"), ("SC0914(13)", "RUN"),
    ("AP22811", "FLG"), ("OPA462", "Status_Flag")])
def test_inputs_the_part_facts_allow_open_stay_quiet(value, name):  # internal pull, open-ok, output, not bonded
    assert rules(design(_open_input_chip(value, name)), "pin") == []


@pytest.mark.parametrize("value,name", [
    ("TB6612FNG", "STBY"),  # internal pull-down: open = standby, the driver never runs
    ("LM2576T-5.0", "ON/~{OFF}"),  # 'must not be left open'
    ("TPS54202H", "EN"),  # the H variant has an EN pull-down
    ("MAX98357A", "SD_MODE"),  # open = shutdown
    ("CH340G", "XI"),  # needs its crystal
    ("FT232RL", "TXD_IN")])  # a pin the facts do not list
def test_inputs_the_part_facts_do_not_cover_still_report(value, name):
    assert [f.refs for f in rules(design(_open_input_chip(value, name)), "pin")] == [("U1",)]


def test_single_pin_label_on_a_pin_the_part_facts_allow_open():
    def mcu(net, pin_name, value="RP2040"):
        return part("U1", value, "Package_DFN_QFN:QFN-56", ("1", "+3V3", "IOVDD", "power_in"),
                    ("2", "GND", "GND", "power_in"), ("26", net, pin_name, "input"))
    assert rules(design(mcu("/RUN", "RUN"), cap()), "net.single_pin") == []  # RUN has an internal pull-up
    # A label naming another signal on such a pin still reads as a connection that was meant to be made.
    found = rules(design(mcu("DTS", "~{CTS}", "CP2102N-A02-GQFN24"), cap()), "net.single_pin")
    assert [f.nets for f in found] == [("DTS",)]
    assert [f.nets for f in rules(design(mcu("/RESET", "RESET"), cap()), "net.single_pin")] == [("/RESET",)]


def test_input_driven_by_a_dnp_plug_in_module_is_not_floating():
    from dataclasses import replace
    switch = part("U2", "LT1965", "Package_SO:MSOP-8", ("1", "+5V", "VIN", "power_in"), ("2", "GND", "GND", "power_in"),
                  ("3", "/3V3_EN", "~{SHDN}", "input"))
    teensy = replace(part("U5", "Teensy4.0", "teensy:Teensy40", ("2", "/3V3_EN", "2"), ("1", "GND", "GND")), dnp=True)
    assert rules(design(switch, teensy, cap(a="+5V")), "pin") == []  # hand-fitted plug-in board drives it
    driver = replace(part("U5", "74HC125", "Package_SO:SOIC-14", ("2", "/3V3_EN", "1Y", "output")), dnp=True)
    assert [f.refs for f in rules(design(switch, driver, cap(a="+5V")), "pin")] == [("U2",)]  # unfitted chip: open


@pytest.mark.parametrize("value,name", [
    ("SK6812MINI-E", "DOUT"), ("74HC4060", "Q12"), ("IS32LT3954", "FAULTB"), ("W6100", "XSCO"), ("FT230XS", "CBUS0"),
    ("FT230XS", "~{RTS}")])
def test_output_named_pins_a_symbol_types_as_inputs_stay_quiet(value, name):  # an unused output may stay open
    assert rules(design(_open_input_chip(value, name)), "pin") == []


def test_crystal_input_still_reports_when_its_output_side_is_quiet():
    mcu = part("U1", "STM32WB55CGU6", "Package_DFN_QFN:QFN-48", ("1", "+3V3", "VDD", "power_in"),
               ("2", "GND", "GND", "power_in"), ("5", "unconnected-(U1-OSC_IN-Pad5)", "OSC_IN", "input"),
               ("6", "unconnected-(U1-OSC_OUT-Pad6)", "OSC_OUT", "input"))
    found = rules(design(mcu), "pin")
    assert [f.nets for f in found] == [("unconnected-(U1-OSC_IN-Pad5)",)]
    assert [f.refs for f in rules(design(_open_input_chip("74HC165", "DS")), "pin")] == [("U1",)]  # serial data in
