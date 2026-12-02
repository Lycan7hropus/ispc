# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
import unittest

import pilot_group


class PilotReplayTest(unittest.TestCase):
    def test_equal_limit_freezes_distinct_choices_before_labels(self):
        screens = [
            {'id': 1, 'status': 'screen_uncertain'},
            {'id': 2, 'status': 'screen_pass'},
            {'id': 3, 'status': 'screen_pass'},
            {'id': 4, 'status': 'screen_regression'},
        ]
        rows = pilot_group.comparison_plans(screens, {'primary': [1, 2, 3, 4]}, [1], [3])
        self.assertEqual([[1], [2], [3]], [row['shortlist'] for row in rows])
        self.assertEqual(['confirmation', 1], rows[0]['actions'][-1])
        self.assertEqual([['review', 0], ['confirmation', 3]], rows[2]['actions'][-2:])

    def test_a_finalist_crossing_the_budget_is_not_a_winner(self):
        plans = [dict(order='primary', limit=1, mode='batch_runner', actions=[['confirmation', 2]])]
        evidence = {2: {'status': 'confirmed_for_review', 'validation_status': 'validated_for_review'}}
        entries = [
            dict(phase='confirmation', candidate=2, seconds=7, status='interrupted'),
            dict(phase='confirmation', candidate=2, seconds=13, status='completed'),
            dict(phase='finalist', candidate=2, seconds=5, status='completed'),
        ]
        capped, = pilot_group.replay(plans, entries, evidence, 23, set())
        fitted, = pilot_group.replay(plans, entries, evidence, 25, set())
        self.assertEqual([], capped['winners'])
        self.assertEqual(20, capped['host_seconds'])
        self.assertEqual('finalist', capped['stopped_before']['phase'])
        self.assertEqual([2], fitted['winners'])
        self.assertEqual(25, fitted['first_validated_winner_seconds'])

    def test_benchmark_rejection_counts_preparation_and_skips_timing(self):
        plans = [dict(order='primary', limit=1, mode='batch_runner',
                      actions=[['prepare', 1], ['screen', 1]])]
        entries = [dict(phase='prepare', candidate=1, seconds=3, status='completed')]
        row, = pilot_group.replay(plans, entries, {}, 10, set())
        self.assertIsNone(row['stopped_before'])
        self.assertEqual(3, row['host_seconds'])
