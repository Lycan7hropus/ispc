# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import evaluate_queue
import fixture_packet
import popcnt_skx
import run


class QueueTests(unittest.TestCase):
    def test_queue_keeps_two_packets_for_the_same_target_and_type_distinct(self):
        target_type = 'avx2-i32x8:int64'
        popcnt = Path(__file__).with_name('packets') / 'popcnt_i64_avx2/packet.json'
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            other = out / 'other'
            other.mkdir()
            manifest = fixture_packet.load(popcnt)
            manifest['manifest'].update(name='other_builtin_fixture', cases=['other_case/1'],
                                        discovery_cases=['other_case/1'])
            manifest['raw'] = json.dumps(manifest['manifest']).encode()
            other_packet = other / 'packet.json'
            other_packet.write_bytes(manifest['raw'])
            for name, content in manifest['content'].items():
                (other / name).write_bytes(content)
            patch_path = out / 'candidate.patch'
            patch_path.write_text('patch')
            request = out / 'request.json'
            request.write_text(json.dumps(dict(hypothesis='Compare a builtin', patch=str(patch_path))))
            jobs = []
            for packet in (popcnt, other_packet):
                name = json.loads(packet.read_text())['name']
                policy = out / f'{name}.json'
                policy.write_text(json.dumps(dict(
                    repo=str(out), llvm=str(out), cache=str(out), baseline_revision='1' * 40,
                    packet=str(packet), packet_sha256=run.sha256(packet), type='int64',
                    cpu=min(os.sched_getaffinity(0)), runs=3, repetitions=2, min_gain=.03,
                    max_regression=.03, jobs=1, timeout=1)))
                jobs.append(dict(cell=f'{name}:{target_type}', worker='test', request=str(request),
                                 policy=str(policy)))
            queue = out / 'queue.json'
            queue.write_text(json.dumps(jobs))
            with patch.object(evaluate_queue.evaluate, 'Evaluation') as evaluator:
                evaluator.return_value.evaluate.side_effect = [
                    {'status': 'confirmed_for_review'}, {'status': 'regression'}]
                state = evaluate_queue.run_queue(queue, out / 'results')
                self.assertEqual(state, evaluate_queue.run_queue(queue, out / 'results'))
            self.assertEqual([attempts[0]['status'] for attempts in state['cells'].values()],
                             ['confirmed_for_review', 'regression'])
            self.assertEqual(evaluator.call_count, 2)

            jobs.append(dict(jobs[1], cell=target_type))
            queue.write_text(json.dumps(jobs))
            with self.assertRaisesRegex(ValueError, 'queue cells must be unique'):
                evaluate_queue.load_queue(queue)

    def test_runs_second_cell_after_failed_gate_and_resume_skips_both(self):
        jobs = [({'cell': kind, 'worker': 'bench'}, {}, {}) for kind in ('int32', 'int64')]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            with patch.object(evaluate_queue, 'load_queue', return_value=(jobs, {})), \
                    patch.object(evaluate_queue.evaluate, 'Evaluation') as evaluator:
                evaluator.return_value.evaluate.side_effect = [
                    {'status': 'aa_gate_failed'}, {'status': 'confirmed_for_review'}]
                state = evaluate_queue.run_queue(out / 'queue.json', out)
                self.assertEqual(state, evaluate_queue.run_queue(out / 'queue.json', out))
                self.assertEqual(evaluator.call_count, 2)
                self.assertEqual(state['cells']['int32'][0]['status'], 'aa_gate_failed')
                self.assertEqual(state['cells']['int64'][0]['status'], 'confirmed_for_review')

    def test_archived_regression_runs_fallback_without_repeating_seed(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            archive = dict(status='regression', report=str(out / 'archive.json'), variant='seed', archived=True)
            fallback = dict(cases={'official_even/1': 'official_even'}, requests=[{'patch': 'madd.patch'}])
            job = ({'cell': 'int32', 'worker': 'bench', 'archives': [archive], 'on_regression': fallback}, {}, {})
            with patch.object(evaluate_queue, 'load_queue', return_value=([job], {})), \
                    patch.object(evaluate_queue, 'regression_feedback', return_value={'regressions': {'official_even/1': {}}}), \
                    patch.object(evaluate_queue.evaluate, 'Evaluation') as evaluator:
                evaluator.return_value.evaluate.return_value = {'status': 'confirmed_for_review'}
                state = evaluate_queue.run_queue(out / 'queue.json', out)
                self.assertEqual(state, evaluate_queue.run_queue(out / 'queue.json', out))
                self.assertEqual(evaluator.call_count, 1)
                self.assertEqual(evaluator.call_args.args[1], {'patch': 'madd.patch'})
                self.assertEqual([x['status'] for x in state['cells']['int32']], ['regression', 'confirmed_for_review'])
                self.assertTrue((out / '01-fallback-1-feedback.json').is_file())

    def test_archived_mixed_regression_selects_second_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            archived = [dict(status=status, report=str(out / f'{variant}.json'), variant=variant, archived=True)
                        for variant, status in (('seed', 'regression'), ('fallback-1', 'control_moved'))]
            fallback = dict(cases={'mixed/8192': 'official_mixed'},
                            requests=[{'patch': 'madd.patch'}, {'patch': 'static-mask.patch'}])
            job = ({'cell': 'int32', 'worker': 'bench', 'archives': archived, 'on_regression': fallback}, {}, {})
            with patch.object(evaluate_queue, 'load_queue', return_value=([job], {})), \
                    patch.object(evaluate_queue, 'regression_feedback', return_value={'phase': 'official_popcnt'}) as feedback, \
                    patch.object(evaluate_queue.evaluate, 'Evaluation') as evaluator:
                evaluator.return_value.evaluate.return_value = {'status': 'confirmed_for_review'}
                state = evaluate_queue.run_queue(out / 'queue.json', out)
                feedback.assert_called_once_with(archived[-1], fallback['cases'])
                self.assertEqual(evaluator.call_count, 1)
                self.assertEqual(evaluator.call_args.args[1], {'patch': 'static-mask.patch'})
                self.assertEqual(state['cells']['int32'][-1]['variant'], 'fallback-2')

    def test_resume_recovers_report_written_before_queue_checkpoint(self):
        jobs = [({'cell': 'int32', 'worker': 'bench'}, {}, {})]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            with patch.object(evaluate_queue, 'load_queue', return_value=(jobs, {})), \
                    patch.object(evaluate_queue.evaluate, 'Evaluation') as evaluator:
                evaluator.return_value.evaluate.return_value = {'status': 'confirmed_for_review'}
                evaluate_queue.run_queue(out / 'queue.json', out)
                state_path = out / 'state.json'
                state = json.loads(state_path.read_text())
                attempt = state['cells']['int32'][0]
                attempt['status'] = 'running'
                evaluate_queue.save(state_path, state)
                report = Path(attempt['report'])
                report.parent.mkdir()
                report.write_text(json.dumps(dict(finished=True, status='confirmed_for_review')))
                recovered = evaluate_queue.run_queue(out / 'queue.json', out)
                self.assertEqual(recovered['cells']['int32'][0]['status'], 'confirmed_for_review')
                self.assertEqual(evaluator.call_count, 1)


class SKXPacketTests(unittest.TestCase):
    def test_generated_packets_keep_width_specific_oracles_and_opposite_controls(self):
        with tempfile.TemporaryDirectory() as tmp:
            for kind, other in (('int32', 'int64'), ('int64', 'int32')):
                out = Path(tmp) / kind
                digest = popcnt_skx.write_packet(out, kind)
                packet = fixture_packet.load(out / 'packet.json', digest)
                self.assertIn(f'using Word = {kind}_t;', (out / 'oracle.cpp').read_text())
                self.assertIn('65536 masks', (out / 'oracle.cpp').read_text())
                self.assertIn(f'control_{other}/min_time:0.100', packet['manifest']['cases'])
                self.assertIn(f'uniform {kind} src[]', (out / 'contexts.ispc').read_text())
