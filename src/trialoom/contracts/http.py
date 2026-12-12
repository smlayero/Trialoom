"""Shared request encoding, pagination and errors for Trialoom HTTP clients and hosts."""

import json
import re
from urllib.parse import parse_qs

MAX_REQUEST_BYTES = 64 * 1024


def encode_request(payload: object) -> bytes:
    """Use compact UTF-8 on the wire and for offline template size checks."""
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return text.encode("utf-8")


class ApiError(Exception):
    def __init__(self, status: int, message: str, **details: object):
        super().__init__(message)
        self.status = status
        self.details = details


def parse_page(query: str, *, allow_standalone: bool = False) -> tuple[int, str, bool]:
    allowed = {"limit", "after"}
    if allow_standalone:
        allowed.add("standalone")
    try:
        params = parse_qs(
            query, strict_parsing=True, keep_blank_values=True, max_num_fields=len(allowed)
        )
    except ValueError as exc:
        raise ApiError(400, "Invalid pagination") from exc
    limit = params.get("limit", ["50"])[0]
    after = params.get("after", [""])[0]
    if (
        params.keys() - allowed
        or params.get("standalone", ["1"]) != ["1"]
        or any(len(v) != 1 for v in params.values())
        or not re.fullmatch(r"[1-9][0-9]{0,2}", limit)
        or int(limit) > 100
        or ("after" in params and not re.fullmatch("[a-f0-9]{32}", after))
    ):
        raise ApiError(400, "Invalid limit or cursor")
    return int(limit), after, "standalone" in params
