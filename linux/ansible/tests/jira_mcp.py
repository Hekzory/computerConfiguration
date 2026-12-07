"""Exercise the shipped stdio protocol, local setup and ambiguous Jira writes."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode, urlsplit
from urllib.request import urlopen
from urllib.error import HTTPError

import httpx2
from mcp import Client as McpClient, StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "roles/codex_corporate/files/jira-mcp"
sys.path.insert(0, str(RUNTIME))
import client
import server


class JiraFixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, data):
        blob = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def do_GET(self):
        path = urlsplit(self.path).path
        token = self.server.original_token if path.endswith("/comment/1") else self.server.token
        if self.headers.get("Authorization") != "Bearer " + token:
            return self.reply(401, {"errorMessages": ["Invalid token"]})
        if path.endswith("/comment"):
            self.server.read_started.set()
            if not self.server.read_continue.wait(10):
                return self.reply(503, {})
            return self.reply(200, {"comments": [{"id": "1"}]})
        if path.endswith("/comment/1"):
            return self.reply(200, {"id": "1", "renderedBody": "<p>ok</p>"})
        if path == "/jira/rest/api/2/myself":
            return self.reply(200, {"name": "tester"})
        if path == "/jira/rest/api/2/issue/TEST-1/transitions":
            return self.reply(200, {"transitions": [{"id": "3", "name": "Close", "fields": {
                "resolution": {"required": True, "allowedValues": [
                    {"id": "1", "name": "Done"}, {"id": "10000", "name": "Done"},
                ]},
            }}]})
        return self.reply(404, {})


class Protocol(unittest.IsolatedAsyncioTestCase):
    async def test_new_install_setup_rotation_and_catalog(self):
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as cleanup:
            directory = Path(tmp)
            ca, key = directory / "ca.pem", directory / "key.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                            "-keyout", str(key), "-out", str(ca), "-days", "1"],
                           check=True, capture_output=True)
            jira = ThreadingHTTPServer(("127.0.0.1", 0), JiraFixture)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(ca, key)
            jira.socket = tls.wrap_socket(jira.socket, server_side=True)
            jira.original_token = jira.token = "test-only"
            jira.read_started = threading.Event()
            jira.read_continue = threading.Event()
            threading.Thread(target=jira.serve_forever, daemon=True).start()
            cleanup.callback(jira.server_close)
            cleanup.callback(jira.shutdown)
            config = directory / "private/credentials"
            params = StdioServerParameters(command=sys.executable, args=[str(RUNTIME / "server.py")],
                                           env={"JIRA_CONFIG": str(config)})
            async with McpClient(params, mode="legacy") as legacy:
                self.assertEqual(legacy.protocol_version, "2025-11-25")
                self.assertFalse((await legacy.call_tool("check_markup", {"text": "ok"})).is_error)
            async with McpClient(params) as session:
                self.assertEqual(session.protocol_version, "2026-07-28")
                self.assertGreater((await session.list_tools()).ttl_ms, 0)
                tools = {t.name: t for t in (await session.list_tools()).tools}
                writes = {name for name, t in tools.items() if not t.annotations.read_only_hint}
                self.assertTrue(all(tools[name].input_schema["properties"]["preview"]["default"] for name in writes))
                self.assertEqual(writes, {"add_comment", "edit_comment", "create_issue", "edit_issue",
                                          "link_issues", "unlink_issues", "transition_issue", "assign_issue",
                                          "upload_attachment"})
                result = await session.call_tool("get_issue", {"issue": "TEST-1"})
                self.assertTrue(result.is_error)
                url = result.content[0].text.split()[-1]
                with urlopen(url, timeout=5) as form:
                    self.assertIn(b"type=password", form.read())
                fields = {"url": f"https://127.0.0.1:{jira.server_port}/jira", "ca": str(ca),
                          "token": "incorrect", "notes": "Local board conventions"}
                with self.assertRaises(HTTPError) as failed:
                    await asyncio.to_thread(urlopen, url, urlencode(fields).encode(), timeout=5)
                self.assertEqual(failed.exception.code, 400)
                failed.exception.close()
                self.assertFalse(config.exists())
                fields["token"] = jira.token
                with await asyncio.to_thread(urlopen, url, urlencode(fields).encode(), timeout=5):
                    pass
                self.assertEqual(config.stat().st_mode & 0o777, 0o600)
                self.assertEqual(config.with_name("workflow.md").read_text().strip(), fields["notes"])
                result = await session.call_tool("whoami", {})
                self.assertFalse(result.is_error)
                self.assertEqual(result.structured_content["name"], "tester")
                for resolution in ("10000", 10000):
                    preview = await session.call_tool("transition_issue", {
                        "issue": "TEST-1", "transition": "Close", "resolution": resolution,
                    })
                    self.assertFalse(preview.is_error)
                    self.assertEqual(preview.structured_content["payload"]["fields"]["resolution"], {"id": "10000"})
                pending = asyncio.create_task(session.call_tool("get_rendered", {"issue": "TEST-1", "comment_id": "last"}))
                self.assertTrue(await asyncio.to_thread(jira.read_started.wait, 5))
                result = await session.call_tool("connection_setup", {})
                url = result.structured_content["setup"]
                fields["token"] = jira.token = "rotated-test-only"
                fields["notes"] = "keep existing notes"
                with await asyncio.to_thread(urlopen, url, urlencode(fields).encode(), timeout=5):
                    pass
                self.assertFalse((await session.call_tool("whoami", {})).is_error)
                jira.read_continue.set()
                rendered = await pending
                self.assertFalse(rendered.is_error)
                self.assertEqual(rendered.structured_content["id"], "1")
                self.assertEqual(config.with_name("workflow.md").read_text().strip(), "Local board conventions")


class ReadResults(unittest.TestCase):
    def test_comment_page_and_embedded_comments_share_the_same_projection(self):
        author = {"name": "alice", "emailAddress": "unused@example.org"}
        comment = {"id": "8", "author": author, "updateAuthor": author, "body": "First\nline",
                   "created": "yesterday", "updated": "yesterday"}
        edited = {**comment, "id": "9", "updated": "today", "updateAuthor": {"name": "bob"},
                  "visibility": {"type": "role", "value": "Developers"}}
        page = {"startAt": 10, "maxResults": 2, "total": 35, "comments": [edited, comment]}
        with patch.object(server, "get", return_value=page) as get:
            result = server.list_comments("TEST-1", start_at=10, limit=2, newest_first=True)
            get.assert_called_once_with("/rest/api/2/issue/TEST-1/comment", startAt=10, maxResults=2, orderBy="-created")
        first = {"id": "8", "created": "yesterday", "body": "First\nline", "author": "alice"}
        self.assertEqual(result, {**page, "comments": [
            {**first, "id": "9", "updated": "today", "updateAuthor": "bob", "visibility": edited["visibility"]},
            first]})
        field = {"child": {"value": "option"}}
        issue = {"key": "TEST-1", "fields": {"comment": page, "assignee": None, "customfield_1": field},
                 "changelog": {"startAt": 0, "total": 5, "histories": [
                     {"id": "3", "author": author, "items": [{"field": "status", "from": "1", "to": "2"}]}]}}
        with patch.object(server, "client", return_value=Mock(base="https://jira.example")):
            summary = server.issue_result(issue, False)
        self.assertEqual(summary["fields"], {"comment": result, "assignee": None, "customfield_1": field})
        self.assertEqual(summary["changelog"]["histories"][0], {
            "id": "3", "author": "alice", "items": [{"field": "status", "from": "1", "to": "2"}]})
        self.assertIs(server.issue_result(issue, True), issue)
        self.assertEqual(issue["fields"]["comment"]["comments"][0], edited)

    def test_metadata_keeps_write_choices_and_raw_board_details(self):
        option = {"id": "7", "value": "Parent", "children": [{"id": "8", "value": "Child"}],
                  "disabled": False, "description": "Catalog metadata"}
        field = {"fieldId": "customfield_1", "required": True, "operations": ["set"],
                 "schema": {"type": "option"}, "allowedValues": [option]}
        c = Mock()
        c.metadata.return_value = {"values": [field], "isLast": True}
        with patch.object(server, "client", return_value=c):
            result = server.create_metadata("TEST", "2")
        summary = {k: v for k, v in field.items() if k != "allowedValues"}
        self.assertEqual(result, {"values": [{**summary, "allowedValueCount": 1}], "isLast": True})
        c.metadata.side_effect = [{"values": [{"fieldId": "other"}], "total": 2}, {"values": [field], "isLast": True}]
        with patch.object(server, "client", return_value=c):
            detailed = server.create_metadata("TEST", "2", field_id="customfield_1")
            self.assertEqual(c.metadata.call_args.kwargs["startAt"], 1)
        self.assertEqual(detailed["values"][0]["allowedValues"], [
            {k: v for k, v in option.items() if k != "description"}])
        choices = [{"id": "4", "name": "Fixed"}]
        row = {"id": "3", "name": "Close", "fields": {"resolution": {"required": True, "allowedValues": choices}}}
        with patch.object(server, "get", return_value={"transitions": [row]}):
            self.assertEqual(server.list_transitions("TEST-1")[0]["fields"]["resolution"]["allowedValueCount"], 1)
            applied = server.transition_issue("TEST-1", "Close", resolution="Fixed", preview=True)
            self.assertEqual(applied["payload"]["fields"]["resolution"], {"id": "4"})
        board = {"id": 3, "filter": {"id": "2"}, "estimation": {"field": {"fieldId": "customfield_1"}},
                 "columnConfig": {"columns": [{"name": "Open"}]}}
        with patch.object(server, "get", return_value=board):
            self.assertEqual(server.board_configuration(3), {k: v for k, v in board.items() if k != "columnConfig"})
            self.assertEqual(server.board_configuration(3, raw=True), board)

    def test_link_receipt_excludes_unrelated_links(self):
        blocks = {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"}
        link = {"id": "1", "type": "Blocks", "target": "TEST-2", "direction": "outward",
                "relation": "blocks", "fields": {"summary": "Unneeded in receipt"}}
        reverse_link = {**link, "id": "2", "direction": "inward", "relation": "is blocked by"}
        with patch.object(server, "list_links", return_value=[link, reverse_link]):
            receipt = server.link_receipts("TEST-1", [("test-2", blocks, "outward")])
        self.assertEqual(receipt, [{k: v for k, v in link.items() if k != "fields"}])


class Writes(unittest.TestCase):
    def jira_client(self):
        c = client.Client({"JIRA_URL": "https://jira.example", "JIRA_TOKEN": "fixture"})
        self.addCleanup(c.close)
        return c

    def test_ambiguous_write_is_sent_once(self):
        c = self.jira_client()
        c.sessions = [Mock(), Mock()]
        c.sessions[0].request.side_effect = httpx2.ReadTimeout("lost response")
        with self.assertRaisesRegex(client.JiraError, "outcome unknown"):
            c.request("POST", "/rest/api/2/issue", body={})
        c.sessions[0].request.side_effect = None
        c.sessions[0].request.return_value = httpx2.Response(502)
        with self.assertRaisesRegex(client.JiraHTTPError, "outcome unknown"):
            c.request("POST", "/rest/api/2/issue", body={})
        c.sessions[1].request.assert_not_called()

    def test_rate_limit_and_connect_failure_before_write(self):
        c = self.jira_client()
        c.retries = 1
        c.sessions = [Mock(), Mock()]
        c.sessions[0].request.side_effect = [httpx2.ConnectError("no IPv4"), httpx2.Response(201, json={"key": "T-1"})]
        c.sessions[1].request.return_value = httpx2.Response(429, headers={"Retry-After": "2"})
        now = [100.0]
        with (patch("client.time.monotonic", side_effect=lambda: now[-1]),
              patch("client.time.sleep", side_effect=lambda seconds: now.append(now[-1] + seconds)) as sleep):
            self.assertEqual(c.request("POST", "/rest/api/2/issue", body={}), {"key": "T-1"})
            sleep.assert_called_once_with(2)

    def test_created_comment_survives_failed_render(self):
        c = Mock()
        c.request.side_effect = [{"id": "123"}, client.JiraError("render failed")]
        with patch.object(server, "client", return_value=c):
            result = server.add_comment("TEST-1", "Hello", preview=False)
        self.assertEqual(result["comment_id"], "123")
        self.assertIn("verification_error", result)
        self.assertEqual([call.args[0] for call in c.request.call_args_list], ["POST", "GET"])

    def test_link_direction_preview_and_partial_creation(self):
        c = Mock(base="https://jira.example")
        t = {"name": "Blocks", "inward": "is blocked by", "outward": "blocks"}
        links = [server.Link(target="TEST-2", relation="is blocked by")]
        with (patch.object(server, "client", return_value=c),
              patch.object(server, "list_link_types", return_value=[t]),
              patch.object(server, "list_links", return_value=[]),
              patch.object(server, "inline_links_supported", return_value=True)):
            result = server.create_issue("TEST", "Update", links=links, preview=True)
            inline = result["payload"]["update"]["issuelinks"][0]["add"]
            self.assertEqual(inline["inwardIssue"], {"key": "TEST-2"})
            c.request.assert_not_called()
            with patch.object(server, "inline_links_supported", return_value=False):
                c.request.side_effect = [{"key": "TEST-1"}, client.JiraError("limit")]
                result = server.create_issue("TEST", "Update", links=links, preview=False)
                self.assertEqual(result["key"], "TEST-1")
                self.assertEqual(result["links"][0]["error"], "limit")
                self.assertIn("Expected links missing", result["verification_error"])
                link = c.request.call_args_list[1].kwargs["body"]
                self.assertEqual(link["inwardIssue"]["key"], "TEST-2")
                self.assertEqual(link["outwardIssue"]["key"], "TEST-1")

    def test_create_issue_verifies_reverse_symmetric_inline_link(self):
        c = Mock(base="https://jira.example")
        c.request.return_value = {"key": "TEST-1"}
        relates = {"name": "Relates", "inward": "relates to", "outward": "relates to"}
        link = {"id": "7", "type": relates, "inwardIssue": {"key": "TEST-2"}}
        with (patch.object(server, "client", return_value=c),
              patch.object(server, "list_link_types", return_value=[relates]),
              patch.object(server, "inline_links_supported", return_value=True),
              patch.object(server, "get", return_value={"fields": {"issuelinks": [link]}})):
            result = server.create_issue("TEST", "Update", preview=False,
                                         links=[server.Link(target="TEST-2", relation="relates to")])
        c.request.assert_called_once()
        inline = c.request.call_args.kwargs["body"]["update"]["issuelinks"][0]["add"]
        self.assertEqual(inline["outwardIssue"], {"key": "TEST-2"})
        self.assertEqual(result["verification"], [{"id": "7", "type": "Relates", "target": "TEST-2",
                                                   "direction": "inward", "relation": "relates to"}])

    def test_link_issues_reuses_reverse_symmetric_link(self):
        c = Mock()
        relates = {"name": "Relates", "inward": "relates to", "outward": "relates to"}
        reverse_link = {"id": "7", "type": relates, "inwardIssue": {"key": "TEST-2"}}
        linked_issue = {"fields": {"issuelinks": [reverse_link]}}
        with (patch.object(server, "client", return_value=c),
              patch.object(server, "list_link_types", return_value=[relates]),
              patch.object(server, "get", side_effect=[
                  {"fields": {"issuelinks": []}}, linked_issue, linked_issue,
              ])):
            created = server.link_issues("TEST-1", "relates to", "TEST-2", preview=False)
            self.assertTrue(created["created"])
            self.assertEqual(created["verification"][0]["id"], "7")
            existing = server.link_issues("TEST-1", "relates to", "TEST-2", preview=False)
            self.assertTrue(existing["exists"])
        c.request.assert_called_once()

    def test_transition_accepts_resolution_ids_and_rejects_ambiguous_names(self):
        c = Mock()
        choices = [{"name": "Done", "id": "1"}, {"name": "Done", "id": "10000"}]
        transitions = [{"name": "Close", "id": "3", "fields": {"resolution": {
            "required": True, "allowedValues": choices}}}]
        with (patch.object(server, "client", return_value=c),
              patch.object(server, "get", return_value={"transitions": transitions})):
            for ambiguous in ("Done", "DONE"):
                with self.subTest(resolution=ambiguous):
                    with self.assertRaisesRegex(client.JiraError, r"Ambiguous resolution.*Done \(1\), Done \(10000\)"):
                        server.transition_issue("TEST-1", "Close", resolution=ambiguous, preview=False)
            with self.assertRaisesRegex(client.JiraError, r"Allowed resolutions: Done \(1\), Done \(10000\)"):
                server.transition_issue("TEST-1", "Close", resolution="99999", preview=False)
            preview = server.transition_issue("TEST-1", "Close", resolution="10000")
            body = {"transition": {"id": "3"}, "fields": {"resolution": {"id": "10000"}}}
            self.assertEqual(preview["payload"], body)
            c.request.assert_not_called()
            server.transition_issue("TEST-1", "Close", resolution=10000, preview=False)
            c.request.assert_called_once_with("POST", "/rest/api/2/issue/TEST-1/transitions", body=body)

    def test_resolution_validation_and_lint(self):
        choices = [{"name": "Fixed", "id": "1"}, {"name": "FIXED", "id": "2"}]
        transitions = [{"name": "Close", "id": "3", "fields": {"resolution": {
            "required": True, "allowedValues": choices}}}]
        with patch.object(server, "list_transitions", return_value=transitions):
            with self.assertRaisesRegex(client.JiraError, "Allowed resolutions"):
                server.transition_issue("TEST-1", "3")
            result = server.transition_issue("TEST-1", "close", resolution="FIXED", preview=True)
            self.assertEqual(result["payload"]["fields"]["resolution"]["id"], "2")
        self.assertTrue(server.check_markup("metric{label}")["warnings"])
        with self.assertRaisesRegex(client.JiraError, "wiki markup"):
            server.add_comment("TEST-1", "metric{label}", preview=False)

    def test_scoped_history_paging_and_partial_dc_history(self):
        rows = [{"items": [{"field": f}]} for f in ("status", "priority", "priority")]
        c = Mock(expanded_history_until=0)
        c.request.side_effect = [client.JiraHTTPError(404, "missing"), {"changelog": {"histories": rows, "total": 6}}]
        with patch.object(server, "client", return_value=c):
            result = server.list_changes("TEST-1", field="priority", limit=2)
        self.assertEqual(len(result["histories"]), 1)
        self.assertTrue(result["source_truncated"])
        self.assertEqual(result["next_start"], 2)

    def test_changelog_only_remembers_a_verified_missing_route(self):
        c = self.jira_client()
        c.sessions = [Mock()]
        path = "/rest/api/2/issue/TEST-1/changelog"
        unknown_route = httpx2.Response(404, json={"message": "null for uri: " + c.base + path + "?startAt=0&maxResults=50"})
        inaccessible = httpx2.Response(404, json={"errorMessages": ["Issue Does Not Exist"]})
        expanded = httpx2.Response(200, json={"changelog": {"total": 0, "histories": []}})
        standalone = httpx2.Response(200, json={"total": 0, "values": []})
        send = c.sessions[0].request
        send.side_effect = [unknown_route, inaccessible, inaccessible, expanded, unknown_route, expanded,
                            expanded, standalone]
        with patch.object(server, "client", return_value=c):
            with self.assertRaises(client.JiraHTTPError):
                server.list_changes("TEST-1")
            server.list_changes("TEST-1")
            self.assertEqual(c.expanded_history_until, 0)
            server.list_changes("TEST-1")
            server.list_changes("TEST-2")
            self.assertTrue(send.call_args.args[1].endswith("/TEST-2"))
            c.expanded_history_until = 0
            server.list_changes("TEST-2")
            self.assertTrue(send.call_args.args[1].endswith("/TEST-2/changelog"))

    def test_metadata_shares_reads_and_drops_expired_or_invalidated_pages(self):
        c = self.jira_client()
        started, release = threading.Event(), threading.Event()
        path = "/rest/api/2/issue/TEST-1/editmeta"
        def fetch(method, url, **kwargs):
            if method == "PUT":
                return httpx2.Response(204)
            started.set()
            self.assertTrue(release.wait(5))
            return httpx2.Response(200, json={"fields": {"revision": send.call_count}})
        c.sessions = [Mock()]
        send = c.sessions[0].request
        send.side_effect = fetch
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(c.metadata, path)
            self.assertTrue(started.wait(5))
            second = pool.submit(c.metadata, path)
            release.set()
            self.assertEqual(first.result(), second.result())
        self.assertEqual(send.call_count, 1)
        c.request("PUT", "/rest/api/2/issue/TEST-1", body={"fields": {}})
        self.assertEqual(c.metadata(path)["fields"]["revision"], 3)
        with patch("client.time.monotonic", return_value=float("inf")):
            self.assertEqual(c.metadata(path)["fields"]["revision"], 4)
        # A read already running when a write finishes cannot repopulate the cache.
        release.clear()
        started.clear()
        with ThreadPoolExecutor(1) as pool:
            old = pool.submit(c.metadata, path, startAt=0)
            self.assertTrue(started.wait(5))
            c.request("PUT", "/rest/api/2/issue/TEST-1", body={"fields": {}})
            release.set()
            old.result()
        self.assertEqual(c.metadata(path, startAt=0)["fields"]["revision"], 7)

    def test_concurrent_uploads_submit_once(self):
        data = b"report"
        item = {"id": "1", "filename": "report.txt", "size": len(data), "content": "https://jira.example/file"}
        items = []
        c = Mock()
        c.attachment_bytes.side_effect = lambda url: iter([data])
        uploading, contended = threading.Event(), threading.Event()
        flock = server.fcntl.flock
        def lock(fd, operation):
            if uploading.is_set():
                contended.set()
            return flock(fd, operation)
        def post(*args, **kwargs):
            uploading.set()
            self.assertTrue(contended.wait(5))
            items.append(item)
            return items
        c.request.side_effect = post
        with (tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)),
              patch.object(server.fcntl, "flock", side_effect=lock),
              patch.object(server, "client", return_value=c),
              patch.object(server, "list_attachments", side_effect=lambda issue: items.copy()),
              ThreadPoolExecutor(2) as pool):
            directory = Path(tmp) / ".local/share/jira-mcp/attachments"
            directory.mkdir(parents=True)
            (directory / item["filename"]).write_bytes(data)
            first = pool.submit(server.upload_attachment, "TEST-1", item["filename"], preview=False)
            self.assertTrue(uploading.wait(5))
            second = pool.submit(server.upload_attachment, "TEST-1", item["filename"], preview=False)
            self.assertTrue(first.result()["created"])
            self.assertTrue(second.result()["existing"])
            c.request.assert_called_once()

    def test_attachment_identity_deduplication_and_readback(self):
        data = b"report"
        digest = hashlib.sha256(data).hexdigest()
        item = {"filename": "report.html", "size": len(data), "id": "1", "content": "https://jira.example/file"}
        c = Mock()
        c.attachment_bytes.side_effect = lambda url: iter([data])
        with (tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)),
              patch.object(server, "client", return_value=c), patch.object(server, "list_attachments") as attachments):
            staging = Path(tmp) / ".local/share/jira-mcp/attachments"
            staging.mkdir(parents=True)
            (staging / item["filename"]).write_bytes(data)
            attachments.return_value = [item]
            self.assertTrue(server.upload_attachment("TEST-1", item["filename"])["existing"])
            c.request.assert_not_called()
            attachments.return_value = []
            preview = server.upload_attachment("TEST-1", item["filename"], preview=True)
            self.assertEqual(preview["sha256"], digest)
            with self.assertRaisesRegex(client.JiraError, "changed"):
                server.upload_attachment("TEST-1", item["filename"], expected_sha256="00")
            c.request.return_value = [item]
            result = server.upload_attachment("TEST-1", item["filename"], expected_sha256=digest, preview=False)
            self.assertTrue(result["verification"]["sha256_matches"])

    def test_attachment_read_after_rate_limit(self):
        c = self.jira_client()
        c.retries = 1
        handler = Mock(side_effect=[httpx2.Response(429, headers={"Retry-After": "2"}),
                                    httpx2.Response(200, content=b"report"),
                                    httpx2.Response(429, headers={"Retry-After": "120"})])
        now = [100.0]
        with (httpx2.Client(transport=httpx2.MockTransport(handler)) as session,
              patch("client.time.monotonic", side_effect=lambda: now[-1]),
              patch("client.time.sleep", side_effect=lambda seconds: now.append(now[-1] + seconds)) as sleep):
            c.sessions = [session]
            self.assertEqual(b"".join(c.attachment_bytes(c.base + "/file")), b"report")
            with self.assertRaisesRegex(client.JiraError, "Retry after 120s"):
                list(c.attachment_bytes(c.base + "/file"))
            with self.assertRaisesRegex(client.JiraError, "Retry after 120s"):
                c.request("GET", "/another")
            self.assertEqual(handler.call_count, 3)
            sleep.assert_called_once_with(2)


if __name__ == "__main__":
    unittest.main()
