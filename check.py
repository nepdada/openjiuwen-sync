#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# @Time    : 2024/9/19 20:16
# @Author  : Tom_zc
# @FileName: comment-pr.py
# @Software: PyCharm
import os
import re
import sys
import logging

from collections import defaultdict

import requests

from common import func_retry
from gitcode_helper import GitCodeHelper
from obs_helper import ObsHelper, read_json_from_obs

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(BASE_DIR)
sys.path.append(os.path.join(BASE_DIR, "utils"))
logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s  %(levelname)s:%(message)s")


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
        # to get the comment template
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

        # ====================== 新增 build 编译结果展示 ======================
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
        # to get the comment template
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

def get_failed_count_by_re(html_content):
    try:
        # 如果没有报告或无法读取，视为有问题
        if not html_content:
            return 1

        # 匹配 pytest-html 报告中 "Failed" 和 "Error" 的数字（兼容多语言/格式）
        failed_pattern = r'<span\s+class=["\']failed["\']>\s*(\d+)\s*(?:Failed|Failure)[,：;]?\s*</span>'
        error_pattern = r'<span\s+class=["\']error["\']>\s*(\d+)\s*(?:Error|Errors)[,：;]?\s*</span>'

        failed_match = re.search(failed_pattern, html_content, re.IGNORECASE)
        error_match = re.search(error_pattern, html_content, re.IGNORECASE)

        failed_count = int(failed_match.group(1)) if failed_match else 0
        error_count = int(error_match.group(1)) if error_match else 0

        total = failed_count + error_count

        # 若页面存在但未解析出数字，尝试更宽松的匹配；仍未找到则认为有问题
        if total == 0:
            any_num_match = re.search(r'(\d+)\s*(?:Failed|Failure|Error|Errors)', html_content, re.IGNORECASE)
            if any_num_match:
                total = int(any_num_match.group(1))
            else:
                return 1

        return total

    except Exception as e:
        print(f"解析HTML失败：{str(e)}", file=sys.stderr)
        sys.exit(1)

def read_obs_public_md_by_url(obs_md_url, encoding="utf-8"):
    """
    通过 OBS 公开 URL 读取 Markdown 文件（返回字符串格式的 MD 内容）
    :param obs_md_url: MD 文件的 OBS 公开访问 URL（浏览器可直接打开）
    :param encoding: 文件编码（MD 文件默认 utf-8，无需修改）
    :return: MD 文件内容（字符串），失败返回 None
    """
    try:
        # 发送 GET 请求（公开文件无需授权）
        response = requests.get(obs_md_url, timeout=30)
        response.raise_for_status()  # 状态码非 200 抛出异常（403/404 等）

        # MD 文件按文本格式解码，直接返回字符串（保留 Markdown 原格式：换行、标题符号等）
        md_content = response.content.decode(encoding)
        return md_content

    except requests.exceptions.RequestException as e:
        print(f"MD 文件读取失败：{str(e)}")
        print(f"请检查：1. URL 是否有效 2. 文件是否为公共读 3. 网络连通性")
        return None


def main():
    """main"""

    number = sys.argv[1]  # 第一个参数（字符串）
    token = sys.argv[2]
    owner = sys.argv[3]
    repo = sys.argv[4]
    pipeline_detail_dict = defaultdict(dict)
    codecheck = read_json_from_obs("openjiuwen-ci", repo + "/codecheck/" + number + "/codecheck.json")
    pipeline_detail_dict["codecheck"] = codecheck
    sca = read_json_from_obs("openjiuwen-ci", repo + "/sca/" + number + "/sca.json")
    pipeline_detail_dict["sca"] = sca
    anti_poison = read_json_from_obs("openjiuwen-ci", repo + "/anti_poison/" + number + "/anti_poison.json")
    pipeline_detail_dict["anti_poison"] = anti_poison
    if "studio" not in repo and "tools" not in repo and "skillhub" not in repo:
        ut_link = "https://openjiuwen-ci.obs.cn-north-4.myhuaweicloud.com/" + repo + "/ut/" + number + "/unit_test_report.html"
        pipeline_detail_dict["ut"]["link"] = ut_link
        ut_content = read_obs_public_md_by_url(ut_link)
        failednum = get_failed_count_by_re(ut_content)
        ut_result = "PASS"
        if failednum > 0:
            ut_result = "FAILED"
        pipeline_detail_dict["ut"]["status"] = ut_result
    # core, jiuwenswarm增加st测试 
    if repo == "jiuwenswarm":
        try:
            st_result = read_json_from_obs("openjiuwen-ci", repo + "/st/" + number + "/st_result.json")
            pipeline_detail_dict["st"] = st_result
        except Exception as e:
            if "ErrorCode:404" in str(e):
                pipeline_detail_dict["st"] = {
                    "status": "NOT_FOUND",
                    "link": ""
                }
            else:
                raise

    if repo == "jiuwenswarm":
        try:
            # 读取 OBS 上的构建结果：{"status":"PASS"} 或 {"status":"FAILED"}
            build_result = read_json_from_obs("openjiuwen-ci", repo + "/package/dist/" + number + "/build_result.json")
            pipeline_detail_dict["build"] = build_result
        except Exception as e:
            if "ErrorCode:404" in str(e):
                pipeline_detail_dict["build"] = {
                    "status": "FAILED",
                    "link": ""
                }
            else:
                raise

    git_code_comment_pr_helper = GitCodeCommentHelper(owner, repo, number, token)
    obs = ObsHelper()

    codecheck_status = "PASS"
    codecheck_link = "ruff_codecheck/" + number + "/ruff_check_report.md"
    ruff_codecheck_link = "https://openjiuwen-ci.obs.cn-north-4.myhuaweicloud.com/" + "/ruff_codecheck/" + number + "/ruff_check_report.md"

    if "studio" not in repo:
        pipeline_detail_dict["ruff_codecheck"]["link"] = None

        if obs.is_file_exist("openjiuwen-ci",codecheck_link):
            codecheck_status = "FAILED"
            pipeline_detail_dict["ruff_codecheck"]["link"] = ruff_codecheck_link
        pipeline_detail_dict["ruff_codecheck"]["status"] = codecheck_status
        comment = git_code_comment_pr_helper.to_comment(pipeline_detail_dict)

    else:
        pipeline_detail_dict["npm_result"]["status"] = sys.argv[5]
        pipeline_detail_dict["ruff_result"]["status"] = sys.argv[6]
        comment = git_code_comment_pr_helper.to_studio_comment(pipeline_detail_dict)

    git_code_comment_pr_helper.delete_ci_labels()
    git_code_comment_pr_helper.create_comment(comment)
    success_list = [pipeline_detail for key, pipeline_detail in pipeline_detail_dict.items()
                    if key != "ruff_codecheck" and pipeline_detail["status"] in ["COMPLETED", "PASS", "WARNING"]]
    total_count = len([key for key in pipeline_detail_dict.keys() if key != "ruff_codecheck"])
    git_code_comment_pr_helper.add_ci_result_labels(len(success_list) == total_count)

    logging.info("=" * 20 + "end to check and comment" + "=" * 20)


if __name__ == '__main__':
    main()
