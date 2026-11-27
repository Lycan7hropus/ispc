# Copyright (c) 2026, Intel Corporation
# SPDX-License-Identifier: BSD-3-Clause
"""Sign and send OpenBot routine events for the campaign controller."""

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


PROPOSAL_SECRET = "ISPC_LAB_PROPOSAL_WEBHOOK_SECRET_FILE"
CAMPAIGN_SECRET = "ISPC_LAB_CAMPAIGN_WEBHOOK_SECRET_FILE"
ROUTE = re.compile(r"https://signal\.openbot\.run/v1/webhooks/[0-9a-f-]{36}\Z")


class DeliveryError(RuntimeError):
    """OpenBot has not acknowledged the event."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_url(url):
    if not ROUTE.fullmatch(url):
        raise ValueError("expected an HTTPS OpenBot Signal webhook route")


def require_secret(name):
    path = os.environ.get(name)
    if not path:
        raise DeliveryError(f"{name} is not configured")
    try:
        with Path(path).open("rb") as source:
            raw = source.read(512)
    except OSError as error:
        raise DeliveryError(f"cannot read the secret file named by {name}") from error
    key = raw.strip()
    if not key or len(raw) == 512:
        raise DeliveryError(f"invalid secret file named by {name}")
    return key


def post(url, event, delivery, secret_name, timeout):
    """Return OpenBot's acknowledgement status. Keep secrets and replies out of logs."""
    validate_url(url)
    body = json.dumps(event, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if len(body) > 64 * 1024:
        raise ValueError("OpenBot event exceeds 64 KiB")
    timestamp = str(int(time.time()))
    signature = hmac.new(require_secret(secret_name),
                         f"{timestamp}.{delivery}.".encode() + body, hashlib.sha256).hexdigest()
    request = Request(url, body, method="POST", headers={
        "Content-Type": "application/json",
        "X-OpenBot-Timestamp": timestamp,
        "X-OpenBot-Delivery-Id": delivery,
        "X-OpenBot-Signature": f"sha256={signature}",
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            status = response.status
    except HTTPError as error:
        status = error.code
        error.close()
    except (URLError, TimeoutError) as error:
        raise DeliveryError("OpenBot acknowledgement unavailable") from error
    if status not in (200, 202):
        raise DeliveryError(f"OpenBot returned HTTP {status}")
    return status
