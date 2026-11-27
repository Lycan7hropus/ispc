# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Transition and admission checks for the POPCNT mining runner."""

import argparse
from copy import deepcopy
import importlib.util
from pathlib import Path
import subprocess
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

    def webhook_plan(self):
        self.openbot_plan()
        self.plan["policy"]["agent_timeout"] = 30
        self.plan.update(backend="openbot-webhook", webhooks={
            "proposal": "https://signal.openbot.run/v1/webhooks/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            "campaign": "https://signal.openbot.run/v1/webhooks/bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        })
        self.state = loop.new_state(self.plan)

    def test_webhook_drives_rounds_and_sends_completion_once(self):
        self.webhook_plan()
        program = alternate()
        observed = []

        def post(url, event, delivery, secret, timeout):
            observed.append((url, event, delivery, secret))
            if event["type"] == "ispc_proposal_round":
                data = event["data"]
                self.assertEqual(set(data), {"round", "task", "feedback", "proposals"})
                answer = {"variants": [proposal(program)] if data["round"] == 1 else []}
                loop.write_json(Path(data["proposals"]), answer)
            return 202

        with (patch.object(loop, "kernel_binary", side_effect=self.make_binary),
              patch.object(loop, "screen_trial", side_effect=self.fake_screen),
              patch.object(loop.time, "sleep"),
              patch.object(loop.campaign_webhook, "post", side_effect=post)):
            loop.run_campaign(self.path, self.plan, self.state)
            loop.notify_completion(self.path, self.plan, self.state)
            loop.notify_completion(self.path, self.plan, self.state)
        self.assertEqual(self.state["status"], "exhausted")
        self.assertEqual([event["type"] for _, event, _, _ in observed],
                         ["ispc_proposal_round", "ispc_proposal_round", "ispc_campaign_event"])
        self.assertEqual(len({delivery for _, _, delivery, _ in observed}), 3)
        self.assertEqual(observed[2][1]["data"]["t1_handoff"], str(self.path / "t1-handoff.json"))
        self.assertEqual(observed[0][3], loop.campaign_webhook.PROPOSAL_SECRET)
        self.assertEqual(observed[2][3], loop.campaign_webhook.CAMPAIGN_SECRET)
        packet = loop.read_json(self.path / "round-02" / "scratch" / "feedback.json")
        self.assertEqual(packet["incumbent"]["program"], program)

    def test_uncertain_webhook_delivery_reuses_the_id_on_resume(self):
        self.webhook_plan()
        called = []

        def post(url, event, delivery, secret, timeout):
            called.append((url, event, delivery))
            if len(called) == 1:
                raise loop.campaign_webhook.DeliveryError("acknowledgement unavailable")
            loop.write_json(Path(event["data"]["proposals"]), {"variants": []})
            return 200

        with (patch.object(loop, "kernel_binary", side_effect=self.make_binary),
              patch.object(loop.time, "sleep"),
              patch.object(loop.campaign_webhook, "post", side_effect=post)):
            with self.assertRaises(loop.campaign_webhook.DeliveryError):
                loop.run_campaign(self.path, self.plan, self.state)
            checkpoint = loop.read_json(self.path / "state.json")
            loop.verify_history(self.path, checkpoint, self.plan)
            loop.run_campaign(self.path, self.plan, checkpoint)
        self.assertEqual(called[0], called[1])
        self.assertEqual(checkpoint["status"], "exhausted")
        receipt = loop.read_json(self.path / "round-01" / "proposal-delivery.json")
        self.assertEqual(receipt["status"], 200)

    def test_webhook_timeout_stops_without_dispatching_another_round(self):
        self.webhook_plan()
        self.plan["policy"]["agent_timeout"] = 0
        with (patch.object(loop, "kernel_binary", side_effect=self.make_binary),
              patch.object(loop.campaign_webhook, "post") as send):
            loop.run_campaign(self.path, self.plan, self.state)
        send.assert_not_called()
        self.assertEqual(self.state["status"], "agent_timeout")
        self.assertEqual(len(self.state["rounds"]), 1)

    def test_promoted_graph_runs_compiled_evaluator_once(self):
        chosen = alternate()
        key = loop.digest(chosen)
        self.state.update(status="round_limit", incumbent=key)
        self.plan["t1"] = dict(policy={"sample": True}, budget=60)
        candidate = self.path / "candidates" / key
        candidate.mkdir(parents=True)
        loop.write_json(candidate / "program.json", chosen)

        def render(program, policy, output):
            self.assertEqual(program, chosen)
            self.assertEqual(policy, self.plan["t1"]["policy"])
            output.mkdir()
            patch_path = output / "candidate.patch"
            patch_path.write_text("synthetic patch")
            request = output / "request.json"
            loop.write_json(request, dict(patch=str(patch_path)))
            return request

        def evaluate(command, log, budget):
            request = loop.read_json(Path(command[2]))
            result = Path(command[-1]) / "evaluation.json"
            result.parent.mkdir()
            loop.write_json(result, dict(status="confirmed_for_review", source_restored=True,
                                         patch_sha256=loop.runner.sha256(Path(request["patch"])),
                                         request=request, policy=self.plan["t1"]["policy"]))

        with (patch.object(loop.render_popcnt_patch, "prepare", side_effect=render) as generator,
              patch.object(loop.runner, "execute", side_effect=evaluate) as evaluator):
            first = loop.advance_t1(self.path, self.plan, self.state)
            self.assertEqual(first["status"], "confirmed_for_review")
            self.assertEqual(loop.advance_t1(self.path, self.plan, self.state), first)
            generator.assert_called_once()
            evaluator.assert_called_once()
            (self.path / "t1" / "render" / "candidate.patch").write_text("changed")
            with self.assertRaisesRegex(ValueError, "automatic T1 inputs changed"):
                loop.advance_t1(self.path, self.plan, self.state)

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


BASE_REVISION = "9d895099"


def original_loop(directory):
    """popcnt_loop.py as it was before advisory analysis existed, for byte-identity checks."""
    lab = Path(loop.__file__).resolve().parent
    shown = subprocess.run(["git", "-C", str(lab), "show", f"{BASE_REVISION}:scripts/builtins_lab/popcnt_loop.py"],
                           capture_output=True, text=True, timeout=30)
    if shown.returncode:
        raise unittest.SkipTest(f"base revision unavailable: {shown.stderr.strip()}")
    Path(directory).mkdir(parents=True, exist_ok=True)
    path = Path(directory) / "popcnt_loop_original.py"
    path.write_text(shown.stdout)
    spec = importlib.util.spec_from_file_location("popcnt_loop_original", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fake_analysis(scale=1.0):
    """The shape of mca.analyze() output for a kernel whose loops take scale x the seed's cycles."""
    uops = [dict(text="vpsadbw ymm4, ymm4, ymm6", mnemonic="VPSADBW", form="YMM, YMM, YMM", found=True,
                 measured=True, string="VPSADBW (YMM, YMM, YMM)", ports="1*p5", uops=1, tp_unrolled=1.0,
                 tp_loop=1.0, latency=["REG1->REG0 3", "REG2->REG0 3"])] * 2
    functions = {}
    for symbol, cases in loop.mca_tool.FUNCTIONS.items():
        cycles = 23.04 if symbol == "lab_popcnt_chain" else 5.5
        functions[symbol] = dict(
            cases=list(cases), block=dict(start="0x1150", end="0x11b5", instructions=22),
            throughput=dict(cycles_per_iteration=round(cycles * scale, 3), block_rthroughput=4.0, ipc=4.0,
                            uops_per_iteration=24.0, resource_pressure={"ICXPort5": 5.34},
                            bottleneck={"resource_pressure_pct": 68.9, "ports_pct": {"ICXPort5": 68.9},
                                        "critical_sequence": ["7. vpsadbw ## REGISTER dependency: %ymm6"]}),
            latency=dict(dispatch_to_last_execute=round(22 * scale)), uops_info=uops)
    return dict(schema=1, tool=dict(cpu="rocketlake", iterations=100), uarch="RKL", functions=functions)


class AnalysisTests(unittest.TestCase):
    """Advisory uops.info/llvm-mca data: present in new plans, absent (byte-identical) in old ones."""

    setUp = LoopTests.setUp
    make_binary = LoopTests.make_binary
    fake_screen = LoopTests.fake_screen
    verify_test_history = LoopTests.verify_test_history
    openbot_plan = LoopTests.openbot_plan

    def analysis_plan(self):
        self.openbot_plan()
        self.plan["analysis"] = dict(advisory=True, uarch="RKL", mca_cpu="rocketlake", mca_iterations=100,
                                     uops_xml="/data/instructions.xml", uops_xml_sha256="a" * 64,
                                     llvm_mca="/usr/bin/llvm-mca", objdump="/usr/bin/llvm-objdump",
                                     ops=dict(method="static", uarch="RKL", ops={"sad8": {"string": "VPSADBW (YMM, YMM, YMM)"}}))
        self.state = loop.new_state(self.plan)

    def fake_analyze(self, directory, plan):
        return fake_analysis(1.0 if directory.name == "seed" else 1.1)

    def drive_two_rounds(self):
        program = alternate()
        with (patch.object(loop, "kernel_binary", side_effect=self.make_binary),
              patch.object(loop, "screen_trial", side_effect=self.fake_screen) as screen):
            with self.assertRaises(loop.AwaitingAgent):
                loop.run_campaign(self.path, self.plan, self.state)
            request = loop.read_json(self.path / "round-01" / "awaiting-agent.json")
            loop.write_json(Path(request["proposals"]), {"variants": [proposal(program)]})
            with self.assertRaises(loop.AwaitingAgent):
                loop.run_campaign(self.path, self.plan, self.state)
        self.assertEqual(screen.call_count, 2)
        return program

    def test_old_plan_packets_tasks_and_history_match_the_original_runner(self):
        self.openbot_plan()
        self.plan.update(compiler=sys.executable, objcopy=sys.executable)
        with patch.object(loop, "analyze_binary", side_effect=AssertionError("old plan analysed")):
            self.drive_two_rounds()
        original = original_loop(self.path / "original")
        self.assertNotIn("mca", self.state["rounds"][0]["variants"][0])
        self.assertNotIn("incumbent_analysis", self.state["rounds"][0])
        for index in (1, 2):
            history = self.state["rounds"][:index]
            incumbent = loop.read_json(loop.candidate_paths(self.path, history[-1]["incumbent"]) / "program.json")
            packet = loop.feedback_packet(self.plan, incumbent, history)
            self.assertEqual(packet, original.feedback_packet(self.plan, incumbent, history))
            self.assertNotIn("isa", packet)
            frozen = self.path / f"round-{index:02d}" / "scratch" / "feedback.json"
            self.assertEqual(loop.read_json(frozen), packet)
        for name in ("openbot", "agy"):
            task_dir = self.path / ("task-" + name)
            task_dir.mkdir()
            plan = dict(self.plan, backend=name)
            expected = original.backend_task(task_dir, plan).read_bytes()
            self.assertEqual(loop.backend_task(task_dir, plan).read_bytes(), expected)
            self.assertNotIn(b"uops.info", expected)
        with patch.object(original, "verified_report", side_effect=lambda report, *_: report["measurements"]):
            original.verify_history(self.path, self.state, self.plan)
        self.verify_test_history(self.state)
        pinned = loop.pins(self.plan)
        self.assertFalse([path for path in pinned if Path(path).name in
                          ("mca.py", "isa_lookup.py", "isa_docs.py", "llvm-mca", "llvm-objdump")])

    def test_new_plan_records_predictions_and_feeds_isa_data_back(self):
        self.analysis_plan()
        with patch.object(loop, "analyze_binary", side_effect=self.fake_analyze):
            self.drive_two_rounds()
        first, second = self.state["rounds"]
        incumbent = first["incumbent_analysis"]
        self.assertEqual(incumbent["mca"]["functions"]["lab_popcnt_chain"]["cycles_per_iteration"], 23.04)
        self.assertEqual(incumbent["mca"]["functions"]["lab_popcnt"]["port_pressure"], {"p5": 5.34})
        self.assertEqual(incumbent["instructions"][0]["instruction"], "VPSADBW (YMM, YMM, YMM)")
        self.assertEqual(incumbent["instructions"][0]["count"]["lab_popcnt"], 2)
        trial = first["variants"][0]
        self.assertEqual(trial["verdict"], "eligible")
        self.assertAlmostEqual(trial["mca_prediction"]["cases"]["all_on"], 1.1)
        self.assertAlmostEqual(trial["mca_prediction"]["cases"]["chain_all_on"], 1.1)
        self.assertIn("incumbent_analysis", second)
        packet = loop.read_json(self.path / "round-02" / "scratch" / "feedback.json")
        self.assertEqual(packet["isa"]["uarch"], "RKL")
        self.assertEqual(packet["isa"]["sources"]["uops_info"]["sha256"], "a" * 64)
        self.assertEqual(packet["isa"]["ops"]["ops"]["sad8"]["string"], "VPSADBW (YMM, YMM, YMM)")
        self.assertEqual(packet["isa"]["incumbent"], second["incumbent_analysis"])
        prior = packet["prior_rounds"][0]
        self.assertEqual(prior["incumbent_mca"], incumbent["mca"])
        self.assertEqual(prior["variants"][0]["model_vs_measured"]["all_on"], {"mca": 1.1, "measured": 0.91})
        self.assertIn("mca", prior["variants"][0])
        task = (self.path / "round-02" / "task.txt").read_text()
        self.assertIn("wsl -d Ubuntu-24.04 -- python3 -I", task)
        self.assertIn(str(Path(loop.isa_lookup.__file__).resolve()) + " <MNEMONIC> --uarch RKL", task)
        self.assertIn("isa_docs.py", task)
        self.assertIn("must cite its source", task)
        self.verify_test_history(self.state)
        # Thresholds and decisions are untouched by the model: same verdict as without analysis.
        self.assertEqual(loop.classify(trial["cases"], trial["threshold"], self.plan["policy"]), "eligible")

    def test_analysis_failure_is_recorded_and_the_campaign_continues(self):
        self.analysis_plan()
        with (patch.object(loop, "uops_index", return_value=object()),
              patch.object(loop.mca_tool, "analyze", side_effect=loop.mca_tool.AnalysisError("llvm-mca exited 1"))):
            self.drive_two_rounds()
        first = self.state["rounds"][0]
        self.assertIn("llvm-mca exited 1", first["incumbent_analysis"]["mca"]["error"])
        self.assertIn("llvm-mca exited 1", first["variants"][0]["mca"]["error"])
        self.assertIn("error", first["variants"][0]["mca_prediction"])
        self.assertEqual(first["outcome"], "promoted")
        packet = loop.read_json(self.path / "round-02" / "scratch" / "feedback.json")
        self.assertNotIn("model_vs_measured", packet["prior_rounds"][0]["variants"][0])

    def test_new_plans_include_analysis_unless_disabled(self):
        settings = dict(advisory=True, uarch="RKL", mca_cpu="rocketlake", mca_iterations=100,
                        uops_xml="/data/x.xml", uops_xml_sha256="b" * 64, llvm_mca=sys.executable,
                        objdump=sys.executable)

        def output(argv, **_):
            return "0" * 40 + "\n" if argv[0] == "git" else "clang version 20\n"

        for disabled in (None, True):
            directory = self.path / f"plan-{disabled}"
            directory.mkdir()
            args = argparse.Namespace(research=None, cxx="clang++-20", budget=600, rounds=2, variants=2,
                                      backend="openbot", cpu=12, patience=0, continue_from=None, no_analysis=disabled)
            with (patch.object(loop, "executable", return_value=sys.executable),
                  patch.object(loop.subprocess, "check_output", side_effect=output),
                  patch.object(loop, "analysis_settings", return_value=dict(settings)),
                  patch.object(loop, "op_table", return_value={"method": "static", "ops": {}})):
                plan = loop.init_plan(directory, args)
            names = {Path(path).name for path in plan["pins"]}
            if disabled:
                self.assertNotIn("analysis", plan)
                self.assertFalse(names & {"mca.py", "isa_lookup.py", "isa_docs.py"})
            else:
                self.assertEqual(plan["analysis"]["ops"], {"method": "static", "ops": {}})
                self.assertTrue({"mca.py", "isa_lookup.py", "isa_docs.py"} <= names)
                self.assertIn(sys.executable, plan["pins"])
            self.assertEqual(loop.pins(plan), plan["pins"])

    def test_op_table_maps_every_operation(self):
        self.assertEqual(set(loop.op_intrinsics()),
                         set(variants.BINARY) | set(variants.IMMEDIATE) | set(variants.SPLATS) | {"shufps", "bytes"})
        self.assertEqual(loop.uops_form("ymm, ymm, imm8"), "YMM, YMM, I8")


if __name__ == "__main__":
    unittest.main()
