from bot3_issue_sync.echo import (
    hash_user_body,
    is_create_echo,
    is_edit_echo,
    normalize_user_body,
    strip_bot_metadata,
)


def test_strip_and_hash_ignores_meta():
    body = "hello\n\n<!-- bot3-issue-sync-meta\nsource: gitcode\ngithub_issue_number: 1\n-->"
    assert normalize_user_body(body) == "hello"
    assert hash_user_body(body) == hash_user_body("hello")
    assert hash_user_body(body).startswith("v1:")


def test_create_echo_only_when_source_is_the_configured_opposite_side():
    assert is_create_echo(meta_source="gitcode", inbound_side="github") is True
    assert is_create_echo(meta_source="github", inbound_side="gitcode") is True
    assert is_create_echo(meta_source="github", inbound_side="github") is False
    assert is_create_echo(meta_source="typo", inbound_side="github") is False
    assert is_create_echo(meta_source=None, inbound_side="github") is False


def test_edit_echo_when_hash_matches_last_write_on_this_side():
    h = hash_user_body("same")
    assert is_edit_echo(
        inbound_hash=h,
        stored_hash=h,
        last_write_source="github",
        inbound_side="github",
    )
    assert not is_edit_echo(
        inbound_hash=h,
        stored_hash=h,
        last_write_source="gitcode",
        inbound_side="github",
    )
