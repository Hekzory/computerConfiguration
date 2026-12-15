"""Check Codex's Git SSH command with OpenSSH's offline config parser."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import jinja2
import yaml

ROLE = Path(__file__).resolve().parents[1] / "roles/codex"


class GitSSH(unittest.TestCase):
    def test_git_reads_live_user_settings_and_independent_drop_ins(self):
        defaults = yaml.safe_load((ROLE / "defaults/main.yml").read_text())
        policy = defaults["codex_user_config_updates"]["shell_environment_policy"]
        command = policy["set"]["GIT_SSH_COMMAND"]
        template = jinja2.Template((ROLE / "templates/ssh_config.j2").read_text(), trim_blocks=True)
        dropins = {
            "30-color.conf": "SendEnv COLORTERM\nPort 3333",
            "20-special.conf": "Port 2222\nHost special\n    User special",
        }
        config = template.render(
            codex_ssh_dropins={"results": [{"item": path} for path in dropins]},
            lookup=lambda plugin, path, **kwargs: dropins[path],
        )
        with tempfile.TemporaryDirectory(prefix="test home ") as temp:
            home = Path(temp)
            target = home / ".config/codex/ssh_config"
            target.parent.mkdir(parents=True)
            # OpenSSH may resolve ~ through passwd. Keep the test off the real config.
            user = home / ".ssh/config"
            user.parent.mkdir()
            target.write_text(config.replace("~/.ssh/config", f'"{user}"'))

            def settings(host):
                return subprocess.run(
                    ["/bin/sh", "-c", command + ' -G -T "$1"', "ssh", host],
                    env={**os.environ, "HOME": temp}, check=True, text=True,
                    capture_output=True, timeout=5,
                ).stdout.splitlines()

            self.assertIn("port 2222", settings("ordinary"))
            self.assertIn("sendenv COLORTERM", settings("ordinary"))
            self.assertIn("user special", settings("special"))
            user.write_text("Host ordinary\n    Port 1111\n")
            self.assertIn("port 1111", settings("ordinary"))
