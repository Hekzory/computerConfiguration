"""Exercise the shipped VictoriaMetrics catalog, budgets and local jq workflow."""

from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from mcp import Client as McpClient, StdioServerParameters

RUNTIME = Path(__file__).resolve().parents[1] / "roles/codex_corporate/files/victoriametrics-mcp"
sys.path.insert(0, str(RUNTIME))
import client
import views
from results import write_result


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        args = parse_qs(url.query)
        self.server.requests.append((url.path, args))
        route = url.path.split("/api/v1/", 1)[-1]
        query = args.get("query", [""])[0]
        status, headers = 200, {}
        data = None
        partial = False
        if route == "query":
            if query == "redirect":
                status, headers = 302, {"Location": "/redirect-target"}
            elif query == "bad":
                status = 422
            elif query == "empty":
                data = {"resultType": "vector", "result": []}
            else:
                data = {"resultType": "vector", "result": [{"metric": {"service": "sample"}, "value": [60, "0"]}]}
                partial = query == "partial"
        elif route == "query_range":
            values = ([[i * 60, "0.123456789012345"] for i in range(241)] if query == "long" else
                      [[0, "NaN"], [60, "7"], [120, "1"], [180, "7"], [240, "+Inf"]])
            data = {"resultType": "matrix", "result": [{"metric": {"service": "sample"}, "values": values}]}
        elif route == "labels":
            data = ["job", "service"]
        elif route == "label/job/values":
            data = ["first", "second", "third"]
        elif route == "series":
            data = [{"__name__": "up", "job": "first"}]
        else:
            status = 404
        body = json.dumps({"status": "success" if status == 200 else "error", "isPartial": partial, "data": data}).encode()
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Protocol(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_scoped_reads_and_jq(self):
        with ExitStack() as cleanup:
            directory = Path(cleanup.enter_context(tempfile.TemporaryDirectory()))
            fixture = http_fixture(cleanup)
            config = setup_config(directory, fixture)
            files = directory / "results"
            files.mkdir(mode=0o700)
            expired = files / ("metrics-" + "a" * 32 + ".json")
            expired.write_text("{}")
            old = time.time() - 4 * 86400
            os.utime(expired, (old, old))
            params = StdioServerParameters(command=sys.executable, args=[str(RUNTIME / "server.py")],
                                           env={"VICTORIAMETRICS_CONFIG": str(config),
                                                "VICTORIAMETRICS_RESULT_DIR": str(files)})
            scope = {"cloud_namespace": "demo", "cloud_service": "service"}
            instant = {"query": "count(up)", "scope": scope}
            async with McpClient(params, mode="legacy") as session:
                self.assertEqual(session.protocol_version, "2025-11-25")
                self.assertFalse((await session.call_tool("query", instant)).is_error)
                self.assertFalse(expired.exists())
            async with McpClient(params) as session:
                self.assertEqual(session.protocol_version, "2026-07-28")
                catalog = await session.list_tools()
                self.assertEqual({tool.name for tool in catalog.tools},
                                 {"query", "query_range", "labels", "label_values", "series"})
                self.assertTrue(all(tool.annotations.read_only_hint for tool in catalog.tools))

                async def read(tool, args):
                    reply = await session.call_tool(tool, args)
                    self.assertFalse(reply.is_error, reply.content)
                    return reply.structured_content

                zero = await read("query", {**instant, "profile": "second", "time": 60})
                empty = await read("query", {**instant, "query": "empty"})
                partial = await read("query", {**instant, "query": "partial"})
                self.assertEqual(zero["data"]["result"][0]["value"][1], "0")
                self.assertEqual(empty["data"]["result"], [])
                self.assertTrue(partial["isPartial"])

                span = {"start": "1970-01-01T00:00:00Z", "end": 240, "step_seconds": 60}
                summary = await read("query_range", {**instant, **span})
                self.assertEqual(summary["data"]["result"][0]["summary"], {
                    "points": 5, "finite_points": 3, "first": [0, "NaN"], "last": [240, "+Inf"],
                    "min": [120, "1"], "max": [180, "7"],
                })
                receipt = await read("query_range", {**instant, **span, "end": 14400,
                                                    "query": "long", "view": "points"})
                path = Path(receipt["file"])
                self.assertEqual(path.parent, files)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(files.stat().st_mode), 0o700)
                self.assertEqual(receipt["bytes"], path.stat().st_size)
                if jq := shutil.which("jq"):
                    output = subprocess.check_output(
                        [jq, "-r", ".data.result[0].values | length", path], text=True, timeout=5,
                    )
                    self.assertEqual(output.strip(), "241")
                else:
                    self.fail("Install jq in the test environment to exercise the local file workflow.")
                short = await read("query", {**instant, "delivery": "file"})
                self.assertNotEqual(short["file"], str(path))
                self.assertEqual(json.loads(Path(short["file"]).read_text()), {
                    "status": "success", "isPartial": False, "data": {
                        "resultType": "vector", "result": [{"metric": {"service": "sample"}, "value": [60, "0"]}],
                    },
                })

                match = ["up", '{__name__="another_metric"}']
                options = {"scope": scope, "match": match, "start": 0, "end": 60}
                names = await read("labels", options)
                values = await read("label_values", {**options, "label": "job", "limit": 2})
                series = await read("series", options)
                self.assertEqual(names["data"], ["job", "service"])
                self.assertEqual(values["data"], ["first", "second"])
                self.assertTrue(values["limit_reached"])
                self.assertEqual(series["data"], [{"__name__": "up", "job": "first"}])

                calls = len(fixture.requests)
                for tool, args in [
                    ("query", {**instant, "scope": {"cloud_dc": "a"}}),
                    ("query", {**instant, "profile": "unknown"}),
                    ("query", {**instant, "time": "2026-11-30T11:00:00"}),
                    ("query_range", {**instant, **span, "step_seconds": 1, "end": 86400}),
                    ("query_range", {**instant, **span, "end": 0, "start": 60}),
                    ("query_range", {**instant, **span, "start": 0, "end": 32 * 86400}),
                    ("series", {**options, "match": []}),
                    ("label_values", {**options, "label": "../write"}),
                ]:
                    with self.subTest(tool=tool, args=args):
                        self.assertTrue((await session.call_tool(tool, args)).is_error)
                self.assertEqual(len(fixture.requests), calls)
                self.assertTrue((await session.call_tool("query_range",
                                {**instant, **span, "query": "long", "end": 14400,
                                 "view": "points", "delivery": "inline"})).is_error)
                for query in ["bad", "redirect"]:
                    self.assertTrue((await session.call_tool("query", {**instant, "query": query})).is_error)

            self.assertTrue(path.is_file())
            selector = ['{cloud_namespace="demo",cloud_service="service"}']
            self.assertTrue(all(args["extra_filters[]"] == selector for _, args in fixture.requests))
            self.assertFalse(any(path == "/redirect-target" for path, _ in fixture.requests))
            self.assertIn("/select/1:2/prometheus/api/v1/query", [route for route, _ in fixture.requests])
            self.assertTrue(all(args.get("timeout") == ["8s"] for path, args in fixture.requests
                                if path.endswith(("/query", "/query_range"))))
            for path, args in fixture.requests:
                if path.endswith(("/labels", "/label/job/values", "/series")):
                    self.assertEqual(args["match[]"], match)
                    self.assertEqual(args["start"], ["1970-01-01T00:00:00+00:00"])
                    self.assertEqual(args["end"], ["1970-01-01T00:01:00+00:00"])
                    self.assertEqual(args["limit"], ["3"] if "/label/" in path else ["51"])


class LocalPolicy(unittest.TestCase):
    def test_bounded_response_and_private_results(self):
        with ExitStack() as cleanup:
            directory = Path(cleanup.enter_context(tempfile.TemporaryDirectory()))
            fixture = http_fixture(cleanup)
            config = setup_config(directory, fixture)
            cleanup.enter_context(patch.dict(os.environ, {"VICTORIAMETRICS_CONFIG": str(config)}))
            cleanup.enter_context(patch.object(client, "MAX_RESPONSE_BYTES", 10))
            vm = client.Client()
            cleanup.callback(vm.close)
            with self.assertRaisesRegex(client.MetricsError, "exceeds"):
                vm.get("query", profile=None, scope={"cloud_namespace": "demo"}, params=[])
            items = [{"metric": {}, "values": []}] * (client.MAX_SERIES + 1)
            with self.assertRaisesRegex(client.MetricsError, "500 series"):
                views.query_result({"data": {"resultType": "matrix", "result": items}})
            public = directory / "shared"
            public.mkdir()
            public.chmod(0o755)
            with patch.dict(os.environ, {"VICTORIAMETRICS_RESULT_DIR": str(public)}):
                with self.assertRaisesRegex(client.MetricsError, "private"):
                    views.deliver({"status": "success"}, "file")
                self.assertEqual(list(public.iterdir()), [])

    def test_cache_expires_only_old_mcp_files(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"VICTORIAMETRICS_RESULT_DIR": temp}):
            root = Path(temp)
            expired = write_result(b'{"id":1}')
            fresh = write_result(b'{"id":2}')
            pending = root / ".pending-abcdef12.json"
            unrelated = root / "notes.json"
            pending.write_text("incomplete")
            unrelated.write_text("{}")
            old = time.time() - 4 * 86400
            for path in (expired, pending, unrelated):
                os.utime(path, (old, old))
            new = write_result(b'{"id":3}')
            self.assertFalse(expired.exists())
            self.assertFalse(pending.exists())
            self.assertTrue(unrelated.exists())
            self.assertEqual(fresh.read_bytes(), b'{"id":2}')
            self.assertEqual(new.read_bytes(), b'{"id":3}')

    def test_profile_origin_and_scope_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / "config.toml"
            with patch.dict(os.environ, {"VICTORIAMETRICS_CONFIG": str(config)}):
                with self.assertRaisesRegex(client.MetricsError, "Set up local"):
                    client.profile_url(None)
                for value in ["file:///tmp", "http://user:token@example.test",
                              "http://example.test/custom", "http://example.test:bad", "http://example.test?query=x"]:
                    with self.subTest(value=value):
                        config.write_text(f"[profiles.test]\nurl = {json.dumps(value)}\n")
                        with self.assertRaises(client.MetricsError):
                            client.profile_url(None)
            self.assertEqual(client.scope_selector({"cloud_service": 'service"other'}),
                             r'{cloud_service="service\"other"}')
            with self.assertRaises(client.MetricsError):
                client.scope_selector({"cloud_service": "bad\nvalue"})


def http_fixture(cleanup):
    fixture = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    fixture.requests = []
    worker = threading.Thread(target=fixture.serve_forever, daemon=True)
    worker.start()
    cleanup.callback(worker.join)
    cleanup.callback(fixture.server_close)
    cleanup.callback(fixture.shutdown)
    return fixture


def setup_config(directory, fixture):
    file = directory / "vm.toml"
    url = f"http://127.0.0.1:{fixture.server_port}"
    file.write_text(f'default_profile = "local"\n[profiles.local]\nurl = "{url}"\n'
                    f'[profiles.second]\nurl = "{url}"\ntenant = "1:2"\n')
    return file


if __name__ == "__main__":
    unittest.main()
