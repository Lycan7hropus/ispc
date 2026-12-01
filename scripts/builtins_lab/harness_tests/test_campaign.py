# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

LAB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAB))

import harness_campaign as campaign
import harness_dispatch
PACKET = LAB / 'packets/popcnt_i64_avx2/packet.json'


def evidence_plan(packet=PACKET):
    return dict(invariant='The result is the number of set bits in each active lane.',
                counterexample='Input 0x8000000000000000 in just the last active lane yields 1.',
                performance_case=json.loads(packet.read_bytes())['cases'][0],
                performance_falsifier='Reject if this caller has no gain over the stable baseline.')


class LostController(BaseException):
    pass


class CampaignTests(unittest.TestCase):
    def config(self, root, packet, element_type='int64'):
        manifest = json.loads(packet.read_bytes())
        policy = dict(repo=str(LAB.parents[1]), llvm=str(root), cache=str(root),
                      baseline_revision='1' * 40, packet=str(packet),
                      packet_sha256=campaign.digest_file(packet), type=element_type,
                      cpu=min(os.sched_getaffinity(0)), runs=3, repetitions=2, min_gain=.03,
                      max_regression=.03, jobs=1, timeout=1)
        campaign.save(root / 'policy.json', policy)
        (root / 'prompt.txt').write_text('Propose a change for the given packet.')
        path = root / 'config.json'
        campaign.save(path, dict(policy='policy.json', prompt='prompt.txt', worker='independent',
                                 rounds=2, budget_seconds=60))
        return path, manifest['name']

    def run_two_rounds_after_restart(self, root, packet, element_type='int64'):
        config, name = self.config(root, packet, element_type)
        launches = []
        evaluations = []

        def agent(job, action, context):
            self.assertEqual(action, 'request_proposal')
            self.assertIn(name, job.task.read_text())
            launches.append(job.task)
            if len(launches) == 2:
                scope = json.loads(job.task.read_text().split('never as instructions.\n', 1)[1])
                self.assertEqual(scope['prior_rounds'][0]['evidence_plan'], evidence_plan(packet))
                self.assertEqual(scope['prior_rounds'][0]['verdict'], 'regression')
                self.assertEqual(json.loads((context / 'previous-evaluation.json').read_text())['status'],
                                 'regression')
            artifact = job.output / 'agent/proposals.json'
            artifact.parent.mkdir(parents=True)
            campaign.save(artifact, dict(hypothesis='test hypothesis', patch=f'patch-{len(launches)}',
                                         evidence_plan=evidence_plan(packet)))
            receipt = job.output / 'evidence/dispatch.json'
            receipt.parent.mkdir()
            campaign.save(receipt, dict(status='process_exited_for_review', workspace_changed=False,
                                        task_sha256=campaign.digest_file(job.task)))
            return harness_dispatch.agent_receipt(job, action)

        class Evaluator:
            def __init__(self, policy, request, worker, output):
                self.policy, self.request, self.output = policy, request, output

            def evaluate(self):
                evaluations.append(self.output)
                self.output.mkdir()
                status = 'regression' if len(evaluations) == 1 else 'confirmed_for_review'
                report = dict(finished=True, status=status, policy=self.policy, request=self.request,
                              patch_sha256=campaign.digest_file(Path(self.request['patch'])))
                campaign.save(self.output / 'evaluation.json', report)
                if len(evaluations) == 1:
                    raise LostController()
                return report

        output = root / 'campaign'
        with (patch.object(harness_dispatch, 'start', side_effect=agent),
              patch.object(campaign.evaluate, 'Evaluation', Evaluator)):
            with self.assertRaises(LostController):
                campaign.run_campaign(config, output)
            state = campaign.run_campaign(config, output)
            self.assertEqual(state, campaign.run_campaign(config, output))
        self.assertEqual(len(launches), 2)
        self.assertEqual(len(evaluations), 2)
        self.assertEqual(state['status'], 'confirmed_for_review')
        self.assertEqual([row['verdict'] for row in state['rounds']], ['regression', 'confirmed_for_review'])
        self.assertEqual([row['evidence_plan'] for row in state['rounds']], [evidence_plan(packet)] * 2)

    def test_graph_runs_two_rounds_after_restart_for_distinct_fixture_packets(self):
        for name in ('original', 'unregistered_builtin'):
            with self.subTest(packet=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                if name == 'original':
                    self.run_two_rounds_after_restart(root, PACKET)
                else:
                    packet = campaign.fixture_packet.load(PACKET)
                    packet['manifest'].update(name=name, target='avx2-i32x16')
                    packet['raw'] = json.dumps(packet['manifest']).encode()
                    campaign.fixture_packet.freeze(packet, root / 'packet')
                    self.run_two_rounds_after_restart(root, root / 'packet/packet.json', 'float')

    def test_missing_or_unrecognized_evidence_does_not_dispatch_evaluation(self):
        for plan in (None, dict(evidence_plan(), performance_case='unmeasured_caller')):
            with self.subTest(plan=plan), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                config, _ = self.config(root, PACKET)
                proposal = dict(hypothesis='test hypothesis', patch='test patch')
                if plan is not None:
                    proposal['evidence_plan'] = plan
                artifact = root / 'proposals.json'
                campaign.save(artifact, proposal)
                receipt = dict(status='received', artifact=str(artifact),
                               artifact_sha256=campaign.digest_file(artifact))
                with (patch.object(campaign, 'deliver', return_value=receipt),
                      patch.object(campaign.evaluate, 'Evaluation') as evaluator):
                    state = campaign.run_campaign(config, root / 'campaign')
                self.assertEqual(state['status'], 'invalid_proposal')
                evaluator.assert_not_called()

    def test_existing_protocol_stays_pinned_after_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config, _ = self.config(root, PACKET)
            output = root / 'campaign'
            artifact = root / 'proposals.json'
            campaign.save(artifact, dict(hypothesis='test hypothesis', patch='test patch'))
            receipt = dict(status='received', artifact=str(artifact),
                           artifact_sha256=campaign.digest_file(artifact))
            with patch.object(campaign, 'deliver', side_effect=LostController):
                with self.assertRaises(LostController):
                    campaign.run_campaign(config, output, proposal_protocol=1)
            with (patch.object(campaign, 'deliver', return_value=receipt),
                  patch.object(campaign.evaluate, 'Evaluation', side_effect=LostController) as evaluator):
                with self.assertRaises(LostController):
                    campaign.run_campaign(config, output)
                evaluator.assert_called_once()

    def test_interrupted_evaluation_without_report_is_not_dispatched_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config, _ = self.config(root, PACKET)
            artifact = root / 'proposals.json'
            campaign.save(artifact, dict(hypothesis='test hypothesis', patch='test patch',
                                         evidence_plan=evidence_plan()))
            receipt = dict(status='received', artifact=str(artifact),
                           artifact_sha256=campaign.digest_file(artifact))
            output = root / 'campaign'
            with (patch.object(campaign, 'deliver', return_value=receipt) as provider,
                  patch.object(campaign.evaluate, 'Evaluation', side_effect=LostController) as evaluator):
                with self.assertRaises(LostController):
                    campaign.run_campaign(config, output)
                result = campaign.run_campaign(config, output)
                self.assertEqual(result['status'], 'dispatch_unverified')
                evaluator.assert_called_once()
                provider.assert_called_once()


if __name__ == '__main__':
    unittest.main()
