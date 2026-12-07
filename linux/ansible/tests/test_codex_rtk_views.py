"""Conservation checks for every default RTK view and its child process boundary."""

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

FILES = Path(__file__).resolve().parents[1] / "roles/codex/files"
sys.path.insert(0, str(FILES))
import rtk_views as views


def restore_prefix_blocks(output):
    lines = iter(output.decode().split("\n")[:-1])
    if next(lines) != "Shared prefixes, then original line suffixes:":
        raise ValueError("Missing prefix header")
    original = []
    for header in lines:
        prefix, count = header.rsplit(" × ", 1)
        original.extend(json.loads(prefix) + next(lines) + "\n" for _ in range(int(count)))
    return "".join(original).encode()


class Formats(unittest.TestCase):
    def assert_reversible(self, original, compact, restored):
        self.assertLess(len(compact), len(original))
        self.assertEqual(restored, original)

    def test_rg_file_list_preserves_order_duplicates_and_filename_bytes(self):
        prefix = b"src/project/module/long_directory/"
        original = b"".join(prefix + suffix + b"\n" for suffix in (
            b"two  spaces.rs", "unicode-ø".encode(), b"name:with:a:colon", b"two  spaces.rs",
        ))
        compact = views.path_prefix(original, prefix)
        header, _, rows = compact.partition(b"\n")
        self.assertEqual(header, b"Prefix on every following line: " + prefix)
        restored = b"".join(prefix + line + b"\n" for line in rows[:-1].split(b"\n"))
        self.assert_reversible(original, compact, restored)

    def test_search_and_find_keep_every_row_including_long_matches(self):
        root = b"work/project/modules/generated/vendor/component/long_path_for_search/"
        payload = b"   result :  " + b"exact matching content "*25 + b"last   words"
        search = (root + b"first.txt:4:" + payload + b"\n"
                  + root + b"second.txt:84:no trailing space\n") * 7
        listed = search.replace(b":4:" + payload, b"").replace(b":84:no trailing space", b"")
        for raw in (search, listed):
            with self.subTest(matches=raw is search):
                compact = views.path_prefix(raw, root)
                rows = compact.partition(b"\n")[2][:-1].split(b"\n")
                restored = b"".join(root + row + b"\n" for row in rows)
                self.assert_reversible(raw, compact, restored)
        for raw in (search+b"unmatched\n", search+b"invalid\xff\n", search[:-1],
                    search+root+b"\x1b[0m\n", search+root+b"CRLF\r\n"):
            self.assertEqual(views.path_prefix(raw, root), raw)

    def test_git_paths_roundtrip_preserves_native_quoting_and_directory_order(self):
        base = b"project/modules/deep/repeated/"
        original = (
            base + b"one.rs\n" + base + b"two with  spaces.rs\n" + b"root\n"
            + b'"project/modules/deep/repeated/quoted\\nnew-line"\n'
            + (base + "unicode-é.rs\n".encode() + base + b"duplicate\n") * 8
        )
        compact = views.git_paths(original)
        _, *lines = compact.split(b"\n")[:-1]
        directory = b""
        restored = bytearray()
        for row in lines:
            if row.startswith(b"\t"):
                restored.extend(directory + row[1:] + b"\n")
            elif row.startswith(b'"'):
                restored.extend(row + b"\n")
            else:
                directory = b"" if row == b"." else row
        self.assert_reversible(original, compact, restored)
        for raw in (b"\xff\n", b"a\x00b\n", b"short.txt\n", original[:-1]):
            self.assertEqual(views.git_paths(raw), raw)

    def test_git_status_keeps_rebase_instructions_and_non_utf8_paths(self):
        kept = (
            b"interactive rebase in progress; onto 0123456\n"
            b"  (use \"git rebase --continue\" once conflicts are resolved)\n"
            b"\tmodified:   HEAD detached at phantom-\xff.txt\n"
            b"\tmodified:   submodule (new commits, modified content)\n"
        )
        advice = b'  (use "git restore <file>..." to discard changes in working directory)\n'
        self.assertEqual(views.git_status(advice + kept + advice + b"\n"), kept + b"\n")
        self.assertEqual(views.git_status(advice[:-1]), advice[:-1])
        self.assertEqual(views.git_status(advice.replace(b"\n", b"\r\n")), advice.replace(b"\n", b"\r\n"))

    def test_gh_checks_keeps_all_names_outcomes_urls_and_empty_fields(self):
        prefix = b"https://github.example.org/org/project/actions/runs/123/job/"
        rows = [b"job pass " + str(i).encode() + b"\tpass\t5s\t" + prefix + str(i).encode() + b"\t"
                for i in range(10)]
        rows.extend((b"job omitted by condition\tskipping\t0\t\t",
                     b"job cached\tpass\t0\t" + prefix + b"52\tcache hit"))
        original = b"\n".join(rows) + b"\n"
        compact = views.gh_checks(original)
        header, *encoded = compact[:-1].split(b"\n")
        common = json.loads(header.split(b": ", 1)[1]).encode()
        restored = []
        for line in encoded:
            cells = line.split(b"\t")
            if cells[3].startswith(b"@/"):
                cells[3] = common + cells[3][2:]
            restored.append(b"\t".join(cells) + b"\n")
        self.assert_reversible(original, compact, b"".join(restored))
        unknown = original + b"name\tunknown-state\t\t\n"
        self.assertEqual(views.gh_checks(unknown), unknown)

    def test_gh_logs_keep_assertions_and_step_order(self):
        job = b"Build Linux target / fixture\t"
        first, second = job + b"fetch source\t", job + b"test integration matrix\t"
        lines = (first + b"2026-03-01T04:05:06Z  Downloaded\n") * 7
        lines += (second + b"2026-03-01T04:05:07Z AssertionError: 5 != 4\ttrace tail\n") * 7
        lines += first + b"2026-03-01T04:05:08Z finishing\n"
        compact = views.gh_log(lines)
        self.assert_reversible(lines, compact, restore_prefix_blocks(compact))
        self.assertEqual(views.gh_log(lines + b"warning without tab columns\n"),
                         lines + b"warning without tab columns\n")

    def test_api_compaction_is_lexical_and_preserves_distinct_numeric_tokens(self):
        raw = b'{\n  "x"  :  9007199254740993123,\n  "x" : -0.00e+003,  "note": " two  spaces \\u0041 \\" exact " \n}\n'
        compact = views.compact_json(raw)
        self.assertEqual(compact, b'{"x":9007199254740993123,"x":-0.00e+003,"note":" two  spaces \\u0041 \\" exact "}\n')
        for original in (b'{"x":NaN}', b"{}\n{}", b"null\n", b"[1,]", b'{ "x":"\xff"}\n', compact):
            self.assertEqual(views.compact_json(original), original)

    def test_go_test_keeps_package_results_and_falls_back_on_other_details(self):
        prefix = b"ok\texample.com/large-tree/components/subsystem/"
        original = b"".join(prefix + f"pkg{i:02}\t0.007s\n".encode() for i in range(9))
        original += (b"? \texample.com/large-tree/components/subsystem/somepkg\t[no test files]\n") * 8
        compact = views.go_test(original)
        self.assert_reversible(original, compact, restore_prefix_blocks(compact))
        for extra in (b"--- FAIL: TestOne (0.00s)\n", b"coverage: 39% of statements\n",
                      b'{"Action":"skip"}\n', b"    main_test.go:9: reason\n"):
            self.assertEqual(views.go_test(original + extra), original + extra)

    def test_journal_preserves_times_duplicates_and_unit_transitions(self):
        prefix = b"Dec 07 12:34:56 lab host-service[111]: "
        original = b"".join(prefix + f"sample {i}  WARN\n".encode() for i in range(14))
        original += (prefix.replace(b"[111]", b"[099]") + b"another source\n") * 4
        compact = views.journal(original)
        self.assert_reversible(original, compact, restore_prefix_blocks(compact))
        for extra in (b"-- Boot other --\n", b"\xff\n", b"\x1b[0m\n"):
            self.assertEqual(views.journal(original + extra), original + extra)


class ChildProcess(unittest.TestCase):
    def execute(self, payload, diagnostic, exit_code, transform, limit=views.MAX_CAPTURE):
        stdout, stderr = io.BytesIO(), io.BytesIO()
        source = (
            f"import sys; sys.stdout.buffer.write({payload!r}); "
            f"sys.stderr.buffer.write({diagnostic!r}); sys.exit({exit_code})"
        )
        with patch.object(views, "MAX_CAPTURE", limit):
            status = views.run_filtered(sys.executable, [sys.executable, "-c", source],
                                        transform, stdout, stderr)
        return status, stdout.getvalue(), stderr.getvalue()

    def test_success_uses_the_view_and_failures_keep_stdout_and_stderr(self):
        payload = b"native bytes\n"
        transform = lambda _: b"filtered view\n"
        self.assertEqual(self.execute(payload, b"", 0, transform), (0, b"filtered view\n", b""))
        for code, warning in ((1, b""), (8, b"pending\n"), (0, b"warning\xff\n")):
            with self.subTest(code=code, warning=warning):
                self.assertEqual(self.execute(payload, warning, code, transform), (code, payload, warning))

    def test_large_stdout_falls_back_without_truncating_or_rerunning(self):
        stdout, stderr = io.BytesIO(), io.BytesIO()
        source = "import sys; sys.stderr.buffer.write(b'!'*100000); sys.stdout.buffer.write(b'x'*160000)"
        with patch.object(views, "MAX_CAPTURE", 1024):
            status = views.run_filtered(sys.executable, [sys.executable, "-c", source],
                                        lambda _: self.fail("Large output was filtered"), stdout, stderr)
        self.assertEqual((status, stdout.getvalue(), stderr.getvalue()), (0, b"x"*160000, b"!"*100000))

    def test_wrapper_propagates_child_signal(self):
        with tempfile.TemporaryDirectory() as temporary:
            tool = Path(temporary) / "git"
            tool.write_text("#!/bin/sh\nkill -TERM $$\n")
            tool.chmod(0o700)
            result = subprocess.run(
                [sys.executable, FILES / "rtk_views.py", tool, "git", "status"],
                env={**os.environ, "RTK_DISABLED": "0"}, capture_output=True, timeout=5,
            )
        self.assertEqual(result.returncode, -15)


if __name__ == "__main__":
    unittest.main()
