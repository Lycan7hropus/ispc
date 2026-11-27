# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause

import hashlib
import hmac
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import campaign_webhook as webhook


URL = "https://signal.openbot.run/v1/webhooks/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


class WebhookTests(unittest.TestCase):
    def test_signs_the_sent_bytes(self):
        event = {"type": "ispc_proposal_round", "data": {"task": "/tmp/fixture"}}
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.status = 202
        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "secret"
            key.write_bytes(b"fake-secret\n")
            with (patch.object(webhook, "build_opener", return_value=opener),
                  patch.object(webhook.time, "time", return_value=12345),
                  patch.dict(webhook.os.environ, {webhook.PROPOSAL_SECRET: str(key)})):
                self.assertEqual(webhook.post(URL, event, "test-123", webhook.PROPOSAL_SECRET, 6), 202)
        request = opener.open.call_args.args[0]
        signature = hmac.new(b"fake-secret", b"12345.test-123." + request.data,
                             hashlib.sha256).hexdigest()
        self.assertEqual(json.loads(request.data), event)
        self.assertEqual(request.headers["X-openbot-signature"], f"sha256={signature}")
        self.assertEqual(request.headers["X-openbot-delivery-id"], "test-123")
        self.assertEqual(request.headers["Content-type"], "application/json")
        self.assertIsNone(webhook.NoRedirect().redirect_request(None, None, 302, None, None, URL))

    def test_rejects_an_arbitrary_destination_and_missing_credential(self):
        with self.assertRaises(ValueError):
            webhook.validate_url("https://example.org/v1/webhooks/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
        with patch.dict(webhook.os.environ, clear=True):
            with self.assertRaises(webhook.DeliveryError):
                webhook.post(URL, {}, "test", webhook.PROPOSAL_SECRET, 1)
