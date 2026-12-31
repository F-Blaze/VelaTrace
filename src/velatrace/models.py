"""Immutable design facts; all design-origin strings are untrusted data."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Mapping

if TYPE_CHECKING:
    from .copper import BoardCopper


@dataclass(frozen=True)
class Pin:
    number: str
    net: str
    name: str = ""
    # Schematic electrical type (e.g. "power_in", "input", "passive"); "" when the
    # source does not provide it (the PCB IPC path does not).
    electrical_type: str = ""
    # Absolute pad position on the board; None for schematic/netlist sources.
    position_mm: tuple[float, float] | None = None
    # Pad centre relative to the footprint origin in the footprint's own unrotated frame
    # (footprint-fit check); None when the source does not provide it.
    offset_mm: tuple[float, float] | None = None
    # The pad has a drill (PTH or NPTH); None when unknown.
    through_hole: bool | None = None
    # Copper extent of the pad (width, height) in the same footprint frame as offset_mm; None when unknown.
    size_mm: tuple[float, float] | None = None

    @property
    def no_connect(self) -> bool:
        """The schematic flags this pin as intentionally unconnected (pin type or NC flag)."""
        return "no_connect" in self.electrical_type

    @property
    def undercounted(self) -> bool:
        """A schematic pin drawn without a number. KiCad's netlist lists only one such pin per part and net and
        drops the others, so the part may have more pins on this net than the snapshot shows: never call the pin
        open, alone or undriven. Unnumbered board pads (they have a position) are all listed."""
        return not self.number and self.position_mm is None

    @property
    def label(self) -> str:
        return f"pin {self.number}" if self.number else "unnumbered pin"

    @property
    def shown(self) -> str:
        """Name, else number, for lists of pins in a finding; never empty."""
        return self.name or self.number or "unnumbered"


@dataclass(frozen=True)
class Component:
    reference: str
    value: str
    footprint: str
    pins: tuple[Pin, ...] = ()
    fields: Mapping[str, str] = field(default_factory=dict)
    position_mm: tuple[float, float] | None = None
    kind: str = "unknown"
    uuid: str = ""
    dnp: bool = False

    @property
    def nets(self) -> frozenset[str]:
        return frozenset(pin.net for pin in self.pins if pin.net)


@dataclass(frozen=True)
class DesignSnapshot:
    components: tuple[Component, ...]
    source: str
    path: Path | None = None
    copper_layers: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    # Routed copper (tracks, vias, zone fills, layer models, net classes); None for
    # sources without copper (netlists, schematics) - copper checks then skip.
    copper: "BoardCopper | None" = None

    def connectivity(self) -> dict[str, tuple[tuple[str, str], ...]]:
        graph: dict[str, list[tuple[str, str]]] = {}
        for component in self.components:
            for pin in component.pins:
                if pin.net:
                    graph.setdefault(pin.net, []).append((component.reference, pin.number))
        return {net: tuple(nodes) for net, nodes in graph.items()}
