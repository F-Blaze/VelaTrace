"""Throwaway: start the real PCB Editor on a GitHub Windows runner and drive VelaTrace against it."""
import glob, io, json, os, shutil, subprocess, sys, tarfile, time, zipfile
from pathlib import Path
KICAD = Path(r"C:\Program Files\KiCad\10.0"); W = Path(os.environ["RUNNER_TEMP"]) / "vt"; REPO = Path.cwd()
POINT = '\t\t(point\n\t\t\t(at 0 0)\n\t\t\t(size 1.27)\n\t\t\t(layer "F.Fab")\n\t\t\t(uuid "003f6866-2363-4c7b-88fe-69f24d38ff01")\n\t\t)\n'
UNI = "gr\u00f6\u00dfe \u677f"   # a folder name outside the system code page
def say(*a): print(f"[{time.strftime('%T')}]", *a, flush=True)
def shot(name):
    subprocess.run(["powershell", "-NoProfile", "-Command", "Add-Type -A System.Windows.Forms,System.Drawing;$b=[Windows.Forms.SystemInformation]::VirtualScreen;"
        "$i=New-Object Drawing.Bitmap $b.Width,$b.Height;[Drawing.Graphics]::FromImage($i).CopyFromScreen($b.Location,[Drawing.Point]::Empty,$b.Size);"
        f"$i.Save('{W / (name + '.png')}')"], timeout=60)
def boards(root):
    demo = REPO / "examples/velatrace-demo"
    shutil.copytree(demo, root / "demo"); shutil.copytree(demo, root / "demo point")
    p = root / "demo point/velatrace-demo.kicad_pcb"; s = p.read_bytes().decode().replace("\r\n", "\n")
    at = s.index('(property "Reference" "U3"'); end = s.index('\t\t(pad "', at)   # where KiCad itself writes it: before U3's pads
    p.write_bytes((s[:end] + POINT + s[end:]).encode())
    shutil.copytree(demo, root / UNI)
    pic = glob.glob(str(KICAD / "share/kicad/demos/pic_programmer")); say("pic_programmer demo:", pic)
    if pic: shutil.copytree(pic[0], root / "pic")
def profile(root):
    c = root / "config/10.0"; c.mkdir(parents=True)
    (c / "kicad_common.json").write_text(json.dumps({"api": {"enable_server": True, "interpreter_path": ""}, "meta": {"version": 6},
        "do_not_show_again": {"data_collection_prompt": True, "update_check_prompt": True}, "session": {"remember_open_files": False}, "graphics": {"canvas_type": 2}}))   # software rendering: the runner has no OpenGL 2.1
    t = (KICAD / "share/kicad/template").as_posix()
    for kind, file in (("fp", "fp-lib-table"), ("sym", "sym-lib-table"), ("design_block", "design-block-lib-table")):
        (c / file).write_text(f'({kind}_lib_table\n\t(version 7)\n\t(lib (name "KiCad") (type "Table") (uri "{t}/{file}") (options "") (descr "x"))\n)\n')
def main(tag, runs):
    root = W / tag; root.mkdir(parents=True); boards(root); profile(root)
    env = {**os.environ, "KICAD_CONFIG_HOME": str(root / "config"), "KICAD_DOCUMENTS_HOME": str(root / "docs"), "KICAD_CACHE_HOME": str(root / "cache"), "WXTRACE": "KICAD_API", "PYTHONIOENCODING": "utf-8"}
    plugin = root / "docs/KiCad/10.0/plugins/VelaTrace"; plugin.mkdir(parents=True)
    if tag == "HEAD":   # the real package, as Install from File unpacks it
        subprocess.run([sys.executable, "scripts/build_pcm_zip.py", "--tag", "v0.3.0", "--pcm-version", "0.3.0", "--out", str(W / "dist")], check=True)
        with zipfile.ZipFile(W / "dist/VelaTrace-v0.3.0-pcm.zip") as z: z.extractall(root / "zip")
        shutil.copytree(root / "zip/plugins", plugin, dirs_exist_ok=True)
    else: tarfile.open(fileobj=io.BytesIO(subprocess.run(["git", "archive", tag], check=True, capture_output=True).stdout)).extractall(plugin)
    failed = False
    for folder, mode in runs:
        folder = UNI if folder == 'uni' else folder
        board = next((root / folder).glob("*.kicad_pcb"), None) if (root / folder).is_dir() else None
        if board is None: say("no board", folder); failed = True; continue
        say("=====", tag, folder, mode); log = open(W / f"{tag.replace('/', '_')}-{folder}.log".replace(" ", "_").replace(UNI.replace(" ", "_"), "uni"), "w", encoding="utf-8")
        editor = subprocess.Popen([str(KICAD / "bin/pcbnew.exe"), str(board)], env=env, stdout=log, stderr=log)
        python = None; begin = time.time(); next_shot = begin + 20; end = begin + 300
        while time.time() < end:   # KiCad builds the plugin's environment itself on the first start
            found = glob.glob(str(root / "cache/**/com.fblaze.velatrace/Scripts/python.exe"), recursive=True)
            probe = found and subprocess.run([found[0], "-c", "import kipy, numpy, PySide6.QtWidgets, sys; from kipy import KiCad; print(KiCad(timeout_ms=5000).get_board().name)"],
                                        env=env, capture_output=True, timeout=60)
            if probe and probe.returncode == 0: python = found[0]; break
            subprocess.run(["powershell", "-NoProfile", "-Command", "$p = Get-Process pcbnew -ErrorAction SilentlyContinue | ? MainWindowTitle -eq 'Information'; "
                "if ($p) { 'pressing OK on the OpenGL message'; $s = New-Object -ComObject WScript.Shell; [void]$s.AppActivate($p.Id); Start-Sleep -m 300; $s.SendKeys('{ENTER}') }"], timeout=60)
            if time.time() > next_shot: shot(f"wait-{int(time.time() - begin)}"); next_shot += 45
            time.sleep(3)
        shot(f"{tag}-{folder}".replace(" ", "_").replace(UNI.replace(" ", "_"), "uni"))
        if python is None:
            say("KiCad's API or environment never became ready; editor exit code:", editor.poll(), "envs:", glob.glob(str(root / "cache/**/com.fblaze.velatrace/*"), recursive=True)); failed = True
            if probe: say("last probe:", probe.stdout.decode(errors="replace")[-500:], probe.stderr.decode(errors="replace")[-1500:])
            for base in (root / "cache", root / "config", Path(os.environ["LOCALAPPDATA"]) / "KiCad", Path(os.environ["APPDATA"]) / "kicad", Path(os.environ["TEMP"]) / "kicad"):
                say("tree", base, [str(x.relative_to(base)) for x in list(base.glob("**/*"))[:60] if "site-packages" not in str(x)])
            subprocess.run(["powershell", "-NoProfile", "-Command", "Get-Process | ? {$_.MainWindowTitle -or $_.Name -match 'pcbnew|kicad|python'} | Format-Table Id,Name,MainWindowTitle,Responding -Auto | Out-String -Width 200"])
            log.flush(); say("KiCad log tail:", open(log.name, errors="replace").read()[-3000:])
        else:
            say("environment built by KiCad:", python)
            try: failed |= bool(subprocess.run([python, str(REPO / "exp/scenario.py"), str(plugin), str(board), mode], env=env, timeout=400).returncode)
            except subprocess.TimeoutExpired: say("scenario timed out"); shot("timeout"); failed = True
        editor.kill(); editor.wait(); time.sleep(2)
    say("#####", tag, "FAILED STEPS" if failed else "ALL PASS"); sys.exit(failed)
if __name__ == "__main__": main(sys.argv[1], [r.split(":") for r in sys.argv[2:]])
