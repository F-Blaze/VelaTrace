"""Small, self-written motion polish for the VelaTrace window.

One switch (set_motion) turns every animation off. Static decorations stay.
No effect runs a timer while its widget is hidden or idle."""
from __future__ import annotations

from PySide6.QtCore import (QEasingCurve, QEvent, QObject, QPointF, QPropertyAnimation, QRectF, Qt, QTimer,
                            QVariantAnimation, QPauseAnimation, QSequentialAnimationGroup)
from PySide6.QtGui import (QColor, QImage, QLinearGradient, QPainter, QPen, QPixmap, QPolygonF, QBrush,
                           QRadialGradient)
from PySide6.QtWidgets import QGraphicsOpacityEffect, QLabel, QWidget

ACCENT = "#0F766E"  # deep teal fills: white text on it stays >= 4.5:1; ui.py imports it from here
_motion = True
_grain = None


def motion_enabled():
    return _motion


def set_motion(on):
    global _motion
    _motion = bool(on)


def _mix(a, b, t):
    """Blend colour a toward b by t in 0..1, alpha included."""
    return QColor.fromRgbF(*(x + (y - x) * t for x, y in zip(a.getRgbF(), b.getRgbF())))


def paint_dot_grid(painter, rect, color, pitch=12):
    """Faint static dots, 1.2 px, one per `pitch` pixels."""
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor(color), 1.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawPoints(QPolygonF([QPointF(x, y)
                                  for x in range(rect.left() + pitch // 2, rect.right(), pitch)
                                  for y in range(rect.top() + pitch // 2, rect.bottom(), pitch)]))
    painter.restore()


class StepStrip(QWidget):
    """Route · Preview · KiCad DRC · Approve. set_step(n): n is the current step (1-4);
    earlier steps show a tick, later ones are muted outlines; 0 means nothing started."""
    NAMES = ("Route", "Preview", "KiCad DRC", "Approve")

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(34)
        self.step = 0
        self._pos = 0.0  # animated step position; equals self.step when settled
        self._tokens = {}
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(150)
        self._fade.valueChanged.connect(self._moved)
        self.setAccessibleName("Routing steps")

    def set_tokens(self, tokens):
        self._tokens = tokens
        self.update()

    def set_step(self, n):
        n = max(0, min(4, n))
        if n == self.step:
            return
        self.step = n
        self.setAccessibleDescription(f"Step {n}: {self.NAMES[n - 1]}" if n else "Not started")
        self._fade.stop()
        if motion_enabled() and self.isVisible():
            self._fade.setStartValue(self._pos)
            self._fade.setEndValue(float(n))
            self._fade.start()
        else:
            self._pos = float(n)
            self.update()

    def _moved(self, value):
        self._pos = float(value)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        muted = QColor(self._tokens.get("muted", "#9DB7CC"))
        fg = QColor(self._tokens.get("fg", "#EEF4FA"))
        accent = QColor(ACCENT)
        faint = QColor(muted)
        faint.setAlpha(90)
        seg, radius, cy = self.width() / 4, 9, self.height() / 2
        metrics = painter.fontMetrics()
        for i, name in enumerate(self.NAMES):
            n = i + 1
            cx = i * seg + radius + 1
            now = max(0.0, 1 - abs(n - self._pos))
            done = min(1.0, max(0.0, self._pos - n))
            edge = _mix(muted, accent, max(now, done))
            fill = QColor(accent)
            fill.setAlphaF(now)
            painter.setPen(QPen(edge, 1.5))
            painter.setBrush(fill)
            painter.drawEllipse(QPointF(cx, cy), radius, radius)
            if done > .5:
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawPolyline(QPolygonF([QPointF(cx - 4, cy), QPointF(cx - 1, cy + 3),
                                                QPointF(cx + 4, cy - 3)]))
            else:
                painter.setPen(QColor("white") if now > .5 else muted)
                painter.drawText(QRectF(cx - radius, cy - radius, 2 * radius, 2 * radius),
                                 Qt.AlignmentFlag.AlignCenter, str(n))
            text_x = cx + radius + 6
            text = metrics.elidedText(name, Qt.TextElideMode.ElideRight, max(0, int(seg - (text_x - i * seg) - 10)))
            painter.setPen(_mix(muted, fg, now))
            painter.drawText(QPointF(text_x, cy + metrics.ascent() / 2 - 1), text)
            start, end = text_x + metrics.horizontalAdvance(text) + 6, (i + 1) * seg - 5
            if i < 3 and end - start > 6:
                painter.setPen(QPen(_mix(faint, accent, done), 1.5))
                painter.drawLine(QPointF(start, cy), QPointF(end, cy))


def reveal(widgets):
    """Cards fade from 0.4 to 1.0 in 160 ms, 20 ms apart (max 120). Opacity only: a y-offset
    would fight the layout. Each animation is a child of its card, so clearing the card ends it."""
    if not _motion:
        return
    for i, widget in enumerate(widgets[:24]):  # cards further down are off screen
        effect = QGraphicsOpacityEffect(widget)
        effect.setOpacity(.4)
        widget.setGraphicsEffect(effect)
        fade = QPropertyAnimation(effect, b"opacity", widget)
        fade.setDuration(160)
        fade.setStartValue(.4)
        fade.setEndValue(1.0)
        fade.setEasingCurve(QEasingCurve.Type.OutCubic)
        run = QSequentialAnimationGroup(widget)
        run.addAnimation(QPauseAnimation(min(20 * i, 120)))
        run.addAnimation(fade)
        run.finished.connect(lambda w=widget: w.setGraphicsEffect(None))
        run.start(QSequentialAnimationGroup.DeletionPolicy.DeleteWhenStopped)


class _Overlay(QWidget):
    """Mouse-transparent layer that follows a scroll area's viewport."""
    def __init__(self, area):
        super().__init__(area.viewport())
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._view = area.viewport()
        self._view.installEventFilter(self)
        self.tokens = {}
        self.setGeometry(self._view.rect())
        self.raise_()

    def set_tokens(self, tokens):
        self.tokens = tokens
        self.update()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Resize:
            self.setGeometry(self._view.rect())
            self.raise_()
        return False


class EdgeFade(_Overlay):
    """24 px fade into the window colour where more content is above or below."""
    SIZE = 24

    def __init__(self, area):
        super().__init__(area)
        self._bar = area.verticalScrollBar()
        self._bar.valueChanged.connect(self._refresh)
        self._bar.rangeChanged.connect(self._refresh)

    def _refresh(self, *_):
        self.update()

    def paintEvent(self, event):
        bar = self._bar
        solid = QColor(self.tokens.get("solid", "#101826"))
        solid.setAlpha(200)
        clear = QColor(solid)
        clear.setAlpha(0)
        painter = QPainter(self)
        for top, show in ((True, bar.value() > bar.minimum()), (False, bar.value() < bar.maximum())):
            if show:
                y = 0 if top else self.height() - self.SIZE
                gradient = QLinearGradient(0, y, 0, y + self.SIZE)
                gradient.setColorAt(0, solid if top else clear)
                gradient.setColorAt(1, clear if top else solid)
                painter.fillRect(0, y, self.width(), self.SIZE, QBrush(gradient))


class EmptyState(_Overlay):
    """What to do next, or why there is nothing to show: a title and a few lines."""
    READY = ("Check a design", "Pick a source above. Findings show up here.")
    title, text, tone = *READY, ""

    def say(self, title=READY[0], text=READY[1], tone=""):
        self.title, self.text, self.tone = title, text, tone
        self.setAccessibleName(title)
        self.setAccessibleDescription(text)
        self.update()

    def paintEvent(self, event):
        from .ui_style import colors, ink  # ui_style builds on this module
        painter = QPainter(self)
        area = QRectF(self.rect()).adjusted(40, 0, -40, 0)
        top, flags = area.center().y() - 20, int(Qt.AlignmentFlag.AlignHCenter) | int(Qt.TextFlag.TextWordWrap)
        plain, bold = painter.font(), painter.font()
        bold.setPixelSize(16)
        bold.setBold(True)
        painter.setFont(bold)
        painter.setPen(ink(self.tone))
        painter.drawText(QRectF(area.left(), top - 24, area.width(), 24), flags, self.title)
        painter.setFont(plain)
        painter.setPen(colors()["muted"])
        painter.drawText(QRectF(area.left(), top + 6, area.width(), area.bottom() - top - 6), flags, self.text)


class ShimmerLabel(QLabel):
    """Status text with a soft highlight sweeping across it while start()ed. The timer runs
    only while started, visible and motion is on; a stylesheet colour (errors) or a stopped
    label paints as a plain QLabel."""
    def __init__(self, text=""):
        super().__init__(text)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self._started = False
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)

    def start(self):
        self._started = True
        self._sync()

    def stop(self):
        self._started = False
        self._sync()
        self.update()

    def _sync(self):
        run = self._started and self.isVisible() and _motion
        if run and not self._timer.isActive():
            self._timer.start()
        elif not run:
            self._timer.stop()

    def _tick(self):
        if not _motion:
            return self._sync()
        self._phase = (self._phase + 33 / 2400) % 1.0
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._timer.stop()

    def paintEvent(self, event):
        if not self._timer.isActive() or self.styleSheet():
            return super().paintEvent(event)
        base = self.palette().windowText().color()
        # A same-hue lighten/darken is invisible on near-white / near-black text, so the band leans accent.
        band = _mix(base, QColor(ACCENT), .5)
        area = self.contentsRect()
        width = max(60.0, area.width() * .3)
        left = area.left() - width + self._phase * (area.width() + width)
        gradient = QLinearGradient(left, 0, left + width, 0)
        gradient.setColorAt(0, base)
        gradient.setColorAt(.5, band)
        gradient.setColorAt(1, base)
        painter = QPainter(self)
        painter.setPen(QPen(QBrush(gradient), 1))
        painter.setFont(self.font())
        painter.drawText(area, int(self.alignment()) | Qt.TextFlag.TextWordWrap, self.text())


class Ease(QObject):
    """Moves a float property of its parent widget toward a target in 120 ms, repainting each
    step. Motion off (or a hidden widget) snaps. Runs only between a transition's start and end."""
    def __init__(self, widget, name, duration=120):
        super().__init__(widget)
        self.setObjectName(name)
        self.anim = QVariantAnimation(self)
        self.anim.setDuration(duration)
        self.anim.valueChanged.connect(self._set)

    def go(self, target):
        widget = self.parent()
        self.anim.stop()
        if _motion and widget.isVisible():
            self.anim.setStartValue(float(widget.property(self.objectName()) or 0.0))
            self.anim.setEndValue(float(target))
            self.anim.start()
        else:
            self._set(target)

    def _set(self, value):
        widget = self.parent()
        widget.setProperty(self.objectName(), float(value))
        widget.update()


def progress(widget, name="vtHover"):
    """The widget's current eased value, or None if it is not tracked."""
    value = widget.property(name) if widget is not None else None
    return float(value) if value is not None else None


class Hover(QObject):
    """Event filter easing `vtHover` to 1 on Enter and 0 on Leave. With follow=True it also
    repaints on mouse moves while hovered (mouse tracking is on only then), for cursor lights."""
    def __init__(self, widget, follow=False):
        super().__init__(widget)
        self.setObjectName("vtHoverFilter")
        self.follow = follow
        self.ease = Ease(widget, "vtHover")
        widget.setProperty("vtHover", 0.0)
        widget.installEventFilter(self)

    def _watch(self, on):
        widget = self.parent()
        for child in (widget, *widget.findChildren(QWidget)):
            child.setMouseTracking(on)
            if child is not widget:
                child.installEventFilter(self) if on else child.removeEventFilter(self)

    def eventFilter(self, obj, event):
        kind = event.type()
        if obj is self.parent() and kind in (QEvent.Type.Enter, QEvent.Type.Leave):
            on = kind == QEvent.Type.Enter
            self.ease.go(1.0 if on else 0.0)
            if self.follow and (_motion or not on):
                self._watch(on)
        elif kind == QEvent.Type.MouseMove and self.follow and _motion:
            self.parent().update()
        return False


def track_hover(widget, follow=False):
    hover = widget.findChild(Hover, "vtHoverFilter")
    if hover is None:
        hover = Hover(widget, follow)
    hover.follow = follow
    return hover


def untrack_hover(widget):
    hover = widget.findChild(Hover, "vtHoverFilter")
    if hover is not None:
        hover._watch(False)
        widget.removeEventFilter(hover)
        hover.ease.anim.stop()
        hover.setParent(None)
        hover.deleteLater()
        widget.setProperty("vtHover", None)


def track_check(widget):
    """Eases `vtCheck` with the checked state, for the self-drawing tick."""
    if widget.findChild(Ease, "vtCheck") is None:
        ease = Ease(widget, "vtCheck", 140)
        widget.setProperty("vtCheck", 1.0 if widget.isChecked() else 0.0)
        widget.toggled.connect(lambda on: ease.go(1.0 if on else 0.0))


def untrack_check(widget):
    ease = widget.findChild(Ease, "vtCheck")
    if ease is not None:
        ease.anim.stop()
        ease.setParent(None)
        ease.deleteLater()
        widget.setProperty("vtCheck", None)



class AuroraBackground(QWidget):
    """Soft aurora backdrop (the React Bits Soft Aurora / Grainient look, self-written): large
    teal and blue glows and fine grain over the theme gradient. Rendered into a pixmap once per
    size and theme, never animated, so it costs nothing while idle."""
    BASE = {True: ("#16213A", "#0A0F1A"), False: ("#F6FAFC", "#DDEBF0")}
    GLOWS = {True: ((.1, -.1, .7, (45, 212, 191, 84)), (.95, 0, .55, (59, 130, 246, 72)), (.55, 1.2, .8, (20, 184, 166, 48))),
             False: ((.1, -.1, .7, (45, 212, 191, 72)), (.95, 0, .55, (56, 189, 248, 60)), (.55, 1.2, .8, (16, 185, 129, 40)))}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.dark, self._cache = True, None

    def set_tokens(self, tokens):
        self.dark, self._cache = QColor(tokens["fg"]).lightness() > 128, None
        self.update()

    def resizeEvent(self, event):
        self._cache = None
        super().resizeEvent(event)

    def paintEvent(self, event):
        if self._cache is None:
            self._cache = self._render()
        QPainter(self).drawPixmap(0, 0, self._cache)

    def _render(self):
        global _grain
        if _grain is None:  # fixed seed: the same grain every run
            import random
            noise = QImage(random.Random(7).randbytes(128 * 128), 128, 128, 128, QImage.Format.Format_Grayscale8)
            _grain = QPixmap.fromImage(noise.copy())
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap(max(1, round(self.width() * ratio)), max(1, round(self.height() * ratio)))
        pixmap.setDevicePixelRatio(ratio)
        rect = QRectF(self.rect())
        painter = QPainter(pixmap)
        top, bottom = self.BASE[self.dark]
        base = QLinearGradient(rect.topLeft(), rect.bottomRight())
        base.setColorAt(0, QColor(top))
        base.setColorAt(1, QColor(bottom))
        painter.fillRect(rect, base)
        span = max(rect.width(), rect.height())
        for x, y, radius, rgba in self.GLOWS[self.dark]:
            glow = QRadialGradient(QPointF(rect.width() * x, rect.height() * y), span * radius)
            colour = QColor(*rgba)
            glow.setColorAt(0, colour)
            colour.setAlpha(rgba[3] // 3)
            glow.setColorAt(.55, colour)
            colour.setAlpha(0)
            glow.setColorAt(1, colour)
            painter.fillRect(rect, glow)
        painter.setOpacity(.045 if self.dark else .03)
        painter.drawTiledPixmap(rect, _grain)
        painter.end()
        return pixmap
