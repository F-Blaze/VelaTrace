"""The board itself, drawn from what KiCad sent: pads, outline, unrouted connections and copper in the layer
colours of KiCad's default theme. One widget for both pages: a map of the findings on Audit, the route on Route.

Nothing here is invented: no outline is drawn when none was read, no progress when the router reports none.
Motion goes through ui_effects, so set_motion(False) snaps it. Nothing repaints while idle."""
from __future__ import annotations

import math
import re

from PySide6.QtCore import QEasingCurve, QLineF, QPointF, QRectF, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF, QTransform
from PySide6.QtWidgets import QWidget

from .ui_effects import motion_enabled
from .ui_style import _fade, _path, colors, ink

# KiCad's default editor colours, so F.Cu and B.Cu look here as they do on the board.
LAYERS = {"F.Cu": "#C83434", "B.Cu": "#4D7FC4", "In1.Cu": "#7FC87F", "In2.Cu": "#CE7D2C"}
OTHER_LAYER = "#C8A2D8"
MAX_NET_PADS = 200      # ponytail: O(n^2) spanning tree per net; bigger nets (planes) get no unrouted lines
MAX_LIT_PADS = 12       # a finding's net is lit up to this size; +3V3 and GND would light the whole board
MAX_DRAWN = 2500        # segments; bigger routes appear at once instead of growing
TONES = ("info", "saving", "warning", "error")   # least to most serious
ROUND = re.compile(r"round (\d+): (\d+) nets in conflict")


def layer_color(name):
    return QColor(LAYERS.get(name, OTHER_LAYER))


def board_outline(root):
    """Edge.Cuts drawn on a parsed board, as polylines in mm. An edge inside a footprint is not included."""
    from .vela_board import _outline
    lines = []
    for node in root:
        if isinstance(node, list) and node and str(node[0]).startswith("gr_") and ["layer", "Edge.Cuts"] in node:
            try:
                points = _outline(node, lambda x, y: (x, y))
            except (IndexError, ValueError, TypeError):
                continue
            if points:
                lines.append(tuple(points))
    return tuple(lines)


def _pads(component):
    """(net, corner points) per pad. Pad sizes come in the footprint's own frame, so its turn is recovered from
    the pads' relative and absolute positions (mirrored for a part on the back)."""
    pins = [p for p in component.pins if p.position_mm]
    turn = 0.0
    far = max((p for p in pins if p.offset_mm and component.position_mm), key=lambda p: math.hypot(*p.offset_mm), default=None)
    if far is not None and math.hypot(*far.offset_mm) > .01:
        cx, cy = component.position_mm
        def error(angle, side):
            c, s = math.cos(angle), math.sin(angle)
            return sum(math.hypot((p.position_mm[0] - cx) * c - (p.position_mm[1] - cy) * s - side * p.offset_mm[0],
                                  (p.position_mm[0] - cx) * s + (p.position_mm[1] - cy) * c - p.offset_mm[1])
                       for p in pins if p.offset_mm)
        there = math.atan2(far.position_mm[1] - cy, far.position_mm[0] - cx)
        turns = [(math.atan2(far.offset_mm[1], side * far.offset_mm[0]) - there, side) for side in (1, -1)]
        turn = min(turns, key=lambda pair: error(*pair))[0]
    c, s = math.cos(turn), math.sin(turn)
    for pin in pins:
        x, y = pin.position_mm
        w, h = (side / 2 for side in (pin.size_mm or (.6, .6)))
        yield pin.net, bool(pin.through_hole), (x, y), tuple(
            (x + dx * c + dy * s, y - dx * s + dy * c) for dx, dy in ((-w, -h), (w, -h), (w, h), (-w, h)))


def _unrouted(points):
    """Shortest tree through a net's pads (Prim), as KiCad's ratsnest draws it."""
    if not 1 < len(points) <= MAX_NET_PADS:
        return
    best = {i: (math.dist(points[0], points[i]), 0) for i in range(1, len(points))}
    while best:
        i = min(best, key=lambda key: best[key][0])
        yield points[best.pop(i)[1]], points[i]
        for j in best:
            d = math.dist(points[i], points[j])
            if d < best[j][0]:
                best[j] = (d, i)


def _growth(plan):
    """[(layer, width, a, b, start, end, net)] with start..end the share of the drawing time in which each piece grows:
    every net starts at one end and reaches its last pad at the same moment."""
    rows = []
    nets = {}
    for track in plan.tracks:
        for a, b in zip(track.points_mm, track.points_mm[1:]):
            nets.setdefault(track.net, []).append((track.layer, track.width_mm, (a[0], -a[1]), (b[0], -b[1])))
    key = lambda p: (round(p[0], 2), round(p[1], 2))  # noqa: E731
    for name, pieces in nets.items():
        ends = {}
        for i, (_, _, a, b) in enumerate(pieces):
            ends.setdefault(key(a), []).append(i)
            ends.setdefault(key(b), []).append(i)
        left, timed, longest = set(range(len(pieces))), [], 0.0
        while left:   # one pass per separate stretch of the net
            first = min(left)
            queue = [(0.0, key(pieces[first][2]))]
            while queue:
                queue.sort()
                at, node = queue.pop(0)
                for i in ends.get(node, ()):
                    if i in left:
                        left.discard(i)
                        layer, width, a, b = pieces[i]
                        if key(a) != node:
                            a, b = b, a
                        done = at + math.dist(a, b)
                        timed.append((layer, width, a, b, at, done))
                        longest = max(longest, done)
                        queue.append((done, key(b)))
        rows += [(*row[:4], row[4] / (longest or 1), row[5] / (longest or 1), name) for row in timed]
    return sorted(rows, key=lambda row: row[5])


class BoardView(QWidget):
    """Board drawing with an optional state line. Read-only; `picked` reports a click on a marked part."""
    picked = Signal(str)

    def __init__(self, parent=None, height=230, hint=""):
        super().__init__(parent)
        self.setMinimumHeight(height)
        self.hint = hint
        self.pads, self.places, self.outline, self.nets = [], {}, (), []   # places: reference -> pad corners
        self._plan, self._rows, self._vias, self.applied = None, [], [], False
        self.missing = None   # open connections as KiCad's DRC reports them, (a, b) in mm; None until it has answered
        self.found = {}
        self.marks, self.focus_refs, self.focus_nets = {}, (), ()
        self.rounds, self.state, self.lit = [], ("", ""), set()
        self._cache = self._copper = None
        self.sizes = {}
        self.grown = self.landed = 1.0
        self.draw = QVariantAnimation(self, duration=650, startValue=0.0, endValue=1.0)
        self.draw.setEasingCurve(QEasingCurve.Type.InOutQuad)
        self.draw.valueChanged.connect(self._grow)
        self.land = QVariantAnimation(self, duration=360, startValue=0.0, endValue=1.0)
        self.land.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.land.valueChanged.connect(self._land)

    # ---- what is shown --------------------------------------------------------------------
    @property
    def has_board(self):
        return bool(self.pads)

    def set_board(self, snapshot, outline=()):
        """Pads of a design read from the PCB; anything without positions (schematic, netlist) clears it."""
        self.pads, self.places, nets = [], {}, {}
        for part in snapshot.components if snapshot is not None else ():
            for net, drilled, centre, corners in _pads(part):
                self.pads.append((part.reference, net, drilled, corners))
                nets.setdefault(net, []).append(centre)
                self.places.setdefault(part.reference, []).extend(corners)
        self.nets = [(net, line) for net, points in nets.items() if net for line in _unrouted(points)]
        self.sizes = {net: len(points) for net, points in nets.items()}
        self.outline = tuple(outline or ())
        self.found, self.marks, self.focus_refs, self.focus_nets = {}, {}, (), ()   # they belong to the old board
        self._changed()

    @property
    def plan(self):
        return self._plan

    @plan.setter
    def plan(self, plan):
        if plan is self._plan and not self.applied:
            return
        self._plan, self.applied = plan, False
        self._show(plan)

    def show_applied(self, plan):
        """Copper that is on the board now: solid, and it stays on screen."""
        self._plan, self.applied = None, True
        self.draw.stop()
        self._take(plan)
        self.grown = 1.0
        self._changed()

    def _take(self, plan):
        self.missing = None
        self._rows = _growth(plan) if plan else []
        self._vias = [(v.position_mm[0], -v.position_mm[1], v.spec.diameter_mm, v.spec.drill_mm) for v in plan.vias] if plan else []

    def _show(self, plan):
        self.draw.stop()
        self._take(plan)
        self.grown = 1.0
        self._changed()
        if self._rows and len(self._rows) <= MAX_DRAWN and motion_enabled() and self.isVisible():
            self.grown = 0.0   # start() does not report its first value: without this one finished frame shows
            self.draw.start()

    def set_state(self, text, tone=""):
        """One line on the drawing that says what this copper is; tone: "", "wait", "bad" or "good"."""
        self.state = (text, tone)
        if tone in ("good", "bad"):   # a verdict is about the whole route: show all of it now
            self.draw.stop()
            self.grown = 1.0
        self.setAccessibleName(text or "Routing preview")
        self.update()

    def clear(self):
        """No route any more; the board stays."""
        self.plan, self.rounds = None, []
        self.set_state("")

    def progress(self, message):
        """Keep the router's own count of nets in conflict per round; other messages change nothing."""
        found = ROUND.search(message)
        if found:
            number, count = int(found[1]), int(found[2])
            if number == 1:
                self.rounds = []   # a further try starts counting again
            self.rounds.append((number, count))
            self.update()

    def set_marks(self, marks):
        """{reference: severity name}: rings on the parts with findings; they land once."""
        self.found = marks
        self.marks = {ref: tone for ref, tone in marks.items() if ref in self.places}
        self.land.stop()
        self.landed = 1.0
        if self.marks and motion_enabled() and self.isVisible():
            self.landed = 0.0
            self.land.start()
        self.setAccessibleDescription(f"{len(self.marks)} parts with findings")
        self.update()

    def focus(self, refs=(), nets=()):
        """Point at one finding's parts and nets; everything else steps back."""
        refs = tuple(ref for ref in refs if ref in self.places)
        if (refs, tuple(nets)) != (self.focus_refs, self.focus_nets):
            self.focus_refs, self.focus_nets = refs, tuple(nets) if refs else ()
            self.lit = {net for net in self.focus_nets if self.sizes.get(net, 0) <= MAX_LIT_PADS}
            self.update()

    def _grow(self, value):
        self.grown = float(value)
        self.update()

    def _land(self, value):
        self.landed = float(value)
        self.update()

    def _changed(self):
        self._cache = self._copper = None
        self.update()

    def set_tokens(self, _tokens):
        self._changed()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._cache = self._copper = None

    def hideEvent(self, event):
        for run in (self.draw, self.land):
            run.stop()
        self.grown = self.landed = 1.0
        super().hideEvent(event)

    # ---- drawing --------------------------------------------------------------------------
    def _transform(self):
        points = [p for _, _, _, corners in self.pads for p in corners] + [p for line in self.outline for p in line]
        points += [p for row in self._rows for p in row[2:4]]
        if not points:
            return None
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        foot = 30 if self.hint else 0   # the route drawing has a state line, the findings map does not
        area = QRectF(14, 12, max(self.width() - 28, 1), max(self.height() - 24 - foot, 1))
        scale = min(area.width() / max(max(xs) - min(xs), 1), area.height() / max(max(ys) - min(ys), 1), 40)
        move = QTransform()
        # With a state line below, the board hangs from the top: rows appearing under the drawing never move it.
        middle = area.top() + (max(ys) - min(ys)) * scale / 2 if foot else area.center().y()
        move.translate(area.center().x(), middle)
        move.scale(scale, scale)
        move.translate(-(min(xs) + max(xs)) / 2, -(min(ys) + max(ys)) / 2)
        return move

    def _render(self):
        """Pads and outline once per size, theme and board."""
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap(max(1, round(self.width() * ratio)), max(1, round(self.height() * ratio)))
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        c, move = colors(), self._transform()
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if move is not None:
            painter.setPen(QPen(_fade(c["muted"], .8), 1.2))
            for line in self.outline:
                painter.drawPolyline(QPolygonF([move.map(QPointF(*p)) for p in line]))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_fade(c["muted"], .5))
            hole = c["solid"]
            for _, _, drilled, corners in self.pads:
                shape = QPolygonF([move.map(QPointF(*p)) for p in corners])
                painter.drawPolygon(shape)
                if drilled:
                    box = shape.boundingRect()
                    painter.setBrush(hole)
                    painter.drawEllipse(box.center(), box.width() / 4, box.width() / 4)
                    painter.setBrush(_fade(c["muted"], .5))
        painter.end()
        return pixmap, move

    def paintEvent(self, event):
        if self._cache is None or self._cache[0].devicePixelRatio() != self.devicePixelRatioF():
            self._cache, self._copper = self._render(), None
        base, move = self._cache
        c = colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        focusing = bool(self.focus_refs)
        painter.fillPath(_path(self.rect(), 9), c["solid"])
        painter.setOpacity(.55 if focusing else 1)
        painter.drawPixmap(0, 0, base)
        painter.setOpacity(1)
        painter.setPen(QPen(c["edge"], 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(_path(self.rect(), 9))
        if move is None:
            painter.setPen(c["muted"])
            painter.drawText(QRectF(self.rect()).adjusted(24, 0, -24, 0),
                             int(Qt.AlignmentFlag.AlignCenter) | int(Qt.TextFlag.TextWordWrap), self.hint)
        else:
            self._draw_nets(painter, move, c)
            if self._rows:
                self._draw_copper(painter, move)
            if self.marks or focusing:
                self._draw_marks(painter, move, c)
        self._draw_foot(painter, c)

    def open_lines(self):
        """[(net, (a, b))] still without copper: KiCad's own answer, or until then the nets that got none at all."""
        if self.missing is not None:
            return [("", pair) for pair in self.missing]
        routed = {row[6] for row in self._rows}
        return [(net, line) for net, line in self.nets if net not in routed]

    def _draw_nets(self, painter, move, c):
        if self.focus_refs:
            painter.setPen(QPen(_fade(c["focus"], .8), 1.2))
            painter.drawLines([line for net, (a, b) in self.nets if net in self.lit
                               for line in (_line(move, a, b),)])
        elif not self.marks and not self.applied:
            # Each connection gives way to its copper; what is still open keeps its line.
            routed = {row[6] for row in self._rows}
            for lines, left in (([line for net, line in self.nets if net in routed], 1 - self.grown),
                                ([line for _, line in self.open_lines()], 1.0)):
                if lines and left > 0:
                    painter.setPen(QPen(_fade(c["muted"], .55 * left), .8))
                    painter.drawLines([_line(move, *line) for line in lines])

    def _draw_copper(self, painter, move):
        """Finished pieces are painted once into a pixmap per side, so a frame costs the growing pieces only."""
        scale, grown, ratio = move.m11(), self.grown, self.devicePixelRatioF()
        if self._copper is None:
            sheets = []
            for _ in range(2):   # back (and inner) copper, then the front over it, as on the board
                sheet = QPixmap(self._cache[0].size())
                sheet.setDevicePixelRatio(ratio)
                sheet.fill(Qt.GlobalColor.transparent)
                sheets.append(sheet)
            self._copper = [sheets, 0]
        sheets, done = self._copper
        groups, last = {}, done
        while last < len(self._rows) and (self._rows[last][5] <= grown or grown >= 1):
            layer, width, a, b = self._rows[last][:4]
            groups.setdefault((layer, max(1.6, width * scale)), []).append(_line(move, a, b))
            last += 1
        self._copper[1] = last
        for (layer, width), lines in groups.items():
            brush = QPainter(sheets[layer == "F.Cu"])
            brush.setRenderHint(QPainter.RenderHint.Antialiasing)
            brush.setPen(_copper_pen(layer, width))
            brush.drawLines(lines)
            brush.end()
        alpha = 1.0 if self.applied else .72   # a preview is see-through; copper on the board is not
        painter.setOpacity(alpha)
        for sheet in sheets:
            painter.drawPixmap(0, 0, sheet)
        for layer, width, a, b, start, end, _ in self._rows[last:]:
            if start < grown:
                p, q = move.map(QPointF(*a)), move.map(QPointF(*b))
                painter.setPen(_copper_pen(layer, max(1.6, width * scale)))
                painter.drawLine(p, p + (q - p) * ((grown - start) / max(end - start, 1e-9)))
        if grown >= 1:
            c = colors()
            painter.setPen(Qt.PenStyle.NoPen)
            for x, y, size, drill in self._vias:
                centre = move.map(QPointF(x, y))
                painter.setBrush(c["fg"])
                painter.drawEllipse(centre, max(2.4, size * scale / 2), max(2.4, size * scale / 2))
                painter.setBrush(c["solid"])
                painter.drawEllipse(centre, max(1, drill * scale / 2), max(1, drill * scale / 2))
        painter.setOpacity(1)

    def _box(self, move, ref):
        return QPolygonF([move.map(QPointF(*p)) for p in self.places[ref]]).boundingRect().adjusted(-4, -4, 4, 4)

    def _draw_marks(self, painter, move, c):
        t = self.landed
        focus = set(self.focus_refs)
        for ref, tone in sorted(self.marks.items(), key=lambda item: TONES.index(item[1])):
            if focus and ref not in focus:
                continue
            box, colour, grow = self._box(move, ref), ink(tone), (1 - t) * 14
            loud = tone in ("error", "warning") or bool(focus)
            painter.setPen(QPen(_fade(colour, t if loud else .75 * t), 2.2 if loud else 1.2))
            painter.setBrush(_fade(colour, .25 * t) if loud else Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(box.adjusted(-grow, -grow, grow, grow), 4, 4)
        taken = []
        font = painter.font()
        font.setBold(True)
        painter.setFont(font)
        for ref in self.focus_refs[:12]:   # name the parts the open finding is about
            box, width = self._box(move, ref), painter.fontMetrics().horizontalAdvance(ref) + 8
            tag = QRectF(min(box.right() + 3, self.width() - width - 6), box.center().y() - 8, width, 16)
            if any(tag.intersects(other) for other in taken):
                tag.moveTop(box.bottom() + 2)
            taken.append(tag)
            painter.fillPath(_path(tag, 4), _fade(c["solid"], .9))
            painter.setPen(c["fg"])
            painter.drawText(tag, Qt.AlignmentFlag.AlignCenter, ref)

    def _draw_foot(self, painter, c):
        text, tone = self.state
        y, font = self.height() - 28, painter.font()
        font.setBold(False)
        painter.setFont(font)
        metrics, right = painter.fontMetrics(), self.width() - 14.0
        for layer in sorted({row[0] for row in self._rows}, key=lambda name: (name != "B.Cu", name != "F.Cu", name)):
            width = metrics.horizontalAdvance(layer)
            painter.setPen(c["muted"])
            painter.drawText(QRectF(right - width, y, width, 18), Qt.AlignmentFlag.AlignVCenter, layer)
            painter.setPen(QPen(layer_color(layer), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(right - width - 16, y + 9.5), QPointF(right - width - 7, y + 9.5))
            right -= width + 28
        if text:
            painter.setPen(ink({"bad": "error", "wait": "warning", "good": "saving"}.get(tone, "fg")))
            painter.drawText(QRectF(14, y, max(right - 20, 60), 18), Qt.AlignmentFlag.AlignVCenter,
                             metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(max(right - 20, 60))))
        elif self.rounds:
            self._draw_rounds(painter, c, y)

    def _draw_rounds(self, painter, c, y):
        """One bar per router round, as tall as the nets that were still in conflict."""
        number, count = self.rounds[-1]
        most = max(max(n for _, n in self.rounds), 1)
        painter.setPen(c["fg"])
        text = f"Round {number}: " + (f"{count} net{'' if count == 1 else 's'} still in conflict" if count else "no conflicts left")
        painter.drawText(QRectF(14, y, self.width() - 28, 18), Qt.AlignmentFlag.AlignVCenter, text)
        shown = self.rounds[-28:]
        x, base = self.width() - 14 - 11.0 * len(shown), y + 16.0
        painter.setPen(Qt.PenStyle.NoPen)
        for i, (_, n) in enumerate(shown):
            high = max(1.5, 46 * n / most)
            painter.setBrush(c["focus"] if i == len(shown) - 1 else _fade(c["focus"], .4))
            painter.drawRect(QRectF(x + 11 * i, base - high, 8, high))

    def mousePressEvent(self, event):
        move = self._cache[1] if self._cache else None
        if move is not None:
            for ref in self.marks:
                if self._box(move, ref).adjusted(-4, -4, 4, 4).contains(event.position()):
                    return self.picked.emit(ref)
        super().mousePressEvent(event)


def _copper_pen(layer, width):
    return QPen(layer_color(layer), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)


def _line(move, a, b):
    return QLineF(move.map(QPointF(*a)), move.map(QPointF(*b)))
