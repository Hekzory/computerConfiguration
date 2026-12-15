"""Test the stdout callback's verbosity choice without installing Ansible."""

import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch


class DebugCallback:
    def _run_is_verbose(self, result, verbosity=0):
        return self._display.verbosity > verbosity

    def _dump_results(self, result, indent=None, sort_keys=True, keep_invocation=False):
        # Expose what quiet_ok passes to Ansible's formatter.
        return result


def load_callback():
    module_name = 'ansible_collections.ansible.posix.plugins.callback.debug'
    packages = [module_name.rsplit('.', n)[0] for n in range(1, 6)]
    modules = {name: ModuleType(name) for name in (*packages, module_name)}
    modules[module_name].CallbackModule = DebugCallback
    path = Path(__file__).resolve().parents[1] / 'callback_plugins/quiet_ok.py'
    spec = importlib.util.spec_from_file_location('quiet_ok_under_test', path)
    plugin = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, modules):
        spec.loader.exec_module(plugin)
    return plugin.CallbackModule


class QuietOkTest(unittest.TestCase):
    def setUp(self):
        self.callback = load_callback()()
        self.callback._display = SimpleNamespace(verbosity=1)

    @staticmethod
    def result(state):
        return SimpleNamespace(
            is_changed=lambda: state == 'changed',
            is_failed=lambda: state == 'failed',
            is_unreachable=lambda: state == 'unreachable',
            is_skipped=lambda: state == 'skipped',
        )

    def test_unchanged_and_skipped_are_compact_at_every_verbosity(self):
        for verbosity in (1, 2, 3):
            self.callback._display.verbosity = verbosity
            for state in ('ok', 'skipped'):
                with self.subTest(state=state, verbosity=verbosity):
                    self.assertFalse(self.callback._run_is_verbose(self.result(state)))

    def test_changed_failed_and_unreachable_stay_verbose(self):
        for state in ('changed', 'failed', 'unreachable'):
            with self.subTest(state=state):
                self.assertTrue(self.callback._run_is_verbose(self.result(state)))

    def test_verbosity_threshold_still_delegates_to_parent(self):
        self.assertFalse(self.callback._run_is_verbose(self.result('changed'), verbosity=1))
        self.assertTrue(self.callback._run_is_verbose(self.result('changed'), verbosity=0))

    def test_trims_only_above_the_serialized_size_limit(self):
        # JSON adds two quotes, so these are 1,500 and 1,501 characters.
        at_limit = 'x' * 1498
        over_limit = at_limit + 'x'
        result = {'at_limit': at_limit, 'over_limit': over_limit}
        self.assertEqual(self.callback._dump_results(result), {
            'at_limit': at_limit,
            'over_limit': '<1501 chars trimmed, -vvv shows it>',
        })
        self.assertEqual(result, {'at_limit': at_limit, 'over_limit': over_limit})

    def test_large_diagnostics_are_kept_and_facts_omitted_below_vvv(self):
        self.callback._display.verbosity = 2
        large = 'x' * 1600
        diagnostics = dict.fromkeys(
            ('stdout', 'stderr', 'msg', 'module_stdout', 'module_stderr'), large
        )
        diagnostics.update(stdout_lines=[large], stderr_lines=[large], diff={'after': large})
        result = {**diagnostics, 'ansible_facts': {'detail': large}}
        self.assertEqual(self.callback._dump_results(result), diagnostics)

    def test_vvv_passes_untrimmed_fields_and_facts_to_the_formatter(self):
        self.callback._display.verbosity = 3
        large = 'x' * 1600
        result = {'details': large, 'ansible_facts': {'detail': large}}
        self.assertEqual(self.callback._dump_results(result), {
            'details': large, 'ansible_facts': {'detail': large},
        })


if __name__ == '__main__':
    unittest.main()
