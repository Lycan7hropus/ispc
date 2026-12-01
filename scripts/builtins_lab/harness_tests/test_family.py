from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import harness_family


class FamilyLoopTest(unittest.TestCase):
    def test_continuation_reuses_leaders_and_evidence_until_stopped(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            night = root / 'night'
            live = root / 'live'
            night.mkdir()
            live.mkdir()
            policy = root / 'policy.json'
            config = root / 'config.json'
            plan = live / 'plan.json'
            report = root / 'evaluation.json'
            old_campaign = night / 'campaign.json'
            report.write_text('{}')
            harness_family.save(old_campaign, {'rounds': [
                {'report': str(report), 'report_sha256': harness_family.digest_file(report)},
            ]})
            harness_family.save(policy, {'baseline_revision': 'stock', 'repo': str(root), 'timeout': 600})
            harness_family.save(config, {'policy': str(policy), 'budget_seconds': 600})
            harness_family.save(night / 'supervisor.json', dict(
                status='budget', leaders={'cell': 'night-leader'},
                attempts={'01/cell': dict(finished=True, campaign=str(old_campaign))},
            ))
            harness_family.save(plan, dict(
                jobs=[dict(cell='cell', config=str(config))],
                host_lock=str(root / 'host.lock'), cycles=None, budget_seconds=None,
                continue_from=str(night),
            ))
            baselines = []

            def evaluate(config_path, output, **kwargs):
                cell_config = harness_family.read(config_path)
                baselines.append(harness_family.read(Path(cell_config['policy']))['baseline_revision'])
                self.assertEqual(cell_config['prior_evaluations'], [str(report)])
                self.assertEqual(cell_config['budget_seconds'], 600)
                output.mkdir(parents=True)
                harness_family.save(output / 'campaign.json', {'rounds': []})
                if len(baselines) == 2:
                    (live / 'STOP').touch()
                return dict(status='confirmed_for_review', rounds=[{}])

            with patch.object(harness_family, 'wait_for_predecessor') as wait, \
                    patch.object(harness_family, 'run_campaign', side_effect=evaluate), \
                    patch.object(harness_family, 'promote', side_effect=['new-leader', 'final-leader']):
                harness_family.run(plan)
                harness_family.run(plan)
                wait.assert_called_once_with(night)

            state = harness_family.read(live / 'supervisor.json')
            self.assertEqual(baselines, ['night-leader', 'new-leader'])
            self.assertEqual(list(state['attempts']), ['01/cell', '02/cell', '03/cell'])
            self.assertEqual(state['leaders'], {'cell': 'final-leader'})
            self.assertEqual(state['status'], 'stopped')
