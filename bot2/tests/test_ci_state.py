from bot2_ci_writeback.models.ci_state import CIStatus, infer_status_from_comment, resolve_ci_status


def test_resolve_from_labels() -> None:
    assert resolve_ci_status(labels=["ci-pipeline-running"]) == CIStatus.RUNNING
    assert resolve_ci_status(labels=["ci-pipeline-running", "ci-pipeline-passed"]) == CIStatus.SUCCESSFUL
    assert resolve_ci_status(labels=["ci-pipeline-failed"]) == CIStatus.FAILED


def test_infer_status_from_comment_body() -> None:
    success = "<table><tr><td>UT</td><td>&#9989;SUCCESS</td></tr></table>"
    failed = "<table><tr><td>UT</td><td>&#10060;FAILED</td></tr></table>"
    assert infer_status_from_comment(success) == CIStatus.SUCCESSFUL
    assert infer_status_from_comment(failed) == CIStatus.FAILED
