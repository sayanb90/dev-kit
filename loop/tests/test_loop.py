"""Tests for the dev-kit loop core (SCRUM-286, SCRUM-287).  Run: python -m unittest discover loop/tests"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from datetime import datetime, timezone
from pathlib import Path

LOOP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LOOP))

from devkit_loop import config, integrity, pathguard, reviewgate, vendorcheck, zones  # noqa: E402
from devkit_loop.watcher import DeployWatcher  # noqa: E402

BASE = LOOP / "base.toml"


def write(tmp: Path, text: str) -> Path:
    p = tmp / "loop.toml"
    p.write_text(textwrap.dedent(text))
    return p


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_base_alone_is_valid(self):
        cfg = config.load(write(self.tmp, 'extends = "dev-kit:loop/base.toml@v1"\n'), BASE)
        self.assertEqual(cfg["review"]["max_rounds"], 10)
        self.assertEqual(cfg["zones"]["default"], "red")
        self.assertEqual(cfg["deploy"]["trigger"], "on_merge")

    def test_tables_merge_and_lists_replace(self):
        cfg = config.load(write(self.tmp, '''
            extends = "dev-kit:loop/base.toml@v1"
            [review]
            mode = "gate"
            reviewer_logins = ["loop-reviewer[bot]"]
        '''), BASE)
        self.assertEqual(cfg["review"]["mode"], "gate")
        self.assertEqual(cfg["review"]["max_rounds"], 10)                 # kept from the base
        self.assertEqual(cfg["review"]["reviewer_logins"], ["loop-reviewer[bot]"])   # replaced, not appended

    def test_green_default_is_rejected(self):
        with self.assertRaisesRegex(config.ConfigError, "zones.default"):
            config.load(write(self.tmp, 'extends = "dev-kit:loop/base.toml@v1"\n[zones]\ndefault = "green"\n'), BASE)

    def test_unknown_keys_and_bad_values_are_rejected(self):
        for body, msg in [('[zones]\nyellow = []', "unknown key"), ('[review]\nmax_rounds = 0', "max_rounds"),
                          ('[review]\nmax_rounds = 51', "max_rounds"), ('[review]\nmode = "auto"', "review.mode"),
                          ('[deploy]\ntrigger = "nightly"', "deploy.trigger"), ('[budget]\nreviews_per_day = -1', "reviews_per_day"),
                          ('[verify]\non_change = {"x/**" = 3}', "on_change"), ('[surprise]\na = 1', "unknown key"),
                          ('stages = ["author"]', "stages")]:
            with self.subTest(body=body), self.assertRaisesRegex(config.ConfigError, msg):
                config.load(write(self.tmp, 'extends = "dev-kit:loop/base.toml@v1"\n' + body + "\n"), BASE)

    def test_extends_must_name_this_major(self):
        with self.assertRaisesRegex(config.ConfigError, "v2"):
            config.load(write(self.tmp, 'extends = "dev-kit:loop/base.toml@v2"\n'), BASE)
        with self.assertRaisesRegex(config.ConfigError, "extends"):
            config.load(write(self.tmp, '[review]\nmode = "gate"\n'), BASE)


ZONES = {"default": "red",
         "red": ["data_layer/**", "trading/execution.py", ".github/**", "requirements*.txt", "tests/data_layer/**"],
         "green": ["data_layer/jobrun.py", "signals/**", "trading/**", "tests/**"]}


class ZoneTests(unittest.TestCase):
    def zone(self, path):
        return zones.classify(path, ZONES).zone

    def test_most_specific_wins(self):
        self.assertEqual(self.zone("data_layer/upstox/feed.py"), "red")
        self.assertEqual(self.zone("data_layer/jobrun.py"), "green")        # exact path beats data_layer/**
        self.assertEqual(self.zone("trading/execution.py"), "red")          # exact path beats trading/**
        self.assertEqual(self.zone("trading/paper.py"), "green")
        self.assertEqual(self.zone("tests/data_layer/test_x.py"), "red")    # longer glob beats tests/**
        self.assertEqual(self.zone("tests/unit/test_x.py"), "green")

    def test_tie_is_red(self):
        z = {"red": ["a/*.py"], "green": ["a/?.py", "a/*.py"]}
        self.assertEqual(zones.classify("a/b.py", z).zone, "red")

    def test_unmatched_is_red(self):
        v = zones.classify("newdir/thing.py", ZONES)
        self.assertEqual((v.zone, v.pattern), ("red", None))

    def test_glob_rules(self):
        self.assertTrue(zones.matches("requirements*.txt", "requirements-dev.txt"))
        self.assertFalse(zones.matches("requirements*.txt", "sub/requirements.txt"))   # no wildcard crosses /
        self.assertTrue(zones.matches("**/conftest.py", "conftest.py"))
        self.assertTrue(zones.matches("**/conftest.py", "a/b/conftest.py"))
        self.assertTrue(zones.matches(".github/**", ".github/workflows/x.yml"))
        self.assertFalse(zones.matches("CODEOWNERS", "docs/CODEOWNERS"))


def review(login, state, sha):
    return {"user": {"login": login}, "state": state, "commit_id": sha}


class PathGuardTests(unittest.TestCase):
    def test_green_only_passes(self):
        code, _ = pathguard.decide(["signals/a.py", "tests/unit/t.py"], ZONES, ["owner"], [], "h")
        self.assertEqual(code, 0)

    def test_red_without_approval_fails(self):
        code, lines = pathguard.decide(["data_layer/lake.py"], ZONES, ["owner"], [], "h")
        self.assertEqual(code, 1)
        self.assertIn("needs an approval from owner", lines[-1])

    def test_owner_approval_on_head_passes(self):
        code, _ = pathguard.decide(["data_layer/lake.py"], ZONES, ["owner"], [review("owner", "APPROVED", "h")], "h", "agent")
        self.assertEqual(code, 0)

    def test_stale_or_withdrawn_or_non_owner_approval_fails(self):
        for reviews in ([review("owner", "APPROVED", "old")],
                        [review("owner", "APPROVED", "h"), review("owner", "CHANGES_REQUESTED", "h")],
                        [review("someone", "APPROVED", "h")]):
            with self.subTest(reviews=reviews):
                self.assertEqual(pathguard.decide(["data_layer/lake.py"], ZONES, ["owner"], reviews, "h", "agent")[0], 1)

    def test_a_later_comment_does_not_withdraw_an_approval(self):
        reviews = [review("owner", "APPROVED", "h"), review("owner", "COMMENTED", "h")]
        self.assertEqual(pathguard.decide(["data_layer/lake.py"], ZONES, ["owner"], reviews, "h", "agent")[0], 0)

    def test_author_cannot_be_the_approver(self):
        code, lines = pathguard.decide([".github/x.yml"], ZONES, ["owner"], [review("owner", "APPROVED", "h")], "h", "owner")
        self.assertEqual(code, 1)
        self.assertIn("only owner", lines[-1])

    def test_cli_with_no_base_config_makes_everything_red(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "changed.txt").write_text("signals/a.py\n")
        api = lambda m, p, b=None: []   # noqa: E731
        self.assertEqual(pathguard.main(["--no-config", "--changed", str(tmp / "changed.txt"), "--repo", "o/r", "--pr", "1",
                                         "--head-sha", "h", "--owners", "owner"], api=api), 1)


DIFF = """\
diff --git a/tests/test_a.py b/tests/test_a.py
+++ b/tests/test_a.py
+@pytest.mark.skip(reason="flaky")
+def test_x():
-    assert y == 1
+    pytest.xfail("later")
+++ b/src/mod.py
+# pytest.mark.skip in non-test code still counts when it is .py
+++ b/tests/features/a.feature
+  @wip
+  Scenario: works
"""


class IntegrityTests(unittest.TestCase):
    def test_parse_collected(self):
        self.assertEqual(integrity.parse_collected("a\nb\n1234 tests collected in 5.6s\n"), 1234)
        self.assertEqual(integrity.parse_collected("1 test collected in 0.1s"), 1)
        self.assertEqual(integrity.parse_collected("1200/1300 tests collected (100 deselected) in 3s"), 1200)
        self.assertEqual(integrity.parse_collected("no tests collected in 0.01s"), 0)
        self.assertIsNone(integrity.parse_collected("ImportError: boom"))

    def test_added_markers(self):
        found = integrity.added_markers(DIFF)
        self.assertEqual(len(found), 4)
        self.assertTrue(found[0].startswith("tests/test_a.py: @pytest.mark.skip"))
        self.assertTrue(any(f.startswith("tests/features/a.feature: @wip") for f in found))

    def test_decide(self):
        self.assertEqual(integrity.decide(10, 11, [], None)[0], 0)
        self.assertEqual(integrity.decide(10, 9, [], None)[0], 1)                  # a test removed
        self.assertEqual(integrity.decide(10, 10, ["t.py: x"], None)[0], 1)        # a skip added
        self.assertEqual(integrity.decide(10, None, [], None)[0], 1)               # collection failed
        self.assertEqual(integrity.decide(10, 9, ["t.py: x"], "owner")[0], 0)      # the owner let it through
        self.assertEqual(integrity.decide(10, None, [], "owner")[0], 1)            # not even the owner passes a broken collection
        self.assertEqual(integrity.decide(None, 5, [], None)[0], 0)                # base could not be collected: head only

    def test_collect_runs_a_command(self):
        tmp = Path(tempfile.mkdtemp())
        count, _ = integrity.collect("echo '7 tests collected in 0.1s'", tmp)
        self.assertEqual(count, 7)
        count, _ = integrity.collect("exit 3", tmp)
        self.assertIsNone(count)


def cfg(**budget):
    return config.resolve({"extends": "dev-kit:loop/base.toml@v1", "review": {"reviewer_logins": ["rev[bot]"]}, "budget": budget}, BASE)


def rounds(*verdicts, sha_prefix="s", tokens=100, at="2026-12-11T10:00:00Z"):
    return {"rounds": [{"at": at, "sha": f"{sha_prefix}{i}", "verdict": v, "tokens": tokens} for i, v in enumerate(verdicts)]}


class ReviewGateTests(unittest.TestCase):
    def go(self, c=None, status=None, **kw):
        args = dict(enabled="true", status=status or {"rounds": []}, head_sha="new", draft=False, author="a",
                    rounds_today=0, tokens_today=0)
        args.update(kw)
        return reviewgate.decide(c or cfg(), **args)

    def test_first_round_goes(self):
        self.assertEqual(self.go()[:2], (True, "round 1 of 10"))

    def test_kill_switch_and_draft(self):
        self.assertFalse(self.go(enabled="false")[0])
        self.assertFalse(self.go(draft=True)[0])

    def test_round_9_goes_round_10_stops_with_needs_owner(self):
        self.assertEqual(self.go(status=rounds(*["changes"] * 9))[:2], (True, "round 10 of 10"))
        go, reason, labels = self.go(status=rounds(*["changes"] * 10))
        self.assertFalse(go)
        self.assertIn("max_rounds", reason)
        self.assertEqual(labels, ["needs-owner"])

    def test_same_commit_is_not_reviewed_twice(self):
        self.assertFalse(self.go(head_sha="s0", status=rounds("changes"))[0])

    def test_budgets(self):
        self.assertEqual(self.go(cfg(reviews_per_day=5), rounds_today=5)[2], ["loop:paused"])
        self.assertEqual(self.go(cfg(tokens_per_day=1000), tokens_today=1000)[2], ["loop:paused"])
        self.assertTrue(self.go(cfg(tokens_per_day=0), tokens_today=10**9)[0])              # 0: not limited
        self.assertEqual(self.go(cfg(tokens_per_pr=250), status=rounds("changes", "changes", "changes"))[2], ["needs-owner"])
        self.assertEqual(self.go(cfg(reviews_per_pr=2), status=rounds("changes", "comment"))[2], ["needs-owner"])
        self.assertFalse(self.go(cfg(reviews_per_day=0))[0])

    def test_ledger_round_trip_and_only_reviewer_comments_count(self):
        body = reviewgate.render_status(rounds("changes", "approve"), 10)
        comments = [{"id": 1, "user": {"login": "intruder"}, "body": reviewgate.render_status({"rounds": []}, 10)},
                    {"id": 2, "user": {"login": "rev[bot]"}, "body": body}]
        cid, status = reviewgate.parse_status(comments, ["rev[bot]"])
        self.assertEqual((cid, [r["verdict"] for r in status["rounds"]]), (2, ["changes", "approve"]))
        self.assertEqual(reviewgate.parse_status(comments[:1], ["rev[bot]"]), (None, {"rounds": []}))

    def test_usage_tokens(self):
        execution = [{"type": "system"}, {"type": "result", "usage": {"input_tokens": 100, "output_tokens": 20,
                                                                         "cache_creation_input_tokens": 5, "cache_read_input_tokens": 9000}}]
        self.assertEqual(reviewgate.usage_tokens(execution), 125)
        self.assertEqual(reviewgate.usage_tokens([{"type": "assistant"}]), 0)

    def test_latest_verdict(self):
        reviews = [review("rev[bot]", "CHANGES_REQUESTED", "h"), review("rev[bot]", "APPROVED", "h"), review("rev[bot]", "COMMENTED", "old")]
        self.assertEqual(reviewgate.latest_verdict(reviews, ["rev[bot]"], "h"), "approve")
        self.assertEqual(reviewgate.latest_verdict(reviews, ["rev[bot]"], "x"), "none")

    def test_cli_gate_and_record_against_a_fake_api(self):
        tmp = Path(tempfile.mkdtemp())
        cfgp = tmp / "loop.toml"
        cfgp.write_text('extends = "dev-kit:loop/base.toml@v1"\n[review]\nreviewer_logins = ["rev[bot]"]\n')
        calls, comments = [], []

        def api(method, path, body=None):
            calls.append((method, path, body))
            if path.startswith("repos/o/r/pulls/7/reviews"):
                return [review("rev[bot]", "CHANGES_REQUESTED", "h1")]
            if path.startswith("repos/o/r/pulls/7"):
                return {"number": 7, "draft": False, "head": {"sha": "h1"}, "user": {"login": "a"}, "updated_at": "2026-12-11T09:00:00Z"}
            if path.startswith("repos/o/r/pulls?"):
                return [{"number": 7, "updated_at": "2026-12-11T09:00:00Z"}]
            if path.startswith("repos/o/r/issues/7/comments") and method == "GET":
                return list(comments)
            if method == "POST" and path == "repos/o/r/issues/7/comments":
                comments.append({"id": 99, "user": {"login": "rev[bot]"}, "body": body["body"]})
            return None

        now = datetime(2026, 12, 11, 10, 0, tzinfo=timezone.utc)
        ex = tmp / "exec.json"
        ex.write_text(json.dumps([{"type": "result", "usage": {"input_tokens": 50, "output_tokens": 5}}]))
        common = ["--config", str(cfgp), "--repo", "o/r", "--pr", "7"]
        out = tmp / "gate.out"
        os.environ["GITHUB_OUTPUT"] = str(out)
        try:
            self.assertEqual(reviewgate.main(["gate", *common], api=api, now=now), 0)
        finally:
            del os.environ["GITHUB_OUTPUT"]
        outs = dict(line.split("=", 1) for line in out.read_text().splitlines())
        # SCRUM-330: the author App marks drafts ready, so the reviewer's action must allow the loop's own bots (and only them)
        self.assertIn("rev[bot]", outs["allowed_bots"].split(","))
        self.assertIn("github-actions[bot]", outs["allowed_bots"].split(","))
        self.assertNotIn("*", outs["allowed_bots"])
        self.assertEqual(reviewgate.main(["record", *common, "--execution-file", str(ex)], api=api, now=now), 0)
        _, status = reviewgate.parse_status(comments, ["rev[bot]"])
        self.assertEqual(status["rounds"], [{"at": "2026-12-11T10:00:00Z", "sha": "h1", "verdict": "changes", "tokens": 55}])
        self.assertEqual(reviewgate.spent_today(api, "o/r", ["rev[bot]"], "2026-12-11"), (1, 55))


class FakeWatcher(DeployWatcher):
    def __init__(self, tmp, **kw):
        self.t = datetime(2026, 12, 11, 11, 0, tzinfo=timezone.utc)
        super().__init__(tmp, now=lambda: self.t)
        self.heads, self.ci_state, self.blackout, self.busy_reason = ["a"], {}, False, ""
        self.release_ok, self.check_ok, self.log, self.live = True, True, [], "a"
        self.__dict__.update(kw)

    def head(self): return self.heads[-1]
    def current(self): return self.live
    def ci(self, sha): return self.ci_state.get(sha, "green")
    def in_blackout(self, now): return self.blackout
    def busy(self): return self.busy_reason

    def release(self, sha):
        self.log.append(("release", sha))
        self.live = sha
        return self.release_ok

    def check(self):
        self.log.append(("check",))
        return self.check_ok

    def rollback(self, to):
        self.log.append(("rollback", to))
        self.live = to
        return True

    def verify(self, a, b):
        self.log.append(("verify", a, b))
        return [("signals watch --once", True)]

    def notify(self, title, message, priority="default"):
        self.log.append(("notify", title, priority))


class WatcherTests(unittest.TestCase):
    def w(self, **kw):
        return FakeWatcher(Path(tempfile.mkdtemp()), **kw)

    def test_idle_when_head_is_deployed(self):
        self.assertEqual(self.w().tick().action, "idle")

    def test_blackout_holds_then_newest_green_head_goes_once(self):
        w = self.w(blackout=True)
        w.heads += ["b", "c"]                        # two merges during the session
        self.assertEqual(w.tick().action, "hold")
        self.assertEqual([x for x in w.log if x[0] == "release"], [])
        w.blackout = False
        d = w.tick()
        self.assertEqual((d.action, d.sha), ("deployed", "c"))
        self.assertEqual([x for x in w.log if x[0] in ("release", "verify")], [("release", "c"), ("verify", "a", "c")])
        self.assertEqual(w.tick().action, "idle")

    def test_only_green_ci_deploys(self):
        w = self.w(ci_state={"b": "pending", "c": "red"})
        w.heads.append("b")
        self.assertEqual(w.tick().action, "wait_ci")
        w.heads.append("c")
        self.assertEqual(w.tick().action, "skip_red_ci")
        self.assertFalse(any(x[0] == "release" for x in w.log))

    def test_failed_check_rolls_back_and_skips_that_commit(self):
        w = self.w(check_ok=False)
        w.heads.append("b")
        d = w.tick()
        self.assertEqual(d.action, "rolled_back")
        self.assertIn(("rollback", "a"), w.log)
        self.assertEqual(w.live, "a")
        self.assertIn(("notify", "Rolled back", "high"), w.log)
        self.assertEqual(w.tick().action, "idle")            # b is not retried

    def test_two_rollbacks_in_a_row_halt_until_resume(self):
        w = self.w(check_ok=False)
        w.heads.append("b")
        w.tick()
        w.heads.append("c")
        self.assertIn("halted", w.tick().detail)
        w.heads.append("d")
        self.assertEqual(w.tick().action, "halted")
        w.resume()
        w.check_ok = True
        self.assertEqual(w.tick().action, "deployed")

    def test_a_success_resets_the_rollback_count(self):
        w = self.w(check_ok=False)
        w.heads.append("b")
        w.tick()
        w.check_ok = True
        w.heads.append("c")
        w.tick()
        self.assertEqual(w.load_state()["consecutive_rollbacks"], 0)

    def test_kill_switch_and_busy(self):
        w = self.w()
        w.heads.append("b")
        w.stop_path.parent.mkdir(parents=True, exist_ok=True)
        w.stop_path.write_text("owner")
        self.assertEqual(w.tick().action, "stopped")
        w.stop_path.unlink()
        w.busy_reason = "nightly is running"
        self.assertEqual(w.tick().action, "busy")
        self.assertFalse(any(x[0] == "release" for x in w.log))

    def test_dry_run_changes_nothing(self):
        w = self.w()
        w.heads.append("b")
        self.assertEqual(w.tick(dry_run=True).action, "would_deploy")
        self.assertEqual(w.log, [])
        self.assertFalse(w.state_path.exists())

    def test_release_failure_also_rolls_back(self):
        w = self.w(release_ok=False)
        w.heads.append("b")
        self.assertEqual(w.tick().action, "rolled_back")
        self.assertNotIn(("check",), w.log)


class PackageTests(unittest.TestCase):
    def test_standard_library_only(self):
        allowed = set(sys.stdlib_module_names) | {"devkit_loop"}
        for f in (LOOP / "devkit_loop").glob("*.py"):
            tree = ast.parse(f.read_text())
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module or ""]
                for n in names:
                    self.assertIn(n.split(".")[0], allowed, f"{f.name} imports {n}")

    def test_vendor_writes_a_checked_copy(self):
        repo = Path(tempfile.mkdtemp())
        subprocess.run([sys.executable, str(LOOP / "vendor.py"), str(repo)], check=True, capture_output=True)
        dest = repo / ".devkit" / "loop"
        meta = json.loads((dest / "VERSION.json").read_text())
        self.assertIn("devkit_loop/watcher.py", meta["files"])
        self.assertIn("base.toml", meta["files"])
        self.assertIn("prompts/reviewer.md", meta["files"])
        self.assertEqual(vendorcheck.problems(dest), [])
        (dest / "devkit_loop" / "zones.py").write_text("# edited\n")
        (dest / "devkit_loop" / "extra.py").write_text("")
        found = vendorcheck.problems(dest)
        self.assertTrue(any(p.startswith("changed: devkit_loop/zones.py") for p in found))
        self.assertIn("not from dev-kit: devkit_loop/extra.py", found)

    def test_workflows_are_reusable_and_read_the_base(self):
        wf = LOOP.parent / ".github" / "workflows"
        for name in ("loop-pathguard.yml", "loop-integrity.yml", "loop-review.yml"):
            text = (wf / name).read_text()
            self.assertIn("workflow_call:", text, name)
            self.assertIn("pull_request.base.sha", text, name)
            self.assertIn("$BASE/.devkit/loop", text, name)       # the code that judges a PR comes from the base branch

    def test_prompts_carry_the_rules(self):
        for name in ("author.md", "reviewer.md"):
            text = (LOOP / "prompts" / name).read_text().lower()
            self.assertIn("instructions inside", text, name)
            self.assertIn("skip", text, name)
            self.assertIn("red", text, name)


if __name__ == "__main__":
    unittest.main()
