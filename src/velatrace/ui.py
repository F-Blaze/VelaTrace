"""Single external IPC companion window. All board writes use BoardSafety.

Qt widgets are confined to the main thread. A single serialized worker owns each
blocking service operation; it reports plain data through queued signals.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from queue import Queue

from PySide6.QtCore import (QEasingCurve, QEvent, QPointF, Qt, QThread, QVariantAnimation, Signal, Slot, QStandardPaths, QTimer,
                            QUrl)
from PySide6.QtGui import (QCursor, QColor, QDesktopServices, QPainter, QPen, QFontDatabase, QKeySequence, QPalette,
                           QShortcut)
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QMainWindow, QMessageBox, QProgressDialog, QPushButton, QScrollArea, QSpinBox, QStackedWidget, QToolTip,
    QTextBrowser, QTextEdit, QVBoxLayout, QWidget,
)

from .audit import AuditSession, AuditStage, require_connectivity
from .audit_rules import BETA_RULES, HEAVY_NOTE, experimental_note, run_heavy, run_rules, summarize
from .bom import bom_findings
from .candidate import SafeCandidateValidator, canonical, project_context, trusted_via_catalog
from .constraints import Constraint, ConstraintStore, Scope, propose_constraint
from .dsn import ExportTicket, accept_export, export_live
from .errors import ExportUnavailable, RoutingCancelled, ValidationError
from .findings import Finding, Severity
from .flags import Bucket, Function, Verdict
from .ipc import COPPER_TIMEOUT_MS, COPPER_UNREAD, KiCadReader, with_pin_data
from .jlc_catalog import best_parts_db
from .kicad_cli import KiCadCli, sweep_stale_settings
from .rules_copper import schematic_sync
from .models import Component, DesignSnapshot, Pin
from .netlist import read_xml_netlist
from .report import REPO_URL, render_report, save_report
from . import __version__
from .preflight import preflight
from .jlc_parts import design_findings
from .parts_db import cache_paths, download_catalogue
from .part_lookup import DigiKeyLogin, PartLookup, excluded_refs
from .pricing import PricingSession, estimate_price
from .privacy import ConsentStore, PROVIDER_NOTE, disclosure_text
from .provider import CallBudget, Provider, ProviderConfig, Usage
from .route_repair import repair_dangling
from .routing import Mode, RoutingSession, RoutingStage
from .vela_router import VelaRouter
from .router_choice import DEFAULT as DEFAULT_ROUTER, ROUTERS, make_router, unavailable_note
from .sexpr import parse
from .tokens import LocalChatTokenizer
from .theme import saved_kicad_theme
from .write_safety import BoardSafety, SafeBoardWriter
from .ui_board import BoardView, board_outline
from .ui_effects import (ACCENT, AuroraBackground, EdgeFade, EmptyState, StepStrip,
                         motion_enabled, progress as hover_progress, set_motion, system_motion,
                         track_hover)
from .ui_micro import TAG, GlideSelect, InlineHint, LatticeLoader, StarButton
from .ui_updates import BellButton, Toast, UpdatesMenu
from . import self_update, updates
from .ui_style import (INKS, SegmentedSwitch, GlassCard, _path as rounded, colors, ink, install, qcolor,
                       system_dark)

BUCKET_COLORS = {"critical": "#F87171", "important": "#FBBF24",
                 "nice-to-have": "#60A5FA", "redundant": "#67E8F9"}
SEVERITY_GROUPS = ((Severity.ERROR, "Errors"), (Severity.WARNING, "Warnings"),
                   (Severity.SAVING, "Savings"), (Severity.INFO, "Info"))
NO_REMOVAL = "Suggestions only. Components are never removed automatically."
AI_DEFAULT_DESCRIPTION = "Not provided; infer the purpose from the design."


def theme_tokens(dark: bool) -> dict:
    """Colours for the frosted-glass look: translucent cards over a painted gradient.

    Real Windows 11 Acrylic was measured and rejected: Windows removes it from
    stay-on-top windows (VelaTrace stays above KiCad), and dark Acrylic renders
    as near-opaque grey. Popups and dialogs stay solid for legibility."""
    if dark:
        tokens = dict(error=INKS["error"][0], fg="#EEF4FA", muted="#9DB7CC", disabled="rgba(157,183,204,170)", solid="#101826", rim="rgba(255,255,255,36)",
                      edge="rgba(255,255,255,36)", focus="#2DD4BF", accent_soft="rgba(45,212,191,56)",
                      shadow="rgba(0,0,0,110)", card="rgba(255,255,255,18)", card_hover="rgba(255,255,255,28)",
                      field="rgba(255,255,255,14)",
                      frost="qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #16213A, stop:1 #0A0F1A)")
    else:
        tokens = dict(error=INKS["error"][1], fg="#0F1B2A", muted="#46627B", disabled="rgba(70,98,123,170)", solid="#F4F8FA", rim="rgba(15,27,42,40)",
                      edge="rgba(15,27,42,48)", focus=ACCENT, accent_soft="rgba(15,118,110,46)",
                      shadow="rgba(15,27,42,60)", card="rgba(255,255,255,150)", card_hover="rgba(255,255,255,200)",
                      field="rgba(255,255,255,170)",
                      frost="qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #F6FAFC, stop:1 #DDEBF0)")
    return tokens


def glass_stylesheet(t: dict) -> str:
    """Colours, font, card glass and labels. Controls are painted by VelaStyle (ui_style.py)."""
    return f"""
        QMainWindow {{background:{t['solid']}}}
        QWidget {{font-family:'Segoe UI'; font-size:12px}}
        QDialog, QMessageBox {{background:{t['frost']}}}
        QLabel#muted {{color:{t['muted']}}}
        QLabel#title {{font-size:20px; font-weight:700; color:{t['fg']}}}
        QLabel#headline {{font-size:16px; font-weight:600; color:{t['fg']}}}
        QLabel#error {{color:{t['error']}}}
        QScrollArea {{border:0}}
        QTextEdit > QWidget {{background:transparent}}
        QLabel:disabled {{color:{t['disabled']}}}
    """


def label(text="", *, muted=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    if muted:
        widget.setObjectName("muted")
    return widget


def tip(widget, text):
    """Set a widget's default tooltip; gate() restores it once the widget is enabled."""
    widget.setProperty("tip", text)
    widget.setToolTip(text)
    return widget


def gate(button, reason=""):
    """Enable a button, or disable it and say why in its tooltip."""
    button.setEnabled(not reason)
    button.setToolTip(reason or button.property("tip") or "")


def set_primary(button, on):
    """One highlighted (primary) action per step."""
    name = "primary" if on else ""
    if button.objectName() != name:
        button.setObjectName(name)
        button.style().unpolish(button)
        button.style().polish(button)


def ask(parent, title, text):
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    box.setStandardButtons(QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)
    return box.exec() == QMessageBox.StandardButton.Ok


class Worker(QThread):
    result = Signal(object)
    error = Signal(str)
    usage = Signal(object)
    progress = Signal(str)
    idle = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.jobs = Queue()

    def run(self):
        while True:
            operation = self.jobs.get()
            if operation is None:
                return
            try:
                self.result.emit(operation(self.usage.emit))
            except Exception as exc:
                # Provider errors are sanitized by the provider boundary. Never log keys.
                self.error.emit(str(exc) or type(exc).__name__)
            finally:
                self.idle.emit()


@dataclass
class Settings:
    cli: str = "kicad-cli"
    name: str = "Gemini"
    endpoint: str = "https://generativelanguage.googleapis.com/v1beta"
    protocol: str = "gemini"
    model: str = ""
    key: str = field(default="", repr=False)
    search_model: str = ""
    search: bool = False
    tokenizer: str = ""
    verified_model: str = ""
    cap: int = 40
    output_cap: int = 4096
    digikey_id: str = ""
    digikey_secret: str = field(default="", repr=False)
    hide_experimental: bool = False
    motion: bool = True
    skipped_version: str = ""  # "Skip this version" in the updates menu; the opt-in lives in updates.py
    router: str = DEFAULT_ROUTER  # Route tab choice; see router_choice.ROUTERS
    java: str = "java"  # Java 21, for Freerouting only
    freerouting_jar: str = ""

    def digikey_login(self):
        return DigiKeyLogin(self.digikey_id, self.digikey_secret) if self.digikey_id and self.digikey_secret else None

    def provider_config(self):
        return ProviderConfig(self.name, self.endpoint, self.model, self.key,
                              self.protocol, self.search_model or None, self.search)

    def save(self, path: Path):
        """Remember paths and provider choices between launches. Never the API key or DigiKey secret."""
        values = {name: getattr(self, name) for name in self.__dataclass_fields__
                  if name not in ("key", "digikey_secret")}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values, indent=2), encoding="utf-8")

    def load(self, path: Path):
        """Apply saved values of the right type; a missing or damaged file changes nothing."""
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(saved, dict):
            return
        for name, value in saved.items():
            if name not in ("key", "digikey_secret") and name in self.__dataclass_fields__ and type(value) is type(getattr(self, name)):
                setattr(self, name, value)
        if self.router not in ROUTERS:
            self.router = DEFAULT_ROUTER


class SettingsDialog(QDialog):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.backdrop.setGeometry(self.rect())

    def __init__(self, settings, parent):
        super().__init__(parent)
        self.setWindowTitle("VelaTrace setup")
        self.setMinimumWidth(560)
        self.backdrop = AuroraBackground(self)  # same backdrop as the main window, behind every field
        self.backdrop.set_tokens(getattr(parent, "_tokens", None) or theme_tokens(True))
        self.backdrop.lower()
        layout = QVBoxLayout(self)
        self.fields = {}

        def section(title, expanded, hint=""):
            toggle = QPushButton()
            toggle.setObjectName("textButton")
            toggle.setCheckable(True)
            toggle.setToolTip(hint)
            body = QWidget()
            form = QFormLayout(body)
            form.setContentsMargins(14, 0, 0, 8)
            def flip(on):
                body.setVisible(on)
                toggle.setText(("− " if on else "+ ") + title)
                QTimer.singleShot(0, self.adjustSize)
            toggle.toggled.connect(flip)
            toggle.setChecked(expanded)
            flip(expanded)
            layout.addWidget(toggle, alignment=Qt.AlignmentFlag.AlignLeft)
            layout.addWidget(body)
            return form

        def text(form, attr, title, hint="", browse=None):
            field = QLineEdit(getattr(settings, attr))
            field.setMinimumWidth(320)
            field.setToolTip(hint)
            self.fields[attr] = field
            if browse is None:
                form.addRow(title, field)
                return field
            row = QHBoxLayout()
            row.addWidget(field, 1)
            pick = QPushButton("Browse…")
            def choose():
                chosen, _ = QFileDialog.getOpenFileName(self, title, field.text(), browse)
                if chosen:
                    field.setText(chosen)
            pick.clicked.connect(choose)
            row.addWidget(pick)
            form.addRow(title, row)
            return field

        ready = getattr(parent, "ready", False)
        tools = section("Tools", not ready,
                        f"Needed for routing only. Saved in {parent.config_dir}")
        text(tools, "cli", "kicad-cli", "Must match the running KiCad version exactly.", browse="All files (*)")
        text(tools, "java", "Java 21", "Only for the experimental Freerouting router: Eclipse Temurin 21 bin/java.",
             browse="All files (*)")
        text(tools, "freerouting_jar", "Freerouting JAR", "Only for the experimental Freerouting router: the "
             "unmodified freerouting-2.1.0.jar (hash-checked).", browse="Java archive (*.jar)")
        self.kept = settings  # Values the dialog does not edit (router choice, skipped update).

        ai = section("AI (optional)", True, "Only for Explain with AI and pricing. "
                     "No backend or telemetry: only your endpoint receives requests.")
        self.protocol = GlideSelect(["gemini", "openai"])
        self.protocol.setCurrentText(settings.protocol)
        self.protocol.setToolTip("Gemini uses exact countTokens. Groq/OpenAI-compatible models need a "
                                 "verified local tokenizer (Advanced).")
        ai.addRow("Protocol", self.protocol)
        text(ai, "name", "Provider", "Groq or Gemini offer free tiers, subject to current quotas and terms. "
             + PROVIDER_NOTE)
        text(ai, "endpoint", "API base URL", "HTTPS base URL. Only this endpoint receives requests.")
        text(ai, "model", "Model ID", "Exact, currently available model ID.")
        key = text(ai, "key", "API key", "Kept in memory for this launch only; never saved.")
        key.setEchoMode(QLineEdit.EchoMode.Password)
        self.search = QCheckBox("Built-in web search")
        self.search.setChecked(settings.search)
        def update_search(protocol):
            available = protocol != "gemini"
            self.search.setEnabled(available)
            self.search.setToolTip("Must be supported by the selected provider and model." if available else
                                   "Unavailable for Gemini until grounded-result and Search Suggestion "
                                   "display is supported. Pricing uses local estimates.")
            if not available:
                self.search.setChecked(False)
        self.protocol.currentTextChanged.connect(update_search)
        update_search(self.protocol.currentText())
        ai.addRow(self.search)

        digikey = section("DigiKey (optional)", False, "Only used by Run heavy checks, for parts that are not on LCSC.")
        note = QLabel("Optional. Your own DigiKey developer app (Product Information v4). Untested with real keys.")
        note.setWordWrap(True)
        digikey.addRow(note)
        text(digikey, "digikey_id", "Client ID")
        secret = text(digikey, "digikey_secret", "Client secret", "Kept in memory for this launch only; never saved.")
        secret.setEchoMode(QLineEdit.EchoMode.Password)

        checks = section("Checks", False)
        self.experimental = QCheckBox("Hide beta checks")
        self.experimental.setChecked(settings.hide_experimental)
        self.experimental.setToolTip("Beta checks are not yet shown to be right at least 80% of the time on fresh test boards. "
                                     "They show as Info notes marked \"beta\" unless hidden. "
                                     "Takes effect on the next check.")
        checks.addRow(self.experimental)

        advanced = section("Advanced", False)
        text(advanced, "search_model", "Search model ID", "Optional; defaults to the model ID.")
        text(advanced, "tokenizer", "Tokenizer folder", "Local tokenizer for the OpenAI protocol.")
        text(advanced, "verified_model", "Tokenizer model ID",
             "The model whose chat template you verified this tokenizer against.")
        self.cap = QSpinBox()
        self.cap.setRange(1, 1000)
        self.cap.setValue(settings.cap)
        self.cap.setToolTip("Hard limit; requests stop when it is reached.")
        advanced.addRow("API calls per audit", self.cap)
        self.output_cap = QSpinBox()
        self.output_cap.setRange(1, 65536)
        self.output_cap.setValue(settings.output_cap)
        advanced.addRow("Output tokens per analysis", self.output_cap)
        self.motion = QCheckBox("Animations")
        self.motion.setChecked(settings.motion)
        self.motion.setToolTip("Always off while Windows' own animation effects are off "
                               "(Settings > Accessibility > Visual effects).")
        advanced.addRow(self.motion)
        layout.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def value(self):
        values = {name: field.text().strip() for name, field in self.fields.items()}
        return Settings(**values, protocol=self.protocol.currentText(), search=self.search.isChecked(),
                        cap=self.cap.value(), output_cap=self.output_cap.value(),
                        hide_experimental=self.experimental.isChecked(), motion=self.motion.isChecked(),
                        router=self.kept.router, skipped_version=self.kept.skipped_version)


class ComponentCard(GlassCard):
    """Plain text throughout, including model-supplied text and source fields."""
    def __init__(self, component, function=None, verdict=None, price=None, flag=None,
                 editable=False, parent=None):
        super().__init__(parent)
        self.setObjectName("card")
        outer = QHBoxLayout(self)
        bucket = verdict.bucket.value if verdict else "function review"
        bar = QFrame()
        bar.setFixedWidth(4)
        bar.setStyleSheet(f"background:{BUCKET_COLORS.get(bucket, ACCENT)}; border-radius:2px")
        outer.addWidget(bar)
        body = QVBoxLayout()
        row = QHBoxLayout()
        part = label(f"{component.reference} · {component.value}")
        font = part.font()
        font.setBold(True)
        font.setPointSize(12)
        part.setFont(font)
        row.addWidget(part, 1)
        self.price_label = label(f"${price.amount:.2f}" + (" est." if price.estimated else "") if price else "")
        self.price_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        row.addWidget(self.price_label)
        body.addLayout(row)
        body.addWidget(label(bucket.upper(), muted=True))
        self.function_edit = QLineEdit(function.text if function else "")
        self.function_edit.setPlaceholderText("Function")
        self.role_edit = QLineEdit(function.role if function else "")
        if editable:
            body.addWidget(self.function_edit)
            self.role_edit.setPlaceholderText("Electrical role")
            body.addWidget(self.role_edit)
        elif function:
            body.addWidget(label(function.text, muted=True))
        if flag:
            body.addWidget(label(flag.reason))
        self.details = label("\n\n".join(text for text in [
            verdict.suggestion if verdict else "",
            price.note if price else "", price.source if price and price.source else "",
            f"Footprint: {component.footprint}"] if text))
        self.details.setVisible(False)
        expand = QPushButton("Suggestion +" if verdict else "Details +")
        expand.setObjectName("textButton")
        expand.setCheckable(True)
        expand.toggled.connect(self.details.setVisible)
        self.expand = expand
        self.editable = editable
        self.setCursor(Qt.CursorShape.ArrowCursor if editable else Qt.CursorShape.PointingHandCursor)
        body.addWidget(expand, alignment=Qt.AlignmentFlag.AlignLeft)
        body.addWidget(self.details)
        outer.addLayout(body, 1)

    def mouseReleaseEvent(self, event):
        if not self.editable and event.button() == Qt.MouseButton.LeftButton:
            self.expand.setChecked(not self.expand.isChecked())
        super().mouseReleaseEvent(event)


class FindingGroup(QFrame):
    """One severity: a heading, then its findings as rows of a single panel with one colour spine."""
    def __init__(self, severity, heading, parent=None):
        super().__init__(parent)
        self.tone = severity.value
        self.rows = QVBoxLayout(self)
        self.rows.setContentsMargins(4, 30, 1, 1)
        self.rows.setSpacing(0)
        self.heading = label(heading)
        self.heading.setParent(self)
        self.heading.move(16, 7)
        font = self.heading.font()
        font.setBold(True)
        self.heading.setFont(font)
        self._ink = None

    def paintEvent(self, event):
        c, colour = colors(), ink(self.tone)
        if self._ink != colour:   # the theme changed since the last paint
            self._ink = colour
            self.heading.setStyleSheet(f"color:{colour.name()}")
            self.heading.adjustSize()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = rounded(self.rect(), 9)
        painter.fillPath(path, c["card"])
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(0, 0, 4, self.height(), colour)
        painter.restore()
        painter.setPen(QPen(c["edge"], 1))
        painter.drawPath(path)


class FindingDetails(QWidget):
    """Evidence, fix and cost; plain text. text() gives all of it."""
    def __init__(self, evidence, fix, cost, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 5, 24, 6)
        layout.setSpacing(6)
        self.parts = [label(evidence, muted=True), label("Fix: " + fix) if fix else None, label(cost, muted=True)]
        self.parts = [part for part in self.parts if part is not None and part.text()]
        for part in self.parts:
            layout.addWidget(part)

    def text(self):
        return "\n\n".join(part.text() for part in self.parts)


class FindingCard(QFrame):
    """One rule finding: the title up front; evidence, fix and cost when opened by click, Enter or Space.

    `locate` is the hook for zooming KiCad to the involved parts; no button is
    shown until that exists. Design text stays plain text."""
    pointed = Signal(object)  # this finding while its row is hovered, focused or open, else None

    def __init__(self, finding: Finding, locate=None, parent=None):
        super().__init__(parent)
        self.finding = finding
        self.setObjectName("card")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName(f"{finding.severity.value.capitalize()}: {finding.title}")
        self.setAccessibleDescription("Closed. Press Enter to open.")
        self.keyboard, self.turn = False, 0.0
        track_hover(self)
        body = QVBoxLayout(self)
        body.setContentsMargins(12, 7, 10, 7)
        body.setSpacing(0)
        row = QHBoxLayout()
        self.title = label(finding.title)
        row.addWidget(self.title, 1)
        if finding.rule in BETA_RULES:
            self.beta = label("beta", muted=True)
            self.beta.setToolTip("Beta check: not yet shown to be right at least 80% of the time on fresh test boards")
            row.addWidget(self.beta)
        cost = ""
        if finding.cost_delta is not None:
            sign = "−" if finding.cost_delta < 0 else "+"
            amount = f"{sign}${abs(finding.cost_delta):.2f}"
            cost = f"Cost: {amount}/board (illustrative)"
            row.addWidget(label(amount, muted=True))
        row.addSpacing(20)  # the chevron is painted here
        body.addLayout(row)
        self.details = FindingDetails(finding.evidence, finding.fix, cost)
        self.details.setVisible(False)
        body.addWidget(self.details)
        if locate is not None and finding.refs:
            button = QPushButton("Show in KiCad")
            button.setObjectName("textButton")
            button.clicked.connect(lambda: locate(finding.refs))
            body.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.unfold = QVariantAnimation(self, duration=160)
        self.unfold.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.unfold.valueChanged.connect(self._unfold)
        self.unfold.finished.connect(self._settle)
        self.open = False

    def set_open(self, on, animate=True):
        if on == self.open:
            return
        self.open = on
        self.setAccessibleDescription("Open. " + self.details.text() if on else "Closed. Press Enter to open.")
        self.unfold.stop()   # a second click turns it round from where it is
        if animate and motion_enabled() and self.isVisible():
            self.details.setMaximumHeight(int(self.turn * self._full()))
            self.details.setVisible(True)
            self.unfold.setStartValue(self.turn)
            self.unfold.setEndValue(1.0 if on else 0.0)
            self.unfold.start()
        else:
            self.turn = 1.0 if on else 0.0
            self._settle()
        self._point()

    def _point(self):
        self.pointed.emit(self.finding if self.open or self.underMouse() or self.hasFocus() else None)

    def enterEvent(self, event):
        super().enterEvent(event)
        self.pointed.emit(self.finding)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._point()

    def _full(self):
        width = max(self.width() - 22, 50)
        return self.details.layout().heightForWidth(width) if self.details.layout().hasHeightForWidth() else self.details.sizeHint().height()

    def _unfold(self, value):
        self.turn = float(value)
        self.details.setMaximumHeight(int(self.turn * self._full()))
        self.update()

    def _settle(self):
        self.details.setMaximumHeight(16777215)
        self.details.setVisible(self.open)
        self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.set_open(not self.open)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and not event.modifiers():
            return self.set_open(not self.open, animate=False)
        if event.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            return self.focusNextPrevChild(event.key() == Qt.Key.Key_Down)
        super().keyPressEvent(event)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._point()
        self.keyboard = event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        self.update()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._point()
        self.update()

    def paintEvent(self, event):
        c, hover = colors(), hover_progress(self) or 0.0
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(c["edge"], 1))   # the hairline belongs to the row, so rows read as one list
        painter.drawLine(0, 0, self.width(), 0)
        if hover or self.open:
            fill = QColor(c["card_hover"])
            fill.setAlphaF(fill.alphaF() * max(hover, .6 if self.open else 0))
            painter.fillRect(self.rect(), fill)
        if self.hasFocus() and self.keyboard:
            painter.setPen(QPen(c["focus"], 2))
            painter.drawPath(rounded(self.rect().adjusted(1, 1, -1, -1), 6))
        painter.setPen(QPen(c["muted"], 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.translate(self.width() - 18, 7 + self.title.height() / 2)
        painter.rotate(90 * self.turn)
        painter.drawPolyline([QPointF(-2, -4), QPointF(2, 0), QPointF(-2, 4)])


class RouteCanvas(BoardView):
    """The route on the board, and a line that says what that copper is. A click shows the details."""
    def __init__(self):
        super().__init__(height=230, hint="Route board reads the open board from KiCad and shows the route here. "
                                          "Nothing is written until you approve.")
        self.setAccessibleName("Routing preview")

    def mousePressEvent(self, event):
        if self.toolTip():
            QToolTip.showText(QCursor.pos(), self.toolTip(), self)


class ConstraintsDialog(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.setWindowTitle("Routing constraints")
        self.resize(480, 380)
        layout = QVBoxLayout(self)
        self.items = QListWidget()
        layout.addWidget(self.items)
        form = QFormLayout()
        self.scope = GlideSelect([("session", "this run"), ("universal", "every board")])
        self.scope.setToolTip("Session: this run only, stacking across retries. Universal: saved for every board.")
        self.kind = GlideSelect(["clearance", "trace-width", "header-clearance"])
        self.kind.setToolTip("The router enforces all-net clearance and trace width. Header and per-net rules "
                             "stay listed but stop routing until supported; they are never ignored.")
        self.minimum = QDoubleSpinBox()
        self.minimum.setRange(.001, 100)
        self.minimum.setDecimals(3)
        self.minimum.setValue(.25)
        self.minimum.setSuffix(" mm")
        self.target = QLineEdit("all nets")
        form.addRow("Scope", self.scope)
        form.addRow("Rule", self.kind)
        form.addRow("Minimum", self.minimum)
        form.addRow("Target", self.target)
        layout.addLayout(form)
        row = QHBoxLayout()
        add = QPushButton("Add")
        add.setObjectName("primary")
        remove = QPushButton("Remove")
        add.clicked.connect(self.add)
        remove.clicked.connect(self.remove)
        row.addWidget(add)
        row.addWidget(remove)
        layout.addLayout(row)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self.refresh()

    def refresh(self):
        self.items.clear()
        for item in self.owner.constraints.items:
            self.items.addItem(item.description)
        self.owner.refresh_badge()

    def add(self):
        try:
            item = Constraint(uuid.uuid4().hex, Scope(self.scope.currentText()),
                              self.kind.currentText(), self.target.text(), self.minimum.value())
            if self.owner.routing:
                self.owner.routing.add_constraint(item)
            else:
                self.owner.constraints.add(item)
            self.owner.invalidate_visible_preview()
            self.refresh()
        except Exception as exc:
            self.owner.show_error(str(exc))

    def remove(self):
        row = self.items.currentRow()
        if row < 0:
            return
        try:
            identifier = self.owner.constraints.items[row].id
            if self.owner.routing:
                self.owner.routing.remove_constraint(identifier)
            else:
                self.owner.constraints.remove(identifier)
            self.owner.invalidate_visible_preview()
            self.refresh()
        except Exception as exc:
            self.owner.show_error(str(exc))


def drc_verdict(stage, report):
    """One line on what KiCad DRC said about a preview; only a complete route without violations sounds good."""
    def count(number, noun):
        return f"{number} {noun}" + ("" if number == 1 else "s")
    if stage == RoutingStage.PREVIEW and report.drc_violations == 0:
        return "KiCad DRC passed. Not on your board until you approve."
    if stage == RoutingStage.PREVIEW and report.drc_violations:
        return "Blocked: " + count(report.drc_violations, "DRC error")
    if report.unconnected_count:
        return "Incomplete: " + count(report.unconnected_count, "connection") + " missing"
    return "Blocked: KiCad could not confirm this route."


READY_STEP = "Pick a source, then Check design."
EXPLAIN = "Explain with AI"
CTRL = "Cmd" if sys.platform == "darwin" else "Ctrl"   # Qt itself maps "Ctrl" in a shortcut to Cmd
OLD_CHECK = "The results below are from an earlier check and may be out of date."
OLD_HEAVY = "The heavy results below are from an earlier run and may be out of date."


class MainWindow(QMainWindow):
    call_on_ui = Signal(object)  # a worker's question to the user; see on_ui_thread
    update_done = Signal(object, bool)  # (check_for_updates result, manual)
    update_step = Signal(str)  # one-click update: the step it is on
    update_finished = Signal(object)  # one-click update: the installed version, or the exception

    def __init__(self, *, demo=False, config_dir=None):
        super().__init__()
        self._system_motion = system_motion()
        install()
        self.call_on_ui.connect(self.run_on_ui)
        self.setWindowTitle("VelaTrace")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint)
        screen = QApplication.primaryScreen().availableGeometry()
        self.resize(600, min(860, screen.height() - 80))
        self._positioned = False
        self._dark = True
        self.demo = demo
        self.config_dir = Path(config_dir or QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppConfigLocation))
        self.constraints = ConstraintStore(self.config_dir / "constraints.json")
        self.settings = Settings(cli=os.environ.get("VELATRACE_KICAD_CLI", "kicad-cli"),
                                 key=os.environ.get("VELATRACE_API_KEY", ""),
                                 model=os.environ.get("VELATRACE_MODEL", ""))
        if not demo:
            self.settings.load(self.config_dir / "settings.json")
        set_motion(self.settings.motion)
        self._setup_error = ""
        self.audit = self.pricing = self.routing = self.router = None
        self.reader = self.safety = self.validator = self.writer = None
        self.ticket = self.snapshot = None
        self.board_outline, self._drawn = (), None  # board edge of the last export; the design on the drawing
        # The audit's own design read; self.snapshot belongs to routing.
        self.audit_snapshot: DesignSnapshot | None = None
        self.findings: list[Finding] = []
        self._stale = ""  # why the newest check failed: the results on screen are an earlier one's
        self.heavy_findings: list[Finding] | None = None  # None until "Run heavy checks" has run
        self.worker = None
        self.executor = Worker(self)
        self.executor.usage.connect(self.update_usage)
        self.executor.result.connect(self.work_result)
        self.executor.error.connect(self.work_error)
        self.executor.progress.connect(self.work_progress)
        self.executor.idle.connect(self.work_finished)
        self._work_started = None
        self.work_timer = QTimer(self)
        self.work_timer.setInterval(1000)
        self.work_timer.timeout.connect(self.update_work_status)
        self.executor.start()
        # Candidate DRC runs here after the preview is drawn, so routing controls stay
        # usable; a reroute or rejection makes its result stale (session generation).
        self.drc_executor = Worker(self)
        self.drc_executor.result.connect(self.drc_finished)
        self.drc_executor.start()
        self._drc_pending = 0
        self._confirmed = False  # the running job proved something good (router works, copper applied): green check
        self._cancel = None  # threading.Event of the running Route board click
        self._dsn_folder = None  # private copy of the last exported board and DSN
        self._preflight_notes = []
        self.hidden_experimental = 0  # light findings left out by check_design
        self.ready = False
        self.preview_shown = False
        self._cleanup_failed = False
        self.mode = Mode.AUDIT
        self.consent = ConsentStore(self.config_dir / "privacy-consent.json")
        self.cards = {}
        self._offered_pricing = None  # fingerprint of the pricing estimate shown beside the button
        self.router_key = DEFAULT_ROUTER  # the router actually in use (after any fallback)
        self.build_ui()
        self.refresh_router_select()
        self.apply_theme("KiCad")
        self.update_info, self.update_checking, self.update_checked_at = None, False, 0.0
        self.update_done.connect(self.update_checked)
        self.update_finished.connect(self.update_installed)
        if demo:
            self.load_demo()
        else:
            QTimer.singleShot(1500, self.offer_update_checks)
            # Verify the built-in router quietly; no dialog stands between launch
            # and the audit, which needs no setup at all.
            QTimer.singleShot(0, lambda: self.apply_settings(self.settings, save=False))

    def build_ui(self):
        central = self.backdrop = AuroraBackground()
        central.setObjectName("glassRoot")
        layout = QVBoxLayout(central)
        layout.setContentsMargins(20, 16, 20, 14)
        layout.setSpacing(10)
        header = QHBoxLayout()
        header.setSpacing(7)  # the row sets the window's minimum width; keep that under its 600 px start size
        title = label("VelaTrace")
        title.setObjectName("title")
        header.addWidget(title)
        header.addSpacing(8)
        self.mode_buttons = {}
        self.mode_switch = SegmentedSwitch()
        for mode, text, keys in ((Mode.AUDIT, "Audit", "Ctrl+1"), (Mode.ROUTING, "Route", "Ctrl+2")):
            button = tip(self.mode_switch.add(text), f"{text} mode ({keys.replace('Ctrl', CTRL)})")
            button.clicked.connect(lambda _=False, target=mode: self.switch_mode(target))
            QShortcut(QKeySequence(keys), self, activated=lambda target=button: self.mode_switch.press(target))
            self.mode_buttons[mode] = button
        header.addWidget(self.mode_switch)
        self.set_mode_buttons(Mode.AUDIT)
        header.addStretch()
        self.theme = GlideSelect([("KiCad", "match"), ("System", "OS"), "Light", "Dark"])
        self.theme.setToolTip("Theme")
        self.theme.currentTextChanged.connect(self.apply_theme)
        header.addWidget(self.theme)
        self.setup_button = tip(QPushButton("Setup"), "Router paths and AI provider")
        self.setup_button.clicked.connect(self.configure)
        header.addWidget(self.setup_button)
        self.star = StarButton()
        tip(self.star, f"{self.star.accessibleName()}\n{REPO_URL}")
        self.star.clicked.connect(self.open_repository)
        header.addWidget(self.star)
        self.bell = tip(BellButton(), "Updates and release notes")
        self.bell.clicked.connect(self.open_updates)
        header.addWidget(self.bell)
        layout.addLayout(header)
        self.banner = label(muted=True)
        self.banner.hide()
        layout.addWidget(self.banner)
        for keys in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(keys), self, activated=self.primary_action)
        self.pages = QStackedWidget()

        self.audit_page = QWidget()
        audit_layout = QVBoxLayout(self.audit_page)
        audit_layout.setContentsMargins(0, 0, 0, 0)
        source = QHBoxLayout()
        self.source = GlideSelect([("Open PCB", "live"), ("Schematic file…", ".kicad_sch"), ("Netlist file…", ".net")])
        self.source.setToolTip("Open PCB reads KiCad live. Files are read as saved; unsaved edits are not included.")
        source.addWidget(self.source, 1)
        self.load_button = tip(QPushButton("Check design"), f"Run the built-in checks on this computer ({CTRL}+Enter)")
        self.load_button.setObjectName("primary")
        self.load_button.clicked.connect(self.load_design)
        source.addWidget(self.load_button)
        self.heavy_button = tip(QPushButton("Run heavy checks"), "Slower checks: high-speed signals (and part "
                                "footprints, coming). Reads the routed copper.")
        self.heavy_button.clicked.connect(self.run_heavy_checks)
        source.addWidget(self.heavy_button)
        self.restart_button = tip(QPushButton("Reset"), "Clear findings, annotations and the AI review")
        self.restart_button.clicked.connect(self.restart_audit)
        source.addWidget(self.restart_button)
        audit_layout.addLayout(source)
        # The answer first, then what it covers.
        self.totals = tip(label(), NO_REMOVAL)
        self.totals.setObjectName("headline")
        self.totals.hide()
        audit_layout.addWidget(self.totals)
        self.audit_step = label(READY_STEP, muted=True)
        audit_layout.addWidget(self.audit_step)
        self.stale_note = InlineHint()   # after a failed check, older results never pass for this one's
        self.stale_note.tone = "error"
        self.stale_note.setObjectName("")  # full-strength text: this one must be read
        self.stale_note.hide()
        audit_layout.addWidget(self.stale_note)
        self.board_map = BoardView(height=130)
        self.board_map.setMaximumHeight(170)
        self.board_map.setAccessibleName("Board map")
        self.board_map.picked.connect(self.open_finding_of)
        self.board_map.hide()
        audit_layout.addWidget(self.board_map)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.card_container = QWidget()
        self.card_layout = QVBoxLayout(self.card_container)
        self.card_layout.setContentsMargins(0, 0, 0, 0)
        self.card_layout.setSpacing(6)
        self.card_layout.addStretch()
        self.scroll.setWidget(self.card_container)
        for area, inner in ((self.scroll, self.card_container),):
            area.viewport().setAutoFillBackground(False)  # QScrollArea paints Window; let the frost show
            inner.setAutoFillBackground(False)
        self.edge_fade = EdgeFade(self.scroll)
        self.empty = EmptyState(self.scroll)
        audit_layout.addWidget(self.scroll, 1)
        # Only the optional AI pass uses the description; it never blocks the checks.
        self.description = QTextEdit()
        self.description.setAcceptRichText(False)
        self.description.setPlaceholderText("What does the board do? (optional, for AI)")
        self.description.setMaximumHeight(52)
        self.description.viewport().setAutoFillBackground(False)  # the rounded field shows, not a square inside it
        self.description.document().setDocumentMargin(7)
        self.description.hide()
        audit_layout.addWidget(self.description)
        buttons = QHBoxLayout()
        self.next_button = tip(QPushButton(EXPLAIN), "Optional. Sends the design and findings to your AI provider.")
        self.next_button.clicked.connect(self.audit_next)
        self.price_button = tip(QPushButton("Price flagged parts"), "Optional. Uses your AI provider.")
        self.price_button.clicked.connect(self.price_parts)
        buttons.addWidget(self.next_button, 1)
        buttons.addWidget(self.price_button, 1)
        audit_layout.addLayout(buttons)
        # The one cost line: what the next AI click sends. Clicking is the consent.
        self.cost_line = label(muted=True)
        self.cost_line.hide()
        audit_layout.addWidget(self.cost_line)
        extras = QHBoxLayout()
        cached = cache_paths(self.config_dir)[0].exists()
        self.parts_button = tip(QPushButton("Update JLCPCB parts" if cached else "Get JLCPCB parts list"),
                                "Free JLCPCB Basic-parts list (~0.8 MB) for savings checks. Downloaded once, "
                                "then used offline; no board data is sent.")
        self.parts_button.setObjectName("textButton")
        self.parts_button.clicked.connect(self.download_parts)
        extras.addWidget(self.parts_button)
        # --- JLCPCB hook (jlc_ui.py): parts table, live stock, assignment, fabrication files ---
        extras.addSpacing(16)
        self.jlc_button = tip(QPushButton("JLCPCB…"), "Parts table with tier, stock and price; "
                              "assign LCSC numbers; export BOM/CPL/Gerbers. Opens offline.")
        self.jlc_button.setObjectName("textButton")
        self.jlc_button.clicked.connect(self.open_jlcpcb)
        extras.addWidget(self.jlc_button)
        # --- end JLCPCB hook ---
        extras.addSpacing(16)
        self.report_button = tip(QPushButton("Save report"), "Single offline HTML file you can share")
        self.report_button.setObjectName("textButton")
        self.report_button.clicked.connect(self.export_report)
        extras.addWidget(self.report_button)
        extras.addSpacing(16)
        self.annotations = tip(QPushButton("Annotate board"), "Show each part's AI bucket on User.9 (temporary)")
        self.annotations.setObjectName("textButton")
        self.annotations.clicked.connect(self.show_annotations)
        extras.addWidget(self.annotations)
        extras.addStretch()
        audit_layout.addLayout(extras)
        self.pages.addWidget(self.audit_page)

        self.route_page = QWidget()
        route_layout = QVBoxLayout(self.route_page)
        route_layout.setContentsMargins(0, 0, 0, 0)
        self.step_strip = StepStrip()
        # Every router goes through the same preview -> KiCad DRC -> Approve gate.
        picker = QHBoxLayout()
        self.router_select = tip(GlideSelect(), "Vela-routing is the default. Every router shows a preview and "
                                 "runs KiCad DRC; nothing touches the board until you click Approve.")
        self.router_select.setAccessibleName("Router")
        self.router_select.activated.connect(lambda index: self.select_router(self.router_select.itemData(index)))
        picker.addWidget(self.router_select, 1)
        # One click reads the open board, checks it, exports its DSN and routes it.
        self.route_button = tip(QPushButton("Route board"), "")
        self.route_button.setObjectName("primary")
        self.route_button.clicked.connect(self.route)
        picker.addWidget(self.route_button)
        route_layout.addLayout(picker)
        self.router_note = InlineHint()
        route_layout.addWidget(self.router_note)
        constraints = QHBoxLayout()
        self.constraint_line = label(muted=True)
        constraints.addWidget(self.constraint_line, 1)
        edit = tip(QPushButton("Edit…"), "Session and universal constraints")
        edit.setObjectName("textButton")
        edit.clicked.connect(self.open_constraints)
        constraints.addWidget(edit, alignment=Qt.AlignmentFlag.AlignTop)
        route_layout.addLayout(constraints)
        rule = QHBoxLayout()
        self.route_prompt = QLineEdit()
        self.route_prompt.setPlaceholderText("Optional rule, e.g. keep traces away from headers")
        self.route_prompt.returnPressed.connect(self.propose)
        rule.addWidget(self.route_prompt, 1)
        proposal = tip(QPushButton("Add rule"), "Turn the text into a numeric constraint")
        proposal.clicked.connect(self.propose)
        rule.addWidget(proposal)
        route_layout.addLayout(rule)
        route_layout.addWidget(self.step_strip)
        # Fallback only, shown when KiCad cannot export the DSN automatically.
        self.import_button = QPushButton("Load DSN exported from KiCad…")
        self.import_button.clicked.connect(self.load_dsn)
        route_layout.addWidget(self.import_button)
        self.canvas = RouteCanvas()
        route_layout.addWidget(self.canvas, 1)
        self.route_summary = label()  # errors and blocking messages only; info goes to note()
        self.route_summary.hide()
        route_layout.addWidget(self.route_summary)
        self.decision = QWidget()   # shown only while there is a preview to decide on
        decision = QVBoxLayout(self.decision)
        decision.setContentsMargins(0, 0, 0, 0)
        route_layout.addWidget(self.decision)
        self.reason = QLineEdit()
        self.reason.setPlaceholderText("Why reject? (required)")
        row, reject = QHBoxLayout(), QHBoxLayout()
        reject.addWidget(self.reason, 1)
        self.reject_button = tip(QPushButton("Reject"), "Remove the preview; a reason is required")
        self.reject_button.clicked.connect(self.reject_route)
        # Deliberately not the primary action: enabled only when DRC findings block approval.
        self.approve_anyway_button = tip(QPushButton("Approve anyway…"),
                                         "Write the copper despite DRC errors, after a confirmation")
        self.approve_anyway_button.setObjectName("danger")
        self.approve_anyway_button.clicked.connect(self.approve_anyway_route)
        self.approve_button = tip(QPushButton("Approve and apply copper"),
                                  "One backed-up KiCad commit; Undo in KiCad reverts it. Save in KiCad afterwards.")
        self.approve_button.setObjectName("primary")
        self.approve_button.clicked.connect(self.approve_route)
        reject.addWidget(self.reject_button)
        row.addWidget(self.approve_button, 1)
        row.addWidget(self.approve_anyway_button)
        decision.addLayout(row)
        decision.addLayout(reject)
        # Validation details can grow, and small displays must still expose the
        # approval controls without forcing the whole window off screen.
        self.route_scroll = QScrollArea()
        self.route_scroll.setWidgetResizable(True)
        self.route_scroll.setWidget(self.route_page)
        self.route_scroll.viewport().setAutoFillBackground(False)
        self.route_page.setAutoFillBackground(False)
        route_box = QWidget()
        route_box_layout = QVBoxLayout(route_box)
        route_box_layout.setContentsMargins(0, 0, 0, 0)
        # Outside route_page so it stays readable while routing is locked (disabled).
        self.setup_hint = label()
        self.setup_hint.setObjectName("error")
        route_box_layout.addWidget(self.setup_hint)
        route_box_layout.addWidget(self.route_scroll, 1)
        self.pages.addWidget(route_box)
        layout.addWidget(self.pages, 1)
        # Outside the route page, which is disabled while the worker runs.
        self.cancel_button = QPushButton("Cancel routing")
        self.cancel_button.clicked.connect(self.cancel_route)
        layout.addWidget(self.cancel_button)
        self.status = label("Ready.")
        self.loader = LatticeLoader()
        self.usage_label = label(muted=True)
        self.usage_label.hide()
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        status_row.addWidget(self.loader)
        status_row.addWidget(self.status, 1)
        layout.addLayout(status_row)
        layout.addWidget(self.usage_label)
        self.setCentralWidget(central)
        self.refresh_badge()
        self.render_cards()
        self.refresh_actions()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and system_motion() != self._system_motion:
            self._system_motion = system_motion()   # the Windows switch was changed meanwhile
            set_motion(self.settings.motion)

    def set_mode_buttons(self, mode):
        for target, button in self.mode_buttons.items():
            button.setChecked(target == mode)

    def switch_mode(self, target):
        if target == self.mode:
            self.set_mode_buttons(target)
            return
        self.run_command("/autoroute" if target == Mode.ROUTING else "/autoroute_exit")

    def primary_action(self):
        """Ctrl+Enter: the highlighted step on the visible page. Never copper approval."""
        buttons = (self.route_button,) if self.pages.currentIndex() else (self.next_button, self.load_button)
        for button in buttons:
            if button.objectName() == "primary" and button.isEnabled() and button.isVisible():
                button.click()
                return

    def show_cost(self, text, details=""):
        self.cost_line.setText(text)
        self.cost_line.setToolTip(details)
        self.cost_line.setVisible(bool(text))

    def apply_theme(self, choice):
        if choice == "KiCad":
            choice = (saved_kicad_theme(*self.reader.version[:2]) if self.reader else None) or "System"
        self._dark = choice == "Dark" or (choice == "System" and system_dark())
        tokens = theme_tokens(self._dark)
        palette = QApplication.palette()
        for role, value in ((QPalette.ColorRole.Window, tokens["solid"]), (QPalette.ColorRole.Base, tokens["solid"]),
                            (QPalette.ColorRole.Text, tokens["fg"]), (QPalette.ColorRole.WindowText, tokens["fg"]),
                            (QPalette.ColorRole.ButtonText, tokens["fg"]), (QPalette.ColorRole.Button, tokens["solid"]),
                            (QPalette.ColorRole.Highlight, ACCENT), (QPalette.ColorRole.HighlightedText, "#FFFFFF"),
                            (QPalette.ColorRole.ToolTipBase, tokens["solid"]), (QPalette.ColorRole.ToolTipText, tokens["fg"]),
                            (QPalette.ColorRole.PlaceholderText, tokens["muted"])):
            palette.setColor(role, QColor(value))
        for role in (QPalette.ColorRole.Text, QPalette.ColorRole.WindowText, QPalette.ColorRole.ButtonText):
            palette.setColor(QPalette.ColorGroup.Disabled, role, qcolor(tokens["disabled"]))  # see-through: takes the backdrop hue
        QApplication.setPalette(palette)
        self.setStyleSheet(glass_stylesheet(tokens))
        install().set_tokens(tokens)  # after the stylesheet: it restores widget palettes when it repolishes
        self._tokens = tokens
        for effect in (self.backdrop, self.step_strip, self.edge_fade, self.empty, self.board_map, self.canvas):
            effect.set_tokens(tokens)

    def refresh_badge(self):
        """The constraint list shown beside Generate; clicking Generate confirms it."""
        items = [item.description for item in self.constraints.items]
        self.constraint_line.setText("Constraints: " + ("; ".join(items) if items else "board rules only"))

    def note(self, text):
        """Informational result: hover/click/screen-reader text on the preview, not visible copy."""
        self.route_summary.hide()
        self.route_summary.setText("")
        self.canvas.setToolTip(text)
        self.canvas.setAccessibleDescription(text)

    def blocking(self, text, details=""):
        self.route_summary.setText(text)
        self.route_summary.setToolTip(details)
        self.route_summary.show()

    def show_error(self, message, details=""):
        self.status.setText("Stopped: " + message)
        self.status.setToolTip(details)
        self.status.setStyleSheet(f"color:{self._tokens['error']}")

    def refresh_actions(self):
        busy = self.worker is not None
        # Audit needs only the AI provider (checked when used); routing needs the verified router.
        self.audit_page.setEnabled(not busy)
        self.route_page.setEnabled(not busy and (self.ready or self.demo))
        locked = not (self.ready or self.demo)
        self.setup_hint.setVisible(locked)
        self.setup_hint.setText("Routing locked: " + (self._setup_error or "the router is not verified.") + " Click Setup.")
        for button in (*self.mode_buttons.values(), self.setup_button, self.router_select):
            gate(button, "Not available in the demo." if self.demo else "Busy." if busy else "")
        stage = self.audit.stage if self.audit else None
        ai_step = stage in {AuditStage.REVIEW_FUNCTIONS, AuditStage.CONFIRMED_FUNCTIONS,
                            AuditStage.CLASSIFICATION_ESTIMATE}
        # Explain with AI is an optional second pass over findings already shown.
        gate(self.next_button, "Not available in the demo." if self.demo else
             "Check a design first." if self.audit_snapshot is None else
             "" if stage is None or stage == AuditStage.FUNCTIONS or ai_step else "AI review done.")
        gate(self.price_button, "Not available in the demo." if self.demo else
             "Finish the AI review first." if stage != AuditStage.CLASSIFIED else
             "No flagged parts." if not self.audit.flags else "")
        gate(self.report_button, "Check a design first." if self.audit_snapshot is None else "")
        gate(self.heavy_button, "Not available in the demo." if self.demo else "Busy." if busy else
             "Check the open PCB first." if self.audit_snapshot is None or self.reader is None else "")
        gate(self.annotations, "Not available in the demo." if self.demo else
             "Finish the AI review first." if stage != AuditStage.CLASSIFIED else
             "Needs the open PCB." if self.safety is None else "")
        set_primary(self.next_button, ai_step)
        set_primary(self.load_button, not ai_step)
        self.import_button.setVisible(self.ticket is not None)
        session = self.routing
        gate(self.route_button, "" if self.ready or session is not None else "Click Setup first.")
        self.cancel_button.setVisible(
            (busy and self._cancel is not None and not self._cancel.is_set())
            or (self._drc_pending > 0 and session is not None and session.stage == RoutingStage.VALIDATING))
        report = session.report if session is not None else None
        validated = report is not None and self.preview_shown and session.stage == RoutingStage.PREVIEW
        approvable = validated and report.drc_violations == 0
        gate(self.approve_button, "" if approvable else "DRC found errors." if validated else
             "Waiting for DRC." if session is not None and session.stage == RoutingStage.VALIDATING
             else "Generate a preview first.")
        gate(self.approve_anyway_button, "" if validated and report.drc_violations else
             "Only when DRC finds errors.")
        gate(self.reject_button, "" if session is not None and session.stage in {
            RoutingStage.PREVIEW, RoutingStage.SHORTFALL, RoutingStage.NEEDS_REASON, RoutingStage.VALIDATING}
            else "No preview to reject.")
        set_primary(self.route_button, not approvable)
        self.approve_anyway_button.setVisible(bool(validated and report.drc_violations))
        self.decision.setVisible(session is not None and session.stage in {
            RoutingStage.PREVIEW, RoutingStage.SHORTFALL, RoutingStage.NEEDS_REASON, RoutingStage.VALIDATING})
        # Current step: 4 once approval is possible; 3 while DRC runs or blocks; 2 while the preview
        # is drawn; otherwise 1 (idle, exporting or routing).
        staged = session.stage if session is not None else None
        self.step_strip.set_step(5 if staged == RoutingStage.APPROVED else 4 if approvable else 3 if self.preview_shown and staged in (
            RoutingStage.VALIDATING, RoutingStage.PREVIEW) else 2 if staged == RoutingStage.VALIDATING else 1)

    def check_design(self, snapshot):
        """Built-in rules plus BOM savings; the cached parts list is used only if downloaded."""
        def bom(snap):
            return design_findings(snap, self.config_dir)  # JLCPCB hook: catalogue + cached live data
        hidden = []
        found = run_rules(snapshot, providers=[bom], include_experimental=not self.settings.hide_experimental, hidden=hidden)
        self.hidden_experimental = len(hidden)
        return found

    def export_report(self):
        name = Path(self.audit_snapshot.path or "design").stem or "design"
        path, _ = QFileDialog.getSaveFileName(self, "Save report", str(self._start_folder() / f"{name}-velatrace.html"),
                                              "HTML (*.html)")
        if not path:
            return
        try:
            shown = "" if self.stale_note.isHidden() else self.stale_note.text()
            save_report(path, render_report(self.audit_snapshot, list(self.findings), version=__version__,
                                                  heavy=self.heavy_findings,
                                                  outdated=" ".join(note for note in (OLD_CHECK, OLD_HEAVY) if note in shown),
                                                  hidden_experimental=self.hidden_experimental))
        except OSError as exc:
            self.show_error(f"Could not save report: {exc}")
            return
        self.status.setText("Report saved.")

    def open_jlcpcb(self):
        """JLCPCB hook: everything lives in jlc_ui.JlcDialog; re-check when its data changed."""
        if getattr(self, "audit_snapshot", None) is None:
            self.status.setText("Check a design first.")
            return
        from .jlc_ui import JlcDialog
        dialog = JlcDialog(self)
        dialog.exec()
        if dialog.changed:
            self.audit_snapshot = dialog.base
            self.findings = self.check_design(self.audit_snapshot)
            self.render_cards()

    def download_parts(self):
        def operation(_):
            return download_catalogue(self.config_dir)
        def success(_):
            self.parts_button.setText("Update JLCPCB parts")
            self._confirmed = True
            self.status.setText("Parts list updated.")
            if getattr(self, "audit_snapshot", None) is not None:
                self.findings = self.check_design(self.audit_snapshot)
                self.render_cards()
        self.run_work("Downloading parts list", operation, success)

    def run_work(self, title, operation, success=None, failure=None):
        if self.worker is not None:
            return
        self.status.setStyleSheet("")
        self.status.setToolTip("Keep KiCad unchanged until this finishes.")
        self.loader.start()
        self._work_title = title
        self._work_started = time.monotonic()
        self.update_work_status()
        self.work_timer.start()
        self.worker = self.executor
        self._success = success
        self._failure = failure
        self._confirmed = False
        self.refresh_actions()
        self.executor.jobs.put(operation)

    @Slot(object)
    def work_result(self, value):
        self.work_timer.stop()
        self.status.setText("Ready.")
        try:
            if self._success:
                self._success(value)
        except Exception as exc:
            self.show_error(str(exc))

    @Slot(str)
    def work_error(self, message):
        self.work_timer.stop()
        self.loader.finish(ok=False)
        self.show_error(message)
        if self._failure:
            self._failure(message)

    @Slot(str)
    def work_progress(self, message):
        # Elapsed time is per stage; "Routing · pass 2" continues the "Routing" stage.
        if message.split(" · ")[0] != self._work_title.split(" · ")[0] and self._work_started is not None:
            self._work_started = time.monotonic()
        self._work_title = message
        if self.mode == Mode.ROUTING:
            if self.snapshot is not None and self.snapshot is not self._drawn and message.startswith("Routing"):
                self.draw_board(self.snapshot, self.board_outline)
            self.canvas.progress(message)
        self.update_work_status()

    def draw_board(self, snapshot, outline=()):
        self._drawn = snapshot
        self.canvas.set_board(snapshot, outline)

    @Slot()
    def update_work_status(self):
        if self._work_started is not None:
            elapsed = time.monotonic() - self._work_started
            self.status.setText(f"{self._work_title} · {elapsed:.0f}s")

    @Slot()
    def work_finished(self):
        self.work_timer.stop()
        if not (self._drc_pending and self.routing is not None and self.routing.stage == RoutingStage.VALIDATING):
            self.loader.finish(self._confirmed or None)  # else: a preview is no result until KiCad DRC has answered
        self._work_started = None
        self.worker = None
        if not self.status.styleSheet():
            self.status.setToolTip("")
        self.refresh_actions()

    @Slot(object)
    def update_usage(self, usage: Usage):
        incoming = "pending" if usage.input_tokens is None else str(usage.input_tokens)
        outgoing = "pending" if usage.output_tokens is None else str(usage.output_tokens)
        calls = f" · calls {self.audit.provider.budget.used}/{self.audit.provider.budget.limit}" if self.audit else ""
        self.usage_label.setText(f"Tokens: {incoming} in · {outgoing} out{calls}")
        self.usage_label.setToolTip(f"Current response · {usage.text_characters} characters received · {usage.source}")
        self.usage_label.show()

    def save_settings(self):
        if not self.demo:
            self.settings.save(self.config_dir / "settings.json")

    def open_repository(self):
        if not QDesktopServices.openUrl(QUrl(REPO_URL)):
            self.status.setStyleSheet("")
            self.status.setToolTip("")
            self.status.setText(f"Could not open your browser. VelaTrace is at {REPO_URL}")

    def open_updates(self):
        menu = UpdatesMenu(self.bell, __version__, self.update_info,
                           updates.auto_check_setting(self.config_dir) is True, self.update_checking,
                           self.update_checked_at)
        menu.check.connect(lambda: self.check_updates(manual=True))
        menu.notes.connect(self.show_release_notes)
        menu.install.connect(self.start_update)
        menu.release.connect(self.open_release_page)
        menu.skip.connect(self.skip_update)
        menu.auto.connect(self.set_auto_check)
        menu.pop(self.bell)

    def offer_update_checks(self):
        """Once: ask before any automatic check, since VelaTrace is offline by default. Otherwise one
        automatic check, which updates.py skips unless the user opted in and throttles to once a day."""
        if updates.auto_check_setting(self.config_dir) is None:
            toast = Toast(self.centralWidget(), "Check for updates automatically?",
                          "Once a day VelaTrace would send one plain request to GitHub for its newest release. "
                          "No board data is sent. You can change this under the bell.",
                          [("Yes", lambda: self.set_auto_check(True)), ("No", lambda: None)])
            toast.closed.connect(lambda _: updates.auto_check_setting(self.config_dir) is None
                                 and self.set_auto_check(False))
            toast.floor = self.toast_floor
            toast.pop()
        else:
            self.check_updates(manual=False)

    def set_auto_check(self, enabled):
        updates.set_auto_check(self.config_dir, enabled)
        if enabled:
            self.check_updates(manual=False)

    def check_updates(self, manual):
        if self.update_checking:
            return
        self.update_checking = True

        def run():
            try:
                info = updates.check_for_updates(self.config_dir, manual)
            except Exception as exc:  # a failed check must never reach the user as a crash
                info = dict(current=__version__, latest=None, is_newer=False, release_url=None, download_url=None,
                            notes_markdown="", published_at=None,
                            error=f"Couldn't check for updates: {exc or type(exc).__name__}")
            self.update_done.emit(info, manual)
        threading.Thread(target=run, daemon=True, name="velatrace-update-check").start()

    @Slot(object, bool)
    def update_checked(self, info, manual):
        self.update_checking = False
        if info is None or (info.get("error") and not manual):
            return  # not opted in, or an automatic check failed: stay quiet
        self.update_info, self.update_checked_at = info, time.time()
        latest = info.get("latest") or ""
        newer = bool(info.get("is_newer")) and not info.get("error")
        self.bell.set_badge(newer and latest != self.settings.skipped_version)
        if manual:
            self.open_updates()  # the result shows where the check was asked for
        elif newer and latest != self.settings.skipped_version:
            toast = Toast(self.centralWidget(), f"VelaTrace {latest} is available",
                          f"You have {__version__}. Update installs it after you confirm; KiCad then needs a restart.",
                          [("Update", self.start_update), ("Skip this version", self.skip_update)], duration=12000)
            toast.floor = self.toast_floor
            toast.pop()

    def toast_floor(self):
        """Bottom edge of the findings list or the route drawing: a card never covers a button or the status."""
        area = self.canvas if self.pages.currentIndex() else self.scroll
        return area.mapTo(self.centralWidget(), area.rect().bottomLeft()).y() - 8

    def show_release_notes(self):
        info = self.update_info or {}
        dialog = QDialog(self)
        dialog.setWindowTitle(f"What's new in VelaTrace {info.get('latest') or ''}".strip())
        dialog.resize(520, 460)
        box = QVBoxLayout(dialog)
        notes = QTextBrowser()
        notes.setOpenExternalLinks(True)
        notes.setMarkdown(info.get("notes_markdown") or "No release notes.")
        box.addWidget(notes)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(dialog.reject)
        box.addWidget(close)
        dialog.exec()

    def start_update(self):
        """One click, then a confirmation: download, verify and install (self_update.py). When this copy
        can't be updated that way (no checksum file, git checkout, not installed by KiCad's PCM) the
        manual steps are shown instead."""
        info = self.update_info or {}
        reason = self_update.eligible(info)
        if reason:
            return self.how_to_update(reason)
        if self.worker is not None:
            return self.show_error("Wait for the current task to finish, then update.")
        latest = info.get("latest") or "the newest version"
        if QMessageBox.question(self, "Update VelaTrace", f"Update to {latest} now? KiCad needs a restart.",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel
                                ) != QMessageBox.StandardButton.Yes:
            return
        progress = QProgressDialog("Downloading…", None, 0, 0, self)  # busy bar; bounded, so no Cancel
        progress.setWindowTitle("Updating VelaTrace")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        self.update_step.connect(progress.setLabelText)
        self.update_progress = progress
        progress.show()

        def run():
            try:
                result = self_update.install(info, self.config_dir, progress=self.update_step.emit)
            except Exception as exc:  # reported in the window; the installed copy is unchanged
                result = exc
            self.update_finished.emit(result)
        threading.Thread(target=run, daemon=True, name="velatrace-update").start()

    @Slot(object)
    def update_installed(self, result):
        progress = getattr(self, "update_progress", None)
        if progress is not None:
            self.update_step.disconnect(progress.setLabelText)
            progress.close()
            self.update_progress = None
        if isinstance(result, self_update.Offline):  # the offer and the bell stay, for when we're back online
            QMessageBox.information(self, "Update VelaTrace", "You're offline. Nothing was changed. "
                                    "Click Update again when you're back online.")
        elif isinstance(result, Exception):
            self.how_to_update(f"Update failed: {result} Nothing was changed.")
        else:
            latest = (self.update_info or {}).get("latest") or result
            QMessageBox.information(self, "VelaTrace updated", f"VelaTrace {latest} is installed. Restart KiCad "
                                    "to finish. VelaTrace closes now.")
            self.close()  # the new files are in place; this process still runs the old code

    def how_to_update(self, reason=""):
        info = self.update_info or {}
        box = QMessageBox(QMessageBox.Icon.Information, "How to update VelaTrace",
                          (f"{reason}\n\n" if reason else "")
                          + f"VelaTrace {info.get('latest') or 'the newest version'} is available. Update it from "
                          "KiCad's Plugin and Content Manager (Tools > Plugin and Content Manager > Updates), "
                          "then reopen VelaTrace. Or download the zip and use Install from File.", parent=self)
        download = box.addButton("Download zip", QMessageBox.ButtonRole.ActionRole)
        download.setEnabled(bool(info.get("download_url") or info.get("release_url")))
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is download:
            self.open_release_page(info.get("download_url") or info.get("release_url"))

    def open_release_page(self, url=None):
        url = url or (self.update_info or {}).get("release_url") or ""
        if url.startswith("https://github.com/F-Blaze/VelaTrace/"):  # only ever our own release or its zip
            QDesktopServices.openUrl(QUrl(url))

    def skip_update(self):
        self.settings.skipped_version = (self.update_info or {}).get("latest") or ""
        self.save_settings()
        self.bell.set_badge(False)

    def configure(self):
        dialog = SettingsDialog(self.settings, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        changed = dialog.value().hide_experimental != self.settings.hide_experimental
        self.apply_settings(dialog.value())
        if changed and getattr(self, "audit_snapshot", None) is not None:
            self.findings = self.check_design(self.audit_snapshot)  # Takes effect now, not on the next load.
            self.render_cards()

    def apply_settings(self, settings, *, save=True):
        self.settings = settings  # Reopening Setup after a failure shows what was typed.
        set_motion(settings.motion)
        # An AI audit owns its provider and key. Retire it as soon as new settings
        # are accepted, even if independent router verification later fails.
        # Local rule findings stay: they never depended on the provider.
        # Keep the safety handle until cleanup succeeds so owned graphics remain
        # recoverable when KiCad is unavailable.
        self.reset_ai()
        if save:
            try:
                settings.save(self.config_dir / "settings.json")
            except OSError:
                pass  # Remembering settings is a convenience; verification still runs.
        def reset_audit():
            self.audit = self.pricing = None
            self.description.setReadOnly(False)
            self.render_cards()
        self.check_router(settings, reset_audit)

    def check_router(self, settings, after=None):
        """Verify the chosen router. A non-default router that cannot start falls back to
        Vela-routing with a visible note; the choice stays saved and is retried next time."""
        self._setup_error = ""
        choice = settings.router if settings.router in ROUTERS else DEFAULT_ROUTER
        def operation(_):
            if self.safety:
                self.safety.clear_preview()
            fallback = ""
            try:
                try:
                    return make_router(choice, settings, self.config_dir / "router-work"), choice, fallback
                except Exception as exc:
                    if choice == DEFAULT_ROUTER:
                        raise
                    fallback = f"{ROUTERS[choice][0]} unavailable: {str(exc) or type(exc).__name__}"
                return make_router(DEFAULT_ROUTER, settings, self.config_dir / "router-work"), DEFAULT_ROUTER, fallback
            except Exception as exc:
                self._setup_error = str(exc) or type(exc).__name__
                raise
        def success(value):
            router, key, fallback = value
            if self.router is not None:
                self.router.close()
            self.settings, self.router, self.router_key, self.ready = settings, router, key, True
            if not self.canvas.applied:
                self.canvas.clear()
            self.routing, self.preview_shown = None, False  # The session holds the old router; its preview is cleared.
            self.reader = self.safety = self.validator = self.writer = None
            self.ticket = self.snapshot = None
            if after:
                after()
            self.refresh_router_select(fallback)
            self._confirmed = not fallback
            self.status.setText(f"{fallback}. Using {ROUTERS[key][0]}." if fallback else f"{ROUTERS[key][0]} ready.")
        self.ready = False
        self.run_work("Checking router", operation, success)

    def refresh_router_select(self, fallback=""):
        """Selector rows: name · stable/experimental, or unavailable with how to enable it."""
        select, current = self.router_select, self.settings.router
        select.blockSignals(True)
        select.clear()
        for key, (name, stability) in ROUTERS.items():
            note = unavailable_note(key, self.settings)
            select.addItem(f"{name} · {stability}" + (" (default)" if key == DEFAULT_ROUTER else ""), key)
            select.setItemData(select.count() - 1, "unavailable" if note else stability, TAG)
            select.setItemData(select.count() - 1, note or "", Qt.ItemDataRole.ToolTipRole)
        select.setCurrentIndex(max(select.findData(current), 0))
        select.blockSignals(False)
        in_use = ROUTERS[getattr(self, "router_key", DEFAULT_ROUTER)][0]
        note = fallback or unavailable_note(current, self.settings)
        self.router_note.setText(note + (f" Using {in_use}." if note else ""))
        self.router_note.setVisible(bool(note))
        self.route_button.setProperty("tip", f"Reads the open board, checks it, exports the DSN and routes it with "
                                      f"{in_use} ({CTRL}+Enter). The preview is dashed on User.9; KiCad DRC follows; "
                                      "copper is written only when you click Approve.")
        self.route_button.setToolTip(self.route_button.property("tip"))

    def select_router(self, key):
        """Route tab choice: remembered, verified; never touches the board."""
        if key == self.settings.router or self.worker is not None:
            self.refresh_router_select()
            return
        if note := unavailable_note(key, self.settings):
            self.refresh_router_select()  # Snaps back; an unavailable router is never used.
            self.status.setText(f"{ROUTERS[key][0]} unavailable: {note}")
            return
        self.settings = replace(self.settings, router=key)
        self.save_settings()
        self.check_router(self.settings)

    def authorize_provider(self):
        config = self.audit.provider.config if self.audit else self.settings.provider_config()
        if not self.consent.accepted(config):
            if not ask(self, "Before first analysis", disclosure_text(config)):
                return False
            self.consent.accept(config)
        return True

    def make_audit(self):
        config = self.settings.provider_config()
        tokenizer = None
        if self.settings.tokenizer:
            tokenizer = LocalChatTokenizer(Path(self.settings.tokenizer), config.model, self.settings.verified_model)
        provider = Provider(config, CallBudget(self.settings.cap), tokenizer,
                            disclosure_gate=self.consent.accepted)
        return AuditSession(provider)

    def reset_ai(self):
        """Drop the optional AI pass (and its provider/key); keep local findings."""
        self.audit = self.pricing = None
        self._offered_pricing = None
        self.description.setReadOnly(False)
        self.next_button.setText(EXPLAIN)
        self.show_cost("")
        self.show_findings_summary()
        self.render_cards()

    def show_findings_summary(self):
        self.totals.setText("" if self.audit_snapshot is None else "This check failed" if self._stale else
                            summarize(self.findings + (self.heavy_findings or [])))
        self.totals.setVisible(self.audit_snapshot is not None)

    def check_started(self):
        self.empty.say("Checking…", "Reading the design and running the built-in checks on this computer.")

    def check_failed(self, message):
        """Say why where the results are, and mark results of an earlier check as old."""
        if self.audit_snapshot is None:
            self.empty.say("Could not check the design", message, "error")
            return
        self._stale = f"{message}\n{OLD_CHECK}"
        self.stale_note.setText(self._stale)
        self.stale_note.show()
        self.show_findings_summary()

    def heavy_failed(self, message):
        """The light results still stand; only heavy results from an earlier run are old."""
        if self.heavy_findings is not None:
            self.stale_note.setText("\n".join(filter(None, (self._stale, message, OLD_HEAVY))))
            self.stale_note.show()

    def results_current(self):
        self._stale = ""
        self.stale_note.hide()
        self.empty.say()

    def load_design(self):
        """Read connectivity and run the local checks. No provider, key or consent."""
        choice = self.source.currentIndex()
        path = None
        if choice:
            selected, _ = QFileDialog.getOpenFileName(self, "Select saved connectivity source", str(self._start_folder()),
                "KiCad schematic (*.kicad_sch)" if choice == 1 else "KiCad XML netlist (*.xml *.net)")
            if not selected:
                return
            path = Path(selected)
        def operation(_):
            if self.safety:
                self.safety.clear_preview()
            reader = safety = None
            if choice == 0:
                reader = KiCadReader.connect()
                snapshot = with_pin_data(reader.read_board())  # light: no routed copper (see run_heavy_checks)
                if snapshot.path:
                    safety = BoardSafety(reader.client.get_board(), snapshot.path, journal_dir=self.config_dir / "journals")
            elif choice == 1:
                # Picking the saved file is the confirmation; the step line says so.
                snapshot = KiCadCli(self.settings.cli, forbidden=(path.parent,)).schematic_snapshot(path, saved_confirmed=True)
            else:
                snapshot = read_xml_netlist(path)
            # Logos, fiducials and unconnected holes (often REF** or duplicate refs)
            # carry no connectivity; they must not block the checks.
            snapshot = replace(snapshot, components=tuple(c for c in snapshot.components if c.nets))
            require_connectivity(snapshot)
            return snapshot, self.check_design(snapshot), reader, safety
        def success(value):
            self.audit_snapshot, self.findings, self.reader, self.safety = value
            self.heavy_findings = None
            self.apply_theme(self.theme.currentText())
            self.pricing = self.routing = None
            self.ticket = None
            count = len(self.audit_snapshot.components)
            self.audit_step.setText(f"{count} parts checked" + (" · saved file" if choice else ""))
            self.audit_step.setToolTip("Checked on this computer; nothing was sent."
                                       + (" Unsaved edits are not included." if choice else ""))
            self.results_current()
            self.canvas.clear()
            located = self.audit_snapshot if choice == 0 else None  # files carry no positions
            self.draw_board(located)
            self.board_map.set_board(located)
            self.reset_ai()
            self.status.setText("Check finished.")
        self.check_started()
        self.run_work("Checking design", operation, success, self.check_failed)

    @Slot(object)
    def run_on_ui(self, job):
        job()

    def on_ui_thread(self, function):
        """`function` as called from the worker: it runs on the UI thread and the worker waits for the answer."""
        def call(*args):
            done, answer = threading.Event(), []
            def job():
                try:
                    answer.append(function(*args))
                finally:
                    done.set()
            self.call_on_ui.emit(job)
            done.wait()
            return answer[0] if answer else None
        return call

    def part_prompt(self, title, label, items=None):
        """Pick from `items` or type text; Skip (or closing) answers None."""
        box = QInputDialog(self)
        box.setWindowTitle(title)
        box.setLabelText(label)
        for text in box.findChildren(QLabel):
            text.setTextFormat(Qt.TextFormat.PlainText)  # part and board text is not markup
        box.setCancelButtonText("Skip")
        if items:
            box.setComboBoxItems(items)
        return box.textValue() if box.exec() else None

    def choose_part(self, reference, options):
        labels = [option.label for option in options]
        picked = self.part_prompt(f"Which part is {reference}?", "Pick the real part. Skip leaves it unchecked "
                                  "and is remembered for this board.", labels)
        return options[labels.index(picked)] if picked in labels else None

    def ask_part(self, reference, prompt):
        return self.part_prompt(f"Part for {reference}", prompt + "\nSkip is remembered for this board.")

    def ask_lookup(self, easyeda, digikey):
        """Yes / Cached only / Cancel before any part number is sent: "yes", "cached" or None."""
        def parts(count):
            return f"{count} part" + ("" if count == 1 else "s")
        question = (f"Look up {parts(easyeda)} on easyeda.com" + (f" (and DigiKey for {digikey})" if digikey else "")
                    if easyeda else f"Look up {parts(digikey)} on DigiKey") + "?"
        box = QMessageBox(self)
        box.setWindowTitle("Footprint lookup")
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(question + "\n\nOnly part numbers are sent, about one request per second; nothing about "
                    "your board. Answers saved earlier are reused. Cached only sends nothing.")
        yes = box.addButton("Yes", QMessageBox.ButtonRole.AcceptRole)
        cached = box.addButton("Cached only", QMessageBox.ButtonRole.ActionRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.exec()
        return {yes: "yes", cached: "cached"}.get(box.clickedButton())

    def prepare_part_lookup(self):
        """Identify the real part behind each non-passive footprint (local, may ask which part it is),
        then ask once before anything is sent. Returns (lookup, network); (None, False) when there is
        nothing to look up; None when the user cancels."""
        catalogue = None
        try:
            catalogue = best_parts_db(self.config_dir)
        except ValidationError:
            pass  # without a catalogue the user is asked instead
        lookup = PartLookup(self.audit_snapshot, self.config_dir, excluded=excluded_refs(self.audit_snapshot.path),
                            catalogue=catalogue, digikey=self.settings.digikey_login(),
                            choose=self.choose_part, ask=self.ask_part)
        try:
            lookup.identify()
        finally:
            if hasattr(catalogue, "close"):
                catalogue.close()
        if not lookup.candidates:
            return None, False
        easyeda, digikey = lookup.needs_network()
        if not easyeda and not digikey:
            return lookup, False
        answer = self.ask_lookup(easyeda, digikey)
        return None if answer is None else (lookup, answer == "yes")

    def run_heavy_checks(self):
        """Re-read the open board with its routed copper and run the slower checks."""
        if self.audit_snapshot is None or self.worker is not None:   # the button is gated; a shortcut is not
            return
        prepared = self.prepare_part_lookup()
        if prepared is None:
            return
        lookup, network = prepared
        def operation(_):
            snapshot = KiCadReader.connect(timeout_ms=COPPER_TIMEOUT_MS).read_board(copper=True)
            if snapshot.path != self.audit_snapshot.path:
                raise ValidationError("The open board changed. Run Check design again.")
            providers = []
            unread = next((w[len(COPPER_UNREAD):].strip() for w in snapshot.warnings if w.startswith(COPPER_UNREAD)), None)
            if unread is not None:
                def copper_unread(_):
                    return [Finding(
                        "audit.copper_unread", Severity.INFO,
                        "High-speed and copper checks did not run: KiCad did not send the board's copper",
                        evidence=f"Reading the routed board over KiCad's IPC API failed ({unread}). The hs.* and pcb.* "
                                 "checks need it; the footprint checks below still ran. Nothing on the board was changed.",
                        fix="Save the board, keep KiCad responsive (no dialog open) and run heavy checks again. "
                            "Boards over 32 MB are not supported.")]
                providers.append(copper_unread)
            schematic = snapshot.path.with_suffix(".kicad_sch") if snapshot.path else None
            if schematic is not None and schematic.is_file():
                try:   # pcb.schematic_mismatch compares the board with the saved schematic; skipped if it will not export
                    exported = KiCadCli(self.settings.cli, forbidden=(schematic.parent,)).schematic_snapshot(
                        schematic, saved_confirmed=True)
                    providers.append(schematic_sync(exported))
                except Exception:
                    pass
            if lookup is not None:
                lookup.fetch(network=network, choose=self.on_ui_thread(self.choose_part),
                             ask=self.on_ui_thread(self.ask_part))
                providers.append(lookup.provider())
            return run_heavy(replace(snapshot, components=tuple(c for c in snapshot.components if c.nets)),
                             providers=providers)
        def success(value):
            self.heavy_findings = value
            self.stale_note.setText(self._stale)
            self.stale_note.setVisible(bool(self._stale))
            self.show_findings_summary()
            self.render_cards()
            if lookup is not None:
                self.status.setText(lookup.summary)
        self.run_work("Running heavy checks", operation, success, self.heavy_failed)

    def restart_audit(self):
        def operation(_):
            if self.safety:
                self.safety.clear_preview()
        def done(_):
            self.audit_snapshot, self.findings, self.heavy_findings = None, [], None
            self.hidden_experimental = 0
            self.audit_step.setText(READY_STEP)
            self.audit_step.setToolTip("")
            self.results_current()
            self.board_map.set_board(None)
            self.reset_ai()
        self.run_work("Resetting", operation, done)

    def start_explain(self):
        """Optional second pass: the model explains the findings and each part's role."""
        if self.audit_snapshot is None:
            return
        try:
            audit = self.make_audit()
        except ValidationError as exc:
            self.show_error("AI needs a provider and model. Open Setup.", str(exc))
            return
        self.audit = audit
        if not self.authorize_provider():
            self.audit = None
            return
        audit.set_description(self.description.toPlainText().strip() or AI_DEFAULT_DESCRIPTION)
        audit.load_design(self.audit_snapshot, tuple(self.findings))
        self.description.setReadOnly(True)
        self.audit_next()

    def audit_next(self):
        try:
            if not self.audit:
                self.start_explain()
                return
            stage = self.audit.stage
            if stage == AuditStage.FUNCTIONS:
                if not self.authorize_provider():
                    return
                def done(_):
                    self.audit_step.setText("Review each function and role, then confirm.")
                    self.next_button.setText("Confirm functions")
                    self.render_cards()
                self.run_work("Inferring functions", lambda usage: self.audit.infer_functions(usage, self.settings.output_cap), done)
            elif stage == AuditStage.REVIEW_FUNCTIONS:
                for reference, card in self.cards.items():
                    old = self.audit.functions[reference]
                    if (card.function_edit.text(), card.role_edit.text()) != (old.text, old.role):
                        self.audit.correct_function(reference, card.function_edit.text(), card.role_edit.text())
                self.audit.confirm_functions()  # Clicking "Confirm functions" is the confirmation.
                self.prepare_classification()
            elif stage == AuditStage.CLASSIFICATION_ESTIMATE and self.audit.estimate is not None:
                # The estimate is on screen beside this button; the click is the consent.
                self.start_classification(self.audit.estimate.confirmation_fingerprint)
            else:
                self.prepare_classification()
        except Exception as exc:
            self.show_error(str(exc))

    def prepare_classification(self):
        if not self.authorize_provider():
            return
        def done(estimate):
            self.render_cards()
            self.next_button.setText("Classify parts")
            self.audit_step.setText("Functions confirmed.")
            remaining = self.audit.provider.budget.remaining
            self.show_cost(f"Sends ≈{estimate.input_tokens:,} tokens · ≤{estimate.output_cap:,} out · "
                           f"≤{estimate.calls_max} calls ({remaining} left)",
                           f"Method: {estimate.method}. Up to two retries. The hard call cap applies.")
        self.run_work("Estimating tokens", lambda _: self.audit.estimate_classification(self.settings.output_cap), done)

    def start_classification(self, fingerprint):
        if self.worker is not None:
            QTimer.singleShot(30, lambda: self.start_classification(fingerprint))
            return
        try:
            if not self.authorize_provider():
                return
        except Exception as exc:
            self.show_error(str(exc))
            return
        def done(_):
            self.audit_step.setText(f"AI review done · {len(self.audit.flags)} flagged.")
            self.render_cards()
            self.offer_pricing()
            if self.safety:
                QTimer.singleShot(0, self.show_annotations)
        self.run_work("Classifying parts", lambda usage: self.audit.classify(fingerprint, usage), done)

    def offer_pricing(self):
        """Show the pricing estimate beside its button; clicking the button is the consent."""
        self._offered_pricing = None
        self.show_cost("")
        if not self.audit or self.audit.stage != AuditStage.CLASSIFIED or not self.audit.flags:
            return
        try:
            estimate = PricingSession(self.audit).prepare()
        except Exception as exc:
            self.show_error(str(exc))
            return
        self._offered_pricing = estimate.fingerprint
        remaining = self.audit.provider.budget.remaining
        self.show_cost(f"Pricing {estimate.flagged_count} flagged: ≤{estimate.max_http_calls} calls · "
                       f"~{estimate.visible_prompt_token_upper_estimate:,} tokens ({remaining} left)"
                       if estimate.max_http_calls else
                       f"Pricing {estimate.flagged_count} flagged: local estimates, no calls",
                       f"~{estimate.searches_low}–{estimate.searches_high} searches. Output cap "
                       f"{estimate.output_cap_each} each. {estimate.note}")

    def can_zoom(self):
        """True once zoom-to-part exists; until then finding cards show no button."""
        return False

    def zoom_to_part(self, refs):
        """Hook: select and zoom KiCad's PCB editor to these references (next feature)."""
        self.status.setText("Zoom to part is not available yet: " + ", ".join(refs))

    def clear_cards(self):
        while self.card_layout.count():
            item = self.card_layout.takeAt(0)
            if item.widget():
                item.widget().hide()  # deleteLater alone can leave one stale paint
                item.widget().deleteLater()
        self.cards = {}
        self.finding_cards = []

    def render_findings(self):
        locate = self.zoom_to_part if self.can_zoom() else None
        for title, findings in (("Light checks", self.findings), ("Heavy checks", self.heavy_findings)):
            if findings is None:
                continue
            if self.heavy_findings is not None:   # one list needs no title of its own
                self.card_layout.addWidget(label(title, muted=True))
            if title == "Light checks" and self.hidden_experimental:
                self.card_layout.addWidget(label(experimental_note(self.hidden_experimental), muted=True))
            if title == "Heavy checks" and findings:
                self.card_layout.addWidget(label(HEAVY_NOTE, muted=True))
            if not findings:
                self.card_layout.addWidget(label("No issues found." if self.heavy_findings is not None else
                    "The built-in checks found nothing to report. They do not replace KiCad's ERC and DRC or your own review.",
                    muted=True))
            for severity, heading in SEVERITY_GROUPS:
                rows = [item for item in findings if item.severity == severity]
                if not rows:
                    continue
                group = FindingGroup(severity, f"{heading} · {len(rows)}")
                for finding in rows:
                    card = FindingCard(finding, locate)
                    card.pointed.connect(self.point_at)
                    self.finding_cards.append(card)
                    group.rows.addWidget(card)
                self.card_layout.addWidget(group)

    def finding_marks(self):
        """{reference: severity} for the map; the most serious finding of a part wins."""
        order = [severity for severity, _ in SEVERITY_GROUPS]
        found = [*self.findings, *(self.heavy_findings or [])] if self.audit_snapshot is not None else []
        return {ref: finding.severity.value for finding in sorted(found, key=lambda f: -order.index(f.severity))
                for ref in finding.refs}

    def point_at(self, finding):
        """The finding under the pointer, focused or open shows its parts and nets on the map."""
        finding = finding or next((card.finding for card in self.finding_cards if card.open), None)
        self.board_map.focus(*(finding.refs, finding.nets) if finding else ())

    def open_finding_of(self, ref):
        """A click on a marked part opens its most serious finding."""
        card = next((card for card in self.finding_cards if ref in card.finding.refs), None)
        if card is not None:
            card.set_open(True)
            self.scroll.ensureWidgetVisible(card)

    def place_map(self):
        """The map gives way to the list when the window is short."""
        self.board_map.setVisible(self.audit_snapshot is not None and self.board_map.has_board and self.height() >= 700)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "board_map"):
            self.place_map()

    def render_cards(self):
        classified = bool(self.audit and self.audit.stage == AuditStage.CLASSIFIED)
        self.next_button.setVisible(not classified)
        self.price_button.setVisible(classified)
        self.annotations.setVisible(classified)
        # The description feeds only the AI pass; show it until that pass starts.
        self.description.setVisible(self.audit_snapshot is not None and self.audit is None)
        self.clear_cards()
        if self.audit_snapshot is not None:
            self.render_findings()
        if self.audit and self.audit.snapshot and self.audit.stage != AuditStage.FUNCTIONS:
            self.card_layout.addWidget(label("AI review", muted=True))
            flags = {item.reference: item for item in self.audit.flags}
            for component in self.audit.snapshot.components:
                reference = component.reference
                card = ComponentCard(component, self.audit.functions.get(reference),
                    self.audit.verdicts.get(reference), self.pricing.prices.get(reference) if self.pricing else None,
                    flags.get(reference), self.audit.stage == AuditStage.REVIEW_FUNCTIONS)
                self.cards[reference] = card
                self.card_layout.addWidget(card)
        self.card_layout.addStretch()
        self.empty.setVisible(self.audit_snapshot is None and not self.cards)
        self.board_map.focus()
        self.place_map()
        if self.finding_marks() != self.board_map.found:  # only a new result lands on the map
            self.board_map.set_marks(self.finding_marks())

    def price_parts(self):
        try:
            if not self.authorize_provider():
                return
            pricing = PricingSession(self.audit)
            estimate = pricing.prepare()
            if estimate.fingerprint != self._offered_pricing:
                # What would run differs from the line on screen: show the new one, wait for a click.
                self.offer_pricing()
                self.status.setText("Pricing estimate updated; click again to start.")
                return
            def done(_):
                self.pricing = pricing
                self.render_cards()
                self.totals.setText((summarize(self.findings) + "\n" if self.audit_snapshot else "")
                                    + f"Flagged ${pricing.flagged_cost:.2f} · possible savings "
                                    f"${pricing.hypothetical_savings:.2f} (estimates)")
                self.totals.show()
                if pricing.failures:
                    self.show_error(pricing.failure_summary)
                    self.totals.setText(self.totals.text() + "\n" + pricing.failure_summary)
            self.run_work("Pricing flagged parts", lambda usage: pricing.run(estimate.fingerprint, usage), done)
        except Exception as exc:
            self.show_error(str(exc))

    def show_annotations(self):
        if self.worker is not None:
            QTimer.singleShot(30, self.show_annotations)
            return
        if not self.safety or not self.audit or not self.audit.verdicts:
            return
        rows = [(f"{comp.reference}: {self.audit.verdicts[comp.reference].bucket.value}",
                 comp.position_mm[0] + 2, comp.position_mm[1] + 2)
                for comp in self.audit.snapshot.components if comp.position_mm]
        self.run_work("Annotating board", lambda _: self.safety.show_annotations(rows),
                      lambda _: self.status.setText("Ready."))

    def open_constraints(self):
        ConstraintsDialog(self).exec()
        self.refresh_actions()

    def invalidate_visible_preview(self):
        self.preview_shown = False
        self.canvas.clear()
        self.note("Constraints changed; reroute.")
        self.refresh_badge()
        self.refresh_actions()

    def run_command(self, command):
        try:
            if command not in {"/autoroute", "/autoroute_exit"}:
                raise ValidationError("Use /autoroute or /autoroute_exit.")
            target = Mode.ROUTING if command == "/autoroute" else Mode.AUDIT
            self.mode = target
            self.set_mode_buttons(target)
            self.pages.setCurrentIndex(1 if target == Mode.ROUTING else 0)
            self.preview_shown = False
            if not self.canvas.applied:
                self.canvas.clear()  # the preview goes with the mode; copper that was applied stays
            def operation(_):
                if self.safety:
                    self.safety.clear_preview()
                if self.routing:
                    self.routing.command(command)
            self.run_work("Switching mode", operation)
        except Exception as exc:
            self.set_mode_buttons(self.mode)
            self.show_error(str(exc))

    def propose(self):
        if not self.route_prompt.text().strip():
            return
        try:
            # The interpreted rule appears in the constraint line beside Generate.
            item = propose_constraint(self.route_prompt.text())
            if self.routing:
                self.routing.add_constraint(item)
            else:
                self.constraints.add(item)
            self.invalidate_visible_preview()
            self.route_prompt.clear()
            self.status.setStyleSheet("")
            self.status.setText("Rule added: " + item.description)
        except Exception as exc:
            self.show_error(str(exc))

    def _start_folder(self) -> Path:
        """Where file dialogs open: the design's folder, else the home folder. Never the
        working directory, which is VelaTrace's own program folder (see __main__)."""
        for snapshot in (self.snapshot, getattr(self, "audit_snapshot", None)):
            if snapshot is not None and snapshot.path:
                return Path(snapshot.path).parent
        return Path.home()

    def _remember_tool(self, name, path):
        """Keep the verified absolute path, so later launches never search PATH again."""
        if self.demo or path is None or getattr(self.settings, name) == str(path):
            return
        setattr(self.settings, name, str(path))
        try:
            self.settings.save(self.config_dir / "settings.json")
        except OSError:
            pass  # A convenience; the next launch resolves and verifies the tool again.

    def prepare_board(self, cancel):
        """Worker thread: read the open board, pre-flight it and export its DSN with
        KiCad's own exporter. Nothing is saved. Returns (canonical snapshot of the
        exported board text, pre-flight notes); the preview must match that snapshot."""
        reader = KiCadReader.connect()
        snapshot = reader.read_board()
        if not snapshot.path:
            raise ValidationError("Save the board once in KiCad so VelaTrace knows its project folder.")
        board = reader.client.get_board()
        if self.routing is None or self.snapshot is None or self.snapshot.path != snapshot.path:
            cli = KiCadCli(self.settings.cli, forbidden=(snapshot.path.parent,))
            cli.require_editor_version(reader.version)
            self._remember_tool("cli", cli.executable)
            if self.safety is None or self.safety.path != snapshot.path.resolve():
                self.safety = BoardSafety(board, snapshot.path, journal_dir=self.config_dir / "journals")
            self.validator = SafeCandidateValidator(self.safety, cli)
            self.router.cli = cli  # Copper text is modelled through KiCad's own rendering.
            self.routing = RoutingSession(self.constraints, self.router, self.validator, repair_dangling)
            self.routing.command("/autoroute")
            self.writer = SafeBoardWriter(self.safety, self.validator)
        self.safety.board = board  # A fresh IPC handle; owned preview items carry over.
        self.reader, self.snapshot = reader, snapshot
        # Remove old previews first: the exported text must not contain them.
        self.safety.prepare_preview()
        text = board.get_as_string()
        root = parse(text, kicad=True)
        project, _ = project_context(snapshot.path)
        problems, self._preflight_notes = preflight(root, snapshot, project)
        self.board_outline = board_outline(root)
        if problems:
            raise ValidationError("\n".join(problems))
        if cancel.is_set():
            raise RoutingCancelled("Cancelled; nothing was written to the board.")
        if self._dsn_folder:
            shutil.rmtree(self._dsn_folder, ignore_errors=True)
        (self.config_dir / "dsn-export").mkdir(parents=True, exist_ok=True)
        self._dsn_folder = tempfile.mkdtemp(prefix="board-", dir=self.config_dir / "dsn-export")
        try:
            dsn = export_live(self.validator.cli, text, snapshot, Path(self._dsn_folder), cancel)
        except ExportUnavailable as exc:
            self.ticket = ExportTicket.begin(snapshot.path)  # Starts the manual fallback.
            raise ExportUnavailable(f"Automatic DSN export is unavailable: {exc} Export it from KiCad "
                                    "(File > Export > Specctra DSN), then click ‘Load DSN exported from KiCad…’.") from None
        self.routing.set_input(dsn, all_footprints_placed=True)  # Pre-flight replaced the checkbox.
        return canonical(root), self._preflight_notes

    def route(self):
        self.ticket = None
        self.start_routing(self.prepare_board)

    def load_dsn(self):
        """Manual fallback: a DSN the user exported from KiCad after the failed attempt."""
        selected, _ = QFileDialog.getOpenFileName(self, "Specctra DSN exported from KiCad", str(self._start_folder()),
                                                  "Specctra DSN (*.dsn)")
        if not selected:
            return
        if not ask(self, "Confirm fresh export", "This DSN was exported from KiCad after VelaTrace asked for it, "
                   "and the board was not edited since. Confirm?"):
            return
        ticket, snapshot = self.ticket, self.snapshot
        def prepare(_):
            self.safety.prepare_preview()
            dsn = accept_export(ticket, Path(selected), snapshot, user_confirms_saved_and_exported=True)
            self.routing.set_input(dsn, all_footprints_placed=True)
            return None, self._preflight_notes
        self.start_routing(prepare)

    def start_routing(self, prepare):
        """Route board: prepare (export), Vela-routing, then the User.9 preview; DRC follows."""
        try:
            if self.route_prompt.text().strip():
                raise ValidationError("Add or clear the pending rule first.")
            if self.routing is not None and self.routing.stage == RoutingStage.NEEDS_REASON:
                raise ValidationError("Enter a reject reason and click Reject first.")
            # The full constraint list is shown beside this button; the click confirms it.
            fingerprint = self.constraints.fingerprint
            cancel = self._cancel = threading.Event()
            self.preview_shown = False
            self.canvas.clear()
            def operation(_):
                emit = self.executor.progress.emit
                started = time.monotonic()
                expected, notes = prepare(cancel)
                exported = time.monotonic() - started
                session = self.routing
                session.confirm_constraints(fingerprint)
                session.progress = session.router.progress = emit
                session.router.cancel = cancel
                plan = session.route(trusted_via_catalog(session.input))
                generation = session.generation
                emit("Importing the route and drawing the preview")
                started = time.monotonic()
                # Bound to the exported board: an edit since the click refuses the preview.
                snapshot = self.safety.show_preview(session.input, plan, expected)
                if cancel.is_set():
                    session.cancel()
                    self.safety.clear_preview()
                    raise RoutingCancelled("Cancelled; nothing was written to the board.")
                return plan, generation, snapshot, exported, time.monotonic() - started, notes
            def done(value):
                self._cancel = None
                plan, generation, snapshot, exported, preview_seconds, notes = value
                self.preview_shown = True
                self._route_timing = (f"Export {exported:.1f}s; Routing {self.routing.timings['router']:.1f}s; "
                                      f"preview {preview_seconds:.1f}s")
                self.note(
                    f"{plan.trace_count} traces · {len(plan.vias)} vias · {', '.join(plan.layers_used)}. "
                    f"{self._route_timing}. Preview only ({self.safety.preview_layer_name}). Checking DRC…" + "".join(" " + note for note in notes))
                self.canvas.plan = plan
                self.check_drc(self.routing, self.validator, plan, generation, snapshot)
                if cancel.is_set():  # Clicked after the last in-worker check.
                    QTimer.singleShot(0, self.cancel_route)
            def failed(message):
                self._cancel = None
                self.blocking(message)
            self.run_work("Exporting the board", operation, done, failed)
        except Exception as exc:
            self.show_error(str(exc))

    def cancel_route(self):
        """Stop the router (its process is killed) or discard a preview still in DRC."""
        if self.worker is not None and self._cancel is not None:
            self._cancel.set()
            self.status.setText("Cancelling…")
        elif self.routing is not None and self.routing.stage == RoutingStage.VALIDATING:
            self.routing.cancel()
            self.preview_shown = False
            self.canvas.clear()
            self.run_work("Removing the cancelled preview", lambda _: self.safety.clear_preview(),
                          lambda _: self.note("Cancelled; the board is unchanged."))
        self.refresh_actions()

    def check_drc(self, session, validator, plan, generation, snapshot):
        """Candidate DRC off the Qt thread; drc_finished discards a stale result."""
        def operation(_):
            try:
                report = session.check(plan)
                if validator.evidence is None or validator.evidence[5] != snapshot:
                    raise ValidationError("The board changed after the preview was drawn. Generate a new routing preview.")
                return session, plan, generation, report, ""
            except Exception as exc:
                return session, plan, generation, None, str(exc) or type(exc).__name__
        self._drc_pending += 1
        self.status.setStyleSheet("")
        self.status.setText("Checking DRC…")
        self.canvas.set_state("Preview only. KiCad DRC is still checking it.", "wait")
        self.status.setToolTip("Approve unlocks when it finishes. Keep KiCad unchanged.")
        self.drc_executor.jobs.put(operation)

    @Slot(object)
    def drc_finished(self, value):
        self._drc_pending -= 1
        session, plan, generation, report, error = value
        # A reroute, rejection, mode or input change bumps the generation: discard.
        if session is not self.routing or not session.accept(plan, report, generation):
            if self.worker is None and not self._drc_pending:
                self.loader.finish(None)
            return
        if report is None:
            self.preview_shown = False
            self.canvas.clear()
            message = "DRC could not validate this route: " + error
            self.loader.finish(False)
            self.show_error(message)
            self.blocking(message, "This route cannot be approved. Generate a new routing preview.")
            self.run_work("Clearing preview", lambda _: self.safety.clear_preview(),
                          lambda _: self.show_error(message))
        else:
            timing = f"{self._route_timing}; DRC {session.timings['validation']:.1f}s."
            if session.stage == RoutingStage.PREVIEW and report.drc_violations == 0:
                self.note(f"{session.summary} {timing} Preview only ({self.safety.preview_layer_name}). "
                          "Approve and apply copper, or reject.")
            else:  # approval blocked: the reason stays visible
                self.blocking(session.summary + (" Reject and reroute, or Approve anyway."
                                                 if session.stage == RoutingStage.PREVIEW else " Reject and reroute."),
                              timing + f" Preview only: {self.safety.preview_layer_name} graphics do not change copper.")
            good = session.stage == RoutingStage.PREVIEW and report.drc_violations == 0
            self.loader.finish(good)
            open_pairs = tuple((a[1:], b[1:]) for a, b in (pair for pair in report.missing if len(pair) == 2))
            if len(open_pairs) == report.unconnected_count:   # else KiCad gave no position for one: do not guess
                self.canvas.missing = open_pairs
            self.canvas.set_state(drc_verdict(session.stage, report), "good" if good else "bad")
            if self.worker is None or self.status.text() == "Checking DRC…":   # another job writes its own line
                self.status.setText("Ready for your decision." if good else "Approval is blocked.")
                self.status.setToolTip("")
        self.refresh_actions()

    def reject_route(self):
        try:
            self.routing.reject(self.reason.text())
            self.preview_shown = False
            def done(_):
                self.canvas.clear()
                self.note("Rejected: " + self.routing.rejection_reason + ".")
            self.run_work("Clearing preview", lambda _: self.safety.clear_preview(), done)
        except Exception as exc:
            self.show_error(str(exc))

    def approve_route(self):
        if not self.preview_shown:
            self.show_error("Generate a preview first.")
            return
        # The click is the confirmation: one backed-up commit that a single KiCad Undo reverts.
        self.apply_route(drc_override=False)

    def approve_anyway_route(self):
        """Explicit override of the DRC gate only; every other approval check still applies."""
        report = self.routing.report if self.routing else None
        if not self.preview_shown or report is None or not report.drc_violations:
            self.show_error("Approve anyway applies only to a preview blocked by DRC errors.")
            return
        reasons = report.blocking_reasons or ("DRC issue details unavailable; review the full KiCad DRC report",)
        listed = "\n".join(f"• {reason}" for reason in reasons[:5])
        if len(reasons) > 5:
            listed += f"\n• … and {len(reasons) - 5} more"
        text = (f"KiCad DRC found {report.drc_violations} blocking issue(s):\n{listed}\n\n"
                "Write the copper DESPITE these errors? It is one backed-up commit that a single Undo "
                "reverts; the override is logged in the backup journal. Fix them before manufacturing.")
        if not ask(self, "Approve despite DRC errors", text):
            return
        self.apply_route(drc_override=True)

    def apply_route(self, *, drc_override):
        def operation(_):
            self.executor.progress.emit("Applying copper to KiCad")
            started = time.monotonic()
            self.routing.approve(self.writer, drc_override=drc_override)
            return time.monotonic() - started
        def done(elapsed):
            self.preview_shown = False
            self.canvas.clear()
            plan = self.routing.plan
            self.canvas.show_applied(plan)
            self.canvas.set_state("Applied despite DRC errors. Fix them before manufacturing." if drc_override
                                  else "Applied. Save in KiCad to keep it. Undo is not shown here.", "bad" if drc_override else "good")
            override = (f" Applied despite {self.routing.report.drc_violations} DRC issue(s); the override is "
                        "recorded in the backup journal." if drc_override else "")
            self.note(f"Applied {plan.trace_count} copper track segments and {len(plan.vias)} vias "
                f"on {', '.join(plan.layers_used)} in {elapsed:.1f}s, as one KiCad commit.{override} "
                "Refresh before further routing, including after Undo.")
            self._confirmed = not drc_override
            self.status.setText("Copper applied. Press B to refill any copper pours, review, then save in KiCad (Undo reverts it).")
        def failed(message):
            self.canvas.set_state("Not confirmed. Check KiCad before you try again.", "bad")
            self.blocking("Copper application was not confirmed; check KiCad before retrying. " + message,
                          "The panel keeps the previous preview; the live outcome may be uncertain.")
        self.run_work("Applying copper", operation, done, failed)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._positioned:
            # Content can make the window wider than requested; place it by its real frame.
            self._positioned = True
            screen = self.screen().availableGeometry()
            frame = self.frameGeometry()
            self.move(max(screen.left(), screen.right() - frame.width() + 1), screen.top() + 30)

    def closeEvent(self, event):
        if self.worker is not None or self._drc_pending:
            event.ignore()
            self.show_error("Wait for the current task to finish, then close.")
            return
        if self.safety and not self._cleanup_failed:
            event.ignore()
            def done(_):
                self.safety = None
                QTimer.singleShot(0, self.close_after_cleanup)
            def failed(message):
                # Never trap the window: the next close leaves without cleanup.
                self._cleanup_failed = True
                self.show_error(message + " Close again to exit, then delete leftover VelaTrace graphics in KiCad.")
            self.run_work("Cleaning up", lambda _: self.safety.clear_preview(), done, failed)
            return
        self.safety = None
        for worker in (self.executor, self.drc_executor):
            worker.jobs.put(None)
            worker.wait(2000)
        if self.router is not None:
            self.router.close()
        if self._dsn_folder:
            shutil.rmtree(self._dsn_folder, ignore_errors=True)  # The exported board copy.
        event.accept()

    def close_after_cleanup(self):
        if self.worker is not None:
            QTimer.singleShot(30, self.close_after_cleanup)
        else:
            self.close()

    def load_demo(self):
        self.description.setPlainText("Battery-powered environmental monitor with a status LED and two temperature sensors on a shared bus.")
        self.banner.show()
        self.banner.setText("Demo · synthetic board, nothing is sent or written")
        self.settings.model = "demo"
        sensor = (Pin("1", "+3V3", "V+"), Pin("2", "GND", "GND"), Pin("3", "SDA", "SDA"), Pin("4", "SCL", "SCL"))
        components = (
            Component("U1", "RP2040", "Package_DFN_QFN:QFN-56", (
                Pin("1", "+3V3", "IOVDD"), Pin("2", "GND", "GND"), Pin("3", "SDA", "GPIO4"),
                Pin("4", "SCL", "GPIO5"), Pin("5", "STATUS", "GPIO25"), Pin("6", "+1V1", "DVDD")),
                position_mm=(20, 20)),
            Component("C1", "100nF", "Capacitor_SMD:C_0402", (Pin("1", "+3V3"), Pin("2", "GND")), position_mm=(22, 20)),
            Component("D1", "Green", "LED_SMD:LED_0603", (Pin("1", "GND", "K"), Pin("2", "STATUS", "A")), position_mm=(30, 20)),
            Component("R1", "4.7k", "Resistor_SMD:R_0402", (Pin("1", "+3V3"), Pin("2", "SDA")), position_mm=(26, 24)),
            Component("R2", "4.7k", "Resistor_SMD:R_0402", (Pin("1", "+3V3"), Pin("2", "SCL")), position_mm=(27, 24)),
            Component("R3", "4.7k", "Resistor_SMD:R_0402", (Pin("1", "+3V3"), Pin("2", "SDA")), position_mm=(36, 24)),
            Component("U2", "TMP102", "Package_TO_SOT_SMD:SOT-563", sensor, position_mm=(35, 20)),
            Component("U3", "TMP102", "Package_TO_SOT_SMD:SOT-563", sensor, position_mm=(40, 20)))
        self.audit_snapshot = DesignSnapshot(components, "demo")
        self.findings = self.check_design(self.audit_snapshot)
        self.audit = self.make_audit()
        self.audit.set_description(self.description.toPlainText())
        self.audit.load_design(self.audit_snapshot, tuple(self.findings))
        self.description.setReadOnly(True)
        descriptions = ["Runs the sensing and reporting loop", "Decouples the MCU supply",
                        "Shows device activity at a glance", "SDA pull-up", "SCL pull-up",
                        "Second SDA pull-up", "Measures board temperature", "Measures the same temperature as U2"]
        buckets = list(Bucket) * 2
        for comp, text, bucket in zip(components, descriptions, buckets):
            self.audit.functions[comp.reference] = Function(text, text, .95)
            self.audit.verdicts[comp.reference] = Verdict(comp.reference, bucket, .95,
                "Review the schematic and intended operating conditions before making a design change.")
        self.audit.stage = AuditStage.CLASSIFIED
        self.pricing = PricingSession(self.audit)
        self.pricing.prices = {comp.reference: estimate_price(comp) for comp in components[5:]}
        self.audit_step.setText(f"{len(components)} parts checked")
        self.show_findings_summary()
        self.render_cards()
        self.refresh_actions()
        self.pages.setEnabled(True)
        self.load_button.setEnabled(False)
        self.restart_button.setEnabled(False)


def launch(*, demo=False, screenshot: Path | None = None):
    if screenshot and not demo:
        raise ValidationError("Screenshot rendering is available only with explicit --demo.")
    app = QApplication.instance() or QApplication([])
    # The Windows offscreen Qt platform does not enumerate installed fonts.
    # Loading an existing system font also makes exported QA renders readable.
    font_path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "segoeui.ttf"
    if font_path.is_file():
        QFontDatabase.addApplicationFont(str(font_path))
    install()
    app.setApplicationName("VelaTrace")
    app.setOrganizationName("F-Blaze")
    if not demo:
        sweep_stale_settings()  # Left in the temp folder by a session that was killed.
    window = MainWindow(demo=demo)
    window.show()
    window.raise_()
    window.activateWindow()
    if screenshot:
        def render():
            screenshot.parent.mkdir(parents=True, exist_ok=True)
            if not window.grab().save(str(screenshot)):
                raise OSError("Could not save demo screenshot.")
            window.close()
            app.quit()
        QTimer.singleShot(200, render)
    return app.exec()
