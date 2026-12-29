"""Exercise Arch configuration decisions without changing the host."""
from fnmatch import fnmatchcase
from pathlib import Path
import re
import runpy
import subprocess
import unittest
from unittest.mock import Mock, patch

from jinja2 import StrictUndefined
from jinja2.nativetypes import NativeEnvironment
import yaml

ROOT = Path(__file__).resolve().parents[1]
CORE = yaml.safe_load((ROOT / "arch-core.yml").read_text())[0]
PACMAN = runpy.run_path(str(ROOT / "files/pacman-config.py"))


class PacmanOptions(unittest.TestCase):
    def test_repairs_misplaced_options_and_keeps_other_exclusions(self):
        source = """[options]
#Color
NoExtract = etc/ananicy.d/local/* usr/lib/security/pam_systemd_home.so
ParallelDownloads = 5
[private]
Server = https://packages.invalid/$arch
ILoveCandy
[extra]
Include = /etc/pacman.d/mirrorlist
PrettyProgressBar
NoExtract = etc/ananicy.d/00-default/Games/*
"""
        for pretty in (False, True):
            with self.subTest(pretty=pretty):
                result = PACMAN["render"](source, 9, True, pretty)
                self.assertEqual(result, PACMAN["render"](result, 9, True, pretty))
                options, rest = result.split("[private]")
                self.assertEqual(rest, """
Server = https://packages.invalid/$arch
[extra]
Include = /etc/pacman.d/mirrorlist
""")
                for flag in ["Color", "ILoveCandy", "VerbosePkgLists", "ParallelDownloads = 9"]:
                    self.assertEqual(options.splitlines().count(flag), 1)
                self.assertEqual(options.count("PrettyProgressBar"), int(pretty))
                for pattern in ["etc/ananicy.d/local/*", PACMAN["GAMES"], PACMAN["PAM"]]:
                    self.assertEqual(options.count(pattern), 1)
                again = PACMAN["render"](result, 4, False, False)
                self.assertNotIn(PACMAN["PAM"], again)
                self.assertIn("NoExtract = etc/ananicy.d/local/*", again)
                self.assertIn("ParallelDownloads = 4", again)
                self.assertNotIn("PrettyProgressBar", again)

    def test_refuse_missing_or_duplicate_options_section(self):
        for conf in ["[extra]\n", "[options]\n[options]\n"]:
            with self.assertRaises(ValueError):
                PACMAN["render"](conf, 8, False, False)

    def test_parser_warnings_prevent_deployment_even_with_zero_exit(self):
        main = PACMAN["main"]
        path = Mock()
        path.read_text.return_value = "[options]\n[core]\n"
        probe = subprocess.CompletedProcess([], 0, stderr="unsupported PrettyProgressBar")
        check = subprocess.CompletedProcess([], 0, stderr="invalid directive")
        with patch.dict(main.__globals__, validate=Mock(side_effect=[probe, check])):
            with self.assertRaisesRegex(SystemExit, "invalid directive"):
                main(path, 8, "keep-pam")
            self.assertNotIn("PrettyProgressBar", main.__globals__["validate"].call_args.args[0])


class Workstation(unittest.TestCase):
    def setUp(self):
        self.env = NativeEnvironment(undefined=StrictUndefined)
        self.env.filters.update(bool=bool, regex_findall=lambda text, pattern: re.findall(pattern, text))

    def test_minimal_facts_and_procfs_values(self):
        self.assertEqual(CORE["gather_subset"], ["!all"])
        task = next(t for t in CORE["tasks"] if "cpu_vendor" in t.get("ansible.builtin.set_fact", {}))
        threshold = 31 * 1024
        for cpu, vendor, kib in [("GenuineIntel", "intel", threshold * 1024),
                                 ("AuthenticAMD", "amd", threshold * 1024 - 1),
                                 ("other", "unknown", 4096), ("", "unknown", 0)]:
            files = {"/proc/cpuinfo": f"processor : 0\nvendor_id\t: {cpu}\n" if cpu else "model: unknown",
                     "/proc/meminfo": f"MemTotal:    {kib} kB\nMemFree: 20 kB"}
            values = {k: self.env.from_string(v).render(lookup=lambda plugin, path: files[path])
                      for k, v in task["vars"].items()}
            facts = {k: self.env.from_string(v).render(**values)
                     for k, v in task["ansible.builtin.set_fact"].items()}
            self.assertEqual(facts, {"cpu_vendor": vendor, "memtotal_mb": kib // 1024})

    def test_usb_device_power_and_composite_interfaces(self):
        template = self.env.from_string((ROOT / "templates/70-usb.rules.j2").read_text())
        for laptop in (True, False):
            rules = template.render(is_laptop=laptop)
            self.assertIn('ATTR{power/control}="' + ("auto" if laptop else "on") + '"',
                          next(line for line in rules.splitlines() if line.startswith("ACTION")))
            self.assertLess(rules.index('IMPORT{builtin}="usb_id"'), rules.index('*:03'))
            patterns = re.findall(r'ENV\{ID_USB_INTERFACES\}=="([^"]+)"', rules)
            self.assertEqual(len(patterns), 1)
            for descriptors in [":030000:", ":030101:", ":080650:030102:", ":010100:", ":010220:", ":080650:"]:
                self.assertEqual(any(fnmatchcase(descriptors, p) for p in patterns[0].split("|")),
                                 descriptors != ":080650:", descriptors)

    def test_prune_leaves_containers_and_volumes_alone(self):
        prune = next(t["community.docker.docker_prune"] for t in CORE["tasks"] if "community.docker.docker_prune" in t)
        self.assertFalse(prune.get("containers"))
        self.assertFalse(prune.get("volumes"))
        service = next(t["ansible.builtin.copy"]["content"] for t in CORE["tasks"]
                       if t.get("ansible.builtin.copy", {}).get("dest") == "/etc/systemd/system/docker-prune.service")
        commands = [line.split() for line in service.splitlines() if line.startswith("ExecStart=")]
        self.assertEqual({cmd[1] for cmd in commands}, {"image", "builder", "network"})
        self.assertTrue(all(cmd[2:] == ["prune", "-f"] for cmd in commands))

    def test_docker_runtime_detection_and_validation(self):
        block = next(t for t in CORE["tasks"] if "docker_runtime_path" in t.get("vars", {}))
        self.assertTrue(block["become"])
        runtime = self.env.from_string(block["vars"]["docker_runtime_path"])
        merge = next(t for t in block["block"] if t.get("register") == "nvidia_candidate")
        self.env.filters["basename"] = lambda path: Path(path).name
        inspect = next(t for t in block["block"] if t.get("register") == "docker_runtime_file")
        should_inspect = self.env.compile_expression(inspect["when"])
        should_merge = self.env.compile_expression(merge["when"])
        for doc, expected in [
            ({}, True),
            ({"labels": ["gpu=nvidia"]}, True),
            ({"runtimes": {"nvidia": {"path": "other"}}}, True),
            ({"runtimes": {"nvidia": {"path": "/old/nvidia-container-runtime"}}}, True),
            ({"runtimes": {"nvidia": {"path": "/usr/bin/other"}}}, True),
            ({"runtimes": {"nvidia": {"path": "/usr/bin/nvidia-container-runtime"}}}, False),
            ({"runtimes": {"nvidia": {"path": "nvidia-container-runtime"}}}, False),
        ]:
            path = runtime.render(docker_config=doc)
            stat = {}
            if should_inspect(docker_runtime_path=path) and path.startswith("/usr/bin/"):
                stat = {"isreg": True, "executable": True}
            self.assertEqual(should_merge(docker_runtime_path=path, docker_runtime_file={"stat": stat}), expected, doc)
        self.assertIn("--dry-run", merge["ansible.builtin.command"]["argv"])
        writer = next(t for t in block["block"] if "ansible.builtin.copy" in t)
        self.assertIn("dockerd --validate", writer["ansible.builtin.copy"]["validate"])
        self.assertEqual(writer["notify"], "docker_changed")
        restart = next(t for t in CORE["handlers"] if t.get("listen") == "docker_changed" and "ansible.builtin.service" in t)
        self.assertNotIn("failed_when", restart)
        needs_restart = self.env.compile_expression(restart["when"])
        for wsl, state, expected in [(False, "not-found", True), (True, "not-found", False),
                                     (True, "loaded", True), (True, "masked", True)]:
            self.assertEqual(needs_restart(is_wsl=wsl, wsl_docker_unit={"status": {"LoadState": state}}), expected)


if __name__ == "__main__":
    unittest.main()
