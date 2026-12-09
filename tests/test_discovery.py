"""Regression checks for discovering nested Confluence content."""

import unittest
from unittest.mock import patch

from confluence_sync import walk_children


class DiscoveryTests(unittest.TestCase):
    def test_paginates_and_visits_children_below_nested_pages(self):
        def child(item_id, kind="page"):
            return {"id": item_id, "type": kind, "status": "current"}

        pages = {
            ("folders/1", None): {
                "results": [child("2", "folder")],
                "_links": {"next": "?cursor=next"},
            },
            ("folders/1", "next"): {"results": [child("5")]},
            ("folders/2", None): {"results": [child("3")]},
            ("pages/3", None): {"results": [child("4")]},
            ("pages/4", None): {"results": []},
            ("pages/5", None): {"results": []},
        }
        api = "https://example.atlassian.net/wiki/api/v2"

        def get_json(session, url, params):
            route = url.removeprefix(f"{api}/").removesuffix("/direct-children")
            return pages[route, params.get("cursor")]

        with patch("confluence_sync.get_json", side_effect=get_json):
            items = list(walk_children(object(), api, "1"))

        self.assertEqual(
            [(item["id"], item["parentId"], item["depth"]) for item in items],
            [("2", "1", 1), ("3", "2", 2), ("4", "3", 3), ("5", "1", 1)],
        )
