"""Throwaway: drive the real VelaTrace window against a running PCB Editor.
scenario.py <plugin folder> <board> check|full ; exit 0 only when every step did what was expected."""
import hashlib, io, os, sys, tempfile, time, traceback, collections, faulthandler
from pathlib import Path
faulthandler.enable()
plugin, board, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, str(plugin / "src"))
import importlib.metadata
from kipy import KiCad
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
import velatrace
from velatrace.ui import MainWindow

def sha(): return hashlib.sha256(board.read_bytes().replace(b"\r\n", b"\n")).hexdigest()[:12]
def live(): return KiCad(timeout_ms=30000).get_board()
def counts():
    b = live(); return len(b.get_tracks()), len(b.get_vias()), len(b.get_shapes())
def action(name): print("   KiCad", name, str(KiCad(timeout_ms=30000).run_action("common.Interactive." + name)).strip())
def save(): live().save(); time.sleep(.5)
def expect(ok, text):
    print(("PASS " if ok else "FAIL ") + text, flush=True)
    global bad; bad |= not ok
bad = False
app = QApplication([])
w = MainWindow(config_dir=Path(tempfile.mkdtemp())); w.show()
if os.environ.get("VT_CLI"): w.settings.cli = os.environ["VT_CLI"]
def pump(done, limit=240):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        app.processEvents(); time.sleep(.01)
        if done(): return True
    if limit > 5: print("   timed out:", w.status.text())
    return False
idle = lambda: w.worker is None and not getattr(w, "_drc_pending", 0)
pump(lambda: False, .8); print("versions: VelaTrace", velatrace.__version__, "kicad-python", importlib.metadata.version("kicad-python"),
    "KiCad", KiCad(timeout_ms=30000).get_version(), "Python", sys.version.split()[0], sys.platform, app.platformName(), flush=True)
start = sha()
QTest.mouseClick(w.load_button, Qt.MouseButton.LeftButton); pump(lambda: False, .3); pump(idle)
status = w.status.text(); parts = len(w.audit_snapshot.components) if w.audit_snapshot else 0
print("   status:", status, "| findings", [(f.severity.value, f.title) for f in w.findings][:8])
expect(parts > 0, f"Check design read {parts} parts from {board.name} in {board.parent.name}")
expect(sha() == start, "board file unchanged by Check design")
if mode == "full" and parts:
    route = lambda: (QTest.mouseClick(w.route_button, Qt.MouseButton.LeftButton), pump(lambda: False, .3), pump(idle))
    w.pages.setCurrentIndex(1); route()
    expect(w.approve_button.isEnabled(), "route previewed and DRC passed: " + str(w.canvas.state[0]) + " | " + w.status.text())
    QTest.mouseClick(w.approve_button, Qt.MouseButton.LeftButton); pump(lambda: False, .3); pump(idle)
    t, v, _ = counts(); expect(t > 0, f"approve wrote {t} tracks and {v} vias | {w.canvas.state[0]}")
    save(); expect(sha() != start, "saved board has the copper"); print("   points in file:", board.read_text(encoding="utf-8").count("(point"))
    action("undo"); time.sleep(1); print("   after undo", counts()); save(); expect(sha() == start, "one Undo and save gives the original file back")
    route(); expect(w.reject_button.isEnabled(), "second preview"); w.reason.setText("test")
    QTest.mouseClick(w.reject_button, Qt.MouseButton.LeftButton); pump(lambda: False, .3); pump(idle); save()
    expect(sha() == start, "reject and save gives the original file back")
    from velatrace.jlc_assign import assign_lcsc
    points = board.read_text(encoding="utf-8").count("(point")
    result = assign_lcsc(w.safety, {"U3": "C131025", "R1": "C23138"}); save(); text = board.read_text(encoding="utf-8")
    expect(len(result.changed) == 2 and text.count('"LCSC" "C') >= 2, "LCSC numbers written: " + ", ".join(result.changed))
    expect(points > 0 and text.count("(point") == points, f"reference points still in the file after the write: {points}")
    action("undo"); time.sleep(1); save(); expect(sha() == start, "Undo of the LCSC write gives the original file back")
w.close(); pump(lambda: not w.isVisible(), 20)
print("RESULT", "FAIL" if bad else "PASS", flush=True); os._exit(bad)
