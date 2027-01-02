import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from velatrace.errors import CapabilityError, ValidationError
from velatrace.kicad_cli import (KiCadCli, find_tool, footprint_libraries, local_tool_environment, parse_drc_report,
                                 trimmed_library_table)


class KiCadCliTests(unittest.TestCase):
    def test_config_override_is_per_instance_and_preserves_parent_environment(self):
        # Avoid depending on an installed native CLI for environment selection.
        cli = object.__new__(KiCadCli)
        cli.config_directory = Path('isolated').resolve()
        with patch.dict(os.environ, {'KICAD_CONFIG_HOME': 'user-settings', 'SECRET_KEY': 'not-for-child'}):
            child = cli._environment()
            self.assertEqual(child['KICAD_CONFIG_HOME'], str(cli.config_directory))
            self.assertEqual(os.environ['KICAD_CONFIG_HOME'], 'user-settings')
            self.assertNotIn('SECRET_KEY', child)
            cli.config_directory = None
            self.assertEqual(cli._environment()['KICAD_CONFIG_HOME'], 'user-settings')

    def test_required_drc_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "drc.json"
            path.write_text(json.dumps({"violations": [{"type": "clearance"}],
                                       "unconnected_items": [{}, {}], "schematic_parity": []}))
            report = parse_drc_report(path)
            self.assertEqual((report.violations, report.unconnected, report.schematic_parity), (1, 2, 0))
            self.assertEqual(report.missing, ((), ()))
            pad = {"description": "Pad 4 [GND] of U14 on B.Cu", "pos": {"x": 108.528, "y": 114.311}}
            path.write_text(json.dumps({"violations": [], "schematic_parity": [], "unconnected_items": [
                {"items": [pad, {"description": "Zone [GND]", "pos": {"x": "?"}}]}]}))
            self.assertEqual(parse_drc_report(path).missing, ((("Pad 4 [GND] of U14 on B.Cu", 108.528, 114.311),),))
            path.write_text('{"violations":[]}')
            with self.assertRaises(ValidationError):
                parse_drc_report(path)

    def test_settings_copies_left_by_a_killed_session_are_swept(self):
        # VT-07: only VelaTrace's own day-old temp folders; nothing else in the temp folder.
        import time
        from velatrace.kicad_cli import sweep_stale_settings
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            names = {"velatrace-kicad-settings-old": True, "velatrace-kicad-export-old": True,
                     "velatrace-kicad-settings-live": False, "velatrace-other-old": True, "kicad-old": True}
            for name, stale in names.items():
                (temp / name / "10.0").mkdir(parents=True)
                (temp / name / "10.0" / "kicad_common.json").write_text("{}")
                if stale:
                    os.utime(temp / name, (time.time() - 3 * 86_400,) * 2)
            (temp / "velatrace-kicad-settings-file").write_text("a file, not a folder")
            os.utime(temp / "velatrace-kicad-settings-file", (time.time() - 3 * 86_400,) * 2)
            with patch("velatrace.kicad_cli.tempfile.gettempdir", return_value=str(temp)):
                self.assertEqual(sweep_stale_settings(), 2)
            self.assertEqual(sorted(path.name for path in temp.iterdir()),
                             ["kicad-old", "velatrace-kicad-settings-file", "velatrace-kicad-settings-live",
                              "velatrace-other-old"])

    def test_benchmark_drc_config_never_reads_personal_config(self):
        cli = object.__new__(KiCadCli)
        cli.version = (10, 0, 6)
        cli._config_homes, cli._config_lock = {}, threading.Lock()
        with tempfile.TemporaryDirectory() as directory:
            cli.config_directory = Path(directory)
            with patch('velatrace.kicad_cli.user_config_dir', side_effect=AssertionError('personal config read')), \
                    patch.object(cli, '_run', return_value=1) as run:
                home = cli._drc_config_home(frozenset({'VelaTrace'}))
                self.assertTrue(home.is_dir())
                self.assertFalse((home / '10.0' / 'kicad_common.json').exists())
                self.assertEqual(run.call_args.args[-1], home)

    def test_version_check_never_runs_in_the_users_kicad_settings(self):
        # kicad-cli re-saves kicad_common.json on exit: the version check must give it a private folder.
        cli = object.__new__(KiCadCli)
        cli.executable, cli.config_directory = Path("kicad-cli"), None
        seen = {}
        def run(arguments, **kw):
            seen.update(kw)
            seen["home_existed"] = Path(kw["env"]["KICAD_CONFIG_HOME"]).is_dir()
            return type("Done", (), {"returncode": 0, "stdout": b"10.0.6"})()
        with patch("velatrace.kicad_cli.subprocess.run", side_effect=run):
            self.assertEqual(cli.check_startup(), (10, 0, 6))
        home = seen["env"]["KICAD_CONFIG_HOME"]
        self.assertTrue(seen["home_existed"] and "velatrace-version-" in home and seen["cwd"] == home)
        self.assertFalse(Path(home).exists())   # removed afterwards

    def test_missing_cli_is_actionable(self):
        # find_tool also looks beside the base Python and in its KiCad.app, where a real KiCad may be installed.
        with tempfile.TemporaryDirectory() as empty, patch.dict(os.environ, {"PATH": ""}), \
                patch.object(sys, "_base_executable", str(Path(empty) / "python"), create=True), \
                patch.object(sys, "base_prefix", empty):
            with self.assertRaisesRegex(CapabilityError, "Install KiCad 9"):
                KiCadCli()

    def test_cli_is_found_next_to_the_base_python(self):
        # The Windows installer does not use PATH; kicad-cli sits beside KiCad's python.exe.
        with tempfile.TemporaryDirectory() as directory:
            tool = Path(directory).resolve() / ("kicad-cli.exe" if os.name == "nt" else "kicad-cli")
            tool.write_text("")
            tool.chmod(0o755)
            with patch.dict(os.environ, {"PATH": ""}), \
                    patch.object(sys, "_base_executable", str(tool.with_name("python.exe")), create=True), \
                    patch.object(sys, "base_prefix", directory):
                self.assertEqual(find_tool("kicad-cli"), tool)
                self.assertIsNone(find_tool("kicad-cli", forbidden=[directory]))

    def test_incomplete_issue_identity_cannot_exempt_a_candidate_warning(self):
        from velatrace.candidate import route_issues
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "drc.json"
            warning = {"type": "clearance", "severity": "warning", "items": [{"uuid": "pad-1"}]}
            incomplete = [warning | {"items": [{}]},
                          warning | {"items": [{"uuid": None}]}, warning | {"type": None},
                          warning | {"severity": None}]
            for issue in incomplete:
                with self.subTest(issue=issue):
                    path.write_text(json.dumps({"violations": [warning, issue],
                                               "unconnected_items": [], "schematic_parity": []}))
                    result = parse_drc_report(path)
                    self.assertEqual(result.violations, 2)
                    self.assertEqual(len(result.issues), 1)
                    self.assertEqual(route_issues(result, result), (1, 1))
            path.write_text(json.dumps({"violations": [warning], "unconnected_items": [],
                                       "schematic_parity": []}))
            result = parse_drc_report(path)
            self.assertEqual(route_issues(result, result), (0, 1))
            # KiCad reports a copper sliver with no items: it can never be matched to the
            # unrouted board, so it blocks, but the identified warning beside it is still exempt.
            path.write_text(json.dumps({"violations": [warning, warning | {"type": "copper_sliver", "items": []}],
                                       "unconnected_items": [], "schematic_parity": []}))
            result = parse_drc_report(path)
            self.assertEqual(route_issues(result, result), (1, 1))

    def test_incomplete_drc_coverage_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "drc.json"
            clean = {"violations": [], "unconnected_items": [], "schematic_parity": []}
            for extra in ({"ignored_checks": [{"key": "clearance", "description": "Clearance"}]},
                          {"ignored_checks": None},
                          {"included_severities": ["error"]}):
                path.write_text(json.dumps(clean | extra))
                with self.assertRaises(ValidationError):
                    parse_drc_report(path)
            path.write_text(json.dumps(clean | {"ignored_checks": [], "included_severities":
                                                ["error", "warning", "exclusion"]}))
            self.assertEqual(parse_drc_report(path).violations, 0)

    def test_child_environment_excludes_secrets(self):
        with patch.dict(os.environ, {"VELATRACE_API_KEY": "fixture", "KICAD_API_TOKEN": "fixture",
                                     "PATH": "local-path", "KICAD9_SYMBOL_DIR": "symbols",
                                     "KICAD_CONFIG_HOME": "isolated-config"}, clear=True):
            self.assertEqual(local_tool_environment(), {"PATH": "local-path", "KICAD9_SYMBOL_DIR": "symbols",
                                                       "KICAD_CONFIG_HOME": "isolated-config"})

    def test_routing_requires_exact_editor_cli_version(self):
        cli = object.__new__(KiCadCli)
        with patch.object(cli, "check_startup", return_value=(10, 0, 6)):
            cli.require_editor_version((10, 0, 6))
            for version in ((9, 0, 6), (10, 0, 5), (11, 0, 0)):
                with self.subTest(version=version), self.assertRaisesRegex(CapabilityError, "does not match"):
                    cli.require_editor_version(version)

    def test_schematic_parity_is_explicit_and_export_failure_refuses_drc(self):
        cli = object.__new__(KiCadCli)
        cli._exportable, cli._export_lock = set(), threading.Lock()
        with tempfile.TemporaryDirectory() as directory:
            board = Path(directory).resolve() / "board.kicad_pcb"  # drc() resolves it too
            board.write_text("fixture")
            calls = []
            def run(args, cwd, allowed_exit_codes, config_home):
                calls.append(args)
                report = Path(args[args.index("--output") + 1])
                report.write_text(json.dumps({"violations": [], "unconnected_items": [],
                                              "schematic_parity": []}))
                return 0
            with patch.object(cli, "_run", side_effect=run), patch.object(cli, "schematic_snapshot") as export,                     patch.object(cli, "_drc_config_home", return_value=Path(directory)):
                cli.drc(board)
                self.assertNotIn("--schematic-parity", calls[-1])
                export.assert_not_called()
                board.with_suffix(".kicad_sch").write_text("fixture schematic")
                cli.drc(board)
                self.assertIn("--schematic-parity", calls[-1])
                export.assert_called_once_with(board.with_suffix(".kicad_sch"), saved_confirmed=True)
                # Byte-identical context was already proven exportable; changed bytes are proven again.
                cli.drc(board)
                export.assert_called_once()
                board.with_suffix(".kicad_sch").write_text("edited schematic")
                export.side_effect = ValidationError("unreadable schematic")
                before = len(calls)
                with self.assertRaisesRegex(ValidationError, "unreadable schematic"):
                    cli.drc(board)
                self.assertEqual(len(calls), before)

    def test_drc_library_table_keeps_only_the_boards_libraries(self):
        board = ('(kicad_pcb (footprint "Resistor_SMD:R_0603" (at 0 0)) (footprint "Odd\\"Lib:X")'
                 ' (footprint "NoLibrary") (footprint "Connector:J"))')
        self.assertEqual(footprint_libraries(board), {"Resistor_SMD", 'Odd"Lib', "Connector"})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stock = root / "stock-table"
            stock.write_text('(fp_lib_table (version 7)\n'
                             ' (lib (name "Resistor_SMD") (type "KiCad") (uri "${KICAD10_FOOTPRINT_DIR}/Resistor_SMD.pretty") (options "") (descr ""))\n'
                             ' (lib (name "Battery") (type "KiCad") (uri "${KICAD10_FOOTPRINT_DIR}/Battery.pretty") (options "") (descr "")))\n')
            user = root / "fp-lib-table"
            user.write_text(f'(fp_lib_table (version 7)\n (lib (name "KiCad") (type "Table") (uri "{stock.as_posix()}") (options "") (descr "Stock"))\n'
                            ' (lib (name "Connector") (type "KiCad") (uri "C:/libs/Connector.pretty") (options "") (descr "") (disabled))\n'
                            ' (lib (name "Unused") (type "KiCad") (uri "C:/libs/Unused.pretty") (options "") (descr "")))\n')
            out = root / "out"
            out.mkdir()
            text = trimmed_library_table(user, frozenset({"Resistor_SMD", "Connector"}), out)
            self.assertNotIn("Unused", text)
            self.assertIn('(lib (name "Connector") (type "KiCad") (uri "C:/libs/Connector.pretty") (options "") (descr "") (disabled))', text)
            nested = [path for path in out.iterdir()]
            self.assertEqual(len(nested), 1)
            self.assertIn(f'(uri "{nested[0].as_posix()}")', text)
            self.assertIn('(uri "${KICAD10_FOOTPRINT_DIR}/Resistor_SMD.pretty")', nested[0].read_text())
            self.assertNotIn("Battery", nested[0].read_text())
            # A nested table behind a path variable cannot be located exactly: no trimming.
            user.write_text('(fp_lib_table (version 7) (lib (name "KiCad") (type "Table") (uri "${KICAD_USER}/t") (options "") (descr "")))')
            with self.assertRaises(ValueError):
                trimmed_library_table(user, frozenset(), out)

    def test_saved_schematic_confirmation_precedes_subprocess(self):
        cli = object.__new__(KiCadCli)
        with self.assertRaisesRegex(ValidationError, "Save the schematic"):
            cli.schematic_snapshot(Path("example.kicad_sch"), saved_confirmed=False)

    def test_netlist_export_never_runs_with_the_users_own_settings(self):
        # kicad-cli rewrites kicad_common.json on exit; found by the live editor test.
        cli = object.__new__(KiCadCli)
        with tempfile.TemporaryDirectory() as directory:
            schematic, private = Path(directory) / "board.kicad_sch", Path(directory) / "private"
            schematic.write_text("(kicad_sch)")
            with patch.object(cli, "_export_config_home", return_value=private),                     patch.object(cli, "_run", return_value=0) as run:
                with self.assertRaisesRegex(ValidationError, "did not produce"):
                    cli.schematic_snapshot(schematic, saved_confirmed=True)
            self.assertEqual(run.call_args.kwargs["config_home"], private)


if __name__ == "__main__":
    unittest.main()
