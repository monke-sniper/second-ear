"""Checks Haiku's reply before any of it can reach the screen or a push.

In: the raw reply text, the allowed scam types, and the known organisation ids.
Out: the four validated fields, or the name of the first check that failed.
It does not call the model, look up phone numbers, or log anything.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Collection, Iterable

from server.explainer_prompt import NUMBER_MIN_DIGITS
from server.numbers import DIGIT_RUN, has_number_run

# Frozen by docs/SPEC.md §5.
SAFE_EXIT_MIN_CHARS = 3
SAFE_EXIT_MAX_CHARS = 160
REASON_MAX_CHARS = 120

OK = "ok"
BAD_JSON = "bad_json"
# What "no organisation" is called in an answer held to a JSON schema. Not every model
# can be handed a schema that allows null (the page's on-device one), so its schema
# lists this word next to the organisation ids. Only that answer may use it.
NO_ORG = "none"
# A long reason from the page's model is cut, not refused (docs/SPEC.md §5). A cut at a
# sentence or a clause is only taken when it leaves at least this much.
REASON_MIN_CLAUSE_CHARS = 40
_SENTENCE_ENDS = ".!?"
_CLAUSE_ENDS = ",;:"


@dataclass(frozen=True)
class Reply:
    """The model's answer after every SPEC §5 check has passed."""

    scam_type: str
    reason: str
    safe_exit_line: str
    claimed_org: str | None


def _parse_object(text: str) -> dict[str, Any] | None:
    """The JSON object in `text`, tolerating a code fence or a stray sentence around it."""
    stripped = text.strip()
    inner = stripped[stripped.find("{") : stripped.rfind("}") + 1]
    for candidate in (stripped, inner):
        try:
            data = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    return None


def fit_reason(reason: str) -> str | None:
    """`reason`, cut to the length limit at the best place there is to stop.

    In order: the last whole sentence that fits, the last clause that fits (closed with
    a full stop), the last whole word. Never mid-word and never with an ellipsis: the
    family reads this in a push. None when there is no whole word to end on.
    """
    if len(reason) <= REASON_MAX_CHARS:
        return reason
    head = reason[:REASON_MAX_CHARS]
    sentence = max(head.rfind(mark) for mark in _SENTENCE_ENDS)
    if sentence + 1 >= REASON_MIN_CLAUSE_CHARS:
        return head[: sentence + 1]
    clause = max(head.rfind(mark) for mark in _CLAUSE_ENDS)
    if clause >= REASON_MIN_CLAUSE_CHARS:
        return head[:clause].rstrip() + "."
    ends_on_a_word = reason[REASON_MAX_CHARS : REASON_MAX_CHARS + 1] == " "
    word = len(head) if ends_on_a_word else head.rfind(" ")
    if word <= 0:
        return None
    return head[:word].rstrip(" " + _CLAUSE_ENDS)


def org_was_said(names: Iterable[str], transcript: str) -> bool:
    """True when one of an organisation's names is in `transcript` as whole words.

    Any letter case, any run of spaces between its words. "chase" inside "purchase" is
    not a mention.
    """
    heard = transcript.lower()
    for name in names:
        spelled = r"\s+".join(re.escape(word) for word in name.lower().split())
        if spelled and re.search(rf"(?<![a-z0-9]){spelled}(?![a-z0-9])", heard):
            return True
    return False


def _reason_ok(reason: str) -> bool:
    # "Nothing on the wire ever carries a raw digit run" (docs/SPEC.md §3).
    return len(reason) <= REASON_MAX_CHARS and not has_number_run(reason, DIGIT_RUN)


def _safe_exit_ok(line: str) -> bool:
    if not SAFE_EXIT_MIN_CHARS <= len(line) <= SAFE_EXIT_MAX_CHARS:
        return False
    if any(char.isdigit() for char in line):
        return False
    # In the line the person says out loud, even a short spoken number is refused.
    return not has_number_run(line, NUMBER_MIN_DIGITS)


def check_reply(
    text: str,
    scam_types: Collection[str],
    org_ids: Collection[str],
    *,
    no_org: str | None = None,
    trim_reason: bool = False,
) -> tuple[Reply | None, str]:
    """Validate the reply. Returns `(reply, "ok")` or `(None, <failed check>)`.

    The failure code names the check only — never the reply text — so it is safe to
    log and to show in the demo console. `no_org`, when given, is a word the reply may
    use in `claimed_org` to mean no organisation; it is read as null. `trim_reason` cuts a
    reason that runs past the limit (`fit_reason`) where it would otherwise be refused.
    """
    data = _parse_object(text)
    if data is None:
        return None, BAD_JSON

    scam_type = data.get("scam_type")
    if not isinstance(scam_type, str) or scam_type not in scam_types:
        return None, "invalid:scam_type"

    reason = data.get("reason")
    if trim_reason and isinstance(reason, str):
        reason = fit_reason(reason.strip())
    if not isinstance(reason, str) or not _reason_ok(reason.strip()):
        return None, "invalid:reason"

    line = data.get("safe_exit_line")
    if not isinstance(line, str) or not _safe_exit_ok(line.strip()):
        return None, "invalid:safe_exit_line"

    claimed_org = data.get("claimed_org")
    if no_org is not None and claimed_org == no_org:
        claimed_org = None
    if claimed_org is not None and not isinstance(claimed_org, str):
        return None, "invalid:claimed_org"
    if claimed_org is not None and claimed_org not in org_ids:
        return None, "invalid:claimed_org"

    return Reply(scam_type, reason.strip(), line.strip(), claimed_org), OK
