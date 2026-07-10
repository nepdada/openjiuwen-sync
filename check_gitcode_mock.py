#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# @FileName: check_gitcode_mock.py
"""
GitCode check.py test helper: skips OBS downloads and uses mock gate results.

Usage (same CLI as check.py):
  python ci/check_gitcode_mock.py <number> <token> <owner> <repo>
  python ci/check_gitcode_mock.py <number> <token> <owner> <studio-repo> <npm_status> <ruff_status>

Production pipeline continues to use ci/check.py with real OBS JSON files.
Ruff report still checks OBS (same as check.py); other gates use mock PASS results.
"""
import logging
import os
import sys
from collections import defaultdict

from common import func_retry
from gitcode_helper import GitCodeHelper
from obs_helper import ObsHelper

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(BASE_DIR)
sys.path.append(os.path.join(BASE_DIR, "utils"))
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s  %(levelname)s:%(message)s")

MOCK_LINK = "https://www.openlibing.com/apps/entryCheckNew"


def mock_obs_result(status="PASS"):
    return {"status": status, "link": MOCK_LINK}


def read_comment_template(filename="comment.html"):
    path = os.path.join(BASE_DIR, "templates", filename)
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


class GitCodeCommentHelper:
    na_status = "N/A"
    link_text = "点此跳转"
    link_text_en = "Click here"
    comment_format = '<a href="{}">{}</a>'
    see_check_tab = "See CHECK tab"

    ci_failed_labels = "ci-failed"
    ci_successful_labels = "ci-successful"
    ci_labels = [ci_failed_labels, ci_successful_labels, "ci-running"]

    def __init__(self, owner, repo, pr_number, token):
        self._git_helper = GitCodeHelper(owner, repo, pr_number, token)
        self.pr_info = self._git_helper.get_pr()

    @func_retry()
    def delete_ci_labels(self):
        for label in self.pr_info["labels"]:
            if label["name"] in self.ci_labels:
                self._git_helper.delete_label(label["name"])

    @func_retry()
    def add_ci_result_labels(self, is_successful=True):
        self.pr_info = self._git_helper.get_pr()
        labels = [i["name"] for i in self.pr_info["labels"]]
        if is_successful:
            labels.append(self.ci_successful_labels)
        else:
            labels.append(self.ci_failed_labels)
        self._git_helper.create_label(json_data=labels)

    @func_retry()
    def create_comment(self, comment):
        self._git_helper.create_comment({"body": comment})

    @classmethod
    def to_comment(cls, pipeline_info):
        content = read_comment_template("comment.html")
        if "codecheck" in pipeline_info.keys():
            scan_result = "&#9989;SUCCESS" if pipeline_info["codecheck"]["status"] == "PASS" else "&#10060;FAILED"
            scan_link = pipeline_info["codecheck"]["link"]
            line = cls.comment_format.format(scan_link, cls.link_text)
            content = content.replace("{{codecheck_result}}", scan_result). \
                replace("{{codecheck_link_text}}", line)
        else:
            content = content.replace("{{scan_result}}", cls.na_status). \
                replace("{{scan_link_text}}", cls.na_status)

        if "anti_poison" in pipeline_info.keys():
            poison_result = "&#9989;SUCCESS" if pipeline_info["anti_poison"]["status"] == "PASS" else "&#10060;FAILED"
            poison_link = pipeline_info["anti_poison"]["link"]
            line = cls.comment_format.format(poison_link, cls.link_text)
            content = content.replace("{{poison_result}}", poison_result). \
                replace("{{poison_link_text}}", line)
        else:
            content = content.replace("{{poison_result}}", cls.na_status). \
                replace("{{poison_link_text}}", cls.na_status)

        if "sca" in pipeline_info.keys():
            sca_result = "&#9989;SUCCESS" if pipeline_info["sca"]["status"] == "PASS" else "&#10060;FAILED"
            sca_link = pipeline_info["sca"]["link"]
            line = cls.comment_format.format(sca_link, cls.link_text)
            content = content.replace("{{sca_result}}", sca_result). \
                replace("{{sca_link_text}}", line)
        else:
            content = content.replace("{{sca_result}}", cls.na_status). \
                replace("{{sca_link_text}}", cls.na_status)

        if "ut" in pipeline_info.keys():
            ut_result = "&#9989;SUCCESS" if pipeline_info["ut"]["status"] == "PASS" else "&#10060;FAILED"
            ut_link = pipeline_info["ut"]["link"]
            line = cls.comment_format.format(ut_link, cls.link_text)
            content = content.replace("{{ut_result}}", ut_result). \
                replace("{{ut_link_text}}", line)
        else:
            content = content.replace("{{ut_result}}", cls.na_status). \
                replace("{{ut_link_text}}", cls.na_status)

        if "st" in pipeline_info.keys():
            if pipeline_info["st"]["status"] == "PASS":
                st_result = "&#9989;SUCCESS"
            elif pipeline_info["st"]["status"] == "NOT_FOUND":
                st_result = "&#10060;NOT_FOUND"
            else:
                st_result = "&#10060;FAILED"
            st_link = pipeline_info["st"]["link"]
            line = cls.na_status
            if st_link:
                line = cls.comment_format.format(st_link, cls.link_text)
            content = content.replace("{{st_result}}", st_result). \
                replace("{{st_link_text}}", line)
        else:
            content = content.replace("{{st_result}}", cls.na_status). \
                replace("{{st_link_text}}", cls.na_status)

        if "build" in pipeline_info:
            if pipeline_info["build"]["status"] == "PASS":
                build_result = "&#9989;SUCCESS"
            else:
                build_result = "&#10060;FAILED"

            build_link = pipeline_info["build"]["link"]
            if build_link and pipeline_info["build"]["status"] == "PASS":
                line = cls.comment_format.format(build_link, cls.link_text)
            else:
                line = cls.na_status

            content = content.replace("{{build_result}}", build_result) \
                .replace("{{build_link_text}}", line)
        else:
            content = content.replace("{{build_result}}", cls.na_status) \
                .replace("{{build_link_text}}", cls.na_status)

        if "ruff_codecheck" in pipeline_info.keys():
            ruff_codecheck_result = "&#9989;SUCCESS" if pipeline_info["ruff_codecheck"]["status"] == "PASS" else "&#10060;FAILED"
            ruff_codecheck_link = pipeline_info["ruff_codecheck"]["link"]
            if ruff_codecheck_link is None:
                line = cls.comment_format.format(ruff_codecheck_link, cls.na_status)
            else:
                line = cls.comment_format.format(ruff_codecheck_link, cls.link_text)
            content = content.replace("{{ruff_codecheck_result}}", ruff_codecheck_result). \
                replace("{{ruff_codecheck_link_text}}", line)
        return content

    @classmethod
    def to_studio_comment(cls, pipeline_info):
        content = read_comment_template("studio_comment.html")
        if "codecheck" in pipeline_info.keys():
            scan_result = "&#9989;SUCCESS" if pipeline_info["codecheck"]["status"] == "PASS" else "&#10060;FAILED"
            scan_link = pipeline_info["codecheck"]["link"]
            line = cls.comment_format.format(scan_link, cls.link_text_en)
            content = content.replace("{{codecheck_result}}", scan_result). \
                replace("{{codecheck_link_text}}", line)
        else:
            content = content.replace("{{scan_result}}", cls.na_status). \
                replace("{{scan_link_text}}", cls.na_status)

        if "anti_poison" in pipeline_info.keys():
            poison_result = "&#9989;SUCCESS" if pipeline_info["anti_poison"]["status"] == "PASS" else "&#10060;FAILED"
            poison_link = pipeline_info["anti_poison"]["link"]
            line = cls.comment_format.format(poison_link, cls.link_text_en)
            content = content.replace("{{poison_result}}", poison_result). \
                replace("{{poison_link_text}}", line)
        else:
            content = content.replace("{{poison_result}}", cls.na_status). \
                replace("{{poison_link_text}}", cls.na_status)

        if "sca" in pipeline_info.keys():
            sca_result = "&#9989;SUCCESS" if pipeline_info["sca"]["status"] == "PASS" else "&#10060;FAILED"
            sca_link = pipeline_info["sca"]["link"]
            line = cls.comment_format.format(sca_link, cls.link_text_en)
            content = content.replace("{{sca_result}}", sca_result). \
                replace("{{sca_link_text}}", line)
        else:
            content = content.replace("{{sca_result}}", cls.na_status). \
                replace("{{sca_link_text}}", cls.na_status)

        if "npm_result" in pipeline_info.keys():
            npm_result = "&#9989;SUCCESS" if pipeline_info["npm_result"]["status"] == "COMPLETED" else "&#10060;FAILED"
            content = content.replace("{{npm_result}}", npm_result). \
                replace("{{npm_logs}}", cls.see_check_tab)
        else:
            content = content.replace("{{npm_result}}", cls.na_status). \
                replace("{{npm_logs}}", cls.na_status)

        if "ruff_result" in pipeline_info.keys():
            ruff_result = "&#9989;SUCCESS" if pipeline_info["ruff_result"]["status"] == "COMPLETED" else "&#10060;FAILED"
            content = content.replace("{{ruff_result}}", ruff_result). \
                replace("{{ruff_logs}}", cls.see_check_tab)
        else:
            content = content.replace("{{ruff_result}}", cls.na_status). \
                replace("{{ruff_logs}}", cls.na_status)

        return content


def main():
    if len(sys.argv) < 5:
        logging.error(
            "Usage: python ci/check_gitcode_mock.py <number> <token> <owner> <repo> "
            "[npm_status ruff_status]"
        )
        sys.exit(1)

    number = sys.argv[1]
    token = sys.argv[2]
    owner = sys.argv[3]
    repo = sys.argv[4]

    logging.info(
        "MOCK mode: codecheck/sca/anti_poison/ut use mock link %s; ruff_codecheck reads OBS",
        MOCK_LINK,
    )

    pipeline_detail_dict = defaultdict(dict)
    pipeline_detail_dict["codecheck"] = mock_obs_result()
    pipeline_detail_dict["sca"] = mock_obs_result()
    pipeline_detail_dict["anti_poison"] = mock_obs_result()

    if "studio" not in repo and "tools" not in repo and "skillhub" not in repo:
        pipeline_detail_dict["ut"]["status"] = "PASS"
        pipeline_detail_dict["ut"]["link"] = MOCK_LINK

    if repo == "jiuwenswarm":
        pipeline_detail_dict["st"] = mock_obs_result()
        pipeline_detail_dict["build"] = mock_obs_result()

    comment_helper = GitCodeCommentHelper(owner, repo, number, token)
    obs = ObsHelper()

    if "studio" not in repo:
        codecheck_status = "PASS"
        ruff_object_key = "ruff_codecheck/" + number + "/ruff_check_report.md"
        ruff_codecheck_link = (
            "https://openjiuwen-ci.obs.cn-north-4.myhuaweicloud.com/"
            + "/ruff_codecheck/" + number + "/ruff_check_report.md"
        )
        pipeline_detail_dict["ruff_codecheck"]["link"] = None

        if obs.is_file_exist("openjiuwen-ci", ruff_object_key):
            codecheck_status = "FAILED"
            pipeline_detail_dict["ruff_codecheck"]["link"] = ruff_codecheck_link
            logging.info("ruff_codecheck: OBS file exists -> FAILED, link=%s", ruff_codecheck_link)
        else:
            logging.info("ruff_codecheck: no OBS file at %s -> PASS", ruff_object_key)

        pipeline_detail_dict["ruff_codecheck"]["status"] = codecheck_status
        comment = comment_helper.to_comment(pipeline_detail_dict)
    else:
        pipeline_detail_dict["npm_result"]["status"] = (
            sys.argv[5] if len(sys.argv) > 5 else "COMPLETED"
        )
        pipeline_detail_dict["ruff_result"]["status"] = (
            sys.argv[6] if len(sys.argv) > 6 else "COMPLETED"
        )
        comment = comment_helper.to_studio_comment(pipeline_detail_dict)

    comment_helper.delete_ci_labels()
    comment_helper.create_comment(comment)
    success_list = [
        pipeline_detail
        for key, pipeline_detail in pipeline_detail_dict.items()
        if key != "ruff_codecheck"
        and pipeline_detail["status"] in ["COMPLETED", "PASS", "WARNING"]
    ]
    total_count = len([
        key for key in pipeline_detail_dict.keys() if key != "ruff_codecheck"
    ])
    comment_helper.add_ci_result_labels(len(success_list) == total_count)

    logging.info("=" * 20 + "end to check and comment (mock)" + "=" * 20)


if __name__ == '__main__':
    main()
