# -*- coding: utf-8 -*-
"""皮肤切换 / 三体型单选 / 皮肤显示设置 的回归测试。

运行（需要 PyQt5 的 venv，offscreen 即可）：
    python test_skin_switch.py -v
"""
from __future__ import print_function

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

TMP_DIR = tempfile.mkdtemp(prefix="deskpet-skin-switch-")
SETTINGS_FILE = os.path.join(TMP_DIR, "integrations.json")
os.environ["DESKPET_SETTINGS"] = SETTINGS_FILE

import pet_model  # noqa: E402

from PyQt5.QtCore import QObject  # noqa: E402


def tearDownModule():
    shutil.rmtree(TMP_DIR, ignore_errors=True)


class FakeModel(object):
    """仅满足 PetController.bind 所需接口的假模型。"""

    def __init__(self, profile):
        self.params = {}
        for item in profile.switches:
            pid = item.get("param")
            if pid:
                self.params[pid] = float(item.get("off", 0.0))
        self.motions = []
        self.stopped = 0

    def GetParamIds(self):
        return list(self.params.keys())

    def GetMotionGroups(self):
        return {"Idle": 1, "TapBody": 6, "Special": 1}

    def GetExpressionIds(self):
        return ["红脸"]

    def SetParameterValue(self, pid, value):
        self.params[pid] = float(value)

    def StartMotion(self, *args, **kwargs):
        self.motions.append(args)

    def StopAllMotions(self):
        self.stopped += 1

    def ResetExpression(self):
        pass


class SkinCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = pet_model.SkinCatalog()

    def test_catalog_has_all_playable_skins(self):
        self.assertEqual(len(self.catalog.skins), 7)
        self.assertEqual(len(self.catalog.playable()), 7)
        ids = [item.id for item in self.catalog.skins]
        self.assertEqual(len(ids), len(set(ids)))
        paths = [os.path.normcase(item.path) for item in self.catalog.skins]
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(self.catalog.by_id("dafeiyu").id, "dafeiyu")
        self.assertTrue(self.catalog.by_id("dafeiyu").default)
        for item in self.catalog.skins:
            self.assertTrue(item.supported, (item.id, item.reason))
            self.assertTrue(item.credit, item.id)
            self.assertTrue(item.license, item.id)
            self.assertTrue(item.source, item.id)

    def test_preflight_rejects_missing(self):
        miss = pet_model.preflight_model(os.path.join(TMP_DIR, "nope.model3.json"))
        self.assertFalse(miss["ok"])
        legacy = os.path.join(TMP_DIR, "legacy.model.json")
        with open(legacy, "w", encoding="utf-8") as f:
            f.write("{}")
        legacy_result = pet_model.preflight_model(legacy)
        self.assertFalse(legacy_result["ok"])
        self.assertIn("Cubism 3", legacy_result["reason"])

    def test_find_by_id_label_path(self):
        self.assertEqual(self.catalog.find("mao").id, "mao")
        self.assertEqual(self.catalog.find("Mao（猫娘）").id, "mao")
        path = self.catalog.by_id("mao").path
        self.assertEqual(self.catalog.by_path(path).id, "mao")
        self.assertIsNone(self.catalog.find("not-a-skin"))


class BodyRadioTests(unittest.TestCase):
    def setUp(self):
        self.catalog = pet_model.SkinCatalog()
        self.profile = pet_model.ProfileRegistry().load(self.catalog.by_id("dafeiyu").path)
        self.model = FakeModel(self.profile)
        self.ctrl = pet_model.PetController(self.profile, self.model, log=lambda *a: None)

    def test_default_body_selected(self):
        body = [s for s in self.profile.switches if s.get("radio")]
        self.assertEqual([s["id"] for s in body], ["body_default", "body_1", "body_2"])
        self.assertEqual([s["label"] for s in body],
                         ["体型 0（默认）", "体型 1", "体型 2"])
        self.assertTrue(self.ctrl.is_on("body_default"))
        self.assertFalse(self.ctrl.is_on("body_1"))
        self.assertFalse(self.ctrl.is_on("body_2"))

    def test_three_bodies_are_single_select(self):
        self.ctrl.toggle_switch("body_1")
        self.assertFalse(self.ctrl.is_on("body_default"))
        self.assertTrue(self.ctrl.is_on("body_1"))
        self.assertAlmostEqual(self.model.params["Clothes2"], 0.4, places=3)
        # 再点当前项不取消
        self.ctrl.toggle_switch("body_1")
        self.assertTrue(self.ctrl.is_on("body_1"))
        self.assertAlmostEqual(self.model.params["Clothes2"], 0.4, places=3)
        self.ctrl.toggle_switch("body_2")
        self.assertFalse(self.ctrl.is_on("body_1"))
        self.assertTrue(self.ctrl.is_on("body_2"))
        self.assertAlmostEqual(self.model.params["Clothes2"], 1.0, places=3)
        self.ctrl.toggle_switch("body_default")
        self.assertTrue(self.ctrl.is_on("body_default"))
        self.assertFalse(self.ctrl.is_on("body_2"))
        self.assertAlmostEqual(self.model.params["Clothes2"], 0.0, places=3)

    def test_reset_returns_to_default_body(self):
        self.ctrl.toggle_switch("body_2")
        self.ctrl.reset_switches()
        self.assertTrue(self.ctrl.is_on("body_default"))
        self.assertFalse(self.ctrl.is_on("body_1"))
        self.assertFalse(self.ctrl.is_on("body_2"))
        self.assertAlmostEqual(self.model.params["Clothes2"], 0.0, places=3)

    def test_body_1_survives_tick_after_body_2_seen(self):
        # 复现：选过体型 2 后 state 里留下 body_2=False，切到体型 1 再 tick 被 off=0 覆盖
        self.ctrl.toggle_switch("body_2")
        self.ctrl.toggle_switch("body_default")
        self.ctrl.toggle_switch("body_1")
        self.assertAlmostEqual(self.model.params["Clothes2"], 0.4, places=3)
        self.ctrl.tick()
        self.assertTrue(self.ctrl.is_on("body_1"))
        self.assertAlmostEqual(self.model.params["Clothes2"], 0.4, places=3)

        # 复位会把所有开关写进 state，之后切体型 1、体型 2、再回体型 1 都要稳住
        self.ctrl.reset_switches()
        for sid, value in (("body_1", 0.4), ("body_2", 1.0),
                           ("body_1", 0.4), ("body_default", 0.0)):
            self.ctrl.toggle_switch(sid)
            self.ctrl.tick()
            self.assertAlmostEqual(self.model.params["Clothes2"], value, places=3,
                                   msg="%s 在 tick 后参数应保持 %.1f" % (sid, value))

        # stop_all / 动作结束走 reapply_state，同样不能被未选中的 off 覆盖
        self.ctrl.toggle_switch("body_1")
        self.ctrl.reapply_state()
        self.assertAlmostEqual(self.model.params["Clothes2"], 0.4, places=3)


class HiddenSkinsTests(unittest.TestCase):
    def setUp(self):
        if os.path.exists(SETTINGS_FILE):
            os.remove(SETTINGS_FILE)
        import deskpet_settings
        self.settings = deskpet_settings
        self.catalog = pet_model.SkinCatalog()

    def test_appearance_defaults(self):
        cfg = self.settings.section("appearance")
        self.assertEqual(cfg.get("skin"), "")
        self.assertEqual(cfg.get("hidden_skins"), [])

    def test_hidden_skins_filtered(self):
        self.settings.save_section("appearance", {"hidden_skins": ["mark", "rice"]})
        hidden = set(self.settings.section("appearance")["hidden_skins"])
        visible = self.catalog.available(hidden=hidden)
        ids = [item.id for item in visible]
        self.assertEqual(len(ids), 5)
        self.assertNotIn("mark", ids)
        self.assertNotIn("rice", ids)
        # 全部展示是默认：不隐藏时 10 个都在
        self.assertEqual(len(self.catalog.available()), 7)

    def test_saving_skin_keeps_hidden(self):
        self.settings.save_section("appearance", {"hidden_skins": ["wanko"]})
        self.settings.save_section("appearance", {"skin": "mao"})
        cfg = self.settings.section("appearance")
        self.assertEqual(cfg["skin"], "mao")
        self.assertEqual(cfg["hidden_skins"], ["wanko"])


class FakeController(object):
    current_expression = ""


class FakeWidget(QObject):
    def __init__(self):
        super().__init__()
        self.catalog = pet_model.SkinCatalog()
        self.profile = pet_model.ProfileRegistry().load(self.catalog.by_id("dafeiyu").path)
        self.controller = FakeController()
        self.current_skin_id = "dafeiyu"
        self.api_key = ""
        self.speech_bubble = None
        self.voice = None
        self.control_plane = None
        self._hidden = []
        self.model_hint = self.profile.json_path

    def x(self):
        return 0

    def y(self):
        return 0

    def width(self):
        return 400

    def height(self):
        return 600

    def skin_status(self):
        hidden = set(self._hidden)
        visible = self.catalog.available(hidden=hidden)
        cur = self.catalog.by_id(self.current_skin_id)
        return {
            "current": cur.to_dict(active=True),
            "skins": [s.to_dict(active=(s.id == cur.id)) for s in visible],
            "hidden_count": len(hidden),
            "total_playable": len(self.catalog.playable()),
        }

    def switch_skin(self, query):
        info = self.catalog.find(query)
        if info is None:
            return {"ok": False, "reason": "unknown-skin", "message": "未知皮肤：%s" % query}
        changed = info.id != self.current_skin_id
        self.current_skin_id = info.id
        self.profile = pet_model.ProfileRegistry().load(info.path)
        if self.control_plane is not None:
            self.control_plane.set_model_hint(info.path)
        return {"ok": True, "data": {"skin": info.to_dict(active=True), "changed": changed}}


class ControlAndMcpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        import deskpet_control
        cls.control = deskpet_control
        cls.control_file = os.path.join(TMP_DIR, "control.json")
        os.environ["DESKPET_CONTROL"] = cls.control_file

    def setUp(self):
        if os.path.exists(SETTINGS_FILE):
            os.remove(SETTINGS_FILE)
        self.widget = FakeWidget()
        self.plane = self.control.ControlPlane(self.widget, port=0,
                                               model_hint=self.widget.profile.json_path)
        self.widget.control_plane = self.plane
        self.plane._write_control_file()
        self.thread = threading.Thread(target=self.plane.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        try:
            self.plane.httpd.shutdown()
            self.plane.httpd.server_close()
        except Exception:
            pass
        self.thread.join(timeout=2)

    def _request(self, method, path, payload=None, token=None, session=None):
        if token is None:
            token = self.plane.token
        result = {}

        def work():
            url = "http://127.0.0.1:%d%s" % (self.plane.port, path)
            data = None if payload is None else json.dumps(payload).encode("utf-8")
            req = urllib.request.Request(url, data=data, method=method)
            if token:
                req.add_header("X-DeskPet-Token", token)
            req.add_header("Content-Type", "application/json")
            if session:
                req.add_header("Mcp-Session-Id", session)
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    result["status"] = resp.status
                    result["headers"] = dict(resp.headers)
                    result["body"] = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                result["status"] = exc.code
                try:
                    result["body"] = json.loads(exc.read().decode("utf-8"))
                except Exception:
                    result["body"] = {}

        th = threading.Thread(target=work)
        th.start()
        deadline = time.time() + 6
        while th.is_alive() and time.time() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        th.join(timeout=1)
        return result

    def test_get_skin_and_status(self):
        r = self._request("GET", "/skin")
        self.assertEqual(r["status"], 200)
        data = r["body"]["data"]
        self.assertEqual(data["current"]["id"], "dafeiyu")
        self.assertEqual(len(data["skins"]), 7)
        self.assertEqual(data["hidden_count"], 0)
        self.assertTrue(data["skins"][0]["credit"])
        status = self._request("GET", "/status")["body"]["data"]
        self.assertEqual(status["skin"]["id"], "dafeiyu")

    def test_post_skin_switch_and_error(self):
        r = self._request("POST", "/skin", {"id": "mao"})
        self.assertEqual(r["status"], 200)
        self.assertTrue(r["body"]["ok"])
        self.assertEqual(r["body"]["data"]["skin"]["id"], "mao")
        self.assertEqual(self.widget.current_skin_id, "mao")
        with open(self.control_file, encoding="utf-8") as handle:
            info = json.load(handle)
        self.assertTrue(info["model"].endswith("Mao.model3.json"))
        bad = self._request("POST", "/skin", {"id": "nope"})
        self.assertFalse(bad["body"]["ok"])
        self.assertEqual(bad["body"]["reason"], "unknown-skin")
        missing = self._request("POST", "/skin", {})
        self.assertEqual(missing["status"], 400)

    def test_skin_requires_token(self):
        r = self._request("GET", "/skin", token="")
        self.assertEqual(r["status"], 401)
        r = self._request("POST", "/skin", {"id": "mao"}, token="wrong")
        self.assertEqual(r["status"], 401)

    def test_hidden_skins_not_listed_but_current_reported(self):
        import deskpet_settings
        deskpet_settings.save_section("appearance", {"hidden_skins": ["mark"]})
        self.widget._hidden = ["mark"]
        data = self._request("GET", "/skin")["body"]["data"]
        ids = [item["id"] for item in data["skins"]]
        self.assertNotIn("mark", ids)
        self.assertEqual(len(ids), 6)
        self.assertEqual(data["hidden_count"], 1)

    def test_mcp_pet_skin(self):
        init = self._request("POST", "/mcp", {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"}}, token="")
        # /mcp still needs auth header
        self.assertEqual(init["status"], 401)
        init = self._request("POST", "/mcp", {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(init["status"], 200)
        session = init["headers"].get("Mcp-Session-Id")
        self.assertTrue(session)
        tools = self._request("POST", "/mcp", {
            "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            session=session)["body"]["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertIn("pet_skin", names)
        listed = self._request("POST", "/mcp", {
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "pet_skin", "arguments": {}}}, session=session)
        text = listed["body"]["result"]["content"][0]["text"]
        payload = json.loads(text)
        self.assertEqual(payload["current"]["id"], "dafeiyu")
        switched = self._request("POST", "/mcp", {
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "pet_skin", "arguments": {"id": "hiyori"}}}, session=session)
        self.assertFalse(switched["body"]["result"].get("isError", False))
        self.assertEqual(self.widget.current_skin_id, "hiyori")


if __name__ == "__main__":
    unittest.main(verbosity=2)
