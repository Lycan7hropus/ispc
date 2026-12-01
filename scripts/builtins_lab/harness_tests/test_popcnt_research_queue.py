from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from popcnt_research_queue import request_handoff, research_experiments, save


class ResearchQueueTest(unittest.TestCase):
    def test_requires_exact_research_coverage(self):
        target = 'sse4.1-i32x8'
        report = f"""Priority 7 (H7): Legacy (1 Variant)

Covered Variant IDs: {target}:int32:varying.
"""
        inventory = {'variants': [dict(target=target, type='int32', form='varying', host_runnable=True)]}
        experiments = research_experiments(report, inventory)
        self.assertEqual(list(experiments), [f'{target}:int32:varying'])
        self.assertEqual(experiments[f'{target}:int32:varying']['hypothesis'], 'H7')
        with self.assertRaisesRegex(ValueError, 'missing from inventory'):
            research_experiments(report, {'variants': []})
        with self.assertRaisesRegex(ValueError, 'stated count'):
            research_experiments(report.replace('1 Variant', '2 Variants'), inventory)

    def test_preserves_an_operator_stop(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stop = root / 'STOP'
            stop.write_text('operator stop')
            save(root / 'supervisor.json', dict(status='stopped', current=None))
            with patch('popcnt_research_queue.wait_for_predecessor') as wait:
                with self.assertRaisesRegex(ValueError, 'another operation'):
                    request_handoff(root, root / 'next')
                wait.assert_not_called()
            self.assertEqual(stop.read_text(), 'operator stop')
