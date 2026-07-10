import hashlib
import hmac

import pytest

from bot1_pr_mirror.webhook import parse_webhook_request, verify_github_signature


def test_signature_verification() -> None:
    body = b'{"ok": true}'
    secret = "s3cret"
    sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    assert verify_github_signature(body, signature_header=sig, secret=secret)
    assert not verify_github_signature(body, signature_header=sig, secret="wrong")


def test_parse_webhook_rejects_bad_signature() -> None:
    with pytest.raises(ValueError, match="signature"):
        parse_webhook_request(
            b"{}",
            event_name="pull_request",
            secret="x",
            signature_header="sha256=bad",
        )
