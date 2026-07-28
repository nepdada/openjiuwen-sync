"""GitHub PR comment when mirror push fails due to missing Git LFS objects."""

from __future__ import annotations

LFS_GUIDANCE_MARKER = "<!-- bot1-lfs-guidance -->"
LFS_BLOCK_REASON = "lfs_objects_missing"


def is_lfs_objects_missing_error(exc: BaseException) -> bool:
    """True when GitCode (or git) rejected the push for missing LFS objects."""
    message = str(exc).lower()
    if "lfs objects are missing" in message:
        return True
    if "git lfs push" in message and "lfs" in message:
        return True
    return False


def build_lfs_guidance_comment(author_login: str) -> str:
    login = (author_login or "").strip().lstrip("@")
    greeting_en = f"Hi @{login}," if login else "Hi,"
    greeting_zh = f"你好 @{login}，" if login else "你好，"
    return (
        f"{greeting_en} thanks for your contribution!\n"
        "\n"
        "**Git LFS pointer files detected**\n"
        "\n"
        "This pull request appears to include Git LFS pointer files. "
        "Automated checks are currently unable to proceed with those pointers "
        "in place.\n"
        "\n"
        "What you can do for now:\n"
        "1. Remove the LFS-tracked files from the PR, or replace them with "
        "normal git files (if they are small enough) or external links / "
        "artifact downloads, and\n"
        "2. Make sure `.gitattributes` does not track paths with `filter=lfs` "
        "for files you intend to keep in this PR, then\n"
        "3. Push a **new commit** so checks can retry.\n"
        "\n"
        "---\n"
        "\n"
        f"{greeting_zh}感谢贡献！\n"
        "\n"
        "**检测到 Git LFS 指针文件**\n"
        "\n"
        "此 PR 似乎包含 Git LFS 指针文件。"
        "在这些指针存在时，自动化检查目前无法继续。\n"
        "\n"
        "目前建议：\n"
        "1. 从 PR 中移除 LFS 跟踪的文件，或改为普通 git 文件"
        "（仅当体积合适时）/ 外链 / 制品下载；并\n"
        "2. 确认 `.gitattributes` 未对拟保留在本 PR 中的路径使用 "
        "`filter=lfs`；然后\n"
        "3. **推送一个新的 commit** 以便检查重试。\n"
        "\n"
        f"{LFS_GUIDANCE_MARKER}\n"
    )
