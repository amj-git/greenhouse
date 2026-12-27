import ast
import configparser
import importlib
import json
import os
import queue
import sys
import tempfile
import types
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def _install_kivy_stubs():
    stubs = {}

    def make_module(name, attrs=None):
        mod = types.ModuleType(name)
        mod.__path__ = []
        for key, value in (attrs or {}).items():
            setattr(mod, key, value)
        stubs[name] = mod
        return mod

    class _Base:
        def __init__(self, *args, **kwargs):
            pass

    class _Prop:
        def __init__(self, *args, **kwargs):
            pass

    class _Logger:
        @staticmethod
        def info(*args, **kwargs):
            pass

    make_module("kivy")
    make_module("kivy.app", {"App": _Base})
    make_module("kivy.core")
    make_module("kivy.core.window", {"Window": _Base()})
    make_module("kivy.uix")
    make_module("kivy.uix.button", {"Button": _Base})
    make_module("kivy.uix.togglebutton", {"ToggleButton": _Base})
    make_module("kivy.uix.boxlayout", {"BoxLayout": _Base})
    make_module("kivy.uix.anchorlayout", {"AnchorLayout": _Base})
    make_module("kivy.uix.label", {"Label": _Base})
    make_module("kivy.uix.textinput", {"TextInput": _Base})
    make_module("kivy.uix.widget", {"Widget": _Base})
    make_module("kivy.uix.screenmanager", {"ScreenManager": _Base, "Screen": _Base})
    make_module(
        "kivy.uix.settings",
        {
            "Settings": _Base,
            "ContentPanel": _Base,
            "MenuSidebar": _Base,
            "InterfaceWithTabbedPanel": _Base,
            "InterfaceWithSidebar": _Base,
            "SettingSidebarLabel": _Base,
            "SettingOptions": _Base,
        },
    )
    make_module("kivy.uix.scrollview", {"ScrollView": _Base})
    make_module("kivy.uix.tabbedpanel", {"TabbedPanelHeader": _Base})
    make_module("kivy.uix.floatlayout", {"FloatLayout": _Base})
    make_module("kivy.logger", {"Logger": _Logger})
    make_module(
        "kivy.properties",
        {
            "ObjectProperty": _Prop,
            "StringProperty": _Prop,
            "ListProperty": _Prop,
            "BooleanProperty": _Prop,
            "NumericProperty": _Prop,
            "DictProperty": _Prop,
        },
    )

    saved = {}
    for name, mod in stubs.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = mod
    return saved


def _restore_modules(saved):
    for name, prev in saved.items():
        if prev is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = prev


class _FakeKivyConfig:
    def __init__(self, path):
        self._path = path
        self._parser = configparser.ConfigParser(interpolation=None)
        self._parser.optionxform = str
        if os.path.exists(path):
            self._parser.read(path, encoding="utf-8")

    def setdefaults(self, section, keyvalues):
        if not self._parser.has_section(section):
            self._parser.add_section(section)
        for key, value in keyvalues.items():
            if not self._parser.has_option(section, key):
                self._parser.set(section, key, str(value))

    def get(self, section, key):
        return self._parser.get(section, key)

    def getfloat(self, section, key):
        return self._parser.getfloat(section, key)

    def set(self, section, key, value):
        if not self._parser.has_section(section):
            self._parser.add_section(section)
        self._parser.set(section, key, str(value))

    def write(self):
        with open(self._path, "w", encoding="utf-8") as fh:
            self._parser.write(fh)


class _RecordingGio:
    def __init__(self):
        self.commands = []

    def send_io_command(self, cmd, data):
        self.commands.append((cmd, data))


class TestSchedulePersistence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._saved_kivy = _install_kivy_stubs()
        cls.gh_io_settings = importlib.import_module("gh_io_settings")
        cls.io_heater = importlib.import_module("io_heater")
        cls.io_light_ctrl = importlib.import_module("io_light_ctrl")

    @classmethod
    def tearDownClass(cls):
        _restore_modules(cls._saved_kivy)

    def test_setdefaults_populates_heater_and_lighting_schedules(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "gh.ini")
            kivy_cfg = _FakeKivyConfig(cfg_path)
            self.gh_io_settings.gh_config(kivy_cfg)

            self.assertEqual(
                json.loads(kivy_cfg.get("Heater", "SCHEDULE")),
                self.gh_io_settings.DEFAULT_HEATER_SCHEDULE,
            )
            self.assertEqual(
                json.loads(kivy_cfg.get("Lighting", "SCHEDULE")),
                self.gh_io_settings.DEFAULT_LIGHTING_SCHEDULE,
            )

    def test_push_all_config_syncs_schedules_to_controller_threads(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "gh.ini")
            kivy_cfg = _FakeKivyConfig(cfg_path)
            gh_cfg = self.gh_io_settings.gh_config(kivy_cfg)
            gio = _RecordingGio()
            gh_cfg.set_gio(gio)

            gh_cfg.push_all_config()

            heater_thread = self.io_heater.IO_Thread_Heater(
                threadname="Heater",
                out_q=queue.Queue(),
                sim_hw=True,
                period=5,
                heat_pin=25,
                fan_pin=24,
                target_tname="Inside1",
                target_pname="Temp",
            )
            light_thread = self.io_light_ctrl.IO_Thread_Light_Ctrl(
                threadname="Grow Light",
                out_q=queue.Queue(),
                sim_hw=True,
                period=5,
                light_ctrl_pin=18,
                target_tname="Plant Light Sensor",
                target_pname="Light",
            )

            for cmd, data in gio.commands:
                if cmd.startswith("HEATER:SCHED_"):
                    heater_thread.command(cmd, data)
                elif cmd.startswith("LIGHT_CTRL:SCHED_"):
                    light_thread.command(cmd, data)

            self.assertEqual(
                heater_thread._schedule,
                self.gh_io_settings.DEFAULT_HEATER_SCHEDULE,
            )
            self.assertEqual(
                light_thread._schedule,
                self.gh_io_settings.DEFAULT_LIGHTING_SCHEDULE,
            )

    def test_saved_schedules_persist_across_reload(self):
        custom_heater = [[12.0, 0, 0, 9, 0], [18.5, 9, 0, 21, 30]]
        custom_lighting = [[3000, 7, 0, 12, 0], [6000, 12, 0, 19, 0]]

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "gh.ini")
            kivy_cfg = _FakeKivyConfig(cfg_path)
            gh_cfg = self.gh_io_settings.gh_config(kivy_cfg)
            gh_cfg.save_heater_schedule(custom_heater)
            gh_cfg.save_lighting_schedule(custom_lighting)

            # Simulate process restart with a fresh config reader
            reloaded_cfg = _FakeKivyConfig(cfg_path)
            reloaded_gh_cfg = self.gh_io_settings.gh_config(reloaded_cfg)
            gio = _RecordingGio()
            reloaded_gh_cfg.set_gio(gio)
            reloaded_gh_cfg.push_all_config()

            heater_adds = [data for cmd, data in gio.commands if cmd == "HEATER:SCHED_ADD"]
            light_adds = [data for cmd, data in gio.commands if cmd == "LIGHT_CTRL:SCHED_ADD"]
            self.assertEqual(heater_adds, ["12.0,0,0,9,0", "18.5,9,0,21,30"])
            self.assertEqual(light_adds, ["3000.0,7,0,12,0", "6000.0,12,0,19,0"])

    def test_corrupt_schedule_falls_back_to_defaults(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = os.path.join(tmpdir, "gh.ini")
            kivy_cfg = _FakeKivyConfig(cfg_path)
            gh_cfg = self.gh_io_settings.gh_config(kivy_cfg)
            kivy_cfg.set("Heater", "SCHEDULE", "not-valid-json")
            kivy_cfg.set("Lighting", "SCHEDULE", json.dumps([[1, 2]]))

            gio = _RecordingGio()
            gh_cfg.set_gio(gio)
            gh_cfg.push_heater_schedule()
            gh_cfg.push_lighting_schedule()

            heater_adds = [data for cmd, data in gio.commands if cmd == "HEATER:SCHED_ADD"]
            light_adds = [data for cmd, data in gio.commands if cmd == "LIGHT_CTRL:SCHED_ADD"]
            self.assertEqual(
                heater_adds,
                [",".join(map(str, peg)) for peg in self.gh_io_settings.DEFAULT_HEATER_SCHEDULE],
            )
            self.assertEqual(
                light_adds,
                [",".join(map(str, peg)) for peg in self.gh_io_settings.DEFAULT_LIGHTING_SCHEDULE],
            )

    def test_gh_gui_save_schedule_calls_config_persistence(self):
        gui_path = os.path.join(REPO_ROOT, "gh_gui.py")
        with open(gui_path, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=gui_path)

        found_calls = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and node.name in ("HeaterScreen", "LightingScreen"):
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name == "save_schedule":
                        calls = {
                            sub.func.attr
                            for sub in ast.walk(item)
                            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                        }
                        found_calls[node.name] = calls

        self.assertIn("save_heater_schedule", found_calls["HeaterScreen"])
        self.assertIn("save_lighting_schedule", found_calls["LightingScreen"])


if __name__ == "__main__":
    unittest.main()
