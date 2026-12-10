"""Part facts a netlist cannot show: pins a datasheet lets stay unconnected.

A KiCad netlist says a pin is an input and that nothing drives it, but not that the chip pulls it up inside, that
the datasheet allows it to float, that the pin is really an output the symbol mistypes, or that it is not bonded.
``pin.input_floating`` and ``net.single_pin`` look pins up here before reporting them.

Rules for entries:
- ``part`` is matched (search, upper case) on the part's value, MPN and footprint name; anchor it so it does not
  catch other families.
- ``pins`` are pin-name tokens: a pin whose name, split at non-alphanumerics, contains one of them matches. Only the
  listed pins: any other open input of the same part is still reported.
- ``kind`` says why the pin may stay open: ``pull-up`` / ``pull-down`` (internal resistor or current source),
  ``open-ok`` (the datasheet allows or documents the open state: a level of a multi-level pin, an optional
  function), ``output`` (an output or open-drain flag some symbols type as input), ``no-connect`` (not bonded on
  that part).
- ``source`` names the document (and section or table) that states it. Entries come from datasheets, never from
  how a board happened to use the part.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re

KINDS = ("pull-up", "pull-down", "open-ok", "output", "no-connect")


@dataclass(frozen=True)
class PartFact:
    part: re.Pattern[str]
    pins: frozenset[str]
    kind: str
    source: str


def _fact(part: str, pins, kind: str, source: str) -> PartFact:
    if kind not in KINDS:
        raise ValueError(kind)
    return PartFact(re.compile(part), frozenset(pin.upper() for pin in pins), kind, source)


# Entries kept from the earlier _OPEN_OK_BY_PART table (each was checked against its datasheet when added).
PART_FACTS: tuple[PartFact, ...] = (
    _fact(r"(?<![A-Z0-9])24[A-Z]{1,3}\d{1,4}|AT24|CAT24|FM24|M24[A-Z]?\d", {"A0", "A1", "A2", "E0", "E1", "E2", "WP", "WC"},
          "pull-down", "I2C EEPROM/FRAM datasheets (AT24Cxx, CAT24, FM24, M24): address and write-protect inputs have "
          "internal pull-downs"),
    _fact(r"CH34[01]", {"CTS", "DSR", "RI", "DCD", "R232"}, "pull-up",
          "WCH CH340/CH341 datasheet pin table: modem inputs have internal pull-ups, R232 an internal pull-down"),
    _fact(r"CP210\d|FT23[012]", {"CTS", "DSR", "RI", "DCD"}, "pull-up",
          "Silicon Labs CP210x / FTDI FT23x datasheets: modem-control inputs have internal pull-ups"),
    _fact(r"TPS709", {"EN"}, "pull-up",
          "TI TPS709 datasheet: EN is pulled high by a 300-nA current source; EN can be left floating"),
    _fact(r"DRV8316", {"MODE", "GAIN", "SLEW", "OCP", "SR"}, "open-ok",
          "TI DRV8316 datasheet (hardware variant): four-level configuration inputs, Hi-Z is one level"),
    _fact(r"BQ769[45]2", {"TS3", "DCHG", "DDSG", "FUSE", "PCHG", "PDSG"}, "open-ok",
          "TI BQ76942/BQ76952 datasheet: multifunction pins stay disabled in the default configuration"),
    _fact(r"STM32", {"NRST"}, "pull-up", "ST STM32 datasheets: NRST has an internal pull-up (RPU, about 40 kOhm)"),
    _fact(r"RP2040|RP2350", {"RUN"}, "pull-up", "Raspberry Pi RP2040/RP2350 datasheet: RUN has an internal pull-up"),
    _fact(r"SX126\d", {"NRESET"}, "pull-up", "Semtech SX1261/2 datasheet: NRESET has an internal pull-up"),
    _fact(r"LM386", {"GAIN"}, "open-ok", "TI LM386 datasheet: GAIN pins open give the default gain of 20"),
    _fact(r"(?<!\d)[NS]?E?555|LM555|TLC555|ICM7555|7555", {"CV", "CONT", "CTRL", "CONTROL"}, "open-ok",
          "555 timer datasheets: CONTROL only takes an optional 10 nF decoupling capacitor"),
    _fact(r"ULN200[1-4]|ULN2803|TBD627\d\d",
          {f"{p}{n}" for p in ("I", "IN", "") for n in range(1, 9)} | {f"{n}B" for n in range(1, 9)}, "pull-down",
          "TI ULN2003A / Toshiba TBD62783 datasheets: each input has an internal resistor to ground"),
    _fact(r"CP2102N", {"RSTB", "RST"}, "pull-up", "Silicon Labs CP2102N datasheet: RSTb has an internal pull-up"),
    _fact(r"ESP32-WRO(?:OM|VER)", {"VP", "VN", "I34", "I35", "I36", "I39", "GPI34", "GPI35", "GPI36", "GPI39"}, "open-ok",
          "Espressif ESP32-WROOM/WROVER datasheets, pin definitions: SENSOR_VP/VN (GPIO36/39) and GPIO34/35 are "
          "input-only GPIOs, spare ones may stay open like any unused GPIO"),
    _fact(r"RTL8201", {"TXD2", "TXD3"}, "pull-down", "Realtek RTL8201 datasheet: TXD2/TXD3 (MII only) have pull-downs"),
    _fact(r"BTS79\d\d|BTN79\d\d|IBT-?2", {"IS"}, "output", "Infineon BTS7960 datasheet: IS is the current-sense output"),
    _fact(r"DRV8833", {"AIN1", "AIN2", "BIN1", "BIN2"}, "pull-down",
          "TI DRV8833 datasheet: logic inputs have internal pull-downs"),
    _fact(r"BQ2407[24]", {"ITERM", "TMR"}, "open-ok",
          "TI BQ2407x datasheet: ITERM and TMR left open select the default termination current and timers"),
    _fact(r"ATMEGA(?:48|88|168|328)", {"ADC6", "ADC7"}, "open-ok",
          "Microchip ATmega48-328 datasheet: ADC6/ADC7 (TQFP/QFN) are analog-only, with no digital input buffer"),
    _fact(r"MCP2515", {"TX0RTS", "TX1RTS", "TX2RTS"}, "pull-up",
          "Microchip MCP2515 datasheet: TXnRTS inputs have internal pull-ups"),
    _fact(r"SHT3\d", {"RESET", "NRESET"}, "pull-up",
          "Sensirion SHT3x datasheet: nRESET has an internal pull-up; leave it floating if unused"),
    _fact(r"SPX3819", {"BYP"}, "open-ok", "MaxLinear SPX3819 datasheet: BYP is an optional noise-bypass capacitor pin"),
    # --- added 2026-12 (part-facts database); each checked against the cited document ---
    # Regulator enables that float to "on" (an always-on rail needs no connection).
    _fact(r"TPS54(?:3[01]|50|10)(?!\d)", {"ENA", "EN"}, "pull-up",  # some symbols name ENA "EN"
          "TI TPS5430/31 SLVS632K, TPS5450 SLVS757E, TPS5410 SLVS675E, pin functions: 'Float the pin to enable'"),
    _fact(r"TPS54[35]31(?!\d)", {"EN"}, "pull-up",
          "TI TPS54331 SLVS839H / TPS54531 SLVSBI5B, Enable: 'internal pull-up current source ... operating when EN "
          "is floating'"),
    _fact(r"TPS54202(?!H)", {"EN"}, "pull-up",
          "TI TPS54202 SLVSD26B pin functions: 'Float the EN pin to enable' (not TPS54202H: EN pull-down)"),
    _fact(r"LM2596", {"ON", "OFF"}, "open-ok",
          "TI LM2596 SNVS124G, shutdown: 'the ON/OFF pin can be wired to the ground pin or it can be left open' "
          "(not LM2576: 'must not be left open')"),
    _fact(r"MP1584", {"EN"}, "pull-up",
          "MPS MP1584 datasheet r1.1, EN: 'When floating, EN is pulled up ... by an internal 1uA current source'"),
    _fact(r"TPS6108[89]", {"MODE"}, "open-ok",
          "TI TPS61088 SLVSCM8D pin 13 MODE: left floating = PFM at light load, grounded = forced PWM"),
    _fact(r"ADP5071", {"SLEW", "SS"}, "open-ok",
          "ADI ADP5071 Rev. E: 'leave the SLEW pin open' for the fastest slew; 'Leave the SS pin open' for 4 ms soft start"),
    _fact(r"TPS703\d\d", {"SEQ"}, "pull-up",
          "TI TPS703xx datasheet, sequencing: 'SEQ ... internal pull-up current source'; open = VOUT2 first"),
    # MCU and USB-UART reset / oscillator inputs.
    _fact(r"ATMEGA|ATTINY", {"RESET"}, "pull-up",
          "Microchip AVR datasheets, DC characteristics RRST 'Reset Pull-up Resistor' 30-60 kOhm; AN 'Connection of "
          "RESET Pin on AVR Devices': external pull-up usually not required"),
    _fact(r"FT232R", {"RESET", "OSCI"}, "open-ok",
          "FTDI FT232R datasheet FT_000053 pin description: RESET# 'If not required can be left unconnected'; AN_100: "
          "with the internal oscillator OSCI/OSCO 'should be left unconnected'"),
    _fact(r"CH340[CEKBNX]", {"XI", "XO"}, "no-connect",
          "WCH CH340 datasheet CH340DS1: CH340C/E/K/B/N/X have an integrated clock, no crystal; XI/XO not used"),
    _fact(r"CP2102(?!N)", {"RST"}, "pull-up",
          "Silicon Labs CP2102-9 datasheet, electrical characteristics: /RST input pull-up current 25 uA"),
    _fact(r"SC0914", {"RUN"}, "pull-up",
          "SC0914 is Raspberry Pi's ordering code for the RP2040 (distributor listings); RUN pull-up as for RP2040"),
    # Sensors, RTC, GNSS.
    _fact(r"DS3231", {"RST"}, "pull-up", "Maxim DS3231 datasheet, note 6: 'The RST pin has an internal 50kOhm pullup'"),
    _fact(r"SAM-M10", {"RESET", "SAFEBOOT"}, "pull-up",
          "u-blox SAM-M10Q integration manual UBX-22020019: RESET_N internal pull-up, 'should be left open for normal "
          "operation'; SAFEBOOT_N 'leave open'"),
    _fact(r"LIS3DH|LIS2DH", {"SA0"}, "pull-up",
          "ST LIS3DH DocID 17530 / LIS2DH12 AN5005: SDO/SA0 internal pull-up enabled by default"),
    _fact(r"OPT101", {"IN"}, "open-ok", "TI OPT101 SBBS002B pin functions: -In 'either do not connect, or apply ...'"),
    # Motor drivers: logic inputs with internal pull-downs (an unused bridge or channel stays off).
    _fact(r"A4988", {"MS1", "MS2", "MS3"}, "pull-down",
          "Allegro A4988 datasheet, electrical characteristics RMS1-RMS3: MS1/MS3 100k, MS2 50k pull-downs"),
    _fact(r"DRV8825", {"MODE0", "MODE1", "MODE2", "ENBL", "DECAY"}, "pull-down",
          "TI DRV8825 SLVSA73F pin functions: MODEx and nENBL internal pull-downs; DECAY open = mixed decay"),
    _fact(r"DRV88(?:71|37)", {"IN1", "IN2"}, "pull-down",
          "TI DRV8871 SLVSCY9B (RPD 100k) / DRV8837 SLVSBA4F: each input has a weak pull-down"),
    _fact(r"DRV8838", {"PH", "EN"}, "pull-down", "TI DRV8838 SLVSBA4F: each input pin has a weak (100k) pull-down"),
    _fact(r"DRV8835", {"MODE", "AIN1", "AIN2", "BIN1", "BIN2"}, "pull-down",
          "TI DRV8835 SLVSB18H pin functions: MODE and the IN pins have internal pull-downs"),
    _fact(r"TB6612", {"AIN1", "AIN2", "BIN1", "BIN2", "PWMA", "PWMB"}, "pull-down",
          "Toshiba TB6612FNG datasheet: 200 kOhm pull-down on IN1/IN2/PWM (STBY too, but open STBY disables the "
          "driver, so it is not listed)"),
    _fact(r"DRV835[03]R?H", {"MODE", "GAIN"}, "open-ok",
          "TI DRV8350/53 SLVSDY6A hardware interface: MODE and GAIN are four-level inputs, Hi-Z is one level"),
    # Audio, line receivers, CAN, Ethernet.
    _fact(r"MAX98357", {"GAIN", "SLOT"}, "open-ok",
          "Maxim MAX98357A datasheet gain table: GAIN_SLOT unconnected = 9 dB (SD_MODE open = shutdown: not listed)"),
    _fact(r"AM26LS3[23]", {f"{n}{s}" for n in range(1, 5) for s in "AB"} | {f"{s}{n}" for n in range(1, 5) for s in "AB"},
          "open-ok", "TI AM26LS32A/33A SLLS115G: 'if the inputs are open, the outputs always are high' (fail-safe)"),
    _fact(r"TJA1051", {"S"}, "pull-down",
          "NXP TJA1051 datasheet Rev. 8, pin description: S has an internal pull-down; LOW = normal mode"),
    _fact(r"W5500", {"RSTN", "PMODE0", "PMODE1", "PMODE2"}, "pull-up",
          "WIZnet W5500 datasheet 5.3 DC characteristics: pull-up 62-77-112 kOhm on SCSn, RSTn, PMODE[2:0]"),
    # Outputs that some symbols type as inputs.
    _fact(r"AP22811", {"FLG"}, "output", "Diodes AP22811 DS39135: FLG is an open-drain fault output"),
    _fact(r"OPA4(?:54|55|62)", {"FLAG"}, "output",
          "TI OPA454 SBOS391B / OPA455 SBOSA16 / OPA462 SBOS803A pin functions: Status Flag, type O, open-drain"),
)


def _tokens(pin_name: str) -> set[str]:
    return set(re.split(r"[^A-Z0-9]+", pin_name.upper())) - {""}


@lru_cache(maxsize=4096)
def facts_for(part_text: str) -> tuple[PartFact, ...]:
    """Facts whose part pattern matches the upper-case 'value MPN footprint' text."""
    return tuple(fact for fact in PART_FACTS if fact.part.search(part_text))


def open_ok_names(part_text: str) -> set[str]:
    """Every pin-name token that may stay unconnected on this part."""
    return {name for fact in facts_for(part_text) for name in fact.pins}


def pin_fact(part_text: str, pin_name: str) -> PartFact | None:
    """The fact that lets this pin of this part stay unconnected, if any."""
    tokens = _tokens(pin_name)
    return next((fact for fact in facts_for(part_text) if fact.pins & tokens), None)
