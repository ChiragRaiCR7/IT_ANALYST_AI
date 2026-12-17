"""Groq calls for the orchestrator and specialist models: checked, asked again once when wrong, and logged."""
import json
import logging
import os
import re
import sys
import time
from collections.abc import Callable
from datetime import datetime

import groq

from app.events import one_line

log = logging.getLogger(__name__)

DEFAULT_MODELS = {"orchestrator": "openai/gpt-oss-120b", "specialist": "openai/gpt-oss-20b"}
MODEL_SETTINGS = {"orchestrator": "GROQ_ORCHESTRATOR_MODEL", "specialist": "GROQ_SPECIALIST_MODEL"}
REASONING_EFFORT = {"orchestrator": "medium", "specialist": "low"}
MAX_REPLY_TOKENS = 2000

MAX_ATTEMPTS = 2   # a wrong answer is sent back once

# Mistakes in the setup (key, model name, request settings): no case can succeed, so they stop the run.
SETUP_ERRORS = (groq.AuthenticationError, groq.PermissionDeniedError, groq.NotFoundError, groq.BadRequestError,
                groq.UnprocessableEntityError)
RECORD_ID = re.compile(r"\b(ALR|DEP|CHG)[-‐-―](\d+)\b")   # models often write a non-breaking hyphen

Check = Callable[[dict], str | None]   # what is wrong with a reply, or None


def model_for(role: str) -> str:
    return os.environ.get(MODEL_SETTINGS[role]) or DEFAULT_MODELS[role]


class GroqLLM:
    """llm(role, system_prompt, payload) -> dict. Reads GROQ_API_KEY and GROQ_BASE_URL from the environment."""

    def __init__(self, client=None):
        # The SDK retries rate limits and server errors itself, waiting as long as Groq asks.
        self.client = client or groq.Groq(max_retries=5, timeout=60)

    def __call__(self, role: str, system: str, payload: dict) -> dict:
        reply = self.client.chat.completions.create(
            model=model_for(role),
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            response_format={"type": "json_object"},
            temperature=0,
            reasoning_effort=REASONING_EFFORT[role],
            include_reasoning=False,
            max_completion_tokens=MAX_REPLY_TOKENS,
        )
        choice = reply.choices[0]
        if getattr(choice, "finish_reason", None) == "length":
            raise ValueError("The model's reply was cut off by the token limit")
        parsed = json.loads(choice.message.content or "")
        if not isinstance(parsed, dict):
            raise ValueError("The model's reply was not a JSON object")
        return parsed


class CallLog:
    """Wraps the model for one run and records every call, rejected and failed ones included."""

    def __init__(self, llm):
        self.llm, self.calls = llm, []

    def __call__(self, role: str, system: str, payload: dict) -> dict:
        record = {"at": datetime.now().astimezone().isoformat(timespec="milliseconds"), "role": role,
                  "task": payload.get("task"), "model": model_for(role), "system": system, "payload": payload}
        started, outcome = time.perf_counter(), "replied"
        try:
            record["reply"] = self.llm(role, system, payload)
            return record["reply"]
        except Exception as error:
            record["error"] = outcome = one_line(error)
            raise
        finally:
            record["seconds"] = round(time.perf_counter() - started, 2)
            self.calls.append(record)
            log.info("model call  %s task=%s model=%s %.2fs", outcome, record["task"], record["model"], record["seconds"])


def check_summary(payload: dict) -> Check:
    """A summary must say something, and may name only alerts, deployments and changes from its evidence."""
    known = {f"{kind}-{number}" for kind, number in RECORD_ID.findall(json.dumps(payload, ensure_ascii=False))}

    def check(reply: dict) -> str | None:
        summary = reply.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            return "'summary' must be a non-empty string"
        unknown = sorted({f"{kind}-{number}" for kind, number in RECORD_ID.findall(summary)} - known)
        return f"'summary' names {', '.join(unknown)}, which is not in the evidence" if unknown else None
    return check


def ask(llm, role: str, system: str, payload: dict, check: Check | None = None) -> tuple[dict, list[str]]:
    """Call the model and check its reply. A wrong reply is sent back with the reason; if it is still wrong, or the
    model cannot be reached, return ({}, [what went wrong]) so the policy can still answer."""
    request = payload
    for _ in range(MAX_ATTEMPTS):
        try:
            reply = llm(role, system, request)
            problem = check(reply) if check else None
            if problem is None:
                return reply, []
            failure = ValueError(problem)
        except ValueError as error:      # no JSON, not an object, or cut off
            failure = error
        except groq.BadRequestError as error:
            # Recoverable only when the model failed to produce valid JSON. Any other 400 is a bad request
            # (for example a model that rejects reasoning_effort): a setup mistake, so it is raised.
            if "json_validate_failed" not in str(getattr(error, "body", "")):
                raise
            failure = error
        except SETUP_ERRORS:
            raise
        except groq.APIError as error:
            # Rate limit, no connection, server error, request too large. The SDK has already retried the ones
            # worth retrying (see max_retries), so asking again at once would not help.
            return {}, [_failure(error, role, payload)]
        reason = one_line(failure)
        log.warning("answer rejected, task=%s: %s", payload.get("task"), reason)
        request = {**payload, "previous_answer_rejected": reason}
    return {}, [_failure(failure, role, payload)]


def _failure(error: Exception, role: str, payload: dict) -> str:
    """One short line for the trace and stderr; model output and prompts can be long, so it is cut."""
    if "json_validate_failed" in str(getattr(error, "body", "")):
        error = ValueError(f"json_validate_failed: {error}")     # the SDK keeps this code out of the message
    message = f"{role} model, task '{payload.get('task')}': {one_line(error)}"
    print(f"warning: {message}", file=sys.stderr)
    return message
