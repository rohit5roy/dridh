"""The few things research may do on a page in the person's browser: expand it, close what hides it, and search.

Research reads. Some pages show the rest only after a click ("Load more", "Show replies"), hide everything behind a cookie
notice, or have a search without an address of its own. For these the plan can allow page actions
(``page_actions`` on its browser source). Everything else on a page stays refused: buying, posting, deleting, signing in.

What a control is called is never taken from the model. A click names a control by its ref in the page's outline, and Dridh
looks that ref up in the outline *it* captured last from that tab. When the tab may have changed since (it went to another
address, or something was clicked), the outline no longer counts and a new one is needed first; OpenCode Browse refuses
such a ref too. A name outside the short lists below is refused, in whatever language it is.

What this cannot see: a page may give a harmful control a harmless name. That is why the person agrees to page actions.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.workspace.layout import WorkspaceInfo

ACTIONS = frozenset({"click", "fill"})
EVENT = "browser_page"
MAY = "expand pages, close cookie notices and use search boxes"
MAX_SEARCH_CHARS = 200

_THINGS = r"(?:repl(?:y|ies)|comments?|reviews?|results?|answers?|posts?|items?|threads?|topics?|questions?|details|text|content)"
_COUNT = r"(?:\d[\d.,]*\+?\s?k?\+?)"
_EXPAND = (
    rf"(?:load|show|view|see|read|display) (?:(?:all|more|next|previous|older|newer|other|the|{_COUNT})\s?)+(?:{_THINGS})?",
    rf"(?:load|show|view|see|read|expand) {_THINGS}",
    rf"(?:{_COUNT} )?(?:more|older|newer|previous|next) {_THINGS}",
    rf"{_COUNT} {_THINGS}",
    r"more|see more|expand(?: all)?|continue reading|continue this thread|read full (?:review|story|article|post)",
    r"older|newer|search",
)
_TURN = (r"next(?: page)?|previous(?: page)?",)
_NO_COOKIES = (
    r"(?:reject|decline|refuse|deny)(?: all)?(?: (?:optional|additional|non-essential|unnecessary))?(?: cookies)?",
    r"(?:(?:use|allow|accept) )?(?:only )?(?:strictly )?(?:necessary|essential|required)(?: cookies)?(?: only)?",
    r"(?:only )?necessary(?: cookies)?|continue without (?:accepting|agreeing|consent)",
)
_CLOSE = (r"close|dismiss|×|✕|x",)
_ACCEPT = (r"(?:accept|allow)(?: all)?(?: cookies)?|i agree|agree(?: to all)?",)
_ABOUT_COOKIES = re.compile(r"\b(?:cookies?|consent|gdpr)\b", re.I)
_DIALOG = re.compile(r"^\s*- (?:alert)?dialog\b", re.M)
_SEARCH_NAME = re.compile(r"search(?: .{1,50})?", re.I)
_NOT_SEARCH = re.compile(r"pass|code|pin\b|card|mail|phone|message|comment|token|secret|key\b", re.I)
_LINE = re.compile(r'^\s*- ([a-z]+) ("(?:[^"\\]|\\.)*")((?: \[[^\[\]]*\])*)', re.I)
_REF = re.compile(r" \[ref=([A-Za-z0-9_-]+)\]")


def _error(message: str, *details: str, recovery: str | None = None) -> DridhError:
    return DridhError(ErrorCode.AUTHORIZATION_DENIED, message, details=details, recovery=recovery)


def controls(outline: str) -> dict[str, tuple[str, str]]:
    """The named controls of an outline by ref: ``{"e2": ("button", "Load more")}``. The ref counts only where Browse puts it,
    after the closed quote of the name, so a name or a paragraph that contains ``[ref=e9]`` gives none. A ref that is there
    twice with different names is dropped."""
    found: dict[str, tuple[str, str]] = {}
    unclear: set[str] = set()
    for line in outline.splitlines():
        match = _LINE.match(line)
        if match is None:
            continue
        ref = _REF.search(match.group(3))
        if ref is None:
            continue
        try:
            name = str(json.loads(match.group(2)))
        except ValueError:
            continue
        control = (match.group(1).lower(), name)
        if found.setdefault(ref.group(1), control) != control:
            unclear.add(ref.group(1))
    return {ref: control for ref, control in found.items() if ref not in unclear}


def _plain(name: str) -> str:
    """A control's name without the decoration around it: arrows, dots, brackets, spaces."""
    text = re.sub(r"\s*\(\d[\d.,]*\s?k?\+?\)$", "", " ".join(name.split()).lower())  # "View more comments (15)"
    return text if text in ("×", "✕", "x") else re.sub(r"^[^\w]+|[^\w+]+$", "", text)


def _is(name: str, patterns: tuple[str, ...]) -> bool:
    return any(re.fullmatch(pattern, name) for pattern in patterns)


def may_click(role: str, name: str, outline: str, *, accept_cookies: bool = False) -> bool:
    if role not in ("button", "link"):
        return False
    plain = _plain(name)
    if _is(plain, _EXPAND):
        return True
    if _is(plain, _TURN):  # a "Next" beside fields to fill in is a form's, not a list's
        return role == "link" or all(may_type(*control) for control in controls(outline).values() if control[0] == "textbox")
    about_cookies = bool(_ABOUT_COOKIES.search(outline))
    if _is(plain, _NO_COOKIES):
        return about_cookies  # "Decline" and "Reject all" elsewhere answer something else
    if _is(plain, _CLOSE):
        return about_cookies or bool(_DIALOG.search(outline))
    return accept_cookies and about_cookies and _is(plain, _ACCEPT)


def may_type(role: str, name: str) -> bool:
    """A field the page itself marks as a search, or a text field called "Search…"."""
    if _NOT_SEARCH.search(name):
        return False  # a password field reads as a plain textbox, whatever its label promises
    return role == "searchbox" or (role in ("textbox", "combobox") and _SEARCH_NAME.fullmatch(" ".join(name.split())) is not None)


# --- which outline is the page's -----------------------------------------------------------------------------------------

def _last(connection: sqlite3.Connection, session_id: str, chat: str, tab: str) -> dict[str, Any]:
    row = connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event=? AND "
                             "json_extract(detail_json,'$.chat')=? AND json_extract(detail_json,'$.tab')=? ORDER BY id DESC LIMIT 1",
                             (session_id, EVENT, chat, tab)).fetchone()
    return {} if row is None else json.loads(row[0])


def _note(connection: sqlite3.Connection, session_id: str, chat: str, tab: str, state: str, **more: Any) -> None:
    from dridh.research import sessions

    sessions._event(connection, session_id, EVENT, "agent:dridh/investigator", detail={"chat": chat, "tab": tab, "state": state, **more})


def before(connection: sqlite3.Connection, session_id: str, chat: str, name: str, arguments: dict[str, Any]) -> None:
    """A reading call is about to run: an outline is being taken, or the tab goes somewhere else."""
    tab = str(arguments.get("tab") or "")
    if not tab:
        return
    if name == "snapshot":
        _note(connection, session_id, chat, tab, "reading")
    elif name == "navigate":
        _note(connection, session_id, chat, tab, "changed", **({"url": str(arguments["url"])} if arguments.get("url") else {}))


def address(connection: sqlite3.Connection, session_id: str, chat: str, arguments: dict[str, Any]) -> str | None:
    """Where this conversation's tab was last sent: the address a snapshot of it is quoted from. Unknown once something was pressed since."""
    row = connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event=? AND json_extract(detail_json,'$.chat')=? AND "
                             "json_extract(detail_json,'$.tab')=? AND json_extract(detail_json,'$.state')='changed' ORDER BY id DESC LIMIT 1",
                             (session_id, EVENT, chat, str(arguments.get("tab") or ""))).fetchone()
    return None if row is None else json.loads(row[0]).get("url")


def own_tab(connection: sqlite3.Connection, session_id: str, chat: str, arguments: dict[str, Any]) -> None:
    """Investigators work at the same time in one browser: each keeps to its own tab."""
    tab = str(arguments.get("tab") or "")
    row = connection.execute("SELECT json_extract(e.detail_json,'$.chat') FROM research_session_event e WHERE e.session_id=? AND e.event=? AND "
                             "json_extract(e.detail_json,'$.tab')=? ORDER BY e.id DESC LIMIT 1", (session_id, EVENT, tab)).fetchone() if tab else None
    if row is not None and row[0] != chat and connection.execute("SELECT 1 FROM research_task WHERE opencode_session_id=? AND state='RUNNING'", (row[0],)).fetchone():
        raise _error("Another Investigator is using that tab.", recovery="Open a tab of your own: navigate without naming a tab, or make a new one, then use its number.")


def outlined(connection: sqlite3.Connection, session_id: str, chat: str, arguments: dict[str, Any], sha256: str) -> None:
    """An outline was captured. It is the page's only when nothing changed the tab since it was asked for."""
    tab = str(arguments.get("tab") or "")
    if tab and _last(connection, session_id, chat, tab).get("state") in ("reading", "read"):
        _note(connection, session_id, chat, tab, "read", sha256=sha256)


def verify(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str, chat: str, name: str,
           arguments: dict[str, Any], *, accept_cookies: bool) -> None:
    """Refuses a click or a search that is not on the lists. An allowed one is recorded, and makes the outline out of date."""
    from dridh.research.evidence import read_blob

    allowed = {"click": {"tab", "ref", "timeout"}, "fill": {"tab", "ref", "timeout", "value", "submit"}}[name]
    tab, ref = str(arguments.get("tab") or ""), str(arguments.get("ref") or "")
    extra = sorted(set(arguments) - allowed)
    if extra or not tab or not ref:
        raise _error(f"Research names a control on a page only by its ref: {name} {{tab, ref{', value, submit' if name == 'fill' else ''}}}.",
                     *([f"not taken: {', '.join(extra)}"] if extra else []), recovery="Take a snapshot of the tab and use the control's ref from it.")
    last = _last(connection, session_id, chat, tab)
    if last.get("state") != "read":
        raise _error("The page may have changed since its last outline.", recovery="Take a new snapshot of this tab, then use the ref from it.")
    outline = read_blob(workspace, str(last["sha256"]))
    control = controls(outline).get(ref)
    if control is None:
        raise _error(f"The last outline of this tab has no named control {ref[:40]}.", recovery="Take a new snapshot of this tab, then use the ref from it.")
    role, label = control
    if name == "click":
        if not may_click(role, label, outline, accept_cookies=accept_cookies):
            raise _error(f"Research may not press {role} \"{label[:80]}\": it may only {MAY}.",
                         recovery="A link: take the snapshot with mode \"aria\", which gives its address (/url), and navigate to that. "
                                  "Anything else on the page is the person's to do.")
        _note(connection, session_id, chat, tab, "changed", did="click", control=f"{role} \"{label[:120]}\"")
        return
    value = arguments.get("value")
    if not may_type(role, label):
        raise _error(f"Research may type only into a page's search, not into {role} \"{label[:80]}\".",
                     recovery="Navigate to the site's search address instead, when it has one.")
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_SEARCH_CHARS or re.search(r"[\r\n]", value):
        raise _error(f"A search is one line of at most {MAX_SEARCH_CHARS} characters.")
    _note(connection, session_id, chat, tab, "changed", did="search", control=f"{role} \"{label[:120]}\"", value=value)
