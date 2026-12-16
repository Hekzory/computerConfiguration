"""Verify opt-in boundaries, reviewed corporate reads and private hook merging."""
import ast
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest

from jinja2 import Environment
import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = ROOT / 'roles/codex_corporate'


def load(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), ROLE / 'files' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Corporate(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)

    def test_role_is_opt_in_and_keeps_exact_reviewed_tools(self):
        core = yaml.safe_load((ROOT / 'arch-core.yml').read_text())
        optional = next(task for task in core[0]['tasks']
                        if task.get('ansible.builtin.include_role', {}).get('name') == 'codex_corporate')
        self.assertEqual(optional['when'], 'codex_corporate_enabled | default(false) | bool')
        self.assertEqual(optional['ansible.builtin.include_role']['apply'],
                         {'become': True, 'tags': ['codex_corporate']})
        for name in ['arch-desktop.yml', 'arch-home.yml']:
            self.assertNotIn('codex_corporate', (ROOT / name).read_text())
        policy = yaml.safe_load((ROLE / 'defaults/main.yml').read_text())['codex_corporate_mcp_policy']
        self.assertEqual(set(policy), {'mcp_servers'})
        expected = {
            'confluence': {'confluence_advanced_search', 'confluence_convert_to_markdown',
                          'confluence_cql_search', 'confluence_get_footer_comments',
                          'confluence_get_inline_comments', 'confluence_get_page',
                          'confluence_get_page_source', 'confluence_get_page_versions',
                          'confluence_list_spaces', 'confluence_search_pages'},
            'vkworkspace-assistant': {'messenger-get-chat-info', 'messenger-get-file',
                'messenger-list-chats',
                'messenger-list-messages', 'messenger-resolve-message-url', 'messenger-search',
                'messenger-search-entities', 'messenger-search-messages', 'messenger-search-summaries',
                'messenger-send-message',
                'orgstructure-get-root', 'orgstructure-search', 'orgstructure-unit-get',
                'orgstructure-unit-staff-get', 'orgstructure-unit-subunits-get', 'orgstructure-users-get'},
            'docs-vk-team': {'list-repos', 'search-docs'},
        }
        jira = policy['mcp_servers'].pop('jira')
        self.assertEqual(jira['default_tools_approval_mode'], 'prompt')
        server_source = (ROLE / 'files/jira-mcp/server.py').read_text()
        expected_tools = {}
        for function in ast.parse(server_source).body:
            if not isinstance(function, ast.FunctionDef):
                continue
            for decorator in function.decorator_list:
                if isinstance(decorator, ast.Call) and ast.unparse(decorator.func) == 'mcp.tool':
                    annotation = next(arg.value.id for arg in decorator.keywords if arg.arg == 'annotations')
                    mode = {'read': 'approve', 'write': 'prompt', 'remove': 'prompt'}[annotation]
                    expected_tools[function.name] = {'approval_mode': mode}
        self.assertEqual(jira['tools'], expected_tools)
        self.assertEqual(jira['command'], '{{ user_home }}/.local/share/jira-mcp/.venv/bin/python')
        vm = policy['mcp_servers'].pop('victoriametrics')
        allowed = {'query', 'query_range', 'labels', 'label_values', 'series'}
        self.assertEqual(set(vm['enabled_tools']), allowed)
        self.assertEqual(vm['default_tools_approval_mode'], 'prompt')
        self.assertEqual(vm['tools'], {name: {'approval_mode': 'approve'} for name in allowed})
        self.assertEqual(vm['command'], '{{ user_home }}/.local/share/victoriametrics-mcp/.venv/bin/python')
        defaults = yaml.safe_load((ROLE / 'defaults/main.yml').read_text())
        self.assertNotIn('victoriametrics', defaults['codex_corporate_skill_names'])
        self.assertEqual(set(policy['mcp_servers']), set(expected))
        for name, server in policy['mcp_servers'].items():
            self.assertEqual(set(server['enabled_tools']), expected[name])
            self.assertEqual(server['default_tools_approval_mode'], 'prompt')
            mode = 'approve' if name == 'docs-vk-team' else 'auto'
            expected_policy = {tool: {'approval_mode': mode} for tool in expected[name]}
            if name == 'vkworkspace-assistant':
                self.assertNotIn('http_headers_helper', server)
                for tool in ('messenger-get-chat-info', 'messenger-search-entities', 'messenger-search-messages'):
                    expected_policy[tool] = {'approval_mode': 'approve'}
                for tool in ('messenger-get-file', 'messenger-send-message'):
                    expected_policy[tool] = {'approval_mode': 'prompt'}
            self.assertEqual(server['tools'], expected_policy)
            self.assertFalse(set(server['disabled_tools']) & expected[name])

    def test_workspace_upgrade_removes_only_the_legacy_binding(self):
        tasks = yaml.safe_load((ROLE / 'tasks/main.yml').read_text())
        argv = next(task['ansible.builtin.command']['argv'] for task in tasks
                    if 'codex_corporate_mcp_policy' in task.get('ansible.builtin.command', {}).get('argv', ''))
        env = Environment()
        env.filters['to_json'] = json.dumps
        render = env.compile_expression(argv.strip()[2:-2])
        policy = yaml.safe_load((ROLE / 'defaults/main.yml').read_text())['codex_corporate_mcp_policy']
        path = self.home / '.codex/config.toml'
        path.parent.mkdir()
        original = ('[mcp_servers.vkworkspace-assistant]\nhttp_headers_helper = "workspace-headers.py"\n'
                    'enabled = false\n[mcp_servers.other]\nhttp_headers_helper = "keep"\n')
        path.write_text(original)
        for check, expected in [(True, 'updated'), (False, 'updated'), (False, 'unchanged')]:
            args = render(user_home=str(self.home), codex_corporate_mcp_policy=policy, ansible_check_mode=check)
            command = [sys.executable, str(ROOT / 'roles/codex/files/configure-user.py'), *args[2:]]
            self.assertEqual(subprocess.check_output(command, text=True).strip(), expected)
            if check:
                self.assertEqual(path.read_text(), original)
        servers = tomllib.loads(path.read_text())['mcp_servers']
        self.assertNotIn('http_headers_helper', servers['vkworkspace-assistant'])
        self.assertFalse(servers['vkworkspace-assistant']['enabled'])
        self.assertEqual(servers['other']['http_headers_helper'], 'keep')

    def test_hook_merge_check_mode_idempotence_and_symlink(self):
        module = load('configure-hooks')
        path = self.home / 'hooks.json'
        config = {'custom': 'preserve', 'hooks': {'PreToolUse': [
            {'matcher': 'Read', 'hooks': [{'type': 'command', 'command': 'personal-handler'}]}]}}
        path.write_text(json.dumps(config))
        original = path.read_text()
        self.assertTrue(module.configure(path, self.home, check=True))
        self.assertEqual(path.read_text(), original)
        self.assertTrue(module.configure(path, self.home))
        actual = json.loads(path.read_text())
        self.assertEqual(actual['custom'], 'preserve')
        self.assertEqual(actual['hooks']['PreToolUse'][0], config['hooks']['PreToolUse'][0])
        self.assertFalse(module.configure(path, self.home))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        link = self.home / 'link'
        link.symlink_to(path)
        with self.assertRaises(ValueError):
            module.configure(link, self.home)

    def test_session_context_only_matches_corporate_origin(self):
        module = load('work-context')
        for url in ['https://gitlab.corp.mail.ru/a/b', 'git@gitlab.corp.mail.ru:a/b']:
            self.assertTrue(module.corporate(url))
        for url in ['https://github.com/a/b', 'https://gitlab.corp.mail.ru.evil/a',
                    'https://gitlab.corp.mail.ru@evil/a']:
            self.assertFalse(module.corporate(url))
        result = subprocess.run([sys.executable, str(ROLE / 'files/work-context.py')],
                                input=json.dumps({'cwd': str(self.home)}), capture_output=True,
                                text=True, timeout=5, check=True)
        self.assertEqual(result.stdout, '')


if __name__ == '__main__':
    unittest.main()
