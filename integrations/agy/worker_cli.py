"""agy owned worker command and result framing; ownership and policy stay in xsm."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import re
import uuid

SOURCE = "agy-acp"
LIBRARY = Path(__file__).resolve().parents[2] / "clients/python/xsm_acp_worker.py"


class NativeCliError(ValueError):
    pass


def _library():
    spec = importlib.util.spec_from_file_location("_xsm_acp_worker_agy", LIBRARY)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def native_id(value):
    try:
        if not isinstance(value, str) or str(uuid.UUID(value)) != value:
            raise ValueError()
    except (ValueError, AttributeError) as error:
        raise NativeCliError("agy requires an exact native conversation UUID") from error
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
    native = []
    for field in ("model", "effort"):
        if worker.get(field) is not None:
            raise NativeCliError("agy's ACP mode takes no %s option; leave it to the profile" % field)
    return command + ["--", executable, "acp"] + native


def _parsed(name, output, context, cwd):
    library = _library()
    try:
        result = getattr(library, name)(output, SOURCE, context, cwd)
        native_id(result["native_session_id"])
        return result
    except library.OutputError as error:
        raise NativeCliError("agy: " + str(error)) from error


def parse_result(output, context, cwd=None):
    return _parsed("parse_result", output, context, cwd)


def parse_cancellation(output, context, cwd=None):
    return _parsed("parse_cancellation", output, context, cwd)
