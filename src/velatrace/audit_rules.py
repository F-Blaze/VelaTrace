"""Deterministic design checks: no AI, no network, nothing leaves the machine.

Each check reads a DesignSnapshot and returns actionable Findings. Checks are
deliberately conservative: when the design data cannot show a problem clearly,
they stay silent, because a wrong finding costs the designer time.

Heuristics (documented in docs/behavior-and-limits.md):
- Part kinds come from the reference prefix (R, C, L, D, LED, U, IC, J, P, F, Q ...)
  refined by the footprint library ("Connector_*", "LED_*", "Resistor_*" ...).
  A U part on a connector/module footprint is treated as a plugged-in module.
- Ground nets: GND, AGND/DGND/PGND/SGND/CGND, GND*, VSS*, 0V, EARTH, CHASSIS.
- Supply nets: names starting with "+" (KiCad power symbols such as +3V3), plain
  voltages (3V3, 5V, 3.3V, 1V8 ...), and VCC/VDD/AVDD/VBAT/VBUS/VIN/VSYS/VIO...
  When the schematic netlist gives pin types, power_in/power_out pins also mark
  their nets as supplies and decide which IC pins are supply pins.
- I2C lines: a net-name token SDA/SCL, optionally numbered or prefixed (I2C1_SDA).
  SCLK (SPI) is not SCL.
- Only the last hierarchical segment of a net name is used. Auto-generated names
  (Net-(...), unconnected-(...)) never match a heuristic.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from decimal import Decimal
from math import dist
import re
import threading
import time
from importlib import import_module
from typing import Callable, Iterable

from .bom import _KIND_VALUE_SIZE, lcsc_code, mpn_of, parse_value
from .findings import Finding, Severity
from .part_facts import open_ok_names, pin_fact
from .models import Component, DesignSnapshot, Pin
from . import rules_polarity

Check = Callable[[DesignSnapshot], list[Finding]]

# Illustrative placed cost of one small SMD passive at small-batch assembly.
# A placeholder for sizing a fix, never a quote. Unknown parts get no amount.
PASSIVE_USD = Decimal("0.01")
DECOUPLING_NEAR_MM = 5.0
SEVERITY_ORDER = {Severity.ERROR: 0, Severity.WARNING: 1, Severity.SAVING: 2, Severity.INFO: 3}

_GROUND = re.compile(r"(?:[ADPSC]?GND\w*|GND.*|VSS\w*|0V|EARTH|CHASSIS)")
_SUPPLY = re.compile(
    r"\+.+|[+-]?\d+(?:[.,]\d+)?V\d*(?:[_\-].*)?|"
    r"(?:VCC|VDD|AVDD|DVDD|AVCC|DVCC|IOVDD|PVDD|VDDA|VDDIO|VBAT|VBATT|VBUS|VIN|VSYS|VIO|"
    r"VMOT|VPP|VLED|VSUPPLY|VREG|V\+)(?:[_\-.]?[A-Z0-9.]*)")
_SIGNAL_TOKENS = {"EN", "ENA", "PG", "PGOOD", "SENSE", "SNS", "DET", "OK", "FB", "SW", "ON", "OFF",
                  "CTRL", "CTL", "MON", "ADC", "FLT", "FAULT", "ALERT", "INT", "STAT", "DIV", "LVL"}
_ORDER_FIELDS = {"lcsc", "lcsc part", "lcsc part #", "digikey", "digi-key_pn", "mouser"}
_I2C = {"SDA": re.compile(r"(?:I2C\d*)?SDA\d*"), "SCL": re.compile(r"(?:I2C\d*)?SCL\d*")}
_GPIO_PIN = re.compile(r"(?:GPIO\d+|IO\d+|P[A-K]\d{1,2}|P\d{1,2}[._]\d{1,2}|D\d{1,2}|RA\d|RB\d|RC\d)",
                       re.IGNORECASE)
_PROTECTION_VALUE = re.compile(r"TVS|ESD|USBLC|PRTR|TPD\d|SMAJ|SMBJ|PESD|(?<![A-Z])SS[1-9]\d(?!\d)|1N58|B5819|POLYFUSE|PTC",
                               re.IGNORECASE)
# Input protection built into the IC: current-limited USB power switches, load switches, eFuses, ideal
# diodes and power muxes with reverse blocking or a current limit. A rail entering one is protected.
_PROTECTING_IC = re.compile(
    r"CH217|TPS2115|TPS2113|TPS2116|TPS212[01]|TPS259|TPS2051|TPS2041|AP2141|AP2151|SY6280|RT9742|MIC2005|MIC2009|"
    r"LM66100|LM66200|MAX40200|IDEAL.?DIODE|LOAD.?SWITCH|E-?FUSE|"
    r"LM74[678]\d\d|LM5050|LM5051|LTC435[3-9]|LTC4376|MAX1614[01]", re.IGNORECASE)   # ideal-diode controllers
_EMPTY_VALUES = {"", "~", "?"}
# Generic KiCad symbol names (R_Small_US, D_Schottky, C_Polarized...) and template text left as a value.
_GENERIC_VALUE = re.compile(
    r"val|value|rset|polyfuse|ferritebead|crystal(?:_\w+)?|relay(?:_\w+)?|"
    r"(?:r|c|l|d|led|cp)(?:_(?:small|us|polarized|schottky|zener|variable|pot)[a-z_]*)*|"  # R_Poti_1K has a value
    r"tvs[a-z]?|esd|zener|schottky|diode|transistor|npn|pnp|nmos|pmos|mosfet|"
    r"q_(?:npn|pnp|nmos|pmos|nigbt|pigbt|njfet|pjfet)[a-z_]*",   # KiCad's generic transistor symbol names (Q_PNP_BCE)
    re.IGNORECASE)
def _is_placeholder(value: str, kind: str = "") -> bool:
    """TBD-style values, or a template whose open digits set the part's rating: a TVS/zener/ESD voltage
    (1.5KExxA, ESD5Zxx, SMBJxxA). Templates that leave only a grade or revision open (MCP23008-xSO,
    CP2102N-Axx-xQFN20) are bought fine as drawn, so they are not reported."""
    if value.upper() in {"TBD", "TBA", "TBC", "???"}:
        return True
    return ((kind in {"diode", "tvs"} or bool(_RATED_DIODE.search(value.upper())))
            and bool(re.search(r"(?<=[A-Z0-9])xx", value)))


# Diode families whose part number carries the voltage or configuration (1.5KE18A, ESD5Z5.0, BAT54S).
_RATED_DIODE = re.compile(r"1\.5KE|P[46]KE|SM[ABC]J|SMF|BZ[XT]|MMSZ|ZMM|ESD|TVS|PESD|BAT\d")


# A symbol name that is itself a part number (ASMB-MTB0-0A3A2, WS2812B, 1N4148W): a letters+digits run of
# 5+ characters, not a KiCad generic like R_Pack04. Its value equal to the symbol name is the real value.
_PART_NUMBER_SYMBOL = re.compile(r"(?<![a-z0-9-])(?!(?:pack|network)\d)(?=[a-z0-9-]*[a-z])(?=[a-z0-9-]*\d)[a-z0-9-]{5,}",
                                 re.IGNORECASE)
# For these kinds the symbol is generic, so a value equal to the symbol name was never set.
# Not for ICs, transistors, modules, diodes or "other" parts, whose symbol name is often the part number
# (a connector or antenna valued KH-5220-A56_U.FL); not for switches and battery holders, which are commodity.
_GENERIC_SYMBOL_KINDS = {"resistor", "resistor_array", "potentiometer", "capacitor", "inductor", "ferrite",
                         "led", "fuse", "crystal"}
# Not parts to value: fiducials, logos, net-ties, solder jumpers and PCB trace antennas (copper, not orderable;
# testpoints and mounting holes come from part_kind).
_NOT_A_PART = re.compile(r"FIDUCIAL|LOGO|NET_?TIE|^SYMBOL:|SOLDER_?JUMPER|SOLDER_?BRIDGE|MEANDER|PCB_?ANTENNA",
                         re.IGNORECASE)
_NOT_A_PART_REF = re.compile(r"(?:#|FID|NT|LOGO|MK)")
# Project-specific stock/inventory/internal-part-number fields identify a part like an MPN does.
_STOCK_FIELD = re.compile(r"stock|inventor|ipn|internal|ust.?id", re.IGNORECASE)
_PREFIX_KINDS = {"R": "resistor", "RN": "resistor_array", "RA": "resistor_array",
                 "RV": "potentiometer", "C": "capacitor", "CP": "capacitor", "CE": "capacitor",
                 "L": "inductor", "FB": "ferrite", "D": "diode", "ZD": "diode", "TVS": "diode",
                 "LED": "led", "U": "ic", "IC": "ic", "J": "connector", "P": "connector",
                 "CN": "connector", "CON": "connector", "F": "fuse", "Q": "transistor",
                 "TP": "testpoint", "H": "mounting", "MH": "mounting", "Y": "crystal",
                 "SW": "switch", "BT": "battery", "JP": "jumper", "SJ": "jumper"}
_JUMPER_FOOTPRINT = re.compile(r"SOLDER.?JUMPER|JUMPER_")
# Addressable LEDs carry a driver IC and need decoupling like one.
_ADDRESSABLE_LED = re.compile(r"WS28\d\d|SK6\d{3}|APA1\d\d|SK98\d\d", re.IGNORECASE)
# Pins typed power that are switch nodes or control inputs, never decoupled rails.
_NOT_SUPPLY_PIN = re.compile(r"(?:SW|LX|PH|DCC\w*|EN|PG|PGOOD|BOOT|BST)\d*")
# Name tokens of pins that are never an external supply input, whatever their type says: switch
# nodes, enable/shutdown, boot, references, charge-pump and internal-regulator capacitor pins.
_NOT_SUPPLY_TOKEN = re.compile(
    r"(?:SW|LX|PH|PHASE|DCC\w*|N?EN|PG|PGOOD|BOOT|BST|VCP|CP|CAP|VCAP|CFLY)\d*|SWITCH|N?ENABLE|SHDN|SHUTDOWN|"
    r"RUN|UVLO|V?REF\w*|V?FB\d*|\w*SENSE\w*|\w*SNS\w*|BATP|BATN|HV|VSTART|"
    # STM32WB/U5 SMPS switch node (VLXSMPS); half-bridge gate-drive outputs some symbols type power (TMC5160 HA1..LB2)
    r"V?LX\w*|[HL][ABC]\d|G[HL][ABC]?\d?|"
    # motor-driver current-mirror outputs (IPROPI) some symbols type power; AC mains inputs of an AC/DC module (AC/L)
    r"IPROPI\d*|AC|"
    # bus and standby inputs a symbol types power_in (AD7747 SDA, TMC2209 STDBY)
    r"SDA\d*|SCL\d*|N?STD?BY")
_LED_VDD_PIN = re.compile(r"V?DD|VCC|V\+")
# Op-amp offset-null/trim and compensation pins: left open when unused, per datasheets.
_TRIM_PIN = re.compile(r"VOS|NULL|BAL|TRIM|OFFSET|COMP")
# Input-typed pins that may stay open: debug pins with internal pulls, and flag outputs
# (data-ready/interrupt) that some symbols type as input.
_OPEN_OK_PIN = {"SWCLK", "SWDIO", "SWO", "SWDCK", "TCK", "TMS", "TDI", "TDO", "DRDY", "RDY", "INT", "INT1",
                "INT2", "IRQ", "ALERT",
                "NC", "DNC"}  # no-connect pins a symbol types as inputs (HMC5883L NC, SDRAM NC, 27C010 pin 30)
# Whole pin names that mean an output (LED data out, counter/latch Q, open-drain fault and flag pins, the crystal
# oscillator's output side, FTDI CBUS, UART handshake outputs). Some symbols type these pins as inputs; an unused
# output may stay open, so reporting it is wrong (rounds A-I: in 8 ruled findings, none where it was the problem).
# The crystal's input side (XI, OSC_IN, XTAL1) is still reported.
_OUTPUT_PIN_NAME = re.compile(r"D_?OUT|S?DO|Q\d{0,2}|Q[A-H]'?|N?FAULTB?|N?FLT|N?FLA?G|XO|XOUT|XSCO|OSCO|OSC_?OUT|"
                              r"XTAL_?OUT|XTAL2|CLK_?OUT|CBUS\d|N?RTS|N?DTR")
# Input pins that may float on a part family live in part_facts.PART_FACTS, each with its datasheet source.
# Control inputs with no guaranteed internal bias (enable/chip-select/output-enable/sleep/shutdown/standby,
# current-limit and power-good threshold, mode/select, thermistor, line-driver data inputs): left unconnected they
# float whatever type the symbol gives the pin. RESET is left out: MCU reset pins often have internal pull-ups.
_IN4_CONTROL_PIN = re.compile(
    r"\d?N?(?:EN|ENABLE|CE|OE|SLEEP|SHDN|SHUTDOWN|STBY|STANDBY)\d?|ILIM|PGTH|SEL\d*|MODE\d*|THERM|TS|T\d?IN|DIN\d?")
_IN4_LOOSE_TYPES = {"unspecified", "bidirectional", "passive"}  # symbol types that often hide a control input
_IN4_UNFITTED = re.compile(r"(?<![A-Z0-9])(?:DNP|DNM|DNF|DNI|NO.?POP)(?![A-Z0-9])", re.IGNORECASE)
_UNUSED_USB_PIN = re.compile(r"SBU\d")  # USB-C sideband pins: unused on USB 2.0
_LED_PART = re.compile(r"7.?SEG|SEVEN.?SEG|(?:^|\s)(?:LED|DISPLAY)")  # on "value footprint"
# Connectors that never bring power in: memory-card/SIM sockets, M.2, debug/programming pads
# (their VTref comes from the probe), board-to-board and module sockets.
_NOT_POWER_ENTRY = re.compile(r"CARD|MICRO_?SD|(?<![A-Z0-9])(?:SD|TF)(?![A-Z0-9])|M\.2|TAG-?CONNECT|TC20\d0|"
                              r"SWD|JTAG|DEBUG|CORTEX|ICSP|FPC|FFC|BOARD.?TO.?BOARD|MEZZANINE|"
                              r"CASTELLAT|STAMP")
# Pin names that take a supply in (untyped netlists): VIN/VCC/VDD/VBUS..., IN, 3V3, V+.
_SUPPLY_PIN = re.compile(r"IN\d*|VI|DC|ADAPTER|V\+|[AD]?P?V(?:CC|DD|IN|BUS|BAT|SYS|MOT|S|M|P)\w*")
_FAN_SIGNAL = re.compile(r"(?<![A-Z])(?:PWM|TACH\w*|FG)(?![A-Z])")
_PI_HEADER = re.compile(r"RASPBERRY|(?<![A-Z])RPI|RASPI|PI_?HAT")
_THREE_V3 = re.compile(r"3V3|3\.3V")
SIGNAL_INTERFACE_MIN = 12  # a connector with this many signal nets is a board interface, not a power entry
# Return nets not named like ground: isolated-converter input minus, RTN, battery B-.
_RETURN = re.compile(r".*(?:MINUS|RTN|RETURN)|B-|V-|VIN-|-VIN")
_OUT_PIN = re.compile(r"[+-]?V?OUT(?:PUT)?\d*[+-]?|[+-]?VO\d*[+-]?")  # also DC/DC-module spellings: +Vo, Vo+, +VOUT, VOUT+
def _plain_pin(name: str) -> str:
    """Pin name without KiCad text markup and duplicate-name suffix: "V_{BAT}" -> "VBAT",
    "~{RESET}" -> "RESET", "VOUT_2" (second VOUT pin) -> "VOUT"."""
    name = re.sub(r"[_^~]\{([^}]*)\}", r"\1", name.upper())
    return re.sub(r"_\d+$", "", name)


# Battery / backup-cell pins: the IC or module on it manages the cell (charger BAT, module VBAT, RTC VBACKUP).
_BATTERY_PIN = re.compile(r"\+?V?BATT?\d*\+?|VBACKUP|VBAK|VRTC")
_VIN_PIN = re.compile(r"P?A?VIN\d*|VCC|VDD")
_FERRITE = re.compile(r"FERRITE|BEAD|BLM\d|MPZ\d|MMZ\d|[@/]\s*100\s*MHZ")


def net_label(net: str) -> str:
    """Designer-given part of a net name; "" for KiCad auto-generated names."""
    if not net or net.startswith(("Net-(", "unconnected-(")):
        return ""
    return net.rsplit("/", 1)[-1].strip().upper()


def is_ground(net: str) -> bool:
    return bool(_GROUND.fullmatch(net_label(net)))


def is_supply_name(net: str) -> bool:
    label = net_label(net)
    if not label or is_ground(net) or not _SUPPLY.fullmatch(label):
        return False
    # 3V3_EN, VBUS_DET, 5V_PG ... are control/sense signals named after a rail.
    return not set(re.split(r"[^A-Z0-9]+", label)) & _SIGNAL_TOKENS


def i2c_line(net: str) -> str | None:
    tokens = re.split(r"[^A-Z0-9]+", net_label(net))
    if set(tokens) & ({"SPI", "I2S"} | _SIGNAL_TOKENS):  # SPI_SCL is a clock, I2S_SDA audio data, SDA_CTRL a switch control
        return None
    for line, pattern in _I2C.items():
        if any(pattern.fullmatch(token) for token in tokens):
            return line
    return None


def _is_addressable(comp: Component) -> bool:
    return bool(_ADDRESSABLE_LED.search(f"{comp.footprint} {comp.value}"))


# Plug-in boards placed as one part (dev boards, Blue/Black Pill, SuperMini, sensor breakouts): their regulator,
# decoupling, pull-ups and reset parts are on that board, so they are modules, not bare ICs.
_PLUGIN_BOARD = re.compile(r"DEV.?KIT|DEV.?BOARD|BLUE.?PILL|BLACK.?PILL|SUPER.?MINI|BREAKOUT|(?<![A-Z])GY-?\d{2,3}(?!\d)|"
                           r"(?<![A-Z])PICO(?:W|2W?|H|_?W)?(?![A-Z])|RP2040.?ZERO|XIAO|TEENSY|NODEMCU|WEMOS|D1.?MINI|"
                           r"ARDUINO.?(?:NANO|MICRO|PRO.?MINI|UNO|MEGA)|PRO.?MICRO|NICE.?NANO|BLE.?MICRO.?PRO|LOLIN|"
                           r"MEGA.?2560.?PRO|WAVESHARE|S3.?ZERO|C3.?ZERO")
# A breakout board drawn as a U part: six or fewer pins, a supply and a ground, and otherwise only header names
# (I2C lines, an interrupt, ultrasonic TRIG/ECHO, a sensor's digital/analog out). Bare chips have more pins or
# package pins (NC, ADDR, ALERT, WP ...) and sit on chip-package footprints.
_BREAKOUT_SUPPLY = re.compile(r"VCC|VDD|VIN|V\+|\+?[35]V3?|3V3")
_BREAKOUT_SIGNAL = re.compile(r"SDA|SCL|INT|TRIG|ECHO|[DA][O0]|DATA|SIG")
_BREAKOUT_PIN = re.compile(r"GND|" + _BREAKOUT_SUPPLY.pattern + "|" + _BREAKOUT_SIGNAL.pattern)
# A DC/DC module's pins: an input pair and an output pair named with signs (VIN+/VIN-, OUT+/-VO ...). Op-amps have
# IN+/IN- but an unsigned OUT, so both pairs are required.
_MODULE_IN_PIN = re.compile(r"[+-]?V?IN[+-]?")
_MODULE_OUT_PIN = re.compile(r"[+-]V?(?:OUT|O)|V?(?:OUT|O)[+-]")


def part_kind(comp: Component) -> str:
    prefix = (re.match(r"[A-Za-z]+", comp.reference) or [""])[0].upper()
    library = comp.footprint.split(":", 1)[0].upper()
    text = (comp.footprint + " " + comp.value).upper()
    if library.startswith("CONNECTOR") or "PINHEADER" in text or "PINSOCKET" in text:
        return "connector"
    if (library.startswith("MODULE") or library.startswith("RF_MODULE") or "MODULE" in comp.value.upper()
            or re.search(r"MODULE|DEV[-_]?KIT", comp.footprint.split(":", 1)[-1].upper())
            or (not library.startswith("PACKAGE_")  # a chip package footprint is a chip, whatever the Value says
                and _PLUGIN_BOARD.search(f"{comp.value} {comp.footprint.split(':', 1)[-1]}".upper()))):
        return "module"
    if prefix == "C" and parse_value(comp.value, "capacitor"):
        return "capacitor"  # a capacitor value on whatever footprint the designer reused (LED_SMD 0603 pads)
    if _is_addressable(comp):
        return "ic"
    if prefix == "LED" or library.startswith("LED") or (prefix == "D" and "LED" in text):
        return "led"
    if library.startswith("TESTPOINT"):
        return "testpoint"
    if library.startswith("MOUNTINGHOLE"):
        return "mounting"
    if _JUMPER_FOOTPRINT.search(comp.footprint.upper()):
        return "jumper"
    kind = _PREFIX_KINDS.get(prefix)
    if kind is None:
        for lib, guess in (("RESISTOR", "resistor"), ("CAPACITOR", "capacitor"),
                           ("INDUCTOR", "inductor"), ("DIODE", "diode"), ("FUSE", "fuse")):
            if library.startswith(lib):
                return guess
        return "other"
    names = {re.sub(r"[_{}~]", "", pin.name.upper()) for pin in comp.pins}
    if (kind == "ic" and 3 <= len(names) and len(comp.pins) <= 6 and not library.startswith("PACKAGE_")
            and all(_BREAKOUT_PIN.fullmatch(n) for n in names) and "GND" in names
            and any(_BREAKOUT_SUPPLY.fullmatch(n) for n in names) and any(_BREAKOUT_SIGNAL.fullmatch(n) for n in names)):
        return "module"  # an SSD1306/MAX30102/HC-SR04 breakout: its regulator and capacitors are on the board
    if (kind == "ic" and len(comp.pins) <= 8 and any(_MODULE_OUT_PIN.fullmatch(n) for n in names)
            and any(_MODULE_IN_PIN.fullmatch(n) and ("+" in n or "-" in n) for n in names)):
        return "module"  # a buck/boost board placed as one part: its own input and output capacitors
    if kind == "resistor" and len({pin.number for pin in comp.pins if pin.number}) >= 4:
        return "resistor_array"  # an R-prefixed array/network (R_Cat16-4, R_Array_Convex): several resistors
    return kind


def terminals(comp: Component) -> dict[str, str]:
    """Distinct pad number -> net (repeated pads such as a tab collapse to one).

    Unnumbered board pads (mechanical/NPTH) are not electrical terminals; schematic pins drawn without a number
    are, each under a made-up key."""
    result: dict[str, str] = {}
    for pin in comp.pins:
        if pin.number:
            result.setdefault(pin.number, pin.net)
        elif pin.undercounted:
            result[f"unnumbered {len(result)}"] = pin.net
    return result


def two_terminal_nets(comp: Component) -> tuple[str, str] | None:
    nets = list(terminals(comp).values())
    if len(nets) != 2 or not all(nets):
        return None
    return nets[0], nets[1]


# Three digits as printed on a chip resistor: an E24 value and the number of zeros. 102 and the like are also E96 values
# in ohms, so those stay ohms.
_SMD_CODE = re.compile(r"(?:1[01235680]|2[0247]|3[0369]|4[37]|5[16]|6[28]|75|82|91)[1-5]")
_E96 = frozenset(round(Decimal(10 ** (k / 96)), 2) for k in range(96))


def parse_resistance(value: str) -> Decimal | None:
    """Ohms from 10k, 4k7, 4.7kΩ, 2,2k, 100R, 4R7, 0R, 0.2mR, 1M, 10 kOhm, "10k 1%"; None if unclear.

    SI prefixes are case-sensitive: m is milli (current sense), M is mega.
    """
    if (named := _KIND_VALUE_SIZE.fullmatch((value or "").strip())) and named.group(1) == "R":
        value = named.group(2)  # library-style 'R-470R-0402'
    # The trailing part ("1%", "/0.1W") may not hide a unit: "10 k" must never read as 10 Ω.
    match = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*(?:([kKmMrRG])(\d*))?\s*(?:(?i:Ω|ohms?)|(?<=[kKmMG])[rR])?"
                         r"(?:(?:[\s_/]|,(?!\d))(?!\s*[kKmMrRGΩ]).*)?", value or "")
    if not match:
        return None
    number, unit, tail = match.groups()
    number = number.replace(",", ".")  # European decimal comma: 2,2k
    if tail and "." in number:
        return None
    if re.fullmatch(r"0\d*[1-9]\d*|603|805", value.strip()):
        return None  # "0603" is the package size, not a resistance (402 Ω exists, 603 and 805 are in no E series)
    amount = Decimal(number + ("." + tail if tail else ""))
    if _SMD_CODE.fullmatch(value.strip()) and amount / 100 not in _E96:
        return Decimal(value.strip()[:2]).scaleb(int(value.strip()[2]))  # "103" as printed on the part: 10 kΩ
    scale = {"k": 3, "K": 3, "M": 6, "G": 9, "m": -3, "r": 0, "R": 0, None: 0}[unit]
    return amount.scaleb(scale)


def _ohms(value: Decimal) -> str:
    if value >= 1_000_000:
        return f"{value / 1_000_000:g} MΩ"
    if value >= 1000:
        return f"{value / 1000:g} kΩ"
    return f"{value:g} Ω"


class _Design:
    """Indexes shared by the checks."""

    def __init__(self, snapshot: DesignSnapshot):
        self.snapshot = snapshot
        self.parts = {comp.reference: comp for comp in snapshot.components}
        self.kind = {comp.reference: part_kind(comp) for comp in snapshot.components}
        self.nodes: dict[str, list[tuple[Component, Pin]]] = defaultdict(list)
        for comp in snapshot.components:
            for pin in comp.pins:
                if pin.net:
                    self.nodes[pin.net].append((comp, pin))
        self.grounds = {net for net in self.nodes if is_ground(net)}
        typed = {pin.net for comp in snapshot.components for pin in comp.pins
                 if pin.net and _base_type(pin) in {"power_in", "power_out"}}
        self.supplies = {net for net in self.nodes
                         if net not in self.grounds and (is_supply_name(net) or net in typed)}

    def of_kind(self, *kinds: str) -> list[Component]:
        return [comp for comp in self.snapshot.components if self.kind[comp.reference] in kinds]

    def refs_on(self, net: str) -> set[str]:
        return {comp.reference for comp, _ in self.nodes.get(net, ())}

    def kinds_on(self, net: str) -> set[str]:
        return {self.kind[ref] for ref in self.refs_on(net)}


def _base_type(pin: Pin) -> str:
    return pin.electrical_type.split("+", 1)[0].strip().lower()


def _pin_text(pin: Pin) -> str:
    return pin.label + (f" ({pin.name})" if pin.name and pin.name != pin.number else "")


def _ground_name(design: _Design) -> str:
    return "GND" if "GND" in design.grounds else sorted(design.grounds)[0]


def _is_return(design: _Design, net: str) -> bool:
    return net in design.grounds or bool(_RETURN.fullmatch(net_label(net)))


# AC mains nets: a capacitor from mains to the low-voltage ground would break isolation (AC-DC modules).
_MAINS = frozenset({"AC", "MAINS", "VAC", "LINE", "NEUTRAL", "110V", "115V", "120V", "220V", "230V", "240V"})


def _supply_pins(design: _Design, ic: Component) -> dict[str, list[Pin]]:
    """Pins of an IC that need decoupling, by net.

    Typed netlists: power_in pins, and a power_out regulator output (VOUT/OUT) on a named rail
    feeding something beyond resistors; other outputs (references, charge pumps, internal LDOs
    such as AXP209 VINT) are not supply inputs. Addressable LEDs also count their VDD pin.
    Pins on a ground/return net, ground-named pins, and
    switch-node/enable/boot/reference/charge-pump/feedback pins typed power never are."""
    typed = any(pin.electrical_type for pin in ic.pins)
    led = _is_addressable(ic)
    result: dict[str, list[Pin]] = defaultdict(list)
    for pin in ic.pins:
        name = re.sub(r"[~{}]", "", pin.name.upper())
        if (not pin.net or pin.net.startswith("unconnected-(") or _is_return(design, pin.net) or pin.no_connect
                or _MAINS.intersection(re.split(r"[^A-Z0-9]+", pin.net.upper()))
                or _GROUND.fullmatch(name)
                or any(_NOT_SUPPLY_TOKEN.fullmatch(token) for token in re.split(r"[^A-Z0-9]+", name))):
            continue
        if not typed:
            wanted = is_supply_name(pin.net)
        elif _base_type(pin) == "power_out":
            wanted = bool(_OUT_PIN.fullmatch(name)) and is_supply_name(pin.net) and any(
                design.kind[comp.reference] != "resistor" for comp, _ in design.nodes[pin.net] if comp is not ic)
        else:
            wanted = _base_type(pin) == "power_in" or (led and bool(_LED_VDD_PIN.fullmatch(name)))
        if wanted:
            result[pin.net].append(pin)
    return result


def _series_link(design: _Design, comp: Component, max_ohms: int = 1) -> bool:
    """Fuse, ferrite bead or ≤1 Ω resistor: the rail continues through it for decoupling."""
    kind = design.kind[comp.reference]
    if kind == "resistor":
        ohms = parse_resistance(comp.value)
        return ohms is not None and ohms <= max_ohms
    return kind in {"fuse", "ferrite"} or (kind == "inductor" and bool(_FERRITE.search(
        f"{comp.footprint} {comp.value}".upper())))


def _decoupled(design: _Design, net: str, cap_ends: dict[str, set[str]], returns: set[str]) -> bool:
    """A capacitor from net (or one fuse/ferrite/≤1 Ω/jumper hop away) to ground or a return net.
    A jumper (JP/SJ/JMP, any number of positions) selects or links the rail, so a cap on any of its
    other nets serves the pin."""
    if cap_ends.get(net, set()) & returns:
        return True
    for comp, _ in design.nodes[net]:
        if design.kind[comp.reference] == "jumper" or re.match(r"JMP\d", comp.reference.upper()):
            if any(cap_ends.get(other, set()) & returns for other in set(comp.nets) - {net}):
                return True
            continue
        nets = two_terminal_nets(comp)
        if nets and net in nets and _series_link(design, comp):
            other = nets[1] if nets[0] == net else nets[0]
            if cap_ends.get(other, set()) & returns:
                return True
    return False


_MAIN_SUPPLY_PIN = re.compile(r"V\+|VCC\d*|VDD\d*")


def _not_a_rail(design: _Design, ic: Component, net: str, pins: list[Pin]) -> bool:
    """Battery terminals need no decoupling, nor pins whose only other connection is one resistor
    that is ≥1 kΩ (a bias/set pin such as AXP209 VINT, nothing can be powered through it) or
    goes to ground/return (a pin strapped off, e.g. an eFuse supply never programmed)."""
    others = [comp for comp, _ in design.nodes[net] if comp is not ic]
    if any(design.kind[comp.reference] == "battery" for comp in others):
        return True
    if len({comp.reference for comp in others}) != 1 or design.kind[others[0].reference] != "resistor":
        return False
    nets, ohms = two_terminal_nets(others[0]), parse_resistance(others[0].value)
    if not nets or ohms is None:
        return False
    # A main supply pin (V+/VCC/VDD) on a net with nothing but a bias resistor is an incomplete rail, not a set pin.
    main = any(_MAIN_SUPPLY_PIN.fullmatch(pin.name.upper()) for pin in pins)
    return (ohms >= 1000 and not main) or any(_is_return(design, n) for n in nets)


# Modules and dev boards carry their own decoupling; the caps beside them are bulk/board caps, not pin bypass.
_BUILT_IN_DECOUPLING = re.compile(
    r"ESP32[\w-]*-(?:MINI|WROOM|WROVER)|ESP-WROOM|ESP8266MOD|(?<![A-Z])PICO(?![A-Z])|RP2040.?ZERO|XIAO|TEENSY|NODEMCU|WEMOS")
# Display modules (an LCD/TFT board on a header carries its own regulator and caps); IC sockets hold a target chip.
_DISPLAY_MODULE = re.compile(r"(?<![A-Z])(?:LCD|TFT)(?![A-Z])")
# Regulator, charger and LDO families whose pins an untyped netlist does not show as power_out.
_REGULATOR_PART = re.compile(r"(?<!\d)(?:78|79)[LMS]?\d\d(?!\d)|1117|LM317|BQ2\d{4}|TP40\d\d|MCP73\d+|LDO")
_SOURCE_PIN = re.compile(r"[+-]?(?:V?OUT|VO|V?BAT|SW|LX|SYS)\d*[+-]?")  # output, charger battery or switch node
# DC-DC converter modules often drawn with a pin-header symbol.
_DCDC_MODULE = re.compile(r"MP1584|LM2596|LM2577|XL[46]0\d\d|MT3608|MINI.?360|DC.?DC|BUCK|BOOST|STEP.?(?:DOWN|UP)")
# Single-gate logic and reset supervisors draw microamps; a far bypass cap is harmless (decoupling.missing still applies).
_LOW_CURRENT_PART = re.compile(
    r"74[A-Z]{0,5}1G\d|NC7S[A-Z]?\d|MAX8(?:09|1[012])(?!\d)|APX80[39]|TPS38\d\d|STM8(?:0\d|1\d)(?!\d)|MCP1\d\d(?!\d)|"
    # Nano-power timers, ideal-diode controllers and small load switches (6 pins or fewer, microamps)
    r"TPL5[01]\d0|LTC441[2-3]|TPS229\d\d")
REGULATOR_MAX_PINS = 12  # larger parts with a power_out pin (motor drivers, PMICs) also have signal pins to decouple


_AMP_INPUT_PIN = re.compile(r"[+-]|[+-]IN[A-D]?|IN[A-D]?[+-]")


def _is_linear_amp(ic: Component) -> bool:
    """Op-amps, comparators and audio amps (an input pin named +/-/IN+/IN-): low-frequency analog
    parts work with a bypass cap a few cm away on the rail, so only a missing cap is reported."""
    return any(_AMP_INPUT_PIN.fullmatch(re.sub(r"[~{}\s]", "", pin.name.upper())) for pin in ic.pins)


# Parts drawing microamps whatever their pin count: fuel gauges, power-path controllers (not EEPROMs: writes draw mA).
_MICROAMP_PART = re.compile(r"MAX1704\d|LTC441[12]|TPL50\d\d|BME280|BMP280|BMP3\d\d|AHT[12]\d|SHT[34]\d|HDC10\d\d")


def _r6_low_current(ic: Component) -> bool:
    value = ic.value.upper()
    return (len(terminals(ic)) <= 6 and bool(_LOW_CURRENT_PART.search(value))) or bool(_MICROAMP_PART.search(value))


def _is_regulator(ic: Component) -> bool:
    """A regulator, LDO or charger (small IC sourcing power, or a known family): its caps are the
    input/output caps the datasheet asks for, placed per its reference layout. Power switches
    and ideal diodes are not (they stay checked)."""
    text = f"{ic.value} {ic.footprint}".upper()
    if _PROTECTING_IC.search(text):
        return False
    return bool(_REGULATOR_PART.search(text)) or (len(terminals(ic)) <= REGULATOR_MAX_PINS and any(
        _base_type(pin) == "power_out" and pin.net and _SOURCE_PIN.fullmatch(re.sub(r"[~{}_]", "", pin.name.upper()))
        for pin in ic.pins))


# Slow, low-current parts: RTCs, 1-2 gate logic, optocouplers, I/O expanders. Their
# edges are slow and their supply current small, so a bypass cap a centimetre away still works; beyond
# that (often the only cap is at the regulator) it is reported as for any other part.
_SLOW_PART = re.compile(
    # Not CAN/RS-485 transceivers: their drivers switch tens of mA onto the bus with fast edges.
    r"DS1[23]\d\d|DS32\d\d|PCF85\d\d|PCF2129|RV-?(?:3028|8803|3032)|MCP79\d{3}|M41T\d\d|"
    r"74[A-Z]{0,5}[12]G\d|NC7S[A-Z]?\d|H11L\d|6N13[5-9]|PC817|TLP\d{3}|MCP230\d\d|PCF857\d|PCA95[3-7]\d|"
    r"(?:AT|CAT|M|BR)?24(?:C|LC|AA|FC)\d|"   # I2C EEPROMs
    r"^(?:N?AND|N?OR|XN?OR|INV|NOT|BUF)\d?$")  # a generic single gate
SLOW_PART_NEAR_MM = 12.0
MODULE_NEAR_MM = 12.0   # modules with built-in decoupling and regulators: the nearest capacitor may be farther
# eFuses and load switches (not USB current-limit switches, which want an output capacitor).
_LOAD_SWITCH = re.compile(r"TPS259\d\d|TPS22\d{3}|MIC94\d{2,3}|SIP32\d{3}|E-?FUSE|LOAD.?SWITCH|"
                          r"LM66[12]00|MAX4020\d|IDEAL.?DIODE")   # ideal-diode switches behave the same way
# Surge stoppers / overvoltage controllers: their datasheets keep capacitors off the raw input on purpose.
# Surge stoppers and hot-swap controllers: the typical application keeps bulk capacitance off the input (inrush).
_SURGE_STOPPER = re.compile(r"LTC436[0-9]|LTC4380|LT4363|MAX1690\d|TPS2660\d|LTC42(?:1[0-9]|2[0-2])")
RAIL_NEAR_MM = 3.0  # "beside the pin" when judging whether a shared rail is well decoupled
RAIL_BULK_F = Decimal("4.7e-6")


def _well_decoupled_rail(design: _Design, net: str, caps: list[Component]) -> bool:
    """Several ICs share the rail and it is decoupled as a whole: at least two capacitors within
    RAIL_NEAR_MM of some IC pin on it, plus a bulk capacitor (≥4.7 µF) anywhere on it. A farther
    capacitor then only adds to a rail that is already bypassed, so it is not judged per IC."""
    pins = [pin.position_mm for comp, pin in design.nodes[net]
            if design.kind[comp.reference] == "ic" and pin.position_mm]
    near = sum(1 for cap in caps if any(
        dist(a, pad.position_mm) <= RAIL_NEAR_MM for pad in cap.pins if pad.net == net and pad.position_mm
        for a in pins))
    bulk = any((parsed := parse_value(cap.value, "capacitor")) and parsed.value >= RAIL_BULK_F for cap in caps)
    return near >= 2 and bulk


def _rc_filtered(design: _Design, net: str) -> bool:
    """The pin's net exists to be fed through a single 1 Ω–1 kΩ series resistor with the capacitors
    on it: an RC supply filter, whose capacitor belongs to the filter."""
    others = [comp for comp, _ in design.nodes[net] if design.kind[comp.reference] not in {"ic", "capacitor"}]
    if len({comp.reference for comp in others}) != 1 or design.kind[others[0].reference] != "resistor":
        return False
    ohms = parse_resistance(others[0].value)
    return ohms is not None and 1 < ohms <= 1000


def _sparse_decoupling(design: _Design, caps: dict[str, list[Component]]) -> list[Finding]:
    """An IC whose supply pins on one rail form three or more separate groups (pins within 3 mm count as one),
    where fewer than half the groups have a capacitor within 5 mm: one or two caps shared by a dozen supply pins.
    Needs placed pins (an audit with PCB positions)."""
    findings: list[Finding] = []
    sparse: dict[str, list] = defaultdict(list)
    for ic in design.of_kind("ic"):
        if ic.dnp:
            continue
        by_net: dict[str, list] = defaultdict(list)
        for pin in ic.pins:
            if pin.position_mm and pin.net in design.supplies and pin.net not in design.grounds:
                by_net[pin.net].append(pin.position_mm)
        for net, points in sorted(by_net.items()):
            groups: list[list] = []
            for point in points:
                hit = [g for g in groups if any(dist(point, q) <= 3.0 for q in g)]
                groups = [g for g in groups if g not in hit] + [[point] + [q for g in hit for q in g]]
            if len(groups) < 3:
                continue
            cap_points = [pin.position_mm for cap in caps.get(net, ()) for pin in cap.pins
                          if pin.net == net and pin.position_mm]
            served = sum(1 for g in groups if any(dist(a, b) <= DECOUPLING_NEAR_MM for a in g for b in cap_points))
            if served * 2 < len(groups):
                sparse[net].append((ic, len(points), len(groups), served))
    for net, rows in sorted(sparse.items()):   # one finding per rail: the same layout habit on every IC
        refs = tuple(ic.reference for ic, *_ in rows)
        shown = "; ".join(f"{ic.reference} ({ic.value}) {pins} pins in {groups} groups, {served} with a capacitor"
                          for ic, pins, groups, served in rows[:4])
        findings.append(Finding(
            "decoupling.far", Severity.WARNING,
            f"{', '.join(refs[:4])}{', ...' if len(refs) > 4 else ''}: most {net} supply-pin groups have no capacitor nearby",
            refs, (net,), f"{shown}{'; ...' if len(rows) > 4 else ''}: fewer than half of the separate {net} pin "
            f"groups have a capacitor within {DECOUPLING_NEAR_MM:g} mm, so the rest are decoupled from afar.",
            f"Place a 100 nF next to each {net} pin group (the datasheet's reference layout), with a short path to ground."))
    return findings


def check_decoupling(snapshot: DesignSnapshot) -> list[Finding]:
    """IC supply pins with no capacitor from that net to ground; far caps (placed boards)."""
    design = _Design(snapshot)
    if not design.grounds:
        return []
    caps: dict[str, list[Component]] = defaultdict(list)
    for cap in design.of_kind("capacitor"):
        nets = two_terminal_nets(cap)
        if nets:
            a, b = nets
            if a in design.grounds and b not in design.grounds:
                caps[b].append(cap)
            elif b in design.grounds and a not in design.grounds:
                caps[a].append(cap)
    cap_ends: dict[str, set[str]] = defaultdict(set)  # net -> nets at the other end of a capacitor
    for cap in design.of_kind("capacitor"):
        nets = two_terminal_nets(cap)
        if nets and nets[0] != nets[1]:
            cap_ends[nets[0]].add(nets[1])
            cap_ends[nets[1]].add(nets[0])
    missing: dict[str, list[tuple[Component, list[Pin]]]] = defaultdict(list)
    far_leds: dict[str, list[tuple[Component, str, float]]] = defaultdict(list)  # one finding per rail
    base_returns = design.grounds | {net for net in design.nodes if _is_return(design, net)}
    findings = []
    for ic in design.of_kind("ic"):
        if _not_built(ic):
            continue  # unfitted, or a symbol kept off the board: nothing to decouple on the built board
        supply_pins = _supply_pins(design, ic)
        # 1-Wire sensors, references and supervisors in TO-92/SOT-23-3 draw microamps and need no bypass;
        # a 3-pin regulator still does (input/output caps).
        tiny = len(terminals(ic)) <= 3 and not _is_regulator(ic)
        far_ok = (bool(_BUILT_IN_DECOUPLING.search(f"{ic.value} {ic.footprint}".upper())) or "SOCKET" in ic.footprint.upper()
                  or bool(_DISPLAY_MODULE.search(ic.value.upper()))) or _is_regulator(ic) or _r6_low_current(ic) or _is_linear_amp(ic) or bool(_PAIR_ESD.search(ic.value))
        # A capacitor to any of the IC's own power/ground pin nets also decouples: stacked
        # domains (cap to the neighbouring rail), protection ICs on a local ground (DW01 B-).
        returns = base_returns | {pin.net for pin in ic.pins if pin.net and (
            _base_type(pin) in {"power_in", "power_out"} or _GROUND.fullmatch(pin.name.upper()))}
        for net, pins in sorted(supply_pins.items()):
            if not caps.get(net):
                if tiny or _SURGE_STOPPER.search(ic.value.upper()) or (_LOAD_SWITCH.search(ic.value.upper()) and all(
                        _OUT_PIN.fullmatch(_plain_pin(pin.name)) for pin in pins)):
                    continue  # an eFuse/load-switch output: the load's capacitors, none required at the switch
                if not _decoupled(design, net, cap_ends, returns - {net}) and not _not_a_rail(design, ic, net, pins):
                    missing[net].append((ic, pins))
                continue
            # Every pad of the IC on this net counts (SOT-223 tab, repeated supply pads): the nearest one rules.
            points = [pin.position_mm for pin in ic.pins if pin.net == net and pin.position_mm]
            # Modules with their own decoupling and regulators still want a capacitor within MODULE_NEAR_MM;
            # op-amps, low-current parts, ESD arrays, displays and sockets are not judged on distance.
            remote_only = bool(_BUILT_IN_DECOUPLING.search(f"{ic.value} {ic.footprint}".upper())) or _is_regulator(ic)
            if not points or (far_ok and not remote_only and not _is_addressable(ic)):
                continue
            distances = []
            for cap in caps[net]:
                cap_points = [pin.position_mm for pin in cap.pins
                              if pin.net == net and pin.position_mm] or (
                              [cap.position_mm] if cap.position_mm else [])
                distances += [(dist(a, b), cap.reference) for a in points for b in cap_points]
            if distances:
                nearest, ref = min(distances)
                limit = SLOW_PART_NEAR_MM if _SLOW_PART.search(ic.value.upper()) else DECOUPLING_NEAR_MM
                if far_ok and not _is_addressable(ic):
                    limit = MODULE_NEAR_MM
                if nearest > DECOUPLING_NEAR_MM and _is_addressable(ic):
                    far_leds[net].append((ic, ref, nearest))
                elif nearest > limit and not (
                        _rc_filtered(design, net) or _well_decoupled_rail(design, net, caps[net])):
                    findings.append(Finding(
                        "decoupling.far", Severity.WARNING,
                        f"{ic.reference}'s nearest {net} capacitor ({ref}) is {nearest:.1f} mm away",
                        (ic.reference, ref), (net,),
                        f"{ic.reference} {', '.join(_pin_text(pin) for pin in pins)} on {net}; "
                        f"closest capacitor to ground is {ref} at {nearest:.1f} mm (pad to pad, "
                        "current placement).",
                        f"Move {ref} (or add a 100 nF) within ~{DECOUPLING_NEAR_MM:g} mm of "
                        f"{ic.reference} {_pin_text(pins[0])}, with a short path to ground."))
    findings += _sparse_decoupling(design, caps)
    ground = _ground_name(design)
    for net, rows in sorted(far_leds.items()):
        refs = tuple(ic.reference for ic, _, _ in rows)
        worst = max(rows, key=lambda row: row[2])
        findings.append(Finding(
            "decoupling.far", Severity.WARNING,
            f"{', '.join(refs)}: no {net} capacitor within {DECOUPLING_NEAR_MM:g} mm", refs, (net,),
            f"Addressable LEDs {', '.join(refs)} on {net}; the farthest, {worst[0].reference}, is "
            f"{worst[2]:.1f} mm from its closest capacitor to ground ({worst[1]}) in the current placement.",
            f"Place a 100 nF from {net} to ground within ~{DECOUPLING_NEAR_MM:g} mm of each LED's supply pin."))
    for net, rows in sorted(missing.items()):
        refs = tuple(ic.reference for ic, _ in rows)
        who = refs[0] + " has" if len(refs) == 1 else ", ".join(refs) + " have"
        evidence = "; ".join(f"{ic.reference} {', '.join(_pin_text(pin) for pin in pins)}"
                             for ic, pins in rows)
        findings.append(Finding(
            "decoupling.missing", Severity.ERROR,
            f"{who} no decoupling capacitor on {net}", refs, (net,),
            f"{evidence} on {net}; no capacitor connects {net} to {ground}.",
            f"Add a capacitor from {net} to {ground} next to each supply pin: 100 nF for logic "
            "ICs; regulators need the datasheet value (often 1–10 µF).",
            PASSIVE_USD * len(refs)))
    return findings + _espressif_module_far(design, caps)


# Espressif's module hardware-design guidelines place the 10 uF + 100 nF at the module's 3V3 pin; the module's
# internal decoupling does not cover a long supply trace. Development boards (DevKitC, D1 mini) are not matched.
_ESPRESSIF_MODULE = re.compile(r"ESP32(?:-[A-Z]\d)?-(?:WROOM|WROVER|MINI)|ESP-(?:12[EFS]?|07S?|WROOM)")


def _espressif_module_far(design: _Design, caps: dict[str, list[Component]]) -> list[Finding]:
    findings = []
    for module in design.of_kind("module"):
        if module.dnp or not _ESPRESSIF_MODULE.search(module.value.upper()):
            continue
        for net, pins in sorted(_supply_pins(design, module).items()):
            points = [pin.position_mm for pin in module.pins if pin.net == net and pin.position_mm]
            distances = [(dist(a, pad.position_mm), cap.reference) for cap in caps.get(net, ())
                         for pad in cap.pins if pad.net == net and pad.position_mm for a in points]
            if not distances:
                continue
            nearest, ref = min(distances)
            if nearest <= MODULE_NEAR_MM or _rc_filtered(design, net) or _well_decoupled_rail(design, net, caps[net]):
                continue
            findings.append(Finding(
                "decoupling.far", Severity.WARNING,
                f"{module.reference}'s nearest {net} capacitor ({ref}) is {nearest:.1f} mm away",
                (module.reference, ref), (net,),
                f"{module.reference} ({module.value}) {', '.join(_pin_text(pin) for pin in pins)} on {net}; the closest "
                f"capacitor to ground is {ref} at {nearest:.1f} mm (pad to pad, current placement). Espressif's "
                "module design guidelines place the supply capacitors at the module's 3V3 pin to absorb the radio's "
                "current bursts.",
                f"Place a 10 uF and a 100 nF from {net} to ground next to {module.reference} "
                f"{_pin_text(pins[0])}, with a short path to ground."))
    return findings


_OLED_MODULE = re.compile(r"^(?!.*(?:FPC|FFC|FLEX|COG|QFN|QFP|SOIC|TSSOP|BGA|WLCSP|DIE)).*"
                          r"(?:OLED|SSD13\d\d|SH11\d\d|128\s*X\s*(?:32|64))", re.S)
# Documented on-module I2C pull-ups the netlist cannot show: (part pattern, pin pattern, ohms, logic V).
# Raspberry Pi CM4/CM5 and the 40-pin Pi header pull GPIO2/GPIO3 (header pins 3/5) to 3.3 V via 1.8 kΩ.
KNOWN_MODULE_PULLUPS = (
    (re.compile(r"CM[45]|COMPUTE\s*MODULE|RASPBERRY|\bRPI"), re.compile(r"(?:.*\W)?GPIO[23](?:\W.*)?"),
     Decimal(1800), Decimal("3.3")),
    # TI TXS01xx I2C translators: 10 kΩ pull-ups on every A and B port (datasheet: no external ones needed).
    (re.compile(r"TXS01\d\d"), re.compile(r"[AB]\d"), Decimal(10000), Decimal("3.3")),
    # I2C OLED/display modules (0.96" 128x64, SSD1306/SH1106 breakouts) carry 4.7-10 kΩ pull-ups on SDA/SCL.
    # Only the module: a bare panel on an FPC/COG footprint or a controller IC package has none.
    (_OLED_MODULE, re.compile(r".*"), Decimal(10000), Decimal("3.3")),
)
I2C_SINK_MAX_A = Decimal("0.003")  # I2C sink limit; checked as V/R (ignores VOL: conservative)


def _module_pullups(design: _Design, net: str) -> list[tuple[Component, Decimal, Decimal]]:
    found = []
    for comp, pin in design.nodes[net]:
        text = f"{comp.value} {comp.footprint}".upper()
        for part_re, pin_re, ohms, volts in KNOWN_MODULE_PULLUPS:
            header_pin = design.kind[comp.reference] == "connector" and pin.number in {"3", "5"} and not pin.name
            if part_re.search(text) and (pin_re.fullmatch(pin.name.upper()) or header_pin):
                found.append((comp, ohms, volts))
    return found


def _combined_pullup(net: str, board: list, built_in: list) -> list[Finding]:
    ohms = [o for _, _, o in board] + [o for _, o, _ in built_in]
    combined = 1 / sum(1 / o for o in ohms)
    volts = max(v for _, _, v in built_in)
    sink = volts / combined
    if sink <= I2C_SINK_MAX_A:
        return []
    refs = tuple(c.reference for c, _, _ in board) + tuple(c.reference for c, _, _ in built_in)
    mods = ", ".join(f"{c.reference} ({_ohms(o)} on-module)" for c, o, _ in built_in)
    return [Finding(
        "i2c.pullup.combined", Severity.WARNING,
        f"{net} pull-ups total ≈ {_ohms(combined.quantize(Decimal('1')))} with the module's own",
        refs, (net,),
        f"{', '.join(f'{c.reference} {c.value}' for c, _, _ in board)} in parallel with {mods}: "
        f"≈ {_ohms(combined.quantize(Decimal('1')))}, {sink * 1000:.1f} mA to pull low at {volts:g} V "
        "(I2C devices only guarantee 3 mA).",
        f"Remove {board[0][0].reference} (the module already pulls the line up) or raise it to ≥10 kΩ.")]


_SUPPLY_PIN = re.compile(r"[AD]?V(?:DD|CC|IO)[\w@]*")


def _is_rail(design: _Design, net: str) -> bool:
    """A named supply, or a net that feeds an IC's VDD/VCC pin (a rail with an unconventional name)."""
    return net in design.supplies or (net not in design.grounds and any(
        design.kind[comp.reference] == "ic" and _SUPPLY_PIN.fullmatch(pin.name.upper())
        for comp, pin in design.nodes[net]))


def _pair_pullup_rail(design: _Design, net: str, other: str) -> bool:
    """A resistor from the partner I2C line (SDA for SCL and back) also ends on `other`: two resistors
    from SDA and SCL to one non-ground net are a pull-up pair, whatever that rail is called (e.g. a
    sensor supply switched by a transistor)."""
    line = i2c_line(net)
    if other in design.grounds or _is_return(design, other):
        return False
    for comp, _ in design.nodes[other]:
        nets = two_terminal_nets(comp) if design.kind[comp.reference] == "resistor" else None
        ohms = parse_resistance(comp.value) if nets else None
        if nets and other in nets and ohms is not None and ohms >= 100:  # a 0 Ω link routes, it does not pull up
            far = nets[1] if nets[0] == other else nets[0]
            if far != net and i2c_line(far) not in {None, line}:
                return True
    return False


def _breakout(design: _Design, ref: str) -> bool:
    """A pin header that exposes many other signals (not a dedicated I2C connector)."""
    comp = design.parts[ref]
    others = {pin.net for pin in comp.pins if net_label(pin.net) and pin.net not in design.grounds
              and pin.net not in design.supplies and not i2c_line(pin.net)}
    return design.kind[ref] == "connector" and len(others) >= 4


def _pulled_up_nearby(design: _Design, net: str, line: str) -> bool:
    """Is the bus pulled up on a net joined to this one by a ≤1 kΩ series resistor or by a small
    switch/translator IC with pins on another net of the same I2C line (SN74LVC1G3157, TXS-style)?"""
    seen, todo = {net}, [net]
    while todo:
        for comp, _ in design.nodes[todo.pop()]:
            nets = two_terminal_nets(comp) if design.kind[comp.reference] == "resistor" else None
            if nets and _series_link(design, comp, 1000):
                joined = list(nets)
            elif design.kind[comp.reference] == "ic" and len(terminals(comp)) <= 8:
                joined = [n for n in terminals(comp).values() if i2c_line(n) == line]
            else:
                continue
            for other in joined:
                if (other not in seen and other not in design.supplies and other not in design.grounds
                        and i2c_line(other) in {None, line}):  # never hop onto the other bus line
                    seen.add(other)
                    todo.append(other)
    for other in seen - {net}:
        for comp, _ in design.nodes[other]:
            nets = two_terminal_nets(comp) if design.kind[comp.reference] == "resistor" else None
            if nets and other in nets and _is_rail(design, nets[1] if nets[0] == other else nets[0]):
                return True
        if _module_pullups(design, other):
            return True
    return False


# SPI signal names: a device with several of them connected is on an SPI bus, whatever its data pins are called.
_SPI_PIN = re.compile(r"N?CS\d?|CSB|NSS|N?DC|DCX?|RS|RESX?|N?RST|RESET|MOSI|MISO|SCLK|SCK")
_SPI_NET_TOKENS = {"SCLK", "SCK", "MOSI", "MISO"}
# MCU-like pins (GPIO.3, IO12, PB4, GP22); an IC with several is a likely I2C master.
_MASTER_PIN = re.compile(r"(?:GPIO|GP|IO)[._]?\d+|P[A-K]\d{1,2}|P\d{1,2}[._]\d{1,2}", re.IGNORECASE)


def _spi_bus(design: _Design, net: str) -> bool:
    """SDA/SCL named nets that are SPI data/clock: the net name also carries an SPI signal (SDA_SCLK,
    SCL_MOSI: a jumper-selectable display line), or a device on it has two or more other SPI-named pins
    wired to signal nets (display CS + DC/RS + RES). Pins tied to a rail/ground (a CSB strap) do not count."""
    if set(re.split(r"[^A-Z0-9]+", net_label(net))) & _SPI_NET_TOKENS:
        return True
    for comp, _ in design.nodes[net]:
        spi = {re.sub(r"[^A-Z0-9]", "", pin.name.upper()) for pin in comp.pins
               if pin.net and not pin.no_connect and not i2c_line(pin.net) and pin.net not in design.grounds
               and pin.net not in design.supplies and len(design.nodes[pin.net]) > 1
               and _SPI_PIN.fullmatch(re.sub(r"[^A-Z0-9]", "", pin.name.upper()))}
        if len(spi) >= 2:
            return True
    return False


def _mcu_like(design: _Design, comp: Component) -> bool:
    """A module, or an IC with several GPIO-named pins: it can be the bus master."""
    return design.kind[comp.reference] == "module" or (design.kind[comp.reference] == "ic" and sum(
        1 for pin in comp.pins if any(_MASTER_PIN.fullmatch(token) for token in re.split(r"[/\s,\\]+", pin.name))) >= 4)


def _jumper_hops(design: _Design, net: str) -> list[tuple[Component, str]]:
    """(solder jumper, net on its other side) for every two-pin jumper on net."""
    hops = []
    for comp, _ in design.nodes[net]:
        nets = two_terminal_nets(comp) if design.kind[comp.reference] == "jumper" else None
        if nets and net in nets:
            hops.append((comp, nets[1] if nets[0] == net else nets[0]))
    return hops


def _jumpered_pullups(design: _Design, net: str) -> list[tuple[Component, str, Component]]:
    """Resistors from a rail that reach the bus only through one jumper: (resistor, rail, jumper), for
    bus -> resistor -> jumper -> rail and bus -> jumper -> resistor -> rail. 0 Ω links are no pull-up."""
    found = []
    for start, link in [(net, None)] + [(far, jp) for jp, far in _jumper_hops(design, net)]:
        for comp, _ in design.nodes[start]:
            nets = two_terminal_nets(comp) if design.kind[comp.reference] == "resistor" else None
            if not nets or start not in nets or parse_resistance(comp.value) == 0:
                continue
            other = nets[1] if nets[0] == start else nets[0]
            if link is not None and _is_rail(design, other):
                found.append((comp, other, link))
            elif link is None:
                found += [(comp, far, jp) for jp, far in _jumper_hops(design, other) if _is_rail(design, far)]
    return found


def _switched_pullup_rail(design: _Design, net: str, real) -> tuple[str, str, str, tuple[str, ...]] | None:
    """(rail, source, switch, always-on ICs) when every pull-up goes to one rail that a transistor switches from
    another rail, and an IC on the bus is powered from that other rail instead."""
    rails = {rail for _, rail, _ in real}
    if len(rails) != 1:
        return None
    rail = next(iter(rails))
    for switch, _ in design.nodes.get(rail, ()):
        if design.kind[switch.reference] != "transistor":
            continue
        sources = {pin.net for pin in switch.pins if pin.net != rail and _is_rail(design, pin.net)
                   and pin.net not in design.grounds}
        for source in sorted(sources):
            # The bus master staying on is the usual low-power design (sensor and its pull-ups switched off together).
            always_on = tuple(sorted(comp.reference for comp, _ in design.nodes[net] if design.kind[comp.reference] == "ic"
                                     and not _mcu_like(design, comp)
                                     and any(_base_type(p) == "power_in" and p.net == source for p in comp.pins)
                                     and not any(p.net == rail for p in comp.pins)))
            if always_on:
                return rail, source, switch.reference, always_on
    return None


def check_i2c_pullups(snapshot: DesignSnapshot) -> list[Finding]:
    """SDA/SCL lines: missing, redundant, mixed-rail, 0 Ω or out-of-range pull-ups."""
    design = _Design(snapshot)
    findings, reported_switch = [], set()
    for net in sorted(design.nodes):
        line = i2c_line(net)
        if line is None or "resistor_array" in design.kinds_on(net):
            continue
        if "ic" not in design.kinds_on(net) or len(design.nodes[net]) < 2:
            continue  # connector pass-through or dangling: nothing to judge
        pullups: list[tuple[Component, str, Decimal | None]] = []
        for comp, _ in design.nodes[net]:
            nets = two_terminal_nets(comp) if design.kind[comp.reference] == "resistor" else None
            if not nets or net not in nets:
                continue
            other = nets[1] if nets[0] == net else nets[0]
            if _is_rail(design, other) or _pair_pullup_rail(design, net, other):
                pullups.append((comp, other, parse_resistance(comp.value)))
        zero = [row for row in pullups if row[2] == 0]
        for comp, rail, _ in zero:
            findings.append(Finding(
                "i2c.pullup.zero_ohm", Severity.ERROR,
                f"{comp.reference} (0 Ω) ties {net} straight to {rail}", (comp.reference,), (net, rail),
                f"{comp.reference} value '{comp.value}' connects {line} line {net} to {rail}; "
                "the bus can never be pulled low.",
                f"Change {comp.reference} to a pull-up value, e.g. 4.7 kΩ (100 kHz) or 2.2 kΩ (400 kHz)."))
        real = [row for row in pullups if row[2] != 0]
        # ESD/TVS arrays with a U reference sit on the bus but are not I2C devices.
        devices = sorted(ref for ref in design.refs_on(net) if design.kind[ref] == "ic"
                         and not _PROTECTION_VALUE.search(f"{design.parts[ref].value} {design.parts[ref].footprint}".upper()))
        built_in = _module_pullups(design, net)
        if built_in and real and all(ohms for _, _, ohms in real):
            findings += _combined_pullup(net, real, built_in)
        if not pullups and not built_in:
            if not devices:
                continue  # only protection parts and connectors on the line
            if _spi_bus(design, net):
                continue  # SDA/SCL pins of an SPI display: no pull-ups needed
            if _jumpered_pullups(design, net):
                continue  # pull-ups fitted behind a jumper: left open on purpose when the host provides them
            offboard = sorted(ref for ref in design.refs_on(net) if design.kind[ref] in {"connector", "module"})
            # A controller here (an IC driving the line from a GPIO-named pin) owns the bus, so
            # its pull-ups belong on this board even if the bus also leaves it.
            master_here = any(design.kind[comp.reference] == "ic" and any(
                _GPIO_PIN.fullmatch(token) for token in re.split(r"[/\s,]+", pin.name))
                for comp, pin in design.nodes[net])
            if offboard and not master_here and not any(_mcu_like(design, comp) for comp, _ in design.nodes[net]):
                continue  # no master on this board and the bus leaves through a connector: the host board pulls it up
            if master_here and len(devices) == 1 and offboard and all(_breakout(design, ref) for ref in offboard):
                continue  # only the controller is here and the bus goes to a general pin header: slaves and pull-ups are off-board
            if _pulled_up_nearby(design, net, line):
                continue
            if offboard and not master_here:
                findings.append(Finding(
                    "i2c.pullup.missing", Severity.INFO, f"{net} has no pull-up on this board (expected off-board?)",
                    tuple(devices), (net,),
                    f"{line} line {net} connects {', '.join(devices)} and leaves the board via "
                    f"{', '.join(offboard)}; no resistor here ties it to a supply.",
                    f"Fine if the board on the other side of {offboard[0]} pulls the bus up; otherwise add "
                    "4.7 kΩ (100 kHz) or 2.2 kΩ (400 kHz) to the bus supply."))
                continue
            findings.append(Finding(
                "i2c.pullup.missing", Severity.WARNING, f"{net} has no pull-up resistor",
                tuple(devices), (net,),
                f"{line} line {net} connects {', '.join(devices)} on this board; no resistor ties it to a supply.",
                f"Add one pull-up from {net} to the bus supply, e.g. 4.7 kΩ (100 kHz) or 2.2 kΩ (400 kHz). "
                "MCU internal pull-ups (~20–50 kΩ) only suit short, slow (≤100 kHz) buses.", PASSIVE_USD))
            continue
        if (switched := _switched_pullup_rail(design, net, real)) and switched[:2] not in reported_switch:
            reported_switch.add(switched[:2])
            rail, source, switch, always_on = switched
            findings.append(Finding(
                "i2c.pullup.mixed_rails", Severity.WARNING,
                f"I2C pull-ups go to switched rail {rail}, but {', '.join(always_on)} {'stays' if len(always_on) == 1 else 'stay'} "
                f"powered from {source}",
                (*sorted(comp.reference for comp, _, _ in real), switch, *always_on), (net, rail, source),
                f"{', '.join(comp.reference for comp, _, _ in real)} pull {line} up to {rail}, which {switch} switches "
                f"from {source}; {', '.join(always_on)} on the same bus run from {source}. With {rail} off the bus has "
                "no pull-ups (and parts on the dead rail can clamp it low), so the always-on parts cannot talk.",
                f"Pull the bus up to {source} (the rail every bus device shares when powered), or put the unswitched "
                "parts on their own bus."))
        for comp, rail, ohms in real:
            if ohms is not None and (ohms < 1000 or ohms > 100_000):
                findings.append(Finding(
                    "i2c.pullup.value", Severity.WARNING,
                    f"{comp.reference} pull-up on {net} is {_ohms(ohms)}", (comp.reference,), (net,),
                    f"{comp.reference} '{comp.value}' from {net} to {rail}; typical I2C pull-ups are "
                    "1–10 kΩ (below ~1 kΩ exceeds the 3 mA sink limit, above 100 kΩ is too slow).",
                    f"Use 2.2–4.7 kΩ for {comp.reference} unless the datasheet says otherwise."))
        if len(real) < 2:
            continue
        rails = sorted({rail for _, rail, _ in real})
        refs = tuple(sorted(comp.reference for comp, _, _ in real))
        described = ", ".join(f"{comp.reference} {comp.value} to {rail}" for comp, rail, _ in real)
        if len(rails) > 1:
            findings.append(Finding(
                "i2c.pullup.mixed_rails", Severity.WARNING,
                f"{net} is pulled up to {' and '.join(rails)}", refs, (net, *rails),
                f"Pull-ups: {described}. Different rails on one line back-feed the lower rail.",
                "Pull each I2C line up to one rail; use a level shifter between voltage domains."))
            continue
        values = [ohms for _, _, ohms in real]
        combined = ""
        if all(values):
            parallel = 1 / sum(1 / value for value in values)
            combined = f" (parallel ≈ {_ohms(parallel.quantize(Decimal('1')))})"
        keep, *extra = refs
        findings.append(Finding(
            "i2c.pullup.redundant", Severity.SAVING,
            f"{net} has {len(refs)} pull-ups ({', '.join(refs)}); one is enough", refs, (net, rails[0]),
            f"{described}{combined}.",
            f"Keep one pull-up (e.g. {keep}) and remove {', '.join(extra)}, unless the stronger "
            "combined pull-up was chosen on purpose for bus speed.",
            -PASSIVE_USD * len(extra)))
    return findings


def _zero_ohm(design: _Design, part: Component) -> bool:
    return design.kind[part.reference] == "resistor" and parse_resistance(part.value) == 0


def _led_chain(design: _Design, led: Component) -> tuple[list[Component], set[str]]:
    """Follow series LEDs/diodes and 0 Ω links through nets that join exactly two pins."""
    chain, nets, pending = [led], set(), [led]
    while pending:
        part = pending.pop()
        for net in two_terminal_nets(part) or ():
            nets.add(net)
            nodes = design.nodes.get(net, [])
            if len(nodes) != 2:
                continue
            for other, _ in nodes:
                if (other not in chain and two_terminal_nets(other)
                        and (design.kind[other.reference] in {"led", "diode"} or _zero_ohm(design, other))):
                    chain.append(other)
                    pending.append(other)
    return chain, nets


def check_led_resistors(snapshot: DesignSnapshot) -> list[Finding]:
    """LED paths with no series resistor: across a rail (error) or on a GPIO (warning)."""
    design = _Design(snapshot)
    # Any of these in series may limit the current; stay silent rather than guess. A part only
    # counts on the LED's own (non-rail) nets: a resistor elsewhere on +3V3/GND limits nothing.
    limiting = {"resistor", "resistor_array", "potentiometer", "inductor", "transistor"}
    findings, seen = [], set()
    for led in design.of_kind("led"):
        if not two_terminal_nets(led) or led.reference in seen:
            continue
        chain, nets = _led_chain(design, led)
        refs = tuple(sorted(part.reference for part in chain))
        seen.update(refs)
        own = [net for net in nets if net not in design.supplies and net not in design.grounds]
        if any(design.kind[ref] in limiting and ref not in refs for net in own for ref in design.refs_on(net)):
            continue
        internal = {net for net in nets if design.refs_on(net) <= set(refs)
                    and len(design.nodes.get(net, ())) == 2}
        ends = sorted(nets - internal)
        rails = [net for net in ends if net in design.supplies or net in design.grounds]
        names = ("LED " if len(refs) == 1 else "LED chain ") + " → ".join(refs)   # say what D1 is
        if len(ends) == 2 and len(rails) == 2 and any(net in design.supplies for net in rails):
            findings.append(Finding(
                "led.no_resistor", Severity.ERROR,
                f"{names} sits across {ends[0]}/{ends[1]} with no series resistor", refs, tuple(ends),
                f"{names} connects {ends[0]} to {ends[1]}; nothing in series limits the current (0 Ω links do not).",
                "Add a series resistor, R = (V − Vf) / I, e.g. 1 kΩ for ~1–2 mA from 3.3 V.",
                PASSIVE_USD))
            continue
        if len(rails) != 1:
            continue
        for net in ends:
            gpio = [(comp, pin) for comp, pin in design.nodes.get(net, ())
                    if design.kind[comp.reference] == "ic" and pin.name and _GPIO_PIN.fullmatch(pin.name)]
            if net in rails or not gpio:
                continue
            comp, pin = gpio[0]
            findings.append(Finding(
                "led.no_resistor", Severity.WARNING,
                f"{names} is driven from {comp.reference} {pin.name} with no series resistor",
                (*refs, comp.reference), (net, rails[0]),
                f"{names} runs from {comp.reference} {_pin_text(pin)} to {rails[0]}; "
                "nothing in series limits the current (0 Ω links do not).",
                "Add a series resistor (e.g. 1 kΩ) so the pin's current stays within its rating.",
                PASSIVE_USD))
    return findings


_PORT_NAME = re.compile(r"(?:GPIO|GP|IO|P)?[A-K]?\d{1,3}")


def _repeats_pin_name(net: str, pin: Pin) -> bool:
    """Label GP22/GPIO22/IO35/PB4/B4 on the pin named GPIO22/IO35/PB4: the name adds nothing."""
    def alias(name: str) -> str:
        return re.sub(r"^(?:GPIO|GP|IO|P)(?=[A-K]?\d)", "", name)
    label = net_label(net)
    tokens = re.split(r"[/\s,\\]+", pin.name.upper())
    if label in tokens and _PORT_NAME.fullmatch(label.split("_")[0]):
        return True  # the whole port-style pin name repeated (GPIO27_ADC1 on the pin GPIO27_ADC1)
    return bool(_PORT_NAME.fullmatch(label)) and any(
        _PORT_NAME.fullmatch(token) and alias(token) == alias(label) for token in tokens)


def _label_names_pin(net: str, pin: Pin) -> bool:
    """The label names the pin's own function (RUN on RUN, Reset on RESET_N, Safe on SAFEBOOT_N), not another
    signal (DTS on CTS): a label for another signal suggests a connection that was meant to be made."""
    label = {t for t in re.split(r"[^A-Z0-9]+", net_label(net).upper()) if len(t) >= 2}
    name = {t for t in re.split(r"[^A-Z0-9]+", re.sub(r"[~{}]", "", pin.name.upper())) if len(t) >= 2}
    return any(a == b or (min(len(a), len(b)) >= 3 and (a.startswith(b) or b.startswith(a)))
               for a in label for b in name)


# Template labels on a connector pin that only name the header pin's function (Raspberry Pi 40-pin header etc.).
_R6_STANDARD_LABEL = re.compile(
    r"\d{1,2}|GPIO_?\d*|IO_?\d+|[DA]\d{1,2}|P[A-K]?\d{1,3}|ID_S(?:[DC]L?|DA)|[TR]XD?\d?|SDA\d?|SCL\d?|SCLK|SCK|MOSI|MISO|CE\d|CS\d?"
    r"|PWM\d*|PCM|CLK|FS|DIN|DOUT|SPI\d*|I2C\d*|UART\d*|GP?CLK\d*|GP\d{1,2}"
    r"|IOREF|AREF|N?RE?SE?T|RAW")  # Arduino shield-header template labels


def _r6_documentation_label(net: str, pin: Pin) -> bool:
    label = re.sub(r"[\[\]*~{}]", "", net_label(net))
    atoms = [a for a in re.split(r"[./\s]+", label) if a]
    return label == pin.name.upper() or (bool(atoms) and all(_R6_STANDARD_LABEL.fullmatch(a) for a in atoms))


# Headers drawn from a template that labels every pin: Arduino shield headers, Raspberry Pi GPIO headers,
# dev-board sockets. Other connectors' supply pins (an ISP header's VCC, a board-to-board power input) stay checked.
# KiCad's Arduino shield template names its 8-pin power header just "Power".
_TEMPLATE_HEADER = re.compile(r"ARDUINO|SHIELD|RASPBERRY|(?<![A-Z])RPI|RASPI|PI_?HAT|(?<![A-Z])PI_?HEADER|GPIO|DEV.?KIT|DEV.?BOARD|"
                              r"NUCLEO|MORPHO|LAUNCHPAD|BOOSTERPACK|(?<![A-Z])TIVA|(?<![A-Z])PICO(?![A-Z])|ESP32|XIAO|"
                              r"PRO.?MICRO|^POWER .*1X08")


_MOUNTING_HOLE_NET = re.compile(r"MOUNTING.?HOLE")


def check_single_pin_nets(snapshot: DesignSnapshot) -> list[Finding]:
    """Named nets that reach one pin only: usually a mistyped or missing label."""
    design = _Design(snapshot)
    by_label: dict[str, list[str]] = defaultdict(list)
    for net in design.nodes:
        if net_label(net):
            by_label[net_label(net)].append(net)
    findings = []
    for net, nodes in sorted(design.nodes.items()):
        if len(nodes) != 1 or not net_label(net):
            continue
        comp, pin = nodes[0]
        # A no-connect flag says "unused on purpose"; a dangling output drives nothing harmful
        # (the receiving side's label, if mistyped, is reported on its own input).
        if pin.no_connect or pin.undercounted or _base_type(pin) in {"output", "power_out"}:
            continue
        if design.kind[comp.reference] == "connector" and _UNUSED_USB_PIN.fullmatch(pin.name.upper()):
            continue
        if _repeats_pin_name(net, pin):
            continue  # a label that only echoes the pin's own GPIO/port name documents an unused pin
        if (design.kind[comp.reference] in {"ic", "module"} and pin_fact(_part_text(comp), pin.name)
                and _label_names_pin(net, pin)):
            continue  # the datasheet lets this pin stay unconnected and the label only names the pin
        plugin = design.kind[comp.reference] == "module" and bool(
            _PLUGIN_BOARD.search(f"{comp.value} {comp.footprint.split(':', 1)[-1]}".upper()))
        if (design.kind[comp.reference] == "connector" or plugin) and _r6_documentation_label(net, pin):
            continue  # template label naming the header pin's standard function (GPIO17, ID_SD, TXD ...)
        if plugin and (_base_type(pin) in {"power_in", "power_out"} or is_supply_name(net)):
            continue  # an unused supply pin of a dev board (its 3V3 output, its USB 5V): the board makes it
        if _MOUNTING_HOLE_NET.search(net_label(net).upper()):
            continue  # a mounting hole placed on the PCB only (no schematic symbol) is the net's other end
        twins = sorted(other for other in by_label[net_label(net)]
                       if other != net and len(design.nodes[other]) > 1)
        if twins:
            findings.append(Finding(
                "net.label_scope", Severity.WARNING,
                f"Label {net} does not join {twins[0]}", (comp.reference,), (net, *twins),
                f"{net} reaches only {comp.reference} {_pin_text(pin)}, while {', '.join(twins)} with the "
                f"same name connects {len(design.nodes[twins[0]])} pins: the labels are in different scopes.",
                "Use a global label (or hierarchical label + sheet pin) on both sides so they join, "
                "or rename one if they are meant to be different signals."))
            continue
        # Keep label-scope diagnostics above, but an unpopulated part alone
        # does not make a useful single-pin warning. Keep every node in the
        # design so DNP metadata cannot hide findings about fitted parts.
        if _not_built(comp):
            continue  # unfitted, or a reference drawing kept off the board
        if (design.kind[comp.reference] == "connector" and (is_supply_name(net) or _base_type(pin) == "power_in")
                and (_TEMPLATE_HEADER.search(f"{comp.value} {comp.footprint}".upper())
                     or _TEMPLATE_HEADER.search(comp.reference.upper()))):  # a LaunchPad header named TIVA13
            continue  # a template header's supply pin the board does not use (Arduino shield +3V3/VIN, Pi 3V3)
        if comp.reference.upper().startswith("K") and pin.name.upper() in {"NC", "NC1", "NC2"}:
            continue  # the unused normally-closed contact of a relay used as normally-open
        quiet = design.kind[comp.reference] in {"connector", "testpoint", "mounting"}
        findings.append(Finding(
            "net.single_pin", Severity.INFO if quiet else Severity.WARNING,
            f"Net {net} reaches only {comp.reference} {_pin_text(pin)}", (comp.reference,), (net,),
            f"{net} has a single connection ({comp.reference} {_pin_text(pin)}).",
            "Check the label spelling (labels join only on identical names) or connect it; "
            "remove the label if the pin is meant to be unused."))
    return _group_escape_labels(findings) + _open_ended_passives(design)


def _open_ended_passives(design: _Design) -> list[Finding]:
    """A fitted resistor, capacitor or inductor with one end wired and the other on no net at all (KiCad's
    unconnected-(...) or an unnamed one-pin net): the wire to that end is missing, so the part does nothing."""
    hits = []
    for comp in design.snapshot.components:
        if (comp.dnp or "exclude_from_board" in comp.fields or len(comp.pins) != 2
                or design.kind[comp.reference] not in {"resistor", "capacitor", "inductor", "ferrite"}):
            continue
        open_ends = [pin for pin in comp.pins if pin.net and not net_label(pin.net) and not pin.no_connect
                     and len(design.nodes.get(pin.net, ())) == 1]
        wired = [pin for pin in comp.pins if pin not in open_ends and len(design.nodes.get(pin.net, ())) > 1]
        if len(open_ends) == 1 and len(wired) == 1 and not open_ends[0].undercounted:
            hits.append((comp, open_ends[0], wired[0]))
    if not hits:
        return []
    refs = tuple(comp.reference for comp, _, _ in hits)
    return [Finding(
        "net.single_pin", Severity.WARNING,
        f"{', '.join(refs[:6])}{', …' if len(refs) > 6 else ''}: one end of the part connects nowhere", refs,
        tuple(open_end.net for _, open_end, _ in hits),
        "; ".join(f"{comp.reference} ({comp.value}) {_pin_text(wired)} is on {wired.net}, but {_pin_text(open_end)} "
                  "has no connection" for comp, open_end, wired in hits[:6])
        + ". A two-terminal part with one end open carries no current, so it does nothing in the circuit.",
        "Draw the missing wire to the open end, or remove the part if it is not needed.")]


# More dangling labels than this on one part reads as a pin-out ("escape label") sheet, not typos.
# ponytail: fixed count; make it relative to the part's pin count if big parts still flood.
ESCAPE_LABELS_MIN = 6


def _group_escape_labels(findings: list[Finding]) -> list[Finding]:
    per_part: dict[str, list[Finding]] = defaultdict(list)
    for item in findings:  # ICs (warnings) and connectors/test points (notes) alike: one card per part
        if item.rule == "net.single_pin":
            per_part[item.refs[0]].append(item)
    grouped = {ref: rows for ref, rows in per_part.items() if len(rows) >= ESCAPE_LABELS_MIN}
    if not grouped:
        return findings
    kept = [item for item in findings if not (item.rule == "net.single_pin" and item.refs[0] in grouped)]
    for ref, rows in sorted(grouped.items()):
        nets = tuple(net for row in rows for net in row.nets)
        kept.append(Finding(
            "net.single_pin", Severity.INFO, f"{ref} has {len(nets)} labelled pins that connect nowhere else",
            (ref,), nets, f"Labels with a single connection on {ref}: {', '.join(nets[:12])}"
            + (" …" if len(nets) > 12 else "") + ". So many on one part usually means a pin-out sheet.",
            "If these pins are unused, add no-connect flags; otherwise check each label's spelling."))
    return kept


def _open_net(design: _Design, ic: Component, pin: Pin) -> bool:
    """Nothing else on the pin's net, or only DNP parts that include a stuffing option (a resistor
    or capacitor): unfitted, the pin is open in the default build. DNP headers and test points
    alone are optional access points to a pin that is meant to be left open, and a DNP module
    (Teensy, dev board) is a plug-in board fitted by hand, which drives the pin once it is plugged in."""
    if pin.undercounted:
        return False
    others = [comp for comp, other_pin in design.nodes.get(pin.net, ()) if not (comp is ic and other_pin is pin)]
    if any(design.kind[comp.reference] == "jumper" for comp in others):
        return False  # a solder jumper the user bridges to finish the link (snap-off LED columns, options)
    return not others or (all(comp.dnp or _IN4_UNFITTED.search(comp.value) for comp in others)
                          and any(design.kind[comp.reference] not in {"connector", "testpoint", "module"}
                                  for comp in others))


def _in4_input_like(pin: Pin) -> bool:
    """A typed input, or a named control input (EN, nSLEEP, PGTH, T2IN...) the symbol types loosely.
    A no-connect flag still means "unused on purpose"."""
    kind = pin.electrical_type.strip().lower()
    if kind == "input":
        return bool(pin.net)
    return kind in _IN4_LOOSE_TYPES and any(
        _IN4_CONTROL_PIN.fullmatch(token) for token in re.split(r"[^A-Z0-9]+", pin.name.upper()))


_GPIO_TOKEN = re.compile(r"P[A-K]\d{1,2}|P\d[._]?\d{1,2}|GPIO\d+|IO\d+")
_STRAP_TOKEN = re.compile(r"BOOT\d?|N?RST|RESET|MODE\d?|STRAP\w*|EN")


def _is_gpio(pin: Pin) -> bool:
    """A programmable MCU port pin (PE6, P0.3, GPIO12): firmware sets its pull-up or drives it,
    so leaving a spare one open is normal. Boot/reset/strap functions on the same pin still count."""
    tokens = [t for t in re.split(r"[^A-Z0-9_.]+", pin.name.upper()) if t]
    return any(_GPIO_TOKEN.fullmatch(t) for t in tokens) and not any(_STRAP_TOKEN.fullmatch(t) for t in tokens)


_OPAMP_PART = re.compile(r"(?<![A-Z0-9])(?:LM324|LM358|LM2904|LM2902|TL07[124]|TL08[124]|NE5532|MC33078|RC4558|"
                         r"LM833|MCP600[1-4]|MCP6L0[124]|LMV32[14]|LMV358|AS358|AS324)")


def _unused_amp_input(pin: Pin, opamp: bool) -> bool:
    """A no-connect-flagged amplifier input: named +/-/IN+/IN-, or unnamed on a known op-amp family."""
    if pin.electrical_type.strip().lower() != "input+no_connect":
        return False
    name = re.sub(r"[~{}\s]", "", pin.name.upper())
    return bool(_AMP_INPUT_PIN.fullmatch(name)) or (opamp and not name)


# Inputs that a no-connect flag does not make safe, by part family: (part, pin name, why, what to do).
_MUST_TIE = (
    (re.compile(r"PIC1[68][A-Z]*\d"), re.compile(r"(?:^|/)PGM(?:$|/)"),
     "is the low-voltage-programming entry pin; with LVP enabled (the erased default) a floating PGM can put the "
     "chip into programming mode", "Pull PGM down (about 10k to ground), or disable LVP in the configuration bits."),
    (re.compile(r"(?:MAX|SP|ST|ICL|TRS)3232|MAX3222|MAX3221|SP3222"), re.compile(r"T\d_?IN|DIN\d"),
     "is a CMOS RS-232 driver input with no internal pull-up",
     "Tie unused driver inputs to VCC or ground, as the datasheet asks."),
    (re.compile(r"LM731\d\d|LM7310\d|TPS2594\d|TPS2595\d"), re.compile(r"PGTH"),
     "is the power-good comparator input; TI asks not to leave it floating (a floating comparator input can draw "
     "extra current)", "Tie PGTH to ground when PG is unused, or set the threshold with a divider."),
    (re.compile(r"RTL815[23]"), re.compile(r"ENSWREG"),
     "is a power-on latch that selects the internal switching regulator or LDO mode, with no documented default",
     "Strap ENSWREG high or low as the datasheet's reference design does."),
)


_ESP32C3 = re.compile(r"ESP32-?C3(?!.*(?:DEVKIT|SUPER|XIAO|ZERO|LUATOS))|ESP8685")


def _esp32c3_straps_open(design: _Design, ic: Component) -> list[Finding]:
    """ESP32-C3 (chip or bare module): IO2 and IO8 must read high at reset for serial download, and nothing on the
    chip or module pulls them up. Reported when a strap's net has no resistor to a supply and nothing that drives it
    (only headers, test points, capacitors or series resistors to other nets)."""
    if not _ESP32C3.search(f"{ic.value} {ic.fields.get('lib_id', '')}".upper()):
        return []
    open_pins = []
    for pin in ic.pins:
        name = re.sub(r"[~{}\s]", "", pin.name.upper())
        if not re.fullmatch(r"(?:GPIO|IO)(?:2|8)(?:/\S*)?", name) or not pin.net or pin.net.startswith("unconnected-("):
            continue
        others = [comp for comp, _ in design.nodes.get(pin.net, ()) if comp is not ic]
        pulled = any(design.kind[comp.reference] == "resistor"
                     and set(two_terminal_nets(comp) or ()) - {pin.net} & (design.supplies | design.grounds)
                     for comp in others)
        passive = all(design.kind[comp.reference] in {"connector", "testpoint", "resistor", "capacitor"}
                      for comp in others)
        if not pulled and passive:
            open_pins.append(pin)
    if not open_pins:
        return []
    return [Finding(
        "pin.input_floating", Severity.INFO,
        f"{ic.reference} strapping pin{'s' if len(open_pins) > 1 else ''} "
        f"{', '.join(re.sub(r'/.*', '', pin.name) for pin in open_pins)} not pulled up",
        (ic.reference,), tuple(pin.net for pin in open_pins),
        f"{ic.reference} ({ic.value}) {', '.join(_pin_text(pin) for pin in open_pins)} reach only "
        "headers, test points or series resistors. The ESP32-C3 samples IO2 and IO8 at reset, serial download needs "
        "both high, and neither has a pull-up inside the chip or module.",
        "Add a 10k pull-up to 3.3 V on each (Espressif's reference design does).")]


def _stm32f1_boot1_open(design: _Design, ic: Component) -> list[Finding]:
    """STM32F1: with BOOT0 high, PB2/BOOT1 picks system memory or SRAM; open, the choice is random. Only where BOOT0
    can actually go high (not tied to ground, directly or through a resistor)."""
    if not re.match(r"STM32F10\d|GD32F10\d", ic.value.upper()):
        return []
    names = {pin: re.sub(r"[~{}\s]", "", pin.name.upper()) for pin in ic.pins}
    boot0 = next((pin for pin in ic.pins if names[pin] == "BOOT0"), None)
    boot1 = next((pin for pin in ic.pins if re.fullmatch(r"PB2(?:/BOOT1)?|BOOT1", names[pin])), None)
    if boot0 is None or boot1 is None or boot1.undercounted or not boot0.net or boot0.net in design.grounds:
        return []
    if boot1.net and not (boot1.net.startswith("unconnected-(") or _open_net(design, ic, boot1)):
        return []
    others = [comp for comp, pin in design.nodes.get(boot0.net, ()) if comp is not ic]
    if all(design.kind[comp.reference] == "resistor" and set(two_terminal_nets(comp) or ()) - {boot0.net}
           <= design.grounds for comp in others):
        return []  # BOOT0 held low: BOOT1 never matters
    return [Finding(
        "pin.input_floating", Severity.INFO, f"{ic.reference} BOOT1 (PB2) is open while BOOT0 can be set high",
        (ic.reference,), tuple(net for net in (boot0.net, boot1.net) if net),
        f"{ic.reference} ({ic.value}) {_pin_text(boot1)} is open and BOOT0 ({boot0.net}) reaches "
        f"{', '.join(comp.reference for comp in others)}, so it can be driven high. With BOOT0 = 1 the STM32F1 boots "
        "from system memory only if BOOT1 = 0; left open, it may boot from SRAM instead.",
        "Pull PB2/BOOT1 down (10k to ground).")]


_FIXED_DIR_TRANSLATOR = re.compile(r"74(?:LVC|AVC|ALVC|AXC|LV)\d*T(?:45|245)|74LVC4245")  # not LVCH: bus hold


def _translator_inputs_open(design: _Design, ic: Component, family: str) -> list[Finding]:
    """Dual-supply bus transceiver (74xxT45 / xT245 / LVC4245) with its single DIR pin tied to a rail: the port on
    the input side then has CMOS inputs, and the datasheets ask for unused ones to be tied high or low."""
    if not _FIXED_DIR_TRANSLATOR.search(family):
        return []
    names = {pin: re.sub(r"[~{}\s]", "", pin.name.upper()) for pin in ic.pins}
    dirs = [pin for pin in ic.pins if names[pin].startswith("DIR")]
    if len(dirs) != 1 or not dirs[0].net:
        return []
    enables = [pin for pin in ic.pins if re.fullmatch(r"OE|/?OE\d*|NOE", names[pin])]
    if any(pin.net in design.supplies for pin in enables):
        return []  # outputs disabled for good: nothing is translated
    if dirs[0].net in design.grounds:
        side = "B"
    elif dirs[0].net in design.supplies:
        side = "A"
    else:
        return []
    open_pins = [pin for pin in ic.pins if re.fullmatch(side + r"\d*", names[pin])
                 and (not pin.net or _open_net(design, ic, pin))]
    if not open_pins:
        return []
    return [Finding(
        "pin.input_floating", Severity.INFO,
        f"{ic.reference} unused {side}-side inputs left open ({', '.join(pin.name for pin in open_pins)})",
        (ic.reference,), tuple(pin.net for pin in open_pins if pin.net),
        f"{ic.reference} ({ic.value}) DIR is tied to {dirs[0].net}, so the {side} port is the input side, but "
        f"{', '.join(_pin_text(pin) for pin in open_pins)} {'is' if len(open_pins) == 1 else 'are'} open. These are "
        "CMOS inputs with no bus hold; floating, they can sit mid-rail and draw extra supply current.",
        f"Tie the unused {side}-side inputs to ground or to that port's VCC, as the datasheet asks.")]


def _flagged_must_tie(design: _Design, ic: Component, family: str) -> list[Finding]:
    findings = []
    for part_re, pin_re, why, fix in _MUST_TIE:
        if not part_re.search(family):
            continue
        open_pins = [pin for pin in ic.pins if pin_re.search(re.sub(r"[~{}\s]", "", pin.name.upper()))
                     and (not pin.net or _open_net(design, ic, pin))]
        if open_pins:
            findings.append(Finding(
                "pin.input_floating", Severity.INFO,
                f"{ic.reference} {', '.join(pin.name for pin in open_pins)} left open",
                (ic.reference,), tuple(pin.net for pin in open_pins if pin.net),
                f"{ic.reference} ({ic.value}) {', '.join(_pin_text(pin) for pin in open_pins)} is open; it {why}.",
                fix))
    return findings


def _part_text(comp: Component) -> str:
    """Value, MPN and footprint name, upper case: what part_facts patterns match. The part number may be only in
    the footprint name (Value "~", footprint "ICM7555-PDIP")."""
    return f"{comp.value} {mpn_of(comp) or ''} {comp.footprint.split(':', 1)[-1]}".upper()


def _not_built(comp: Component) -> bool:
    """Unfitted (DNP) or kept off the PCB (exclude_from_board): the symbol is not a part on the built board."""
    return comp.dnp or "exclude_from_board" in comp.fields


def check_floating_inputs(snapshot: DesignSnapshot) -> list[Finding]:
    """IC input pins (schematic pin type) left unconnected without a no-connect flag."""
    design = _Design(snapshot)
    findings = [found for chip in design.of_kind("ic", "module") if not chip.dnp
                for found in _esp32c3_straps_open(design, chip)]
    for ic in design.of_kind("ic"):
        text = f"{ic.value} {ic.footprint}".upper()
        # TVS/ESD arrays and LED displays: unused channels/segments may stay open. An unfitted (DNP) part or a
        # symbol kept off the board (block diagrams, reference drawings) has no pins on the built board to float.
        if _PROTECTION_VALUE.search(text) or _LED_PART.search(text) or _not_built(ic):
            continue
        family = f"{ic.value} {mpn_of(ic) or ''}".upper()
        part_text = _part_text(ic)
        open_ok = open_ok_names(part_text)
        # An op-amp's unused section: a no-connect flag does not make its inputs safe to float (they pick up
        # noise and the section can oscillate or draw extra current); datasheets ask to tie them off.
        opamp = bool(_OPAMP_PART.search(family))
        findings += _flagged_must_tie(design, ic, family)
        findings += _translator_inputs_open(design, ic, family)
        findings += _stm32f1_boot1_open(design, ic)
        spare = [pin for pin in ic.pins if _unused_amp_input(pin, opamp) and _open_net(design, ic, pin)]
        if spare:
            findings.append(Finding(
                "pin.input_floating", Severity.INFO,
                f"{ic.reference} has an unused amplifier section with open inputs "
                f"({', '.join(pin.shown for pin in spare)})", (ic.reference,),
                tuple(pin.net for pin in spare),
                f"{ic.reference} ({ic.value}) {', '.join(_pin_text(pin) for pin in spare)} are amplifier inputs flagged "
                "no-connect. Floating inputs of an unused op-amp section pick up noise; the section can oscillate "
                "or draw extra supply current.",
                "Tie the unused section off as the datasheet suggests: + input to a mid-rail or ground reference "
                "and the output to the - input (voltage follower)."))
        floating = [pin for pin in ic.pins if _in4_input_like(pin)
                    and _open_net(design, ic, pin) and not _is_gpio(pin)
                    and not _TRIM_PIN.search(pin.name.upper())
                    and not _OUTPUT_PIN_NAME.fullmatch(re.sub(r"[~{}#]", "", pin.name.upper()))
                    and not set(re.split(r"[^A-Z0-9]+", pin.name.upper())) & (_OPEN_OK_PIN | open_ok)]
        if not floating:
            continue
        names = ", ".join(pin.shown for pin in floating)
        findings.append(Finding(
            "pin.input_floating", Severity.WARNING,
            f"{ic.reference} has {len(floating)} unconnected input pin{'s' if len(floating) > 1 else ''} ({names})",
            (ic.reference,), tuple(pin.net for pin in floating),
            f"{ic.reference} {', '.join(_pin_text(pin) for pin in floating)} are inputs with no connection.",
            "Tie each unused input high or low as the datasheet says, or place a no-connect "
            "flag if it may float."))
    return findings


def check_duplicate_parts(snapshot: DesignSnapshot) -> list[Finding]:
    """Identical ICs with every pin on the same nets (parallel duplicates)."""
    design = _Design(snapshot)
    groups: dict[tuple, list[Component]] = defaultdict(list)
    for ic in design.of_kind("ic"):
        pins = terminals(ic)
        if (len(pins) < 3 or not all(pins.values()) or not ic.value.strip()
                or any(pin.undercounted for pin in ic.pins)):  # which pin is which is unknown
            continue
        groups[(" ".join(ic.value.split()), ic.footprint.strip().casefold(),
                tuple(sorted(pins.items())))].append(ic)
    findings = []
    for (value, _, pins), parts in groups.items():
        if len(parts) < 2:
            continue
        refs = tuple(sorted(part.reference for part in parts))
        nets = tuple(sorted({net for _, net in pins}))
        bus = [net for net in nets if i2c_line(net)]
        if bus:
            findings.append(Finding(
                "duplicate.parallel_ic", Severity.WARNING,
                f"{', '.join(refs)} ({value}) are wired identically on the I2C bus", refs, nets,
                f"Same value, footprint and all {len(pins)} pins on the same nets, including address "
                "straps, so they answer at the same I2C address.",
                "Remove the duplicate, or strap its address pins differently if both are needed."))
        else:
            findings.append(Finding(
                "duplicate.parallel_ic", Severity.SAVING,
                f"{', '.join(refs[1:])} duplicate{'s' if len(refs) == 2 else ''} {refs[0]} ({value})",
                refs, nets,
                f"Same value, footprint and all {len(pins)} pins on the same nets.",
                f"If {', '.join(refs[1:])} add no function (redundancy, load sharing), remove "
                f"{'it' if len(refs) == 2 else 'them'} to save the part and its placement."))
    return findings


def check_usbc_cc(snapshot: DesignSnapshot) -> list[Finding]:
    """Flag missing USB-C sink CC pull-downs only when netlist evidence is clear.

    Unknown pin names, a CC/PD controller, resistor networks, and potential source
    ports are intentionally excluded to avoid misleading advice.
    """
    design = _Design(snapshot)
    if not design.grounds:
        return []
    findings = []
    for conn in design.of_kind("connector"):
        names = {pin.name.strip().upper() for pin in conn.pins}
        # By name, or by pins (CC1, CC2 and VBUS) when the part is only a manufacturer number.
        text = f"{conn.value} {conn.footprint}".upper()
        if "USB_C" not in text and (re.search(r"USB_?[AB]|MICRO|MINI", text) or not (
                {"CC1", "CC2"} <= names and any(name.startswith("VBUS") for name in names))):
            continue
        cc_pins = [pin for pin in conn.pins if pin.name.strip().upper() in {"CC1", "CC2"}]
        # Duplicate, unnamed, disconnected, or shorted CC pins are ambiguous.
        if (len(cc_pins) != 2 or {pin.name.strip().upper() for pin in cc_pins} != {"CC1", "CC2"}
                or not all(pin.net for pin in cc_pins) or cc_pins[0].net == cc_pins[1].net):
            continue
        supplies = {pin.net for pin in conn.pins if pin.net and (
            is_supply_name(pin.net) or pin.name.strip().upper().startswith("VBUS"))}
        if any(_base_type(pin) == "power_out" or pin.undercounted for net in supplies
               for part, pin in design.nodes[net] if part.reference != conn.reference):
            continue  # likely host/source, not a sink
        cc_nets = {pin.name.strip().upper(): pin.net for pin in cc_pins}
        if any(design.kind[part.reference] in {"ic", "module", "resistor_array"}
               for net in cc_nets.values() for part, _ in design.nodes[net]
               if part.reference != conn.reference):
            continue  # an active CC controller or resistor network may implement Rd
        if any(design.kind[part.reference] == "resistor" and (ends := two_terminal_nets(part)) and net in ends
               and any(end in supplies or is_supply_name(end) for end in ends if end != net)
               for net in cc_nets.values() for part, _ in design.nodes[net]):
            continue  # Rp pull-up to a supply: a source port, where Rd pull-downs would be wrong
        missing = []
        for cc_name in ("CC1", "CC2"):
            net = cc_nets[cc_name]
            pulled_down = False
            for part, _ in design.nodes[net]:
                if design.kind[part.reference] != "resistor":
                    continue
                ends = two_terminal_nets(part)
                if (ends and net in ends and any(end in design.grounds for end in ends)
                        and parse_resistance(part.value) != 0):
                    pulled_down = True
                    break
            if not pulled_down:
                missing.append(cc_name)
        if missing:
            refs = (conn.reference,)
            nets = tuple(cc_nets[name] for name in missing)
            findings.append(Finding(
                "connector.usbc_cc_missing", Severity.WARNING,
                f"{conn.reference} USB-C CC pull-down missing on {', '.join(missing)}",
                refs, nets,
                f"{conn.reference} has named {', '.join(missing)} pins on {', '.join(nets)}, "
                "but no non-zero resistor connects those nets to ground.",
                "For a USB-C sink/device port, add a separate 5.1 kΩ resistor from each "
                "CC pin to ground; verify the port role and PD-controller requirements.",
                PASSIVE_USD * len(missing)))
    return findings

# Linear/switching Li-ion chargers and power-path managers whose BAT pin meets the cell directly.
_LI_CHARGER = re.compile(r"TP40[5-6]\d|TP4057|MCP738\d\d|BQ240\d\d|BQ241\d\d|BQ2589\d|BQ2560\d|BQ2512\d|LTC40[5-9]\d|"
                         r"IP5\d{3}|CN3\d{3}|MAX155[45]|MAX1811|SGM4056|LP4056|ETA6\d{3}|BQ25\d{3}", re.IGNORECASE)


# Single-cell protection ICs and their dual-FET partners: they cut the pack off on reversal/short in the - path.
_CELL_PROTECTION = re.compile(r"DW01|FS8205|BQ297\d\d|S-82[0-9]{2}|XB\d{4}|AP9101|HY2113|CW1\d{3}|SKCL\d{4}", re.IGNORECASE)


def _protects(design: _Design, part: Component, rail: set[str] | None = None) -> bool:
    """Fuses protect. A diode protects in series (anode on the rail) or as a shunt to ground (cathode on the rail,
    anode on ground); with its anode on another net it is a flyback, catch or bootstrap diode. A P-channel MOSFET
    only blocks a reversed input when its gate goes to ground (directly, or through a resistor with no supply on
    the gate): gated from VBUS/5V it is a load-sharing switch whose body diode conducts a reversed cell. An
    N-channel MOSFET or NPN on the positive rail is a switch or bridge leg (an ideal-diode controller's N-FET is
    excused by the controller). Unidentified transistors keep the benefit of the doubt."""
    kind = design.kind[part.reference]
    if kind == "diode" and rail:
        from .rules_ratings import _ANODE, _CATHODE, _led_pin_net
        anode, cathode = _led_pin_net(part, _ANODE), _led_pin_net(part, _CATHODE)
        if anode and cathode and anode not in rail and cathode in rail and anode not in design.grounds:
            return False
    if kind != "transistor":
        return True
    from .rules_parts import _transistor_type
    from .rules_ratings import _P_PART
    if not _P_PART.search(f"{part.value} {part.fields.get('lib_id', '')}"):
        named = _transistor_type(part.value) or _transistor_type(part.fields.get("lib_id", "").rsplit(":", 1)[-1])
        return named not in {"N-channel MOSFET", "NPN transistor"}
    gate = next((pin.net for pin in part.pins if re.fullmatch(r"G|GATE", pin.name.strip().upper())), None)
    if gate is None:
        return True
    if gate in design.grounds:
        return True
    if gate in design.supplies:
        return False
    return any(design.kind[comp.reference] in {"resistor", "diode"} and any(pin.net in design.grounds for pin in comp.pins)
               for comp, _ in design.nodes.get(gate, ())) and not any(
        pin.net in design.supplies for comp, _ in design.nodes.get(gate, ()) for pin in comp.pins
        if comp is not part and design.kind[comp.reference] == "resistor" and pin.net != gate and pin.net not in design.grounds)


def check_connector_protection(snapshot: DesignSnapshot) -> list[Finding]:
    """Connectors carrying a supply and ground with no protection part on that supply."""
    design = _Design(snapshot)
    protective = {"diode", "fuse", "transistor"}
    exposed_on: dict[str, list[Component]] = defaultdict(list)  # undriven, unprotected supply -> connectors
    verdict: dict[str, bool] = {}
    battery_guard = any(_CELL_PROTECTION.search(comp.value) for comp in snapshot.components if not comp.dnp)
    for conn in design.of_kind("connector"):
        nets = set(terminals(conn).values())
        if conn.dnp:
            continue  # not fitted: nothing plugs in there
        if _NOT_POWER_ENTRY.search(f"{conn.value} {conn.footprint}".upper()):
            continue  # card sockets, M.2, SWD/Tag-Connect: loads and programming pads
        if _DCDC_MODULE.search(conn.value.upper()):
            continue  # a buck/boost module drawn as a header is a source, not a power entry
        if {"OUT", "OUTPUT", "LOAD"} & set(re.split(r"[^A-Z0-9]+", conn.value.upper())):
            continue  # labelled as an output (Battery_conn_out, LOAD): power leaves the board there
        if not any(net in design.grounds or _RETURN.fullmatch(net_label(net)) for net in nets):
            continue
        signals = {n for n in nets if net_label(n) and n not in design.grounds and n not in design.supplies}
        if len(signals) >= SIGNAL_INTERFACE_MIN:
            continue
        if signals and all(i2c_line(n) or _FAN_SIGNAL.search(net_label(n)) for n in signals):
            continue  # Qwiic/STEMMA I2C port or fan header: an accessory port, not a power entry
        pi_header = bool(_PI_HEADER.search(f"{conn.value} {conn.footprint}".upper()))
        for net in sorted(nets & design.supplies):
            if net.startswith("unconnected-(") or len(design.nodes[net]) < 2:
                continue
            if set(re.split(r"[^A-Z0-9]+", net_label(net))) & _SIGNAL_TOKENS:
                continue  # BUCK-EN, 5V_PG: a control line named after a rail, not a power entry
            if "BAT" in net_label(net) and battery_guard:
                continue  # a cell-protection IC (DW01A + FS8205) guards the pack from the negative side
            if pi_header and _THREE_V3.search(net_label(net)):
                continue  # a Raspberry Pi header's 3.3 V pins are the Pi's regulator output, not an input
            if net not in verdict:
                group = _rail_group(design, net)
                parts = [design.parts[ref] for n in group for ref in design.refs_on(n)
                         if design.kind[ref] != "connector"]
                # Fed through a jumper or series part from a rail that another connector brings in: that
                # connector is the entry and is judged itself; this one only passes the rail on.
                here = {ref for n in group for ref in design.refs_on(n)}
                upstream = any(design.kind[ref] == "connector" and ref not in here
                               for n in _fed_group(design, group) - group if n in design.supplies
                               for ref in design.refs_on(n))
                verdict[net] = (
                    not upstream
                    and any(_powers_ic(design, n) for n in group)
                    # Battery terminals take power in even where a charger also drives them.
                    and ("BAT" in net_label(net) or not _drives(design, _fed_group(design, group)))
                    # A backup-cell pin (RTC/MCU/module VBAT, VBACKUP) manages the coin cell it meets. A Li-ion
                    # charger's BAT pin does not: a reversed cell there destroys the charger and can burn.
                    and not any(design.kind[comp.reference] in {"ic", "module"} and _BATTERY_PIN.fullmatch(pin.name.upper())
                                and not _LI_CHARGER.search(comp.value)
                                for n in group for comp, pin in design.nodes[n])
                    and not any((design.kind[part.reference] in protective and _protects(design, part, group))
                                or _PROTECTION_VALUE.search(part.value)
                                or _PROTECTING_IC.search(part.value)
                                for part in parts))
            if verdict[net]:
                exposed_on[net].append(conn)
    # One finding per set of connectors; the one with the most pins (likely the entry) leads.
    by_conns: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for net, conns in exposed_on.items():
        conns.sort(key=lambda c: (-len(terminals(c)), c.reference))
        by_conns[tuple(c.reference for c in conns)].append(net)
    findings = []
    for refs, nets in sorted(by_conns.items()):
        shown, also = ", ".join(sorted(nets)), (f" (also on {', '.join(refs[1:])})" if len(refs) > 1 else "")
        battery = all("BAT" in net_label(net) for net in nets)
        why = ("a battery plugs in there, and nothing on it blocks a reversed cell (a charger may drive "
               "the rail, but it does not protect against reversal)" if battery else
               "nothing on the board drives that supply")
        findings.append(Finding(
            "connector.power_unprotected", Severity.INFO,
            f"{refs[0]} carries {shown} with no reverse-polarity/ESD part{also}", refs, tuple(sorted(nets)),
            f"{', '.join(refs)} {'has' if len(refs) == 1 else 'have'} pins on {shown} and a return; {why}, "
            "and no diode, fuse, transistor or TVS/ESD part touches it.",
            "If this is a power input, add a series Schottky/P-FET or a TVS to ground; "
            "ignore if it only supplies power to another board."))
    return findings


def _rail_group(design: _Design, net: str) -> set[str]:
    """net plus the nets it continues into through ferrites, fuses and ≤1 Ω links."""
    group, todo = {net}, [net]
    while todo:
        current = todo.pop()
        for comp, _ in design.nodes[current]:
            nets = two_terminal_nets(comp)
            if nets and current in nets and _series_link(design, comp):
                other = nets[1] if nets[0] == current else nets[0]
                if other not in group and other not in design.grounds:
                    group.add(other)
                    todo.append(other)
    return group


def _selector(design: _Design, comp: Component) -> bool:
    """A jumper, or a 2-3 pin header with no ground pin: it links or selects rails, it is no entry."""
    kind = design.kind[comp.reference]
    return kind == "jumper" or (kind == "connector" and 2 <= len(terminals(comp)) <= 3
                                and not any(net in design.grounds for net in comp.nets))


def _fed_group(design: _Design, group: set[str]) -> set[str]:
    """group plus the supply nets reached through a series resistor (≤100 Ω), ferrite, fuse or diode,
    and supply nets of the same name: a rail that something on the board feeds, however lossy the link."""
    labels = {net_label(n) for n in group} - {""}
    fed, todo = set(group), list(group)
    while todo:
        current = todo.pop()
        near = [net for net in design.supplies if net_label(net) in labels and net not in fed]
        for comp, _ in design.nodes[current]:
            nets = two_terminal_nets(comp)
            if nets and current in nets and (_series_link(design, comp, 100) or design.kind[comp.reference] == "diode"):
                near.append(nets[1] if nets[0] == current else nets[0])
            elif _selector(design, comp):  # a jumper picks which output feeds the rail
                fed |= {net for net in comp.nets if net not in design.grounds and net != current}
        for other in near:
            if other in design.supplies and other not in fed:
                fed.add(other)
                labels.add(net_label(other))
                todo.append(other)
    return fed


def _drives(design: _Design, group: set[str]) -> bool:
    """A regulator, PMIC or load-switch output drives the rail: a power_out pin (not a switch
    node) or a VOUT/OUT pin on it, or an inductor from a converter's switch pin whose own supply
    pin is elsewhere (a buck output; a boost's input rail feeds its own VIN)."""
    for net in group:
        for comp, pin in design.nodes[net]:
            kind = design.kind[comp.reference]
            if kind == "connector":
                continue
            if pin.undercounted and kind in {"ic", "module", "other"}:
                return True  # the part's output pin may be one KiCad left out of the netlist
            # A regulator is one by its part number too (a "VR1" reference is not typed as an IC).
            if ((kind in {"ic", "module"} or _REGULATOR_PART.search(comp.value.upper()))
                    and _OUT_PIN.fullmatch(_plain_pin(pin.name))):
                return True
            if _base_type(pin) == "power_out" and not _NOT_SUPPLY_PIN.fullmatch(pin.name.upper()):
                return True
            nets = two_terminal_nets(comp) if kind == "inductor" else None
            if not nets:
                continue
            other = nets[1] if nets[0] == net else nets[0]
            for chip, chip_pin in design.nodes.get(other, ()):
                switch = (_NOT_SUPPLY_PIN.fullmatch(chip_pin.name.upper()) or _base_type(chip_pin) == "power_out"
                          # LM2596-style bucks name the switch pin OUT
                          or (_OUT_PIN.fullmatch(_plain_pin(chip_pin.name)) and bool(_DCDC_MODULE.search(chip.value.upper()))))
                fed_here = any(p.net in group and (_base_type(p) == "power_in" or _VIN_PIN.fullmatch(p.name.upper()))
                               for p in chip.pins)
                if design.kind[chip.reference] == "ic" and switch and not fed_here:
                    return True
    return False


def _powers_ic(design: _Design, net: str) -> bool:
    """The rail reaches a supply-input pin of an IC or module (a divider tap or card socket does not)."""
    return any(design.kind[comp.reference] in {"ic", "module"} and (
        _base_type(pin) in {"power_in", "power_out"} or is_supply_name(pin.name)
        or _SUPPLY_PIN.fullmatch(pin.name.upper()))
        for comp, pin in design.nodes[net])


# Connector footprints that fix the part on their own (pitch, pin count and series in the name); a generic RJ45 or
# USB footprint does not, so an empty value there is still reported.
_NAMED_BY_FOOTPRINT = re.compile(r"(?i)PinHeader|PinSocket|TerminalBlock|Connector_JST|JST_[A-Z]{2,3}_|Molex_|Phoenix|"
                                 r"Stamp|Castellat|IDC-Header|Wurth_|TestPoint")


def _part_number_field(comp: Component) -> bool:
    """A 'Part', 'Manufacturer' or 'Mfr' field holding something shaped like a part number (letters and digits, no
    spaces): it names the part even though it is not a standard MPN field. A maker's name (Murata) has no digits."""
    return any(re.fullmatch(r"(?i)part|manufacturer|mfr|mfg|manf#?|manufacturer_?name|(?:mfr|mfg|manf|manufacturer)\.?[ _]?"
                            r"part[ _]?(?:nr|no|num|number|#)?\.?", name.strip())
               and re.fullmatch(r"(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9][A-Za-z0-9./#+_-]{4,}", text.strip())
               for name, text in comp.fields.items() if isinstance(text, str))


def check_values(snapshot: DesignSnapshot) -> list[Finding]:
    """0 Ω from a supply to ground; passives whose value was never set."""
    design = _Design(snapshot)
    findings = []
    for res in design.of_kind("resistor"):
        nets = two_terminal_nets(res)
        if not nets or parse_resistance(res.value) != 0:
            continue
        supply = [net for net in nets if net in design.supplies]
        ground = [net for net in nets if net in design.grounds]
        if supply and ground:
            findings.append(Finding(
                "value.zero_ohm_short", Severity.ERROR,
                f"{res.reference} (0 Ω) shorts {supply[0]} to {ground[0]}", (res.reference,),
                (supply[0], ground[0]),
                f"{res.reference} value '{res.value}' connects {supply[0]} directly to {ground[0]}.",
                f"Give {res.reference} its intended value, or remove it if it is a leftover jumper."))
        crystal = next((comp for comp, _ in design.nodes[nets[0]] if design.kind[comp.reference] == "crystal"
                        and any(other is comp for other, _ in design.nodes[nets[1]])), None)
        if crystal is not None and not res.dnp:
            findings.append(Finding(
                "value.zero_ohm_short", Severity.WARNING,
                f"{res.reference} (0 Ω) shorts crystal {crystal.reference}", (res.reference, crystal.reference),
                tuple(nets),
                f"{res.reference} value '{res.value}' joins {nets[0]} and {nets[1]}, the two ends of {crystal.reference} "
                f"({crystal.value}), so the crystal cannot oscillate. A resistor across a crystal is a high-value bias "
                "resistor (megohms), if one is needed at all.",
                f"Give {res.reference} the bias value the oscillator asks for, or mark it DNP."))
    unset, order_only, placeholders, unmarked = [], {}, [], []
    for comp in snapshot.components:
        value, kind = comp.value.strip(), design.kind[comp.reference]
        if not comp.dnp and re.fullmatch(r"(?i)DNP|DNF|DNM|NOT ?FITTED|NO ?FIT", value):
            unmarked.append(comp.reference)
            continue
        if (kind in {"testpoint", "mounting"} or _NOT_A_PART.search(comp.footprint)
                or _NOT_A_PART_REF.match(comp.reference.upper())):
            continue
        symbol = comp.fields.get("lib_id", "").rsplit(":", 1)[-1].strip().casefold()
        empty = value in _EMPTY_VALUES
        if (empty and kind == "connector" and _NAMED_BY_FOOTPRINT.search(comp.footprint)) or any(re.fullmatch(r"(?i)JLCPCB_IGNORE|exclude_from_bom|dnp", name)
                                                  and str(text).strip().lower() in {"1", "true", "yes", "y"}
                                                  for name, text in comp.fields.items()):
            continue  # a terminal/header/castellation the footprint already names, or a part kept out of the BOM
        placeholder = not comp.dnp and _is_placeholder(value, kind)
        # A connector's text ("LED", "Crystal") labels what plugs in; generic names only mean "unset" on the part itself.
        if not (empty or placeholder or (kind != "connector" and _GENERIC_VALUE.fullmatch(value))
                or (kind in _GENERIC_SYMBOL_KINDS and symbol and value.casefold() == symbol
                     and not _PART_NUMBER_SYMBOL.search(symbol))):
            continue
        if not empty and (mpn_of(comp) or _part_number_field(comp) or any(_STOCK_FIELD.search(name) and text.strip()
                                                                          for name, text in comp.fields.items())):
            continue  # a generic value ("LED") is fine while an MPN or stock ID names the part
        if not empty and kind in {"resistor", "capacitor", "inductor"} and parse_value(value.split("_")[0], kind):
            continue  # a part-specific symbol named by its value ("20p_0402_C0G_50V") does carry the value
        code = lcsc_code(comp) or next((text.strip() for name, text in comp.fields.items()
                                        if name.strip().casefold() in _ORDER_FIELDS and text.strip()), "")
        if placeholder:
            # An order code (LCSC or a JLC part field) fixes the variant the template leaves open (nRF52810-QFxx).
            if not (code or any("JLC" in name.upper() and text.strip() for name, text in comp.fields.items())):
                placeholders.append(comp.reference)
        elif code and not mpn_of(comp):
            if kind not in {"led", "diode"}:  # "LED" plus an order code is normal; a passive needs its value
                order_only[comp.reference] = code
        else:
            unset.append(comp.reference)
    if unmarked:
        unmarked.sort(key=lambda ref: (re.sub(r"\d+", "", ref), int(re.sub(r"\D", "", ref) or 0)))
        findings.append(Finding(
            "value.dnp_not_marked", Severity.INFO,
            f"{len(unmarked)} part{'s' if len(unmarked) != 1 else ''} with the value 'DNP' {'are' if len(unmarked) != 1 else 'is'} "
            f"not marked Do-not-populate ({', '.join(unmarked[:6])}{', …' if len(unmarked) > 6 else ''})",
            tuple(unmarked), (), "The value says not to fit them, but the symbol's DNP attribute is off, so they still go "
            "into the BOM and placement files as a part called 'DNP'.",
            "Tick 'Do not populate' (and 'Exclude from BOM' if wanted) in the symbol properties, and give the part its "
            "real value for when it is fitted."))
    unset.sort()
    if unset:
        shown = ", ".join(f"{ref} '{design.parts[ref].value}'" for ref in unset[:8])
        findings.append(Finding(
            "value.missing", Severity.WARNING,
            f"{len(unset)} part{'s have' if len(unset) > 1 else ' has'} no value set ({', '.join(unset[:6])}"
            + (", …)" if len(unset) > 6 else ")"),
            tuple(unset), (),
            f"Values still show the symbol default: {shown}" + (" …" if len(unset) > 8 else "") + ".",
            "Set each value (e.g. 100nF, 10k) so the BOM can be ordered without guessing."))
    placeholders.sort()
    if placeholders:
        shown = ", ".join(f"{ref} '{design.parts[ref].value}'" for ref in placeholders[:8])
        findings.append(Finding(
            "value.missing", Severity.WARNING,
            f"{len(placeholders)} part{'s have' if len(placeholders) > 1 else ' has'} a placeholder value "
            f"({', '.join(placeholders[:6])}" + (", …)" if len(placeholders) > 6 else ")"),
            tuple(placeholders), (),
            f"Value is an unfilled template or TBD: {shown}" + (" …" if len(placeholders) > 8 else "") + ".",
            "Replace each placeholder with the real part number or value before ordering."))
    if order_only:
        refs = sorted(order_only)
        shown = ", ".join(f"{ref} '{design.parts[ref].value}' (only {order_only[ref]})" for ref in refs[:8])
        findings.append(Finding(
            "value.missing", Severity.INFO,
            f"{len(refs)} part{'s have' if len(refs) > 1 else ' has'} a placeholder value, identified "
            f"only by an order code ({', '.join(refs[:6])}" + (", …)" if len(refs) > 6 else ")"),
            tuple(refs), (),
            f"Value is a placeholder; only the order code identifies it: {shown}" + (" …" if len(refs) > 8 else "")
            + ".",
            "Set a readable value so the BOM makes sense to people and other assemblers, not just to LCSC."))
    return findings


def check_coverage(snapshot: DesignSnapshot) -> list[Finding]:
    """Say when net names are too generic or pins have no name or number, instead of a silent all-clear."""
    design = _Design(snapshot)
    findings = []
    refs = tuple(comp.reference for comp in snapshot.components
                 if any(pin.undercounted and not pin.no_connect for pin in comp.pins))
    if refs:
        findings.append(Finding(
            "audit.coverage", Severity.INFO,
            f"{len(refs)} part{'s have' if len(refs) != 1 else ' has'} pins without a number; some checks skipped them",
            refs, evidence=f"{', '.join(refs[:6])}{', …' if len(refs) > 6 else ''}: KiCad's netlist lists only one "
            "unnumbered pin per part and net, so checks for open, single or undriven pins stay silent on them.",
            fix="Give every pin of these symbols a number in the Symbol Editor. KiCad also needs it to match pins to pads."))
    if snapshot.source == "ipc-pcb":   # ipc.with_pin_data found nothing for them in the saved board file
        chips = [comp for comp in snapshot.components if design.kind[comp.reference] in {"ic", "module"}]
        bare = tuple(comp.reference for comp in chips if not any(pin.name or pin.electrical_type for pin in comp.pins))
        if bare:
            findings.append(Finding(
                "audit.coverage", Severity.INFO,
                ("Pin names are missing" if len(bare) == len(chips) else
                 f"{len(bare)} part{'s have' if len(bare) != 1 else ' has'} no pin names")
                + "; the checks that need them were skipped", bare,
                evidence=f"{', '.join(bare[:6])}{', …' if len(bare) > 6 else ''}: the saved board file gives no pin names or "
                "types for these parts, so checks for open inputs, unpowered pins, USB, crystals and more stay silent.",
                fix="Save the board in KiCad and check again. If this note stays, run Tools > Update PCB from Schematic and "
                "save, or check the schematic file instead."))
    if design.grounds or not design.nodes:
        return findings
    return findings + [Finding(
        "audit.coverage", Severity.INFO, "No ground net found by name; power checks were skipped",
        evidence="No net is named GND/VSS/AGND…; decoupling, LED, 0 Ω and connector checks need one.",
        fix="Name the ground and supply nets (GND, +3V3, …) with power symbols or labels, then re-run.")]


# ================================================================ high-speed: pair timing
# Read DesignSnapshot.copper (None for netlists and schematics: nothing is reported). Pairs come
# from copper.find_high_speed, a name guess. The board never says how fast a pair runs or what
# skew it can take, so every figure here is an estimate against a fixed, conservative limit.
# No bus-skew check: net classes group nets by width/impedance (one "100ohm" class holds HDMI,
# PCIe and Ethernet pairs together), not by timing group, so their spread means nothing.

# Delay difference between the two lines of a pair worth a note. Most hobby USB is full-speed
# (12 Mbit/s), which tolerates nanoseconds of skew, and the interface speed is unknown, so the
# limit only catches clearly unmatched pairs: 100 ps is roughly 16 mm of outer-layer FR-4 track,
# about four times the ~25 ps (≈4 mm) usually allowed inside a USB 2.0 high-speed pair.
# ponytail: one limit for every interface; per-interface limits once data rates are known.
PAIR_SKEW_PS = 100.0
# Via counts must differ by this many (or the layer sets differ) to be reported. A USB-C
# receptacle has D+ and D- twice, and tying the second pads usually takes one line through one
# via; that single-via difference is normal and harmless.
PAIR_VIA_DIFF = 2


# A USB D+/D- pair that reaches only a charger, USB-PD controller or BC1.2 detector is not a data
# link: those ICs read its DC levels to recognise the adapter. ESD arrays sit on any pair.
# ponytail: part families by name; extend the list when another adapter-detect IC family turns up.
_ADAPTER_IC = re.compile(r"CHARGER|BQ2[4-9]\d{3}|USB.?PD|POWER.?DELIVERY|STUSB|FUSB30|CH224|HUSB238|AP3377|TPS6598|"
                         r"TCPC|BC1\.?2", re.IGNORECASE)
_PAIR_ESD = re.compile(r"ESD|TVS|USBLC|TPD\d|PRTR|SRV05|PESD|IP4\d{3}|CM1\d{3}|ECMF|RCLAMP", re.IGNORECASE)
_PAIR_PASSIVE = {"resistor", "capacitor", "inductor", "ferrite", "resistor_array", "testpoint", "connector",
                 "diode", "fuse"}


def _adapter_nets(snapshot: DesignSnapshot, pairs) -> set[str]:
    """Both nets of each pair whose only active parts are adapter-detect ICs (and at least one is)."""
    skip: set[str] = set()
    for pair in pairs:
        ends = [(comp, " ".join([comp.value, comp.footprint, *comp.fields.values()])) for comp in snapshot.components
                if comp.nets & set(pair) and part_kind(comp) not in _PAIR_PASSIVE]
        ends = [(comp, text) for comp, text in ends if not _PAIR_ESD.search(text)]
        if ends and all(_ADAPTER_IC.search(text) for _, text in ends):
            skip |= set(pair)
    return skip


def _routed_pairs(snapshot: DesignSnapshot) -> list:
    """(positive, negative, routing P, routing N, interface guess) for likely differential
    pairs with routed track on both lines. Unrouted is not mismatched, so those are skipped."""
    from .copper import find_high_speed, net_routing   # copper imports this module
    copper = snapshot.copper
    if copper is None:
        return []
    routing = net_routing(copper)
    found = find_high_speed(routing, copper.net_classes)
    adapter = _adapter_nets(snapshot, found.pairs)
    return [(p, n, routing[p], routing[n], found.interfaces.get(p) or found.interfaces.get(n))
            for p, n in found.pairs if routing[p].length_mm > 0 and routing[n].length_mm > 0
            and p not in adapter and not _CRYSTAL.search(net_label(p)) and not _full_speed_usb(snapshot, p, n)]


# USB devices whose built-in USB is full-speed only (12 Mbit/s, edges of several ns): a few mm or
# an extra via between D+ and D- is far below what that link notices, so pair checks skip them.
_FULL_SPEED_USB = re.compile(
    r"ESP32-?(?:S2|S3|C3|C5|C6|H2)|RP2040|RP2350|ATMEGA\d+U\d|AT90USB|ATSAMD|SAMD\d\d|STM32(?:F[0-4]|[GLCU]\d)|"
    r"CH34[0-9]|CH9102|CH55\d|CH32V|CP21\d\d|PCM29\d\d|FT23[012][RXQ]|MCP2221|PIC1[68]F\d*K?5\d|GD32F|"
    r"NRF5[23]|STM32(?:WB|H5)|MCP22\d\d|CY7C652|FT20[01]X|TPS2575\d|ATXMEGA\d+A\dU|LPC11U|EFM8UB|ATSAML2|"
    r"PIC32M[XM]|MAX3421|CH9329|CH9350|AT32F4|MK20D|MKL2[67]")


_DATA_LINE = r"D[+-]$|(?<![A-Z])(?:U?D[PMN]|D_?[PN])(?![A-Z])"
_USB_LINE = re.compile(r"USB|" + _DATA_LINE)
# USB 2.0 switches and analog muxes used as one (the common and every selected side are the same link).
_USB_SWITCH = re.compile(r"TS3USB|TS5USB|FSUSB|PI3USB|NX3DV|MAX490[67]|HD3SS|(?:74\w*|CD|HEF)4053")
_SWITCH_DATA_PIN = re.compile(r"(?:HS)?\d?D\d?[+\-]")   # D+, D1+, 1D-, HSD2+ (pin names may end in _<number>)
_USB_SOCKET = re.compile(r"MICRO-?B|MINI-?B|TYPE-?C|USB[-_ ]?(?:[ABC]|MICRO|MINI)(?![A-Z0-9])|RECEPTACLE", re.IGNORECASE)


def _full_speed_usb(snapshot: DesignSnapshot, p: str, n: str) -> bool:
    """The pair reaches ICs, and every IC on it is a full-speed-only USB device. The signal is
    followed through series resistors of up to 100 Ω, common-mode chokes and ESD arrays (by name,
    or any grounded U part of at most 6 pins and 4 signal nets): those are not the chip at the end.
    Only USB lines qualify: named USB/D+/D-/DP/DM, reaching a USB connector, or on a pin named like one."""
    nets = {p, n}
    if not (any(_USB_LINE.search(net.rsplit("/", 1)[-1].upper()) for net in nets) or any(
            (part_kind(comp) == "connector" and "USB" in f"{comp.value} {comp.footprint}".upper() and comp.nets & nets)
            or any(pin.net in nets and _USB_PIN.search(pin.name) for pin in comp.pins)   # /GPIO20 on a USB_D+ pin
            for comp in snapshot.components)):
        return False
    passed: set[str] = set()
    for _ in range(4):  # connector -> ESD -> choke -> switch -> resistor -> chip at most
        for comp in snapshot.components:
            if comp.reference in passed or not comp.nets & nets:
                continue
            ends = two_terminal_nets(comp)
            ohms = parse_resistance(comp.value) if comp.reference.upper().startswith("R") else None
            signals = {net for net in comp.nets if not (is_ground(net) or is_supply_name(net))}
            if ends and ohms is not None and ohms <= 100:
                nets |= set(ends)
            elif _USB_SWITCH.search(f"{comp.value} {mpn_of(comp) or ''}".upper()):
                # Through a USB switch/mux to every chip it selects; only its D+/D- channels, not a spare
                # channel the board reuses for something else, nor the select line (USB_SWAP).
                nets |= {pin.net for pin in comp.pins if pin.net in signals and (
                    re.search(_DATA_LINE, net_label(pin.net)) or _SWITCH_DATA_PIN.match(pin.name.upper()))}
            elif (_PROTECTION_VALUE.search(f"{comp.value} {comp.footprint}".upper()) or _PAIR_ESD.search(comp.value)
                  or part_kind(comp) in {"inductor", "ferrite"}
                  or (comp.reference.upper().startswith("U") and len(terminals(comp)) <= 6 and len(signals) <= 4
                      and not _USB_SOCKET.search(f"{comp.value} {comp.footprint.split(':')[-1]}")
                      and any(is_ground(net) for net in comp.nets))):
                nets |= signals
            else:
                continue
            passed.add(comp.reference)
    # The chips at the end, by kind: a connector named USB1 is not one; a module named ESP32-S3-1 is.
    # A charger or PD controller on the same lines only reads their DC levels (BC1.2): not the data end.
    # A USB socket with a U reference is not one either; an STM32 with an unusual reference still is.
    chips = [comp for comp in snapshot.components if comp.reference not in passed and any(pin.net in nets for pin in comp.pins)
             and (part_kind(comp) in {"ic", "module"} or _FULL_SPEED_USB.search(f"{comp.value} {mpn_of(comp) or ''}".upper())
                  or _stm32_fs_pins(comp, nets))
             and not _ADAPTER_IC.search(f"{comp.value} {mpn_of(comp) or ''}")
             and not _USB_SOCKET.search(f"{comp.value} {comp.footprint.split(':')[-1]}")]
    return bool(chips) and all(_FULL_SPEED_USB.search(f"{comp.value} {mpn_of(comp) or ''}".upper())
                               or _stm32_fs_pins(comp, nets) for comp in chips)


def _stm32_fs_pins(comp: Component, nets: set[str]) -> bool:
    """An STM32 whose pins on the pair are PA11/PA12: the built-in full-speed USB PHY on every STM32
    (high speed needs an external ULPI PHY, which is its own chip on the pair). On an STM32H7 (not the
    H7R/H7S) PB14/PB15 too: OTG_HS there has only the embedded full-speed PHY."""
    value = comp.value.upper()
    ok = {"PA11", "PA12"} | ({"PB14", "PB15"} if re.search(r"STM32H7(?![RS])", value) else set())
    pins = [pin for pin in comp.pins if pin.net in nets]
    return "STM32" in value and bool(pins) and all(set(re.split(r"[^A-Z0-9]+", pin.name.upper())) & ok for pin in pins)


def _vias(count: int) -> str:
    return f"{count} via" + ("" if count == 1 else "s")


def _pair_caveat(guess: str | None, assumed: bool) -> str:
    kind = (f" The names suggest {guess.upper().replace('ETHERNET', 'Ethernet').replace('CLOCK', 'a clock')}."
            if guess else "")
    stackup = (" The board file has no usable stackup, so a generic FR-4 stackup was assumed." if assumed else "")
    return (f"{kind} Delays are estimates from track length, layer and a rough allowance per via.{stackup} "
            "The board does not say how fast this pair runs: full-speed USB (12 Mbit/s) and other slow "
            "links tolerate this; USB high-speed, Ethernet, HDMI and faster links may not.")


def check_pair_skew(snapshot: DesignSnapshot) -> list[Finding]:
    """Differential pairs whose two lines have clearly different estimated delays."""
    findings = []
    for p, n, a, b, guess in _routed_pairs(snapshot):
        skew = abs(a.delay_ps - b.delay_ps)
        if skew <= PAIR_SKEW_PS:
            continue
        longer = p if a.delay_ps > b.delay_ps else n
        findings.append(Finding(
            "hs.pair.skew", Severity.WARNING,
            f"Pair {p} / {n}: one line is about {skew:.0f} ps slower than the other", (), (p, n),
            f"Routed length {p} {a.length_mm:.1f} mm ({_vias(a.vias)}), {n} {b.length_mm:.1f} mm "
            f"({_vias(b.vias)}): an estimated {skew:.0f} ps difference, above the {PAIR_SKEW_PS:.0f} ps "
            f"this check allows." + _pair_caveat(guess, a.assumed or b.assumed),
            f"Shorten {longer} or lengthen the other line (a small meander near the mismatch) so both "
            "lines arrive together. If one line is not finished yet, finish routing it first."))
    return findings


def check_pair_vias(snapshot: DesignSnapshot) -> list[Finding]:
    """Differential pairs whose two lines use different layers or clearly different via counts."""
    findings = []
    for p, n, a, b, guess in _routed_pairs(snapshot):
        if abs(a.vias - b.vias) < PAIR_VIA_DIFF and a.layers == b.layers:
            continue
        # Ethernet line pairs run at 125 MBd (8 ns symbols) through magnetics: a via's ~10 ps never matters.
        if guess == "ethernet":
            continue
        findings.append(Finding(
            "hs.pair.vias", Severity.WARNING,
            f"Pair {p} / {n}: the two lines change layers differently", (), (p, n),
            f"{p}: {_vias(a.vias)}, track on {', '.join(sorted(a.layers))}; {n}: {_vias(b.vias)}, track on "
            f"{', '.join(sorted(b.layers))}. Each extra via or layer adds delay and a discontinuity to one "
            "line only." + _pair_caveat(guess, a.assumed or b.assumed),
            "Route both lines together on the same layers, with their vias side by side and the same "
            "number on each line."))
    return findings


# ================================================================ high-speed return path (routed copper)
# Read-only checks on DesignSnapshot.copper; silent for netlists/schematics (copper is None).
# Fast nets are copper.find_high_speed name guesses plus likely differential pairs, minus
# crystal/RTC nets (XTAL, XIN/XOUT, OSC, HSE/LSE, 32k): those are usually slow sine-ish
# oscillator lines where a return-path note is noise. No data rate or edge rate is known,
# so every finding is an estimate. Gaps are judged from stored fills sampled along each track.
# A stretch of fast route this long with no reference fill under it is reported. Shorter breaks
# (a pour cut around pads and vias near a chip) were judged harmless in every bench ruling (2026-11-05).
GAP_MM = 8.0
#                          (issue #62's rule of thumb, not measured)
GAP_STEP_MM = 0.5        # sample spacing along a track for the fill check
VIA_HOLE_MM = 0.5        # samples this close to one of the net's own vias sit in its antipad: skipped
RETURN_VIA_MM = 4.0      # return via must sit this close to the signal via. Layout guides ask for
#                          ~1 mm; 4 mm only catches clearly missing ones (rule of thumb, not measured: a
#                          ground via 3.3 mm away on a board with ground planes all round was judged fine).
STITCH_CAP_MM = 5.0      # a capacitor between two different reference nets this close counts as the return
VIA_TOUCH_MM = 0.25      # a track end this close to a via centre is connected to it
_CRYSTAL = re.compile(r"XTAL|XIN|XOUT|OSC|HSE|LSE|32K|RTC")
_ANTENNA = re.compile(r"ANTENNA|(?<![A-Z])ANT(?![A-Z])|PCB[_ ]?LOOP", re.IGNORECASE)
# NFC tags/readers drive a 13.56 MHz loop drawn in copper between two pins (LA/LB, AC0/AC1, ANT1/ANT2):
# that net is the antenna itself, and a plane under it would detune it.
_NFC = re.compile(r"NT3H|NTAG|PN5\d\d|PN7\d{3}|ST25|MFRC|CLRC|RC522|TRF79|M24LR|RF430|NFC", re.IGNORECASE)
_NFC_COIL_PIN = re.compile(r"(?:L[AB]|AC\d|ANT\w*|COIL\w*)(?:_\d+)?", re.IGNORECASE)
_SERIES = {"resistor", "capacitor", "inductor", "ferrite"}
_STALE_FILL = ("Planes are judged from the zone fills saved in the board; if zones changed since the "
               "last fill, refill them in KiCad (Edit > Fill All Zones) and re-run.")


_USB_PIN = re.compile(r"(?:^|[_ ])(?:USB[_ ]?)?D[+\-](?:$|[_ ])|(?:^|[_ ])USB[_ ]?D[PMN](?:$|[_ ])", re.IGNORECASE)


def _through_series(snapshot: DesignSnapshot, nets: set[str]) -> set[str]:
    """``nets`` plus those joined to them through series resistors, capacitors and inductors."""
    series = [comp.nets for comp in snapshot.components
              if part_kind(comp) in _SERIES and len(comp.nets) == 2 and not any(is_ground(n) or is_supply_name(n) for n in comp.nets)]
    while True:
        grown = nets | {net for pair in series if pair & nets for net in pair}
        if grown == nets:
            return nets
        nets = grown


def _usb_pin_nets(snapshot: DesignSnapshot) -> set[str]:
    """Nets on a pin named like a USB data line (D+, D-, USB_DP ...) and those behind its series parts,
    whatever the net is called (/GPIO19, /U5_IO2): the pin names say what a net named after an MCU pin is.
    A group the designer named otherwise (KBD_CLK on a USB-A socket used for PS/2, L_LINK_A on a USB-C
    socket used for RS-485) is not USB."""
    found: set[str] = set()
    for seed in {pin.net for comp in snapshot.components for pin in comp.pins
                 if _USB_PIN.search(pin.name) and not is_ground(pin.net) and not is_supply_name(pin.net)}:
        group = _through_series(snapshot, {seed})
        if not any(net_label(net) and not _USB_OR_PIN_NAME.search(net_label(net)) for net in group):
            found |= group
    return found


# Net labels that may sit on a USB data line: USB/D+/D-/DP/DM words, or a name taken from an MCU pin.
_USB_OR_PIN_NAME = re.compile(r"USB|D[+\-]|(?<![A-Z])U?D[PMN](?![A-Z])|D_?[PN](?![A-Z])|GPIO|(?<![A-Z])IO\d|"
                              r"(?<![A-Z])P[A-Z]?\d|(?:^|_)U\d+_")


# A net named CLK is a fast clock only with a source behind it: a crystal/oscillator part on the net, or
# a clock pin (CLK, XIN, REFCLK, MCLK ...) on an IC that is not a plain logic buffer or shift register.
# A GPIO that clocks a 74HC595 is slow however it is named. Board pads carry no pin names, so on a
# bare board only the crystal/oscillator evidence is available.
_XTAL_PART = re.compile(r"CRYSTAL|XTAL|OSCILLATOR|TCXO|VCXO|OCXO|RESONATOR|(?<![A-Z])XO(?![A-Z])", re.IGNORECASE)
_CLOCK_PIN = re.compile(r"CLK|CLKIN|XIN|XTAL\d?|OSC\d?|REFCLK|MCLK|BCLK|SCLK")
_LOGIC_IC = re.compile(r"(?<![A-Z0-9])(?:SN)?74[A-Z]{0,5}\d{2,4}|CD4\d{3}|HEF4\d{3}|595|TPIC6|STP\d{2}|TLC59|MBI5",
                       re.IGNORECASE)


def _clock_source_nets(snapshot: DesignSnapshot) -> set[str]:
    """Nets that touch a crystal/oscillator part or a clock pin of a non-logic IC."""
    nets: set[str] = set()
    for comp in snapshot.components:
        text = f"{comp.value} {comp.footprint.split(':')[-1]}"
        kind = part_kind(comp)
        if kind == "crystal" or (kind in {"ic", "other"} and _XTAL_PART.search(text)) or re.match(r"(?:OSC|XO|XTAL)\d", comp.reference, re.IGNORECASE):
            nets |= comp.nets
        elif kind == "ic" and not _LOGIC_IC.search(text):
            nets |= {pin.net for pin in comp.pins
                     if _CLOCK_PIN.fullmatch(re.sub(r"[^A-Z0-9]", "", pin.name.upper()))}
    return nets


def _fast_nets(snapshot: DesignSnapshot) -> dict[str, str]:
    """net -> interface guess (or "differential pair") for nets the return-path checks cover."""
    from .copper import find_high_speed   # copper imports this module
    copper = snapshot.copper
    found = find_high_speed({seg.net for seg in copper.segments if seg.net}, copper.net_classes)
    adapter = _adapter_nets(snapshot, found.pairs)
    sourced = _clock_source_nets(snapshot)
    guesses = {net: guess for net, guess in found.interfaces.items() if guess != "clock" or net in sourced}
    nets = ({net: "USB data" for net in _usb_pin_nets(snapshot)}
            | {net: "differential pair" for pair in found.pairs for net in pair} | guesses)
    return {net: guess for net, guess in nets.items() if not _CRYSTAL.search(net_label(net)) and net not in adapter
            and not is_ground(net) and not is_supply_name(net)
            and not _CHIP_SELECT.search(net_label(net)) and not _SLOW_LINE.search(net_label(net))
            and not (guess == "sdio/sd" and _undriven(snapshot, net))}


def _undriven(snapshot: DesignSnapshot, net: str) -> bool:
    """No chip on the net, directly or through series parts: only a card socket, pull-up and ESD (SD_DAT1/DAT2
    of a card run in SPI or 1-bit mode). Nothing switches it, so it is static. Needs the parts: a bare board says no."""
    nets = {net}
    for comp in snapshot.components:   # one hop through a series resistor (22-100 Ω); a pull-up is kΩ
        ends = two_terminal_nets(comp)
        ohms = parse_resistance(comp.value) if ends and net in ends and part_kind(comp) == "resistor" else None
        if ohms is not None and ohms <= 1000:
            nets |= set(ends)
    parts = [comp for comp in snapshot.components if comp.nets & nets]
    return bool(parts) and not any(part_kind(comp) in {"ic", "module"} and not _PAIR_ESD.search(f"{comp.value} {comp.footprint}")
                                   for comp in parts)


# USB-C configuration/sideband lines and Ethernet centre taps (common-mode termination) carry no fast data.
_SLOW_LINE = re.compile(r"(?<![A-Z])(?:USB_?)?CC\d?$|SBU\d?$|(?:^|_)CT(?:_|$)")
# Chip selects toggle once per transfer, so their return path is not what limits a link.
_CHIP_SELECT = re.compile(r"(?<![A-Z0-9])(?:N?CS\d?N?|N?SS|NSS|CE\d?)(?![A-Z0-9])")


def _antenna_nets(snapshot: DesignSnapshot) -> set[str]:
    """Nets on an antenna's pins, and those joined to them through series resistors, capacitors and
    inductors (a matching network, an EMC filter). Antennas sit over a deliberate copper keep-out."""
    loops = {pin.net for comp in snapshot.components if _NFC.search(f"{comp.value} {mpn_of(comp) or ''}")
             for pin in comp.pins if pin.net and (_NFC_COIL_PIN.fullmatch(pin.name) or _ANTENNA.search(net_label(pin.net)))}
    return _through_series(snapshot, loops | {net for comp in snapshot.components
                                             if re.match(r"(AE|ANT)\d*$", comp.reference, re.IGNORECASE) or _ANTENNA.search(f"{comp.value} {comp.footprint}")
                                             for net in comp.nets if not is_ground(net)})


def _inside(points, polygon):
    """Even-odd ray cast of (k, 2) points against one fill outline. KiCad bridges a fill's holes
    into its outline, so points in an antipad or cut-out come out as outside."""
    import numpy as np
    a, b = polygon, np.roll(polygon, -1, axis=0)
    x, y = points[:, :1], points[:, 1:]
    dy = b[:, 1] - a[:, 1]
    cross = ((a[:, 1] > y) != (b[:, 1] > y)) & (
        x < a[:, 0] + (y - a[:, 1]) * (b[:, 0] - a[:, 0]) / np.where(dy == 0, 1e-12, dy))
    return cross.sum(1) % 2 == 1


def _gaps(seg, polygons, holes, min_mm: float = GAP_MM) -> list[tuple[float, tuple[float, float]]]:
    """(length, start) of each stretch of ``seg`` longer than min_mm with no fill polygon under it.

    ponytail: per segment and along the chord for arcs, so a gap that starts on one track and
    ends on the next is two stretches; chain segments if that misses real crossings."""
    import numpy as np
    n = max(int(seg.length_mm / GAP_STEP_MM), 1)
    pts = np.array(seg.start) + np.outer((np.arange(n) + 0.5) / n, np.subtract(seg.end, seg.start))
    covered = np.zeros(n, bool)
    for lo, hi, polygon in polygons:
        box = np.all((pts >= lo) & (pts <= hi), axis=1) & ~covered
        if box.any():
            covered[box] = _inside(pts[box], polygon)
    skip = np.zeros(n, bool)
    for hole in holes:
        skip |= np.hypot(*(pts - hole).T) <= VIA_HOLE_MM
    step, stretches, run, start = seg.length_mm / n, [], 0, None
    for i in range(n + 1):
        if i < n and skip[i]:
            continue
        if i < n and not covered[i]:
            start = start if run else tuple(float(v) for v in pts[i])
            run += 1
            continue
        if run * step > min_mm:
            stretches.append((run * step, start))
        run = 0
    return stretches


def check_return_plane(snapshot: DesignSnapshot) -> list[Finding]:
    """Fast nets with a stretch of route that has no ground/supply fill under it (issue #62).

    The reference is the nearest plane layer; when the board has no plane, the nearest layer
    with any ground/supply fill (a local pour under a USB pair counts). A layer that is a plane
    by KiCad type but has no stored fill is trusted, and tracks on a plane layer are skipped."""
    import numpy as np
    copper = snapshot.copper
    if copper is None or not copper.models:
        return []
    if any(is_ground(net) or is_supply_name(net) for net in copper.unfilled_nets):
        return []  # a ground/supply zone was saved unfilled: where the planes reach is unknown
    antennas = _antenna_nets(snapshot)
    # Full-speed USB (12 Mbit/s, several-ns edges) works without a plane under it: not reported.
    nets = {net: guess for net, guess in _fast_nets(snapshot).items()
            if net not in antennas and not _full_speed_usb(snapshot, net, net)}
    fills: dict[str, list] = defaultdict(list)
    for zone in copper.zones:
        if is_ground(zone.net) or is_supply_name(zone.net):
            outline = np.array(zone.points, dtype=float)
            fills[zone.layer].append((outline.min(0), outline.max(0), outline))
    holes: dict[str, list] = defaultdict(list)
    for via in copper.vias:
        holes[via.net].append(via.position)
    lengths: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    gaps: dict[str, list] = defaultdict(list)
    for seg in copper.segments:
        tick()
        model = copper.models.get(seg.layer)
        if seg.net not in nets or model is None or seg.layer in copper.planes:
            continue
        if model.kind == "unreferenced":
            refs = _nearest(copper, seg.layer, [name for name in fills if name != seg.layer])
            if not refs:
                lengths[seg.net][seg.layer] += seg.length_mm
                continue
        else:
            refs = _references(copper, seg.layer)
        polygons = [polygon for ref in refs for polygon in fills.get(ref, ())]
        for length, start in _gaps(seg, polygons, holes[seg.net]) if polygons else ():
            gaps[seg.net].append((seg.layer, refs, length, start))
    findings = []
    units = _pair_units(copper)
    for group in sorted({units.get(net, (net,)) for net in gaps}):
        here = [net for net in group if net in gaps]
        rows = [row for net in here for row in gaps[net]]
        total = max(sum(row[2] for row in gaps[net]) for net in here)
        layer, refs, longest, (x, y) = max(rows, key=lambda row: row[2])
        findings.append(Finding(
            "hs.return.no_plane", Severity.WARNING,
            f"{_label(here)} ({nets[here[0]]}) {'run' if len(here) > 1 else 'runs'} {total:.1f} mm with no "
            f"reference fill under {'them' if len(here) > 1 else 'it'}",
            nets=tuple(here),
            evidence=f"{len(rows)} stretch{'es' if len(rows) > 1 else ''} longer than {GAP_MM:g} mm "
                     f"{'have' if len(rows) > 1 else 'has'} no ground/supply fill on "
                     f"{', '.join(sorted(refs, key=copper.layers.index))} under it; the longest, "
                     f"{longest:.1f} mm on {layer}, starts at {x:.2f}, {y:.2f} mm. The return current "
                     f"has to detour around the gap. {_STALE_FILL} Estimate from net names; the data "
                     "rate is not known.",
            fix="Extend the ground pour under the whole route, or move the line over solid copper. If it "
                "must cross a split between two planes, add a stitching capacitor across it next to the line."))
    for group in sorted({units.get(net, (net,)) for net in lengths}):
        here = [net for net in group if net in lengths]
        shown = "; ".join(f"{net_label(net) or net}: " + ", ".join(f"{layer} {length:.1f} mm" for layer, length
                                                                    in sorted(lengths[net].items())) for net in here)
        findings.append(Finding(
            "hs.return.no_plane", Severity.WARNING,
            f"{_label(here)} ({nets[here[0]]}) {'have' if len(here) > 1 else 'has'} no reference plane under "
            f"{'them' if len(here) > 1 else 'it'}",
            nets=tuple(here),
            evidence=f"Routed on {shown}. No layer of this board was judged a solid ground/supply plane "
                     "(an inner power layer, or a ground/supply fill covering half the board), so the "
                     f"return current has no defined path. {_STALE_FILL} Estimate from net names; "
                     "the data rate is not known.",
            fix="Give the line a solid ground reference: a ground pour on the adjacent layer under its "
                "whole route (on a 2-layer board, the other side), or move it next to a plane layer."))
    return findings


def _pair_units(copper) -> dict[str, tuple[str, ...]]:
    """net -> (positive, negative) for both lines of each likely differential pair: reported as one finding."""
    from .copper import find_high_speed   # copper imports this module
    pairs = find_high_speed({seg.net for seg in copper.segments if seg.net}, copper.net_classes).pairs
    return {net: tuple(pair) for pair in pairs for net in pair}


def _label(nets) -> str:
    return " / ".join(net_label(net) or net for net in nets)


def _references(copper, layer: str) -> frozenset[str]:
    """Nearest plane layer(s) by layer order (ties keep both); a plane layer references itself."""
    if layer in copper.planes:
        return frozenset([layer])
    return _nearest(copper, layer, copper.planes)


def _nearest(copper, layer: str, candidates) -> frozenset[str]:
    """Candidate layer(s) nearest ``layer`` by layer order (ties keep both); empty when none."""
    index = copper.layers.index(layer)
    gaps = {name: abs(copper.layers.index(name) - index) for name in candidates}
    return frozenset(name for name, gap in gaps.items() if gap == min(gaps.values()))


def _fill_net(copper, layer: str, point, cache: dict) -> str | None:
    """Ground/supply net of the stored fill nearest ``point`` on ``layer``; None when it has none.

    A via's own antipad is a hole bridged into the fill outline, so the nearest fill edge is
    the plane around it."""
    import numpy as np
    if layer not in cache:
        cache[layer] = [(zone.net, np.array(zone.points, dtype=float)) for zone in copper.zones
                        if zone.layer == layer and (is_ground(zone.net) or is_supply_name(zone.net))]
    best, net = float("inf"), None
    p = np.array(point, dtype=float)
    for name, a in cache[layer]:
        d = np.roll(a, -1, axis=0) - a
        t = np.clip(((p - a) * d).sum(1) / np.maximum((d * d).sum(1), 1e-12), 0, 1)
        gap = float(np.min(np.hypot(*(a + d * t[:, None] - p).T)))
        if gap < best:
            best, net = gap, name
    return net


def check_return_vias(snapshot: DesignSnapshot) -> list[Finding]:
    """Fast-net vias between layers with different reference planes and no return path close by:
    no via of the plane net (ground when unknown), or, when the two planes are different nets,
    no capacitor between them. That last case needs pad positions, so netlist-only parts skip it."""
    copper = snapshot.copper
    if copper is None or not copper.planes:
        return []
    # Only lines whose edges are fast enough for a via's return detour to matter: differential pairs (USB high
    # speed, HDMI, PCIe, MIPI ...) and RF. Not full-speed USB (12 Mbit/s), Ethernet line pairs (125 MBd behind
    # magnetics), SD/QSPI buses or single-ended clocks: nanosecond edges do not notice a few mm of detour.
    from .copper import find_high_speed   # copper imports this module
    paired = {net for pair in find_high_speed({seg.net for seg in copper.segments if seg.net},
                                              copper.net_classes).pairs for net in pair}
    nets = {net: guess for net, guess in _fast_nets(snapshot).items()
            if (net in paired or guess == "rf") and guess != "ethernet" and not _full_speed_usb(snapshot, net, net)}
    ends: dict[str, list] = defaultdict(list)
    for seg in copper.segments:
        if seg.net in nets:
            ends[seg.net] += [(seg.start, seg.layer), (seg.end, seg.layer)]
    caps = [(frozenset(pair), [pin.position_mm for pin in comp.pins if pin.position_mm])
            for comp in snapshot.components
            if part_kind(comp) == "capacitor" and (pair := two_terminal_nets(comp))]
    positioned = any(points for _, points in caps)
    cache: dict = {}
    findings = []
    places: dict[tuple[tuple[str, ...], str, str], list] = defaultdict(list)   # one finding per pair (or net) and kind
    units = _pair_units(copper)
    for via in copper.vias:
        if via.net not in nets:
            continue
        tick()
        layers = {layer for point, layer in ends[via.net]
                  if layer in via.layers and dist(point, via.position) <= VIA_TOUCH_MM}
        refs = [_references(copper, layer) for layer in layers]
        if len(layers) < 2 or not all(refs) or frozenset.intersection(*refs):
            continue   # no layer change, no plane at all (hs.return.no_plane), or a shared plane
        planes = sorted(frozenset.union(*refs), key=copper.layers.index)
        plane_nets = {net for net in (_fill_net(copper, plane, via.position, cache) for plane in planes) if net}
        at = f"{via.position[0]:.2f}, {via.position[1]:.2f} mm"
        label = net_label(via.net) or via.net
        hops = " to ".join(sorted(layers, key=copper.layers.index))
        if len(plane_nets) > 1:
            if not positioned or any(pair <= plane_nets and any(dist(p, via.position) <= STITCH_CAP_MM
                                                                for p in points) for pair, points in caps):
                continue
            shown = " and ".join(sorted(plane_nets))
            places[(units.get(via.net, (via.net,)), "split", shown)].append(
                (at, f"{label} via {hops} at {at}: the layers reference {', '.join(planes)} ({shown})", via.net))
            continue
        near = [other for other in copper.vias if other is not via and set(planes) <= set(other.layers)
                and (other.net in plane_nets if plane_nets else is_ground(other.net))
                and dist(other.position, via.position) <= RETURN_VIA_MM]
        if near:
            continue
        shown = next(iter(plane_nets)) if plane_nets else "ground"
        places[(units.get(via.net, (via.net,)), "via", shown)].append(
            (at, f"{label} via {hops} at {at}: from a layer referenced to {planes[0]} to one referenced to "
                 f"{planes[-1]}", via.net))
    for (group, kind, shown), rows in places.items():
        here = tuple(net for net in group if any(row[2] == net for row in rows))
        label, net = _label(here), here
        where = rows[0][0] if len(rows) == 1 else f"{len(rows)} places"
        listed = "; ".join(text for _, text, _ in rows[:4]) + ("; ..." if len(rows) > 4 else "")
        if kind == "split":
            findings.append(Finding(
                "hs.return.via", Severity.WARNING,
                f"{label} {'change' if len(here) > 1 else 'changes'} reference from {shown} at {where}",
                nets=net,
                evidence=f"{listed}. A ground via cannot carry the return between different "
                         f"nets, and no capacitor between {shown} is within {STITCH_CAP_MM:g} mm. {_STALE_FILL} "
                         "Estimate; the data rate is not known.",
                fix=f"Add a stitching capacitor (e.g. 100 nF) between {shown} next to each via, or keep the "
                    "line on layers that reference the same plane."))
        else:
            findings.append(Finding(
                "hs.return.via", Severity.WARNING,
                f"{label} {'change' if len(here) > 1 else 'changes'} layers with no {shown} via nearby at {where}",
                nets=net,
                evidence=f"{listed}. No {shown} via joining those planes is within "
                         f"{RETURN_VIA_MM:g} mm, so the return current detours to the nearest one. {_STALE_FILL} "
                         "Estimate; the data rate is not known.",
                fix=f"Place a {shown} via right next to each signal via (one per via, or one shared by a pair)."))
    return findings


def _sibling(module: str, name: str) -> Check:
    """A check in a rules module that imports this one: looked up on first use, so there is no import cycle."""
    return lambda snapshot: getattr(import_module(f"{__package__}.{module}"), name)(snapshot)


def _signal(name: str) -> Check:
    """Check from rules_signal, bound late because that module imports this one."""
    def run(snapshot: DesignSnapshot) -> list[Finding]:
        from . import rules_signal
        return getattr(rules_signal, name)(snapshot)
    run.__name__ = name
    return run


RULES: dict[str, Check] = {
    "decoupling": check_decoupling,
    "i2c": check_i2c_pullups,
    "led": check_led_resistors,
    "net": check_single_pin_nets,
    "pin": check_floating_inputs,
    "duplicate": check_duplicate_parts,
    "connector": check_connector_protection,
    "connector.usbc_cc_missing": check_usbc_cc,
    "value": check_values,
    "coverage": check_coverage,
    "power.vcap_missing": _sibling("rules_power", "check_vcap_missing"),
    "power.reg_out_cap_missing": _sibling("rules_power", "check_reg_out_cap_missing"),
    "power.bootstrap_cap_missing": _sibling("rules_power", "check_bootstrap_cap_missing"),
    "power.exposed_pad_floating": _sibling("rules_power", "check_exposed_pad_floating"),
    "rtc.vbat_unconnected": _sibling("rules_power", "check_rtc_vbat_unconnected"),
    "polarity.reversed": lambda snapshot: rules_polarity.check_polarity_reversed(snapshot),
    "polarity.mosfet_topology": lambda snapshot: rules_polarity.check_mosfet_topology(snapshot),
    "power.mounting_hole_rail": lambda snapshot: rules_polarity.check_mounting_hole_rail(snapshot),
    "power.rail_voltage_mismatch": lambda snapshot: rules_polarity.check_rail_voltage_mismatch(snapshot),
    "crystal.load_caps_missing": _signal("check_crystal_load_caps"),
    "crystal.load_caps_value": _signal("check_crystal_load_caps_value"),
    "usb.dp_dn_swapped": _signal("check_usb_dp_dn_swapped"),
    "bus.polarity_swapped": _signal("check_bus_polarity_swapped"),
    "net.output_contention": _signal("check_output_contention"),
    "uart.tx_to_tx": _signal("check_uart_tx_to_tx"),
    "power.divider_voltage": _sibling("rules_tables", "check_divider_voltage"),
    "mcu.strap_pins": _sibling("rules_tables", "check_strap_pins"),
    "power.ldo_dropout": _sibling("rules_tables", "check_ldo_dropout"),
    "protection.tvs_standoff": _sibling("rules_tables", "check_tvs_standoff"),
    "part.mpn_value_mismatch": _sibling("rules_parts", "check_mpn_value_mismatch"),
    "part.footprint_kind_mismatch": _sibling("rules_parts", "check_footprint_kind_mismatch"),
    "part.polarized_symbol": _sibling("rules_parts", "check_polarized_symbol"),
    "part.pinout_mismatch": _sibling("rules_parts", "check_pinout_mismatch"),
    "part.diode_type_mismatch": _sibling("rules_parts", "check_diode_type_mismatch"),
    "value.nonstandard": _sibling("rules_parts", "check_nonstandard_value"),
    "cap.voltage_rating": _sibling("rules_ratings", "check_cap_voltage_rating"),
    "resistor.power_rating": _sibling("rules_ratings", "check_resistor_power_rating"),
    "usb.vbus_capacitance": _sibling("rules_ratings", "check_vbus_capacitance"),
    "inductive.flyback_missing": _sibling("rules_ratings", "check_flyback_missing"),
    "relay.coil_voltage": _sibling("rules_ratings", "check_relay_coil_voltage"),
    "pin.power_unconnected": _sibling("rules_ratings", "check_power_unconnected"),
    "power.rail_split": _sibling("rules_ratings", "check_rail_split"),
    "usb.esd_missing": _sibling("rules_ratings", "check_usb_esd"),
    "usb.shield_floating": _sibling("rules_ratings", "check_usb_shield"),
    "cap.dc_bias": _sibling("rules_ratings", "check_cap_dc_bias"),
    "mcu.backup_pin_source": _sibling("rules_circuit", "check_backup_pin_source"),
    "mcu.aref_on_supply": _sibling("rules_circuit", "check_aref_on_supply"),
    "connector.qwiic_pinout": _sibling("rules_ratings", "check_qwiic_pinout"),
    "transistor.p_low_side": _sibling("rules_ratings", "check_p_low_side"),
    "power.bypass_pin_cap": _sibling("rules_ratings", "check_bypass_pin_cap"),
    "pin.reserved_to_ground": _sibling("rules_ratings", "check_reserved_pins"),
    "led.current_high": _sibling("rules_circuit", "check_led_current_high"),
    "logic.level_mismatch": _sibling("rules_circuit", "check_level_mismatch"),
    "mosfet.gate_pulldown_missing": _sibling("rules_circuit", "check_gate_pulldown_missing"),
    "i2c.address_conflict": _sibling("rules_circuit", "check_i2c_address_conflict"),
}

# Slower checks that need the routed copper (read_board(copper=True)); run on request via run_heavy.
HEAVY_RULES: dict[str, Check] = {
    "hs.pair.skew": check_pair_skew,
    "hs.pair.vias": check_pair_vias,
    "hs.return.no_plane": check_return_plane,
    "hs.return.via": check_return_vias,
    "pcb.exposed_pad_open": _sibling("rules_copper", "check_exposed_pad_open"),
    "pcb.mains_spacing": _sibling("rules_copper", "check_mains_spacing"),
    "pcb.thermal_vias_missing": _sibling("rules_copper", "check_thermal_vias_missing"),
    "pcb.inner_layers_empty": _sibling("rules_copper", "check_inner_layers_empty"),
    "pcb.fast_net_on_plane": _sibling("rules_copper", "check_fast_net_on_plane"),
}

# Extra check providers: callables (snapshot) -> list[Finding], run after RULES.
# Registering one is a single line, e.g. for the BOM checks on feat/bom-parts:
#     register_provider(bom.bom_findings)   # bom_findings(snapshot, parts_db=None)
EXTRA_PROVIDERS: list[Check] = []


def register_provider(provider: Check) -> Check:
    if provider not in EXTRA_PROVIDERS:
        EXTRA_PROVIDERS.append(provider)
    return provider


def sort_findings(findings: Iterable[Finding]) -> list[Finding]:
    unique = list(dict.fromkeys(findings))
    return sorted(unique, key=lambda item: (SEVERITY_ORDER[item.severity], item.rule, item.refs,
                                            item.nets, item.title))


# Two separate reasons a rule shows as Info:
#  - BETA_RULES: not yet precise enough to warn (see below); restore the severity once proven.
#  - INFO_RULES: the board works without the fix, so Info is the right severity even at full precision.
# Rules that break or misbehave the board (value.zero_ohm_short, led.no_resistor, i2c.pullup.*,
# net.label_scope, ...) are in neither set and keep their Warning/Error (BETA ones are still demoted).
INFO_RULES = frozenset({"decoupling.far", "decoupling.missing", "value.missing", "connector.power_unprotected",
                        "hs.pair.skew", "hs.pair.vias", "hs.return.no_plane", "hs.return.via",
                        "fit.pitch", "fit.unverified"})

# Below the 80% bar on held-out boards (2026-10 benchmark; again in the 2026-12 rounds, see
# docs/benchmarks/beta-rules-2026-12.md): shown as notes, not warnings, until a held-out round proves them.
# Remove a rule here to restore its severity. decoupling.missing left after round D and came back once a later
# held-out round did not confirm it; it is in INFO_RULES too, so it is Info either way.
BETA_RULES = frozenset({"decoupling.missing", "i2c.pullup.missing",
                        "net.single_pin", "pin.input_floating",
                        # High-speed checks: measured 2026-12 on 1,055 held-out boards (blind rulings,
                        # docs/benchmarks/heavy-rules-2026-12.md): no_plane 11/31, via 8/28, pair.vias 1/30,
                        # pair.skew 1/4 real. After the false-alarm fixes, a fresh round of 1,018 boards: via 10/35,
                        # no_plane 4/27, pair.vias 0/21, pair.skew 1/2. Mostly true but harmless: the board does not
                        # say how fast a line runs.
                        "hs.pair.skew", "hs.pair.vias", "hs.return.no_plane", "hs.return.via",
                        # Footprint-fit checks: same round, pad_count 1/9 and pin_order 0/4 real; pitch, layout and
                        # mount_type gave no finding on the held-out boards (unmeasured). Fresh round: 1 pad_count and
                        # 1 mount_type finding, neither real (EasyEDA refused most part lookups, so n is tiny).
                        "fit.pad_count", "fit.mount_type", "fit.layout", "fit.pitch", "fit.pin_order",
                        "fit.unverified",
                        # PCB copper checks (2026-11): not yet measured on unseen boards.
                        "pcb.exposed_pad_open", "pcb.mains_spacing", "pcb.thermal_vias_missing", "pcb.schematic_mismatch",
                        "pcb.track_width", "pcb.inner_layers_empty",
                        # Rail-name check (2026-11): not yet measured on unseen boards.
                        "power.rail_split", "connector.qwiic_pinout", "transistor.p_low_side",
                        "power.bypass_pin_cap", "protection.tvs_standoff",
                        # Never measured, and often caused by the symbol rather than the board (2027-01).
                        "net.output_contention", "power.rail_voltage_mismatch", "power.vcap_missing",
                        "power.mounting_hole_rail",
                        "value.dnp_not_marked", "part.pinout_mismatch",
                        # Contributor rule (b7f4360): 0/1 on holdout4, not yet measured further.
                        "connector.usbc_cc_missing",
                        # USB port ESD (2026-12): keyed on 14 seen boards as other:usb-esd-missing, never acceptable.
                        "usb.esd_missing", "mcu.backup_pin_source", "usb.shield_floating",
                        "cap.dc_bias",
                        # 2026-12-04: keyed on 3 seen boards as other:aref-tied-to-vcc, never acceptable.
                        "mcu.aref_on_supply",
                        # Placement check: right about 3 in 10 times on boards whose reviewers judged
                        # placement (holdouts 3-5, 2026-11); the distance does not separate real from noise.
                        "decoupling.far"})

# The light BETA rules: right 2 of 9 times on fresh boards, so they show as Info notes
# that run_rules can leave out when asked (include_experimental=False). The heavy hs.*/fit.* rules are opt-in already and keep their note behaviour.
EXPERIMENTAL_RULES = frozenset(rule for rule in BETA_RULES if not rule.startswith(("hs.", "fit.", "pcb.")))


# The heavy checks stop at this limit and say which ones did not finish (a check never hangs the window).
HEAVY_TIME_LIMIT_S = 120.0


class TimeLimit(Exception):
    """The heavy checks ran past their time limit (raised by tick() inside long loops)."""


_clock = threading.local()


def tick() -> None:
    """Called inside the long loops of heavy checks: raises TimeLimit once run_heavy's deadline has passed."""
    end = getattr(_clock, "end", None)
    if end is not None and time.monotonic() > end:
        raise TimeLimit


# Shown under the "Heavy checks" heading: every hs.*/fit.* rule is still experimental (BETA_RULES).
HEAVY_NOTE = ("Experimental: these notes are often wrong or harmless. "
              "Many are true but harmless, because the board does not say how fast each signal runs. "
              "Treat them as places to look, not errors.")


def experimental_note(count: int) -> str:
    return f"{count} beta note{'s' if count != 1 else ''} hidden (Setup → Hide beta checks is on)"


def _run(checks: dict[str, Check], snapshot: DesignSnapshot, providers: Iterable[Check],
         deadline: float | None = None) -> list[Finding]:
    findings: list[Finding] = []
    stopped: list[str] = []
    for name, check in [*checks.items(), *((getattr(provider, "__name__", "extra"), provider)
                                           for provider in providers)]:
        if deadline is not None and time.monotonic() > deadline:
            stopped.append(name)
            continue
        try:
            findings.extend(check(snapshot))
        except TimeLimit:
            stopped.append(name)
        except Exception as exc:  # a check bug must not block the rest of the audit
            findings.append(Finding("audit.check_failed", Severity.INFO,
                                    f"The {name} check could not run", evidence=str(exc) or type(exc).__name__))
    if stopped:
        findings.append(Finding(
            "audit.time_limit", Severity.INFO,
            f"Heavy checks stopped at the time limit; {len(stopped)} did not finish",
            evidence=f"Not finished on this board: {', '.join(stopped)}. These report nothing this time; "
                     "every other heavy result shown is complete. Nothing on the board was changed.",
            fix="Run heavy checks again with fewer programs open. If they stop again, this board is larger "
                "than these checks can cover in the time allowed."))
    return sort_findings([replace(item, severity=Severity.INFO) if item.rule in BETA_RULES or item.rule in INFO_RULES
                          else item
                          for item in findings])


def run_rules(snapshot: DesignSnapshot, providers: Iterable[Check] | None = None,
              include_experimental: bool = True, hidden: list[Finding] | None = None) -> list[Finding]:
    """The light built-in checks plus extra providers, sorted by severity.

    A failing check never hides the others: it becomes an INFO finding. Findings of
    EXPERIMENTAL_RULES are left out (appended to `hidden` if given) when include_experimental is False.
    """
    found = _run(RULES, snapshot, EXTRA_PROVIDERS if providers is None else providers)
    if include_experimental:
        return found
    if hidden is not None:
        hidden.extend(item for item in found if item.rule in EXPERIMENTAL_RULES)
    return [item for item in found if item.rule not in EXPERIMENTAL_RULES]


def run_heavy(snapshot: DesignSnapshot, providers: Iterable[Check] | None = None,
              time_limit_s: float | None = HEAVY_TIME_LIMIT_S) -> list[Finding]:
    """The heavy checks (HEAVY_RULES) plus providers; no providers by default. Checks still running at
    time_limit_s stop (see tick) and one audit.time_limit note names them; None means no limit."""
    _clock.end = None if time_limit_s is None else time.monotonic() + time_limit_s
    try:
        return _run(HEAVY_RULES, snapshot, providers or (), _clock.end)
    finally:
        _clock.end = None


def saving_total(findings: Iterable[Finding]) -> Decimal:
    return -sum((item.cost_delta for item in findings
                 if item.cost_delta is not None and item.cost_delta < 0), Decimal("0"))


def summarize(findings: list[Finding]) -> str:
    """One line such as "3 errors · 2 warnings · est. $0.42/board saving"."""
    if not findings:
        return "No issues found by the built-in checks"
    names = {Severity.ERROR: ("error", "errors"), Severity.WARNING: ("warning", "warnings"),
             Severity.SAVING: ("saving", "savings"), Severity.INFO: ("note", "notes")}
    parts = []
    for severity, (one, many) in names.items():
        count = sum(item.severity == severity for item in findings)
        if count:
            parts.append(f"{count} {one if count == 1 else many}")
    saving = saving_total(findings)
    if saving > 0:
        parts.append(f"est. ${saving:.2f}/board saving")
    return " · ".join(parts)

