"""Offscreen tests for the drawing of the board and its route."""
import math
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from velatrace import ui_effects
from velatrace.models import Component, DesignSnapshot, Pin
from velatrace.ses import RoutePlan, Track, Via, ViaSpec
from velatrace.ui import RouteCanvas
from velatrace.ui_board import BoardView, _growth, _pads, _unrouted, board_outline

app = QApplication.instance() or QApplication([])


def part(ref, x, y, net="N", turn=0.0, mirror=1):
    """Two pads, 2 mm apart, 1 x 0.4 mm each, turned as KiCad turns footprints (y down)."""
    pins = []
    for number, ox in (("1", -1.0), ("2", 1.0)):
        c, s = math.cos(turn), math.sin(turn)
        pins.append(Pin(number, net if number == "1" else "GND", position_mm=(x + ox * c, y - ox * s),
                        offset_mm=(mirror * ox, 0.0), size_mm=(1.0, .4)))
    return Component(ref, "1k", "R", tuple(pins), position_mm=(x, y))


PLAN = RoutePlan("b", (Track("N", "F.Cu", .2, ((0, 0), (3, 0), (3, -4))), Track("M", "B.Cu", .2, ((0, -9), (1, -9)))),
                 (Via("N", (3, 0), ViaSpec(.6, .3, ("F.Cu", "B.Cu"))),))


class BoardTests(unittest.TestCase):
    def tearDown(self):
        ui_effects.set_motion(True)

    def test_a_turned_part_gets_turned_pads(self):
        for turn, wide in ((0.0, True), (math.pi / 2, False)):
            for mirror in (1, -1):
                _, _, _, corners = next(_pads(part("R1", 10, 10, turn=turn, mirror=mirror)))
                width = max(p[0] for p in corners) - min(p[0] for p in corners)
                self.assertAlmostEqual(width, 1.0 if wide else .4, places=3)

    def test_copper_grows_from_end_to_end_and_every_net_finishes_together(self):
        rows = _growth(PLAN)
        self.assertEqual(len(rows), 3)
        self.assertEqual({row[6]: max(r[5] for r in rows if r[6] == row[6]) for row in rows}, {"N": 1.0, "M": 1.0})
        self.assertEqual([round(r[5], 3) for r in rows if r[6] == "N"], [round(3 / 7, 3), 1.0])

    def test_unrouted_lines_join_every_pad_once(self):
        self.assertEqual(len(list(_unrouted([(0, 0), (1, 0), (5, 0), (6, 0)]))), 3)
        self.assertEqual(list(_unrouted([(0, 0)] * 201)), [])

    def test_a_verdict_ends_the_drawing_and_a_design_without_positions_has_no_map(self):
        canvas = RouteCanvas()
        canvas.resize(400, 300)
        canvas.set_board(DesignSnapshot((part("R1", 0, 0), part("R2", 3, 4)), "ipc-pcb"))
        canvas.show()
        canvas.plan = PLAN
        if ui_effects.motion_enabled():
            self.assertLess(canvas.grown, 1)
        canvas.set_state("Blocked: 3 DRC errors", "bad")
        self.assertEqual(canvas.grown, 1)
        self.assertEqual(canvas.accessibleName(), "Blocked: 3 DRC errors")
        self.assertFalse(canvas.grab().isNull())
        canvas.set_board(DesignSnapshot((Component("R1", "1k", "R", (Pin("1", "N"),)),), "netlist"))
        self.assertFalse(canvas.has_board)
        canvas.close()

    def test_router_rounds_are_kept_and_nothing_else_becomes_progress(self):
        view = BoardView()
        for line in ("Routing copper paths", "Routing · round 1: 7 nets in conflict, 0 connections blocked",
                     "Routing · round 2: 3 nets in conflict, 0 connections blocked", "Routing · tidy-up: 7 nets shortened"):
            view.progress(line)
        self.assertEqual(view.rounds, [(1, 7), (2, 3)])

    def test_marks_and_pointing_at_a_finding(self):
        view = BoardView()
        view.resize(500, 160)
        view.set_board(DesignSnapshot((part("R1", 0, 0), part("R2", 9, 4)), "ipc-pcb"))
        view.set_marks({"R1": "error", "R2": "saving", "R9": "info"})  # R9 is not on the board
        self.assertEqual(set(view.marks), {"R1", "R2"})
        self.assertEqual(view.accessibleDescription(), "2 parts with findings")
        view.focus(("R1", "R9"), ("N",))
        self.assertEqual((view.focus_refs, view.lit), (("R1",), {"N"}))
        view.grab()
        picked = []
        view.picked.connect(picked.append)
        QTest.mouseClick(view, Qt.MouseButton.LeftButton, pos=view._box(view._cache[1], "R2").center().toPoint())
        self.assertEqual(picked, ["R2"])
        view.set_board(DesignSnapshot((part("C1", 0, 0),), "ipc-pcb"))
        self.assertEqual((view.marks, view.focus_refs), ({}, ()))
        view.grab()

    def test_a_new_route_never_keeps_the_copper_of_the_last_one(self):
        canvas = RouteCanvas()
        canvas.resize(400, 300)
        canvas.plan = PLAN
        canvas.plan = None
        canvas.show_applied(PLAN)
        self.assertTrue(canvas.applied)
        canvas.clear()
        self.assertFalse(canvas.applied)
        self.assertEqual((canvas._rows, canvas._vias, canvas.state), ([], [], ("", "")))

    def test_open_connections_are_the_ones_kicad_reports_once_drc_has_answered(self):
        canvas = RouteCanvas()
        canvas.resize(400, 300)
        canvas.set_board(DesignSnapshot((part("R1", 0, 0), part("R2", 3, 4), part("R3", 9, 0)), "ipc-pcb"))
        canvas.plan = PLAN   # copper on N, none on GND
        self.assertEqual({net for net, _ in canvas.open_lines()}, {"GND"})
        canvas.missing = (((2, 4), (8, 0)),)   # N is only partly joined, GND goes through a pour
        self.assertEqual([line for _, line in canvas.open_lines()], [((2, 4), (8, 0))])
        self.assertFalse(canvas.grab().isNull())
        canvas.missing = ()
        self.assertEqual(canvas.open_lines(), [])
        canvas.clear()
        self.assertIsNone(canvas.missing)   # the next route starts without this one's answer

    def test_the_outline_is_read_from_edge_cuts_only(self):
        root = ["kicad_pcb", ["gr_line", ["start", "0", "0"], ["end", "5", "0"], ["layer", "Edge.Cuts"]],
                ["gr_line", ["start", "1", "1"], ["end", "2", "1"], ["layer", "F.SilkS"]], ["gr_line", ["layer", "Edge.Cuts"]]]
        self.assertEqual([tuple(line) for line in board_outline(root)][:1], [((0.0, 0.0), (5.0, 0.0))])


if __name__ == "__main__":
    unittest.main()
