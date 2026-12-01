# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause

import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import test_campaign

import campaign_research
import harness_campaign as campaign
import harness_dispatch


def finding(topic):
    return dict(topic=topic, answer=f'Public technical evidence and applicability for {topic}.',
                sources=['https://llvm.org/docs/LangRef.html'])


class ResearchTests(unittest.TestCase):
    def config(self, root):
        config, _ = test_campaign.CampaignTests().config(root, test_campaign.PACKET)
        raw = json.loads(config.read_bytes())
        raw['research'] = dict(knowledge_dir='knowledge', family='popcnt',
                               goal='Compare lowering and active lane costs before selecting a candidate.')
        campaign.save(config, raw)
        return config

    def fake_agent(self, job, action, context):
        if action == 'research_brief':
            text = job.task.read_text()
            self.assertIn('avx2-i32x8', text)
            self.assertIn('int64', text)
            scope = json.loads(text.split('\n\n', 1)[1])
            self.planned.append(scope['missing'])
            artifact = job.output / 'agent/brief.json'
            content = dict(questions=[
                dict(topic=topic, question=f'Which AVX2 {topic} applies to masked int64 callers?',
                     why='Distinguish all-on and partially active lanes before proposing changes.')
                for topic in scope['missing']
            ])
        else:
            report = context / 'research-context.json'
            self.proposal_contexts.append(json.loads(report.read_bytes()))
            artifact = job.output / 'agent/proposals.json'
            content = dict(hypothesis='run integration test', patch=f'patch-{len(self.proposal_contexts)}',
                           evidence_plan=test_campaign.evidence_plan())
        artifact.parent.mkdir(parents=True)
        campaign.save(artifact, content)
        receipt = job.output / 'evidence/dispatch.json'
        receipt.parent.mkdir()
        campaign.save(receipt, dict(status='process_exited_for_review', workspace_changed=False,
                                    task_sha256=campaign.digest_file(job.task)))
        return harness_dispatch.agent_receipt(job, action)

    def setUp(self):
        self.planned = []
        self.jobs = []
        self.proposal_contexts = []

    def launch(self, argv, log):
        spec = harness_dispatch.ResearchDelivery.model_validate_json(Path(argv[-1]).read_bytes())
        self.jobs.append(spec.job)
        self.assertEqual(spec.job.model, 'gemini-4-neon-xhigh')
        self.assertIn('Which AVX2', spec.job.task.read_text())
        self.assertEqual(argv[-2], 'research-worker')
        return 2468

    def finish(self, topics):
        job = self.jobs[-1]
        artifact = job.output / 'agent/findings.json'
        artifact.parent.mkdir(parents=True)
        campaign.save(artifact, dict(findings=[finding(topic) for topic in topics]))
        (artifact.parent / 'report.md').write_text('Reviewed findings with sources.')
        receipt = job.output / 'evidence/dispatch.json'
        receipt.parent.mkdir()
        campaign.save(receipt, dict(status='process_exited_for_review', workspace_changed=False,
                                    task_sha256=campaign.digest_file(job.task)))

    def test_graph_progresses_while_research_is_pending_and_later_passes_findings(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config = self.config(root)
            calls = []
            finish = self.finish

            class Evaluator:
                def __init__(self, policy, request, worker, output):
                    self.policy, self.request, self.output = policy, request, output

                def evaluate(self):
                    calls.append(self.output)
                    self.output.mkdir()
                    campaign.save(self.output / 'evaluation.json', dict(
                        finished=True, status='regression' if len(calls) == 1 else 'confirmed_for_review',
                        policy=self.policy, request=self.request,
                        patch_sha256=campaign.digest_file(Path(self.request['patch']))))
                    if len(calls) == 1:
                        finish(campaign_research.TOPICS)

            with (patch.object(campaign_research, 'start_detached', side_effect=self.launch) as launch,
                  patch.object(campaign_research, 'process_running', return_value=True),
                  patch.object(harness_dispatch, 'start', side_effect=self.fake_agent),
                  patch.object(campaign.evaluate, 'Evaluation', Evaluator)):
                state = campaign.run_campaign(config, root / 'first')
                reused = campaign.run_campaign(config, root / 'second', research_only=True)
            self.assertEqual(state['status'], 'confirmed_for_review')
            self.assertEqual(state['research']['status'], 'complete')
            self.assertEqual(reused['research']['status'], 'reused')
            self.assertIsNone(reused['deadline'])
            launch.assert_called_once()
            self.assertEqual(self.proposal_contexts[0], [])
            self.assertEqual(self.proposal_contexts[1][0]['findings'][0]['topic'], 'implementations')

    def test_restart_recovers_dispatch_and_next_campaign_requests_only_gaps(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config = self.config(root)
            with (patch.object(campaign_research, 'start_detached', side_effect=self.launch) as launch,
                  patch.object(campaign_research, 'process_running', return_value=True),
                  patch.object(harness_dispatch, 'start', side_effect=self.fake_agent)):
                first = campaign.run_campaign(config, root / 'first', research_only=True)
                self.assertEqual(first['research']['status'], 'pending')
                still_running = campaign.run_campaign(config, root / 'first', research_only=True)
                self.assertEqual(still_running['research']['status'], 'pending')
                self.finish(['isa'])
                restarted = campaign.run_campaign(config, root / 'first', research_only=True)
                second = campaign.run_campaign(config, root / 'second', research_only=True)
            self.assertEqual(restarted['research']['status'], 'complete')
            self.assertEqual(second['research']['status'], 'pending')
            self.assertEqual(launch.call_count, 2)
            self.assertEqual(self.planned[1], [topic for topic in campaign_research.TOPICS if topic != 'isa'])

    def test_uncertain_launch_does_not_duplicate_delivery_across_campaigns(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config = self.config(root)
            with (patch.object(campaign_research, 'start_detached', side_effect=OSError('lost receipt')) as launch,
                  patch.object(harness_dispatch, 'start', side_effect=self.fake_agent)):
                uncertain = campaign.run_campaign(config, root / 'first', research_only=True)
                new = campaign.run_campaign(config, root / 'second', research_only=True)
            self.assertEqual(uncertain['research']['status'], 'dispatch_unverified')
            self.assertEqual(new['research']['status'], 'dispatch_unverified')
            launch.assert_called_once()

    def test_import_preserves_original_and_skips_provider_when_scope_is_covered(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config = self.config(root)
            findings = root / 'findings.json'
            campaign.save(findings, dict(findings=[finding(topic) for topic in campaign_research.TOPICS]))
            original = root / 'report.md'
            original.write_text('Retained original test report.')
            with patch.object(campaign_research, 'start_detached') as launch:
                result = campaign.run_campaign(config, root / 'out', research_import=findings, original=original)
                status = campaign.run_campaign(config, root / 'later', research_only=True)
            data = json.loads(Path(result['report']).read_bytes())
            self.assertEqual(Path(data['original']).read_bytes(), original.read_bytes())
            self.assertEqual(status['research']['status'], 'reused')
            launch.assert_not_called()

    def test_detached_worker_invokes_the_existing_agy_cli(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config = self.config(root)
            executable = root / 'agy'
            executable.write_text(
                '#!/usr/bin/env python3\n'
                'import json, sys\n'
                'from pathlib import Path\n'
                "if sys.argv[sys.argv.index('--effort') + 1] == 'medium':\n"
                "    assert Path(sys.argv[sys.argv.index('--json-schema') + 1]).is_file()\n"
                "    print(json.dumps({'event':'result','result':{'status':'SUCCESS','structured_output':{}}}))\n"
                "    sys.exit(0)\n"
                'else:\n'
                "    assert sys.argv[sys.argv.index('--model') + 1] == 'gemini-4-neon-xhigh'\n"
                "    assert sys.argv[sys.argv.index('--effort') + 1] == 'xhigh'\n"
                f"    Path('findings.json').write_text({json.dumps({'findings': [finding('isa')]})!r})\n"
                "    Path('report.md').write_text('A cited example.')\n"
                'print(json.dumps({"event":"result","result":{"status":"SUCCESS"}}))\n'
            )
            executable.chmod(0o755)
            output = root / 'output'
            env = dict(PATH=str(root) + os.pathsep + os.environ['PATH'])
            with patch.dict(os.environ, env):
                state = campaign.run_campaign(config, output, research_only=True)
                self.assertEqual(state['research']['status'], 'pending')
                deadline = time.monotonic() + 5
                while state['research']['status'] == 'pending' and time.monotonic() < deadline:
                    time.sleep(.05)
                    state = campaign.run_campaign(config, output, research_only=True)
            self.assertEqual(state['research']['status'], 'complete', state['research'])
            data = json.loads(Path(state['research']['evidence']).read_bytes())
            self.assertEqual(data['findings'][0]['topic'], 'isa')


    def test_family_scope_reuses_report_across_different_cells_and_baselines(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            first_dir, second_dir = root / 'cell_a', root / 'cell_b'
            first_dir.mkdir()
            second_dir.mkdir()
            first_cfg = self.config(first_dir)
            second_cfg = self.config(second_dir)
            # Point both campaigns to the same shared knowledge directory with family-level scope,
            # but give cell_b a different baseline revision and element type.
            shared_knowledge = str(root / 'shared-knowledge')
            for cfg in (first_cfg, second_cfg):
                raw = json.loads(cfg.read_bytes())
                raw['research']['knowledge_dir'] = shared_knowledge
                raw['research']['targets'] = ['avx2-i32x8', 'avx512skx-x16']
                raw['research']['types'] = ['int32', 'int64']
                campaign.save(cfg, raw)
            second_policy = second_dir / 'policy.json'
            policy_data = json.loads(second_policy.read_bytes())
            policy_data['type'] = 'int32'
            policy_data['baseline_revision'] = 'a' * 40
            campaign.save(second_policy, policy_data)

            findings = root / 'family-findings.json'
            campaign.save(findings, dict(findings=[finding(topic) for topic in campaign_research.TOPICS]))
            with patch.object(campaign_research, 'start_detached') as launch:
                imported = campaign.run_campaign(first_cfg, root / 'out_a', research_import=findings)
                reused = campaign.run_campaign(second_cfg, root / 'out_b', research_only=True)
            data = json.loads(Path(imported['report']).read_bytes())
            self.assertEqual(data['scope']['level'], 'family')
            self.assertNotIn('target', data['scope'])
            self.assertNotIn('packet_sha256', data['scope'])
            self.assertEqual(reused['research']['status'], 'reused')
            launch.assert_not_called()

    def test_family_brief_and_launch_include_current_leaders(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config = self.config(root)
            leader_patch = root / 'leader.patch'
            leader_patch.write_text('--- a/builtins/target-avx2-i32x8.ll\n+++ b/builtins/target-avx2-i32x8.ll\n+call <32 x i8> @llvm.ctpop.v32i8\n')
            raw = json.loads(config.read_bytes())
            raw['research']['targets'] = ['avx2-i32x8', 'avx512skx-x16']
            raw['research']['types'] = ['int32', 'int64']
            raw['research']['leaders'] = [dict(
                cell='avx2-i32x8:int32',
                summary='vpshufb + vpmaddubsw + vpmaddwd leader achieves 3.14x stream speedup',
                patch='leader.patch',
            )]
            campaign.save(config, raw)

            with (patch.object(campaign_research, 'start_detached', side_effect=self.launch) as launch,
                  patch.object(campaign_research, 'process_running', return_value=True),
                  patch.object(harness_dispatch, 'start', side_effect=self.fake_agent)):
                state = campaign.run_campaign(config, root / 'out', research_only=True)
            self.assertEqual(state['research']['status'], 'pending')
            launch.assert_called_once()
            task_text = self.jobs[-1].task.read_text()
            self.assertIn('vpmaddubsw + vpmaddwd leader', task_text)
            self.assertIn('llvm.ctpop.v32i8', task_text)
            self.assertEqual(json.loads(task_text.split('\n\n', 1)[1])['scope']['level'], 'family')

    def test_native_brief_exports_every_variant_and_pins_shared_report_to_snapshot(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            config = self.config(root)
            raw = json.loads(config.read_bytes())
            raw['research'].update(provider='external', family_state='family.json')
            campaign.save(config, raw)
            variants = [
                dict(target='avx2-i32x8', type='int64', form='varying', host_runnable=True,
                     status='confirmed_for_review', attempts=[dict(status='confirmed_for_review')]),
                dict(target='avx2-i32x8', type='int32', form='uniform', host_runnable=True,
                     status='codegen_only'),
                dict(target='avx512spr-x16', type='int64', form='varying', host_runnable=False,
                     status='host_unsupported'),
            ]
            state = root / 'family.json'
            campaign.save(state, dict(family='popcnt', variants=variants))
            brief = root / 'brief.txt'
            findings = root / 'findings.json'
            campaign.save(findings, dict(findings=[finding(topic) for topic in campaign_research.TOPICS]))
            with patch.object(campaign_research, 'deliver') as deliver:
                campaign.run_campaign(config, root / 'out', research_brief=brief)
                self.assertFalse((root / 'out').exists())
                campaign.run_campaign(config, root / 'first', research_import=findings)
                reused = campaign.run_campaign(config, root / 'second', research_only=True)
                variants[1]['status'] = 'evaluation_recorded'
                campaign.save(state, dict(family='popcnt', variants=variants))
                changed = campaign.run_campaign(config, root / 'third', research_only=True)
            data = json.loads(brief.read_text().split('\n\n', 1)[1])
            self.assertEqual([row['status'] for row in data['family_state']['variants']],
                             ['confirmed_for_review', 'codegen_only', 'host_unsupported'])
            self.assertEqual(len(data['family_state']['variants']), len(variants))
            self.assertEqual(reused['research']['status'], 'reused')
            self.assertEqual(changed['research']['status'], 'awaiting_external_report')
            deliver.assert_not_called()


if __name__ == '__main__':
    unittest.main()
