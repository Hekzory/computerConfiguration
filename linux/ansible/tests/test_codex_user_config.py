"""Policy edits must preserve desktop state, credentials, comments and trust."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

from jinja2 import StrictUndefined
from jinja2.nativetypes import NativeEnvironment
import yaml

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / 'roles/codex/files'
sys.path.insert(0, str(FILES))
SPEC = importlib.util.spec_from_file_location('codex_config_edit', FILES / 'config_edit.py')
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class UserPolicy(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'config.toml'
        self.original = '''# User comments remain
model = "gpt-6.2-sol"
web_search = "live"
model_reasoning_summary = "detailed"
[features]
analytics_plan_history = true # deprecated
memories = true
[desktop]
preventSleepWhileRunning = true
[desktop.appearanceDarkChromeTheme]
surface = "#282a36"
[hooks.state."private:user-hook"]
trusted_hash = "opaque"
[otel.metrics_exporter.otlp-http.headers]
Authorization = "Bearer synthetic-secret"
[plugins."browser@openai-bundled"]
enabled = true
'''
        self.path.write_text(self.original)
        self.path.chmod(0o600)

    def test_narrow_updates_removals_check_mode_and_idempotence(self):
        updates = {'desktop': {'ambient-suggestions-enabled': False}}
        removals = [['features', 'analytics_plan_history']]
        self.assertTrue(MODULE.configure(self.path, updates, removals, check=True))
        self.assertEqual(self.path.read_text(), self.original)
        self.assertTrue(MODULE.configure(self.path, updates, removals))
        expected = tomllib.loads(self.original)
        del expected['features']['analytics_plan_history']
        expected['desktop']['ambient-suggestions-enabled'] = False
        self.assertEqual(tomllib.loads(self.path.read_text()), expected)
        self.assertIn('# User comments remain', self.path.read_text())
        self.assertFalse(MODULE.configure(self.path, updates, removals))

    def test_dotted_keys_inline_tables_and_multiline_strings(self):
        self.path.write_text('''"desktop"."ambient-suggestions-enabled" = true
"desktop"."custom" = """Text
[looks.like.a.table]
"""
features = { analytics_plan_history = true, memories = true }
''')
        MODULE.configure(self.path, {'desktop': {'ambient-suggestions-enabled': False}},
                         [['features', 'analytics_plan_history']])
        config = tomllib.loads(self.path.read_text())
        self.assertEqual(config['features'], {'memories': True})
        self.assertFalse(config['desktop']['ambient-suggestions-enabled'])
        self.assertIn('[looks.like.a.table]', config['desktop']['custom'])

    def test_upgrades_existing_memory_model_overrides(self):
        original = self.original + '''
[memories]
extract_model = "gpt-6.1-sol" # explicit override
consolidation_model = "gpt-6-astra"
generate_memories = false
'''
        self.path.write_text(original)
        self.assertTrue(MODULE.configure(self.path, {}, check=True))
        self.assertEqual(self.path.read_text(), original)
        self.assertTrue(MODULE.configure(self.path, {}))
        self.assertEqual(self.path.read_text(), original.replace('gpt-6.1-sol', 'gpt-6.2-sol')
                         .replace('gpt-6-astra', 'gpt-6.2-astra'))
        self.assertFalse(MODULE.configure(self.path, {}))

    def test_visualize_policy_by_machine(self):
        defaults = yaml.safe_load((FILES.parent / 'defaults/main.yml').read_text())
        desktop = yaml.safe_load((ROOT / 'arch-desktop.yml').read_text())[0]
        self.assertEqual(yaml.safe_load((ROOT / 'arch-home.yml').read_text())[0]['import_playbook'],
                         'arch-desktop.yml')
        self.assertEqual(desktop['import_playbook'], 'arch-core.yml')
        core = yaml.safe_load((ROOT / 'arch-core.yml').read_text())[0]
        for task in core['tasks']:
            if (task.get('register') in ('battery_scan', 'display_manager_scan') or
                    {'is_laptop', 'is_headless'} & task.get('ansible.builtin.set_fact', {}).keys()):
                self.assertIn('codex', task['tags'])

        env = NativeEnvironment(undefined=StrictUndefined)
        env.filters['bool'] = lambda value: str(value).lower() == 'true'
        policy = env.from_string(defaults['codex_effective_disabled_skills'])
        baseline = defaults['codex_user_disabled_skills']
        self.assertNotIn('visualize:visualize', baseline)
        server = dict(is_headless=True, is_laptop=False, is_wsl=False)
        for label, facts, sessions, expected in [
            ('unknown', {}, [], False),
            ('WSL with WSLg', {'is_wsl': True}, [], True),
            ('server', server, [False, False], True),
            ('display manager', dict(server, is_headless='false'), [False, False], False),
            ('laptop', dict(server, is_laptop='true'), [False, False], False),
            ('Wayland', server, [True, False], False),
            ('X11', server, [False, True], False),
            ('fresh desktop or home', {**server, **desktop['vars']}, [False, False], False),
        ]:
            with self.subTest(label=label):
                scan = {'results': [{'stat': {'exists': found}} for found in sessions]}
                names = policy.render(**facts, codex_session_dirs=scan, codex_user_disabled_skills=baseline)
                self.assertEqual(names, baseline + (['visualize:visualize'] if expected else []))

    def test_named_skill_disables_preserve_other_rules_and_win_over_paths(self):
        self.path.write_text(self.original + '''
[[skills.config]]
name = "work-pets:pets"
enabled = true
[[skills.config]]
# Preserve this unrelated rule and its comment.
path = "/custom/skill/SKILL.md"
enabled = false
[[skills.config]]
path = "/plugins/work-pets/pets/SKILL.md"
enabled = true
''')
        original = self.path.read_text()
        names = ['work-pets:create-pet', 'work-pets:pets', 'work-pets:update-pet']
        before = tomllib.loads(original)
        self.assertTrue(MODULE.configure(self.path, {}, check=True, disabled_skills=names))
        self.assertEqual(self.path.read_text(), original)
        self.assertTrue(MODULE.configure(self.path, {}, disabled_skills=names))
        after = tomllib.loads(self.path.read_text())
        rules = after.pop('skills')['config']
        self.assertEqual(rules[:2], before.pop('skills')['config'][1:])
        self.assertEqual(rules[2:], [{'name': name, 'enabled': False} for name in names])
        self.assertEqual(after, before)
        self.assertIn('# Preserve this unrelated rule and its comment.', self.path.read_text())
        self.assertFalse(MODULE.configure(self.path, {}, disabled_skills=names))

    def test_invalid_skill_rules_are_not_overwritten(self):
        for rules in ('"foreign string"', '["foreign string"]'):
            original = self.original + '\n[skills]\nconfig = ' + rules + '\n'
            self.path.write_text(original)
            with self.assertRaises(ValueError):
                MODULE.configure(self.path, {}, disabled_skills=['work-pets:pets'])
            self.assertEqual(self.path.read_text(), original)

    def test_cli_appends_writable_roots_without_replacing_existing_roots(self):
        previous_root = str(self.path.parent / 'rtk/history')
        go_cache = str(self.path.parent / '.cache/go-build')
        npm_cache = str(self.path.parent / '.npm/_cacache')
        original = self.original + f'''
[sandbox_workspace_write]
network_access = true
writable_roots = ["{previous_root}", "{go_cache}"] # Existing roots
'''
        self.path.write_text(original)
        command = [sys.executable, str(FILES / 'configure-user.py'), '--config', str(self.path),
                   '--add-writable-roots-json', json.dumps([go_cache, npm_cache])]
        result = subprocess.run([*command, '--check'], check=True, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.stdout.strip(), 'updated')
        self.assertEqual(self.path.read_text(), original)
        result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.stdout.strip(), 'updated')
        expected = tomllib.loads(original)
        expected['sandbox_workspace_write']['writable_roots'].append(npm_cache)
        after = self.path.read_text()
        self.assertEqual(tomllib.loads(after), expected)
        self.assertIn('# Existing roots', after)
        result = subprocess.run(command, check=True, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.stdout.strip(), 'unchanged')
        self.assertEqual(self.path.read_text(), after)

    def test_writable_root_creates_sandbox_table_in_new_config(self):
        path = self.path.parent / 'new.toml'
        cache = str(self.path.parent / '.cache/go-build')
        self.assertTrue(MODULE.configure(path, {}, writable_roots=[cache]))
        self.assertEqual(tomllib.loads(path.read_text()), {
            'sandbox_workspace_write': {'writable_roots': [cache]},
        })

    def test_invalid_or_conflicting_config_is_unchanged(self):
        for original in ('[broken', 'desktop = "foreign string"\n'):
            self.path.write_text(original)
            with self.assertRaises(ValueError):
                MODULE.configure(self.path, {'desktop': {'ambient-suggestions-enabled': False}})
            self.assertEqual(self.path.read_text(), original)

    def test_rejects_symlink_and_stale_snapshot(self):
        with self.assertRaises(ValueError):
            MODULE.write_config(self.path, 'stale', 'model = "other"\n')
        link = self.path.parent / 'link'
        link.symlink_to(self.path)
        with self.assertRaises(ValueError):
            MODULE.configure(link, {'model': 'other'})
        self.assertEqual(self.path.read_text(), self.original)

    def test_cli_diagnostics_do_not_disclose_private_values(self):
        self.path.write_text('token = "synthetic-secret\n')
        result = subprocess.run([sys.executable, str(FILES / 'configure-user.py'),
                                 '--config', str(self.path)], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('synthetic-secret', result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
