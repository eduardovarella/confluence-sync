"""Regression checks for apply ordering, version baselines, and recovery."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sync_apply import ApplyError, apply_changes, check_pending, read_state
from sync_plan import build_plan


def item(item_id, parent, kind="page", version=1):
    return {"id": item_id, "parentId": parent, "type": kind, "version": version,
            "title": f"Test {kind}"}


def remote(record, space):
    return dict(record, spaceId=space, status="current",
                version={"number": record["version"]},
                body={"storage": {"value": "<p>Example</p>"}})


class ApplyTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.enterContext(redirect_stdout(StringIO()))
        self.path = Path(tmp) / "state.json"
        self.ids = {"left": "10", "right": "20"}
        self.roots = {
            "left": {"id": "10", "spaceId": "100", "status": "current"},
            "right": {"id": "20", "spaceId": "200", "status": "current"},
        }
        self.folder = item("11", "10", "folder")
        self.page = item("12", "11")
        self.inventories = {"left": [self.folder, self.page], "right": []}
        self.pair = {"folders": self.ids, "mappings": []}
        self.state = {"pairs": {"test": self.pair}}
        self.responses = {
            ("right", "folders/20"): self.roots["right"],
            ("left", "folders/11"): remote(self.folder, "100"),
            ("left", "pages/12"): remote(self.page, "100"),
        }
        self.writes = []

    def read(self, tenant, route, **kwargs):
        return self.responses[tenant, route]

    def write(self, tenant, method, route, payload):
        self.writes.append((tenant, method, route, payload))
        if route == "folders":
            self.assertEqual(payload["parentId"], "20")
            self.responses[tenant, "folders/21"] = dict(id="21", spaceId="200", status="current")
            return {"id": "21"}
        if method == "POST":
            self.assertEqual(payload["parentId"], "21")
            self.assertEqual(payload["body"]["value"], "<p>Example</p>")
            return {"id": "22", "version": {"number": 1}}
        self.assertEqual(payload["version"]["number"], 2)
        return {"id": "12", "version": {"number": 2}}

    def run_apply(self, write=None):
        actions = build_plan(self.ids, self.inventories, self.pair["mappings"])
        return apply_changes(self.path, self.state, self.pair, self.roots,
                             self.inventories, actions, self.read, write or self.write)

    def test_parents_first_then_reverse_update_and_unchanged_rerun(self):
        self.assertEqual(self.run_apply(), 0)
        self.assertEqual([entry[2] for entry in self.writes], ["folders", "pages"])
        right_page = item("22", "21", version=2)
        self.responses["right", "pages/22"] = remote(right_page, "200")
        self.inventories["right"] = [item("21", "20", "folder"), right_page]
        self.assertEqual(self.run_apply(), 0)
        self.assertEqual(self.writes[-1][:3], ("left", "PUT", "pages/12"))
        self.inventories["left"][1] = dict(self.page, version=2)
        self.assertEqual(self.run_apply(), 0)
        self.assertEqual(len(self.writes), 3)

    def test_uncertain_write_preserves_confirmed_mapping_and_blocks_replay(self):
        def lose_response(tenant, method, route, payload):
            result = self.write(tenant, method, route, payload)
            if route == "pages":
                raise ApplyError("simulated lost response")
            return result

        with self.assertRaises(ApplyError):
            self.run_apply(lose_response)
        saved = read_state(self.path)["pairs"]["test"]
        self.assertEqual(len(saved["mappings"]), 1)
        self.assertEqual(saved["pending"]["sourceEntry"]["id"], "12")
        self.assertNotIn("lastSuccessfulSync", saved)
        with self.assertRaisesRegex(ApplyError, "previous write may have succeeded"):
            check_pending(saved)

    def test_update_rechecks_destination_before_writing(self):
        self.run_apply()
        left_page = dict(self.page, version=2)
        self.inventories["left"][1] = left_page
        self.inventories["right"] = [item("21", "20", "folder"), item("22", "21")]
        self.responses["left", "pages/12"] = remote(left_page, "100")
        self.responses["right", "pages/22"] = remote(item("22", "21", version=2), "200")
        with self.assertRaisesRegex(ApplyError, "changed after planning"):
            self.run_apply()
        self.assertEqual(len(self.writes), 2)

    def test_draft_page_is_skipped_during_planning(self):
        self.inventories["left"] = [dict(self.page, parentId="10", status="draft")]
        actions = build_plan(self.ids, self.inventories, [])
        self.assertEqual(actions[0][0], "SKIP")
        self.assertIn("draft", actions[0][1])
