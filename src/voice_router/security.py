from __future__ import annotations

import hashlib
import hmac
import time


def compute_signature(secret: str, timestamp: str, raw_body: bytes) -> str:
    """Compute an HMAC-SHA256 hex digest over '{timestamp}.{raw_body}'."""
    signing_input = f"{timestamp}.".encode("utf-8") + raw_body
    return hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).hexdigest()


def verify_webhook_signature(
    *,
    secret: str,
    raw_body: bytes,
    signature_header: str | None,
    timestamp_header: str | None,
    replay_window_seconds: int = 300,
    now_epoch: int | None = None,
) -> tuple[bool, str]:
    """Verify HMAC-SHA256 webhook signature and replay timestamp window.

    Returns (is_valid, reason).
    """
    if not secret:
        return True, "signature_check_disabled"

    if not signature_header or not timestamp_header:
        return False, "missing_signature_or_timestamp_header"

    try:
        ts = int(timestamp_header)
    except ValueError:
        return False, "invalid_timestamp_header"

    current = int(time.time()) if now_epoch is None else now_epoch
    if abs(current - ts) > replay_window_seconds:
        return False, "timestamp_outside_replay_window"

    expected = compute_signature(secret, timestamp_header, raw_body)
    provided = signature_header.removeprefix("sha256=").strip()
    if not hmac.compare_digest(expected, provided):
        return False, "signature_mismatch"

    return True, "verified"
