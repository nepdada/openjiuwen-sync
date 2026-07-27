from shared.issue_links.fence import (
    LEGACY_BOT1_FENCE_MARKERS,
    NEUTRAL_FENCE_MARKERS,
    parse_github_related_issue_numbers,
    related_issues_block_hash,
    render_related_issues_block,
    upsert_related_issues_block,
)


def test_render_default_uses_neutral_markers():
    block = render_related_issues_block(side="github", pairs=[(10, 20)])
    assert NEUTRAL_FENCE_MARKERS.start in block
    assert "- Fixes #10" in block
    assert "20" not in block.split("Fixes")[-1]  # no gitcode number on github side


def test_render_legacy_markers_for_bot1_phase1():
    block = render_related_issues_block(
        side="github", pairs=[(10, 20)], markers=LEGACY_BOT1_FENCE_MARKERS
    )
    assert LEGACY_BOT1_FENCE_MARKERS.start in block


def test_parse_reads_legacy_and_neutral():
    legacy = render_related_issues_block(
        side="github", pairs=[(7, 8)], markers=LEGACY_BOT1_FENCE_MARKERS
    )
    neutral = render_related_issues_block(side="github", pairs=[(9, 10)])
    assert parse_github_related_issue_numbers(legacy) == [7]
    assert parse_github_related_issue_numbers(neutral) == [9]


def test_upsert_replaces_legacy_with_neutral_block():
    body = "hello\n" + render_related_issues_block(
        side="github", pairs=[(1, 2)], markers=LEGACY_BOT1_FENCE_MARKERS
    )
    new_block = render_related_issues_block(side="github", pairs=[(3, 4)])
    out = upsert_related_issues_block(body, new_block)
    assert LEGACY_BOT1_FENCE_MARKERS.start not in out
    assert NEUTRAL_FENCE_MARKERS.start in out
    assert parse_github_related_issue_numbers(out) == [3]


def test_upsert_removes_both_legacy_and_neutral_fences():
    legacy = render_related_issues_block(
        side="github", pairs=[(1, 2)], markers=LEGACY_BOT1_FENCE_MARKERS
    )
    neutral = render_related_issues_block(side="github", pairs=[(5, 6)])
    body = f"intro\n{legacy}\n\nbetween\n\n{neutral}\n"
    new_block = render_related_issues_block(side="github", pairs=[(99, 100)])
    out = upsert_related_issues_block(body, new_block)
    assert LEGACY_BOT1_FENCE_MARKERS.start not in out
    assert LEGACY_BOT1_FENCE_MARKERS.end not in out
    assert out.count(NEUTRAL_FENCE_MARKERS.start) == 1
    assert out.count(NEUTRAL_FENCE_MARKERS.end) == 1
    assert parse_github_related_issue_numbers(out) == [99]
    assert "intro" in out
    assert "between" in out


def test_hash_stable_for_equivalent_inner_content():
    a = render_related_issues_block(
        side="gitcode", pairs=[(1, 5)], gitcode_owner="o", gitcode_repo="r"
    )
    b = render_related_issues_block(
        side="gitcode", pairs=[(1, 5)], gitcode_owner="o", gitcode_repo="r"
    )
    assert related_issues_block_hash(a) == related_issues_block_hash(b)


def test_strip_related_issues_block_removes_neutral_and_legacy():
    from shared.issue_links.fence import strip_related_issues_block

    legacy = render_related_issues_block(
        side="github", pairs=[(1, 2)], markers=LEGACY_BOT1_FENCE_MARKERS
    )
    neutral = render_related_issues_block(side="github", pairs=[(5, 6)])
    body = f"intro\n\n{legacy}\n\nmid\n\n{neutral}\n\noutro"
    out = strip_related_issues_block(body)
    assert LEGACY_BOT1_FENCE_MARKERS.start not in out
    assert NEUTRAL_FENCE_MARKERS.start not in out
    assert "intro" in out
    assert "mid" in out
    assert "outro" in out


def test_preserve_related_issues_block_keeps_previous_fence():
    from shared.issue_links.fence import preserve_related_issues_block

    fence = render_related_issues_block(side="github", pairs=[(10, 20)])
    previous = f"old text\n\n{fence}"
    new_visible = "fresh human body\n\n" + render_related_issues_block(
        side="gitcode", pairs=[(99, 100)], gitcode_owner="o", gitcode_repo="r"
    )
    out = preserve_related_issues_block(new_visible, previous)
    assert "fresh human body" in out
    assert parse_github_related_issue_numbers(out) == [10]
    assert out.count(NEUTRAL_FENCE_MARKERS.start) == 1
    assert "[#99]" not in out
    assert "[#100]" not in out
