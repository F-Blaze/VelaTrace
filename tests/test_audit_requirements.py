"""Why a design cannot be checked: each refusal says what is true for it."""
import pytest

from velatrace.audit import require_connectivity
from velatrace.errors import ValidationError
from velatrace.models import Component, DesignSnapshot, Pin


def _refusal(*refs, source="ipc-pcb"):
    parts = tuple(Component(ref, "10k", "R:R_0402", (Pin("1", "A"), Pin("2", "B"))) for ref in refs)
    with pytest.raises(ValidationError) as caught:
        require_connectivity(DesignSnapshot(parts, source))
    return str(caught.value)


def test_no_parts():
    assert _refusal() == "No part in this design is connected to a net, so there is nothing to check."


def test_parts_without_a_reference_are_counted():
    assert _refusal("R1", "") == "1 part has no reference. Give every part a reference such as R1, then try again."
    assert _refusal("", "R1", "").startswith("2 parts have no reference.")


def test_repeated_references_on_a_board_are_named_without_claiming_a_panel():
    assert _refusal("R10", "R2", "C1", "R2", "R10") == (
        "Several parts on this board use the same reference (R2, R10). A panel repeats every reference: if this is "
        "one, open the single-board file instead. Otherwise give each part its own reference in the schematic and "
        "update the PCB, then try again.")
    refs = [f"R{i}" for i in range(1, 10)]
    assert "(R1, R2, R3, R4, R5, R6, …)" in _refusal(*refs, *refs)
    assert "(R?)" in _refusal("R?", "R?")  # an unannotated board gets the board advice, not "export the netlist"


def test_repeated_references_in_a_schematic_use_the_netlist_wording():
    message = _refusal("R1", "R1", source="kicad-cli-schematic")
    assert message.startswith("Several parts use the same reference (R1).") and "panel" not in message


def test_a_design_with_unique_references_passes():
    require_connectivity(DesignSnapshot((Component("R1", "", "", (Pin("1", "A"),)), Component("R2", "", "")), "ipc-pcb"))
