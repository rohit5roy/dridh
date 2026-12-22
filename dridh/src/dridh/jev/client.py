"""Optional Jev System One client with bounded behaviour and a deterministic fallback.

Jev is never on the critical path of a Dridh workflow. The client makes at most two
attempts per call, each with a hard timeout, and never retries indefinitely. Every
failure, including a missing configuration, returns an outcome that carries the
deterministic fallback answers. Nothing here raises into the workflow, except for
invalid questions, which are programming errors and are refused before any network
call.

Live behaviour is NOT measured by the tests in this repository. The tests use local
stub servers only.
"""

from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any
from urllib.parse import urlparse

from dridh.common.errors import DridhError, ErrorCode
from dridh.common.redaction import redact

ENDPOINT_PATH = "/inference/systemone/v1/systemone"
CHAT_PATH = "/chat/completions"
# OpenCode's own gateways (Zen, OpenCode Go) refuse a chat request without a session header (HTTP 400 MissingSessionID).
OPENCODE_GATEWAY_HOSTS = ("opencode.ai",)
DEFAULT_PROVIDER_NAME = "opencode"
MAX_OPENAI_ANSWER_CHARS = 20_000
DEFAULT_BASE_URL = "https://opencode.ai"
# Where the built-in SystemOne provider finds its key, in order: Dridh's own variable, the OpenCode provider credential,
# and OPENCODE_API_KEY, the name OpenCode itself uses for its key.
BUILTIN_KEY_ENVS = ("DRIDH_JEV_API_KEY", "OPENCODE_PROVIDER_CREDENTIAL", "OPENCODE_API_KEY")


def builtin_key() -> str | None:
    return next((os.environ[name] for name in BUILTIN_KEY_ENVS if os.environ.get(name)), None)
DEFAULT_MODEL = "jev-1.13-free"
QUESTION_TYPES = frozenset({"noul", "choice", "score"})
MAX_STATE_CHARS = 4000
MAX_QUESTIONS = 8
MAX_ATTEMPTS = 2
DEFAULT_TIMEOUT_SECONDS = 10.0
MAX_TIMEOUT_SECONDS = 30.0
MAX_RETRY_AFTER_SECONDS = 5.0
RETRY_BACKOFF_SECONDS = 1.0
# Endpoint paths people paste with the address. Dridh adds the path itself, so a pasted one is removed.
PASTED_ENDPOINTS = ("/chat/completions", ENDPOINT_PATH, "/completions")
KIND_LABELS = {"systemone": "decision model", "openai_compatible": "chat model"}


def normalise_address(url: str | None, kind: str, path: str | None = None) -> tuple[str | None, list[str]]:
    """The address Dridh should call, and notes for the person: a pasted endpoint path is removed (Dridh adds it), and a
    chat address with no version segment is flagged, because most chat-completions servers expect one (``…/v1``)."""
    if not url:
        return None, []
    notes: list[str] = []
    address = url.strip().rstrip("/")
    for suffix in sorted({*PASTED_ENDPOINTS, *([path] if path else [])}, key=len, reverse=True):
        if address.endswith(suffix):
            trimmed = address[: -len(suffix)].rstrip("/")
            notes.append(f"Removed {suffix} from the address: Dridh adds the endpoint itself.")
            address = trimmed
            break
    if kind == "openai_compatible":
        path = urlparse(address).path
        if not any(part[:1] == "v" and part[1:].isdigit() for part in path.split("/")):
            notes.append("A chat-model address usually ends in a version such as /v1 (for example https://example.com/v1); "
                         "without it the server may answer 404 or 405.")
    return address or None, notes


class JevStatus(str, Enum):
    ANSWERED = "ANSWERED"
    DISABLED = "DISABLED"
    UNAVAILABLE = "UNAVAILABLE"
    TIMEOUT = "TIMEOUT"
    QUOTA_EXHAUSTED = "QUOTA_EXHAUSTED"
    PROVIDER_FAILURE = "PROVIDER_FAILURE"
    MALFORMED = "MALFORMED"
    KEY_REFUSED = "KEY_REFUSED"  # the service answered 401/403: it did not accept the key (or wants one)


@dataclass(frozen=True)
class JevQuestion:
    key: str
    type: str
    instructions: str
    criteria: Any = None

    def to_wire(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"type": self.type, "instructions": self.instructions}
        if self.criteria is not None:
            payload["criteria"] = self.criteria
        return payload


@dataclass(frozen=True)
class JevOutcome:
    status: JevStatus
    answers: dict[str, Any]
    used_fallback: bool
    attempts: int
    detail: str = ""
    details: tuple[str, ...] = field(default_factory=tuple)
    provider: str = ""  # which provider produced (or last failed to produce) the answer
    model: str = ""
    kind: str = ""
    self_reported: bool = False  # the confidence came from the model's own statement, not from SystemOne probabilities
    trail: tuple[tuple[str, str, str], ...] = ()  # (provider, model, status) for every provider that was asked, in order

    @property
    def decided_by_jev(self) -> bool:
        return self.status is JevStatus.ANSWERED


Fallback = Callable[[JevQuestion], Any]


def _validate(questions: list[JevQuestion], state: str) -> None:
    if not isinstance(state, str) or not state.strip() or len(state) > MAX_STATE_CHARS:
        raise DridhError(
            ErrorCode.VALIDATION_FAILED,
            f"Jev state must be a non-empty string of at most {MAX_STATE_CHARS} characters.",
        )
    if not 1 <= len(questions) <= MAX_QUESTIONS:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"Jev requires 1 to {MAX_QUESTIONS} questions.")
    keys = set()
    for question in questions:
        if question.type not in QUESTION_TYPES:
            raise DridhError(
                ErrorCode.VALIDATION_FAILED,
                "Unsupported Jev question type.",
                details=(f"type: {question.type}", f"allowed: {', '.join(sorted(QUESTION_TYPES))}"),
            )
        if not question.key or question.key in keys:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Jev question keys must be unique and non-empty.")
        keys.add(question.key)


def _probabilities_are_valid(value: Any, expected_keys: set[str]) -> bool:
    if not isinstance(value, dict) or set(value) != expected_keys:
        return False
    probabilities = list(value.values())
    if not all(isinstance(item, int | float) and not isinstance(item, bool) and math.isfinite(float(item)) and 0.0 <= float(item) <= 1.0 for item in probabilities):
        return False
    return abs(sum(float(item) for item in probabilities) - 1.0) <= 0.02


def _answer_is_well_formed(question: JevQuestion, answer: Any, *, stated: bool = False) -> bool:
    """A typed answer in the shape its question asks for. A decision model's choice and score answers carry real
    probabilities; a chat model's (``stated``) carry only the confidence it stated, which is never turned into
    probabilities."""
    if not isinstance(answer, dict) or answer.get("type") != question.type:
        return False
    if question.type == "noul":
        if set(answer) != {"type", "noul"}:
            return False
        value = answer.get("noul")
        return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(float(value)) and 0.0 <= float(value) <= 1.0
    if question.type == "choice":
        if set(answer) != ({"type", "choice", "confidence"} if stated else {"type", "choice", "confidence", "probabilities"}):
            return False
        choice = answer.get("choice")
        confidence = answer.get("confidence")
        criteria = question.criteria if isinstance(question.criteria, dict) else {}
        expected = set(criteria)
        if not isinstance(choice, str) or choice not in expected:
            return False
        if not isinstance(confidence, int | float) or isinstance(confidence, bool) or not math.isfinite(float(confidence)) or not 0.0 <= float(confidence) <= 1.0:
            return False
        return stated or _probabilities_are_valid(answer.get("probabilities"), expected)
    if question.type == "score":
        if set(answer) != ({"type", "score", "confidence", "legend"} if stated else {"type", "score", "confidence", "legend", "probabilities"}):
            return False
        criteria = question.criteria if isinstance(question.criteria, list) else []
        expected = {str(index) for index in range(len(criteria))}
        score = answer.get("score")
        confidence = answer.get("confidence")
        legend = answer.get("legend")
        if not isinstance(score, int | float) or isinstance(score, bool) or not math.isfinite(float(score)):
            return False
        if not 0 <= float(score) <= max(0, len(criteria) - 1):
            return False
        if not isinstance(confidence, int | float) or isinstance(confidence, bool) or not math.isfinite(float(confidence)) or not 0.0 <= float(confidence) <= 1.0:
            return False
        if not isinstance(legend, dict) or set(legend) != expected:
            return False
        if any(legend[str(index)] != label for index, label in enumerate(criteria)):
            return False
        return stated or _probabilities_are_valid(answer.get("probabilities"), expected)
    return False


class JevClient:
    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str = DEFAULT_MODEL,
        api_key: str | None = None,
        timeout_seconds: float | None = None,
        opener: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        kind: str = "systemone",
        name: str = DEFAULT_PROVIDER_NAME,
        path: str | None = None,
        key_source: str | None = None,
    ) -> None:
        if kind not in ("systemone", "openai_compatible"):
            raise DridhError(ErrorCode.CONFIGURATION_ERROR, f"Unknown Jev provider kind '{kind}'.")
        self.kind = kind
        self.name = name
        configured = base_url if base_url is not None else os.environ.get("DRIDH_JEV_URL")
        if not configured and kind == "systemone" and (api_key or builtin_key()):
            configured = DEFAULT_BASE_URL
        # Where a decision model answers under its address: the provider's own path, DRIDH_JEV_PATH, or SystemOne's.
        self.path = (path or os.environ.get("DRIDH_JEV_PATH") or ENDPOINT_PATH) if kind == "systemone" else CHAT_PATH
        self.path = "/" + self.path.strip().strip("/")
        self.base_url, self.address_notes = normalise_address(configured, kind, self.path)
        self.model = model
        self.api_key = api_key if api_key is not None else builtin_key()
        self.key_source = key_source or ("given" if self.api_key else "none")  # where the key came from, never the key
        raw_timeout = timeout_seconds if timeout_seconds is not None else float(os.environ.get("DRIDH_JEV_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS))
        if not 0 < raw_timeout <= MAX_TIMEOUT_SECONDS:
            raise DridhError(
                ErrorCode.CONFIGURATION_ERROR,
                f"Jev timeout must be greater than zero and at most {MAX_TIMEOUT_SECONDS:g} seconds.",
            )
        self.timeout_seconds = raw_timeout
        self._opener = opener or urllib.request.urlopen
        self._sleep = sleep
        self._session = f"dridh-jev-{uuid.uuid4().hex[:12]}"  # one per client: the gateway routes a client's calls together

    @property
    def enabled(self) -> bool:
        return self.base_url is not None

    @property
    def endpoint(self) -> str | None:
        """The exact URL Dridh calls, shown to the person before a test and in every HTTP error."""
        if not self.base_url:
            return None
        return f"{self.base_url}{self.path}"

    def evaluate(self, state: str, questions: list[JevQuestion], fallback: Fallback) -> JevOutcome:
        _validate(questions, state)
        fallback_answers = {question.key: fallback(question) for question in questions}
        if not self.enabled:
            return JevOutcome(JevStatus.DISABLED, fallback_answers, True, 0, "Jev is not configured; the deterministic fallback was used.")

        url, body = self._request(state, questions)
        status = JevStatus.UNAVAILABLE
        detail = "Jev did not answer."
        attempts = 0
        for attempt in range(1, MAX_ATTEMPTS + 1):
            attempts = attempt
            outcome = self._attempt(url, body)
            if isinstance(outcome, dict):
                parsed = self._parse(outcome, questions)
                if parsed is not None:
                    return self._labelled(JevOutcome(JevStatus.ANSWERED, parsed, False, attempts, "Jev answered."))
                status, detail = JevStatus.MALFORMED, _malformed_detail(outcome, self.kind)
                break
            status, detail, retry_after, retryable = outcome
            if not retryable:
                break
            if attempt < MAX_ATTEMPTS:
                self._sleep(min(retry_after if retry_after is not None else RETRY_BACKOFF_SECONDS, MAX_RETRY_AFTER_SECONDS))
        if status is JevStatus.TIMEOUT:
            detail = (f"Jev did not answer: {attempts} attempt{'s' if attempts != 1 else ''} of {self.timeout_seconds:g} seconds each "
                      f"({self.name} · {self.model}). A slower model needs a longer timeout (timeout_seconds, up to "
                      f"{MAX_TIMEOUT_SECONDS:g}).")
        return self._labelled(JevOutcome(status, fallback_answers, True, attempts, detail))

    def _labelled(self, outcome: JevOutcome) -> JevOutcome:
        from dataclasses import replace

        return replace(outcome, provider=self.name, model=self.model, kind=self.kind,
                       self_reported=self.kind == "openai_compatible" and outcome.status is JevStatus.ANSWERED)

    def _request(self, state: str, questions: list[JevQuestion]) -> tuple[str, bytes]:
        if self.kind == "systemone":
            body = {"model": self.model, "state": state, "questions": {question.key: question.to_wire() for question in questions}}
            return f"{self.base_url}{self.path}", json.dumps(body).encode("utf-8")
        body = {
            "model": self.model, "temperature": 0, "max_tokens": 4096, "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": _EVALUATOR_SYSTEM_PROMPT},
                         {"role": "user", "content": _evaluator_user_prompt(state, questions)}],
        }
        return f"{self.base_url}{self.path}", json.dumps(body).encode("utf-8")

    def _attempt(self, url: str, body: bytes) -> dict[str, Any] | tuple[JevStatus, str, float | None, bool]:
        headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "dridh-jev-client/1.0"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.kind == "openai_compatible" and _is_opencode_gateway(url):
            headers["x-opencode-session"] = self._session
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with self._opener(request, timeout=self.timeout_seconds) as response:
                raw = response.read(1_000_000)
        except urllib.error.HTTPError as exc:
            retry_after = _retry_after(exc.headers)
            try:
                error_body = exc.read(2000)
            except OSError:
                error_body = b""
            safe_detail = str(redact(error_body.decode("utf-8", errors="replace"))).strip()[:400]
            if exc.code == 429:
                # One bounded retry after the advertised delay; a second rate limit is reported.
                return JevStatus.QUOTA_EXHAUSTED, "Jev rate limit was reached.", retry_after if retry_after is not None else 0.0, True
            if exc.code in (402, 403) and b"quota" in error_body.lower():
                return JevStatus.QUOTA_EXHAUSTED, "Jev quota is exhausted.", None, False
            if exc.code in (401, 403):
                return JevStatus.KEY_REFUSED, self._refused_detail(exc.code, url, safe_detail), None, False
            if exc.code >= 500:
                detail = f"Jev returned HTTP {exc.code} from {url}."
                if safe_detail:
                    detail += f" Provider detail: {safe_detail}"
                return JevStatus.PROVIDER_FAILURE, detail, retry_after, True
            detail = f"Jev rejected the request with HTTP {exc.code} from {url}."
            if exc.code in (404, 405):
                detail += (f" Check the address, the kind and the path: this {KIND_LABELS.get(self.kind, self.kind)} is called at "
                           f"<address>{self.path}. A decision model's path can be set (default {ENDPOINT_PATH}); a chat model "
                           f"is called at <address>{CHAT_PATH} (its address usually ends in /v1).")
            if safe_detail:
                detail += f" Provider detail: {safe_detail}"
            return JevStatus.PROVIDER_FAILURE, detail, None, False
        except TimeoutError:
            return JevStatus.TIMEOUT, f"Jev did not answer within {self.timeout_seconds:g} seconds.", None, True
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                return JevStatus.TIMEOUT, f"Jev did not answer within {self.timeout_seconds:g} seconds.", None, True
            return JevStatus.UNAVAILABLE, str(redact(f"Jev is unavailable: {exc.reason}")), None, True
        except OSError as exc:
            return JevStatus.UNAVAILABLE, str(redact(f"Jev is unavailable: {type(exc).__name__}")), None, True
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return JevStatus.MALFORMED, "Jev returned a body that is not JSON.", None, False
        if not isinstance(parsed, dict):
            return JevStatus.MALFORMED, "Jev returned a body that is not an object.", None, False
        return parsed

    def _refused_detail(self, code: int, url: str, provider_detail: str) -> str:
        """What a 401/403 means for this key, and how to fix it. Names where the key came from, never the key."""
        source = self.key_source
        where = {"none": "no key", "given": "the key it was given", "saved": "the key saved in your Dridh settings", "reference": "the key set in dridh.yaml"}.get(
            source, f"the key from {source[4:]}" if source.startswith("env:") else "the key")
        gateway = _is_opencode_gateway(url) or self.name == DEFAULT_PROVIDER_NAME  # SystemOne: its free model takes no key
        service = "SystemOne" if self.kind == "systemone" and gateway else self.name
        if source == "none":
            text = (f"{service} answered HTTP {code}: it needs a key for {self.model}. Save one on OpenCode's key screen (Integrations, then “Dridh: Jev evaluator”) "
                    f"(or the panel's Set key…)" + (", or choose a free model, which needs none." if gateway else "."))
        elif gateway:
            text = (f"{service} refused {where}. The free model needs no key: unset it, choose 'No key', or save the right key "
                    f"on OpenCode's key screen (Integrations, then “Dridh: Jev evaluator”).")
        else:
            text = f"{service} refused {where}. Save the right key on OpenCode's key screen (Integrations, then “Dridh: Jev evaluator”), or fix the variable."
        return text + (f" Provider detail: {provider_detail}" if provider_detail else "")

    def _parse(self, document: dict[str, Any], questions: list[JevQuestion]) -> dict[str, Any] | None:
        if self.kind == "openai_compatible":
            return _parse_chat_completion(document, questions)
        return self._parse_systemone(document, questions)

    @staticmethod
    def _parse_systemone(document: dict[str, Any], questions: list[JevQuestion]) -> dict[str, Any] | None:
        if set(document) - {"model", "answers", "usage", "id", "provider"}:  # id and provider: a gateway's own bookkeeping (OpenRouter)
            return None
        answers = document.get("answers")
        expected_keys = {question.key for question in questions}
        if not isinstance(answers, dict) or set(answers) != expected_keys:
            return None
        parsed: dict[str, Any] = {}
        for question in questions:
            answer = answers.get(question.key)
            if not _answer_is_well_formed(question, answer):
                return None
            parsed[question.key] = answer
        return parsed


def _is_opencode_gateway(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == known or host.endswith(f".{known}") for known in OPENCODE_GATEWAY_HOSTS)


def _retry_after(headers: Mapping[str, str] | None) -> float | None:
    if not headers:
        return None
    raw = headers.get("Retry-After")
    try:
        return max(0.0, float(raw)) if raw is not None else None
    except ValueError:
        return None


_EVALUATOR_SYSTEM_PROMPT = (
    "You are a careful evaluator that advises a human review process. Judge only the evidence in the supplied state. "
    "Reply with one JSON object and nothing else."
)


def _evaluator_user_prompt(state: str, questions: list[JevQuestion]) -> str:
    lines = ["State to evaluate:", state, "", 'Answer every question. Reply as {"answers": {"<key>": <answer>, ...}} where:']
    for question in questions:
        if question.type == "noul":
            shape = '{"type": "noul", "noul": <number from 0 to 1>}'
        elif question.type == "choice":
            options = ", ".join(f'"{key}" ({text})' for key, text in (question.criteria or {}).items())
            shape = f'{{"type": "choice", "choice": <one of: {options}>, "confidence": <number from 0 to 1>}}'
        else:
            labels = "; ".join(f"{index} = {label}" for index, label in enumerate(question.criteria or []))
            shape = f'{{"type": "score", "score": <whole number: {labels}>, "confidence": <number from 0 to 1>}}'
        lines.append(f'- "{question.key}": {question.instructions} Answer shape: {shape}')
    return "\n".join(lines)


def _malformed_detail(document: dict[str, Any], kind: str) -> str:
    """Why an answer was refused, in words a person can act on. A reasoning model can spend its whole answer budget
    thinking and return no text (finish_reason "length"): that is a model choice to change, not a broken contract."""
    if kind == "openai_compatible":
        try:
            choice = document["choices"][0]
            content = choice["message"].get("content")
        except (KeyError, IndexError, TypeError, AttributeError):
            return "Jev's chat model returned a reply without a message."
        if not content and choice.get("finish_reason") == "length":
            return ("Jev's chat model used its whole answer budget thinking and returned no answer. Choose a model "
                    "that answers directly, or one without long reasoning.")
        if not content:
            return "Jev's chat model returned an empty answer."
        return "Jev's chat model answered, but not with the JSON answers asked for."
    return "Jev returned a response that does not match the contract."


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


def _parse_chat_completion(document: dict[str, Any], questions: list[JevQuestion]) -> dict[str, Any] | None:
    """Turn a chat-completions reply into the same strict typed answers SystemOne returns. Anything off is MALFORMED."""
    try:
        content = document["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None
    if not isinstance(content, str) or len(content) > MAX_OPENAI_ANSWER_CHARS:
        return None
    try:
        reply = json.loads(_strip_fences(content))
    except ValueError:
        return None
    raw = reply.get("answers") if isinstance(reply, dict) else None
    if not isinstance(raw, dict) or set(raw) != {question.key for question in questions}:
        return None
    parsed: dict[str, Any] = {}
    for question in questions:
        item = raw[question.key]
        if not isinstance(item, dict) or item.get("type", question.type) != question.type:
            return None
        if question.type == "noul":
            answer: dict[str, Any] = {"type": "noul", "noul": item.get("noul")}
        else:
            confidence = item.get("confidence")
            if not isinstance(confidence, int | float) or isinstance(confidence, bool) or not 0.0 <= float(confidence) <= 1.0:
                return None
            confidence = float(confidence)
            if question.type == "choice":
                criteria = question.criteria if isinstance(question.criteria, dict) else {}
                choice = item.get("choice")
                if not isinstance(choice, str) or choice not in criteria:
                    return None
                answer = {"type": "choice", "choice": choice, "confidence": confidence}
            else:
                labels = question.criteria if isinstance(question.criteria, list) else []
                score = item.get("score")
                if not isinstance(score, int | float) or isinstance(score, bool) or int(score) != score or not 0 <= int(score) < max(1, len(labels)):
                    return None
                answer = {"type": "score", "score": int(score), "confidence": confidence,
                          "legend": {str(index): label for index, label in enumerate(labels)}}
        if not _answer_is_well_formed(question, answer, stated=True):
            return None
        parsed[question.key] = answer
    return parsed
