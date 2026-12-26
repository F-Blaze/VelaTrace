"""Part-consistency checks: a Value, symbol or footprint that contradicts what the part itself says.

- part.mpn_value_mismatch:      resistor/capacitor Value disagrees with the value encoded in its MPN or description.
- part.footprint_kind_mismatch: capacitor on a resistor footprint, or the reverse.
- part.polarized_symbol:        tantalum/electrolytic capacitor drawn with a non-polar symbol.
- part.diode_type_mismatch:     Schottky symbol on a plain silicon diode value, or a Zener symbol on a rectifier.
- value.nonstandard:            fitted resistor value outside E24/E96/E192.

Each rule only decodes well-known part-number schemes and stays quiet whenever the data is not clear-cut.
"""
from __future__ import annotations

from decimal import Decimal
import math
import re

from . import audit_rules as ar
from . import bom
from .findings import Finding, Severity
from .models import Component, DesignSnapshot

_DESCRIPTION_FIELDS = frozenset({"description", "desc"})


def _eia(code: str) -> Decimal | None:
    """'1002' -> 100 x 10^2; 'R' is the decimal point ('49R9', '1R5', 'R100')."""
    if code.count("R") > 1:
        return None
    if "R" in code:
        return Decimal(code.replace("R", "."))
    return Decimal(code[:-1]) * Decimal(10) ** int(code[-1])


def _pf(code: str) -> Decimal | None:
    value = _eia(code)
    return None if value is None else value * Decimal("1e-12")


# (kind, anchored regex whose group 1 is the value code, decoder). Anything else is left alone.
_SCHEMES = tuple((kind, re.compile(pattern), decode) for kind, pattern, decode in (
    ("resistor", r"RC\d{4}[A-Z]R-(?:07|13|7W|7T)(\d*[RKM]\d*)L", ar.parse_resistance),            # Yageo RC
    ("resistor", r"RK73H\d[A-Z][A-Z]{2,3}([0-9R]{4})[DFG]", _eia),                                # KOA RK73 1%
    ("resistor", r"RK73B\d[A-Z][A-Z]{2,3}([0-9R]{3})[FGJ]", _eia),                                # KOA RK73 5%
    ("resistor", r"\d{4}W[A-Z0-9][BDF]([0-9R]{4})T[0-9A-Z]E", _eia),                              # Uniroyal 1%
    ("resistor", r"\d{4}W[A-Z0-9]J([0-9R]{3})T[0-9A-Z]E", _eia),                                  # Uniroyal 5%
    ("resistor", r"ERJ-?\d[A-Z]{2}F([0-9R]{4})[A-Z]", _eia),                                      # Panasonic ERJ 1%
    ("resistor", r"ERJ-?\d[A-Z]{2,3}J([0-9R]{3})[A-Z]", _eia),                                    # Panasonic ERJ 5%
    ("capacitor", r"CL(?:03|05|10|21|31|32|43)[ABCXY]([0-9R]{3})[BCDFGJKMZ][0-9A-Z]{5,6}", _pf),  # Samsung CL
    ("capacitor", r"G[RC]M[0-9A-Z]{3}[0-9A-Z]{2}[0-9][A-Z0-9]([0-9R]{3})[BCDFGJKMZ][A-Z0-9]{3}[A-Z]", _pf),  # Murata
    ("capacitor", r"CC\d{4}[BCDFGJKMZ][A-Z](?:X7R|X5R|X6S|X7S|NP0|NPO|C0G|Y5V)\d[A-Z]{2}([0-9R]{3})", _pf),  # Yageo CC
    ("capacitor", r"(?:MC)?\d{4}[NBXF]([0-9R]{3})[BCDFGJKMZ]\d{3}[A-Z]{2}", _pf),                 # Walsin / Multicomp
    ("capacitor", r"CA45-?[A-EPRSTV]\d{3}[JKM]([0-9R]{3})T?", _pf),                              # CA45 tantalum
))


def _text_fields(comp: Component, names: frozenset[str]) -> list[tuple[str, str]]:
    return [(name, value.strip()) for name, value in comp.fields.items()
            if isinstance(name, str) and isinstance(value, str) and value.strip()
            and bom._field_key(name) in names]


def _decode_mpn(text: str, kind: str) -> Decimal | None:
    code = re.sub(r"\s+", "", text).upper()
    for scheme_kind, pattern, decode in _SCHEMES:
        match = pattern.fullmatch(code)
        if match and scheme_kind == kind:
            return decode(match.group(1))
    return None


_RES_UNIT = re.compile(r"(?i)\d+(?:[.,]\d+)?(?:[RKMΩ]\d*|OHMS?|K?Ω)")
_CAP_UNIT = re.compile(r"(?i)\d+(?:[.,]\d+)?(?:[PNUµμ]F?\d*|F)")


def _described(comp: Component, kind: str) -> list[tuple[str, str, Decimal]]:
    """Values a plain description spells out, e.g. 'Resistor 1K 1% 0402' (the kind word must match the part)."""
    found = []
    for name, text in _text_fields(comp, _DESCRIPTION_FIELDS):
        match = re.match(r"(?i)(res(?:istor)?|cap(?:acitor)?)[\s,:]+(\S+)", text)
        unit = _RES_UNIT if kind == "resistor" else _CAP_UNIT
        # Only a first token with its own unit is a value: "1 %" is a tolerance, "25V" a rating.
        if match and match.group(1)[:3].lower() == kind[:3] and unit.fullmatch(match.group(2)):
            parsed = bom.parse_value(match.group(2), kind)
            if parsed is not None:
                found.append((name, text, parsed.value))
                continue
        # Distributor (LCSC-style) descriptions: '100mW 1kΩ 75V Thick Film Resistor ±1% 0603',
        # 'Capacitor SMD 0603 100NF X7R 10% 50V'. Only the full kind word and one value with its unit count.
        words = {word for word in ("resistor", "capacitor") if word in text.lower()}
        values = set((_LISTED_OHMS if kind == "resistor" else _LISTED_FARADS).findall(text))
        if words == {kind} and len(values) == 1:
            number, prefix = values.pop()
            parsed = bom.parse_value(number + prefix + ("" if kind == "resistor" else "F"), kind)
            if parsed is not None:
                found.append((name, text, parsed.value))
    return found


_LISTED_OHMS = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s?([kKmM]?)(?:Ω|ohms?\b)", re.IGNORECASE)
_LISTED_FARADS = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s?([pPnNuUµμ])F\b")


def _same(a: Decimal, b: Decimal) -> bool:
    return a == b if b == 0 else abs(a - b) <= abs(b) * Decimal("0.01")


def _voltage_code_mismatch(snapshot: DesignSnapshot) -> list[Finding]:
    """A capacitor whose part number's voltage code is below the voltage its value states: one finding for the board,
    since it is one habit of copying a part number without its voltage code."""
    from .rules_ratings import _mpn_volts, _rated_volts, _volts
    rows = []
    for comp in snapshot.components:
        if comp.dnp or ar.part_kind(comp) != "capacitor":
            continue
        rated, coded = _rated_volts(comp), _mpn_volts(comp)
        if rated is not None and coded and coded[0] < rated:
            rows.append((comp, rated, coded))
    if not rows:
        return []
    refs = tuple(comp.reference for comp, _, _ in rows)
    return [Finding(
        "part.mpn_value_mismatch", Severity.WARNING,
        f"{', '.join(refs[:6])}: the part number is rated lower than the value states", refs, (),
        "; ".join(f"{comp.reference} ({comp.value}) {code} is a {_volts(coded)} part, the value says {_volts(rated)}"
                  for comp, rated, (coded, code) in rows[:5]) + ". The bought part is rated lower than the "
        "schematic claims.",
        "Order the part numbers for the stated voltage, or correct the values if the lower rating is enough.")]


def check_mpn_value_mismatch(snapshot: DesignSnapshot) -> list[Finding]:
    """One finding per (value shown, value ordered, field): a batch of parts with one wrong part number
    is one mistake."""
    groups: dict[tuple[str, str, str], list[tuple[Component, str]]] = {}
    package: list[tuple[Component, str, str]] = []
    for comp in snapshot.components:
        kind = ar.part_kind(comp)
        if not comp.dnp and kind not in {"resistor", "capacitor"}:
            regulator = _regulator_package(comp)
            if regulator:
                package.append((comp, *regulator))
        if comp.dnp or kind not in {"resistor", "capacitor"}:
            continue
        shown = bom.parse_value(comp.value, kind)
        if shown is None:
            continue
        # "Part" is read here too: decoding only fires on an exact manufacturer scheme, so a loose field is safe.
        claims = [(name, text, _decode_mpn(text, kind)) for name, text in _text_fields(comp, _PART_FIELDS)]
        for name, text, wanted in [*claims, *_described(comp, kind)]:
            if wanted is not None and not _same(shown.value, wanted):
                have, want = bom.format_value(shown.value, kind), bom.format_value(wanted, kind)
                groups.setdefault((have, want, name), []).append((comp, text))
                break
        else:
            # Every decoded scheme is a surface-mount chip: on a through-hole footprint the wrong part gets bought.
            chip = next(((name, text) for name, text, wanted in claims if wanted is not None), None)
            if chip and _THT.search(comp.footprint):
                package.append((comp, *chip))
    findings = []
    for (have, want, name), rows in groups.items():
        refs = tuple(sorted((comp.reference for comp, _ in rows), key=_ref_order))
        shown = ", ".join(refs[:6]) + (", …" if len(refs) > 6 else "")
        comp, text = rows[0]
        findings.append(Finding(
            "part.mpn_value_mismatch", Severity.WARNING,
            f"{shown} {'is' if len(refs) == 1 else 'are'} labelled {have} but the {name} field says {want}", refs, (),
            f"{len(refs)} part{'s' if len(refs) > 1 else ''} with Value {have}; {comp.reference} field '{name}' = "
            f"'{text}' decodes to {want}.",
            f"Correct the Value to {want}, or fix the {name} field if {have} is what you want."))
    named = _named_differently(snapshot)
    for comp, name, text in _category_value_vs_mpn(snapshot, {ref for refs in named.values() for ref in refs}):
        findings.append(Finding(
            "part.mpn_value_mismatch", Severity.WARNING,
            f"{comp.reference} Value {comp.value} and {name} {text} name different parts", (comp.reference,), (),
            f"{comp.reference} Value '{comp.value}' carries the full part number "
            f"{_CATEGORY_PN.fullmatch(comp.value.strip()).group(2)}, but field '{name}' = '{text}' is another part "
            "number: the schematic shows one part and the BOM orders another.",
            f"Make the Value and {name} name the same part."))
    for (value, name, text), refs in named.items():
        refs = tuple(sorted(refs, key=_ref_order))
        findings.append(Finding(
            "part.mpn_value_mismatch", Severity.WARNING,
            f"{', '.join(refs[:6])} Value {value} and {name} {text} name different parts", refs, (),
            f"Value '{value}' and field '{name}' = '{text}' share no part-number digits, so the schematic shows one part "
            "and the BOM orders another.",
            f"Make the Value and {name} name the same part (or note the substitute on purpose)."))
    findings += (_type_mismatch(snapshot) + _coded_mismatch(snapshot) + _case_too_small(snapshot)
                 + _voltage_code_mismatch(snapshot) + _regulator_suffix(snapshot) + _relay_maker(snapshot)
                 + _axial_rectifier_on_smd(snapshot))
    for comp, name, text in package:
        chip = ar.part_kind(comp) in {"resistor", "capacitor"}
        thing = "a surface-mount chip part" if chip else "a surface-mount (DPAK/D2PAK) regulator"
        findings.append(Finding(
            "part.mpn_value_mismatch", Severity.WARNING,
            f"{comp.reference} part number {text} is {thing} but the footprint is through-hole", (comp.reference,), (),
            f"{comp.reference} field '{name}' = '{text}' orders {thing}; the footprint is "
            f"{comp.footprint.split(':', 1)[-1]}, so the bought part will not fit.",
            "Order the through-hole version of the part, or change the footprint to match the part number."))
    return findings


_PART_FIELDS = bom._MPN_FIELDS | {"part"}
# A part-number token: up to five letters then 3+ digits (B5819W, 2N7002, LM66100DCKR); package words are not.
_NUMBERED = re.compile(r"(\d?[A-Z]{1,5})(\d{3,})[A-Z0-9]*")
_PACKAGE_WORD = re.compile(r"SOT|SOD|SOIC|SOP|TSSOP|MSOP|QFN|DFN|TO|LED|SMA|SMB|SMC|DO|LQFP|TQFP|BGA|WLCSP|USB|HTSSOP|"
                           r"VQFN|WSON|SON|R|C|L")


def _part_digits(text: str) -> list[str]:
    found = []
    for token in re.split(r"[^A-Z0-9]+", text.upper()):
        match = _NUMBERED.fullmatch(token)
        if match and not _PACKAGE_WORD.fullmatch(match.group(1)):
            found.append(match.group(2))
    return found


# Library-style values: a category word, an underscore, then the full part number (LDO_LDLN050PU33R, FPC_0545482072).
_CATEGORY_PN = re.compile(r"([A-Za-z]{2,8})_([A-Z0-9][A-Z0-9./-]{5,})")


def _category_value_vs_mpn(snapshot: DesignSnapshot, skip: set[str]) -> list[tuple[Component, str, str]]:
    """Value '<Category>_<part number>' and an MPN field holding a different full part number (neither a prefix of
    the other). Sizes and pitches ('XH-2.54', 'COIN12MM') are not part numbers and are left alone."""
    hits = []
    for comp in snapshot.components:
        match = _CATEGORY_PN.fullmatch(comp.value.strip())
        if comp.dnp or comp.reference in skip or not match or re.search(r"\d\.\d", match.group(2)):
            continue
        shown = re.sub(r"[^A-Z0-9]", "", match.group(2).upper())
        letters, digits = len(re.findall(r"[A-Z]", shown)), len(re.findall(r"\d", shown))
        if not ((letters >= 2 and digits >= 3) or (letters == 0 and digits >= 8)):
            continue
        mpn = next(((name, text) for name, text in _text_fields(comp, bom._MPN_FIELDS)
                    if not re.fullmatch(r"C\d{3,}", text)), None)
        if mpn is None:
            continue
        ordered = re.sub(r"[^A-Z0-9]", "", mpn[1].upper())
        if len(ordered) >= 6 and not (shown.startswith(ordered) or ordered.startswith(shown)):
            hits.append((comp, *mpn))
    return hits


def _named_differently(snapshot: DesignSnapshot) -> dict[tuple[str, str, str], list[str]]:
    """Diodes, transistors and ICs whose Value is a part number sharing no digit group with the MPN field
    (MMSD4148 vs CD1206-S01575). Equivalents from another maker keep their digits (B5819W vs 1N5819HW)."""
    groups: dict[tuple[str, str, str], list[str]] = {}
    for comp in snapshot.components:
        if comp.dnp or ar.part_kind(comp) not in {"diode", "transistor", "ic", "led"}:
            continue
        digits = _part_digits(comp.value)
        fields = [(name, text) for name, text in _text_fields(comp, _PART_FIELDS) if not re.fullmatch(r"C\d{3,}", text)]
        if not digits or not fields:
            continue
        flat = " ".join(re.sub(r"[^A-Z0-9]", "", text.upper()) for _, text in fields)
        if not any(d in flat for d in digits):
            name, text = fields[0]
            groups.setdefault((comp.value, name, text), []).append(comp.reference)
    return groups
# Transistor type by part name (common parts and KiCad's generic Q_NMOS/Q_PNP... symbol names).
_TRANSISTOR_TYPES = tuple((kind, re.compile(r"(?<![A-Z0-9])(?:" + pattern + ")")) for kind, pattern in (
    ("N-channel MOSFET", r"AO340[0246]|AO3416|SI230[24]|SI2312|DMG2302|DMN\d|2N700[02]|BSS138|BSS123|BS170|"
                         r"IRLML(?:2502|2402|6244|6344|0030|0040|2060)|FDN3[0-3]\dN|FDV301N|NTR4003|Q_NMOS|NMOS|"
                         r"IRFZ\d|IRF[1-8]\d{2,3}|IRL[ZBR]\d|[A-Z]{0,4}\d{2,3}N\d{2}[A-Z]?\d?[A-Z]?(?![0-9])"),
    ("P-channel MOSFET", r"AO340[17]|AO3415|SI230[135]|SI2333|DMG2305|DMP\d|BSS84|IRLML(?:6401|6402|9301|9303|5103)|"
                         r"FDN3\d\dP|NTR1P|NDS0605|Q_PMOS|PMOS"),
    ("NPN transistor", r"MMBT(?:3904|2222|4401|5551)|PMBT3904|BC8[45][0-7]|BC54[6-8]|BC33[78]|2N3904|2N2222|S?S8050|"
                       r"S901[3-8]|PBSS4\d|TIP3[135]|BCP56|Q_NPN|NPN"),
    ("PNP transistor", r"MMBT(?:3906|2907|4403|5401)|PMBT3906|BC85[6-9]|BC55[6-8]|BC32[78]|2N3906|2N2907|S?S8550|"
                       r"S901[25]|PBSS5\d|TIP3[246]|BCP53|Q_PNP|PNP")))


def _transistor_type(text: str) -> str | None:
    kinds = {kind for kind, pattern in _TRANSISTOR_TYPES if pattern.search(text.upper())}
    return kinds.pop() if len(kinds) == 1 else None


def _type_mismatch(snapshot: DesignSnapshot) -> list[Finding]:
    """A transistor whose Value names one type (P-channel DMG2305) and whose symbol another (N-channel AO3400A):
    the drawn pin functions do not belong to the fitted part."""
    findings = []
    for comp in snapshot.components:
        if comp.dnp or ar.part_kind(comp) != "transistor":
            continue
        symbol = comp.fields.get("lib_id", "").rsplit(":", 1)[-1]
        fitted, drawn = _transistor_type(comp.value), _transistor_type(symbol)
        if fitted and drawn and fitted != drawn:
            findings.append(Finding(
                "part.mpn_value_mismatch", Severity.WARNING,
                f"{comp.reference} {comp.value} is a {fitted} but its symbol {symbol} is a {drawn}",
                (comp.reference,), tuple(sorted({pin.net for pin in comp.pins if pin.net})),
                f"{comp.reference} Value '{comp.value}' names a {fitted}, while the symbol '{symbol}' draws a {drawn}, "
                "so the circuit is drawn for a different device than the one that will be fitted.",
                "Use a symbol of the fitted part's type (or the part the circuit was designed for) and recheck the "
                "pin order against the footprint."))
    return findings


# Murata BLM ferrite beads: three digits after the series give the impedance at 100 MHz (121 = 120 ohm, 600 = 60).
_BLM = re.compile(r"BL[MA]\d\d[A-Z]{2}(\d\d)(\d)")
_BEAD_VALUE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*(k)?\s*(?:R|Ω|OHMS?)?\s*@\s*100\s*MHZ")
# Microchip ordering suffixes: /P = PDIP, /SN = 150 mil SOIC, /ST = TSSOP, /MS = MSOP, /OT = SOT-23.
_MCHP_SUFFIX = re.compile(r"(?:MCP|PIC|24[A-Z]{1,2}|25[A-Z]{1,2}|93[A-Z]{1,2}|TC|MIC)[0-9A-Z-]*/(P|SN|ST|MS|OT)")
_MCHP_PACKAGE = {"P": ("PDIP", r"DIP"), "SN": ("SOIC", r"SOIC|SO-8"), "ST": ("TSSOP", r"TSSOP"),
                 "MS": ("MSOP", r"MSOP|VSSOP"), "OT": ("SOT-23", r"SOT-23")}
_KNOWN_PACKAGE = re.compile(r"(?i)DIP|SOIC|SO-\d|TSSOP|MSOP|SSOP|SOT-?23|QFN|DFN")


def _coded_mismatch(snapshot: DesignSnapshot) -> list[Finding]:
    """A BLM bead whose Value states another impedance than its part number, or a Microchip part whose package
    suffix names another package than the footprint."""
    findings = []
    for comp in snapshot.components:
        if comp.dnp:
            continue
        for name, text in [("Value", comp.value), *_text_fields(comp, _PART_FIELDS)]:
            code = re.sub(r"\s+", "", text).upper()
            if (bead := _BLM.match(code)) and (shown := _BEAD_VALUE.search(comp.value)):
                coded = int(bead.group(1)) * 10 ** int(bead.group(2))
                stated = float(shown.group(1)) * (1000 if shown.group(2) else 1)
                if abs(stated - coded) > 0.05 * coded:
                    findings.append(Finding(
                        "part.mpn_value_mismatch", Severity.WARNING,
                        f"{comp.reference} is labelled {comp.value} but {text} is {coded:g} Ω at 100 MHz",
                        (comp.reference,), (), f"Murata's code '{bead.group(1)}{bead.group(2)}' in {name} '{text}' "
                        f"means {coded:g} Ω at 100 MHz, not the {stated:g} Ω the Value states.",
                        "Order the bead with the impedance the design needs, or correct the Value."))
                break
            if (suffix := _MCHP_SUFFIX.fullmatch(code)) and _KNOWN_PACKAGE.search(comp.footprint):
                package, pattern = _MCHP_PACKAGE[suffix.group(1)]
                if not re.search(pattern, comp.footprint, re.I):
                    findings.append(Finding(
                        "part.mpn_value_mismatch", Severity.WARNING,
                        f"{comp.reference} {text} is the {package} version but the footprint is "
                        f"{comp.footprint.split(':', 1)[-1]}", (comp.reference,), (),
                        f"The Microchip suffix /{suffix.group(1)} in {name} '{text}' orders the {package} package, which "
                        "does not fit the footprint.",
                        "Order the package that matches the footprint (e.g. /SN for SOIC, /P for PDIP), or change the "
                        "footprint."))
                break
    return findings


# Largest ceramic capacitance made in each chip case (Murata/Samsung/TDK ranges, 4-6.3 V parts), with margin.
_CASE_MAX_F = {"01005": Decimal("1e-6"), "0201": Decimal("10e-6"), "0402": Decimal("22e-6"),
               "0603": Decimal("100e-6"), "0805": Decimal("100e-6")}
_CHIP_CASE = re.compile(r"(?:^|:)C_(01005|0201|0402|0603|0805)_")


def _case_too_small(snapshot: DesignSnapshot) -> list[Finding]:
    """Capacitors on a chip-capacitor footprint too small for any MLCC of their value (10 uF in 01005, 470 uF in 0603)."""
    over: list[tuple[Component, str]] = []
    for comp in snapshot.components:
        case = _CHIP_CASE.search(comp.footprint)
        parsed = bom.parse_value(comp.value, "capacitor") if case else None
        if not comp.dnp and ar.part_kind(comp) == "capacitor" and parsed and parsed.value > _CASE_MAX_F[case.group(1)]:
            over.append((comp, case.group(1)))
    if not over:
        return []
    refs = tuple(sorted((comp.reference for comp, _ in over), key=_ref_order))
    shown = "; ".join(f"{comp.reference} {comp.value} in {case}" for comp, case in over[:6])
    return [Finding(
        "part.mpn_value_mismatch", Severity.WARNING,
        f"{', '.join(refs[:6])}{', …' if len(refs) > 6 else ''}: capacitance too large for the footprint's case size",
        refs, (), f"{shown}: no ceramic capacitor of that value is made in that case, so the value or the footprint is "
        "wrong.", "Check the intended value and give the capacitor a case size that exists for it (or fix the value).")]


_THT = re.compile(r"(?i)_THT|AXIAL|RADIAL|DIP-|TO-220|TO-92")
# 78xx/79xx linear regulators: ...DT (DPAK) and ...D2T (D2PAK) are surface-mount; ST, onsemi and TI share the suffixes.
_SMD_78XX = re.compile(r"(?:L|LM|MC|UA|KA)?7[89]M?\d\d[A-Z]*?(?:D2T|DT)(?:-?TR|G|R4G|RKG)?")


def _regulator_package(comp: Component) -> tuple[str, str] | None:
    for name, text in _text_fields(comp, _PART_FIELDS):
        code = re.sub(r"\s+", "", text).upper()
        if _SMD_78XX.fullmatch(code) and re.search(r"(?i)TO-220|TO-92|TO-3P", comp.footprint):
            return name, text
    return None


# Regulator ordering codes whose letters name the package (TI/ST/onsemi datasheets).
_REGULATOR_SUFFIX = (
    (re.compile(r"LM1117(MPX?|S|T|DTX?)-?(?:ADJ|\d\.\d|\d\d)(?:/NOPB|_NOPB)?"),
     {"MP": "SOT-223", "MPX": "SOT-223", "S": "TO-263", "T": "TO-220", "DT": "TO-252", "DTX": "TO-252"}),
    (re.compile(r"LM317(T|LZ|D2T|EMP|KCS|KCT)(?:G|R4G|-?TR|/NOPB)?"),
     {"T": "TO-220", "LZ": "TO-92", "D2T": "TO-263", "EMP": "SOT-223", "KCS": "TO-220", "KCT": "TO-220"}),
    (re.compile(r"LM2940(CT|S|IMP)-?(?:\d\.\d|\d\d)(?:/NOPB)?"), {"CT": "TO-220", "S": "TO-263", "IMP": "SOT-223"}),
)
_PACKAGE_LAND = {"SOT-223": r"SOT-223", "TO-263": r"TO-263|D2PAK|DDPAK", "TO-252": r"TO-252|(?<![D2])DPAK",
                 "TO-220": r"TO-220", "TO-92": r"TO-92"}


def _regulator_suffix(snapshot: DesignSnapshot) -> list[Finding]:
    """An LM1117/LM317/LM2940 whose package letters name another package than the footprint (LM1117S on TO-220)."""
    findings = []
    for comp in snapshot.components:
        land = [pkg for pkg, pattern in _PACKAGE_LAND.items() if re.search(pattern, comp.footprint, re.I)]
        if comp.dnp or len(land) != 1:
            continue
        for name, text in [("Value", comp.value), *_text_fields(comp, _PART_FIELDS)]:
            code = re.sub(r"\s+", "", text).upper()
            hit = next(((m, table) for rx, table in _REGULATOR_SUFFIX if (m := rx.fullmatch(code))), None)
            if hit is None:
                continue
            package = hit[1][hit[0].group(1)]
            if package != land[0]:
                findings.append(Finding(
                    "part.mpn_value_mismatch", Severity.WARNING,
                    f"{comp.reference} {text} is the {package} version but the footprint is {land[0]}",
                    (comp.reference,), (),
                    f"The letters '{hit[0].group(1)}' in {name} '{text}' order the {package} package; the footprint "
                    f"{comp.footprint.split(':', 1)[-1]} is {land[0]}, so the bought part will not fit.",
                    "Order the version whose package matches the footprint, or change the footprint."))
            break
    return findings


# Relay series that name their maker: Omron G2RL/G5LE/G5NB/G6K..., Finder 40.11/32.21...; and the maker a KiCad
# relay footprint names (Relay_SPDT_Finder_40.11, Relay_SPST_Omron_G2RL-1A-E).
_RELAY_SERIES = (("Omron", re.compile(r"G\d[A-Z]{1,3}\d?-")), ("Finder", re.compile(r"\d\d\.\d\d(?:\.\d)?(?![0-9])")))
_RELAY_LAND_MAKER = re.compile(r"(?i)(?:^|:)Relay_\w*?_(Omron|Finder|Hongfa|Panasonic|Schrack|Tianbo|SANYOU|Fujitsu)_")


def _relay_maker(snapshot: DesignSnapshot) -> list[Finding]:
    """A relay whose Value is one maker's series but whose footprint is another maker's relay: the pin layouts
    of different makers' relays rarely match."""
    groups: dict[tuple[str, str, str], list[str]] = {}
    for comp in snapshot.components:
        land = _RELAY_LAND_MAKER.search(comp.footprint)
        maker = next((name for name, series in _RELAY_SERIES if series.match(comp.value.strip().upper())), None)
        if comp.dnp or not land or maker is None or land.group(1).lower() == maker.lower():
            continue
        groups.setdefault((comp.value.strip(), maker, land.group(1)), []).append(comp.reference)
    return [Finding(
        "part.mpn_value_mismatch", Severity.WARNING,
        f"{', '.join(sorted(refs, key=_ref_order)[:6])}: {maker} relay {value} on a {land} relay footprint",
        tuple(sorted(refs, key=_ref_order)), (),
        f"Value '{value}' is a {maker} relay, but the footprint is a {land} part; relays of different makers rarely "
        "share a pin layout, so the ordered part may not fit or may be wired to the wrong pins.",
        f"Use the {maker} relay's footprint, or change the Value to the {land} relay the board is laid out for.")
        for (value, maker, land), refs in groups.items()]


# Rectifiers sold under these bare names are the DO-41 / DO-201 axial parts; the DO-214 versions carry other names
# (M7, S1M, RS1M, ...) or a maker suffix. Only parts with no ordering code are checked: LCSC lists some SMA
# rectifiers as 1N400xG, so a code can make the bare name orderable on SMA.
_AXIAL_RECTIFIER = re.compile(r"1N400[1-7]|1N540[0-8]|FR(?:10|15|20|30)[1-7]|UF400[1-7]|UF540[0-8]|HER10[1-8]")


def _axial_rectifier_on_smd(snapshot: DesignSnapshot) -> list[Finding]:
    groups: dict[str, list[str]] = {}
    for comp in snapshot.components:
        value = re.sub(r"\s+", "", comp.value).upper()
        if comp.dnp or not _AXIAL_RECTIFIER.fullmatch(value) or not (land := _do214(comp.footprint)):
            continue
        if bom.lcsc_code(comp) or any(re.sub(r"\s+", "", text).upper() != value
                                      for _, text in _text_fields(comp, _PART_FIELDS)):
            continue
        groups.setdefault(land, []).append(comp.reference)
    findings = []
    for land, refs in groups.items():
        refs = sorted(refs, key=_ref_order)
        names = sorted({re.sub(r"\s+", "", c.value).upper() for c in snapshot.components if c.reference in refs})
        findings.append(Finding(
            "part.mpn_value_mismatch", Severity.WARNING,
            f"{', '.join(refs[:6])}: {', '.join(names)} on an {land} footprint", tuple(refs), (),
            f"{', '.join(names)} name axial (DO-41 class) through-hole rectifiers, but the footprint is an {land} land "
            "and no part number says which surface-mount part to order.",
            f"Put the {land} part's name or part number in the Value (for 1N4007: M7 or S1M), or use an axial footprint."))
    return findings


def _ref_order(ref: str) -> tuple[str, int]:
    match = re.match(r"([A-Za-z]+)(\d*)", ref)
    return (match.group(1), int(match.group(2) or 0)) if match else (ref, 0)


def _footprint_kind(footprint: str) -> str | None:
    library, _, name = footprint.rpartition(":")
    library, name = library.upper(), name.upper()
    if library.startswith("RESISTOR_"):
        return "resistor"
    if library.startswith("CAPACITOR_"):
        return "capacitor"
    if name.startswith(("R_", "RESC")):   # RESC/CAPC: IPC-7351 chip land names
        return "resistor"
    if name.startswith(("C_", "CP_", "CAPC")):
        return "capacitor"
    return None


def check_footprint_kind_mismatch(snapshot: DesignSnapshot) -> list[Finding]:
    wrong: dict[str, list[Component]] = {"capacitor": [], "resistor": []}
    for comp in snapshot.components:
        kind, footprint = ar.part_kind(comp), _footprint_kind(comp.footprint)
        if kind in wrong and footprint in wrong and footprint != kind:
            wrong[kind].append(comp)
    findings = []
    for kind, comps in wrong.items():
        if not comps:
            continue
        other = "resistor" if kind == "capacitor" else "capacitor"
        refs = tuple(sorted(comp.reference for comp in comps))
        findings.append(Finding(
            "part.footprint_kind_mismatch", Severity.INFO,
            f"{len(refs)} {kind}{'s' if len(refs) != 1 else ''} on {other} footprints: {', '.join(refs)}", refs, (),
            "; ".join(f"{comp.reference} ({comp.value}) uses {comp.footprint}" for comp in comps),
            f"Check whether the symbol or the footprint is wrong and assign a {kind} footprint."))
    return (findings + _diode_land(snapshot) + _package_size_mismatch(snapshot) + _antenna_variant(snapshot)
            + _discrete_package(snapshot) + _terminal_on_header(snapshot) + _value_case_size(snapshot))


def _terminal_on_header(snapshot: DesignSnapshot) -> list[Finding]:
    """A screw-terminal symbol given a pin-header or socket footprint: the BOM and the board disagree on the part."""
    hits = [comp for comp in snapshot.components
            if not comp.dnp and re.fullmatch(r"Connector:Screw_Terminal_\d\dx\d\d\w*", comp.fields.get("lib_id", ""))
            and re.search(r"(?i)(?:^|:)Pin(?:Header|Socket)_", comp.footprint)]
    refs = tuple(sorted((comp.reference for comp in hits), key=_ref_order))
    return [Finding(
        "part.footprint_kind_mismatch", Severity.INFO,
        f"{', '.join(refs[:6])}{', …' if len(refs) > 6 else ''}: screw-terminal symbol on a pin-header footprint",
        refs, (), "; ".join(f"{comp.reference} ({comp.value}) uses {comp.footprint}" for comp in hits[:6])
        + ". The symbol orders a screw terminal but the board has header pads, so one of them is wrong.",
        "Use a pin-header symbol (Conn_01xNN) if a header is meant, or a terminal-block footprint.")] if hits else []


# Symbols that are plainly a resistor, capacitor, inductor or fuse (KiCad Device library), by lib_id.
_PASSIVE_SYMBOL = re.compile(r"Device:(?:(R)(?:_Small)?(?:_US)?|(C)(?:_Small)?|(C)P(?:_Small)?|(C)_Polarized\w*|"
                             r"(L)(?:_Small)?|(F)use\w*|Poly(f)use\w*)")
_PASSIVE_NAMES = {"R": "resistor", "C": "capacitor", "L": "inductor", "F": "fuse"}


_TRIMMER_LAND = re.compile(r"(?i)(?:^|:)[^:]*(?:Trimmer|Potentiometer)")


def _passive_kind(comp: Component) -> str:
    return _PASSIVE_NAMES[next(g for g in _PASSIVE_SYMBOL.fullmatch(comp.fields["lib_id"]).groups() if g).upper()]


def _diode_land(snapshot: DesignSnapshot) -> list[Finding]:
    """A resistor, capacitor, inductor or fuse symbol given a footprint from the Diode or LED library, or a fixed
    resistor or capacitor given a trimmer/potentiometer land."""
    lands: dict[str, list[Component]] = {}
    for comp in snapshot.components:
        if comp.dnp or not _PASSIVE_SYMBOL.fullmatch(comp.fields.get("lib_id", "")):
            continue
        if re.match(r"(?i)(?:Diode|LED)_", comp.footprint):
            lands.setdefault("diode", []).append(comp)
        elif _TRIMMER_LAND.search(comp.footprint) and _passive_kind(comp) in {"resistor", "capacitor"}:
            lands.setdefault("trimmer", []).append(comp)
    findings = []
    for land, hits in lands.items():
        refs = tuple(sorted((comp.reference for comp in hits), key=_ref_order))
        shown = ", ".join(refs[:6]) + (", …" if len(refs) > 6 else "")
        library = "the diode library" if land == "diode" else "an adjustable (trimmer/potentiometer) part"
        findings.append(Finding(
            "part.footprint_kind_mismatch", Severity.INFO,
            f"{shown}: {'passive parts' if len(refs) > 1 else _passive_kind(hits[0])} on a {land} footprint", refs, (),
            "; ".join(f"{comp.reference} ({comp.value}, a {_passive_kind(comp)} symbol) uses {comp.footprint}"
                      for comp in hits[:6])
            + f". The footprint comes from {library}, so the land pattern was most likely picked by mistake.",
            "Assign a footprint for the part that will be fitted (or correct the symbol if that part is intended)."))
    return findings


# Discretes sold only in SOT-23 under the plain name (the SC-70 versions add W: 2N7002W, BSS138W, BC847W).
_SOT23_PART = re.compile(r"(?:2N7002|BSS138|BSS84|BSS123|AO340\d|SI230\d|DMG230\d|MMBT(?:3904|3906|2222A?|2907A?)|"
                         r"S?S8050|S?S8550|S901[2-8])(?:LT1G|LT3G|-7-F|-7|,215|TR)?")
_SC70 = re.compile(r"(?i)SOT-?323|SC-?70|SOT-?523|SC-?89|SOT-?723|SOT-?416")
# SOT-23 small-signal diodes (the W/J/S-suffixed SC-70/SOD versions are other part numbers), and SOT-23-6 ESD arrays.
_SOT23_DIODE = re.compile(r"(?:BAS40(?:-0[456])?|BAT54[ACS]?|BAV99|BAW56|BAV70)(?:LT1G|-7-F|-7|,215|,235)?")
_SOT23_6_PART = re.compile(r"USBLC6-2SC6Y?|SRV05-4(?:-P-T7)?|IP4220CZ6")
# Footprint names that plainly give another package than SOT-23 / SOT-23-6.
_OTHER_LAND = re.compile(r"(?i)TO-?252|D2?PAK|TO-?263|SOIC|SO-?8(?![0-9])|TSSOP|MSOP|SOD-?\d{3}|(?<![A-Z])SM[ABC](?![A-Z])|"
                         r"DO-?214|TO-?92|TO-?220|SOT-?223|SOT-?89")
# DO-214 TVS families: SMAJ/P4SMA/TPSMA = SMA (DO-214AC), SMBJ/P6SMB = SMB (DO-214AA), SMCJ/1.5SMC/SMDJ = SMC (DO-214AB).
_TVS_SIZE = re.compile(r"(?:(?:\d\.\d|P\d)?(SM[ABC])J?|TP(SM[ABC])|(SMD)J)\d")
_IPC_DIODE = re.compile(r"(?i)(?:^|:)DIO[NM]*(\d\d)\d\d")   # IPC-7351 DIOM/DIONM<body length><width>


def _do214(footprint: str) -> str | None:
    if "UNIVERSAL" in footprint.upper():   # D_SMA-SMB_Universal and similar dual lands
        return None
    for size, pattern in (("SMA", r"SMA(?![A-Z])|DO-?214AC"), ("SMB", r"SMB(?![A-Z])|DO-?214AA"),
                          ("SMC", r"SMC(?![A-Z])|DO-?214AB")):
        if re.search("(?i)" + pattern, footprint):
            return size
    if match := _IPC_DIODE.search(footprint):
        length = int(match.group(1))   # body length, 0.1 mm: SMA 4.3, SMB 5.4, SMC 7.0
        return "SMA" if 40 <= length < 50 else "SMB" if 50 <= length < 60 else "SMC" if 65 <= length < 82 else None
    return None


def _discrete_package(snapshot: DesignSnapshot) -> list[Finding]:
    """A SOT-23-only transistor on an SC-70 class footprint, or a DO-214 TVS on the wrong SMA/SMB/SMC land."""
    groups: dict[tuple[str, str, str], list[str]] = {}
    for comp in snapshot.components:
        if comp.dnp:
            continue
        for text in [comp.value] + [text for _, text in _text_fields(comp, _PART_FIELDS)]:
            code = re.sub(r"\s+", "", text).upper()
            if _SOT23_PART.fullmatch(code) and (fit := _SC70.search(comp.footprint)):
                groups.setdefault((code, "SOT-23", fit.group(0).upper()), []).append(comp.reference)
                break
            sot23 = "SOT-23" if (_SOT23_PART.fullmatch(code) or _SOT23_DIODE.fullmatch(code)) else \
                "SOT-23-6" if _SOT23_6_PART.fullmatch(code) else None
            if sot23 and (fit := _OTHER_LAND.search(comp.footprint.rpartition(":")[2])):
                groups.setdefault((code, sot23, fit.group(0).upper()), []).append(comp.reference)
                break
            if (match := _TVS_SIZE.match(code)) and (got := _do214(comp.footprint)):
                want = (match.group(1) or match.group(2) or "SMC").replace("SMD", "SMC")
                if want != got:
                    groups.setdefault((code, want, got), []).append(comp.reference)
                break
    findings = []
    for (part, want, got), refs in groups.items():
        refs = sorted(refs, key=_ref_order)
        findings.append(Finding(
            "part.footprint_kind_mismatch", Severity.WARNING,
            f"{', '.join(refs[:6])}: {part} is a {want} part but the footprint is {got}", tuple(refs), (),
            f"{part} is sold in a {want} package, which does not fit a {got} land pattern.",
            f"Use a {want} footprint, or order the {got} version of the part."))
    return findings


# Espressif WROOM/MINI modules: a trailing U (WROOM-1U, WROOM-32U, MINI-1U) is the external-antenna variant, with
# a shorter body and no PCB antenna.
_ESP_MODULE = re.compile(r"(ESP32(?:-[A-Z]\d)?-(?:WROOM|MINI)-\d+)(U?)(?![0-9])")


def _antenna_variant(snapshot: DesignSnapshot) -> list[Finding]:
    findings = []
    for comp in snapshot.components:
        value = _ESP_MODULE.search(comp.value.upper())
        footprint = _ESP_MODULE.search(comp.footprint.rsplit(":", 1)[-1].upper())
        if comp.dnp or not value or not footprint or value.group(1) != footprint.group(1) or value.group(2) == footprint.group(2):
            continue
        has_u = "value" if value.group(2) else "footprint"
        findings.append(Finding(
            "part.footprint_kind_mismatch", Severity.WARNING,
            f"{comp.reference} is {comp.value} but its footprint is {comp.footprint.rsplit(':', 1)[-1]}", (comp.reference,),
            (), f"The {has_u} names the external-antenna 'U' variant and the other does not: the U module is shorter "
            "and has no PCB antenna, so either the antenna keep-out and outline are wrong or the ordered module needs "
            "an external antenna.",
            "Make the value and footprint name the same module variant (with or without U)."))
    return findings


# EIA case size encoded in common passive part numbers. The patterns are exact manufacturer schemes, so every
# field is read (distributor order-number fields too).
_METRIC = {"0603": "0201", "1005": "0402", "1608": "0603", "2012": "0805", "3216": "1206", "3225": "1210", "4532": "1812"}
_MPN_PACKAGE = (
    (re.compile(r"CL(03|05|10|21|31|32|43)[A-Z]"),                                                    # Samsung
     {"03": "0201", "05": "0402", "10": "0603", "21": "0805", "31": "1206", "32": "1210", "43": "1812"}),
    (re.compile(r"G[RC]M(03|15|18|21|31|32|43|55)"),                                                  # Murata
     {"03": "0201", "15": "0402", "18": "0603", "21": "0805", "31": "1206", "32": "1210", "43": "1812", "55": "2220"}),
    (re.compile(r"(?:RC|CC|AC|RT)(0201|0402|0603|0805|1206|1210|2010|2512)[A-Z]"), None),              # Yageo
    (re.compile(r"CRCW(0201|0402|0603|0805|1206|1210|2010|2512)"), None),                              # Vishay
    (re.compile(r"ERJ-?([2368])[A-Z]"), {"2": "0402", "3": "0603", "6": "0805", "8": "1206"}),         # Panasonic
    (re.compile(r"(0201|0402|0603|0805|1206)W[A-Z0-9][BDFJ]"), None),                                  # Uniroyal
    (re.compile(r"RK73[HB](1E|1J|2A|2B|2E)"), {"1E": "0402", "1J": "0603", "2A": "0805", "2B": "1206", "2E": "1210"}),  # KOA
    (re.compile(r"C(1005|1608|2012|3216|3225|4532)[A-Z0-9]{2}"), _METRIC),                             # TDK
    # Ferrite beads, chip inductors and PTC fuses (series code = case size).
    (re.compile(r"BLM(15|18|21|31)[A-Z]"), {"15": "0402", "18": "0603", "21": "0805", "31": "1206"}),  # Murata beads
    (re.compile(r"LQ[GMWH](15|18|21|31|32|43)[A-Z]"),                                                  # Murata inductors
     {"15": "0402", "18": "0603", "21": "0805", "31": "1206", "32": "1210", "43": "1812"}),
    (re.compile(r"DFE(2016|2520|3225)\d\d"), {"2016": "0806", "2520": "1008", "3225": "1210"}),       # Murata DFE
    (re.compile(r"MF-([FPNUM])SMF\d"), {"F": "0603", "P": "0805", "N": "1206", "U": "1210", "M": "1812"}),  # Bourns PTC
)


def _mpn_package(text: str) -> str | None:
    code = re.sub(r"\s+", "", text).upper()
    for pattern, table in _MPN_PACKAGE:
        if match := pattern.match(code):
            return match.group(1) if table is None else table.get(match.group(1))
    return None


_SIZED_KINDS = {"resistor", "capacitor", "inductor", "ferrite", "fuse"}


def _package_size_mismatch(snapshot: DesignSnapshot) -> list[Finding]:
    """A chip passive whose part number is one case size (CL10 = 0603, BLM18 = 0603, MF-MSMF = 1812) on a footprint
    of another (0402)."""
    groups: dict[tuple[str, str, str, str], list[str]] = {}
    for comp in snapshot.components:
        footprint = bom.package_of(comp.footprint)
        if comp.dnp or ar.part_kind(comp) not in _SIZED_KINDS or not footprint:
            continue
        named = [(name, text) for name, text in comp.fields.items() if name not in {"Footprint", "Datasheet", "lib_id"}]
        named.append(("Value", comp.value))
        # A symbol named after the part (JLC-style libraries: lib_id 'MyLib:CL21A226MAYNNNE') counts when no field does.
        named.append(("symbol name", comp.fields.get("lib_id", "").rpartition(":")[2]))
        for name, text in named:
            if isinstance(text, str) and (size := _mpn_package(text)):
                if size != footprint:
                    groups.setdefault((text.strip(), name, size, footprint), []).append(comp.reference)
                break
    findings = []
    for (text, name, size, footprint), refs in groups.items():
        refs = sorted(refs, key=_ref_order)
        findings.append(Finding(
            "part.footprint_kind_mismatch", Severity.WARNING,
            f"{', '.join(refs[:6])}{', …' if len(refs) > 6 else ''}: part number {text} is {size} but the footprint is "
            f"{footprint}", tuple(refs), (),
            f"{len(refs)} part{'s' if len(refs) > 1 else ''} on a {footprint} footprint carr{'y' if len(refs) > 1 else 'ies'} "
            f"{name} '{text}', whose "
            f"code means a {size} case, so the ordered part will not fit the pads.",
            f"Order the {footprint} version of the part, or change the footprint to {size}."))
    return findings


# An imperial case size written into the Value as a word of its own ('10M/0402(NC)', '100n 0805'), not inside a
# part number (RC0603FR...: decoded by _package_size_mismatch).
_VALUE_CASE = re.compile(r"(?<![A-Za-z0-9.])(0201|0402|0603|0805|1206|1210|1812|2010|2512)(?![A-Za-z0-9])")


def _value_case_size(snapshot: DesignSnapshot) -> list[Finding]:
    findings = []
    for comp in snapshot.components:
        footprint = bom.package_of(comp.footprint)
        if ar.part_kind(comp) not in _SIZED_KINDS or not footprint:   # DNP too: the footprint is for a later fit
            continue
        sizes = set(_VALUE_CASE.findall(comp.value))
        if len(sizes) != 1 or footprint in sizes:
            continue
        size = sizes.pop()
        findings.append(Finding(
            "part.footprint_kind_mismatch", Severity.INFO if comp.dnp else Severity.WARNING,
            f"{comp.reference}: Value '{comp.value.strip()}' says {size} but the footprint is {footprint}",
            (comp.reference,), (),
            f"{comp.reference}'s Value '{comp.value.strip()}' names a {size} case, but it is placed on a {footprint} "
            f"footprint ({comp.footprint}); the part ordered from the Value will not match the pads.",
            f"Make the footprint {size}, or correct the Value to {footprint}."))
    return findings


_NONPOLAR_SYMBOL = re.compile(r"C(?:_Small)?(?:_US)?")
_POLAR_MPN = re.compile(r"TAJ[A-Z]\d{3}|TAP\d{3}|T49[15][A-Z]\d{3}|293D\d{3}|F93\d[A-Z0-9]{3}")
_POLAR_WORDS = re.compile(r"(?i)\b(?:tantalum|electrolytic|alumini?um)\b")
_NOT_POLAR = re.compile(r"(?i)non[\s-]?polar|bipolar|unpolari")


def _polar_part(comp: Component) -> bool:
    mpns = _text_fields(comp, bom._MPN_FIELDS)
    texts = [comp.value, *(text for _, text in _text_fields(comp, _DESCRIPTION_FIELDS)), *(t for _, t in mpns)]
    return any(_POLAR_MPN.match(re.sub(r"\s+", "", t).upper()) for _, t in mpns) or any(
        _POLAR_WORDS.search(t) and not _NOT_POLAR.search(t) for t in texts)


def check_polarized_symbol(snapshot: DesignSnapshot) -> list[Finding]:
    findings, unmarked = [], []
    for comp in snapshot.components:
        lib_id = comp.fields.get("lib_id", "")
        if not lib_id or ar.part_kind(comp) != "capacitor" or not _NONPOLAR_SYMBOL.fullmatch(lib_id.rsplit(":", 1)[-1]):
            continue
        mpns = _text_fields(comp, bom._MPN_FIELDS)
        texts = [comp.value, *(text for _, text in _text_fields(comp, _DESCRIPTION_FIELDS)), *(t for _, t in mpns)]
        reason = next((f"its {name} field '{text}' is a tantalum part" for name, text in mpns
                       if _POLAR_MPN.match(re.sub(r"\s+", "", text).upper())), None)
        if reason is None:
            reason = next((f"'{text}' names a polarized capacitor" for text in texts
                           if _POLAR_WORDS.search(text) and not _NOT_POLAR.search(text)), None)
        if re.match(r"CP_|C_ELEC|CAPAE", comp.footprint.rsplit(":", 1)[-1].upper()):
            # The footprint marks + (pad 1), so the board is marked; the risk is that pad 1 landed on ground,
            # since a non-polar symbol's pin 1 is arbitrary.
            pads = {pin.number: pin.net for pin in comp.pins}
            plus, minus = pads.get("1", ""), pads.get("2", "")
            if plus and minus and ar.is_ground(plus) and not ar.is_ground(minus):
                findings.append(Finding(
                    "part.polarized_symbol", Severity.WARNING,
                    f"{comp.reference}'s + pad is on {plus}: the polarized capacitor would be fitted backwards",
                    (comp.reference,), (plus, minus),
                    f"{comp.reference} uses non-polar symbol {lib_id} on polarized footprint {comp.footprint}; "
                    f"footprint pad 1 (+) is on {plus}, pad 2 (-) on {minus}.",
                    "Use a polarized symbol (for example Device:C_Polarized) with + on the supply side."))
            elif not comp.dnp:
                unmarked.append(comp.reference)
            continue
        if reason:
            findings.append(Finding(
                "part.polarized_symbol", Severity.WARNING,
                f"{comp.reference} is a polarized capacitor drawn with a non-polar symbol", (comp.reference,), (),
                f"{comp.reference} uses symbol {lib_id} and footprint {comp.footprint} but {reason}, so the board "
                "has no polarity mark.",
                "Use a polarized symbol and footprint (for example Device:C_Polarized, CP_*) so + is marked."))
    if unmarked:
        # Polarity is right only because pad 1 happened to land on the higher net; the schematic shows no +.
        refs = tuple(sorted(unmarked, key=_ref_order))
        findings.append(Finding(
            "part.polarized_symbol", Severity.INFO,
            f"{', '.join(refs[:6])}{', …' if len(refs) > 6 else ''}: electrolytic footprint drawn with a non-polar symbol",
            refs, (), f"{len(refs)} capacitor{'s' if len(refs) > 1 else ''} on polarized electrolytic footprints use a "
            "non-polar symbol: the schematic shows no + side, so polarity depends on which pin happened to be pin 1.",
            "Use a polarized symbol (Device:C_Polarized) for electrolytics, with + on the higher-voltage net."))
    # The reverse: a polarized symbol on a plain ceramic chip footprint. Ceramics have no polarity, but the symbol
    # invites a tantalum or electrolytic buyer, and nothing on the board marks +.
    ceramic = [comp.reference for comp in snapshot.components
               if ar.part_kind(comp) == "capacitor" and not comp.dnp
               and re.search(r"(?i)C_Polari[sz]ed|(?:^|:)CP(?:_|$)", comp.fields.get("lib_id", ""))
               and re.search(r"(?:^|:)C_(?:0201|0402|0603|0805|1206|1210|1812)_", comp.footprint)
               and not _polar_part(comp)]   # a tantalum/electrolytic part number makes the symbol right
    if ceramic:
        refs = tuple(sorted(ceramic, key=_ref_order))
        findings.append(Finding(
            "part.polarized_symbol", Severity.INFO,
            f"{', '.join(refs[:6])}{', …' if len(refs) > 6 else ''} use a polarized symbol on a ceramic chip footprint",
            refs, (), f"{len(refs)} capacitor{'s' if len(refs) > 1 else ''} drawn with a polarized symbol sit on plain "
            "C_xxxx chip footprints: a ceramic has no polarity, and the symbol can lead to a tantalum or electrolytic "
            "being bought with no + mark on the board.",
            "Use the non-polar symbol (Device:C) for ceramics, or a CP_ footprint if a polarized part is intended."))
    return findings


_SUFFIX = r"(?:W|WS|WT|[-_/ ].*)?"
_SILICON = re.compile(r"(?:1N400[1-7]|1N4148|1N914|1N540[0-8]|BAV99|BAV70|US1[A-M]|S1[A-M]|M7)" + _SUFFIX)
_NOT_ZENER = re.compile(r"(?:1N400[1-7]|1N4148|1N914|1N58(?:1[7-9]|2[0-2])|SS[1-5]\d|B5819|B5817|B5822)" + _SUFFIX)


def check_diode_type_mismatch(snapshot: DesignSnapshot) -> list[Finding]:
    findings = []
    for comp in snapshot.components:
        lib_id = comp.fields.get("lib_id", "")
        symbol, value = lib_id.rsplit(":", 1)[-1].upper(), comp.value.strip().upper()
        if "SCHOTTKY" in symbol and _SILICON.fullmatch(value):
            drawn, actual = "Schottky", "a standard silicon diode"
        elif "ZENER" in symbol and _NOT_ZENER.fullmatch(value):
            drawn, actual = "Zener", "not a Zener"
        else:
            continue
        findings.append(Finding(
            "part.diode_type_mismatch", Severity.WARNING,
            f"{comp.reference} is drawn as a {drawn} diode but {comp.value} is {actual}", (comp.reference,), (),
            f"{comp.reference} uses symbol {lib_id} with value {comp.value}.",
            f"Use the symbol that matches {comp.value}, or change the value to the {drawn} part you meant."))
    return findings + _slow_bridge_clamps(snapshot)


# Bipolar H-bridges without internal clamp diodes; their datasheets ask for fast-recovery (trr <= 200 ns) diodes from
# each output to the motor supply and to ground. L293D/L6203 have the diodes built in and are not listed.
_BARE_BRIDGE = re.compile(r"L298[NP]?|L293[BE]?")
_STANDARD_RECOVERY = re.compile(r"(?:1N400[1-7]|1N540[0-8])" + _SUFFIX)


def _slow_bridge_clamps(snapshot: DesignSnapshot) -> list[Finding]:
    conn = snapshot.connectivity()
    comps = {comp.reference: comp for comp in snapshot.components}
    findings = []
    for bridge in snapshot.components:
        if bridge.dnp or not _BARE_BRIDGE.fullmatch(re.sub(r"\s+", "", bridge.value).upper()):
            continue
        outputs = {pin.net for pin in bridge.pins if pin.net
                   and re.fullmatch(r"OUT(?:PUT)?_?\d|\dY", re.sub(r"[~{}\s]", "", pin.name).upper())}
        slow = sorted({ref for net in outputs for ref, _ in conn.get(net, ())
                       if ref in comps and not comps[ref].dnp and ar.part_kind(comps[ref]) == "diode"
                       and _STANDARD_RECOVERY.fullmatch(re.sub(r"\s+", "", comps[ref].value).upper())}, key=_ref_order)
        if not slow:
            continue
        values = sorted({comps[ref].value.strip() for ref in slow})
        findings.append(Finding(
            "part.diode_type_mismatch", Severity.INFO,
            f"{bridge.reference} {bridge.value} output clamps {', '.join(slow[:6])} are standard-recovery {', '.join(values)}",
            (bridge.reference, *slow), tuple(sorted(outputs)),
            f"{', '.join(slow)} ({', '.join(values)}) clamp the outputs of {bridge.reference} ({bridge.value}). "
            f"{', '.join(values)} {'is a' if len(values) == 1 else 'are'} standard-recovery rectifier"
            f"{'' if len(values) == 1 else 's'} (trr in microseconds); the {bridge.value} datasheet asks for "
            "fast-recovery diodes (trr <= 200 ns). Under PWM the slow diodes conduct reverse current at every edge, "
            "which heats the bridge and diodes and adds switching spikes.",
            "Use fast-recovery or Schottky diodes rated for the motor voltage and current (e.g. UF4004, FR107, SS34)."))
    return findings


_E96 = sorted({Decimal(f"{10 ** (k / 96):.2f}") for k in range(96)})
_E_SERIES = bom._E24 | set(_E96) | {Decimal(f"{10 ** (k / 192):.2f}") for k in range(192)}


def _nearest_e96(mantissa: Decimal) -> Decimal:
    return min([*_E96, Decimal(10)], key=lambda e: abs(math.log(float(e) / float(mantissa))))


def check_nonstandard_value(snapshot: DesignSnapshot) -> list[Finding]:
    groups: dict[Decimal, list[str]] = {}
    for comp in snapshot.components:
        if comp.dnp or ar.part_kind(comp) != "resistor":
            continue
        parsed = bom.parse_value(comp.value, "resistor")
        if parsed is None or not Decimal(1) <= parsed.value <= Decimal(10_000_000):
            continue
        mantissa = bom._mantissa(parsed.value)
        # Potentiometers and trimmers come in 1-2-5 steps (5k, 50k): standard for them.
        pot = len(comp.pins) >= 3 or any(pin.undercounted for pin in comp.pins) or re.search(r"(?i)POT|TRIM", f"{comp.footprint} {comp.fields.get('lib_id', '')}")
        if mantissa in _E_SERIES or (pot and mantissa == 5):
            continue
        orderable = (_decode_mpn(text, "resistor") for _, text in _text_fields(comp, bom._MPN_FIELDS))
        if any(want is not None and _same(parsed.value, want) for want in orderable) or bom.lcsc_code(comp):
            continue  # a decoded MPN or an LCSC code names a part that exists at this value
        groups.setdefault(parsed.value.normalize(), []).append(comp.reference)
    findings = []
    for value, refs in sorted(groups.items()):
        refs = tuple(sorted(refs))
        near = bom.format_value(_nearest_e96(bom._mantissa(value)) * Decimal(10) ** value.adjusted(), "resistor")
        text = bom.format_value(value, "resistor")
        findings.append(Finding(
            "value.nonstandard", Severity.INFO,
            f"{text} is not a standard E24/E96/E192 resistor value ({', '.join(refs)})", refs, (),
            f"{', '.join(refs)} use {text}; the nearest E96 value is {near}.",
            f"Use {near} (or another stocked value) unless {text} was chosen deliberately."))
    return findings + _field_text_as_value(snapshot) + _impossible_chip_capacitance(snapshot)


# MLCC chip sizes top out around 100 uF (0805) to 220 uF (1206/1210): 330 uF or more on one of these lands is a
# unit slip (470uF written for 470pF) or a wrong footprint.
_CHIP_CAP_LAND = re.compile(r"(?i)(?:^|:)C_(0201|0402|0603|0805|1206|1210)_")


def _impossible_chip_capacitance(snapshot: DesignSnapshot) -> list[Finding]:
    findings = []
    for comp in snapshot.components:
        land = _CHIP_CAP_LAND.search(comp.footprint)
        if comp.dnp or not land or ar.part_kind(comp) != "capacitor":
            continue
        parsed = bom.parse_value(comp.value, "capacitor")
        if parsed is None or parsed.value < Decimal("330e-6"):
            continue
        findings.append(Finding(
            "value.nonstandard", Severity.WARNING,
            f"{comp.reference} {comp.value} does not exist in a {land.group(1)} chip capacitor", (comp.reference,),
            tuple(pin.net for pin in comp.pins if pin.net),
            f"{comp.reference} is valued {comp.value} on {comp.footprint}. Ceramic chip capacitors in this size stop "
            "far below that (about 100-220 uF even in 1206/1210), so the value has the wrong unit or the footprint "
            "is wrong.",
            "Check the intended value (pF/nF instead of uF?) or use a footprint for the capacitor type meant."))
    return findings


# Value fields holding other text: KiCad's SPICE model string, or a part-number label ("Part # ...", "P/N ...").
_NOT_A_VALUE = re.compile(r'(?i)\bmodel\s*=\s*"|\btype\s*=\s*"|^\s*(?:part\s*#|p/n\b|mpn\s*[:=])')


def _field_text_as_value(snapshot: DesignSnapshot) -> list[Finding]:
    groups: dict[str, list[str]] = {}
    for comp in snapshot.components:
        if not comp.dnp and _NOT_A_VALUE.search(comp.value):
            groups.setdefault(comp.value.strip(), []).append(comp.reference)
    if not groups:
        return []
    refs = tuple(sorted((ref for refs in groups.values() for ref in refs), key=_ref_order))
    return [Finding(
        "value.nonstandard", Severity.INFO,
        f"{', '.join(refs[:6])}{', …' if len(refs) > 6 else ''}: the Value holds other text instead of a part value",
        refs, (), "; ".join(f"{', '.join(sorted(r, key=_ref_order))} = '{value}'" for value, r in groups.items())
        + ". A SPICE model string or a part-number label in the Value field ends up in the BOM as the part's value.",
        "Put the part value (or plain part number) in Value and move the rest to its own field.")]


# --- part.pinout_mismatch ---------------------------------------------------------------------

_SOT23 = re.compile(r"(?:^|:)T?SOT-23(?:-3)?(?:_|$)")   # 3-pin SOT-23 / TSOT-23 (pin count is checked too)
_SOT23_BJT = {"1": "B", "2": "E", "3": "C"}   # JEDEC TO-236 BJT pinout (BC847, MMBT3904, S8050 SOT-23 ...)


def check_pinout_mismatch(snapshot: DesignSnapshot) -> list[Finding]:
    """A BJT drawn with a symbol whose pin numbers follow another package (TO-92 S8050/BC547: 1=E or 1=C) on a SOT-23
    footprint, whose pads are 1=B, 2=E, 3=C: the transistor is fitted with its pins swapped."""
    groups: dict[tuple[str, str], list[str]] = {}
    for comp in snapshot.components:
        if comp.dnp or ar.part_kind(comp) != "transistor" or len(comp.pins) != 3 or not _SOT23.search(comp.footprint)\
                or not all(pin.number for pin in comp.pins):
            continue
        names = {pin.number: re.sub(r"[~{}\s]", "", pin.name.upper())[:1] for pin in comp.pins}
        if set(names.values()) == {"B", "E", "C"} and names != _SOT23_BJT:
            order = " ".join(f"{n}={names[n]}" for n in sorted(names))
            groups.setdefault((comp.value, order), []).append(comp.reference)
    findings = []
    for (value, order), refs in groups.items():
        refs = sorted(refs, key=_ref_order)
        findings.append(Finding(
            "part.pinout_mismatch", Severity.ERROR,
            f"{', '.join(refs[:6])} ({value}): symbol pins {order} do not match the SOT-23 pads", tuple(refs), (),
            f"The symbol numbers its pins {order} (a TO-92 style order), but a SOT-23 BJT's pads are 1=B, 2=E, 3=C, so "
            "the fitted transistor has base, emitter and collector swapped.",
            "Use a symbol whose pin numbers match the SOT-23 part (e.g. Device:Q_NPN_BEC), or the TO-92 footprint."))
    return findings
