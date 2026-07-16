from bot3_issue_sync.__main__ import main


def test_once_exits_successfully_while_reconciliation_is_unimplemented() -> None:
    assert main(["once"]) == 0


def test_poll_exits_successfully_while_reconciliation_is_unimplemented() -> None:
    assert main(["poll"]) == 0
