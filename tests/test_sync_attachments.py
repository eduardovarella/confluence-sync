"""Regression checks for attachment planning and checkpointing."""

from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from confluence_sync import download_attachment, upload_attachment
from sync_attachments import AttachmentDownloadError, DeferredAttachmentReview, apply_attachments, attachment_entry, compare_files
from sync_apply import ApplyError, read_state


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

    def test_failed_image_download_leaves_mapping_and_allows_pdf_upload(self):
        image, good_copy = file("1", "10"), file("2", "20")
        mapping = {"a": attachment_entry(image), "b": attachment_entry(good_copy)}
        broken = dict(image, version=2)
        pdf = dict(file("3", "10"), title="report.pdf")
        copy = dict(pdf, id="4", parentId="20")
        actions = compare_files("a", "b", [broken, pdf], [good_copy], [mapping], "10", "20")
        pair = {"mappings": [{"a": {"id": "10"}, "b": {"id": "20"}}],
                "attachments": [mapping], "lastSuccessfulSync": "previous"}
        state = {"pairs": {"test": pair}}
        downloads = Mock(side_effect=[AttachmentDownloadError("HTTP 400"), b"pdf"])
        upload = Mock(return_value=copy)
        errors = StringIO()
        with TemporaryDirectory() as tmp, redirect_stderr(errors):
            path = Path(tmp) / "state.json"
            with self.assertRaisesRegex(ApplyError, "Sync incomplete"):
                apply_attachments(path, state, pair, actions, Mock(side_effect=[[broken, pdf], [good_copy]]),
                                  downloads, upload)
            saved = read_state(path)["pairs"]["test"]
        upload.assert_called_once_with("b", "20", None, pdf, b"pdf")
        self.assertIn("image.png", errors.getvalue())
        self.assertIn("HTTP 400", errors.getvalue())
        self.assertEqual(saved["attachments"], [mapping, {"a": attachment_entry(pdf), "b": attachment_entry(copy)}])
        self.assertEqual(saved["lastSuccessfulSync"], "previous")
        self.assertNotIn("pending", saved)

    def test_zero_byte_update_is_deferred_and_other_attachment_is_copied(self):
        image, good_copy = file("1", "10"), file("2", "20")
        mapping = {"a": attachment_entry(image), "b": attachment_entry(good_copy)}
        broken = dict(image, version=2, size=0)
        pdf = dict(file("3", "10"), title="report.pdf")
        copy = dict(pdf, id="4", parentId="20")
        actions = compare_files("a", "b", [broken, pdf], [good_copy], [mapping], "10", "20")
        self.assertIsInstance(actions[0], DeferredAttachmentReview)
        self.assertIn("image.png", actions[0].description)
        self.assertIn("zero bytes", actions[0].description)
        pair = {"mappings": [{"a": {"id": "10"}, "b": {"id": "20"}}],
                "attachments": [mapping], "lastSuccessfulSync": "previous"}
        state = {"pairs": {"test": pair}}
        download, upload = Mock(return_value=b"pdf"), Mock(return_value=copy)
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            with self.assertRaisesRegex(ApplyError, "Sync incomplete.*need review"):
                apply_attachments(path, state, pair, actions, Mock(side_effect=[[broken, pdf], [good_copy]]),
                                  download, upload)
            saved = read_state(path)["pairs"]["test"]
        download.assert_called_once_with("a", pdf)
        upload.assert_called_once_with("b", "20", None, pdf, b"pdf")
        self.assertEqual(saved["attachments"], [mapping, {"a": attachment_entry(pdf), "b": attachment_entry(copy)}])
        self.assertEqual(saved["lastSuccessfulSync"], "previous")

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
