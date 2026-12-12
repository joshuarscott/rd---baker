"""Bound local model I/O so an unavailable service cannot hold an action forever."""

from contextlib import contextmanager
from contextvars import ContextVar
import time

import httpx
import ollama

_deadline = ContextVar("reliefdesk_model_deadline", default=None)
CALL_TIMEOUT_SECONDS = 30


@contextmanager
def action_deadline(seconds=90):
    token = _deadline.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _deadline.reset(token)


def _call(method, **kwargs):
    deadline = _deadline.get()
    remaining = deadline - time.monotonic() if deadline else CALL_TIMEOUT_SECONDS
    if remaining <= 0:
        raise ValueError("Local model action timed out. Review saved state before retrying.")
    client = ollama.Client(timeout=httpx.Timeout(min(CALL_TIMEOUT_SECONDS, remaining), connect=min(3, remaining)))
    try:
        return getattr(client, method)(**kwargs)
    finally:
        client._client.close()



def generate(**kwargs):
    return _call("generate", **kwargs)


def chat(**kwargs):
    return _call("chat", **kwargs)
