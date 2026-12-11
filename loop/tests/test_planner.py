"""Planner, goal format, dependency-aware dispatch and deploy reports (SCRUM-302), against fake Jira and GitHub APIs."""
from __future__ import annotations

import copy
import io
import json
import re
import sys
import tempfile
import unittest
import urllib.parse
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from devkit_loop import config, deps, dispatcher, goals, jira, planner, watcher  # noqa: E402
from devkit_loop.planner import Live, Snapshot  # noqa: E402

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
OWNER = "acct-owner"
LOOPBOT = "acct-loop"
GOAL = "SCRUM-400"
REPO = "o/r"
DESC = """## Goal
Track 1 coverage is complete.

## Done check
- Condition: coverage is at least 90%
- Command: `python -m signals coverage --min 0.9`
- Runs on: ci
"""


def cfg(**plan):
    c = config.merge(config.read_toml(config.DEFAULT_BASE), {
        "project": {"jira": "SCRUM", "label": "jarvis", "jira_site": "https://example.atlassian.net", "base_branch": "master"},
        "dispatch": {"author_logins": ["loop-author[bot]"]},
        "plan": {"approvers": [OWNER], "writers": [LOOPBOT, OWNER], "assignee": OWNER, **plan},
    })
    return config.validate(c)


def ticket(i, blocked_by=(), owner="author", files=(), zone="green", status="planned", key=None):
    return {"id": i, "key": key, "summary": f"Do {i}", "acceptance": [f"{i} works"], "zone": zone, "owner": owner,
            "files": list(files), "blocked_by": list(blocked_by), "status": status, "why": f"because {i}"}


def proposal(*tickets, statement="Track 1 coverage is complete.", command="python -m signals coverage --min 0.9", runs_on="ci"):
    return {"statement": statement, "done_check": {"condition": "coverage >= 90%", "command": command, "runs_on": runs_on},
            "tickets": [copy.deepcopy(t) for t in tickets], "notes": ""}


def plan_obj(*tickets, revision=1, status="proposed", **kw):
    return {**proposal(*tickets, **kw), "kind": goals.PLAN, "version": 1, "goal": GOAL, "revision": revision, "status": status}


def at(hours_ago):
    return planner.iso(NOW - timedelta(hours=hours_ago))


def snap(plans=(), approvals=(), labels=("jarvis", "loop:goal", "loop:approved"), state=None, tickets=(), live_sha=None,
         checks=(), goal_tokens=0, description=DESC, outside=None):
    return Snapshot(goal=GOAL, labels=list(labels), description=description,
                    plans=[{"plan": p, "at": a, "id": str(n)} for n, (p, a) in enumerate(plans, 1)],
                    approvals=list(approvals), state=state or {}, tickets={t.key: t for t in tickets}, live_sha=live_sha,
                    checks=list(checks), goal_tokens=goal_tokens, outside=outside or {})


def ops(out, op):
    return [a for a in out.actions if a["op"] == op]


def labelled(out, label):
    return sorted(a["key"] for a in ops(out, "labels") if label in a.get("add", []))


# ================================================================================================ the goal format

class GoalFormatTests(unittest.TestCase):
    def test_done_check_from_markdown_and_jira_wiki(self):
        self.assertEqual(goals.done_check(DESC), {"condition": "coverage is at least 90%",
                                                 "command": "python -m signals coverage --min 0.9", "runs_on": "ci"})
        wiki = "h2. Goal\nx\n\nh2. Done check\n* Condition: rows exist\n* Command: {{python -m x check}}\n* Runs on: vps (the box)\n"
        self.assertEqual(goals.done_check(wiki), {"condition": "rows exist", "command": "python -m x check", "runs_on": "vps"})
        self.assertEqual(goals.statement(DESC), "Track 1 coverage is complete.")

    def test_a_goal_without_a_done_check_command_has_none(self):
        self.assertIsNone(goals.done_check("## Goal\nsomething\n"))
        self.assertIsNone(goals.done_check("## Done check\n- Condition: it works\n"))
        self.assertIsNone(goals.done_check("## Done check\n- Command: `x`\n- Runs on: laptop\n"))

    def test_json_blocks_from_fences_and_jira_code_macros(self):
        text = 'a\n```json\n{"kind": "devkit-loop:plan", "n": 1}\n```\nb {code:json}\n{"kind": "devkit-loop:state"}\n{code} ```\nnot json\n```'
        kinds = sorted(b["kind"] for b in goals.blocks(text))
        self.assertEqual(kinds, ["devkit-loop:plan", "devkit-loop:state"])
        self.assertEqual(goals.of_kind(goals.render({"kind": goals.CHECK, "sha": "a"}), goals.CHECK)["sha"], "a")

    def test_validate_accepts_a_good_plan(self):
        self.assertEqual(goals.validate(plan_obj(ticket("t1"), ticket("t2", ["t1"])), goal=GOAL, max_tickets=5), [])

    def test_validate_names_every_problem(self):
        bad = plan_obj(ticket("t1", ["t9"]), {**ticket("t2"), "acceptance": [], "zone": "blue", "owner": "bob"})
        bad["done_check"] = {"condition": "x", "command": "", "runs_on": "ci"}
        errs = " | ".join(goals.validate(bad, goal=GOAL))
        for words in ("done_check needs a command", "unknown ticket 't9'", "acceptance criterion", "zone must be", "owner must be"):
            self.assertIn(words, errs)

    def test_validate_refuses_cycles_and_too_many_tickets(self):
        cyc = plan_obj(ticket("a", ["b"]), ticket("b", ["a"]))
        self.assertIn("cycle", " ".join(goals.validate(cyc)))
        many = plan_obj(*[ticket(f"t{i}") for i in range(4)])
        self.assertIn("plan.max_tickets (3)", " ".join(goals.validate(many, max_tickets=3)))

    def test_order_puts_blockers_first(self):
        self.assertEqual(goals.order(plan_obj(ticket("c", ["b"]), ticket("b", ["a"]), ticket("a"))), ["a", "b", "c"])

    def test_overlaps(self):
        self.assertTrue(goals.overlaps(["signals/**"], ["signals/coverage.py"]))
        self.assertTrue(goals.overlaps(["signals/coverage.py"], ["signals/coverage.py"]))
        self.assertTrue(goals.overlaps(["signals/"], ["signals/a/b.py"]))
        self.assertTrue(goals.overlaps(["**/conftest.py"], ["webapp/x.py"]))          # a leading wildcard overlaps everything
        self.assertFalse(goals.overlaps(["signals/a.py"], ["signals/ab.py"]))
        self.assertFalse(goals.overlaps(["signals/**"], ["webapp/app.py"]))
        self.assertFalse(goals.overlaps([], ["webapp/app.py"]))

    def test_diff(self):
        old = plan_obj(ticket("t1"), ticket("t2"))
        new = plan_obj(ticket("t1"), ticket("t2", status="cancelled"), ticket("t3"))
        self.assertEqual(goals.diff(old, new), {"added": ["t3"], "cancelled": ["t2"], "dropped": [], "goal_changed": False})
        self.assertTrue(goals.diff(old, plan_obj(ticket("t1"), ticket("t2"), command="other"))["goal_changed"])
        self.assertEqual(goals.diff(old, plan_obj(ticket("t1")))["dropped"], ["t2"])


class PlanConfigTests(unittest.TestCase):
    def test_plan_keys_are_validated(self):
        for bad, words in (({"max_tickets": 0}, "plan.max_tickets"), ({"approvers": "me"}, "plan.approvers"),
                           ({"require_deployed": "yes"}, "plan.require_deployed"), ({"goal_label": "a b"}, "plan.goal_label"),
                           ({"approved_label": "loop:ready"}, "must differ"), ({"surprise": 1}, "unknown key")):
            with self.assertRaises(config.ConfigError) as e:
                cfg(**bad)
            self.assertIn(words, str(e.exception))

    def test_base_defaults(self):
        p = cfg()["plan"]
        self.assertEqual((p["max_tickets"], p["max_new_without_approval"], p["require_deployed"]), (12, 2, True))


# ================================================================================================ the decision

class FirstPlanTests(unittest.TestCase):
    def test_no_done_check_asks_once_and_never_plans(self):
        out = planner.step(cfg(), snap(description="## Goal\nx\n"), now=NOW)
        self.assertEqual(out.need, "")
        self.assertEqual(len(ops(out, "comment")), 1)
        self.assertTrue(out.state["asked_done_check"])
        again = planner.step(cfg(), snap(description="## Goal\nx\n", state=out.state), now=NOW)
        self.assertEqual(again.actions, [])

    def test_no_plan_asks_the_model(self):
        out = planner.step(cfg(), snap(), now=NOW)
        self.assertEqual(out.need, "plan")
        self.assertEqual(out.context["done_check"]["command"], "python -m signals coverage --min 0.9")
        self.assertEqual(out.actions, [])

    def test_the_first_plan_is_posted_as_proposed_and_creates_nothing(self):
        out = planner.step(cfg(), snap(), now=NOW, proposal=proposal(ticket("t1"), ticket("t2", ["t1"])), proposal_tokens=500)
        (p,) = ops(out, "plan")
        self.assertEqual((p["plan"]["revision"], p["plan"]["status"], p["plan"]["goal"]), (1, "proposed", GOAL))
        self.assertEqual([t["key"] for t in p["plan"]["tickets"]], [None, None])
        self.assertEqual(ops(out, "create"), [])
        self.assertEqual(labelled(out, "loop:ready"), [])
        self.assertIn({"op": "labels", "key": GOAL, "add": [], "remove": ["loop:approved"]}, out.actions)
        self.assertEqual(out.state["tokens"], 500)

    def test_keys_never_come_from_the_model(self):
        out = planner.step(cfg(), snap(), now=NOW, proposal=proposal(ticket("t1", key="SCRUM-1")))
        self.assertIsNone(ops(out, "plan")[0]["plan"]["tickets"][0]["key"])

    def test_an_invalid_proposal_is_refused_then_pauses_the_goal(self):
        out = planner.step(cfg(), snap(), now=NOW, proposal={"tickets": []})
        self.assertEqual(ops(out, "plan"), [])
        self.assertEqual(out.state["bad_proposals"], 1)
        out2 = planner.step(cfg(), snap(state=out.state), now=NOW, proposal={"kind": "not JSON"})
        self.assertIn(GOAL, labelled(out2, "loop:paused"))


class ApprovalTests(unittest.TestCase):
    P = plan_obj(ticket("t1"), ticket("t2", ["t1"]))

    def test_nothing_happens_before_the_owner_approves(self):
        for approvals, labels in (([], ("jarvis", "loop:goal", "loop:approved")),             # label, but no approval event
                                  ([at(5)], ("jarvis", "loop:goal", "loop:approved")),        # approved before this revision
                                  ([at(1)], ("jarvis", "loop:goal"))):                        # approved, then label removed
            out = planner.step(cfg(), snap(plans=[(self.P, at(2))], approvals=approvals, labels=labels), now=NOW)
            self.assertEqual(out.actions, [], (approvals, labels))
            self.assertIn("waits for the owner", out.summary[-1])

    def test_approval_after_the_revision_creates_the_tickets_in_order_with_links(self):
        out = planner.step(cfg(), snap(plans=[(self.P, at(2))], approvals=[at(1)]), now=NOW)
        self.assertEqual([a["id"] for a in ops(out, "create")], ["t1", "t2"])
        self.assertEqual(ops(out, "link"), [{"op": "link", "blocker": "t1", "blocked": "t2"}])
        self.assertEqual(labelled(out, "loop:ready"), [])                       # offered next tick, once the keys exist
        self.assertEqual(out.state["approved_at"], planner.iso(NOW))

    def test_too_many_tickets_pauses_instead_of_creating(self):
        out = planner.step(cfg(max_tickets=1), snap(plans=[(self.P, at(2))], approvals=[at(1)]), now=NOW)
        self.assertEqual(ops(out, "create"), [])
        self.assertIn(GOAL, labelled(out, "loop:paused"))

    def test_applied_revisions_need_no_new_approval(self):
        applied = plan_obj(ticket("t1"), ticket("t2", ["t1"]), ticket("t3"), revision=2, status="applied")
        out = planner.step(cfg(), snap(plans=[(self.P, at(3)), (applied, at(1))], approvals=[at(2)],
                                       state={"keys": {"t1": "SCRUM-1", "t2": "SCRUM-2"}, "approved_at": at(2)}), now=NOW)
        self.assertEqual([a["id"] for a in ops(out, "create")], ["t3"])


def keyed_snap(plan, tickets, state=None, **kw):
    st = {"keys": {t["id"]: f"SCRUM-{n}" for n, t in enumerate(plan["tickets"], 1)}, "approved_at": at(1), **(state or {})}
    return snap(plans=[(plan, at(3))], approvals=[at(2)], state=st, tickets=tickets, **kw)


class SequencingTests(unittest.TestCase):
    P = plan_obj(ticket("t1", files=["signals/coverage.py"]), ticket("t2", ["t1"], files=["signals/report.py"]),
                 ticket("t3", owner="vision"), ticket("t4", files=["signals/coverage.py"]))

    def test_unblocked_tickets_are_offered_blocked_ones_wait_vision_gets_its_own_label(self):
        out = planner.step(cfg(), keyed_snap(self.P, [Live(f"SCRUM-{n}") for n in range(1, 5)]), now=NOW)
        self.assertEqual(labelled(out, "loop:ready"), ["SCRUM-1"])                       # t4 overlaps t1's files: waits
        self.assertEqual(labelled(out, "loop:vision-ready"), ["SCRUM-3"])
        self.assertTrue(any(a["key"] == "SCRUM-3" for a in ops(out, "comment")))
        self.assertIn("SCRUM-4 waits: its files overlap", " ".join(out.summary))

    def test_merged_is_not_enough_it_must_be_deployed(self):
        tickets = [Live("SCRUM-1", category="indeterminate", merged=True, why="merged, not deployed"), Live("SCRUM-2"),
                   Live("SCRUM-3", labels=["loop:vision-ready"]), Live("SCRUM-4")]
        out = planner.step(cfg(), keyed_snap(self.P, tickets), now=NOW)
        self.assertEqual(labelled(out, "loop:ready"), [])                                # t2 blocked, t4 overlaps t1

    def test_once_deployed_the_next_ticket_is_offered(self):
        tickets = [Live("SCRUM-1", category="done", done=True, merged=True), Live("SCRUM-2"),
                   Live("SCRUM-3", labels=["loop:vision-ready"]), Live("SCRUM-4")]
        out = planner.step(cfg(), keyed_snap(self.P, tickets, state={"checked_sha": "abc"}, live_sha="abc"), now=NOW)
        self.assertEqual(labelled(out, "loop:ready"), ["SCRUM-2", "SCRUM-4"])

    def test_a_jira_blocker_outside_the_goal_holds_the_ticket(self):
        p = plan_obj(ticket("t1"))
        out = planner.step(cfg(), keyed_snap(p, [Live("SCRUM-1", blockers=["SCRUM-77"])], outside={"SCRUM-77": False}), now=NOW)
        self.assertEqual(labelled(out, "loop:ready"), [])
        out = planner.step(cfg(), keyed_snap(p, [Live("SCRUM-1", blockers=["SCRUM-77"])], outside={"SCRUM-77": True}), now=NOW)
        self.assertEqual(labelled(out, "loop:ready"), ["SCRUM-1"])

    def test_tickets_already_offered_taken_or_held_are_left_alone(self):
        p = plan_obj(ticket("t1"), ticket("t2"), ticket("t3"), ticket("t4"))
        tickets = [Live("SCRUM-1", labels=["loop:ready"]), Live("SCRUM-2", pr_open=True), Live("SCRUM-3", labels=["needs-owner"]),
                   Live("SCRUM-4", category="indeterminate")]
        out = planner.step(cfg(), keyed_snap(p, tickets), now=NOW)
        self.assertEqual(labelled(out, "loop:ready"), [])

    def test_cancelled_tickets_are_unlabelled_once(self):
        p = plan_obj(ticket("t1"), ticket("t2", status="cancelled"), revision=2, status="applied")
        out = planner.step(cfg(), keyed_snap(p, [Live("SCRUM-1", labels=["loop:ready"]), Live("SCRUM-2", labels=["loop:ready"])]),
                           now=NOW)
        self.assertIn({"op": "labels", "key": "SCRUM-2", "add": ["loop:cancelled"], "remove": ["loop:ready", "loop:vision-ready"]},
                      out.actions)
        again = planner.step(cfg(), keyed_snap(p, [Live("SCRUM-1", labels=["loop:ready"])], state=out.state), now=NOW)
        self.assertFalse(any(a.get("key") == "SCRUM-2" for a in again.actions))


class DoneCheckTests(unittest.TestCase):
    P = plan_obj(ticket("t1"), ticket("t2", ["t1"]))
    LANDED = [Live("SCRUM-1", category="done", done=True, merged=True), Live("SCRUM-2")]

    def test_a_new_live_commit_after_a_landing_asks_for_the_check(self):
        out = planner.step(cfg(), keyed_snap(self.P, self.LANDED, live_sha="abc123"), now=NOW)
        self.assertEqual((out.need, out.check), ("check", {"command": "python -m signals coverage --min 0.9", "sha": "abc123"}))

    def test_no_check_before_anything_landed_or_twice_on_one_commit(self):
        out = planner.step(cfg(), keyed_snap(self.P, [Live("SCRUM-1"), Live("SCRUM-2")], live_sha="abc"), now=NOW)
        self.assertEqual(out.need, "")
        out = planner.step(cfg(), keyed_snap(self.P, self.LANDED, state={"checked_sha": "abc"}, live_sha="abc"), now=NOW)
        self.assertEqual(out.need, "")

    def test_a_pass_posts_evidence_labels_goal_met_and_never_moves_to_done(self):
        out = planner.step(cfg(), keyed_snap(self.P, self.LANDED, live_sha="abc"), now=NOW,
                           check={"sha": "abc", "passed": True, "output": "coverage 93%"})
        self.assertEqual(labelled(out, "loop:goal-met"), [GOAL])
        self.assertIn("coverage 93%", ops(out, "comment")[0]["body"])
        self.assertFalse(any(a["op"] not in ("comment", "labels") for a in out.actions))
        self.assertEqual(out.state["checked_sha"], "abc")

    def test_a_pass_stops_offering_tickets_that_have_not_started(self):
        p = plan_obj(ticket("t1"), ticket("t2"), ticket("t3"))
        tickets = [Live("SCRUM-1", category="done", done=True), Live("SCRUM-2", labels=["loop:ready"]),
                   Live("SCRUM-3", labels=["loop:ready"], pr_open=True)]
        out = planner.step(cfg(), keyed_snap(p, tickets, live_sha="abc"), now=NOW, check={"sha": "abc", "passed": True})
        removed = sorted(a["key"] for a in ops(out, "labels") if "loop:ready" in a.get("remove", []))
        self.assertEqual(removed, ["SCRUM-2"])                                           # SCRUM-3 has a PR: the owner decides

    def test_a_result_for_another_commit_is_ignored(self):
        out = planner.step(cfg(), keyed_snap(self.P, self.LANDED, live_sha="abc"), now=NOW, check={"sha": "old", "passed": True})
        self.assertEqual(labelled(out, "loop:goal-met"), [])

    def test_a_vps_check_is_asked_once_and_read_from_a_checker_comment(self):
        p = plan_obj(ticket("t1"), ticket("t2", ["t1"]), runs_on="vps")
        out = planner.step(cfg(), keyed_snap(p, self.LANDED, live_sha="abc"), now=NOW)
        self.assertEqual(out.need, "")
        self.assertIn("done check due", ops(out, "comment")[0]["body"])
        again = planner.step(cfg(), keyed_snap(p, self.LANDED, state=out.state, live_sha="abc"), now=NOW)
        self.assertEqual(ops(again, "comment"), [])
        done = planner.step(cfg(), keyed_snap(p, self.LANDED, state=out.state, live_sha="abc",
                                              checks=[{"sha": "abc", "passed": True, "output": "ok"}]), now=NOW)
        self.assertEqual(labelled(done, "loop:goal-met"), [GOAL])


class ReplanTests(unittest.TestCase):
    P = plan_obj(ticket("t1"), ticket("t2"))
    ALL_DONE = [Live("SCRUM-1", category="done", done=True), Live("SCRUM-2", category="done", done=True)]

    def failed_check(self):
        return keyed_snap(self.P, self.ALL_DONE, state={"checked_sha": "abc", "last_check": {"sha": "abc", "passed": False}},
                          live_sha="abc")

    def test_every_ticket_landed_and_the_check_still_fails_asks_for_a_replan_once(self):
        out = planner.step(cfg(), self.failed_check(), now=NOW)
        self.assertEqual(out.need, "replan")
        self.assertIn("done check fails", out.context["reasons"][0])
        applied = planner.step(cfg(), self.failed_check(), now=NOW, proposal=proposal(ticket("t1"), ticket("t2"), ticket("t3")))
        self.assertEqual(ops(applied, "plan")[0]["plan"]["status"], "applied")
        self.assertEqual(applied.state["replanned_for"], "abc")
        st = {**applied.state}
        later = planner.step(cfg(), keyed_snap(self.P, self.ALL_DONE, state=st, live_sha="abc"), now=NOW)
        self.assertEqual(later.need, "")

    def test_a_failed_ticket_asks_for_a_replan_and_is_handled_once(self):
        s = keyed_snap(self.P, [Live("SCRUM-1", pr_open=True, pr_labels=["needs-owner"]), Live("SCRUM-2")])
        out = planner.step(cfg(), s, now=NOW)
        self.assertEqual(out.need, "replan")
        self.assertIn("SCRUM-1", out.context["reasons"][0])
        done = planner.step(cfg(), s, now=NOW, proposal=proposal(ticket("t1"), ticket("t2"), ticket("t1b", ["t1"])))
        self.assertEqual(done.state["handled"], ["SCRUM-1"])
        again = planner.step(cfg(), keyed_snap(self.P, [Live("SCRUM-1", pr_open=True, pr_labels=["needs-owner"]), Live("SCRUM-2")],
                                               state=done.state), now=NOW)
        self.assertEqual(again.need, "")

    def test_replan_on_merge_is_off_by_default_and_works_when_on(self):
        s = keyed_snap(self.P, [Live("SCRUM-1", category="done", done=True), Live("SCRUM-2")],
                       state={"checked_sha": "abc"}, live_sha="abc")
        self.assertEqual(planner.step(cfg(), s, now=NOW).need, "")
        out = planner.step(cfg(replan_on_merge=True), s, now=NOW)
        self.assertEqual((out.need, out.context["reasons"]), ("replan", ["landed: SCRUM-1"]))

    def test_a_landing_stays_unrecorded_until_its_replan_is_handled(self):
        s = keyed_snap(self.P, [Live("SCRUM-1", category="done", done=True), Live("SCRUM-2")],
                       state={"checked_sha": "abc"}, live_sha="abc")
        out = planner.step(cfg(replan_on_merge=True), s, now=NOW)                        # apply without a proposal (model failed)
        self.assertNotIn("SCRUM-1", (out.state or {}).get("done", []))
        out = planner.step(cfg(), s, now=NOW)                                             # no replan needed: recorded
        self.assertEqual(out.state["done"], ["SCRUM-1"])

    def test_a_large_replan_goes_back_to_the_owner(self):
        out = planner.step(cfg(), self.failed_check(), now=NOW,
                           proposal=proposal(ticket("t1"), ticket("t2"), ticket("t3"), ticket("t4"), ticket("t5")))
        (p,) = ops(out, "plan")
        self.assertEqual((p["plan"]["status"], p["plan"]["revision"]), ("proposed", 2))
        self.assertIn({"op": "labels", "key": GOAL, "add": [], "remove": ["loop:approved"]}, out.actions)
        self.assertEqual([t["key"] for t in p["plan"]["tickets"]], ["SCRUM-1", "SCRUM-2", None, None, None])

    def test_changing_the_done_check_goes_back_to_the_owner(self):
        out = planner.step(cfg(), self.failed_check(), now=NOW, proposal=proposal(ticket("t1"), ticket("t2"), command="true"))
        self.assertEqual(ops(out, "plan")[0]["plan"]["status"], "proposed")

    def test_cancelling_work_in_flight_goes_back_to_the_owner(self):
        s = keyed_snap(self.P, [Live("SCRUM-1", pr_open=True, pr_labels=["needs-owner"]), Live("SCRUM-2", pr_open=True)])
        out = planner.step(cfg(), s, now=NOW, proposal=proposal(ticket("t1"), ticket("t2", status="cancelled")))
        self.assertEqual(ops(out, "plan")[0]["plan"]["status"], "proposed")
        self.assertIn("cancels in-flight t2", ops(out, "plan")[0]["why"])

    def test_dropping_a_ticket_is_refused(self):
        out = planner.step(cfg(), self.failed_check(), now=NOW, proposal=proposal(ticket("t1")))
        self.assertEqual(ops(out, "plan"), [])
        self.assertIn("drops ticket(s) t2", out.summary[-1])


class LimitTests(unittest.TestCase):
    P = plan_obj(ticket("t1"))

    def test_the_token_limit_pauses_the_goal(self):
        out = planner.step(cfg(tokens=1000), keyed_snap(self.P, [Live("SCRUM-1")], state={"tokens": 400}, goal_tokens=600), now=NOW)
        self.assertIn(GOAL, labelled(out, "loop:paused"))
        self.assertIn("plan.tokens", ops(out, "comment")[0]["body"])
        self.assertEqual(labelled(out, "loop:ready"), [])

    def test_the_day_limit_pauses_the_goal(self):
        out = planner.step(cfg(max_days=3), keyed_snap(self.P, [Live("SCRUM-1")], state={"approved_at": at(24 * 4)}), now=NOW)
        self.assertIn(GOAL, labelled(out, "loop:paused"))

    def test_paused_met_or_switched_off_does_nothing(self):
        for labels in (("loop:goal", "loop:paused"), ("loop:goal", "loop:goal-met")):
            out = planner.step(cfg(), snap(labels=labels), now=NOW)
            self.assertEqual((out.need, out.actions), ("", []))
        out = planner.step(cfg(), snap(), now=NOW, enabled="false")
        self.assertEqual((out.need, out.actions), ("", []))


class FromExecutionTests(unittest.TestCase):
    def test_the_last_plan_block_of_the_final_answer_and_the_tokens(self):
        answer = "thinking\n```json\n{\"tickets\": [1]}\n```\nfinal:\n```json\n" + json.dumps(proposal(ticket("t1"))) + "\n```"
        execution = [{"type": "assistant"}, {"type": "result", "result": answer,
                                             "usage": {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": 1}}]
        prop, tokens = planner.from_execution(execution)
        self.assertEqual((prop["tickets"][0]["id"], tokens), ("t1", 16))
        self.assertEqual(planner.from_execution([{"type": "result", "result": "no plan"}])[0], {"kind": "no plan in the model's answer"})


# ================================================================================================ fakes for the end-to-end runs

class FakeJira:
    """Just enough of Jira Cloud: issues, comments, changelog, labels, links, create, search."""

    def __init__(self, actor=LOOPBOT):
        self.actor = actor
        self.issues: dict[str, dict] = {}
        self.comments: dict[str, list[dict]] = {}
        self.log: dict[str, list[dict]] = {}
        self.calls: list[tuple] = []
        self.next = 500
        self.clock = NOW - timedelta(hours=10)

    def tick(self):
        self.clock += timedelta(minutes=1)
        return self.clock.strftime("%Y-%m-%dT%H:%M:%S.000+0000")

    def add(self, key, *, labels=(), description="", category="new", parent=None, issuetype="Task"):
        self.issues[key] = {"key": key, "labels": list(labels), "description": description, "category": category,
                            "links": [], "parent": parent, "issuetype": issuetype}

    def set_labels(self, key, labels, by):
        before = " ".join(self.issues[key]["labels"])
        self.issues[key]["labels"] = list(labels)
        self.log.setdefault(key, []).append({"author": {"accountId": by}, "created": self.tick(),
                                             "items": [{"field": "labels", "fromString": before, "toString": " ".join(labels)}]})

    def view(self, key):
        i = self.issues[key]
        links = []
        for kind, other in i["links"]:
            o = self.issues[other]
            links.append({"type": {"name": "Blocks"}, kind: {"key": other, "fields": {"status": {"statusCategory": {"key": o["category"]}}}}})
        return {"key": key, "fields": {"summary": key, "description": i["description"], "labels": i["labels"],
                                       "status": {"statusCategory": {"key": i["category"]}}, "issuelinks": links,
                                       "parent": {"key": i["parent"]} if i["parent"] else None,
                                       "issuetype": {"name": i["issuetype"]}}}

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        u = urllib.parse.urlparse(path)
        parts = u.path.strip("/").split("/")
        if method == "GET" and re.fullmatch(r"rest/api/2/issue/[A-Z]+-\d+", u.path):
            return self.view(parts[-1])
        if method == "GET" and u.path.endswith("/comment"):
            cs = self.comments.get(parts[-2], [])
            return {"comments": cs, "total": len(cs)}
        if method == "POST" and u.path.endswith("/comment"):
            c = {"id": str(len(self.calls)), "author": {"accountId": self.actor}, "created": self.tick(), "body": body["body"]}
            self.comments.setdefault(parts[-2], []).append(c)
            return {"id": c["id"]}
        if method == "PUT" and "/comment/" in u.path:
            for c in self.comments[parts[-3]]:
                if c["id"] == parts[-1]:
                    c["body"] = body["body"]
            return None
        if method == "GET" and u.path.endswith("/changelog"):
            return {"values": self.log.get(parts[-2], []), "isLast": True}
        if method == "PUT" and re.fullmatch(r"rest/api/2/issue/[A-Z]+-\d+", u.path):
            key = parts[-1]
            labels = list(self.issues[key]["labels"])
            for op in body["update"]["labels"]:
                if "add" in op and op["add"] not in labels:
                    labels.append(op["add"])
                if "remove" in op and op["remove"] in labels:
                    labels.remove(op["remove"])
            self.set_labels(key, labels, self.actor)
            return None
        if method == "POST" and u.path == "rest/api/2/issue":
            self.next += 1
            key = f"SCRUM-{self.next}"
            f = body["fields"]
            self.add(key, labels=f["labels"], description=f["description"], parent=f["parent"]["key"])
            self.issues[key]["summary"] = f["summary"]
            return {"key": key}
        if method == "POST" and u.path == "rest/api/2/issueLink":
            blocker, blocked = body["inwardIssue"]["key"], body["outwardIssue"]["key"]
            self.issues[blocked]["links"].append(("inwardIssue", blocker))
            self.issues[blocker]["links"].append(("outwardIssue", blocked))
            return None
        if method == "POST" and u.path == "rest/api/3/search/jql":
            jql = body["jql"]
            m = re.search(r'parent = "?([A-Z]+-\d+)', jql)
            if m:
                keys = [k for k, i in self.issues.items() if i["parent"] == m.group(1)]
            elif "issuetype = Epic" in jql:
                keys = [k for k, i in self.issues.items() if i["issuetype"] == "Epic" and "loop:goal" in i["labels"]
                        and not {"loop:paused", "loop:goal-met"} & set(i["labels"])]
            else:
                keys = [k for k, i in self.issues.items() if "loop:ready" in i["labels"] and i["category"] == "new"]
            return {"issues": [self.view(k) for k in keys if k in self.issues], "isLast": True}
        raise AssertionError(f"unexpected Jira call {method} {path}")


class FakeGitHub:
    def __init__(self):
        self.merged: dict[str, dict] = {}           # key -> {"number", "sha"}
        self.deployed: list[str] = []               # newest first
        self.ancestors: dict[str, set] = {}         # live sha -> commits it contains
        self.open: list[dict] = []
        self.posted: list[tuple] = []

    def __call__(self, method, path, body=None):
        u = urllib.parse.urlparse(path)
        q = urllib.parse.parse_qs(u.query)
        if method == "POST":
            self.posted.append((path, body))
            return {"id": 9} if path.endswith("/deployments") else None
        if u.path == "search/issues":
            text = q["q"][0]
            return {"items": [{"number": v["number"], "title": f"{k}: work"} for k, v in self.merged.items() if f'"{k}"' in text]}
        m = re.fullmatch(rf"repos/{REPO}/pulls/(\d+)", u.path)
        if m:
            for v in self.merged.values():
                if v["number"] == int(m.group(1)):
                    return {"merged_at": "2026-12-11T10:00:00Z", "merge_commit_sha": v["sha"]}
        if u.path == f"repos/{REPO}/deployments":
            return [{"id": n, "sha": s} for n, s in enumerate(self.deployed, 1)]
        if re.fullmatch(rf"repos/{REPO}/deployments/\d+/statuses", u.path):
            return [{"state": "success"}]
        m = re.fullmatch(rf"repos/{REPO}/compare/(\w+)\.\.\.(\w+)", u.path)
        if m:
            return {"status": "ahead" if m.group(1) in self.ancestors.get(m.group(2), set()) else "diverged"}
        if u.path == f"repos/{REPO}/pulls":
            return self.open if q.get("page", ["1"])[0] == "1" else []
        if re.fullmatch(rf"repos/{REPO}/issues/\d+/comments", u.path):
            return []
        if u.path == f"repos/{REPO}/commits/master":
            return {"sha": "headsha"}
        raise AssertionError(f"unexpected GitHub call {method} {path}")


def write_config(tmp: Path, **plan) -> Path:
    p = tmp / "loop.toml"
    extra = "".join(f"{k} = {json.dumps(v)}\n" for k, v in plan.items())
    p.write_text('extends = "dev-kit:loop/base.toml@v1"\n[project]\njira = "SCRUM"\nlabel = "jarvis"\nbase_branch = "master"\n'
                 'jira_site = "https://example.atlassian.net"\n[dispatch]\nauthor_logins = ["loop-author[bot]"]\n'
                 f'[plan]\napprovers = ["{OWNER}"]\nwriters = ["{LOOPBOT}", "{OWNER}"]\nassignee = "{OWNER}"\n{extra}')
    return p


class EndToEndTests(unittest.TestCase):
    """The CLI against the fakes: plan, approve, create, offer, land, check, finish."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.conf = write_config(self.tmp)
        self.jira, self.gh = FakeJira(), FakeGitHub()
        self.jira.add(GOAL, labels=["jarvis", "loop:goal"], description=DESC, issuetype="Epic")

    def run_cli(self, *args, proposal_obj=None, check=None, now=NOW):
        argv = [args[0], "--config", str(self.conf), "--repo", REPO, "--goal", GOAL, *args[1:]]
        if proposal_obj is not None:
            f = self.tmp / "proposal.json"
            f.write_text(json.dumps(proposal_obj))
            argv += ["--proposal", str(f)]
        if check is not None:
            f = self.tmp / "check.json"
            f.write_text(json.dumps(check))
            argv += ["--check", str(f)]
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = planner.main(argv, api=self.gh, jira_api=self.jira, now=now)
        self.assertEqual(code, 0, buf.getvalue())
        return buf.getvalue()

    def plan_comments(self):
        return [goals.of_kind(c["body"], goals.PLAN) for c in self.jira.comments.get(GOAL, []) if goals.of_kind(c["body"], goals.PLAN)]

    def test_a_goal_from_first_plan_to_handover(self):
        out = self.run_cli("decide")
        self.assertIn("need=plan", out)
        prop = proposal(ticket("t1", files=["signals/a.py"]), ticket("t2", ["t1"], files=["signals/b.py"]),
                        ticket("t3", owner="vision", zone="red"))
        self.run_cli("apply", proposal_obj=prop)
        (p1,) = self.plan_comments()
        self.assertEqual((p1["revision"], p1["status"]), (1, "proposed"))
        self.assertEqual([k for k in self.jira.issues if k != GOAL], [])                # nothing created before approval

        self.run_cli("apply")                                                           # still not approved: nothing
        self.assertEqual([k for k in self.jira.issues if k != GOAL], [])
        self.jira.set_labels(GOAL, self.jira.issues[GOAL]["labels"] + ["loop:approved"], by="someone-else")
        self.run_cli("apply")                                                           # not an approver: nothing
        self.assertEqual([k for k in self.jira.issues if k != GOAL], [])
        self.jira.set_labels(GOAL, [x for x in self.jira.issues[GOAL]["labels"] if x != "loop:approved"], by=OWNER)
        self.jira.set_labels(GOAL, self.jira.issues[GOAL]["labels"] + ["loop:approved"], by=OWNER)

        self.run_cli("apply")                                                           # creates the tickets and links
        created = {self.jira.issues[k]["summary"]: k for k in self.jira.issues if k != GOAL}
        t1, t2, t3 = created["Do t1"], created["Do t2"], created["Do t3"]
        self.assertEqual(self.jira.issues[t3]["labels"], ["jarvis", "loop:for-vision", "loop:zone-red"])
        self.assertEqual(self.jira.issues[t1]["parent"], GOAL)
        self.assertEqual(jira.blocked_by(self.jira.view(t2)), [(t1, "new")])
        self.assertTrue(all("loop:ready" not in self.jira.issues[k]["labels"] for k in (t1, t2, t3)))
        create = [b for m, pth, b in self.jira.calls if m == "POST" and pth == "rest/api/2/issue"]
        self.assertTrue(all(b["fields"]["assignee"] == {"accountId": OWNER} for b in create))

        self.run_cli("apply")                                                           # offers what can start
        self.assertIn("loop:ready", self.jira.issues[t1]["labels"])
        self.assertNotIn("loop:ready", self.jira.issues[t2]["labels"])
        self.assertIn("loop:vision-ready", self.jira.issues[t3]["labels"])

        self.gh.merged[t1] = {"number": 11, "sha": "m1"}                                # t1 merged, not deployed
        self.jira.issues[t1]["category"] = "indeterminate"
        self.run_cli("apply")
        self.assertNotIn("loop:ready", self.jira.issues[t2]["labels"])

        self.gh.deployed, self.gh.ancestors = ["live1"], {"live1": {"m1"}}             # deployed
        out = self.run_cli("decide")
        self.assertIn("need=check", out)
        self.assertIn("check_sha=live1", out)
        self.run_cli("apply", check={"sha": "live1", "passed": False, "output": "coverage 60%"})
        self.assertIn("loop:ready", self.jira.issues[t2]["labels"])

        self.jira.issues[t2]["category"] = "done"
        self.jira.issues[t3]["category"] = "done"
        self.gh.deployed, self.gh.ancestors = ["live2", "live1"], {"live2": {"m1"}}
        self.run_cli("apply", check={"sha": "live2", "passed": True, "output": "coverage 93%"})
        self.assertIn("loop:goal-met", self.jira.issues[GOAL]["labels"])
        self.assertTrue(any("coverage 93%" in c["body"] for c in self.jira.comments[GOAL]))
        self.assertFalse(any(pth.endswith("/transitions") for _, pth, _ in self.jira.calls))   # no agent transition, ever
        states = [goals.of_kind(c["body"], goals.STATE) for c in self.jira.comments[GOAL] if goals.of_kind(c["body"], goals.STATE)]
        self.assertEqual(len(states), 1)                                                # one state comment, edited in place
        self.assertEqual(states[0]["checked_sha"], "live2")

    def test_plans_and_approvals_by_others_do_not_count(self):
        fake = plan_obj(ticket("t1"), status="applied")
        self.jira.comments[GOAL] = [{"id": "1", "author": {"accountId": "stranger"}, "created": "2026-12-11T09:00:00.000+0000",
                                     "body": goals.render(fake)}]
        out = self.run_cli("decide")
        self.assertIn("need=plan", out)                                                 # the stranger's plan is ignored

    def test_dry_run_writes_nothing(self):
        prop = proposal(ticket("t1"))
        out = self.run_cli("apply", "--dry-run", proposal_obj=prop)
        self.assertIn("would: plan revision 1 (proposed)", out)
        self.assertFalse(any(m in ("POST", "PUT") for m, _, _ in self.jira.calls))

    def test_scan_starts_one_run_per_open_goal(self):
        self.jira.add("SCRUM-401", labels=["jarvis", "loop:goal", "loop:paused"], description=DESC, issuetype="Epic")
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = planner.main(["goals", "--config", str(self.conf), "--repo", REPO, "--dispatch", "loop-plan.yml"],
                                api=self.gh, jira_api=self.jira, now=NOW)
        self.assertEqual(code, 0)
        self.assertEqual(self.gh.posted, [(f"repos/{REPO}/actions/workflows/loop-plan.yml/dispatches",
                                           {"ref": "master", "inputs": {"goal": GOAL, "dry-run": "false"}})])

    def test_no_approvers_or_writers_refuses_to_run(self):
        p = self.tmp / "bare.toml"
        p.write_text(self.conf.read_text().replace(f'approvers = ["{OWNER}"]\n', ""))
        with redirect_stdout(io.StringIO()):
            code = planner.main(["decide", "--config", str(p), "--repo", REPO, "--goal", GOAL], api=self.gh, jira_api=self.jira)
        self.assertEqual(code, 2)


# ================================================================================================ dispatcher, deps, watcher

class DispatcherDependencyTests(unittest.TestCase):
    def test_blocked_tickets_are_held_and_overlapping_ones_wait(self):
        c = cfg()
        p = dispatcher.plan(c, enabled="true", ready=["SCRUM-1", "SCRUM-2", "SCRUM-3"], runs=[], pulls=[], now=NOW,
                            blocked={"SCRUM-1": "blocked by SCRUM-9 (merged, not deployed yet)"},
                            files={"SCRUM-2": ["signals/a.py"], "SCRUM-3": ["signals/**"]})
        self.assertEqual(p.start, [("SCRUM-2", "start")])
        self.assertEqual(dict(p.held), {"SCRUM-1": "blocked by SCRUM-9 (merged, not deployed yet)",
                                        "SCRUM-3": "waits: its files overlap SCRUM-2, in flight"})

    def test_an_open_pr_in_flight_holds_an_overlapping_ticket(self):
        from devkit_loop.dispatcher import Pull
        pr = Pull(5, "SCRUM-8", True, "open", False, NOW, NOW, [])
        p = dispatcher.plan(cfg(), enabled="true", ready=["SCRUM-1"], runs=[], pulls=[pr], now=NOW,
                            files={"SCRUM-1": ["signals/a.py"], "SCRUM-8": ["signals/a.py"]})
        self.assertEqual(p.start, [])

    def test_readiness_reads_links_vision_labels_and_goal_plans(self):
        fj, fg = FakeJira(), FakeGitHub()
        fj.add(GOAL, labels=["loop:goal"], issuetype="Epic")
        for k in ("SCRUM-1", "SCRUM-2", "SCRUM-3", "SCRUM-8"):
            fj.add(k, parent=GOAL)
        fj.issues["SCRUM-3"]["labels"] = ["loop:for-vision"]
        fj.issues["SCRUM-2"]["links"].append(("inwardIssue", "SCRUM-8"))
        fj.comments[GOAL] = [{"id": "1", "author": {"accountId": LOOPBOT}, "created": "x", "body": goals.render(
            plan_obj(ticket("t1", files=["a.py"], key="SCRUM-1"), ticket("t8", files=["b.py"], key="SCRUM-8")))}]
        fg.merged["SCRUM-8"] = {"number": 3, "sha": "m8"}
        r = deps.Resolver(fg, REPO)
        blocked, files = dispatcher.readiness(cfg(), ["SCRUM-1", "SCRUM-2", "SCRUM-3"], {"SCRUM-8"}, fj, r)
        self.assertEqual(blocked["SCRUM-3"], "for Vision, not the author (loop:for-vision)")
        self.assertIn("SCRUM-8 (merged in PR #3, not deployed yet (no deployment reported))", blocked["SCRUM-2"])
        self.assertNotIn("SCRUM-1", blocked)
        self.assertEqual(files, {"SCRUM-1": ["a.py"], "SCRUM-8": ["b.py"]})
        fj.issues[GOAL]["labels"] = ["loop:goal", "loop:paused"]
        blocked, _ = dispatcher.readiness(cfg(), ["SCRUM-1"], set(), fj, deps.Resolver(fg, REPO))
        self.assertEqual(blocked["SCRUM-1"], f"its goal {GOAL} is labelled loop:paused")


class DepsTests(unittest.TestCase):
    def test_states(self):
        g = FakeGitHub()
        g.merged = {"SCRUM-1": {"number": 1, "sha": "m1"}, "SCRUM-2": {"number": 2, "sha": "m2"}}
        g.deployed, g.ancestors = ["live"], {"live": {"m1"}}
        r = deps.Resolver(g, REPO)
        self.assertTrue(r.state("SCRUM-1").done)
        self.assertEqual(r.state("SCRUM-2").why, "merged in PR #2, not deployed yet")
        self.assertFalse(r.state("SCRUM-3").done)
        self.assertTrue(r.state("SCRUM-3", "done").done)
        self.assertTrue(deps.Resolver(g, REPO, require_deployed=False).state("SCRUM-2").done)

    def test_a_key_is_matched_whole(self):
        g = FakeGitHub()
        g.merged = {"SCRUM-10": {"number": 1, "sha": "m"}}
        orig = g.__call__

        def api(method, path, body=None):                    # GitHub search would also return SCRUM-10 for "SCRUM-1"
            if path.startswith("search/issues"):
                return {"items": [{"number": 1, "title": "SCRUM-10: x"}]}
            return orig(method, path, body)
        self.assertIsNone(deps.merged_pull(api, REPO, "SCRUM-1"))
        self.assertEqual(deps.merged_pull(api, REPO, "SCRUM-10")["merge_sha"], "m")

    def test_report_deployment(self):
        g = FakeGitHub()
        deps.report_deployment(g, REPO, "abc", "production", "released")
        self.assertEqual(g.posted[0][0], f"repos/{REPO}/deployments")
        self.assertEqual(g.posted[0][1]["ref"], "abc")
        self.assertEqual(g.posted[1], (f"repos/{REPO}/deployments/9/statuses",
                                       {"state": "success", "description": "released", "auto_inactive": True}))


class Reporting(watcher.DeployWatcher):
    def __init__(self, d, ok=True, fail_report=False):
        super().__init__(d)
        self.ok, self.fail_report, self.reports, self.notes = ok, fail_report, [], []

    def head(self):
        return "new"

    def current(self):
        return "old"

    def ci(self, sha):
        return "green"

    def release(self, sha):
        return self.ok

    def check(self):
        return True

    def rollback(self, to_sha):
        return True

    def notify(self, title, message, priority="default"):
        self.notes.append(title)

    def report(self, sha, description):
        if self.fail_report:
            raise RuntimeError("no token")
        self.reports.append(sha)


class WatcherReportTests(unittest.TestCase):
    def test_a_deploy_and_a_rollback_are_reported(self):
        w = Reporting(Path(tempfile.mkdtemp()))
        self.assertEqual(w.tick().action, "deployed")
        self.assertEqual(w.reports, ["new"])
        w = Reporting(Path(tempfile.mkdtemp()), ok=False)
        self.assertEqual(w.tick().action, "rolled_back")
        self.assertEqual(w.reports, ["old"])

    def test_a_failed_report_never_fails_the_deploy(self):
        w = Reporting(Path(tempfile.mkdtemp()), fail_report=True)
        self.assertEqual(w.tick().action, "deployed")
        self.assertIn("Deploy not reported", w.notes)


if __name__ == "__main__":
    unittest.main()
