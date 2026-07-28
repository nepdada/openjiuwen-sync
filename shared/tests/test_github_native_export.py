from shared.github_native_export import (
    DEFAULT_NATIVE_EXPORT_BRANCH_PREFIX,
    NATIVE_EXPORT_PR_MARKER,
)


def test_native_export_marker_constants() -> None:
    assert NATIVE_EXPORT_PR_MARKER == "<!-- bot0-gitcode-native-export -->"
    assert DEFAULT_NATIVE_EXPORT_BRANCH_PREFIX == "gitcode-mr-"
