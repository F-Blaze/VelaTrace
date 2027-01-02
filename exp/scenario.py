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
def check(what):
    QTest.mouseClick(w.load_button, Qt.MouseButton.LeftButton); pump(lambda: False, .3); pump(idle)
    got = collections.Counter(f.severity.value for f in w.findings); parts = len(w.audit_snapshot.components) if w.audit_snapshot else 0
    print(f"   {what}: {w.status.text()} | {parts} parts |", dict(got), [f.title for f in w.findings], flush=True)
    return parts, (got["error"], got["warning"], got["saving"], got["info"]), [f.title for f in w.findings]
parts, got, titles = check("Check design")
if mode == "refpoint":
    expect("ReferencePoint" in w.status.text() and not parts, "stops with the ReferencePoint message")
else:
    pic = board.stem == "pic_programmer"; old = velatrace.__version__ == "0.2.0"
    expect((parts, got) == ((57, (0, 0, 0, 3)) if pic else (23, (1, 0, 4, 1 if old else 2))), "the expected parts and findings")
    if not pic and not old: expect("U1 has no decoupling capacitor on +5V" in titles, "the pin-name finding is there")
expect(sha() == start, "board file unchanged by Check design")
if mode == "check" and velatrace.__version__ != "0.2.0":
    if board.stem != "pic_programmer":
        b = live(); b.remove_items([next(f for f in b.get_footprints() if f.reference_field.text.value == "D2")]); time.sleep(.5)
        n, _, now = check("D2 deleted, not saved")
        expect(n == 22 and [t for t in now if not t.startswith("Net /")] == [t for t in titles if "D2" not in t] and sum(t.startswith("Net /") for t in now) == 2, "an unsaved change counts, the other pin names still do")
        action("undo"); time.sleep(.5); expect(check("after Undo")[2] == titles, "Undo gives the first result again"); expect(sha() == start, "file still unchanged")
    import ctypes
    k = ctypes.windll.kernel32; k.CreateFileW.restype = ctypes.c_void_p
    handle = k.CreateFileW(str(board), 0x80000000, 0, None, 3, 0, None)   # read, shared with nobody
    try: board.read_bytes(); locked = False
    except OSError as exc: locked = True; print("   lock:", exc)
    n, _, now = check("file locked by another program"); k.CloseHandle(ctypes.c_void_p(handle))
    expect(locked and n == parts and any(t.startswith("Pin names are missing") for t in now), "a locked file gives the note, not an error")
    expect(check("unlocked")[2] == titles, "and the full result when it is free again")
    w.prepare_part_lookup = lambda: (None, False)   # the part questions are not part of this run
    done = 0
    for _ in range(10):
        QTest.mouseClick(w.heavy_button, Qt.MouseButton.LeftButton); pump(lambda: False, .2); pump(idle); done += w.heavy_findings is not None and not w.status.text().startswith("Stopped")
    print("   heavy:", w.status.text(), [f.title for f in w.heavy_findings or []][:6]); expect(done == 10, f"heavy checks finished {done} of 10 times"); expect(sha() == start, "file still unchanged")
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
