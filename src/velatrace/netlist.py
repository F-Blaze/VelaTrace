"""Read real connectivity from KiCad's XML netlist, including hierarchical exports."""
from pathlib import Path
import xml.etree.ElementTree as ET

from .errors import ValidationError
from .models import Component, DesignSnapshot, Pin


class _NoDeclarations(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        # Parser callbacks see declarations in every supported XML encoding;
        # an ASCII byte scan alone misses UTF-16 documents.
        raise ValidationError("Netlist includes unsupported XML declarations.")


def reference_list(refs) -> str:
    """"C2, C10, R3, …": at most six references, in reading order, for a message."""
    refs = [ref[:40] for ref in sorted(refs, key=lambda ref: (ref.rstrip("0123456789"), len(ref), ref))]
    return ", ".join(refs[:6]) + (", …" if len(refs) > 6 else "")


def shared_references(shared: dict[str, None], listed_once: bool = False) -> ValidationError:
    if all(ref.endswith("?") for ref in shared):
        return ValidationError(
            f"Schematic has unannotated parts ({next(iter(shared))}); annotate it and export the netlist again.")
    return ValidationError(
        f"Several parts use the same reference ({reference_list(shared)}). "
        "Give each part its own reference in the schematic, then try again."
        + (" If a reference is used only once, its symbol repeats a pin number." if listed_once else ""))


def read_xml_netlist(path: Path) -> DesignSnapshot:
    if path.stat().st_size > 25_000_000:
        raise ValidationError("Netlist is too large.")
    payload = path.read_bytes()
    if len(payload) > 25_000_000 or b"<!DOCTYPE" in payload.upper() or b"<!ENTITY" in payload.upper():
        raise ValidationError("Netlist is too large or includes unsupported XML declarations.")
    try:
        root = ET.fromstring(payload, parser=ET.XMLParser(target=_NoDeclarations()))
    except ET.ParseError as exc:
        raise ValidationError("Cannot parse KiCad XML netlist; export again with --format kicadxml.") from exc
    if root.tag != "export" or root.find("components") is None or root.find("nets") is None:
        raise ValidationError("A KiCad connectivity netlist is required, not a flat BOM.")
    nodes = [(net.get("name", ""), node) for net in root.findall("./nets/net") for node in net.findall("node")]
    # KiCad 10 writes pinfunction as "<name>_<number>"; strip it only when every named pin
    # in the file follows that form, so a real pin called "IO_1" from older exports survives.
    named = [(node.get("pinfunction", ""), node.get("pin", "")) for _, node in nodes if node.get("pinfunction")]
    suffixed = bool(named) and all(func.endswith("_" + number) for func, number in named)
    pins: dict[tuple, Pin] = {}
    unannotated: dict[tuple[str, str], str] = {}
    shared: dict[str, None] = {}  # one reference on several parts: a pin does not say which part it is on
    for name, node in nodes:
        if not name:
            raise ValidationError("Netlist contains a net without a name.")
        ref, number = node.get("ref", ""), node.get("pin")
        if not ref or number is None:
            raise ValidationError("Netlist contains a node without a reference or pin attribute.")
        func = node.get("pinfunction", "")
        if suffixed and func:
            func = func[:-len(number) - 1]
        # A symbol pin drawn without a number (pin="") has no identity to compare, so each one stays a pin of its own.
        key = (ref, number) if number else (ref, "", len(pins))
        if not number and ref.endswith("?") and unannotated.setdefault((ref, func), name) != name:
            # The same pin of "U?" on two nets: probably several parts, which only the pin numbers would show.
            shared[ref] = None
        if key in pins:
            # Repeated pad numbers (e.g. a 4-pad switch numbered 1,1,2,2): one pad wired, the
            # twin left on KiCad's "unconnected-(...)" net. The real net wins.
            if name.startswith("unconnected-("):
                continue
            if not pins[key].net.startswith("unconnected-("):
                shared[ref] = None
                continue
        pins[key] = Pin(number, name, func, node.get("pintype", ""))
    by_ref: dict[str, list[Pin]] = {}
    for key, pin in pins.items():
        by_ref.setdefault(key[0], []).append(pin)
    components = []
    references: set[str] = set()
    twice: set[str] = set()
    for comp in root.findall("./components/comp"):
        ref = comp.get("ref", "")
        if not ref:
            raise ValidationError("Netlist contains a component without a reference.")
        if ref in references:
            twice.add(ref)
            continue
        references.add(ref)
        fields = {item.get("name", ""): item.text or "" for item in comp.findall("./fields/field")}
        source = comp.find("libsource")  # the symbol this part was placed from, e.g. Device:R_Small
        if source is not None and source.get("part"):
            fields.setdefault("lib_id", f"{source.get('lib', '')}:{source.get('part')}")
        if comp.find("./property[@name='exclude_from_board']") is not None:   # a symbol with no part on the PCB
            fields.setdefault("exclude_from_board", "yes")
        components.append(Component(ref, comp.findtext("value", ""), comp.findtext("footprint", ""),
                                    tuple(by_ref.get(ref, ())), fields,
                                    dnp=comp.find("./property[@name='dnp']") is not None))
    if shared or twice:
        raise shared_references(shared | dict.fromkeys(sorted(twice)), listed_once=bool(shared.keys() - twice))
    if set(by_ref) - references:
        raise ValidationError("Netlist connectivity refers to unknown components.")
    return DesignSnapshot(tuple(components), "kicad-xml-netlist", path)
