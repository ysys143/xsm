"""agy owned worker provider: an ACP frontend binds the session before inference."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from xsm.native_workers import ProviderError
from .worker_cli import LIBRARY, NativeCliError, build_command, parse_result, parse_cancellation

RUNTIME = 'agy'
# The oldest version measured. These CLIs update themselves, so the build is recorded
# as evidence and the contract is the ACP protocol version the frontend negotiates.
MINIMUM = (1, 5, 24)
CONTROL_PROTOCOL = 1
CANCELLATION_PROTOCOL = 1
VARIABLE = 'XSM_AGY'


def default_home(caller):
    return os.path.expanduser('~/.gemini/config')


def _profile(home):
    """An agy profile is `<HOME>/.gemini/config`; HOME is what selects it."""
    folder = os.path.dirname(home)
    if os.path.basename(home) != 'config' or os.path.basename(folder) != '.gemini':
        raise ProviderError('a native agy profile is the folder .gemini/config under its home')
    return {'HOME': os.path.dirname(folder)}


def _version(executable):
    env = {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG', 'TMPDIR') if key in os.environ}
    try:
        result = subprocess.run([executable, '--version'], env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ProviderError('native agy executable could not be verified') from error
    found = re.fullmatch(r'(\d+(?:\.\d+){1,3})', result.stdout.strip())
    if result.returncode or not found:
        raise ProviderError('native agy executable reported no version')
    version = tuple(int(part) for part in found.group(1).split('.'))
    if version < MINIMUM:
        raise ProviderError('native agy %s or newer is required' % '.'.join(map(str, MINIMUM)))
    return found.group(1)


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _installation(home):
    from xsm import host_install
    try:
        installed = host_install.inspect(RUNTIME, home)
        if installed['status'] != 'managed':
            raise ProviderError('install the owned xsm binding in the native agy profile first')
        root = Path(installed['runtime_root'])
        frontend = root / 'integrations/agy/worker_frontend.py'
        library = root / 'clients/python/xsm_acp_worker.py'
        if (frontend.read_bytes() != Path(__file__).with_name('worker_frontend.py').read_bytes()
                or library.read_bytes() != LIBRARY.read_bytes()):
            raise ProviderError('update the native agy binding before creating an owned service')
        return root, frontend, _digest(frontend), _digest(library)
    except (OSError, ValueError, TypeError, KeyError) as error:
        if isinstance(error, ProviderError):
            raise
        if isinstance(error, FileNotFoundError):
            raise ProviderError('update the native agy binding before creating an owned service') from error
        raise ProviderError('native agy xsm installation could not be verified') from error


def prepare(home):
    _profile(home)
    root, frontend, digest, library = _installation(home)
    selected = os.environ.get(VARIABLE) or shutil.which('agy')
    if not selected or not os.path.isabs(selected):
        raise ProviderError('native agy executable requires operator PATH or absolute ' + VARIABLE)
    executable = os.path.realpath(selected)
    version = _version(executable)
    return {'executable': executable, 'version': version, 'python': sys.executable,
            'control_protocol': CONTROL_PROTOCOL, 'cancellation_protocol': CANCELLATION_PROTOCOL,
            'runtime_root': str(root), 'frontend': str(frontend), 'frontend_sha256': digest,
            'library_sha256': library}


def _admitted(worker):
    descriptor = worker.get('native_provider') or {}
    executable, python = descriptor.get('executable'), descriptor.get('python')
    if (descriptor.get('control_protocol') != CONTROL_PROTOCOL or not isinstance(descriptor.get('version'), str)
            or not isinstance(executable, str) or not os.path.isabs(executable)
            or not isinstance(python, str) or not os.path.isabs(python)):
        raise ProviderError('native agy worker lacks admitted executable metadata')
    root, frontend, digest, library = _installation(worker['home'])
    if any(descriptor.get(key) != value for key, value in (
            ('runtime_root', str(root)), ('frontend', str(frontend)), ('frontend_sha256', digest),
            ('library_sha256', library))):
        raise ProviderError('admitted native agy binding changed; create a new owned service')
    return python, str(frontend), executable


def environment(worker, base):
    env = dict(base)
    for key in ('ANTIGRAVITY_CONVERSATION_ID', 'ANTIGRAVITY_LS_ADDRESS', 'XSM_WORKER', 'XSM_OWNED_CONTROL_FD'):
        env.pop(key, None)
    env.update(_profile(worker['home']))
    return env


def argv(worker, context):
    python, frontend, executable = _admitted(worker)
    _version(executable)
    try:
        return build_command(python, frontend, executable, worker, context)
    except NativeCliError as error:
        raise ProviderError(str(error)) from error


def result(worker, context, output):
    _admitted(worker)
    try:
        return parse_result(output, context, worker['cwd'])
    except NativeCliError as error:
        raise ProviderError(str(error)) from error


def cancellation_result(worker, context, output):
    _admitted(worker)
    try:
        return parse_cancellation(output, context, worker['cwd'])
    except NativeCliError as error:
        raise ProviderError(str(error)) from error
