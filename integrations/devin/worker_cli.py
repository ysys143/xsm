"""Devin owned worker command and result framing; ownership and policy stay in xsm."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import re

SOURCE = "devin-acp"
LIBRARY = Path(__file__).resolve().parents[2] / "clients/python/xsm_acp_worker.py"


class NativeCliError(ValueError):
    pass


def _library():
    spec = importlib.util.spec_from_file_location("_xsm_acp_worker_devin", LIBRARY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def native_id(value):
    """Devin names a session with a short slug of its own choosing."""
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,127}", value):
        raise NativeCliError("Devin requires its own native session name")
    return value


def build_command(python, frontend, executable, worker, context):
    for name, value in (("interpreter", python), ("frontend", frontend), ("executable", executable)):
        if not isinstance(value, str) or not os.path.isabs(value) or "\0" in value:
            raise NativeCliError("an admitted absolute native %s is required" % name)
    if not re.fullmatch(r"[0-9a-f]{32}", worker.get("id", "")) or not os.path.isabs(worker.get("cwd", "")):
        raise NativeCliError("an admitted worker and workspace are required")
    command = [python, "-B", frontend, "--source", SOURCE, "--cwd", worker["cwd"]]
    if context.get("native_session_id") is not None:
        command += ["--resume", native_id(context["native_session_id"])]
    # In this process: the background daemon outlives the turn and is shared with the
    # person's own Devin sessions.
    native = ["--process-model=in-process"]
    model = worker.get("model")
    if model is not None:
        if (not isinstance(model, str) or not model.strip() or model.startswith("-")
                or any(ord(c) < 32 for c in model)):
            raise NativeCliError("invalid native model")
        native += ["--model", model]
    if worker.get("effort") is not None:
        raise NativeCliError("Devin's ACP mode takes no reasoning effort; leave it to the profile")
    return command + ["--", executable, "acp"] + native


def _parsed(name, output, context, cwd):
    library = _library()
    try:
        result = getattr(library, name)(output, SOURCE, context, cwd)
        native_id(result["native_session_id"])
        return result
    except library.OutputError as error:
        raise NativeCliError("Devin: " + str(error)) from error


def parse_result(output, context, cwd=None):
    return _parsed("parse_result", output, context, cwd)


def parse_cancellation(output, context, cwd=None):
    return _parsed("parse_cancellation", output, context, cwd)
