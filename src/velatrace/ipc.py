"""Official kicad-python adapter. This module deliberately exposes no writes.

All board mutations belong to the separately reviewed write-safety boundary.
"""
from dataclasses import replace
import math
from pathlib import Path
from typing import Any

from .candidate import read_board as read_board_file
from .copper import pad_pins, plain_net, read_copper_ipc
from .errors import CapabilityError, ValidationError
from .models import Component, DesignSnapshot, Pin


def _pin(fp: Any, pad: Any, bottom: bool) -> Pin:
    """A pad as a Pin. Children carry absolute board positions (kipy docs), so the footprint-frame
    offset undoes the footprint rotation (KiCad's, y down) and, on the back side, the x mirror."""
    position = (pad.position.x / 1_000_000, pad.position.y / 1_000_000)
    offset = through_hole = size = None
    try:
        angle = math.radians(fp.orientation.degrees)
        dx, dy = (pad.position.x - fp.position.x) / 1_000_000, (pad.position.y - fp.position.y) / 1_000_000
        offset = (dx * math.cos(angle) - dy * math.sin(angle), dx * math.sin(angle) + dy * math.cos(angle))
        if bottom:
            offset = (-offset[0], offset[1])
        drill = pad.padstack.drill.diameter
        through_hole = drill.x > 0 or drill.y > 0
        layers = pad.padstack.copper_layers   # first copper layer's box; the pad's angle is board-absolute
        if layers and layers[0].size.x > 0 and layers[0].size.y > 0:
            w, h = layers[0].size.x / 1_000_000, layers[0].size.y / 1_000_000
            turn = math.radians(pad.padstack.angle.degrees - fp.orientation.degrees)
            size = (abs(w * math.cos(turn)) + abs(h * math.sin(turn)), abs(w * math.sin(turn)) + abs(h * math.cos(turn)))
        from kipy.proto.board.board_types_pb2 import PadType
        if pad.pad_type == PadType.PT_NPTH:   # a bare hole has no copper to solder: not a pad for the fit checks
            offset = size = None
    except Exception:  # a missing field leaves the fit data unknown, never fails the board read
        pass
    return Pin(pad.number, pad.net.name, position_mm=position, offset_mm=offset, through_hole=through_hole,
               size_mm=size)


def with_pin_data(snapshot: DesignSnapshot) -> DesignSnapshot:
    """Pin names and electrical types from the saved board file, which the IPC API leaves out. Read only. A pad gets them
    only while its reference, number and net are the same in the open board; anything else stays as the API gave it,
    also when the board was never saved or the file cannot be read (check_coverage then says what was skipped)."""
    if snapshot.path is None:
        return snapshot
    try:
        pins = pad_pins(read_board_file(snapshot.path)[1])
    except (OSError, ValidationError, ValueError, TypeError, IndexError):   # missing, locked, not UTF-8 or malformed
        return snapshot

    def named(ref: str, pin: Pin) -> Pin:
        net = plain_net(pin.net)   # "/AC{slash}L" from the API is "/AC/L" in a schematic netlist
        name, kind = pins.get((ref, pin.number, net), (pin.name, pin.electrical_type))
        return replace(pin, net=net, name=name, electrical_type=kind)
    return replace(snapshot, components=tuple(
        replace(comp, pins=tuple(named(comp.reference, pin) for pin in comp.pins)) for comp in snapshot.components))


COPPER_UNREAD = "Could not read the board copper; high-speed and copper checks are skipped:"
# KiCad gets this long to send the whole board for the heavy checks (14 MB took 13 s on a busy PC; files go to 32 MB).
COPPER_TIMEOUT_MS = 120_000


class KiCadReader:
    def __init__(self, client: Any):
        self.client = client
        version = client.get_version()
        if version.major < 9:
            raise CapabilityError("VelaTrace requires KiCad 9 or newer with IPC enabled.")
        self.version = (version.major, version.minor, version.patch)

    @classmethod
    def connect(cls, timeout_ms: int = 2000) -> "KiCadReader":
        """timeout_ms bounds each request; the heavy checks' whole-board copper read needs longer."""
        try:
            from kipy import KiCad
            return cls(KiCad(timeout_ms=timeout_ms))
        except ImportError as exc:
            raise CapabilityError("Install the pinned kicad-python dependency first.") from exc
        except CapabilityError:
            raise
        except Exception as exc:
            raise CapabilityError(
                "Cannot connect to KiCad. Open PCB Editor and enable Preferences > Plugins > IPC API."
            ) from exc

    def read_board(self, copper: bool = False) -> DesignSnapshot:
        """Footprints, pads and copper layers of the open board; with ``copper`` also its
        routed copper (live text, unsaved edits included) for the high-speed checks."""
        from kipy.board_types import Field
        from kipy.proto.board.board_types_pb2 import BoardLayer
        from kipy.util.board_layer import canonical_name, is_copper_layer

        board = self.client.get_board()
        components = []
        for fp in board.get_footprints():
            fields = {item.name: item.text.value for item in fp.texts_and_fields
                      if isinstance(item, Field)}
            library = fp.definition.id
            components.append(Component(
                reference=fp.reference_field.text.value,
                value=fp.value_field.text.value,
                footprint=f"{library.library}:{library.name}",
                pins=tuple(_pin(fp, pad, fp.layer == BoardLayer.BL_B_Cu) for pad in fp.definition.pads),
                fields=fields,
                position_mm=(fp.position.x / 1_000_000, fp.position.y / 1_000_000),
                uuid=fp.id.value,
                dnp=fp.attributes.do_not_populate,
            ))
        warnings = ["Footprint positions are geometry, not proof that placement is complete."]
        try:
            if self.version >= (9, 0, 5):
                layer_ids = board.get_enabled_layers()
            else:
                layer_ids = [entry.layer for entry in board.get_stackup().layers if entry.enabled]
            copper_layers = tuple(canonical_name(layer) for layer in layer_ids if is_copper_layer(layer))
        except Exception:
            copper_layers = ()
            warnings.append("Could not read the enabled copper layers; routing is unavailable.")
        board_path = Path(board.name) if board.name else None
        if board_path is not None and not board_path.is_absolute():
            project_path = Path(board.document.project.path)
            if project_path.is_absolute():
                project_dir = project_path.parent if project_path.suffix == ".kicad_pro" else project_path
                board_path = project_dir / board_path
            else:
                board_path = None
                warnings.append("KiCad did not provide an absolute board path; routing is unavailable.")
        routed = None
        if copper:
            try:
                routed = read_copper_ipc(board)
            except Exception as exc:
                warnings.append(f"{COPPER_UNREAD} {str(exc) or type(exc).__name__}")
        if routed is not None and routed.pin_names:
            # IPC pads carry no pin names; the board text does (pinfunction), and the heavy checks use them
            # (USB D+/D- pins, clock pins) when net names say nothing.
            components = [replace(comp, pins=tuple(replace(pin, name=routed.pin_names.get((comp.reference, pin.number), pin.name))
                                                    for pin in comp.pins)) for comp in components]
        # Net names, not internal net codes, identify connectivity.
        return DesignSnapshot(tuple(components), "ipc-pcb", board_path,
                              copper_layers=copper_layers, warnings=tuple(warnings), copper=routed)

    def export_dsn(self, destination: Path) -> None:
        raise CapabilityError(
            "The pinned IPC client cannot export DSN. Export Specctra DSN from KiCad's File menu; "
            "routing must verify it matches the saved board before use."
        )
