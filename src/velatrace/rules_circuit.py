"""Common hobby-circuit mistakes the netlist shows clearly.

  led.current_high              indicator LED (or RGB channel) whose series resistor passes more than 30 mA
  logic.level_mismatch          5 V push-pull output wired straight to a 3.3 V-only input
  mosfet.gate_pulldown_missing  low-side N-MOSFET driven by a GPIO with no gate pull-down
  i2c.address_conflict          two parts on one I2C bus answering at the same 7-bit address
  mcu.aref_on_supply            AVR AREF pin tied straight to its supply rail

Like the rest of audit_rules these stay quiet whenever the netlist cannot show the problem clearly.
"""
from __future__ import annotations

from decimal import Decimal
import re

from .audit_rules import _Design, _base_type, _pin_text, parse_resistance, two_terminal_nets
from .bom import rail_voltage
from .findings import Finding, Severity
from .models import Component, DesignSnapshot, Pin
from .rules_ratings import _LED_HIGH, _LED_LOW, _name, _volts, led_branches, led_cases


def _texts(comp: Component) -> str:
    return " ".join([comp.value, comp.footprint, *comp.fields.values()]).upper()


# --- led.current_high -------------------------------------------------------------------------

_LED_MAX_A = Decimal("0.03")
_POWER_LED = re.compile(r"(?<![A-Z0-9.])(?:1|2|3|5|10)\s?W(?![A-Z0-9])|COB|XP-|XM-|LUXEON|CREE|OSLON|HIGH.?POWER")
_LED_SIZE = re.compile(r"(?<![0-9])\d{4}(?![0-9])")


def _power_led(led: Component) -> bool:
    footprint = led.footprint.split(":", 1)[-1].upper()
    return bool(_POWER_LED.search(_texts(led)) or "POWER" in footprint
                or any(int(size) > 3535 for size in _LED_SIZE.findall(footprint)))


def _led_volts(led: Component) -> Decimal:
    """Forward drop assumed: 1.8 V red-ish, 2.8 V blue-ish; an unnamed colour takes 3.2 V so the arithmetic
    can only understate the current."""
    text = " ".join([led.value, *led.fields.values()])
    high, low = bool(_LED_HIGH.search(text)), bool(_LED_LOW.search(text))
    return Decimal("3.2") if high == low else Decimal("2.8") if high else Decimal("1.8")


def check_led_current_high(snapshot: DesignSnapshot) -> list[Finding]:
    design = _Design(snapshot)
    findings = []
    for led in design.of_kind("led"):
        if led.dnp or _power_led(led):
            continue
        hits = []  # (amps, resistor, rail, volts, ohms, vf, switch): the first case that fires per channel
        for anode, cathode, vf in led_branches(led, _led_volts(led)):
            for resistor, rail, ground, switch in led_cases(design, led, anode, cathode):
                volts = rail_voltage(rail)
                ohms = parse_resistance(resistor.value)
                if (volts is None or ground not in design.grounds or rail in design.grounds or resistor.dnp
                        or not ohms or volts <= vf):
                    continue
                amps = (volts - vf) / ohms
                if amps > _LED_MAX_A:
                    hits.append((amps, resistor, rail, volts, ohms, vf, switch))
                    break
        if not hits:
            continue
        hits.sort(key=lambda hit: -hit[0])
        amps = hits[0][0]
        evidence = []
        for amps_, resistor, rail, volts, ohms, vf, switch in hits:
            via = f", returning through {switch.reference} to ground" if switch else ""
            evidence.append(
                f"{resistor.reference} ({resistor.value}) limits {led.reference} from {rail}{via}: "
                f"({volts:g} V - {vf:g} V) / {ohms:g} Ω = {amps_ * 1000:.0f} mA (LED drop assumed {vf:g} V)")
        findings.append(Finding(
            "led.current_high", Severity.WARNING,
            f"{led.reference} runs at about {amps * 1000:.0f} mA, above the 30 mA of an indicator LED",
            tuple(dict.fromkeys([led.reference, *(ref for hit in hits for ref in
                                                  (hit[1].reference, *([hit[6].reference] if hit[6] else [])))])),
            tuple(dict.fromkeys(hit[2] for hit in hits)),
            "; ".join(evidence) + "; a small indicator LED is rated about 20 mA.",
            "Raise the resistor so the current stays near 2-10 mA for an indicator, or name the LED as a "
            "power LED if it is meant to carry this current."))
    return findings


# --- logic.level_mismatch ---------------------------------------------------------------------

_SHIFTER = re.compile(r"TXS|TXB|TXU|LSF|NLSX|PCA9306|PCA9509|(?<![A-Z0-9])(?:SN)?74[A-Z]*\d|LVC|AHCT|BSS138|GTL|MAX300|ADG3")
_NOT_5V_TOLERANT = re.compile(
    r"ESP32|ESP8266|ESP-?(?:WROOM|WROVER|12)|RP2040|RP2350|NRF5[23]\d*|SAMD[25]\d|ATSAMD|"
    r"RASPBERRY.?PI.?CM[45]|COMPUTE.?MODULE.?[45]")
_VCC_PIN = re.compile(r"V(?:CC|DD)\d*|V\+")
_IO_SUPPLY = re.compile(r"V\w*IO\w*|VL|VLOGIC|VDDQ")


def _rails(design: _Design, comp: Component, names: re.Pattern | None) -> list[Decimal | None]:
    """Voltage of the net of every power_in pin (named like `names` when given); ground counts as 0."""
    return [Decimal(0) if pin.net in design.grounds else rail_voltage(pin.net)
            for pin in comp.pins if _base_type(pin) == "power_in" and (names is None or names.fullmatch(_name(pin)))]


# N-MOSFETs whose gate threshold reaches 3 V or more (2N7000 up to 3 V; IRF540/IRFZ44N-class 2-4 V, Rds(on) given
# at 10 V): a 3.3 V GPIO leaves them barely or not at all on. Logic-level parts (IRLZ44N, AO3400, 2N7002) are not here.
_HIGH_VTH = re.compile(r"2N7000|IRF(?:Z?44N?|540N?|520N?|530N?|3205|Z34N?|630|640|740)(?!\d)|IRFB\d{4}|FQP\d+N\d+", re.I)
_LOW_VOLT_MCU = re.compile(r"RP2040|RP2350|PICO|ESP32|ESP8266|ESP-?\d|STM32|NRF5|SAMD|ATSAM|CH32V|GD32", re.I)


def _gpio_volts(design: _Design, ic: Component) -> float | None:
    supplies = [rail_voltage(pin.net) for pin in ic.pins if _base_type(pin) == "power_in" and pin.net]
    supplies = [float(v) for v in supplies if v is not None]
    if supplies:
        return min(supplies) if all(v <= 3.6 for v in supplies) else None
    return 3.3 if _LOW_VOLT_MCU.search(ic.value) else None


def _weak_gate_drive(design: _Design) -> list[Finding]:
    """A high-threshold N-MOSFET whose gate a 3.3 V GPIO drives (directly or through a series resistor)."""
    from .audit_rules import _GPIO_PIN
    findings, groups = [], {}
    for fet in design.of_kind("transistor"):
        gate = next((p.net for p in fet.pins if re.fullmatch(r"G|GATE", _name(p))), None)
        if fet.dnp or not gate or not _HIGH_VTH.search(fet.value):
            continue
        nets = {gate}
        for comp, _ in design.nodes.get(gate, ()):
            ends = two_terminal_nets(comp)
            if design.kind[comp.reference] == "resistor" and ends and gate in ends:
                nets |= set(ends)
        for net in nets:
            driver = next(((c, p) for c, p in design.nodes.get(net, ()) if design.kind[c.reference] in {"ic", "module"}
                           and p.name and _GPIO_PIN.fullmatch(p.name) and (v := _gpio_volts(design, c)) is not None
                           and v <= 3.6), None)
            if driver:
                groups.setdefault((fet.value, driver[0].reference), []).append((fet, driver[1], gate))
                break
    for (value, ic_ref), rows in groups.items():   # one finding per part number and driver
        refs = tuple(fet.reference for fet, _, _ in rows)
        pins = ", ".join(pin.name for _, pin, _ in rows)
        findings.append(Finding(
            "logic.level_mismatch", Severity.INFO,
            f"{', '.join(refs)} ({value}) gate{'s are' if len(refs) > 1 else ' is'} driven from 3.3 V GPIO",
            (*refs, ic_ref), tuple(gate for _, _, gate in rows),
            f"{ic_ref} {pins} drive{'s' if len(refs) == 1 else ''} the gate of {', '.join(refs)} ({value}), whose gate "
            "threshold can be 3 V or more and whose on-resistance is specified at 4.5-10 V: at 3.3 V it is only partly "
            "on, so it may run hot or not switch its load fully.",
            "Use a logic-level MOSFET (2N7002, AO3400, IRLZ44N, specified at VGS = 2.5 V) or add a gate driver."))
    return findings


def _pixel_data_from_3v3(design: _Design) -> list[Finding]:
    """WS2812/SK6812-type LEDs on a 4.5 V+ supply whose first DIN comes straight (or through a series resistor) from a
    3.3 V GPIO: their input-high threshold is 0.7 x VDD (3.5 V at 5 V), above what the GPIO drives."""
    from .audit_rules import _ADDRESSABLE_LED, _GPIO_PIN
    findings = []
    for led in snapshot_leds(design):
        din = next((p.net for p in led.pins if re.fullmatch(r"DIN|DI|SDI|DATA_?IN", _name(p))), None)
        vdd = next((p.net for p in led.pins if re.fullmatch(r"VDD|VCC|V\+|VLED", _name(p))), None)
        volts = rail_voltage(vdd) if vdd else None
        if volts is None and vdd and (lead := re.match(r"\+?(\d+)V(\d?)(?![0-9])", vdd.rsplit("/", 1)[-1].upper())):
            volts = Decimal(f"{lead.group(1)}.{lead.group(2) or 0}")   # +5V_LED, 5V_STRIP
        if not din or volts is None or volts < Decimal("4.5") or not _ADDRESSABLE_LED.search(f"{led.value} {led.footprint}"):
            continue
        nets = {din}
        for comp, _ in design.nodes.get(din, ()):
            ends = two_terminal_nets(comp)
            if design.kind[comp.reference] == "resistor" and ends and din in ends and parse_resistance(comp.value) is not None                     and parse_resistance(comp.value) <= 1000:
                nets |= set(ends)
        driver = next(((c, p) for net in nets for c, p in design.nodes.get(net, ()) if c is not led
                       and design.kind[c.reference] in {"ic", "module", "other"} and p.name
                       and (_GPIO_PIN.fullmatch(p.name) or re.fullmatch(r"(?i)GP\d{1,2}", p.name))
                       and (v := _gpio_volts(design, c)) is not None and v <= 3.6), None)
        if driver:
            ic, pin = driver
            findings.append(Finding(
                "logic.level_mismatch", Severity.WARNING,
                f"{led.reference} ({led.value}) on {vdd} takes its data straight from 3.3 V {ic.reference} {pin.name}",
                (led.reference, ic.reference), (din, vdd),
                f"{led.reference} runs from {vdd} ({volts:g} V), so its DIN needs about {Decimal('0.7') * volts:g} V for "
                f"a logic high, but {ic.reference} {pin.name} only drives 3.3 V: the strip may flicker or not respond, "
                "worse with long wires and warm LEDs.",
                "Add a 5 V level shifter (74AHCT1G125, 74HCT245) on the data line, or power the first LED from about "
                "4 V through a diode so 3.3 V counts as high."))
        elif (pullup := _pixel_header_pulled_to_3v3(design, led, nets)):
            res, rail, conn = pullup
            findings.append(Finding(
                "logic.level_mismatch", Severity.INFO,
                f"{led.reference} ({led.value}) on {vdd} takes its data from {conn.reference}, pulled up to {rail}",
                (led.reference, res.reference, conn.reference), (din, vdd),
                f"{led.reference} runs from {vdd} ({volts:g} V), so its DIN needs about {Decimal('0.7') * volts:g} V "
                f"for a logic high, but the data line comes in on {conn.reference} and is pulled up only to {rail} "
                f"by {res.reference}: whatever drives it is a 3.3 V source, below that threshold.",
                "Add a 5 V level shifter (74AHCT1G125) between the connector and the first LED, or power the first "
                "LED from about 4 V through a diode."))
    return findings


def _pixel_header_pulled_to_3v3(design: _Design, led: Component, nets: set[str]):
    """The pixel's data net (and its series-resistor side) holds only a connector, a pull-up to a 3.3 V rail and
    passives: the off-board driver is 3.3 V logic. Returns (pull-up, rail, connector) or None."""
    parts = [comp for net in nets for comp, _ in design.nodes.get(net, ()) if comp is not led]
    if any(design.kind[comp.reference] not in {"connector", "resistor", "capacitor"} for comp in parts):
        return None
    conn = next((comp for comp in parts if design.kind[comp.reference] == "connector"), None)
    pull = [(comp, end) for comp in parts if design.kind[comp.reference] == "resistor"
            for end in two_terminal_nets(comp) or () if end not in nets and end in design.supplies]
    if conn is None or len(pull) != 1 or (rail_voltage(pull[0][1]) or Decimal(99)) > Decimal("3.6"):
        return None
    return pull[0][0], pull[0][1], conn


# Plain 74HC/74AC (CMOS thresholds, VIH = 0.7 x VCC) and CD4000 parts; the HCT/ACT/AHCT/LVC families are left out.
_CMOS_LOGIC = re.compile(r"(?:SN|MC|CD|NC|TC|M)?74(?:HC|AC|VHC)(?!T)\d{2,4}|(?:CD|HEF|MC1)40\d{2}[A-Z]?", re.I)


_CHIP_SUPPLY = re.compile(r"V(?:CC|DD)\d*|VDDIO|V\+")
# Inputs clamped to their own supply (LVC, LVT, VHC and STM32 FT pins accept 5 V at 3.3 V and are left out).
_CLAMPED_INPUTS = re.compile(r"(?:SN|MC|CD|NC|TC|M)?74(?:HCS?|AC)(?!T)\d{2,4}", re.I)


def _pullup_above_supply(design: _Design) -> list[Finding]:
    """A resistor from a 5 V rail onto a net whose only other parts are inputs of chips supplied from 3.3 V (plus
    connectors and capacitors): nothing divides or clamps the 5 V high, so it sits above the chip's VCC + 0.5 V."""
    findings = []
    for res in design.of_kind("resistor"):
        ends = two_terminal_nets(res)
        if res.dnp or not ends:
            continue
        for rail, signal in (ends, ends[::-1]):
            volts = rail_voltage(rail)
            if (volts is None or not Decimal("4.5") <= volts <= Decimal("5.5") or rail_voltage(signal) is not None
                    or signal in design.grounds or signal in design.supplies):
                continue
            members = [(comp, pin) for comp, pin in design.nodes.get(signal, ()) if comp is not res]
            if any(design.kind[comp.reference] not in {"ic", "connector", "capacitor"} for comp, _ in members):
                continue   # a divider, clamp diode or transistor on the net
            victims = []
            for comp, pin in members:
                if design.kind[comp.reference] != "ic" or _base_type(pin) != "input" or not (
                        _CLAMPED_INPUTS.search(comp.value) or _NOT_5V_TOLERANT.search(comp.value.upper())):
                    continue
                supplies = {rail_voltage(other.net) for other in comp.pins
                            if other.net and _CHIP_SUPPLY.fullmatch(_name(other))} - {None}
                if supplies and max(supplies) <= Decimal("3.6"):
                    victims.append((comp, pin, max(supplies)))
            if not victims:
                continue
            chip, pin, vcc = victims[0]
            findings.append(Finding(
                "logic.level_mismatch", Severity.INFO,
                f"{res.reference} pulls {signal} up to {rail}, an input of {chip.reference} supplied from {vcc:g} V",
                (res.reference, *dict.fromkeys(comp.reference for comp, _, _ in victims)), (signal, rail),
                f"{res.reference} ({res.value}) ties {signal} to {rail} ({volts:g} V), and {chip.reference} ({chip.value}) "
                f"{pin.name} reads it with a {vcc:g} V supply. Nothing on the net divides or clamps the high level, so it "
                f"sits above VCC + 0.5 V and the input's clamp diode carries current into the {vcc:g} V rail.",
                f"Pull {signal} up to the {vcc:g} V rail instead, or add a divider or level shifter."))
            break
    return findings


def _hc_from_3v3(design: _Design) -> list[Finding]:
    """A CMOS-threshold logic chip on a 4.5 V+ supply whose inputs a 3.3 V GPIO drives directly (or via a resistor)."""
    from .audit_rules import _GPIO_PIN
    findings = []
    for chip in design.of_kind("ic"):
        vcc = next((p.net for p in chip.pins if _name(p) in {"VCC", "VDD"} and p.net), None)
        volts = rail_voltage(vcc) if vcc else None
        if chip.dnp or volts is None or volts < Decimal("4.5") or not _CMOS_LOGIC.search(chip.value):
            continue
        driven = []
        for pin in chip.pins:
            kind = _base_type(pin)
            # tri-state counts only for input-named pins: a 74HC595's Q outputs are tri-state too
            if not pin.net or kind not in {"input", "bidirectional", "tri_state"} \
                    or (kind == "tri_state" and re.match(r"~?[QYO]", _name(pin))):
                continue
            nets = {pin.net}
            for comp, _ in design.nodes.get(pin.net, ()):
                ends = two_terminal_nets(comp)
                if design.kind[comp.reference] == "resistor" and ends and pin.net in ends \
                        and (ohms := parse_resistance(comp.value)) is not None and ohms <= 1000:
                    nets |= set(ends)
            driver = next((c for net in nets for c, p in design.nodes.get(net, ()) if c is not chip
                           and design.kind[c.reference] in {"ic", "module"} and p.name and _GPIO_PIN.fullmatch(p.name)
                           and (v := _gpio_volts(design, c)) is not None and v <= 3.6), None)
            if driver:
                driven.append((pin, driver))
        if driven:
            mcu = driven[0][1]
            findings.append(Finding(
                "logic.level_mismatch", Severity.WARNING,
                f"{chip.reference} ({chip.value}) on {vcc} takes {len(driven)} input{'s' if len(driven) > 1 else ''} "
                f"straight from 3.3 V {mcu.reference}", (chip.reference, mcu.reference),
                tuple(sorted({vcc} | {pin.net for pin, _ in driven})),
                f"{chip.reference} runs from {vcc} ({volts:g} V), so its inputs need about {Decimal('0.7') * volts:g} V "
                f"for a logic high, but {mcu.reference} drives only 3.3 V "
                f"({', '.join(sorted(_name(pin) for pin, _ in driven)[:6])}): the high level is not guaranteed.",
                f"Use the HCT version of the part (TTL thresholds, 2 V high), or run {chip.reference} from 3.3 V."))
    return findings


def snapshot_leds(design: _Design) -> list[Component]:
    return [comp for comp in design.parts.values() if design.kind[comp.reference] in {"led", "ic", "other"} and not comp.dnp]


# Chips whose UART I/O swings to the pin named here: CH34x I/O follows VCC, FTDI I/O follows VCCIO.
# (CP210x, whose REGIN takes 5 V, keeps its I/O at 3.3 V and is not listed.)
_IO_FOLLOWS = ((re.compile(r"CH34\d", re.I), "VCC"), (re.compile(r"FT23\d|FT2\d\dX", re.I), "VCCIO"))


def _uart_5v_into_3v3(design: _Design) -> list[Finding]:
    """A USB-UART bridge whose I/O runs at 5 V driving the RX of a part that is not 5 V tolerant."""
    from .rules_signal import _uart_dir
    findings = []
    for ic in design.of_kind("ic"):
        rail = next((pin.net for pattern, name in _IO_FOLLOWS if pattern.search(ic.value)
                     for pin in ic.pins if _name(pin) == name and pin.net), None)
        volts = rail_voltage(rail) if rail else None
        rail_pin = next((name for pattern, name in _IO_FOLLOWS if pattern.search(ic.value)), "")
        if ic.dnp or volts is None or volts < Decimal("4.5") or any(
                _base_type(pin) == "power_in" and _IO_SUPPLY.fullmatch(_name(pin)) and _name(pin) != rail_pin
                for pin in ic.pins):   # a separate I/O supply pin sets the level instead
            continue
        for pin in ic.pins:
            if _uart_dir(pin) != "TX" or not pin.net or _base_type(pin) != "output":
                continue
            nets = {pin.net}
            for comp, _ in design.nodes.get(pin.net, ()):
                ends = two_terminal_nets(comp)
                if design.kind[comp.reference] == "resistor" and ends and (ohms := parse_resistance(comp.value)) is not None \
                        and ohms <= 1000:
                    nets |= set(ends)
            # Only series resistors may sit on the line: a divider leg, clamp diode or buffer changes the level.
            extra = [comp for net in nets for comp, _ in design.nodes.get(net, ()) if comp is not ic
                     and design.kind[comp.reference] not in {"ic", "module", "connector", "testpoint"}
                     and not (design.kind[comp.reference] == "resistor" and set(two_terminal_nets(comp) or ()) <= nets)]
            victim = next(((c, p) for net in nets for c, p in design.nodes.get(net, ()) if c is not ic
                           and design.kind[c.reference] in {"ic", "module"} and _NOT_5V_TOLERANT.search(_texts(c))
                           and _uart_dir(p) == "RX" and _base_type(p) in {"input", "bidirectional"}), None)
            others = {c.reference for net in nets for c, _ in design.nodes.get(net, ())
                      if c is not ic and design.kind[c.reference] in {"ic", "module"}}
            if victim and not extra and len(others) == 1:
                logic = [v for v in _rails(design, victim[0], None) if v != 0]
                if any(v is None or v > Decimal("3.6") for v in logic):
                    continue   # the receiver runs from 5 V, or from a rail of unknown voltage
                mcu, rx = victim
                findings.append(Finding(
                    "logic.level_mismatch", Severity.WARNING,
                    f"{ic.reference} ({ic.value}) drives {mcu.reference} {rx.name} with {volts:g} V logic",
                    (ic.reference, mcu.reference), tuple(sorted(nets)),
                    f"{ic.reference} I/O runs from {rail} ({volts:g} V), so its {pin.name} swings to {volts:g} V into "
                    f"{mcu.reference} ({mcu.value}) {rx.name}, whose pins are not 5 V tolerant.",
                    f"Run {ic.reference}'s I/O from 3.3 V (CH340: VCC and V3 on 3.3 V; FTDI: VCCIO on 3.3 V), or add a "
                    "level shifter or divider on the line."))
    return findings


_DSUB9 = re.compile(r"(?i)DSUB-?9|\bDB-?9|\bDE-?9")
_UART_PIN = re.compile(r"(?i)(?:^|[/_~{}])[RT]XD?\d?(?:$|[/_])")


def _rs232_port_direct(design: _Design) -> list[Finding]:
    """A 9-pin D-sub serial port whose RX/TX pins (2 and 3) are wired straight to a chip's UART pins: an RS-232 port
    swings about ±12 V, so it needs a transceiver (MAX232 or similar) between it and logic-level pins."""
    findings = []
    for port in design.snapshot.components:
        if port.dnp or not _DSUB9.search(f"{port.footprint} {port.value} {port.fields.get('lib_id', '')}"):
            continue
        pins = {pin.number: pin.net for pin in port.pins}
        wired = []
        for number in ("2", "3"):
            nodes = design.nodes.get(pins.get(number) or "", [])
            if len(nodes) != 2:
                break
            chip, pin = next(((comp, pin) for comp, pin in nodes if comp is not port), (None, None))
            if chip is None or chip.dnp or design.kind[chip.reference] != "ic" or not _UART_PIN.search(_name(pin)):
                break
            wired.append((chip, pin, pins[number]))
        if len(wired) != 2 or wired[0][0] is not wired[1][0]:
            continue
        chip = wired[0][0]
        findings.append(Finding(
            "logic.level_mismatch", Severity.WARNING,
            f"{port.reference} serial port is wired straight to {chip.reference} with no RS-232 transceiver",
            (port.reference, chip.reference), tuple(net for _, _, net in wired),
            f"D-sub pins 2 and 3 of {port.reference} go directly to {chip.reference} "
            f"{' and '.join(_name(pin) or pin.number for _, pin, _ in wired)}. An RS-232 port drives about ±12 V and "
            "expects the same back, which logic-level UART pins neither survive nor produce.",
            "Add an RS-232 transceiver (MAX232/MAX3232 or similar) between the connector and the chip, or use a "
            "TTL-level connector if the cable is not RS-232."))
    return findings


def _led_cathode_on(design: _Design, led: Component, net: str) -> str | None:
    """The LED's anode net when its cathode is on net (2-pin LED, A/K or C pin names)."""
    if len(led.pins) != 2:
        return None
    ends = {_name(pin): pin.net for pin in led.pins}
    anode = ends.get("A") or ends.get("ANODE")
    cathode = ends.get("K") or ends.get("C") or ends.get("CATHODE")
    return anode if cathode == net and anode else None


def _led_pullup_into_mcu(design: _Design) -> list[Finding]:
    """A 3.3 V MCU pin sharing a net with another chip's output (a charger's open-drain CHRG/STDBY) that is pulled up
    only through an LED (and resistor) to a rail above 3.6 V: with the output off, the pin floats up towards that rail."""
    findings = []
    for mcu in design.of_kind("ic", "module"):
        if mcu.dnp or not _LOW_VOLT_MCU.search(mcu.value):
            continue
        hits = []
        for pin in mcu.pins:
            net = pin.net
            if not net or net in design.supplies or net in design.grounds:
                continue
            others = [comp for comp, _ in design.nodes.get(net, ()) if comp is not mcu and not comp.dnp]
            driver = next((comp for comp in others if design.kind[comp.reference] == "ic"), None)
            if driver is None:
                continue
            if any(design.kind[comp.reference] == "resistor"
                   and any((rail_voltage(end) or Decimal(99)) <= Decimal("3.6")
                           for end in two_terminal_nets(comp) or () if end != net and end in design.supplies)
                   for comp in others):
                continue  # also pulled to 3.3 V
            for comp in others:
                if design.kind[comp.reference] == "led":
                    path, rail = (comp,), _led_cathode_on(design, comp, net)
                elif design.kind[comp.reference] == "resistor":
                    far = next((end for end in two_terminal_nets(comp) or () if end != net), None)
                    led = next((other for other, _ in design.nodes.get(far or "", ())
                                if design.kind[other.reference] == "led" and _led_cathode_on(design, other, far)), None)
                    path, rail = ((comp, led), _led_cathode_on(design, led, far)) if led else ((), None)
                else:
                    continue
                volts = rail_voltage(rail) if rail else None
                if volts is not None and volts > Decimal("3.6") and rail in design.supplies:
                    hits.append((pin, (driver, *path), rail, volts))
                    break
        if hits:
            nets = tuple(pin.net for pin, _, _, _ in hits)
            findings.append(Finding(
                "logic.level_mismatch", Severity.INFO,
                f"{mcu.reference} input{'s' if len(hits) > 1 else ''} pulled up through an LED to a rail above 3.3 V",
                (mcu.reference, *dict.fromkeys(part.reference for _, path, _, _ in hits for part in path)), nets,
                "; ".join(f"{_pin_text(pin)} on {pin.net} reaches {rail} ({_volts(volts)}) through "
                          f"{' and '.join(part.reference for part in path[1:])} (output of {path[0].reference})"
                          for pin, path, rail, volts in hits)
                + f". When the open-drain output on that net is off, the LED barely conducts and the {mcu.value} pin "
                "is pulled towards the higher rail, above its 3.3 V supply.",
                "Pull the MCU side up to 3.3 V instead, or add a divider or a clamp between the LED node and the pin."))
    return findings


_AVR = re.compile(r"AT(?:MEGA|TINY|90)\d", re.I)


def _avr_i2c_pulled_to_3v3(design: _Design) -> list[Finding]:
    """A 5 V AVR on an I2C bus whose pull-ups all go to a 3.3 V rail, with no MOSFET level shifter on the line: the
    TWI input-high threshold is 0.7 x VCC (3.5 V at 5 V), above the 3.3 V the bus idles at."""
    from .audit_rules import i2c_line
    findings = []
    for mcu in design.of_kind("ic", "module"):
        supplies = [rail_voltage(pin.net) for pin in mcu.pins
                    if _base_type(pin) == "power_in" and pin.net and pin.net not in design.grounds]
        known = [v for v in supplies if v is not None]  # AVCC often sits on a filtered net with no voltage in its name
        if mcu.dnp or not _AVR.search(mcu.value) or not known or any(v < Decimal("4.5") for v in known):
            continue
        rows = []
        for pin in mcu.pins:
            net = pin.net
            if not net or not i2c_line(net) or net in design.supplies:
                continue
            others = [comp for comp, _ in design.nodes.get(net, ()) if comp is not mcu and not comp.dnp]
            if any(design.kind[comp.reference] == "transistor" for comp in others):
                continue
            pulls = [(comp, end) for comp in others if design.kind[comp.reference] == "resistor"
                     for end in two_terminal_nets(comp) or () if end != net and end in design.supplies]
            if pulls and all((rail_voltage(end) or Decimal(99)) <= Decimal("3.6") for _, end in pulls):
                rows.append((pin, pulls))
        if rows:
            rail = rows[0][1][0][1]
            findings.append(Finding(
                "logic.level_mismatch", Severity.INFO,
                f"{mcu.reference} ({mcu.value}) runs from 5 V but its I2C bus is pulled up only to {rail}",
                (mcu.reference, *dict.fromkeys(comp.reference for _, pulls in rows for comp, _ in pulls)),
                tuple(pin.net for pin, _ in rows),
                f"{mcu.reference} runs from {_volts(max(known))} and "
                f"{', '.join(f'{_pin_text(pin)} ({pin.net})' for pin, _ in rows)} "
                f"{'is' if len(rows) == 1 else 'are'} pulled up only to {rail}. The AVR TWI input-high threshold is "
                "0.7 x VCC, 3.5 V at 5 V, so the 3.3 V idle level is not a guaranteed high.",
                "Add a bidirectional I2C level shifter (BSS138 pair, PCA9306), or run the AVR from 3.3 V."))
    return findings


def check_level_mismatch(snapshot: DesignSnapshot) -> list[Finding]:
    design = _Design(snapshot)
    findings = []
    for net, nodes in design.nodes.items():
        if net in design.grounds or net in design.supplies or len(nodes) != 2:
            continue
        (a, pa), (b, pb) = nodes
        if a is b or pa.undercounted or pb.undercounted:
            continue
        for (drv, out), (rcv, inp) in (((a, pa), (b, pb)), ((b, pb), (a, pa))):
            if (_base_type(out) != "output" or _base_type(inp) not in {"input", "bidirectional"} or drv.dnp
                    or rcv.dnp or design.kind[drv.reference] != "ic" or design.kind[rcv.reference] not in {"ic", "module"}
                    or _SHIFTER.search(_texts(drv)) or not _NOT_5V_TOLERANT.search(_texts(rcv))):
                continue
            if any(_IO_SUPPLY.fullmatch(_name(pin)) for pin in drv.pins if _base_type(pin) == "power_in"):
                continue  # a separate I/O supply sets the output level
            high, low = _rails(design, drv, _VCC_PIN), [v for v in _rails(design, rcv, None) if v != 0]
            if (not high or any(v is None or v < Decimal("4.5") for v in high)
                    or not low or any(v is None or v > Decimal("3.6") for v in low)):
                continue
            supply = next(pin.net for pin in drv.pins if _base_type(pin) == "power_in" and _VCC_PIN.fullmatch(_name(pin)))
            logic = next(pin.net for pin in rcv.pins if _base_type(pin) == "power_in" and pin.net not in design.grounds)
            findings.append(Finding(
                "logic.level_mismatch", Severity.WARNING,
                f"{drv.reference} ({_volts(rail_voltage(supply))} logic) drives {rcv.reference} "
                f"({_volts(rail_voltage(logic))} only) directly",
                (drv.reference, rcv.reference), (net,),
                f"{drv.reference} {out.shown} is a push-pull output powered from {supply} "
                f"({_volts(rail_voltage(supply))}) and is wired straight to {rcv.reference} {inp.shown}, "
                f"which runs from {logic} ({_volts(rail_voltage(logic))}) and is not 5 V tolerant; nothing else is on "
                f"{net}.",
                "Add a level shifter or a resistor divider, or power the driver from 3.3 V."))
    # The UART-bridge check also covers lines with a series resistor; a pair the direct check reported is not repeated.
    reported = {finding.refs[:2] for finding in findings}
    findings += [finding for finding in _uart_5v_into_3v3(design) if finding.refs[:2] not in reported]
    return (_weak_gate_drive(design) + _pixel_data_from_3v3(design) + _hc_from_3v3(design)
            + _pullup_above_supply(design) + _rs232_port_direct(design) + _led_pullup_into_mcu(design)
            + _avr_i2c_pulled_to_3v3(design) + findings)


# --- mcu.backup_pin_source --------------------------------------------------------------------

# STM32 (and the GD32/CH32/APM32/AT32 clones) PC13-PC15 sit in the backup domain behind a weak power switch: the
# datasheets allow them to sink about 3 mA and say they must not be used as current sources (e.g. to drive an LED).
_BACKUP_DOMAIN_MCU = re.compile(r"STM32|GD32|CH32|APM32|AT32", re.IGNORECASE)
_BACKUP_PIN = re.compile(r"(?<![A-Z0-9])PC1[345](?![0-9])")


def check_backup_pin_source(snapshot: DesignSnapshot) -> list[Finding]:
    """An STM32-family PC13/PC14/PC15 driving an LED's anode (through its resistor) with the cathode to ground."""
    design = _Design(snapshot)
    findings = []
    for mcu in design.of_kind("ic", "module"):
        if mcu.dnp or not _BACKUP_DOMAIN_MCU.search(mcu.value):
            continue
        lit = []
        for pin in mcu.pins:
            match = _BACKUP_PIN.search(_name(pin))
            if not pin.net or not match:
                continue
            nets = {pin.net} | {end for comp, _ in design.nodes.get(pin.net, ()) if design.kind[comp.reference] == "resistor"
                                for end in (two_terminal_nets(comp) or ())}
            led = next((comp for net in nets for comp, lead in design.nodes.get(net, ())
                        if design.kind[comp.reference] == "led" and not comp.dnp and re.fullmatch(r"A|ANODE", _name(lead))
                        and any(other.net in design.grounds for other in comp.pins if other is not lead)), None)
            if led:
                lit.append((match.group(0), led.reference))
        if lit:
            findings.append(Finding(
                "mcu.backup_pin_source", Severity.INFO,
                f"{mcu.reference} {', '.join(p for p, _ in lit)} source{'s' if len(lit) == 1 else ''} current into "
                f"{', '.join(led for _, led in lit)}", (mcu.reference, *(led for _, led in lit)), (),
                f"{mcu.reference} ({mcu.value}) drives {', '.join(f'{led} from {p}' for p, led in lit)} with the cathode to "
                "ground, so the pin sources the LED current. PC13-PC15 sit in the backup domain: the datasheet allows "
                "about 3 mA of sink current and says they must not be used as current sources.",
                "Turn the LED around (anode to 3.3 V through the resistor, cathode to the pin, so the pin sinks it), or "
                "move it to another GPIO."))
    return findings


# --- mcu.aref_on_supply -----------------------------------------------------------------------

_AVR = re.compile(r"(?i)AT(?:MEGA|TINY|90)\d")


def check_aref_on_supply(snapshot: DesignSnapshot) -> list[Finding]:
    """A classic AVR whose AREF pin sits on the chip's own supply rail: selecting the internal reference in firmware
    then shorts it to VCC (the datasheet asks for a capacitor from AREF to ground instead)."""
    design = _Design(snapshot)
    findings = []
    for mcu in design.of_kind("ic"):
        if mcu.dnp or not _AVR.search(mcu.value):
            continue
        supplies = {pin.net for pin in mcu.pins if pin.net and _name(pin) in {"VCC", "AVCC"}}
        for pin in mcu.pins:
            if _name(pin) == "AREF" and pin.net in supplies:
                findings.append(Finding(
                    "mcu.aref_on_supply", Severity.INFO,
                    f"{mcu.reference} AREF is tied to the supply {pin.net}", (mcu.reference,), (pin.net,),
                    f"{mcu.reference} ({mcu.value}) {_pin_text(pin)} is on {pin.net}. If firmware selects the internal "
                    "(or AVCC) reference, the chip drives AREF while the rail holds it, shorting the reference; the "
                    "datasheet asks for only a capacitor from AREF to ground unless an external reference is used.",
                    "Leave AREF on its own net with 100 nF to ground (use the AVCC reference setting), or feed it from a "
                    "dedicated reference."))
    return findings


# --- mosfet.gate_pulldown_missing -------------------------------------------------------------

_NMOS = re.compile(
    r"N[-_ ]?CHANNEL|NMOS|AO3400|AO3416|IRLML(?:2502|6344|0030|2060)|2N7000|2N7002|BSS138|BSS123|SI2302|IRLZ44N|"
    r"IRLZ34N|IRF540N?|FDN337N|IRLB8721|DMN\d")
_PMOS = re.compile(r"P[-_ ]?CHANNEL|PMOS")
_GATE_DRIVER = re.compile(r"DRIVER|IR21|IR44|TC44|MCP14|UCC27|LM510|TPS28|MIC44|FAN73|NCP51|2EDL|1EDN|LTC4440|DRV\d|GATE")
_GATE_RESISTOR_MAX = Decimal(1000)


def _single_net(comp: Component, name: str) -> str | None:
    nets = {pin.net for pin in comp.pins if _name(pin) == name}
    return nets.pop() if len(nets) == 1 and "" not in nets else None


def _gpio_on(design: _Design, net: str, exclude: Component) -> tuple[Component, Pin] | None:
    """The one part on the net besides `exclude`, when it is an IC or module bidirectional (GPIO) pin."""
    others = [(comp, pin) for comp, pin in design.nodes[net] if comp is not exclude]
    if len(others) != 1:
        return None
    comp, pin = others[0]
    if (design.kind[comp.reference] not in {"ic", "module"} or pin.undercounted or _base_type(pin) != "bidirectional"
            or _GATE_DRIVER.search(_texts(comp))):
        return None
    return comp, pin


# MCUs whose GPIOs reset with internal pull-downs enabled (RP2040/RP2350 datasheets: default pad state).
_PULLED_DOWN_AT_RESET = re.compile(r"RP2040|RP2350|(?<![A-Z])PICO")


def check_gate_pulldown_missing(snapshot: DesignSnapshot) -> list[Finding]:
    design = _Design(snapshot)
    findings = []
    for q in design.of_kind("transistor"):
        text = _texts(q)
        names = {_name(pin) for pin in q.pins}
        if (q.dnp or not q.reference.upper().startswith("Q") or not {"G", "S", "D"} <= names
                or not names <= {"G", "S", "D"} or not _NMOS.search(text) or _PMOS.search(text)):
            continue
        gate, source, drain = _single_net(q, "G"), _single_net(q, "S"), _single_net(q, "D")
        if not gate or source not in design.grounds or not drain:
            continue
        driver, series = _gpio_on(design, gate, q), None
        if driver is None:
            nodes = [comp for comp, _ in design.nodes[gate] if comp is not q]
            if len(nodes) != 1 or design.kind[nodes[0].reference] != "resistor":
                continue
            series = nodes[0]
            ends = two_terminal_nets(series)
            ohms = parse_resistance(series.value)
            if series.dnp or ends is None or not ohms or ohms > _GATE_RESISTOR_MAX or gate not in ends:
                continue
            far = ends[1] if ends[0] == gate else ends[0]
            if far == gate or (driver := _gpio_on(design, far, series)) is None:
                continue
        mcu, pin = driver
        if _PULLED_DOWN_AT_RESET.search(_texts(mcu)):
            continue  # its GPIOs come out of reset with the internal pull-down on
        via = f" through {series.reference} ({series.value})" if series else ""
        findings.append(Finding(
            "mosfet.gate_pulldown_missing", Severity.INFO,
            f"{q.reference} gate has no pull-down",
            (q.reference, mcu.reference), (gate,),
            f"{q.reference} switches its load to ground (source on {source}) and its gate is driven only by "
            f"{mcu.reference} {pin.shown}{via}, with no resistor from the gate to ground; while "
            f"{mcu.reference} resets or is unpowered the pin floats and the load can switch on.",
            "Add a 10 kΩ-100 kΩ resistor from the gate to ground, on the MOSFET side of any series resistor."))
    return findings


# --- i2c.address_conflict ---------------------------------------------------------------------

_SDA_PIN = re.compile(r"SDA|SDI|SDA/SDI|SDI/SDA")
_SCL_PIN = re.compile(r"SCL|SCK|SCLK|SCL/SCK|SCK/SCL")
_OWN_SUPPLY = re.compile(r"V(?:DD|CC|S|DDIO|IO|IN)\d*|V\+")
_HIGH, _SDA, _SCL = 1, 2, 3
_ADDR_PINS = tuple(f"A{i}" for i in range(6))


def _bits(base: int, *shifts: int):
    return lambda levels: base + sum(level << shift for level, shift in zip(levels, shifts))


def _fixed(address: int):
    return lambda levels: address


# label, value pattern, address pins (regex each), levels per pin (2 = GND/supply, 4 = also SDA/SCL), address
_I2C_PARTS = (
    ("BME280/BMP280", r"BME280|BMP280", ("SDO",), 2, _bits(0x76, 0)),
    ("SHT3x", r"SHT3\d", ("ADDR",), 2, _bits(0x44, 0)),
    ("SHT4x", r"SHT4\d(?!.*[BC]D\d)", (), 2, _fixed(0x44)),
    ("SSD1306/SH1106", r"SSD1306|SH1106", ("SA0|D/C#?",), 2, _bits(0x3C, 0)),
    ("MPU/ICM IMU", r"MPU-?(?:6050|9250)|ICM-?20948", ("(?:SDO/)?AD0(?:/SDO)?",), 2, _bits(0x68, 0)),
    ("DS3231/DS1307", r"DS3231|DS1307", (), 2, _fixed(0x68)),
    ("PCF8563", r"PCF8563", (), 2, _fixed(0x51)),
    ("INA219/INA226", r"INA219|INA226", ("A0", "A1"), 4, _bits(0x40, 0, 2)),
    ("ADS1115", r"ADS1115", ("ADDR",), 4, _bits(0x48, 0)),
    ("24Cxx EEPROM", r"24(?:LC|AA|FC|C)(?:02|32|64|128|256|512)(?!\d)", _ADDR_PINS[:3], 2, _bits(0x50, 0, 1, 2)),
    ("PCA9685", r"PCA9685", _ADDR_PINS, 2, _bits(0x40, 0, 1, 2, 3, 4, 5)),
    ("MCP23017", r"MCP23017", _ADDR_PINS[:3], 2, _bits(0x20, 0, 1, 2)),
    ("VEML7700", r"VEML7700", (), 2, _fixed(0x10)),
    ("BH1750", r"BH1750", ("ADDR",), 2, lambda levels: 0x5C if levels[0] else 0x23),
    ("AHT20", r"AHT20", (), 2, _fixed(0x38)),
    ("SCD4x", r"SCD4\d", (), 2, _fixed(0x62)),
)


def _pin_level(design: _Design, comp: Component, pattern: str, states: int, sda: str, scl: str):
    """(level, pin name, net) of the one pin matching `pattern`: 0 on ground, 1 on a supply or the part's own
    supply pin net, 2/3 on the part's own SDA/SCL (states == 4); None when open or on anything else."""
    pins = [pin for pin in comp.pins if re.fullmatch(pattern, _name(pin))]
    nets = {pin.net for pin in pins}
    if not pins or len(nets) != 1 or "" in nets:
        return None
    net = nets.pop()
    own = {pin.net for pin in comp.pins if pin.net and _OWN_SUPPLY.fullmatch(_name(pin)) and _base_type(pin) == "power_in"}
    if net in design.grounds:
        level = 0
    elif states == 4 and net == sda:
        level = _SDA
    elif states == 4 and net == scl:
        level = _SCL
    elif net in design.supplies or net in own:
        level = _HIGH
    else:
        return None
    return level, pins[0].shown, net


def _i2c_device(design: _Design, comp: Component):
    """(part label, sda, scl, address, address-pin text) when the netlist fixes this part's address."""
    if (comp.dnp or design.kind[comp.reference] in {"module", "connector"}
            or re.search(r"MODULE|BREAKOUT", comp.value, re.IGNORECASE)):
        return None
    for label, pattern, pins, states, address in _I2C_PARTS:
        if re.search(pattern, comp.value.upper()):
            break
    else:
        return None
    sda = {pin.net for pin in comp.pins if _SDA_PIN.fullmatch(_name(pin))}
    scl = {pin.net for pin in comp.pins if _SCL_PIN.fullmatch(_name(pin))}
    if len(sda) != 1 or len(scl) != 1 or "" in sda | scl or sda == scl:
        return None
    sda, scl = sda.pop(), scl.pop()
    levels = [_pin_level(design, comp, pin, states, sda, scl) for pin in pins]
    if any(level is None for level in levels):
        return None
    where = ", ".join(f"{name} on {net}" for _, name, net in levels) or "fixed address"
    return label, sda, scl, address(tuple(level for level, _, _ in levels)), where


def check_i2c_address_conflict(snapshot: DesignSnapshot) -> list[Finding]:
    design = _Design(snapshot)
    buses: dict[tuple[str, str, int], list[tuple[Component, str]]] = {}
    for comp in snapshot.components:
        if found := _i2c_device(design, comp):
            _, sda, scl, address, where = found
            buses.setdefault((sda, scl, address), []).append((comp, where))
    findings = []
    for (sda, scl, address), devices in buses.items():
        if len(devices) < 2:
            continue
        refs = tuple(sorted(comp.reference for comp, _ in devices))
        listing = "; ".join(f"{comp.reference} ({comp.value}, {where})" for comp, where in devices)
        findings.append(Finding(
            "i2c.address_conflict", Severity.ERROR,
            f"{' and '.join(refs)} both answer at I2C address 0x{address:02X} on {sda}/{scl}",
            refs, (sda, scl),
            f"{listing} share the bus {sda}/{scl} and all resolve to the 7-bit address 0x{address:02X}, "
            "so only one of them can be addressed.",
            "Change the address-select pin of one part, move it to its own bus, or use an I2C multiplexer."))
    return findings
