"""Regression checks for Confluence storage link rewriting."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from sync_apply import apply_changes
from sync_links import plan_links, rewrite_storage
from sync_plan import build_plan


SOURCE = "https://source.atlassian.net"
TARGET = "https://target.atlassian.net"


class LinkTests(unittest.TestCase):
    def test_existing_mapping_preserves_anchor_external_url_and_cdata(self):
        body = (
            '<a href="/wiki/spaces/SRC/pages/101/Old#section">jump</a>'
            '<ac:link ac:anchor="part"><ri:page ri:content-title="Old" /></ac:link>'
            '<a href="https://other.atlassian.net/wiki/pages/101">external</a>'
            '<![CDATA[<ri:page ri:content-title="Old" />]]>'
        )
        output, unresolved = rewrite_storage(
            body, SOURCE, "SRC", TARGET, "DST", {"101": ("101", "Old", "501", 'New & "Title"')},
        )
        self.assertIn(f'{TARGET}/wiki/pages/viewpage.action?pageId=501#section', output)
        self.assertIn('ri:content-title="New &amp; &quot;Title&quot;" ri:space-key="DST"', output)
        self.assertIn('ac:anchor="part"', output)
        self.assertIn('href="https://other.atlassian.net/wiki/pages/101"', output)
        self.assertIn('<![CDATA[<ri:page ri:content-title="Old" />]]>', output)
        self.assertEqual(unresolved, [])

    def test_unmatched_and_cross_space_page_references_are_reported(self):
        body = ('<ri:page ri:content-title="Old" ri:space-key="OTHER"/>'
                '<a href="/wiki/pages/viewpage.action?pageId=999">missing</a>')
        output, unresolved = rewrite_storage(
            body, SOURCE, "SRC", TARGET, "DST", {"101": ("101", "Old", "501", "New")},
        )
        self.assertEqual(output, body)
        self.assertEqual(unresolved, ["URL /wiki/pages/viewpage.action?pageId=999", "page OTHER/Old"])

    def test_first_apply_writes_links_in_both_new_pages(self):
        roots = {"a": "10", "b": "20"}
        folders = {"a": {"id": "10", "spaceId": "100"}, "b": {"id": "20", "spaceId": "200"}}
        pages = [
            {"id": "11", "title": "First", "type": "page", "parentId": "10"},
            {"id": "12", "title": "Second page", "type": "page", "parentId": "10"},
        ]
        inventories = {"a": pages, "b": []}
        first = '<a href="/wiki/spaces/SRC/pages/12/Second#intro">second</a>'
        second = '<ac:link><ri:page ri:content-title="First" ri:content-id="11"/></ac:link>'
        responses = {
            ("a", "spaces/100"): {"key": "SRC"},
            ("b", "spaces/200"): {"key": "DST"},
            ("b", "folders/20"): {"spaceId": "200", "status": "current"},
        }
        for page, body in zip(pages, (first, second)):
            responses["a", "pages/" + page["id"]] = dict(
                page, status="current", version={"number": 1},
                body={"storage": {"value": body}},
            )

        def read(tenant, route, **kwargs):
            return responses[tenant, route]

        writes = []

        def write(tenant, method, route, payload):
            self.assertEqual((tenant, method, route), ("b", "POST", "pages"))
            writes.append(payload["body"]["value"])
            return {"id": str(70 + len(writes)), "version": {"number": 1}}

        actions = build_plan(roots, inventories, [])
        bodies, notes = plan_links({"a": SOURCE, "b": TARGET}, folders, inventories, [], actions, read)
        self.assertEqual(len(notes), 2)
        pair = {"mappings": []}
        with TemporaryDirectory() as temp:
            apply_changes(Path(temp) / "state.json", {"pairs": {"test": pair}}, pair,
                          folders, inventories, actions, read, write, page_bodies=bodies)
        self.assertIn(f"{TARGET}/wiki/display/DST/Second%20page#intro", writes[0])
        self.assertIn('<ri:page ri:content-title="First" ri:space-key="DST"/>', writes[1])
