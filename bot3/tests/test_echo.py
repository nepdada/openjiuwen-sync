from bot3_issue_sync.echo import (
    hash_title,
    hash_user_body,
    is_create_echo,
    is_edit_echo,
    is_side_body_known,
    normalize_user_body,
    strip_bot_metadata,
)


def test_strip_and_hash_ignores_meta():
    body = "hello\n\n<!-- bot3-issue-sync-meta\nsource: gitcode\ngithub_issue_number: 1\n-->"
    assert normalize_user_body(body) == "hello"
    assert hash_user_body(body) == hash_user_body("hello")
    assert hash_user_body(body).startswith("v1:")


def test_hash_title_stable():
    assert hash_title("  Hello  ") == hash_title("Hello")
    assert hash_title("A") != hash_title("B")
    assert hash_title("T").startswith("v1:")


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


def test_edit_echo_side_hash_requires_last_write_source_for_full_skip():
    """Full echo (skip title+body) still needs last_write_source == inbound_side.

    side_body_hash alone means the inbound body is already known — callers may
    still sync a changed title when last_write_source points at the other side.
    """
    gc_hash = hash_user_body(
        "[#1513](https://gitcode.com/openJiuwen/agent-core/issues/1513)"
    )
    assert is_side_body_known(inbound_hash=gc_hash, side_body_hash=gc_hash)
    # Stale webhook after the other side wrote: body known, not a full echo.
    assert not is_edit_echo(
        inbound_hash=gc_hash,
        stored_hash=hash_user_body("openJiuwen-ai/agent-core#462"),
        last_write_source="github",
        inbound_side="gitcode",
        side_body_hash=gc_hash,
    )
    # True bounce of our write onto GitCode.
    assert is_edit_echo(
        inbound_hash=gc_hash,
        stored_hash=gc_hash,
        last_write_source="gitcode",
        inbound_side="gitcode",
        side_body_hash=gc_hash,
    )
    assert not is_side_body_known(
        inbound_hash=gc_hash,
        side_body_hash=hash_user_body("different"),
    )
