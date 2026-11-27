# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Transition and admission checks for the POPCNT mining runner."""

from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import popcnt_candidates as variants
import popcnt_loop as loop


def proposal(program):
    return dict(source="CRoaring Figure 2; Rocket Lake shuffle latency", mechanism="single-operation change",
                prediction="preserve eight independent counts", falsifier="oracle or measured regression", program=program)


def alternate():
    program = deepcopy(variants.seed())
    program["ops"][4][0] = "srl64"
    return program


def paired_rows(low=0.995, high=1.005):
    return {name: dict(ci95=[low, high], point=(low + high) / 2) for name in loop.CASES}


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.plan = dict(schema=1, revision="0" * 40, seed=variants.seed(), deadline=time.time() + 600,
                         round_limit=5, variants_per_round=3,
                         policy=dict(min_gain=0.01, aa_cap=0.05, regression_cap=0.03,
                                     primary="all_on", patience=2))
        self.state = loop.new_state(self.plan)

    def make_binary(self, directory, program, plan):
        directory.mkdir(parents=True, exist_ok=True)
        loop.write_json(directory / "program.json", program)
        binary = directory / "kernel.so"
        binary.write_text(loop.digest(program))
        (directory / "emitted.bin").write_text(loop.digest(program))
        return binary

    def fake_screen(self, directory, name, baseline, candidate, plan, threshold):
        output = directory / name
        output.mkdir()
        rows = paired_rows()
        if name == "ab":
            rows["all_on"] = dict(ci95=[0.89, 0.92], point=0.91)
        loop.write_json(output / "report.json", {"phase": name, "measurements": rows})
        return "ok", None, rows

    def broken_identity(self, directory, name, baseline, candidate, plan, threshold):
        self.fake_screen(directory, name, baseline, candidate, plan, threshold)
        return "ok", None, paired_rows(0.92, 1.01)

    def verify_test_history(self, checkpoint):
        with patch.object(loop, "verified_report", side_effect=lambda report, *_: report["measurements"]):
            loop.verify_history(self.path, checkpoint, self.plan)

    def test_expired_campaign_records_budget_without_compiling_seed(self):
        self.plan["deadline"] = time.time() - 1
        with patch.object(loop, "kernel_binary") as build:
            loop.run_campaign(self.path, self.plan, self.state)
        self.assertEqual(loop.read_json(self.path / "state.json")["status"], "budget")
        build.assert_not_called()

    def test_champion_flows_to_next_round_and_stops_after_two_duplicates(self):
        program = alternate()
        generated = {"variants": [proposal(program)]}
        with (patch.object(loop, "kernel_binary", side_effect=self.make_binary),
              patch.object(loop, "propose", return_value=generated) as provider,
              patch.object(loop, "screen_trial", side_effect=self.fake_screen) as screen):
            loop.run_campaign(self.path, self.plan, self.state)
        self.assertEqual(self.state["status"], "converged")
        self.assertEqual([row["outcome"] for row in self.state["rounds"]],
                         ["promoted", "no_promotion", "no_promotion"])
        self.assertEqual(provider.call_args_list[1].args[2], program)
        self.assertEqual(screen.call_count, 2)
        self.assertEqual([row["variants"][0]["verdict"] for row in self.state["rounds"]],
                         ["eligible", "duplicate", "duplicate"])
        self.assertEqual(loop.read_json(self.path / "t1-handoff.json")["status"],
                         "requires_ispc_patch_and_paired_t1")
        self.verify_test_history(self.state)
        modified = deepcopy(self.state)
        modified["rounds"][0]["variants"][0]["primary"]["point"] = 0.01
        with self.assertRaisesRegex(ValueError, "recorded candidate decision contradicts"):
            self.verify_test_history(modified)
        artifact = loop.candidate_paths(self.path, self.state["incumbent"])
        program_path = artifact / "program.json"
        program_path.unlink()
        with self.assertRaisesRegex(ValueError, "archived candidate program changed"):
            self.verify_test_history(self.state)
        loop.write_json(program_path, program)
        result = artifact / "ab" / "report.json"
        result.write_text("{}")
        with self.assertRaisesRegex(ValueError, "recorded ab_sha changed"):
            self.verify_test_history(self.state)

    def test_fresh_dispatches_receive_saved_feedback_and_completed_dispatch_is_reused(self):
        program = alternate()
        generated = {"variants": [proposal(program)]}
        self.plan.update(round_limit=4, agy=sys.executable,
                         screen={"cpu": 12}, host={"cpu_model": "Rocket Lake"},
                         research="Frozen research")
        self.plan["pins"] = {sys.executable: loop.runner.sha256(Path(sys.executable))}
        self.plan["policy"].update(patience=0, agent_timeout=60)
        self.state = loop.new_state(self.plan)
        packets = []

        def fake_transport(command, log_path, timeout, *, cwd, on_start):
            self.assertIn("Read ../scratch/feedback.json first", command[-1])
            packets.append(loop.read_json(cwd / "../scratch/feedback.json"))
            loop.write_json(cwd / "proposals.json", generated)
            log_path.write_text('{"event":"result","result":{"status":"SUCCESS"}}\n')

        with (patch.object(loop, "kernel_binary", side_effect=self.make_binary),
              patch.object(loop, "screen_trial", side_effect=self.fake_screen) as screen,
              patch.object(loop.dispatch_agy.shutil, "which", return_value=sys.executable),
              patch.object(loop.runner, "execute", side_effect=fake_transport) as execute):
            loop.run_campaign(self.path, self.plan, self.state)
            self.assertEqual(self.state["status"], "round_limit")
            self.assertEqual(len(packets), 4)
            self.assertEqual(screen.call_count, 2)
            first, second, third, _ = packets
            self.assertEqual(first["prior_rounds"], [])
            self.assertEqual(second["incumbent"], dict(id=loop.digest(program), program=program))
            self.assertEqual(second["research"], "Frozen research")
            self.assertEqual(second["host"]["cpu_model"], "Rocket Lake")
            previous = second["prior_rounds"][0]["variants"][0]
            self.assertEqual(previous["program"], program)
            self.assertEqual(previous["verdict"], "eligible")
            self.assertEqual(set(previous["aa_cases"]), loop.CASES)
            self.assertEqual(set(previous["cases"]), loop.CASES)
            self.assertEqual(previous["cases"]["all_on"]["point"], 0.91)
            self.assertEqual(previous["threshold"], 0.01)
            self.assertEqual(third["prior_rounds"][1]["variants"][0]["verdict"], "duplicate")
            self.assertEqual(loop.propose(self.path / "round-02", self.plan, program,
                                          self.state["rounds"][:2]), generated)
            self.assertEqual(execute.call_count, 4)
        self.verify_test_history(self.state)
        packet = self.path / "round-02" / "scratch" / "feedback.json"
        packet.write_text("{}")
        with self.assertRaisesRegex(ValueError, "archived agent feedback"):
            self.verify_test_history(self.state)

    def test_resume_after_stopping_round_checkpoint_does_not_dispatch_again(self):
        self.state["rounds"] = [
            dict(round=index, incumbent="seed", variants=[], admitted=True, outcome="no_promotion")
            for index in (1, 2)
        ]
        self.state["no_progress"] = 2
        self.verify_test_history(self.state)
        with (patch.object(loop, "kernel_binary") as build, patch.object(loop, "propose") as dispatch):
            loop.run_campaign(self.path, self.plan, self.state)
        self.assertEqual(self.state["status"], "converged")
        build.assert_not_called()
        dispatch.assert_not_called()

    def test_failed_aa_never_runs_ab_and_does_not_prove_convergence(self):
        self.plan["round_limit"] = 1
        generated = {"variants": [proposal(alternate())]}
        with (patch.object(loop, "kernel_binary", side_effect=self.make_binary),
              patch.object(loop, "propose", return_value=generated),
              patch.object(loop, "screen_trial", side_effect=self.broken_identity) as screen):
            loop.run_campaign(self.path, self.plan, self.state)
        self.assertEqual(screen.call_count, 1)
        self.assertEqual(screen.call_args.args[1], "aa")
        self.assertEqual(self.state["incumbent"], "seed")
        self.assertEqual(self.state["rounds"][0]["outcome"], "inconclusive")
        self.assertEqual(self.state["no_progress"], 0)
        self.assertFalse((self.path / "t1-handoff.json").exists())

    def test_interrupted_screen_is_not_rerun(self):
        loop.write_json(self.path / "aa-started.json", {"argv": ["existing-process"]})
        with patch.object(loop.runner, "execute") as execute:
            status, reason, _ = loop.screen_trial(self.path, "aa", self.path, self.path, self.plan, 0.01)
        self.assertEqual(status, "inconclusive")
        self.assertIn("not repeated", reason)
        execute.assert_not_called()

    def test_resumed_finished_report_is_consumed_without_execution(self):
        loop.write_json(self.path / "aa-started.json", {"argv": ["existing-process"]})
        (self.path / "aa").mkdir()
        loop.write_json(self.path / "aa" / "report.json", {"status": "screened_not_accepted"})
        with (patch.object(loop.runner, "execute") as execute,
              patch.object(loop, "verified_report", return_value=paired_rows()) as verify):
            status, _, cases = loop.screen_trial(self.path, "aa", self.path, self.path, self.plan, 0.01)
        self.assertEqual((status, cases), ("ok", paired_rows()))
        verify.assert_called_once()
        execute.assert_not_called()

    def test_resume_skips_a_completed_trial_even_before_round_selection(self):
        program = alternate()
        item = loop.admit({"variants": [proposal(program)]}, 1)[0]
        self.state["rounds"].append(dict(round=1, incumbent="seed", variants=[item], admitted=True))
        with (patch.object(loop, "kernel_binary", side_effect=self.make_binary),
              patch.object(loop, "propose", return_value={"variants": []}),
              patch.object(loop, "screen_trial", side_effect=self.fake_screen)):
            baseline = self.make_binary(self.path / "seed", self.plan["seed"], self.plan)
            loop.run_trial(self.path, self.state, item, self.plan, baseline)
        checkpoint = self.path / "state.json"
        loop.write_json(checkpoint, self.state)
        resumed = loop.read_json(checkpoint)
        with (patch.object(loop, "kernel_binary", side_effect=self.make_binary),
              patch.object(loop, "propose", return_value={"variants": []}),
              patch.object(loop, "screen_trial") as screen):
            self.verify_test_history(resumed)
            loop.run_campaign(self.path, self.plan, resumed)
        self.assertEqual(resumed["incumbent"], loop.digest(program))
        self.assertEqual(resumed["rounds"][0]["outcome"], "promoted")
        screen.assert_not_called()

    def test_emitted_duplicates_skip_timing(self):
        program = alternate()
        generated = {"variants": [proposal(program)]}
        def identical(directory, ignored_program, plan):
            binary = self.make_binary(directory, plan["seed"], plan)
            if directory.name != "seed":
                binary.write_text("same text and rodata with a different build-ID note")
            return binary
        self.plan["round_limit"] = 1
        with (patch.object(loop, "kernel_binary", side_effect=identical),
              patch.object(loop, "propose", return_value=generated),
              patch.object(loop, "screen_trial") as screen):
            loop.run_campaign(self.path, self.plan, self.state)
        self.assertEqual(self.state["rounds"][0]["variants"][0]["reason"], "previous emitted binary")
        screen.assert_not_called()

    def test_archive_rejects_repeated_program_and_emission_before_timing(self):
        program = alternate()
        archived = loop.admit({"variants": [proposal(program)]}, 1)[0]
        archived.update(verdict="no_gain", emission_sha=loop.digest("archived machine code"))
        self.plan["archives"] = [dict(path="/prior", incumbent="seed", seed_program_sha="prior seed",
                                      seed_emission="prior seed emission", rounds=[
                                          dict(round=1, incumbent="seed", outcome="no_promotion", variants=[archived])])]
        self.plan.update(screen={"cpu": 12}, host={}, research="")
        self.state = loop.new_state(self.plan)
        self.state["rounds"].append(dict(round=1, incumbent="seed", variants=[]))
        packet = loop.feedback_packet(self.plan, self.plan["seed"], self.state["rounds"])
        self.assertEqual(packet["archives"][0]["rounds"][0]["variants"][0]["program"], program)

        duplicate_graph = loop.admit({"variants": [proposal(program)]}, 1)[0]
        reordered = deepcopy(program)
        reordered["ops"][3][0] = "srl64"
        duplicate_code = loop.admit({"variants": [proposal(reordered)]}, 1)[0]
        baseline = self.make_binary(self.path / "seed", self.plan["seed"], self.plan)

        def same_emission(directory, graph, plan):
            binary = self.make_binary(directory, graph, plan)
            (directory / "emitted.bin").write_text('"archived machine code"')
            return binary

        with (patch.object(loop, "kernel_binary", side_effect=same_emission) as build,
              patch.object(loop, "screen_trial") as timing):
            loop.run_trial(self.path, self.state, duplicate_graph, self.plan, baseline)
            loop.run_trial(self.path, self.state, duplicate_code, self.plan, baseline)
        self.assertEqual(duplicate_graph["reason"], "archived program")
        self.assertEqual(duplicate_code["reason"], "archived emitted binary")
        build.assert_called_once()
        timing.assert_not_called()

    def test_reject_native_text_and_invalid_arguments_before_compiling(self):
        program = alternate()
        program["ops"][0] = ["bytes", [0] * 15 + ["0); extern void injected();"]]
        item = loop.admit({"variants": [proposal(program)]}, 1)[0]
        self.assertEqual(item["verdict"], "admission_rejected")
        for bad in (["call", "input"], ["srl64", "v0", 64], ["add32", 999, "v0"]):
            program["ops"][0] = bad
            with self.assertRaises(ValueError):
                variants.render(program, variants.FRAME.read_text())

    def test_regressions_and_wide_guards_do_not_promote(self):
        rows = paired_rows(0.95, 1.02)
        rows["all_on"] = dict(ci95=[0.90, 0.94], point=0.92)
        self.assertEqual(loop.classify(rows, 0.01, self.plan["policy"]), "eligible")
        rows["even"]["ci95"] = [0.98, 1.04]
        self.assertEqual(loop.classify(rows, 0.01, self.plan["policy"]), "inconclusive")
        rows["even"]["ci95"] = [1.04, 1.06]
        self.assertEqual(loop.classify(rows, 0.01, self.plan["policy"]), "regression")

    def openbot_plan(self):
        self.plan.update(backend="openbot", round_limit=4, screen={"cpu": 12}, host={"cpu_model": "Rocket Lake"},
                         research="")
        self.plan["policy"].update(patience=0)
        self.state = loop.new_state(self.plan)

    def test_openbot_backend_pauses_resumes_and_feeds_results_back(self):
        self.openbot_plan()
        program = alternate()
        with (patch.object(loop, "kernel_binary", side_effect=self.make_binary),
              patch.object(loop, "screen_trial", side_effect=self.fake_screen) as screen):
            with self.assertRaises(loop.AwaitingAgent):
                loop.run_campaign(self.path, self.plan, self.state)
            request = loop.read_json(self.path / "round-01" / "awaiting-agent.json")
            task = Path(request["task"]).read_text()
            self.assertIn(request["feedback"], task)
            self.assertIn(request["proposals"], task)
            # Resuming without an answer pauses again and does not rewrite the frozen request.
            marker = (self.path / "round-01" / "dispatch-started.json").read_text()
            with self.assertRaises(loop.AwaitingAgent):
                loop.run_campaign(self.path, self.plan, self.state)
            self.assertEqual((self.path / "round-01" / "dispatch-started.json").read_text(), marker)
            Path(request["proposals"]).write_text("{not json")
            with self.assertRaisesRegex(loop.AwaitingAgent, "not valid JSON"):
                loop.run_campaign(self.path, self.plan, self.state)
            loop.write_json(Path(request["proposals"]), {"variants": [proposal(program)]})
            with self.assertRaises(loop.AwaitingAgent):
                loop.run_campaign(self.path, self.plan, self.state)
            self.assertEqual(screen.call_count, 2)
            self.assertEqual(self.state["rounds"][0]["outcome"], "promoted")
            second = loop.read_json(self.path / "round-02" / "scratch" / "feedback.json")
            self.assertEqual(second["incumbent"]["program"], program)
            self.assertEqual(second["prior_rounds"][0]["variants"][0]["verdict"], "eligible")
            self.verify_test_history(self.state)
            # Changing an answer after the runner consumed it is rejected.
            loop.write_json(Path(request["proposals"]), {"variants": []})
            with self.assertRaisesRegex(ValueError, "changed after the runner received"):
                loop.propose(self.path / "round-01", self.plan, variants.seed(), self.state["rounds"][:1])

    def test_empty_proposal_round_ends_campaign_as_exhausted(self):
        self.openbot_plan()
        with patch.object(loop, "kernel_binary", side_effect=self.make_binary):
            with self.assertRaises(loop.AwaitingAgent):
                loop.run_campaign(self.path, self.plan, self.state)
            loop.write_json(self.path / "round-01" / "agent" / "proposals.json", {"variants": []})
            loop.run_campaign(self.path, self.plan, self.state)
        self.assertEqual(self.state["status"], "exhausted")
        self.assertEqual(len(self.state["rounds"]), 1)
        self.verify_test_history(self.state)
        broken = deepcopy(self.state)
        broken["rounds"][0]["variants"] = [dict(verdict="admission_rejected", reason="x")]
        with self.assertRaisesRegex(ValueError, "exhaustion"):
            loop.verify_history(self.path, broken, self.plan)


if __name__ == "__main__":
    unittest.main()
