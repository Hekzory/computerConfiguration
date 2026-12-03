"""Exercise the rendered requirements and Bash hook without executing the commands."""
import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

from jinja2 import Environment

ROLE = Path(__file__).resolve().parents[1] / "roles/codex"
GUARD = ROLE / "files/command-approval-guard.py"
HOME = "/home/test"
JIRA_ALIAS = f"{HOME}/.agents/skills/jira/jira.py"
JIRA_SOURCE = f"{HOME}/.local/share/agent-skills/jira/jira.py"


def render(corporate=None, **variables):
    env = Environment()
    env.filters.update(bool=bool, to_json=json.dumps)
    if corporate is not None:
        variables["codex_corporate_enabled"] = corporate
    source = (ROLE / "templates/requirements.toml.j2").read_text()
    return env.from_string(source).render(user_home=HOME, **variables)


class ManagedRules(unittest.TestCase):
    def test_corporate_rules_are_opt_in(self):
        common = render()
        self.assertEqual(common, render(False))
        corporate = render(True)
        before = tomllib.loads(common)["rules"]["prefix_rules"]
        after = tomllib.loads(corporate)["rules"]["prefix_rules"]
        self.assertEqual(after[:len(before)], before)
        self.assertEqual(len(after), len(before) + 1)
        self.assertNotIn("Corporate Codex command requirements", common)
        self.assertTrue(any("glab" in rule["pattern"][0]["any_of"] for rule in before))
        self.assertNotIn(JIRA_ALIAS, common)
        self.assertNotIn(JIRA_SOURCE, common)
        self.assertIn("Corporate Codex command requirements", corporate)
        self.assertIn(JIRA_ALIAS, corporate)
        self.assertIn(JIRA_SOURCE, corporate)
        self.assertIn("/private/work/skills/jira/jira.py", render(True, codex_corporate_skill_source="/private/work/skills"))

    def test_managed_decisions(self):
        rules = tomllib.loads(render(True))["rules"]["prefix_rules"]
        def decision(argv):
            return next(rule["decision"] for rule in rules if len(argv) == len(rule["pattern"])
                        and all(arg in (token.get("any_of") or [token["token"]])
                                for arg, token in zip(argv, rule["pattern"], strict=True)))

        checkpoints = (
            ("git", "push"), ("git", "commit", "--amend"), ("git", "clean"),
            ("git", "remote", "set-url"), ("sudo",), ("glab", "ci", "view"), ("glab", "mr", "note"),
            ("glab", "api", "--method", "POST"), ("/usr/bin/git", "push"),
            ("/bin/kubectl", "exec"), ("/usr/local/bin/glab", "ci", "trigger"),
        )
        for prefix in checkpoints:
            with self.subTest(prefix=prefix):
                self.assertEqual(decision(prefix), "prompt-user")
        self.assertEqual(decision(("glab", "repo", "delete")), "forbidden")
        self.assertEqual(decision(("/usr/bin/glab", "repo", "delete")), "forbidden")
        self.assertEqual(decision(("gh", "repo", "delete")), "forbidden")
        self.assertEqual(decision(("gh", "run", "rerun")), "prompt")


class ApprovalGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.requirements = {}
        for enabled in (True, False):
            path = Path(scratch.name) / f"requirements-{enabled}.toml"
            path.write_text(render(enabled))
            cls.requirements[enabled] = path

    def check(self, command, corporate=True):
        event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": HOME}
        result = subprocess.run(
            [sys.executable, "-S", str(GUARD), str(self.requirements[corporate])],
            input=json.dumps(event), text=True, capture_output=True, check=True, timeout=6,
        )
        self.assertEqual(result.stderr, "")
        if result.stdout:
            hook = json.loads(result.stdout)["hookSpecificOutput"]
            self.assertEqual(hook["permissionDecision"], "deny")
            return hook["permissionDecisionReason"]
        return None

    def test_direct_commands_reach_managed_rules(self):
        for command in (
            "git push origin main", "git commit --amend -m 'Refine patch'",
            "git commit --amend --allow-empty-message -m ''",
            "git clean -fd", "git remote set-url origin https://example.org/test",
            "/usr/bin/git remote set-url origin example",
            "gh api --method POST 'repos/{owner}/{repo}/issues' --input /tmp/issue.json",
            "glab api -X PUT projects/123/merge_requests/5 -f state_event=close",
            "glab mr create --target-branch main", "glab mr note 1 -m 'text'",
            "glab ci trigger 1", "glab ci view", "glab release upload v1 note.txt",
            "kubectl apply --context test -n sandbox -f file.yaml",
            "kubectl rollout restart deployment/test --context demo -n sandbox",
            "kubectl exec pod -n sandbox -- ls",
            f"python3 {JIRA_ALIAS} comment DEMO-1 'A comment' --yes",
            f"python {JIRA_SOURCE} transition DEMO-1 --to Done --yes",
            f"/usr/bin/python3 {JIRA_SOURCE} transition DEMO-1 --to Done --yes",
            "sudo pacman -Syu",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.check(command))

    def test_literal_command_lists_reach_managed_rules(self):
        for command in (
            "git push origin main && git status",
            "git push origin main; git status",
            "git push origin main\n git status",
            "git push origin main || git status",
            "git push origin main | cat",
            "printf '%s' 'готово' && git push origin main",
            "glab api --method POST projects/1 -f name=test | jq .",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.check(command))

    def test_read_formats_remain_available(self):
        for command in (
            "git -C /tmp/tree status && git remote get-url origin",
            "git commit -m '--amend'", "git fetch origin", "git diff --check", "printf '%s' ''",
            "gh api repos/{owner}/{repo}/pulls --jq '.[] | .title'",
            "gh api /search/issues --method GET -f q=abc", "gh api search/issues -XGET -f q=abc",
            'gh api --method GET -- "$ENDPOINT"', "gh run rerun 1",
            "glab api --hostname gitlab.test projects/123/pipelines --paginate",
            'glab api "projects/$PROJECT/pipelines" -H "X-Example: -XPOST"',
            "glab api -X GET projects?per_page=1 -F test=field",
            "glab mr diff 4 | head -20", "glab ci get 134", "glab release download v1",
            "kubectl --context test -n sandbox get pods",
            f"python3 '{JIRA_ALIAS}' view DEMO-1", "command -v sudo",
            "cat <<'EOF'\ngit push origin main\nglab api -f foo=bar\nEOF",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.check(command))

    def test_api_writes_require_canonical_method(self):
        variants = (
            "api projects/1 -X POST", "api --method=PATCH projects/1",
            "api -XDELETE projects/1", "api -iXPOST projects/1",
            "api projects/1 -f name=test", "api projects/1 --field='name=test'",
            "api projects/1 --input=body.json", "api graphql -f 'query=query { viewer { login } }'",
            "api --method POST projects/1 --method GET", "api --method GET projects/1 -XDELETE",
            "api -X post projects/1", "api --hostname host -X PUT projects/1",
        )
        for client in ("gh", "glab"):
            for args in variants:
                with self.subTest(client=client, args=args):
                    self.assertIn("as a separate call", self.check(f"{client} {args}"))
        self.assertIn("as a separate call", self.check("glab api projects/1 -i --form file=@body"))
        self.assertIn("as a separate call", self.check("glab api projects/1 -X POST", corporate=False))

    def test_sensitive_alternate_forms_are_rejected(self):
        for command in (
            "git -C /tmp/tree push origin main", "git -c a.b=c push",
            "git --git-dir=.git push", "git commit -m message --amend",
            "git reset -q --hard", "/tmp/tools/git remote set-url origin example",
            "git push origin main >out", "git push origin main && git status >out",
            "git push origin main |& cat",
            "git push origin main && git status # The native parser rejects comments",
            "git push origin main && printf '%s' *.md",
            'git push origin "$BRANCH"', "bash -lc 'git push origin main'",
            "echo $(git push origin main)", "timeout 5 git clean -fd",
            "GITLAB_HOST=gitlab.test glab api --method POST projects/1",
            "gh api --method POST repos/{owner}/{repo}/issues --input /tmp/issue.json",
            "glab pipeline retry 1", "glab pipe view",
            "kubectl --context test -n sandbox apply -f file.yaml",
            "kubectl rollout -n sandbox restart deployment/test",
            'kubectl --context "$KUBE_CONTEXT" exec pod -- id',
            f"python3 -u {JIRA_ALIAS} comment DEMO-1 hello --yes",
            'python3 "$HOME/.agents/skills/jira/jira.py" comment DEMO-1 hello --yes',
            f"{JIRA_ALIAS} comment DEMO-1 hello --yes",
            "env X=1 sudo id",
        ):
            with self.subTest(command=command):
                self.assertIn("human approval", self.check(command))
        self.assertIsNone(self.check(f"{JIRA_ALIAS} comment DEMO-1 hello --yes", corporate=False))

    def test_visible_deletion_reaches_the_managed_forbidden_rule(self):
        for command in (
            "glab repo delete",
            "glab repo delete team/project",
            "glab repo delete team/project && git status",
            "/usr/bin/glab repo delete team/project",
            "gh repo delete owner/repo",
        ):
            with self.subTest(command=command):
                self.assertIsNone(self.check(command))
        self.assertIsNone(self.check("glab repo delete team/project", corporate=False))

    def test_hidden_deletion_is_blocked(self):
        for command in (
            "glab repo delete team/project >out",
            "/tmp/tools/glab repo delete team/project",
            "timeout 5 gh repo delete owner/repo",
        ):
            with self.subTest(command=command):
                self.assertIn("deletion", self.check(command))


if __name__ == "__main__":
    unittest.main()
