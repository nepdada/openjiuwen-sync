"""GitHub PR comment guiding authors when CLA check has not passed."""

from __future__ import annotations

CLA_GUIDANCE_MARKER = "<!-- bot1-cla-guidance -->"


def build_cla_guidance_comment(author_login: str) -> str:
    login = (author_login or "").strip().lstrip("@")
    greeting = f"Hi @{login}," if login else "Hi,"
    return (
        f"{greeting} thanks for your contribution!\n"
        "\n"
        "This pull request is currently waiting for the CLA Assistant check to pass "
        "before the CI process can continue.\n"
        "\n"
        "Please follow the signing link shown by CLA Assistant on this PR. "
        "If you have already signed the CLA but the check is still failing, please make sure "
        "that all email addresses used in your commits are added to and verified on your "
        "GitHub account.\n"
        "\n"
        "After updating your email settings or signing the CLA, please click **Recheck** "
        "in the CLA Assistant comment/check so the status can be refreshed.\n"
        "\n"
        "Once the CLA Assistant check passes, CI will continue automatically.\n"
        "\n"
        f"{CLA_GUIDANCE_MARKER}\n"
    )
