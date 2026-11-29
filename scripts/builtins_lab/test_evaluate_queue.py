# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import evaluate_queue
import fixture_packet
import popcnt_skx


class QueueTests(unittest.TestCase):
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
