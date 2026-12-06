"""Start/end events for every GPU run, written to one modal.Dict. Seed of the project timeline."""

import contextlib
import os
import time

import modal

from config import APP_NAME, EVENTS_DICT_NAME

events = modal.Dict.from_name(EVENTS_DICT_NAME, create_if_missing=True)


def log_event(phase: str, function_name: str, gpu: str, **extra) -> None:
    timestamp = time.time()
    container_id = os.environ.get("MODAL_TASK_ID", "local")
    call_id = modal.current_function_call_id()
    events[f"{timestamp:.6f}/{container_id}/{phase}"] = {
        "phase": phase,
        "timestamp": timestamp,
        "app": APP_NAME,
        "function": function_name,
        "gpu": gpu,
        "container_id": container_id,
        "function_call_id": call_id,
        "input_id": modal.current_input_id(),
        "region": os.environ.get("MODAL_REGION"),
        "cloud": os.environ.get("MODAL_CLOUD_PROVIDER"),
        **extra,
    }


@contextlib.contextmanager
def timeline(function_name: str, gpu: str):
    """A "start" without a matching "end" means the container was killed or preempted."""
    started = time.time()
    outcome = {"ok": False}
    log_event("start", function_name, gpu)
    try:
        yield outcome
    finally:
        log_event("end", function_name, gpu, seconds=round(time.time() - started, 3), ok=outcome["ok"])
