from types import SimpleNamespace

import groq
import httpx
import pytest

from app.llm import GroqLLM, ask


def bad_request(body):
    response = httpx.Response(400, request=httpx.Request("POST", "https://api.groq.com/x"))
    return groq.BadRequestError("rejected", response=response, body=body)


def failing(error):
    def llm(role, system, payload):
        raise error
    return llm


def client_replying(content, finish_reason="stop"):
    choice = SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish_reason)
    create = lambda **kwargs: SimpleNamespace(choices=[choice])
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def test_a_reply_cut_off_by_the_token_limit_is_reported_as_such():
    llm = GroqLLM(client_replying('{"summary": "half a', finish_reason="length"))
    with pytest.raises(ValueError, match="cut off"):
        llm("specialist", "Reply in JSON.", {"task": "change"})


def test_a_failed_json_generation_is_recovered_from():
    error = bad_request({"error": {"code": "json_validate_failed", "message": "Failed to generate JSON"}})
    reply, errors = ask(failing(error), "specialist", "x", {"task": "change"})
    assert reply == {} and "json_validate_failed" in errors[0]


def test_any_other_bad_request_is_a_setup_error_not_a_silent_fallback():
    error = bad_request({"error": {"code": "invalid_request_error", "message": "unknown parameter reasoning_effort"}})
    with pytest.raises(groq.BadRequestError):
        ask(failing(error), "specialist", "x", {"task": "change"})


def test_recorded_error_text_is_short():
    reply, errors = ask(failing(ValueError("x" * 5000)), "orchestrator", "x", {"task": "route"})
    assert len(errors[0]) < 400


def status_error(kind, status):
    response = httpx.Response(status, request=httpx.Request("POST", "https://api.groq.com/x"))
    return kind("rejected", response=response, body=None)


@pytest.mark.parametrize("status", [409, 413, 498])   # conflict, request too large, Groq over capacity
def test_other_api_failures_fall_back_to_the_policy(status):
    reply, errors = ask(failing(status_error(groq.APIStatusError, status)), "specialist", "x", {"task": "change"})
    assert reply == {} and len(errors) == 1


@pytest.mark.parametrize("kind, status", [(groq.AuthenticationError, 401), (groq.PermissionDeniedError, 403),
                                          (groq.NotFoundError, 404), (groq.UnprocessableEntityError, 422)])
def test_setup_mistakes_still_stop_the_run(kind, status):
    with pytest.raises(kind):
        ask(failing(status_error(kind, status)), "specialist", "x", {"task": "change"})
