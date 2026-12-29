"""Exercise the real provisioning entry point without sudo, network or Ansible."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
GALAXY_UPGRADE = ['ansible-galaxy', 'collection', 'install', '-r', 'roles/requirements.yml', '--upgrade']
GALAXY_OFFLINE = GALAXY_UPGRADE + ['--offline']


class RunFlow(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.log = self.directory / 'commands.jsonl'
        cache = self.directory / 'cache'
        self.stamp = cache / 'computerConfiguration/ansible-galaxy/last-upgrade'
        self.requirements = self.directory / 'roles/requirements.yml'
        binaries = self.directory / 'bin'
        binaries.mkdir()
        for tool in ['sudo', 'visudo', 'ansible-galaxy', 'ansible-playbook', 'uname']:
            stub = binaries / tool
            stub.write_text(f'''#!{sys.executable}
import json,os,sys
from pathlib import Path
with open(os.environ['RUN_FLOW_LOG'], 'a') as stream:
    stream.write(json.dumps([Path(sys.argv[0]).name, *sys.argv[1:]]) + '\\n')
if Path(sys.argv[0]).name == 'sudo' and sys.argv[1:3] == ['-n', '-v']:
    sys.exit(1)
if Path(sys.argv[0]).name == 'visudo':
    Path('validated').write_text(sys.stdin.read())
    sys.exit(int(os.environ.get('VISUDO_STATUS', '0')))
if Path(sys.argv[0]).name == 'sudo' and 'cmp' in sys.argv:
    sys.exit(not Path('installed').exists() or Path('installed').read_text() != sys.stdin.read())
if Path(sys.argv[0]).name == 'sudo' and 'install' in sys.argv:
    Path('installed').write_text(sys.stdin.read())
if Path(sys.argv[0]).name == 'uname':
    print(os.environ['RUN_FLOW_KERNEL_RELEASE'])
if Path(sys.argv[0]).name == 'ansible-galaxy':
    status = os.environ['RUN_FLOW_OFFLINE_STATUS'] if '--offline' in sys.argv else os.environ['RUN_FLOW_ONLINE_STATUS']
    sys.exit(int(status))
''')
            stub.chmod(0o700)
        for playbook in ['arch-core', 'arch-desktop', 'arch-home']:
            (self.directory / (playbook + '.yml')).touch()
        (self.directory / 'inventory.ini').write_bytes((ROOT / 'inventory.ini').read_bytes())
        (self.directory / 'roles').mkdir()
        self.requirements.touch()
        policy = Path('etc/sudoers.d/10-timestamp-global')
        (self.directory / policy).parent.mkdir(parents=True)
        (self.directory / policy).write_bytes((ROOT / policy).read_bytes())
        self.release = self.directory / 'os-release'
        self.release.write_text('ID=arch\n')
        # Use a fixture for the platform check without a production override.
        self.wrapper = self.directory / 'run.sh'
        self.wrapper.write_text((ROOT / 'run.sh').read_text().replace('/etc/os-release', './os-release'))
        self.environment = dict(os.environ, PATH=str(binaries) + os.pathsep + os.environ['PATH'],
                                XDG_CACHE_HOME=str(cache), RUN_FLOW_LOG=str(self.log))

    def run_flow(self, *args, online_status=0, offline_status=0, kernel_release='6.12.0-arch1-1'):
        self.log.unlink(missing_ok=True)
        environment = dict(self.environment, RUN_FLOW_ONLINE_STATUS=str(online_status),
                           RUN_FLOW_OFFLINE_STATUS=str(offline_status), RUN_FLOW_KERNEL_RELEASE=kernel_release)
        result = subprocess.run(['bash', str(self.wrapper), *args], cwd=self.directory,
                                env=environment, capture_output=True, text=True, timeout=5)
        commands = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return result, commands

    def test_normal_playbooks_preserve_the_existing_invocation(self):
        for playbook in ['arch-core', 'arch-desktop', 'arch-home']:
            with self.subTest(playbook=playbook):
                result, commands = self.run_flow(playbook)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual([c for c in commands if c[0] == 'ansible-playbook'],
                                 [['ansible-playbook', '-v', playbook + '.yml']])

    def test_missing_inventory_fails_before_authentication(self):
        (self.directory / 'inventory.ini').unlink()
        result, commands = self.run_flow('arch-core')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('File not found: inventory.ini', result.stderr)
        self.assertEqual(commands, [])

    def test_wsl_rejects_desktop_and_home_before_authentication(self):
        for playbook in ['arch-desktop', 'arch-home']:
            with self.subTest(playbook=playbook):
                result, commands = self.run_flow(playbook, kernel_release='6.6.1-Microsoft-standard-WSL2')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Use arch-core under WSL.', result.stderr)
                self.assertEqual(commands, [['uname', '-r']])

    def test_foreign_os_and_bad_policy_abort_before_sudo(self):
        self.release.write_text('ID=debian\nID_LIKE=arch\n')
        result, commands = self.run_flow('arch-core')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(commands, [])
        self.release.write_text('ID=arch\n')
        self.environment['VISUDO_STATUS'] = '1'
        result, commands = self.run_flow('arch-core')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(commands, [['visudo', '-cf', '-']])

    def test_cachyos_checks_dependencies_and_policy_before_sudo(self):
        self.release.write_text('ID="cachyos"\n')
        result, commands = self.run_flow('arch-core')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(commands.index(GALAXY_UPGRADE), commands.index(['sudo', '-v']))
        self.assertEqual(commands.count(['sudo', '-v']), 2)
        installed = (self.directory / 'installed').read_text()
        self.assertEqual(installed, (self.directory / 'validated').read_text())
        self.assertIn(f'Defaults:#{os.getuid()} timestamp_type=global', installed)
        result, commands = self.run_flow('arch-core')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(commands.count(['sudo', '-v']), 1)
        self.assertFalse(any(c[0] == 'sudo' and 'install' in c for c in commands))

    def assert_galaxy_calls(self, *expected, args=('arch-core',), **statuses):
        result, commands = self.run_flow(*args, **statuses)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([c for c in commands if c[0] == 'ansible-galaxy'], list(expected))
        return commands

    def test_collection_update_cache_lasts_seven_days(self):
        self.assert_galaxy_calls(GALAXY_UPGRADE)
        now = int(time.time())
        fresh = now - 6 * 24 * 60 * 60
        os.utime(self.stamp, (fresh, fresh))
        self.assert_galaxy_calls(GALAXY_OFFLINE, args=('arch-home',))
        self.assertEqual(self.stamp.stat().st_mtime, fresh)

        expired = now - 7 * 24 * 60 * 60
        os.utime(self.stamp, (expired, expired))
        self.assert_galaxy_calls(GALAXY_UPGRADE)
        self.assertGreater(self.stamp.stat().st_mtime, expired)

    def test_requirement_changes_and_missing_collections_trigger_an_update(self):
        self.assert_galaxy_calls(GALAXY_UPGRADE)
        self.requirements.write_text('collections:\n  - name: ansible.posix\n')
        self.assert_galaxy_calls(GALAXY_UPGRADE)
        self.assert_galaxy_calls(GALAXY_OFFLINE)
        self.assert_galaxy_calls(GALAXY_OFFLINE, GALAXY_UPGRADE, offline_status=1)

    def test_force_upgrade_is_handled_by_the_wrapper(self):
        self.assert_galaxy_calls(GALAXY_UPGRADE)
        commands = self.assert_galaxy_calls(GALAXY_UPGRADE, args=('arch-core', '--upgrade-collections'))
        self.assertIn(['ansible-playbook', '-v', 'arch-core.yml'], commands)

    def test_offline_fallback_does_not_record_an_upgrade(self):
        self.assert_galaxy_calls(GALAXY_UPGRADE, GALAXY_OFFLINE, online_status=1)
        self.assertFalse(self.stamp.exists())
        result, commands = self.run_flow('arch-core', online_status=1, offline_status=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(c[0] in ('ansible-playbook', 'sudo') for c in commands))
        self.assert_galaxy_calls(GALAXY_UPGRADE)

    def test_corporate_option_reaches_each_normal_playbook(self):
        for playbook in ['arch-core', 'arch-desktop', 'arch-home']:
            with self.subTest(playbook=playbook):
                result, commands = self.run_flow(playbook, '--corporate')
                self.assertEqual(result.returncode, 0, result.stderr)
                invocation = next(c for c in commands if c[0] == 'ansible-playbook')
                self.assertEqual(invocation[:4], ['ansible-playbook', '-v', playbook + '.yml', '--extra-vars'])
                self.assertEqual(json.loads(invocation[4]), {'codex_corporate_enabled': True})

    def test_claude_option_is_independent_and_combines_with_corporate(self):
        for playbook in ['arch-core', 'arch-desktop', 'arch-home']:
            for options in [('--claude',), ('--claude', '--corporate'),
                            ('--corporate', '--claude')]:
                with self.subTest(playbook=playbook, options=options):
                    result, commands = self.run_flow(playbook, *options)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    invocation = next(c for c in commands if c[0] == 'ansible-playbook')
                    self.assertEqual(invocation[:3], ['ansible-playbook', '-v', playbook + '.yml'])
                    variables = {}
                    for flag, value in zip(invocation[3::2], invocation[4::2]):
                        self.assertEqual(flag, '--extra-vars')
                        variables.update(json.loads(value))
                    expected = {'claude_enabled': True}
                    if '--corporate' in options:
                        expected['codex_corporate_enabled'] = True
                    self.assertEqual(variables, expected)

    def test_invalid_options_fail_before_authentication_or_provisioning(self):
        for args in [[], ['other'], ['arch-core', '--unknown'],
                     ['arch-core', '--corporate', '--unknown'],
                     ['arch-core', '--claude', '--unknown'],
                     ['arch-core', '--claude', '--claude'],
                     ['arch-core', '--corporate', '--corporate'],
                     ['arch-core', '--upgrade-collections', '--upgrade-collections']]:
            with self.subTest(args=args):
                result, commands = self.run_flow(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(commands, [])


if __name__ == '__main__':
    unittest.main()
