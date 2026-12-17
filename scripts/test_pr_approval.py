import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

import yaml


WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github/workflows/promote-image-to-uat.yml"
HEAD = "ab" * 20
IMAGE_TAG = "bc" * 20
VALUES_FILE = "argocd/notprod/uat/demo/values.yaml"
BRANCH = f"automation/demo-uat-{IMAGE_TAG}"
REVIEWER = "fake-reviewer-token"
MERGER = "fake-author-token"
PRIVATE_KEY = "fake-reviewer-key"

FAKE_GH = """
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a") as log:
    print(json.dumps([os.environ["GH_TOKEN"], args]), file=log)

if args[:2] == ["pr", "view"]:
    kind = "verify"
elif args[:2] == ["pr", "merge"]:
    kind = "merge"
elif args[:2] == ["pr", "close"]:
    kind = "close"
elif args[:3] == ["api", "--method", "POST"]:
    kind = "post"
elif args[:3] == ["api", "--method", "GET"] and "--paginate" in args:
    kind = "list"
elif args[0] == "api" and args[2:] == ["--jq", ".allow_auto_merge"]:
    kind = "settings"
else:
    sys.exit("Unexpected gh arguments")
if kind == os.environ.get("GH_FAIL"):
    sys.exit("Simulated " + kind + " failure")
if kind == "settings":
    print(os.environ.get("ALLOW_AUTO_MERGE", "true"))
if kind == "verify":
    print(os.environ["PR_INFO"])
if kind == "list":
    print(os.environ["SUPERSEDED"])
"""


class UatWorkflowIntegrationTests(unittest.TestCase):
    def fake_gh(self, path, **mock_env):
        fake = path / "gh"
        fake.write_text(f"#!{sys.executable}\n{FAKE_GH}")
        fake.chmod(0o700)
        return {"PATH": f"{path}:{os.defpath}", "GH_LOG": str(path / "gh.log"), **mock_env}

    def shell_step(self, step, env, expand, cwd=None):
        self.assertNotIn("${{", step["run"])
        result = subprocess.run(
            ["bash", "-eo", "pipefail", "-c", step["run"]],
            env={**env, **{key: expand(value) for key, value in step.get("env", {}).items()}},
            cwd=cwd, capture_output=True, text=True, timeout=10,
        )
        for secret in REVIEWER, MERGER, PRIVATE_KEY:
            self.assertNotIn(secret, result.stdout + result.stderr)
        return result

    def events(self, env):
        log = Path(env["GH_LOG"])
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def setUp(self):
        workflow = yaml.safe_load(WORKFLOW_PATH.read_text())
        self.job = workflow["jobs"]["promote-image-to-uat"]
        self.repo = "UKHomeOffice/hof-deploy"
        self.link = f"UAT promotion PR: https://github.test/{self.repo}/pull/42 for image `{IMAGE_TAG}`.\n"
        self.file_diff = {"path": VALUES_FILE, "additions": 1, "deletions": 1}

    def old_pr(self, number, sha):
        return {
            "number": number,
            "head": {"repo": {"id": 1}, "ref": f"automation/demo-uat-{sha}"},
            "base": {"repo": {"id": 1}},
            "body": f"<!-- demo-uat-promotion sha={sha} -->",
        }

    def run_workflow_tail(self, *, changed="true", method="", pr_number="42", head=None, commits_verified="true", metadata=None,
                          change_mode=False, wrong_blob=False, missing_origin=False, **mock_env):
        """Stub earlier outputs and PR creation, then run the actual workflow tail in YAML order."""
        steps = self.job["steps"]
        start = next(i for i, step in enumerate(steps) if step.get("id") == "pr")
        job_env = {}
        context = {
            "inputs": {"service_name": "demo", "values_file": VALUES_FILE, "ecr_repository": "demo"},
            "github": {"sha": IMAGE_TAG, "server_url": "https://github.test"},
            "secrets": {"DEPENDABOT_APPROVER_APP_ID": "123", "DEPENDABOT_APPROVER_PRIVATE_KEY": PRIVATE_KEY},
            "vars": {"HOF_DEPLOY_MERGE_METHOD": method},
            "env": job_env,
            "steps": {
                "change": {"outputs": {"changed": changed, "expected_mode": "100644"}},
                "author": {"outputs": {"token": MERGER}},
                "pr": {"outputs": {
                    "pull-request-number": "", "pull-request-head-sha": "", "pull-request-commits-verified": "",
                }},
            },
        }

        def resolve(expr):
            key, *rest = expr.split(".")
            value = context[key]
            for part in rest:
                value = value[part]
            return value

        def expand(value):
            return re.sub(r"\$\{\{\s*([\w.-]+)(?:\s+\|\|\s+'(\w+)')?\s*\}\}",
                          lambda m: resolve(m[1]) or m[2] or "", value)

        job_env.update({key: expand(value) for key, value in self.job["env"].items()})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            deploy = path / "hof-deploy"
            remote = path / "remote"
            remote.mkdir()
            git_env = {
                "PATH": os.defpath,
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "Offline test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "Offline test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
            }

            def git(*args, cwd=remote):
                return subprocess.run(
                    ["git", *args], cwd=cwd, env=git_env, check=True,
                    capture_output=True, text=True, timeout=10,
                ).stdout.strip()

            git("init", "--initial-branch=main")
            values = remote / VALUES_FILE
            values.parent.mkdir(parents=True)
            values.write_text(f'image:\n  tag: "{HEAD}"\n')
            git("add", "--chmod=-x", VALUES_FILE)
            git("commit", "-m", "Baseline")
            git("clone", "--no-local", str(remote), str(deploy))
            git("checkout", "-b", BRANCH)
            values.write_text(f'image:\n  tag: "{IMAGE_TAG}"\n')
            git("add", "--chmod=+x" if change_mode else "--chmod=-x", VALUES_FILE)
            git("commit", "-m", "Promotion")
            self.pr_head = git("rev-parse", "HEAD")
            context["steps"]["change"]["outputs"]["expected_blob"] = (
                "wrong-blob" if wrong_blob else git("hash-object", VALUES_FILE)
            )
            if missing_origin:
                git("remote", "set-url", "origin", str(path / "missing"), cwd=deploy)
            info = {
                "baseRefName": "main", "headRefName": BRANCH, "headRefOid": self.pr_head,
                "isCrossRepository": False, "body": f"<!-- demo-uat-promotion sha={IMAGE_TAG} -->",
                "files": [self.file_diff], **(metadata or {}),
            }
            summary = path / "summary"
            env = self.fake_gh(path, **{
                **{key: value for key, value in git_env.items() if key != "PATH"},
                **job_env, "GITHUB_SERVER_URL": context["github"]["server_url"], "GITHUB_STEP_SUMMARY": str(summary),
                "PR_INFO": json.dumps(info),
                "SUPERSEDED": "\n".join(json.dumps([pr]) for pr in (
                    self.old_pr(41, "cd" * 20), self.old_pr(40, "de" * 20),
                )),
                **mock_env,
            })
            failure = None
            executed = []
            for step in steps[start:]:
                self.assertNotIn("continue-on-error", step)
                condition = step.get("if")
                if condition is not None:
                    match = re.fullmatch(r"([\w.-]+) == '(\w+)'", condition)
                    self.assertIsNotNone(match, f"Unsupported workflow condition: {condition}")
                    if resolve(match[1]) != match[2]:
                        continue
                if failure is not None:  # GitHub applies an implicit success() to these conditions.
                    continue
                executed.append(step["name"])
                if step is steps[start]:
                    self.assertTrue(step["uses"].startswith("peter-evans/create-pull-request@"))
                    context["steps"]["pr"]["outputs"].update({
                        "pull-request-number": pr_number, "pull-request-head-sha": self.pr_head if head is None else head,
                        "pull-request-commits-verified": commits_verified,
                    })
                    continue
                if "uses" in step:
                    self.assertEqual(step["id"], "reviewer")
                    self.assertRegex(step["uses"], r"^actions/create-github-app-token@[0-9a-f]{40}(?:\s|$)")
                    with open(env["GH_LOG"], "a") as log:
                        print(json.dumps(["token", {key: expand(value) for key, value in step["with"].items()}]), file=log)
                    if env.get("GH_FAIL") == "token":
                        failure = "Simulated token failure"
                    else:
                        context["steps"]["reviewer"] = {"outputs": {"token": REVIEWER}}
                    continue
                result = self.shell_step(step, env, expand, cwd=path / step.get("working-directory", "."))
                if result.returncode:
                    failure = result.stdout + result.stderr
            return failure, self.events(env), summary.read_text() if summary.exists() else "", executed

    def expected_events(self, method="squash"):
        return [
            [MERGER, ["pr", "view", "42", "-R", self.repo,
                      "--json", "baseRefName,headRefName,headRefOid,isCrossRepository,files,body"]],
            ["token", {"app-id": "123", "private-key": PRIVATE_KEY, "owner": "UKHomeOffice",
                       "repositories": "hof-deploy", "permission-contents": "read", "permission-pull-requests": "write"}],
            [REVIEWER, ["api", "--method", "POST", f"repos/{self.repo}/pulls/42/reviews", "-f", "event=APPROVE",
                        "-f", f"commit_id={self.pr_head}", "-f",
                        f"body=Auto-approved: demo UAT image promotion to {IMAGE_TAG} (verified single-line image.tag change)."]],
            [MERGER, ["api", "--method", "GET", "--paginate", f"repos/{self.repo}/pulls",
                      "-f", "base=main", "-f", "state=open", "-F", "per_page=100"]],
            *[[MERGER, ["pr", "close", number, "-R", self.repo, "--delete-branch",
                        "--comment", f"Superseded by #42 (demo {IMAGE_TAG})."]] for number in ("41", "40")],
            [MERGER, ["api", f"repos/{self.repo}", "--jq", ".allow_auto_merge"]],
            [MERGER, ["pr", "merge", "42", "-R", self.repo, "--auto", f"--{method}", "--match-head-commit", self.pr_head]],
        ]

    def test_verified_pr_is_approved_then_cleaned_up_then_merged(self):
        for method in ("", "merge", "rebase", "squash"):
            with self.subTest(method=method):
                failure, events, summary, _ = self.run_workflow_tail(method=method)
                self.assertIsNone(failure, failure)
                self.assertEqual(events, self.expected_events(method or "squash"))
                self.assertEqual(summary, self.link + f"Approved and requested auto-merge ({method or 'squash'}).\n")

    def test_verification_rejections_stop_before_reviewer_token_and_mutations(self):
        metadata_cases = [
            {"baseRefName": "other"},
            {"headRefName": "other"},
            {"headRefOid": IMAGE_TAG},
            {"isCrossRepository": True},
            {"body": f"<!-- demo-uat-promotion sha={HEAD} -->"},
            {"files": []},
            {"files": [self.file_diff, {**self.file_diff, "path": "other.yaml"}]},
            *[{"files": [{**self.file_diff, key: value}]} for key, value in
              (("path", "other.yaml"), ("additions", 2), ("deletions", 2))],
        ]
        cases = [
            *[({"pr_number": number}, 0, "positive integer PR number")
              for number in ("", "0", "-1", "--help", "42\n")],
            *[({"head": sha}, 0, "full 40-character hex head SHA")
              for sha in ("", HEAD[:-1], "z" * 40)],
            *[({"metadata": metadata}, 1, "does not match") for metadata in metadata_cases],
            ({"wrong_blob": True}, 1, "does not contain the expected image tag update"),
            ({"change_mode": True}, 1, "changes the expected values file mode"),
        ]
        for env, expected_calls, error in cases:
            with self.subTest(env=env):
                failure, events, summary, executed = self.run_workflow_tail(**env)
                self.assertIsNotNone(failure)
                self.assertIn(error, failure)
                self.assertEqual(events, self.expected_events()[:expected_calls])
                self.assertEqual(summary, self.link if expected_calls else "")
                self.assertEqual(executed, ["Open signed UAT promotion PR", "Verify UAT promotion PR"])

    def test_unverified_commits_stop_before_reviewer_token_and_mutations(self):
        for verified in ("false", "", "TRUE"):
            with self.subTest(commits_verified=verified):
                failure, events, summary, executed = self.run_workflow_tail(commits_verified=verified)
                self.assertIsNotNone(failure)
                self.assertIn("Promotion commit signature is not verified; refusing approval.", failure)
                self.assertEqual(events, [])
                self.assertEqual(summary, "")
                self.assertEqual(executed, ["Open signed UAT promotion PR", "Verify UAT promotion PR"])

    def test_failed_operations_do_not_run_later_operations_or_success_summary(self):
        cases = [
            ({"GH_FAIL": "verify"}, 1, "Simulated verify failure", "Verify UAT promotion PR"),
            ({"missing_origin": True}, 1, "does not appear to be a git repository", "Verify UAT promotion PR"),
            ({"GH_FAIL": "token"}, 2, "Simulated token failure", "Create hof-deploy reviewer token"),
            ({"GH_FAIL": "post"}, 3, "Simulated post failure", "Approve verified UAT promotion PR"),
            ({"GH_FAIL": "list"}, 4, "Simulated list failure", "Close superseded UAT promotion PRs"),
            ({"GH_FAIL": "close"}, 5, "Simulated close failure", "Close superseded UAT promotion PRs"),
            ({"ALLOW_AUTO_MERGE": "false"}, 7, "Enable Allow auto-merge", "Request UAT promotion auto-merge"),
            ({"GH_FAIL": "settings"}, 7, "Simulated settings failure", "Request UAT promotion auto-merge"),
            ({"GH_FAIL": "merge"}, 8, "Simulated merge failure", "Request UAT promotion auto-merge"),
        ]
        for env, expected_calls, error, last_step in cases:
            with self.subTest(env=env):
                failure, events, summary, executed = self.run_workflow_tail(**env)
                self.assertIsNotNone(failure)
                self.assertIn(error, failure)
                self.assertEqual(events, self.expected_events()[:expected_calls])
                self.assertEqual(summary, self.link)
                self.assertEqual(executed[-1], last_step)

    def test_no_change_skips_the_entire_workflow_tail(self):
        self.assertEqual(self.run_workflow_tail(changed="false"), (None, [], "", []))

    def test_cleanup_only_closes_same_service_marked_same_repo_prs(self):
        valid = self.old_pr(41, "cd" * 20)
        current = self.old_pr(42, IMAGE_TAG)
        other_service = self.old_pr(43, "de" * 20)
        other_service["head"]["ref"] = "automation/other-uat-" + "de" * 20
        fork = self.old_pr(44, "ef" * 20)
        fork["head"]["repo"]["id"] = 2
        deleted_repo = self.old_pr(45, "fa" * 20)
        deleted_repo["head"]["repo"] = None
        wrong_marker = self.old_pr(46, "ac" * 20)
        wrong_marker["body"] = "<!-- demo-uat-promotion sha=wrong -->"
        no_body = self.old_pr(47, "ad" * 20)
        no_body["body"] = None
        invalid_sha = self.old_pr(48, "short")
        for candidates in ([], [current, other_service, fork, deleted_repo, wrong_marker, no_body, invalid_sha, valid]):
            with self.subTest(candidates=candidates):
                failure, events, summary, _ = self.run_workflow_tail(SUPERSEDED=json.dumps(candidates))
                self.assertIsNone(failure, failure)
                expected = self.expected_events()
                expected[4:6] = expected[4:5] if candidates else []
                self.assertEqual(events, expected)
                self.assertIn("Approved and requested auto-merge", summary)

    def run_update(self, scenario="success"):
        """Run the workflow's update command in an isolated, entirely local hof-deploy checkout."""
        step = next(step for step in self.job["steps"] if step.get("id") == "change")
        self.assertEqual(step["if"], "steps.fresh.outputs.current == 'true'")
        self.assertEqual(step["working-directory"], "hof-deploy")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            deploy = path / step["working-directory"]
            deploy.mkdir()
            env = {
                "PATH": os.defpath, "VALUES_FILE": VALUES_FILE, "IMAGE_TAG": IMAGE_TAG,
                "BRANCH": BRANCH, "GITHUB_OUTPUT": str(path / "output"),
                "GITHUB_STEP_SUMMARY": str(path / "summary"),
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_AUTHOR_NAME": "Offline test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                "GIT_COMMITTER_NAME": "Offline test", "GIT_COMMITTER_EMAIL": "test@example.invalid",
            }

            def git(*args):
                return subprocess.run(
                    ["git", *args], cwd=deploy, env=env, check=True,
                    capture_output=True, text=True, timeout=10,
                ).stdout.strip()

            git("init", "--initial-branch=main")
            values = deploy / VALUES_FILE
            values.parent.mkdir(parents=True)
            original = f'image:\n  repository: demo\n  tag: "{HEAD}"\n'
            updated = original.replace(HEAD, IMAGE_TAG)
            values.write_text(updated if scenario == "no-change" else original)
            (deploy / "other.yaml").write_text("unchanged\n")
            if scenario == "symlink":
                values.unlink()
                values.symlink_to(deploy / "other.yaml")
            if scenario == "invalid-values":
                values.write_text("not-an-image: true\n")
            git("add", ".")
            git("commit", "-m", "Baseline")
            git("remote", "add", "origin", str(deploy))
            if scenario.startswith("existing-"):
                git("checkout", "-b", BRANCH)
                if scenario != "existing-no-diff":
                    values.write_text(updated if scenario != "existing-wrong-tag" else original.replace(HEAD, "cd" * 20))
                    if scenario == "existing-extra-file":
                        (deploy / "other.yaml").write_text("unexpected\n")
                    git("add", ".")
                    git("commit", "-m", "Existing promotion")
                git("checkout", "main")
            if scenario == "untracked":
                git("rm", "--cached", VALUES_FILE)
            elif scenario == "missing":
                values.unlink()
            elif scenario == "dirty-other-file":
                (deploy / "other.yaml").write_text("unexpected\n")
            elif scenario == "dirty-extra-line":
                values.write_text(original.replace("repository: demo", "repository: changed"))
            elif scenario == "remote-failure":
                git("remote", "remove", "origin")
            elif scenario == "invalid-tag":
                env["IMAGE_TAG"] = "invalid"
            result = self.shell_step(step, env, lambda _: MERGER, cwd=deploy)
            output = path / "output"
            outputs = dict(line.split("=", 1) for line in output.read_text().splitlines()) if output.exists() else {}
            summary = path / "summary"
            expected_blob = git("hash-object", VALUES_FILE) if values.exists() else ""
            return result, outputs, summary.read_text() if summary.exists() else "", expected_blob

    def test_update_outputs_and_existing_branch_reuse(self):
        for scenario in ("success", "existing-match"):
            with self.subTest(scenario=scenario):
                result, outputs, summary, blob = self.run_update(scenario)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(outputs, {
                    "expected_blob": blob, "expected_mode": "100644", "short_tag": IMAGE_TAG[:7], "changed": "true",
                })
                self.assertEqual(summary, "")

    def test_update_no_change_output_skips_pr_operations(self):
        result, outputs, summary, _ = self.run_update("no-change")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(outputs, {"changed": "false"})
        self.assertEqual(summary, f"No change: {VALUES_FILE} on hof-deploy main already uses {IMAGE_TAG}.\n")
        self.assertEqual(self.run_workflow_tail(changed=outputs["changed"]), (None, [], "", []))

    def test_update_guards_and_command_failures_do_not_emit_success_outputs(self):
        cases = [
            ("untracked", "did not match any file"),
            ("missing", "Expected a regular values file"),
            ("symlink", "Expected a regular values file"),
            ("invalid-values", "expected exactly one top-level"),
            ("invalid-tag", "expected a full lowercase"),
            ("dirty-other-file", "Unexpected files changed"),
            ("dirty-extra-line", "Unexpected diff size"),
            ("existing-wrong-tag", "has unexpected content"),
            ("existing-extra-file", "has unexpected content"),
            ("existing-no-diff", "has unexpected content"),
            ("remote-failure", "does not appear to be a git repository"),
        ]
        for scenario, error in cases:
            with self.subTest(scenario=scenario):
                result, outputs, summary, _ = self.run_update(scenario)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stdout + result.stderr)
                self.assertEqual(outputs, {})
                self.assertEqual(summary, "")


if __name__ == "__main__":
    unittest.main()
