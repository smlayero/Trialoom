"""Pinned, read-only downloads from the workbench's configured community."""

import json
import os
import re
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit

from trialoom.contracts.http import MAX_REQUEST_BYTES, ApiError, encode_request
from trialoom.environment_catalog import MIN_SUITE_WORKFLOWS, EnvironmentDefinition
from trialoom.integrations.remote import check_base_url, public_opener

OFFICIAL_COMMUNITY = "https://trialoom.cv"


def community_origin(*, local: bool = False) -> str:
    """Allow the default on personal workbenches. An explicit empty setting opts out."""
    default = OFFICIAL_COMMUNITY if local else ""
    origin = os.environ.get("TRIALOOM_COMMUNITY_URL", default).strip().removesuffix("/")
    if not origin:
        return ""
    check_base_url(origin)
    parts = urlsplit(origin)
    if (
        parts.path
        or parts.username is not None
        or parts.password is not None
        or parts.port == 0
        or parts.netloc.endswith(":")
        or not origin.isascii()
        or re.search(r"[\s\x00-\x1f\x7f\\?#%]", origin)
    ):
        raise ValueError("Expected a community origin without credentials, path or query")
    return origin


def check_release_id(slug: str, revision: str) -> None:
    if not re.fullmatch(r"[a-z0-9-]{1,128}", slug) or not re.fullmatch(
        r"[1-9][0-9]{0,9}", revision
    ):
        raise ValueError(
            "Expected a community slug and a positive revision, e.g. meetings --revision 1"
        )


def community_release(slug: str, revision: str, *, local: bool = False) -> dict[str, Any]:
    """Read one pinned public suite from the operator-configured community."""
    check_release_id(slug, revision)
    try:
        origin = community_origin(local=local)
    except ValueError as exc:
        raise ApiError(503, "工作台的社区地址配置无效。") from exc
    if not origin:
        raise ApiError(503, "工作台尚未绑定环境社区，可从社区下载 JSON 后导入。")
    # No cookie jar or workbench credential is shared with the community.
    try:
        client = public_opener(origin)
        client.addheaders = [
            ("User-Agent", "Trialoom-Workbench/0.1 (+https://github.com/smlayero/Trialoom)"),
            ("Accept", "application/json"),
        ]
        with client.open(f"{origin}/community/{slug}/v/{revision}/download", timeout=10) as r:
            raw = r.read(MAX_REQUEST_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        if exc.code == 404:
            raise ApiError(404, "社区中找不到这个版本。") from exc
        raise ApiError(
            502, f"社区下载失败（HTTP {exc.code}）。可在浏览器下载 JSON，再从创建环境页导入。"
        ) from exc
    except (OSError, HTTPException) as exc:
        raise ApiError(
            502, "无法连接环境社区，请检查工作台网络或代理，也可下载 JSON 后离线导入。"
        ) from exc
    if len(raw) > MAX_REQUEST_BYTES:
        raise ApiError(413, "社区环境超过 64 KiB。")
    try:
        body: dict[str, Any] = json.loads(raw.decode("utf-8"))
        if len(encode_request(body)) > MAX_REQUEST_BYTES:
            raise ApiError(413, "社区环境超过 64 KiB。")
        package = EnvironmentDefinition.model_validate(body)
        if len(package.test_points) < MIN_SUITE_WORKFLOWS:
            raise ValueError("Expected a full suite")
        package.check()
    except (ValueError, RecursionError) as exc:
        raise ApiError(422, "该版本不符合当前工作台的整套环境格式。") from exc
    # Keep optional defaults omitted so the package stays within the import limit.
    return body
