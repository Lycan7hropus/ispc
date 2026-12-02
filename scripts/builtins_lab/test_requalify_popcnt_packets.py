# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
from pathlib import Path
import tempfile
import unittest

import fixture_packet
import requalify_popcnt_packets as requalify
import strengthen_popcnt_oracle as strict

PACKET = Path(__file__).resolve().parent / 'packets/popcnt_i64_avx2/packet.json'


class RequalifyTests(unittest.TestCase):
    def test_strip_inverts_strengthen_and_requalify_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            original = fixture_packet.load(PACKET)
            strengthened = root / 'strict'
            strict.strengthen(PACKET, strengthened)
            content = fixture_packet.load(strengthened / 'packet.json')['content']
            self.assertEqual(requalify.parent_content(content), original['content'])
            self.assertEqual(requalify.parent_content(original['content']), original['content'])
            first = requalify.requalify(strengthened / 'packet.json', root / 'again')
            self.assertEqual(fixture_packet.load(first)['content'], content)
            self.assertEqual(requalify.requalify(PACKET, root / 'again'), first)

    def test_rejects_unknown_content_after_static_kernels(self):
        with tempfile.TemporaryDirectory() as temp:
            strict.strengthen(PACKET, Path(temp) / 'strict')
            content = fixture_packet.load(Path(temp) / 'strict/packet.json')['content']
            tampered = dict(content, **{'oracle.ispc': content['oracle.ispc'] + b'\nexport void other(uniform int x[]) {}\n'})
            with self.assertRaisesRegex(ValueError, 'unexpected kernels'):
                requalify.parent_content(tampered)
            orphan = dict(content, **{'oracle.ispc': fixture_packet.load(PACKET)['content']['oracle.ispc']})
            with self.assertRaisesRegex(ValueError, 'without static kernels'):
                requalify.parent_content(orphan)


if __name__ == '__main__':
    unittest.main()
