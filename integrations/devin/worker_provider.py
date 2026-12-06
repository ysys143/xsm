"""Devin owned worker provider: an ACP frontend binds the session before inference."""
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

RUNTIME = 'devin'
# The oldest version measured. These CLIs update themselves, so the build is recorded
# as evidence and the contract is the ACP protocol version the frontend negotiates.
MINIMUM = (3000, 15, 14)
CONTROL_PROTOCOL = 1
CANCELLATION_PROTOCOL = 1
VARIABLE = 'XSM_DEVIN'


def default_home(caller):
    return os.path.join(os.environ.get('XDG_CONFIG_HOME') or os.path.expanduser('~/.config'), 'devin')


XDG = ('XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_CACHE_HOME')


def _profile(home, base=None):
    """What selects this Devin profile: its config root and the data root beside it.

    Devin keeps its sign-in and sessions under the data root, which `--home` (the config
    folder) does not name. Three layouts are told apart without guessing: the profile
    the environment already selects, the built-in default, and `<profile>/config/devin`
    beside `<profile>/data`. Any other is refused: a worker run with one profile's
    config and another's sign-in is not that profile.
    """
    base = os.environ if base is None else base
    root = os.path.dirname(home)
    if os.path.basename(home) != 'devin':
        raise ProviderError('a native Devin profile is a folder named devin under its config root')
    current = base.get('XDG_CONFIG_HOME')
    if current and os.path.realpath(current) == root:
        return {name: base[name] for name in XDG if base.get(name)}
    if root == os.path.realpath(os.path.expanduser('~/.config')):
        return {}
    profile = os.path.dirname(root)
    if os.path.basename(root) == 'config' and os.path.isdir(os.path.join(profile, 'data')):
        return {'XDG_CONFIG_HOME': root, 'XDG_DATA_HOME': os.path.join(profile, 'data'),
                'XDG_CACHE_HOME': os.path.join(profile, 'cache')}
    raise ProviderError('this Devin profile does not show where its data folder is; use the default profile '
                        'or one laid out as <profile>/config/devin beside <profile>/data')


def _version(executable):
    env = {key: os.environ[key] for key in ('PATH', 'HOME', 'LANG', 'TMPDIR') if key in os.environ}
    try:
        result = subprocess.run([executable, '--version'], env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ProviderError('native Devin executable could not be verified') from error
    found = re.fullmatch(r'devin (\d+(?:\.\d+){1,3})(?: \(.*\))?', result.stdout.strip())
    if result.returncode or not found:
        raise ProviderError('native Devin executable reported no version')
    version = tuple(int(part) for part in found.group(1).split('.'))
    if version < MINIMUM:
        raise ProviderError('native Devin %s or newer is required' % '.'.join(map(str, MINIMUM)))
    return found.group(1)


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _installation(home):
    from xsm import host_install
    try:
        installed = host_install.inspect(RUNTIME, home)
        if installed['status'] != 'managed':
            raise ProviderError('install the owned xsm binding in the native Devin profile first')
        root = Path(installed['runtime_root'])
        frontend = root / 'integrations/devin/worker_frontend.py'
        library = root / 'clients/python/xsm_acp_worker.py'
        if (frontend.read_bytes() != Path(__file__).with_name('worker_frontend.py').read_bytes()
                or library.read_bytes() != LIBRARY.read_bytes()):
            raise ProviderError('update the native Devin binding before creating an owned service')
        return root, frontend, _digest(frontend), _digest(library)
    except (OSError, ValueError, TypeError, KeyError) as error:
        if isinstance(error, ProviderError):
            raise
        if isinstance(error, FileNotFoundError):
            raise ProviderError('update the native Devin binding before creating an owned service') from error
        raise ProviderError('native Devin xsm installation could not be verified') from error


def prepare(home):
    _profile(home)
    root, frontend, digest, library = _installation(home)
    selected = os.environ.get(VARIABLE) or shutil.which('devin')
    if not selected or not os.path.isabs(selected):
        raise ProviderError('native Devin executable requires operator PATH or absolute ' + VARIABLE)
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
        raise ProviderError('native Devin worker lacks admitted executable metadata')
    root, frontend, digest, library = _installation(worker['home'])
    if any(descriptor.get(key) != value for key, value in (
            ('runtime_root', str(root)), ('frontend', str(frontend)), ('frontend_sha256', digest),
            ('library_sha256', library))):
        raise ProviderError('admitted native Devin binding changed; create a new owned service')
    return python, str(frontend), executable


def environment(worker, base):
    env = dict(base)
    for key in ('DEVIN_TRACEPARENT', 'DEVIN_PROJECT_DIR', 'DEVIN_MODEL', 'DEVIN_SESSIONS_DIR', 'DEVIN_SESSION_STORE', 'CLAUDE_PROJECT_DIR', 'XSM_WORKER', 'XSM_OWNED_CONTROL_FD'):
        env.pop(key, None)
    selected = _profile(worker['home'], base)
    for key in XDG:
        env.pop(key, None)
    env.update(selected)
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
