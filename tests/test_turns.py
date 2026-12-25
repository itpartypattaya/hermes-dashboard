"""«Answers»: which turns went wrong, when, and what one answer cost when the core only keeps running totals.

The rows are written the way Hermes v1.1.0 writes them: persistence/sqlite/_schema_ddl.py for the tables,
gateway/run_turn_runner.py for the outcome of a turn and its `usage`, _store/terminal.py encode_result for the
envelope around it, gateway/session_cron.py for a scheduled job, _store/retirement.py for a deleted chat.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import shutil
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import hermes_words as hw  # noqa: F401 — no build here starts the Hermes of this machine
from test_honest_numbers import DAY, HOUR, PROVIDERS, HomeCase, text  # noqa: E402

from hermes_dashboard import gen_turns  # noqa: E402

SECRET = "MARKER-private-words"
STATE_META = "CREATE TABLE state_meta (key TEXT PRIMARY KEY, value TEXT)"
ADMISSIONS = """CREATE TABLE session_admissions (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, admission_id TEXT NOT NULL UNIQUE, request_id TEXT NOT NULL,
    principal_id TEXT NOT NULL, target_session_id TEXT NOT NULL, lineage_json TEXT NOT NULL, payload_json TEXT NOT NULL,
    payload_digest TEXT NOT NULL, intent TEXT NOT NULL, status TEXT NOT NULL, outcome TEXT, owner_epoch INTEGER,
    generation INTEGER, transcript_mark INTEGER, UNIQUE (principal_id, target_session_id, request_id))"""
OK = "text_response(finish_reason=stop)"
NONE = {"failed": 0, "limit": 0, "interrupted": 0, "cut": 0}


class TurnCase(HomeCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(shutil.rmtree, self.home, True)
        self.sql("DELETE FROM messages", STATE_META, ADMISSIONS)
        self.n = self.written = 0

    def message(self, ago, sid="s"):
        self.written += 1
        self.insert("messages", id=self.written, session_id=sid, role="user", timestamp=self.now - ago)

    def admit(self, record, sid="s", principal="user-1", **row):
        self.n += 1
        aid = f"a{self.n}"
        self.insert("session_admissions", **{
            "admission_id": aid, "request_id": f"r{self.n}", "principal_id": principal, "target_session_id": sid,
            "lineage_json": "[]", "payload_json": json.dumps({"text": SECRET}), "payload_digest": "x", "intent": "queue",
            "status": "terminal", "outcome": "completed", "owner_epoch": 1, "generation": self.n,
            "transcript_mark": self.written, **row})
        self.insert("state_meta", key="gateway.admission.result.v1." + aid,
                    value=record if isinstance(record, str) else json.dumps(record))
        return aid

    def turn(self, ago=HOUR, own=(1000, 50), total=None, cache=0, usd=None, sid="s", principal="user-1", wrote=True, row=None,
             **result):
        """One turn of the model. `own` is its (input with the cache, output); `total`, `cache` and `usd` are what the
        counters of the agent showed at its end, which is what the core stores."""
        record = {"result": {
            "final_response": SECRET, "messages": [{"role": "assistant", "content": None}], "api_calls": 2, "completed": True,
            "failed": False, "interrupted": False, "partial": False, "compression_exhausted": False, "turn_exit_reason": OK,
            "failure_reason": None, "error": None, "session_id": sid, "model": "gpt-test", "provider": "openai-codex",
            "input_tokens": own[0] if total is None else total, "output_tokens": own[1], "cache_read_tokens": cache,
            "estimated_cost_usd": usd, "cost_status": "included" if usd is None else "estimated", **result},
            "usage": {"input_tokens": own[0], "output_tokens": own[1], "total_tokens": sum(own)},
            "_stored": {"v": 1, "reply_ref": 0}}
        aid = self.admit(record, sid, principal, **(row or {}))
        if wrote:
            self.message(ago, sid)
        return aid

    def collect(self):
        return gen_turns.collect(self.now)

    def problems(self, **expected):
        self.assertEqual(self.collect()["problems"], {**NONE, **expected})


class ProblemTests(TurnCase):
    def assertKind(self, kind, **result):
        self.sql("DELETE FROM state_meta", "DELETE FROM session_admissions")
        self.turn(**result)
        data = self.collect()
        self.assertEqual((data["turns"], data["problems"]), (1, {**NONE, **({kind: 1} if kind else {})}), result)
        self.assertEqual((data["last"] or {}).get("kind"), kind if kind != "interrupted" else None, result)

    def test_every_way_a_turn_can_end(self):
        """All the values of turn_exit_reason in the core, with the flags it sets next to each."""
        bad = {"completed": False, "failed": True}
        half = {"completed": False}
        for kind, reason, flags in (
                (None, OK, {}), (None, "fallback_prior_turn_content", {}), (None, "blocked_by_plugin_pre_llm_call", {}),
                (None, "notification_no_reply", {}), (None, "notification_no_reply", half), (None, OK, {"silenced": True}),
                (None, "max_iterations_reached(1/1)", half),
                ("limit", "max_iterations_reached(35/35)", half), ("limit", "max_iterations_reached(11/11)", half),
                ("limit", "budget_exhausted", half), ("failed", "guardrail_halt", {}),
                ("failed", "empty_response_exhausted", {}), ("failed", "all_retries_exhausted_no_response", bad),
                ("failed", "local_processing_error(boom)", {}), ("failed", "redirect_restart_limit_exceeded", {}),
                ("failed", "rebuilt_restart_limit_exceeded", {}), ("failed", "compaction_handoff_not_actionable", {}),
                ("failed", "repeated_outer_errors(boom)", bad), ("failed", "error_near_max_iterations(boom)", bad),
                ("failed", "interpreter_shutdown", bad), ("failed", "pending_tool_result", bad),
                ("failed", "session_persistence_failed", bad), ("failed", "ollama_runtime_context_too_small", bad),
                ("failed", "max_iterations_reached(1/1)", bad), ("failed", "a_reason_of_the_next_core", half),
                ("failed", None, bad),                              # the provider refused: the finalizer is never reached
                ("cut", "context_compression_timeout", {**bad, "partial": True, "compression_exhausted": True}),
                ("cut", "context_compression_exhausted", {**bad, "partial": True, "compression_exhausted": True}),
                ("cut", None, {**half, "partial": True}), ("cut", "partial_stream_recovery", {}),
                ("interrupted", "interrupted_by_user", {**half, "interrupted": True}),
                ("interrupted", "interrupted_during_api_call", {**half, "interrupted": True}),
                ("interrupted", "interrupted_by_system(gateway_shutdown)", {**half, "interrupted": True}),
                ("interrupted", "interrupted_during_api_call(sse_client_disconnected)", {**half, "interrupted": True}),
                ("interrupted", None, {**half, "interrupted": True}),
                ("failed", "interrupted_by_system(gateway_inactivity_watchdog)", {**half, "interrupted": True}),
                ("failed", "interrupted_during_api_call(session_turn_lease_lost)", {**half, "interrupted": True})):
            self.assertKind(kind, turn_exit_reason=reason, **flags)

    def test_a_turn_that_never_reached_the_model_is_a_failure(self):
        """gateway/session_results.py record_unexecuted_failure(): the agent could not even start."""
        self.admit({"result": {"final_response": "", "messages": [], "failed": True, "completed": False, "error": SECRET},
                    "usage": {}})
        self.message(HOUR)
        self.problems(failed=1)
        self.assertEqual(self.collect()["top"], [])

    def test_commands_and_scheduled_jobs_are_not_answers(self):
        self.admit({"result": {"final_response": "New session started", "messages": []}, "usage": {}})
        cron = {"final_response": SECRET, "cron_result": [False, "", SECRET, "boom"], "cron_job_flags": {}, "failed": True,
                "completed": False}
        self.admit({"result": cron, "usage": {}}, sid="c1", principal="cron-owner")
        self.admit({"result": cron, "usage": {}}, sid="c2")
        # a run that broke before it had a result of its own (gateway/session_settlement_recovery.py)
        self.admit({"result": {"final_response": SECRET, "failed": True}, "usage": {}}, sid="c3", principal="cron-owner")
        self.message(HOUR)
        self.assertEqual(self.collect(), {"turns": 0, "since": None, "days": 30, "problems": NONE, "last": None, "top": []})

    def test_messages_answered_together_are_one_answer(self):
        """A grouped claim gives every message the same generation and a copy of the outcome."""
        for _i in range(3):
            self.turn(wrote=False, completed=False, failed=True, row={"generation": 7})
        self.message(HOUR)
        self.turn(row={"generation": 8})
        self.assertEqual(self.collect()["turns"], 2)
        self.problems(failed=1)

    def test_the_last_problem_is_not_somebody_pressing_stop(self):
        self.turn(ago=3 * DAY, completed=False, failed=True)
        self.turn(ago=2 * DAY, completed=False, turn_exit_reason="max_iterations_reached(35/35)")
        self.turn(ago=DAY, completed=False, interrupted=True, turn_exit_reason="interrupted_by_user")
        last = self.collect()["last"]
        self.assertEqual(last["kind"], "limit")
        self.assertAlmostEqual(last["at"], self.now - 2 * DAY, delta=1)


class TimeTests(TurnCase):
    def test_a_turn_is_dated_by_the_first_message_after_its_mark(self):
        self.message(40 * DAY)
        self.turn(ago=31 * DAY, completed=False, failed=True)
        self.turn(ago=29 * DAY)
        self.message(2 * DAY)
        self.turn(ago=DAY)
        data = self.collect()
        self.assertEqual((data["turns"], data["problems"]), (2, NONE))
        self.assertAlmostEqual(data["since"], self.now - 29 * DAY, delta=1)

    def test_an_old_message_copied_by_compaction_does_not_age_the_turn(self):
        """Compaction writes the kept messages again: a new id, the old time."""
        self.turn(ago=2 * DAY)
        self.turn(ago=50 * DAY, completed=False, failed=True)
        data = self.collect()
        self.assertEqual(data["turns"], 2)
        self.assertAlmostEqual(data["last"]["at"], self.now - 2 * DAY, delta=1)

    def test_a_turn_that_wrote_no_message_still_counts(self):
        """An agent that dies at the start writes nothing: exactly then the card must not go quiet."""
        self.turn(ago=HOUR)
        self.turn(wrote=False, completed=False, failed=True)
        self.problems(failed=1)
        self.assertAlmostEqual(self.collect()["last"]["at"], self.now - HOUR, delta=1)

    def test_answers_from_before_the_mark_existed(self):
        """Cores before 1.1 left transcript_mark empty; the result names the row of the question (persisted_turn)."""
        for ago, extra in ((40 * DAY, {}), (20 * DAY, {}), (10 * DAY, {"completed": False, "turn_exit_reason": "max_iterations_reached(35/35)"})):
            self.message(ago)
            self.turn(wrote=False, row={"transcript_mark": None}, persisted_turn={"user_row_id": self.written, "complete": True}, **extra)
        self.turn(wrote=False, row={"transcript_mark": None}, completed=False, failed=True)      # died before it wrote anything
        self.turn(ago=DAY)
        data = self.collect()
        self.assertEqual((data["turns"], data["problems"]), (4, {**NONE, "limit": 1, "failed": 1}))
        self.assertAlmostEqual(data["since"], self.now - 20 * DAY, delta=1)
        self.assertAlmostEqual(data["last"]["at"], self.now - 10 * DAY, delta=1)

    def test_a_turn_without_a_time_is_left_out(self):
        self.turn(row={"transcript_mark": None})
        self.assertEqual(self.collect()["turns"], 0)
        self.turn()
        self.assertEqual(self.collect()["turns"], 1)

    def test_a_turn_of_a_deleted_chat_is_not_later_than_its_deletion(self):
        """_store/retirement.py: the admission moves to state_meta, the messages are deleted."""
        def retire(aid, sid, principal, mark, ago):
            self.sql(("DELETE FROM session_admissions WHERE admission_id=?", (aid,)))
            self.insert("state_meta", key="gateway.terminal_admission.v1." + aid, value=json.dumps({
                "seq": 1, "admission_id": aid, "request_id": "r", "principal_id": principal, "target_session_id": sid,
                "lineage_json": "[]", "payload_json": "{}", "intent": "queue", "status": "terminal", "outcome": "failed",
                "owner_epoch": 1, "generation": 1, "transcript_mark": mark, "retired_at": self.now - ago}))
        self.message(6 * DAY)
        retire(self.turn(sid="gone", wrote=False, completed=False, failed=True), "gone", "user-1", 1, 5 * DAY)
        retire(self.turn(sid="job", wrote=False, completed=False, failed=True), "job", "cron-owner", 1, 5 * DAY)
        self.message(HOUR, "other")
        data = self.collect()
        self.assertEqual((data["turns"], data["problems"]["failed"]), (1, 1))
        self.assertAlmostEqual(data["last"]["at"], self.now - 5 * DAY, delta=1)
        self.assertEqual(data["top"][0]["source"], "")
        self.assertIn("deleted chat", text(gen_turns.card(data)))


class CostTests(TurnCase):
    def setUp(self):
        super().setUp()
        self.session("s", "telegram")

    def top(self):
        return [(t["in_tok"], t["out_tok"], t["cache"]) for t in self.collect()["top"]]

    def test_an_answer_costs_the_difference_of_two_totals(self):
        paid = {"provider": "anthropic", "model": "claude-sonnet-5"}
        self.turn(ago=3 * HOUR, own=(10_000, 100), total=10_000, cache=4_000, usd=0.10, **paid)
        self.turn(ago=2 * HOUR, own=(12_000, 200), total=22_000, cache=15_000, usd=0.13, **paid)
        self.assertEqual(self.top(), [(6_000, 100, 4_000), (1_000, 200, 11_000)])
        self.assertEqual([round(t["usd"], 4) for t in self.collect()["top"]], [0.10, 0.03])
        first = self.collect()["top"][0]
        self.assertEqual({k: first[k] for k in ("source", "model", "provider", "calls")},
                         {"source": "telegram", "model": "claude-sonnet-5", "provider": "anthropic", "calls": 2})

    def test_a_restarted_counter_is_the_answer_itself(self):
        """After a restart the gateway builds a new agent and its counters begin with zero, even when the
        first answer is bigger than everything before the restart."""
        self.turn(ago=3 * HOUR, own=(5_000, 10), total=5_000, cache=1_000)
        self.turn(ago=2 * HOUR, own=(9_000, 20), total=9_000, cache=2_000)
        self.assertEqual(self.top(), [(7_000, 20, 2_000), (4_000, 10, 1_000)])

    def test_keeping_the_cache_warm_between_answers_is_not_part_of_the_answer(self):
        """agent/prompt_cache_lifecycle/warmer.py adds its own requests to the same counters."""
        self.turn(ago=3 * HOUR, own=(5_000, 10), total=5_000, cache=1_000)
        self.turn(ago=2 * HOUR, own=(6_000, 20), total=16_000, cache=11_000)      # 5000 of it read by the warmer
        self.assertEqual(self.top(), [(4_000, 10, 1_000), (1_000, 20, 5_000)])

    def test_a_total_whose_beginning_is_missing_is_not_an_answer(self):
        self.turn(ago=3 * HOUR, own=(5_000, 10), total=900_000, cache=100_000)
        self.assertEqual(self.top(), [])
        self.assertEqual(self.collect()["turns"], 1)

    def test_a_total_below_the_previous_one_belongs_to_another_count(self):
        """A restart, and the first answer after it left no outcome (the process was killed)."""
        self.turn(ago=3 * HOUR, own=(20_000, 10), total=20_000, cache=19_000)
        self.turn(ago=2 * HOUR, own=(6_000, 20), total=11_000, cache=5_000)
        self.assertEqual(self.top(), [(1_000, 10, 19_000)])

    def test_the_turn_before_the_window_still_explains_the_first_one_in_it(self):
        self.turn(ago=31 * DAY, own=(5_000, 10), total=5_000, cache=1_000)
        self.turn(ago=29 * DAY, own=(6_000, 20), total=11_000, cache=4_000)
        self.assertEqual(self.top(), [(3_000, 20, 3_000)])

    def test_another_chat_is_not_the_previous_turn(self):
        self.turn(ago=4 * HOUR, own=(5_000, 10), total=5_000, cache=0)
        self.turn(ago=3 * HOUR, own=(100, 1), total=100, cache=0, sid="other")
        self.turn(ago=2 * HOUR, own=(6_000, 20), total=11_000, cache=2_000)
        self.assertEqual(self.top(), [(5_000, 10, 0), (4_000, 20, 2_000), (100, 1, 0)])

    def test_the_codex_app_server_reports_its_cache_per_answer(self):
        """agent/codex_runtime.py: no exit reason, and only the input is a running total."""
        self.turn(ago=3 * HOUR, own=(5_000, 10), total=5_000, cache=4_000, turn_exit_reason=None)
        self.turn(ago=2 * HOUR, own=(6_000, 20), total=11_000, cache=4_500, turn_exit_reason=None)
        self.assertEqual(self.top(), [(1_500, 20, 4_500), (1_000, 10, 4_000)])

    def test_a_failure_without_a_reason_does_not_get_the_bill_of_the_whole_chat(self):
        paid = {"provider": "anthropic", "model": "x"}
        self.turn(ago=3 * HOUR, own=(200_000, 10), cache=5_000, usd=2.5, **paid)
        self.turn(ago=2 * HOUR, own=(10_000, 20), total=210_000, cache=6_000, usd=2.55, turn_exit_reason=None,
                  completed=False, failed=True, **paid)
        failed = self.collect()["top"][1]
        self.assertEqual((failed["in_tok"], failed["cache"]), (9_000, 1_000))
        self.assertAlmostEqual(failed["usd"], 0.05)

    def test_a_share_larger_than_the_answer_itself_is_not_shown(self):
        """The record between the two is lost: the difference holds somebody else's tokens."""
        self.turn(ago=3 * HOUR, own=(10_000, 10))
        self.turn(ago=2 * HOUR, own=(1_000, 20), total=50_000)
        self.assertEqual([t["out_tok"] for t in self.collect()["top"]], [10])

    def test_the_order_is_by_fresh_tokens_and_the_list_is_short(self):
        self.turn(own=(900_000, 5), cache=899_000, sid="long")
        for i in range(6):
            self.turn(own=(2_000 + i, 5), sid=f"c{i}")
        self.assertEqual([t["in_tok"] for t in self.collect()["top"]], [2005, 2004, 2003, 2002, 2001])

    def test_money_only_where_it_is_paid(self):
        self.turn(own=(3, 0), usd=0.5, sid="subscription")
        self.turn(own=(2, 0), usd=0.5, sid="unpriced", provider="anthropic", model="x", cost_status="unknown")
        self.turn(own=(1, 0), usd=0.5, sid="paid", provider="anthropic", model="x")
        self.assertEqual([t["usd"] for t in self.collect()["top"]], [None, None, 0.5])


class SourceTests(TurnCase):
    def test_what_could_not_be_read_is_not_a_zero(self):
        self.assertEqual(self.collect()["turns"], 0)
        self.sql("ALTER TABLE session_admissions RENAME COLUMN transcript_mark TO something_else")
        self.assertIsNone(self.collect(), "a core that does not store the mark")
        self.sql("DROP TABLE session_admissions")
        self.assertIsNone(self.collect(), "a core before admissions")
        (self.home / "state.db").write_bytes(b"not a database at all" * 100)
        self.assertIsNone(self.collect())
        (self.home / "state.db").unlink()
        self.assertIsNone(self.collect())

    def test_one_broken_record_does_not_hide_the_others(self):
        self.admit('{"result": {"failed": tr')
        self.admit("")
        self.insert("state_meta", key="gateway.terminal_admission.v1.zz", value='{"admission_id":')
        self.turn(completed=False, failed=True)
        self.problems(failed=1)

    def test_the_words_of_an_answer_never_leave_the_database(self):
        """The reason of a crash carries the first 80 characters of the error (agent/turn_loop_errors.py)."""
        self.session("s", "telegram", display_name=SECRET, chat_id=SECRET)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), mock.patch.object(gen_turns, "_problem", wraps=gen_turns._problem) as judge:
            self.turn(completed=False, failed=True, error=SECRET, interrupt_message=SECRET,
                      turn_exit_reason=f"repeated_outer_errors(Error during API call #1: {SECRET})")
            data = self.collect()
        self.assertEqual(data["problems"]["failed"], 1)
        read = [tuple(call.args[0]) for call in judge.call_args_list]
        self.assertEqual(len(read), 1)
        for where in (read, data, gen_turns.card(data), err.getvalue()):
            self.assertNotIn(SECRET, str(where))


class CardTests(TurnCase):
    def test_nothing_known_nothing_done_and_nothing_wrong_look_different(self):
        unknown, idle = gen_turns.card(None), gen_turns.card(self.collect())
        self.assertIn('id="answers"', unknown)
        self.assertIn("p-part", unknown)
        self.assertIn("could not be checked", unknown)
        self.assertNotIn("p-ok", unknown + idle)
        self.assertIn("has not answered anybody", idle)
        self.turn()
        fine = gen_turns.card(self.collect())
        self.assertIn('<span class="pill p-ok">no problems in 1 answer</span>', fine)

    def test_the_card_says_how_many_and_which(self):
        self.use({**PROVIDERS, "timezone": {"offset_hours": -3}, "sources": {"telegram": "Family bot"}})
        self.session("s", "telegram")
        self.turn(ago=2 * DAY, own=(40_000, 2_000), usd=0.5, provider="anthropic", model="<b>claude", api_calls=9)
        self.turn(ago=DAY, own=(0, 0), completed=False, failed=True)
        self.turn(ago=HOUR, own=(0, 0), completed=False, interrupted=True, turn_exit_reason="interrupted_by_user")
        html = gen_turns.card(self.collect())
        page = text(html)
        zone = timezone(timedelta(hours=-3))
        self.assertIn('<span class="pill p-part">1 problem in 3 answers</span>', html, "a stop by hand is not a problem")
        when = {ago: datetime.fromtimestamp(self.now - ago, zone).strftime("%d.%m %H:%M") for ago in (DAY, 2 * DAY)}
        self.assertIn(f"The latest problem: {when[DAY]} , did not answer", page)
        self.assertRegex(page, re.escape(when[2 * DAY]) + r" 42K ≈\$0\.50 Family bot &lt;b&gt;claude 9 0")
        self.assertIn("Stopped 1 by a person", page)
        self.assertIn("Counted from " + datetime.fromtimestamp(self.now - 2 * DAY, zone).strftime("%d.%m.%Y"), page)


if __name__ == "__main__":
    unittest.main()
