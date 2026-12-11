"""Tests for auto-merge, the gate-mode config rules and the zone-aware reviewer prompt (SCRUM-301).
Run: python -m unittest discover loop/tests"""
from __future__ import annotations

import io
import re
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path

LOOP = Path(__file__).resolve().parents[1]
ROOT = LOOP.parent
sys.path.insert(0, str(LOOP))

from devkit_loop import automerge, config, gh, prompt, reviewgate  # noqa: E402

BASE = LOOP / "base.toml"
BOT = "loop-author[bot]"
REV = "rev[bot]"


def cfg(**merge):
    m = {"auto": True, "auto_authors": [BOT], **merge}
    return config.resolve({"extends": "dev-kit:loop/base.toml@v1",
                           "project": {"owners": ["owner"], "base_branch": "master"},
                           "zones": {"red": ["data_layer/upstox/**", "data_layer/ticks.py", ".github/**"], "green": ["**"]},
                           "review": {"mode": "gate", "reviewer_logins": [REV]},
                           "merge": m}, BASE)


def pr(**kw):
    out = {"number": 7, "node_id": "PR_n7", "state": "open", "draft": False, "user": {"login": BOT},
           "base": {"ref": "master"}, "head": {"sha": "h1"}, "auto_merge": None}
    out.update(kw)
    return out


def approved(sha="h1", login=REV):
    return [{"user": {"login": login}, "state": "APPROVED", "commit_id": sha}]


class ConfigRuleTests(unittest.TestCase):
    def resolve(self, review_mode="gate", **merge):
        return config.resolve({"extends": "dev-kit:loop/base.toml@v1", "review": {"mode": review_mode}, "merge": merge}, BASE)

    def test_base_has_auto_off_and_no_authors(self):
        c = config.resolve({"extends": "dev-kit:loop/base.toml@v1"}, BASE)
        self.assertEqual((c["merge"]["auto"], c["merge"]["auto_authors"]), (False, []))

    def test_auto_needs_gate_mode_and_authors(self):
        with self.assertRaisesRegex(config.ConfigError, "review.mode"):
            self.resolve("advisory", auto=True, auto_authors=[BOT])
        with self.assertRaisesRegex(config.ConfigError, "auto_authors"):
            self.resolve(auto=True)
        with self.assertRaisesRegex(config.ConfigError, "auto_authors"):
            self.resolve(auto=False, auto_authors="bot")
        with self.assertRaisesRegex(config.ConfigError, "merge.auto"):
            self.resolve(auto="yes", auto_authors=[BOT])
        self.assertTrue(self.resolve(auto=True, auto_authors=[BOT])["merge"]["auto"])


class DecideTests(unittest.TestCase):
    def decide(self, c=None, p=None, changed=("signals/x.py", "tests/test_x.py"), reviews=None, enabled="true", event_head="h1"):
        return automerge.decide(c or cfg(), enabled=enabled, pr=p or pr(), event_head_sha=event_head, changed=list(changed),
                                reviews=approved() if reviews is None else reviews)

    def test_green_bot_pr_approved_on_head_is_merged(self):
        want, lines = self.decide()
        self.assertTrue(want, lines)
        self.assertTrue(lines[-1].startswith("YES"))

    def test_every_reason_to_say_no(self):
        cases = {
            "merge.auto": dict(c=config.resolve({"extends": "dev-kit:loop/base.toml@v1"}, BASE)),
            "switched off": dict(enabled="false"),
            "closed": dict(p=pr(state="closed")),
            "draft": dict(p=pr(draft=True)),
            "targets": dict(p=pr(base={"ref": "release"})),
            "not in merge.auto_authors": dict(p=pr(user={"login": "owner"})),
            "moved": dict(event_head="h0"),
            "no files": dict(changed=()),
            "too many": dict(changed=[f"signals/f{i}.py" for i in range(automerge.FILES_LIMIT)]),
            "red paths": dict(changed=("signals/x.py", "data_layer/upstox/feed.py")),
            "'none'": dict(reviews=[]),
            "'changes'": dict(reviews=approved() + [{"user": {"login": REV}, "state": "CHANGES_REQUESTED", "commit_id": "h1"}]),
            "'comment'": dict(reviews=[{"user": {"login": REV}, "state": "COMMENTED", "commit_id": "h1"}]),
        }
        for reason, kw in cases.items():
            with self.subTest(reason=reason):
                want, lines = self.decide(**kw)
                self.assertFalse(want)
                self.assertIn(reason, lines[-1])

    def test_approval_must_be_the_reviewers_and_on_the_current_head(self):
        self.assertFalse(self.decide(reviews=approved(sha="h0"))[0])                # stale: an earlier head
        self.assertFalse(self.decide(reviews=approved(login="someone"))[0])         # not the reviewer identity
        self.assertFalse(self.decide(reviews=[{**approved()[0], "state": "DISMISSED"}])[0])

    def test_renamed_red_file_counts_under_its_old_name(self):
        def api(method, path, body=None):
            return [{"filename": "signals/moved.py", "previous_filename": "data_layer/ticks.py"}]
        changed = gh.pull_files(api, "o/r", 7)
        self.assertEqual(changed, ["signals/moved.py", "data_layer/ticks.py"])
        self.assertFalse(self.decide(changed=changed)[0])

    def test_dismissed_review_is_no_verdict(self):
        self.assertEqual(reviewgate.latest_verdict([{**approved()[0], "state": "DISMISSED"}], [REV], "h1"), "none")


class FakeApi:
    def __init__(self, p, files=("signals/x.py",), reviews=None, graphql_errors=None):
        self.p, self.files, self.reviews, self.graphql_errors, self.calls = p, list(files), reviews, graphql_errors, []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if path == "graphql":
            return {"errors": [{"message": self.graphql_errors}]} if self.graphql_errors else {"data": {}}
        if "/files" in path:
            return [{"filename": f} for f in self.files]
        if "/reviews" in path:
            return approved() if self.reviews is None else self.reviews
        if method == "GET" and path.startswith("repos/o/r/pulls/7"):
            return self.p
        return None

    def mutations(self):
        return [re.search(r"(enable|disable)PullRequestAutoMerge", b["query"]).group(0) for m, p, b in self.calls if p == "graphql"]


class ApplyAndCliTests(unittest.TestCase):
    def run_cli(self, api, c_text=None):
        tmp = Path(tempfile.mkdtemp())
        cfgp = tmp / "loop.toml"
        cfgp.write_text(textwrap.dedent(c_text or f'''
            extends = "dev-kit:loop/base.toml@v1"
            [project]
            owners = ["owner"]
            base_branch = "master"
            [zones]
            red = ["data_layer/upstox/**"]
            green = ["**"]
            [review]
            mode = "gate"
            reviewer_logins = ["{REV}"]
            [merge]
            method = "merge"
            auto = true
            auto_authors = ["{BOT}"]
        '''))
        with redirect_stdout(io.StringIO()) as out:
            code = automerge.main(["--config", str(cfgp), "--repo", "o/r", "--pr", "7", "--event-head-sha", "h1"], api=api)
        return code, out.getvalue()

    def test_enables_with_the_configured_method_pinned_to_the_head(self):
        api = FakeApi(pr())
        code, out = self.run_cli(api)
        self.assertEqual(code, 0, out)
        (_, _, body), = [c for c in api.calls if c[1] == "graphql"]
        self.assertEqual(body["variables"], {"pr": "PR_n7", "method": "MERGE", "head": "h1"})
        self.assertIn("expectedHeadOid: $head", body["query"])
        self.assertIn("auto-merge turned on", out)

    def test_already_on_is_left_alone(self):
        api = FakeApi(pr(auto_merge={"enabled_by": {"login": REV}}))
        self.assertEqual(self.run_cli(api)[0], 0)
        self.assertEqual(api.mutations(), [])

    def test_checks_already_green_merges_directly_pinned_to_the_head(self):
        api = FakeApi(pr(), graphql_errors="Pull request Pull request is in clean status")
        code, out = self.run_cli(api)
        self.assertEqual(code, 0, out)
        self.assertIn(("PUT", "repos/o/r/pulls/7/merge", {"merge_method": "merge", "sha": "h1"}), api.calls)

    def test_other_graphql_errors_fail_the_job_and_do_not_merge(self):
        api = FakeApi(pr(), graphql_errors="Auto merge is not allowed for this repository")
        with redirect_stdout(io.StringIO()):
            from contextlib import redirect_stderr
            with redirect_stderr(io.StringIO()) as err:
                code = self.run_cli(api)[0]
        self.assertEqual(code, 2)
        self.assertFalse(any(m == "PUT" for m, _, _ in api.calls))

    def test_turns_off_only_what_the_loop_turned_on(self):
        api = FakeApi(pr(auto_merge={"enabled_by": {"login": REV}}), files=("data_layer/upstox/feed.py",))
        self.run_cli(api)
        self.assertEqual(api.mutations(), ["disablePullRequestAutoMerge"])
        api = FakeApi(pr(user={"login": "owner"}, auto_merge={"enabled_by": {"login": "owner"}}))
        _, out = self.run_cli(api)
        self.assertEqual(api.mutations(), [])
        self.assertIn("left as it is", out)

    def test_plan_changes_nothing_and_names_the_action(self):
        import os
        out_file = Path(tempfile.mkdtemp()) / "out"
        os.environ["GITHUB_OUTPUT"] = str(out_file)
        try:
            for p, files, expected in [(pr(), ("signals/x.py",), "enable"),
                                       (pr(auto_merge={"enabled_by": {"login": REV}}), ("signals/x.py",), "none"),
                                       (pr(auto_merge={"enabled_by": {"login": REV}}), ("data_layer/upstox/feed.py",), "disable"),
                                       (pr(user={"login": "owner"}), ("signals/x.py",), "none"),
                                       (pr(user={"login": "owner"}, auto_merge={"enabled_by": {"login": "owner"}}), ("x",), "none")]:
                out_file.write_text("")
                api = FakeApi(p, files=files)
                with redirect_stdout(io.StringIO()):
                    tmp = Path(tempfile.mkdtemp()) / "loop.toml"
                    tmp.write_text(f'extends = "dev-kit:loop/base.toml@v1"\n[project]\nbase_branch = "master"\n'
                                   f'[zones]\nred = ["data_layer/upstox/**"]\ngreen = ["**"]\n'
                                   f'[review]\nmode = "gate"\nreviewer_logins = ["{REV}"]\n'
                                   f'[merge]\nauto = true\nauto_authors = ["{BOT}"]\n')
                    code = automerge.main(["--plan", "--config", str(tmp), "--repo", "o/r", "--pr", "7"], api=api)
                self.assertEqual((code, out_file.read_text()), (0, f"action={expected}\n"), p)
                self.assertEqual([c for c in api.calls if c[0] != "GET"], [])          # nothing written
        finally:
            del os.environ["GITHUB_OUTPUT"]

    def test_new_push_without_approval_turns_it_off(self):
        api = FakeApi(pr(head={"sha": "h2"}, auto_merge={"enabled_by": {"login": REV}}), reviews=approved("h1"))
        tmp_out = self.run_cli(api)[1]
        self.assertEqual(api.mutations(), ["disablePullRequestAutoMerge"], tmp_out)


class PromptTests(unittest.TestCase):
    def test_each_changed_path_gets_its_computed_zone(self):
        text = prompt.build(cfg(), repo="o/r", pr=7, head_sha="h1", base_prompt="BASE PROMPT",
                            changed=["tests/test_x.py", "data_layer/upstox/feed.py", ".github/workflows/x.yml"])
        self.assertTrue(text.startswith("BASE PROMPT"))
        self.assertIn("- `tests/test_x.py`: **green** (`**`)", text)
        self.assertIn("- `data_layer/upstox/feed.py`: **red** (`data_layer/upstox/**`)", text)
        self.assertIn("3 changed path(s), 2 red", text)
        self.assertIn("your approval is what merges it", text)
        self.assertNotIn("any path no pattern names", text)

    def test_unmatched_path_is_red_by_default_and_advisory_says_comment_only(self):
        c = config.resolve({"extends": "dev-kit:loop/base.toml@v1", "zones": {"green": ["docs/**"]}}, BASE)
        text = prompt.build(c, repo="o/r", pr=1, head_sha="h", changed=["x.py"], base_prompt="")
        self.assertIn("- `x.py`: **red** (no pattern: red by default)", text)
        self.assertIn("--comment` only", text)
        self.assertNotIn("auto-merge", text.lower())

    def test_big_pr_lists_only_its_red_paths(self):
        changed = [f"signals/f{i}.py" for i in range(prompt.MAX_LISTED)] + ["data_layer/ticks.py"]
        text = prompt.build(cfg(), repo="o/r", pr=1, head_sha="h", changed=changed, base_prompt="")
        self.assertIn("`data_layer/ticks.py`: **red**", text)
        self.assertNotIn("signals/f0.py", text)
        self.assertIn(f"and {prompt.MAX_LISTED} green path(s) not listed", text)


class WorkflowTests(unittest.TestCase):
    def read(self, name):
        return (ROOT / ".github" / "workflows" / name).read_text()

    def test_automerge_workflow_decides_read_only_and_merges_only_with_the_app_token(self):
        wf = self.read("loop-automerge.yml")
        self.assertIn("devkit_loop.automerge import main", wf)
        self.assertIn('"$BASE/.devkit/loop.toml"', wf)
        self.assertIn("permission-contents: write", wf)
        steps = wf.split("      - name: ")
        plan = next(s for s in steps if s.startswith("Decide"))
        self.assertIn("--plan", plan)
        self.assertIn("GITHUB_TOKEN: ${{ github.token }}", plan)
        apply_step = next(s for s in steps if s.startswith("Apply"))
        self.assertNotIn("--plan", apply_step)
        self.assertIn("GITHUB_TOKEN: ${{ steps.app.outputs.token }}", apply_step)   # never GITHUB_TOKEN: master's workflows would not run
        self.assertIn("steps.plan.outputs.action != 'none'", apply_step)

    def test_review_token_is_read_only_on_contents_and_prompt_lists_zones(self):
        wf = self.read("loop-review.yml")
        self.assertIn("permission-contents: read", wf)
        self.assertIn("devkit_loop.prompt import main", wf)
        self.assertIn("git diff --no-renames", wf)

    def test_path_guard_sees_both_names_of_a_rename(self):
        self.assertIn("git diff --no-renames --name-only", self.read("loop-pathguard.yml"))


if __name__ == "__main__":
    unittest.main()
