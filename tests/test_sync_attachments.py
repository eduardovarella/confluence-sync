"""Regression checks for attachment planning and checkpointing."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from confluence_sync import download_attachment, upload_attachment
from sync_attachments import apply_attachments, attachment_entry, compare_files
from sync_apply import read_state


def file(item_id, page, version=1):
    return {"id": item_id, "parentId": page, "title": "image.png", "version": version, "size": 3}


class AttachmentTests(unittest.TestCase):
    def test_plan_create_collision_reverse_update_and_unchanged(self):
        left, right = file("1", "10"), file("2", "20")
        mapping = {"a": attachment_entry(left), "b": attachment_entry(right)}
        self.assertEqual(compare_files("a", "b", [left], [], [], "10", "20")[0][0], "CREATE")
        self.assertEqual(compare_files("a", "b", [left], [right], [], "10", "20")[0][0], "REVIEW")
        self.assertEqual(compare_files("a", "b", [left], [right], [mapping], "10", "20")[0][0], "SKIP")
        changed = dict(right, version=2)
        action, = compare_files("a", "b", [left], [changed], [mapping], "10", "20")
        self.assertEqual((action.action, action.source, action.target), ("UPDATE", "b", "a"))
        self.assertEqual(compare_files("a", "b", [dict(left, version=2)], [changed],
                                       [mapping], "10", "20")[0][0], "REVIEW")

    def test_apply_checkpoints_upload_to_newly_mapped_page(self):
        source, target = file("1", "10"), file("2", "20")
        actions = compare_files("a", "b", [source], [], [], "10", None)
        pair = {"mappings": [{"a": {"id": "10"}, "b": {"id": "20"}}]}
        state = {"pairs": {"test": pair}}
        list_files = Mock(side_effect=[[source], []])
        upload = Mock(return_value=target)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            apply_attachments(path, state, pair, actions, list_files, Mock(return_value=b"png"), upload)
            saved = read_state(path)["pairs"]["test"]
        upload.assert_called_once_with("b", "20", None, source, b"png")
        self.assertEqual(saved["attachments"], [{"a": attachment_entry(source), "b": attachment_entry(target)}])
        self.assertNotIn("pending", saved)

    def test_download_redirect_uses_separate_unauthenticated_session(self):
        tenant = Mock()
        tenant.get.return_value = Mock(
            is_redirect=True, url="https://example.atlassian.net/wiki/download",
            headers={"Location": "https://media.atlassian.com/file"},
        )
        with patch("confluence_sync.requests.Session") as session:
            media = session.return_value.__enter__.return_value
            media.get.return_value = Mock(is_redirect=False, status_code=200, content=b"png")
            self.assertEqual(download_attachment(tenant, "https://example.atlassian.net", file("1", "10")), b"png")
            media.get.assert_called_once_with("https://media.atlassian.com/file", timeout=90, allow_redirects=False)
        self.assertEqual(tenant.get.call_count, 1)

    def test_upload_uses_create_and_update_by_id_endpoints(self):
        for target in (None, "2"):
            with self.subTest(target=target), patch("confluence_sync.write_json") as request:
                row = {"id": "att2", "title": "image.png", "version": {"number": 2 if target else 1}}
                request.return_value = row if target else {"results": [row]}
                result = upload_attachment(Mock(), "https://example.atlassian.net", "20", target, file("1", "10"), b"png")
                self.assertEqual(result["id"], "2")
                self.assertEqual(request.call_args.args[1], "POST")
                self.assertTrue(request.call_args.args[2].endswith("/2/data" if target else "/attachment"))
                self.assertEqual(request.call_args.kwargs["files"], {"file": ("image.png", b"png")})
