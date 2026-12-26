"""Schematic symbols with pins that have no number: KiCad writes them as pin="" and lists only one per part and net."""
from pathlib import Path

import pytest

from velatrace.audit_rules import run_rules, terminals, two_terminal_nets
from velatrace.bom import bom_findings
from velatrace.errors import ValidationError
from velatrace.models import Component, DesignSnapshot, Pin
from velatrace.netlist import read_xml_netlist


def _read(tmp_path, nets, parts):
    """nets: name -> [(ref, number, name, type)]; parts: ref -> (value, footprint)."""
    path = Path(tmp_path) / "n.xml"
    path.write_text(
        "<export><components>"
        + "".join(f'<comp ref="{ref}"><value>{value}</value><footprint>{footprint}</footprint></comp>'
                  for ref, (value, footprint) in parts.items())
        + "</components><nets>"
        + "".join(f'<net name="{net}">' + "".join(
            f'<node ref="{ref}" pin="{number}" pinfunction="{name}" pintype="{kind}"/>' for ref, number, name, kind in nodes)
            + "</net>" for net, nodes in nets.items())
        + "</nets></export>", encoding="utf-8")
    return read_xml_netlist(path)


def _audit(snapshot):
    return run_rules(snapshot, providers=[lambda s: bom_findings(s, None)], include_experimental=True)


IC = ("SENSOR9", "Package_SO:SOIC-8")
R = ("10k", "Resistor_SMD:R_0402")
C = ("100nF", "Capacitor_SMD:C_0402")


def test_unnumbered_pins_on_different_nets_stay_separate(tmp_path):
    snap = _read(tmp_path, {"A": [("U1", "", "OE", "input"), ("R1", "1", "", "passive")],
                            "B": [("U1", "", "OE", "input"), ("U1", "4", "VDD", "power_in"), ("R1", "2", "", "passive")]},
                 {"U1": IC, "R1": R})
    assert [(pin.number, pin.net, pin.name) for pin in snap.components[0].pins] == [
        ("", "A", "OE"), ("", "B", "OE"), ("4", "B", "VDD")]
    assert snap.connectivity() == {"A": (("U1", ""), ("R1", "1")), "B": (("U1", ""), ("U1", "4"), ("R1", "2"))}
    assert sorted(terminals(snap.components[0]).values()) == ["A", "B", "B"]


def test_kicad10_name_suffix_is_stripped_from_unnumbered_pins(tmp_path):
    snap = _read(tmp_path, {"A": [("U1", "", "OE_", "input"), ("U1", "9", "N_9", "input")]}, {"U1": IC})
    assert [pin.name for pin in snap.components[0].pins] == ["OE", "N"]


@pytest.mark.parametrize("node", ['<node pin="1"/>', '<node ref="" pin="1"/>', '<node ref="" pin=""/>', '<node ref="U1"/>'])
def test_node_without_a_reference_or_a_pin_attribute_is_still_refused(tmp_path, node):
    path = tmp_path / "bad.xml"
    path.write_text(f'<export><components><comp ref="U1"/></components><nets><net name="A">{node}</net></nets></export>')
    with pytest.raises(ValidationError, match="without a reference or pin attribute"):
        read_xml_netlist(path)


def test_unannotated_parts_are_not_merged_through_unnumbered_pins(tmp_path):
    one = {"A": [("U?", "", "OE", "input"), ("R1", "1", "", "passive")],
           "B": [("U?", "", "VDD", "power_in"), ("R1", "2", "", "passive")]}
    assert len(_read(tmp_path, one, {"U?": IC, "R1": R}).components[0].pins) == 2
    two = {"A": [("C?", "", "", "passive")], "B": [("C?", "", "", "passive")]}
    with pytest.raises(ValidationError, match="unannotated"):
        _read(tmp_path, two, {"C?": C})


def test_capacitor_and_pull_ups_with_unnumbered_pins_still_count(tmp_path):
    def design(number):
        n = (lambda i: str(i)) if number else (lambda i: "")
        return _read(tmp_path, {
            "+3V3": [("U1", "1", "VDD", "power_in"), ("U2", "1", "VDD", "power_in"),
                     *((ref, n(1), "", "passive") for ref in ("C1", "R1", "R2"))],
            "GND": [("U1", "2", "GND", "power_in"), ("U2", "2", "GND", "power_in"), ("C1", n(2), "", "passive")],
            "SDA": [("U1", "3", "SDA", "bidirectional"), ("U2", "3", "SDA", "bidirectional"), ("R1", n(2), "", "passive")],
            "SCL": [("U1", "4", "SCL", "input"), ("U2", "4", "SCL", "input"), ("R2", n(2), "", "passive")],
        }, {"U1": IC, "U2": ("MCU7", "Package_QFP:LQFP-32"), "C1": C, "R1": R, "R2": R})
    snap = design(number=False)
    assert two_terminal_nets(snap.components[2]) == ("+3V3", "GND")
    assert [f for f in _audit(snap) if f.rule != "audit.coverage"] == _audit(design(number=True))
    assert not {f.rule for f in _audit(snap)} & {"decoupling.missing", "i2c.pullup.missing"}


def _rules(tmp_path, number):
    """U1: OE alone on a named net, EN and VDDIO on KiCad's unconnected nets. With numbers each is reported."""
    n = (lambda i: str(i)) if number else (lambda i: "")
    return _audit(_read(tmp_path, {
        "/SPARE": [("U1", n(1), "OE", "input")],
        "unconnected-(U1-EN-Pad)": [("U1", n(2), "EN", "input")],
        "unconnected-(U1-VDDIO-Pad)": [("U1", n(3), "VDDIO", "power_in")],
        "+3V3": [("U1", n(4), "VDD", "power_in"), ("C1", "1", "", "passive")],
        "GND": [("U1", n(5), "GND", "power_in"), ("C1", "2", "", "passive")],
    }, {"U1": IC, "C1": C}))


def test_unnumbered_pin_is_never_called_open_or_alone(tmp_path):
    claims = {"net.single_pin", "pin.input_floating", "pin.power_unconnected"}
    assert claims <= {f.rule for f in _rules(tmp_path, number=True)}
    assert not claims & {f.rule for f in _rules(tmp_path, number=False)}


def test_coverage_note_names_the_parts_with_skipped_pins(tmp_path):
    (note,) = [f for f in _rules(tmp_path, number=False) if f.rule == "audit.coverage"]
    assert note.refs == ("U1",) and "without a number" in note.title
    assert "audit.coverage" not in {f.rule for f in _rules(tmp_path, number=True)}
    fiducial = _read(tmp_path, {"unconnected-(J1-Pad)": [("J1", "", "", "passive+no_connect")],
                                "GND": [("R1", "1", "", "passive")]}, {"J1": ("Fiducial", ""), "R1": R})
    assert "audit.coverage" not in {f.rule for f in _audit(fiducial)}


def test_rail_is_not_called_undriven_when_the_driver_pin_may_be_hidden(tmp_path):
    def rules(number):
        return {f.rule for f in _audit(_read(tmp_path, {
            "+5V": [("J1", "1", "", "passive"), ("U1", number, "VIN", "power_in"), ("C1", "1", "", "passive")],
            "GND": [("J1", "2", "", "passive"), ("U1", "2", "GND", "power_in"), ("C1", "2", "", "passive")],
        }, {"J1": ("Conn_01x02", "Connector_JST:JST_PH_1x02"), "U1": IC, "C1": C}))}
    assert "connector.power_unprotected" in rules("1")
    assert "connector.power_unprotected" not in rules("")


def test_findings_name_an_unnumbered_pin_in_words(tmp_path):
    signals = {net: [("U1", number, net, "output"), ("U2", number, net, "input")] for net, number in (("A", "3"), ("B", "4"))}
    found = _audit(_read(tmp_path, {
        "+3V3": [("U1", "", "VDD", "power_in"), ("U2", "", "", "power_in")],
        "GND": [("U1", "2", "GND", "power_in"), ("U2", "2", "GND", "power_in")], **signals,
    }, {"U1": IC, "U2": ("OTHER8", "Package_SO:SOIC-8")}))
    evidence = next(f.evidence for f in found if f.rule == "decoupling.missing")
    assert evidence.startswith("U1 unnumbered pin (VDD); U2 unnumbered pin on +3V3")


def test_identical_parts_with_unnumbered_pins_are_not_called_duplicates(tmp_path):
    def rules(numbers):
        nodes = {net: [(ref, number, "", "passive") for ref in ("U1", "U2")]
                 for net, number in zip(("A", "B", "GND"), numbers)}
        return {f.rule for f in _audit(_read(tmp_path, nodes, {"U1": IC, "U2": IC}))}
    assert "duplicate.parallel_ic" in rules("123")
    assert "duplicate.parallel_ic" not in rules(("", "", "3"))


def test_unnumbered_board_pads_stay_mechanical():
    """The live board lists every pad, so an unnumbered one is known not to be a schematic pin."""
    pad = Pin("", "GND", position_mm=(1.0, 2.0))
    assert not pad.undercounted
    assert terminals(Component("J1", "", "", (Pin("1", "A", position_mm=(0.0, 0.0)), pad))) == {"1": "A"}
    finding = next(f for f in _audit(DesignSnapshot((Component("U1", "X", "Package_SO:SOIC-8", (
        Pin("", "/LONELY", position_mm=(0.0, 0.0)), Pin("2", "GND", position_mm=(1.0, 0.0)))),), "ipc-pcb"))
        if f.rule == "net.single_pin")
    assert finding.title == "Net /LONELY reaches only U1 unnumbered pin"


def test_schematic_comparison_leaves_unnumbered_pins_out():
    from velatrace.copper import BoardCopper
    from velatrace.rules_copper import schematic_sync
    from test_rules_copper import TWO, pad
    schematic = DesignSnapshot((
        Component("U1", "X", "", (Pin("1", "/A"), Pin("2", "GND"), Pin("", "/B", "OE"), Pin("", "/C", "EN"))),
        Component("R1", "1k", "", (Pin("1", "/A"), Pin("2", "GND"))),
        Component("R2", "1k", "", (Pin("1", "/B"), Pin("2", "/C")))), "sch")
    pads = (pad("U1", "1", "/A", 0, 0), pad("U1", "2", "GND", 0, 1), pad("U1", "", "/C", 0, 2),
            pad("R1", "1", "/A", 1, 0), pad("R1", "2", "GND", 1, 1), pad("R2", "1", "/B", 2, 0), pad("R2", "2", "/C", 2, 1))
    copper = BoardCopper(TWO, 1.6, (), (), (), frozenset(), {}, {}, pads=pads)
    assert schematic_sync(schematic)(DesignSnapshot((), "pcb", copper=copper)) == []


def test_routing_checks_refuse_a_schematic_with_unnumbered_pins(tmp_path):
    import threading
    from unittest.mock import patch
    from velatrace.kicad_cli import KiCadCli
    cli = object.__new__(KiCadCli)
    cli._exportable, cli._export_lock = set(), threading.Lock()
    board = tmp_path / "board.kicad_pcb"
    board.write_text("fixture")
    board.with_suffix(".kicad_sch").write_text("fixture schematic")
    schematic = DesignSnapshot((Component("U7", "X", "", (Pin("1", "A"), Pin("", "B", "OE"))),), "kicad-cli-schematic")
    with patch.object(cli, "schematic_snapshot", return_value=schematic), patch.object(cli, "_run") as run:
        for _ in range(2):  # a refusal is never remembered as a pass
            with pytest.raises(ValidationError, match=r"pins without a number \(U7\)"):
                cli.drc(board)
        run.assert_not_called()
