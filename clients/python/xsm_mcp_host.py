"""Experimental MCP bridge for hosts that offer only an MCP stdio server and command hooks.

Such a host has no in-process extension. Its session-lifetime MCP child is the trusted
host extension here: it owns the protocol connection and the claim tokens, and serves the
operations as MCP tools. The host's short-lived hook commands reach it over a private
Unix socket to say which conversation this is and when a natural boundary has come.

Nothing here names a runtime. A binding supplies the runtime slug, the profile, an
evidence check for its own conversation store, and its hook mapping.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import sys
import time

if __package__:
    from .xsm_client import RpcError, TransportError, XsmClient
    from .xsm_host import QUEUED, XsmHost, render_inbox_packet
else:
    from xsm_client import RpcError, TransportError, XsmClient
    from xsm_host import QUEUED, XsmHost, render_inbox_packet

PROTOCOL_VERSION = "2025-03-26"
NOT_CONNECTED = ("xsm is not connected to this conversation yet. It connects when the conversation's "
                 "next prompt begins; call this tool again then.")


def rendezvous_dir():
    """The private folder where bridges leave their sockets and beacons.

    Short on purpose: a Unix socket path is limited to about a hundred bytes, and an
    xsm home can be longer than that. Only this user may enter it."""
    path = os.environ.get("XSM_HOST_RENDEZVOUS") or "/tmp/xsm-%d" % os.getuid()
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise RuntimeError("xsm host rendezvous folder is not private to this user")
    return path


HINT_SECONDS = 3 * 24 * 3600


def hint_path(runtime, profile, keys):
    """The note a hook leaves for this bridge's pairing keys (clients/python/xsm_hook_client.py)."""
    wanted = {name: value for name, value in sorted((keys or {}).items()) if value}
    if not wanted:
        return None
    digest = hashlib.sha256(json.dumps([runtime, profile, wanted]).encode()).hexdigest()[:24]
    return os.path.join(rendezvous_dir(), "h-%s.json" % digest)


def sweep(folder):
    """Remove what bridges that no longer run left in the meeting folder: a host that
    kills its MCP child gives it no chance to clean up. Only this user's own folder, and
    only entries whose process is gone or is another process under the same number."""
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for name in names:
        found = re.fullmatch(r"b-(\d+)\.(?:json|sock)|p-\d+-(\d+)", name)
        if not found:
            continue
        pid = int(found.group(1) or found.group(2))
        if pid == os.getpid():
            continue
        try:
            alive = bool(process_start(pid))
            if alive and name.endswith(".json"):
                with open(os.path.join(folder, name), encoding="utf-8") as stream:
                    alive = process_start(pid) == json.load(stream).get("lstart")
            elif alive:
                alive = os.path.exists(os.path.join(folder, "b-%d.json" % pid))
            if not alive:
                os.unlink(os.path.join(folder, name))
        except (OSError, ValueError, AttributeError):
            continue


def process_start(pid):
    try:
        return subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                              timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def installed_home(root):
    """The xsm home an installed snapshot belongs to (`<home>/runtime/<id>`), or None for
    a checkout. A host profile can run with another HOME; the state it shares with the
    person's other sessions is where this code was installed, not `$HOME/.xsm`."""
    root = os.path.realpath(root)
    parent = os.path.dirname(root)
    if os.path.basename(parent) == "runtime" and re.fullmatch(r"[0-9a-f]{12}", os.path.basename(root)):
        return os.path.dirname(parent)
    return None


def component_lease(root, python, component, env=None):
    """Hold a lease on an installed snapshot while this bridge runs from it.

    Outside an installed snapshot (a checkout, a test) there is nothing to hold."""
    root = os.path.realpath(root)
    parent = os.path.dirname(root)
    if os.path.basename(parent) != "runtime" or not re.fullmatch(r"[0-9a-f]{12}", os.path.basename(root)):
        return lambda: None
    environment = dict(os.environ if env is None else env, XSM_HOME=os.path.dirname(parent))
    code = ("import json,sys;sys.path.insert(0,sys.argv[1]);"
            "from xsm.component_leases import hold,release;"
            "record=json.load(sys.stdin);"
            "print(json.dumps(hold(sys.argv[3],int(sys.argv[2])) if record is None "
            "else release(record,int(sys.argv[2]))))")

    def request(record):
        result = subprocess.run([python, "-B", "-c", code, root, str(os.getpid()), component],
                                input=json.dumps(record), capture_output=True, text=True, env=environment, timeout=10)
        if result.returncode:
            raise RuntimeError("xsm component lease failed: " + result.stderr[-2000:])
        return json.loads(result.stdout)
    record = request(None)
    if record.get("root") != root or record.get("pid") != os.getpid() or record.get("component") != component:
        raise RuntimeError("xsm component lease identity differs")
    return lambda: request(record)


class Bridge:
    """One host conversation at a time, opened and closed by what the host's hooks report."""

    def __init__(self, *, runtime, profile, command, env=None, evidence=None, keys=None, stop_delivers=False,
                 server_name="xsm", version="0", instructions=None, evidence_seconds=10.0, stage_seconds=1.0,
                 inbox_batch_size=16, inbox_max_bytes=32768, on_error=None):
        self.runtime, self.profile, self.command, self.env = runtime, profile, list(command), env
        self.evidence, self.keys, self.stop_delivers = evidence, dict(keys or {}), stop_delivers
        self.server_name, self.version, self.instructions = server_name, version, instructions
        self.evidence_seconds, self.stage_seconds = evidence_seconds, stage_seconds
        self.inbox_batch_size, self.inbox_max_bytes = inbox_batch_size, inbox_max_bytes
        self.on_error = on_error
        self.current = None          # {"sid", "cwd", "host"}: the one open participation
        self.pending = None          # a delivery staged for a hook and waiting for evidence
        self.available = False       # the server said mail that may wake is waiting
        self.queued = set()          # message ids handed over with no evidence to check
        self._lock = None            # made on first use, inside the loop that runs this bridge
        self.operations = None
        self.socket_path = self.beacon_path = self.marker_path = None
        self.server = None
        self.tasks = set()
        self.binding = None          # the newest open in progress
        self.closed = False

    # -- diagnostics ---------------------------------------------------------------
    def error(self, error):
        try:
            if self.on_error:
                self.on_error(error)
            else:
                print("xsm:", str(error), file=sys.stderr)
        except Exception:
            pass

    @property
    def lock(self):
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    def spawn(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)

        def done(finished):
            self.tasks.discard(finished)
            if not finished.cancelled() and finished.exception():
                self.error(finished.exception())
        task.add_done_callback(done)
        return task

    # -- rendezvous ----------------------------------------------------------------
    async def listen(self):
        folder = rendezvous_dir()
        name = "b-%d" % os.getpid()
        self.socket_path = os.path.join(folder, name + ".sock")
        self.beacon_path = os.path.join(folder, name + ".json")
        self.marker_path = os.path.join(folder, "p-%d-%d" % (os.getppid(), os.getpid()))
        for stale in (self.socket_path, self.marker_path):
            try:
                os.unlink(stale)
            except FileNotFoundError:
                pass
        sweep(folder)
        self.server = await asyncio.start_unix_server(self._hook, self.socket_path)
        os.chmod(self.socket_path, 0o600)
        self._beacon()
        # A host that replaced this process in the middle of a conversation has already
        # told the hooks which one it is; no hook may come before the next tool call.
        self.spawn(self.adopt())

    def _hint(self):
        """The conversation the hooks left for these pairing keys, or None."""
        try:
            path = hint_path(self.runtime, self.profile, self.keys)
            if path is None:
                return None
            info = os.lstat(path)
            if info.st_uid != os.getuid() or time.time() - info.st_mtime > HINT_SECONDS:
                return None
            with open(path, encoding="utf-8") as stream:
                value = json.load(stream)
            if (value.get("runtime") != self.runtime or value.get("profile") != self.profile
                    or not isinstance(value.get("session"), str) or not isinstance(value.get("cwd"), str)):
                return None
            return value["session"], value["cwd"]
        except (OSError, ValueError, AttributeError, TypeError):
            return None

    async def adopt(self):
        """Open the conversation a hook already named for this process, if none is open."""
        if self.current is None and not self.closed:
            hint = self._hint()
            if hint is not None:
                await self.bind(*hint)

    def _beacon(self):
        if not self.beacon_path:
            return
        value = {"pid": os.getpid(), "ppid": os.getppid(), "lstart": process_start(os.getpid()),
                 "parent_lstart": process_start(os.getppid()), "runtime": self.runtime, "profile": self.profile,
                 "socket": self.socket_path, "keys": self.keys, "started": time.time(),
                 "session": self.current["sid"] if self.current else None}
        temporary = self.beacon_path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as stream:
            json.dump(value, stream)
        os.replace(temporary, self.beacon_path)

    def _available(self, params):
        self._mark(True)

    def _mark(self, waiting):
        self.available = waiting
        if not self.marker_path:
            return
        try:
            if waiting:
                with open(self.marker_path, "w", encoding="utf-8"):
                    pass
            else:
                os.unlink(self.marker_path)
        except OSError:
            pass

    async def _hook(self, reader, writer):
        reply = {}
        try:
            line = await asyncio.wait_for(reader.readline(), 5)
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError("hook request is not an object")
            reply = await self.hook(request)
        except Exception as error:
            self.error(error)
            reply = {}
        state = reply.pop("_state", None) if isinstance(reply, dict) else None
        owner = state.get("owner", self) if state is not None else self
        delivered = False
        try:
            writer.write((json.dumps(reply) + "\n").encode())
            await writer.drain()
            delivered = True
        except Exception:
            delivered = False
        finally:
            try:
                writer.close()
            except Exception:
                pass
        if state is not None:
            if delivered:
                owner.spawn(owner._watch(state))
            else:
                await owner._drop(state)

    # -- participation -------------------------------------------------------------
    async def bind(self, sid, cwd):
        """Open this conversation, or keep it. Another conversation or folder replaces it."""
        if not isinstance(sid, str) or not sid:
            return None
        async with self.lock:
            current = self.current
            if current is not None:
                host = current["host"]
                alive = not host.closed and host.failure is None
                if current["sid"] == sid and alive and (cwd is None or cwd == current["cwd"]):
                    return current
                await self._close_current()
                if cwd is None and current["sid"] == sid:
                    cwd = current["cwd"]
            if cwd is None or not os.path.isabs(cwd) or not os.path.isdir(cwd):
                return None
            holder = {}

            async def deliver(packet, options):
                return await self._deliver(holder["session"], packet, options)

            def waiting(_params):
                if self.current is holder.get("session"):
                    self._available(_params)
            host = await XsmHost.open(runtime=self.runtime, profile=self.profile, conversation=sid, cwd=cwd,
                                      deliver=deliver, automatic_delivery=False, on_available=waiting,
                                      command=self.command, env=self.env, on_error=self.error,
                                      inbox_batch_size=self.inbox_batch_size, inbox_max_bytes=self.inbox_max_bytes)
            holder["session"] = self.current = {"sid": sid, "cwd": cwd, "host": host, "fresh": True}
            self.queued.clear()
            self._beacon()
            return self.current

    async def _close_current(self):
        current, self.current = self.current, None
        self._mark(False)
        if current is None:
            return
        if self.pending is not None and self.pending["session"] is current:
            await self._drop(self.pending)
        try:
            await current["host"].close()
        except Exception as error:
            self.error(error)

    async def end(self, sid):
        async with self.lock:
            if self.current is not None and self.current["sid"] == sid:
                await self._close_current()
                self._beacon()

    # -- hook requests ---------------------------------------------------------------
    async def hook(self, request):
        """One request from a hook command. The reply says what the hook should print.

        start     the conversation exists: open or rebind
        boundary  a natural boundary: hand over waiting mail (`turn` marks the first of a turn)
        stop      the turn wants to end: say whether to keep going, and with what
        end       the conversation is over
        """
        event, sid = request.get("event"), request.get("session")
        cwd, data = request.get("cwd"), request.get("data") if isinstance(request.get("data"), dict) else {}
        if event == "end":
            await self.end(sid)
            return {}
        # Opening starts a protocol server, which can take longer than a hook may wait.
        # It goes on in the background; a hook that comes before it is done hands nothing
        # over, and the next boundary does.
        self.binding = self.spawn(self.bind(sid, cwd))
        if event == "start":
            return {}
        try:
            session = await asyncio.wait_for(asyncio.shield(self.binding), self.stage_seconds)
        except asyncio.TimeoutError:
            return {}
        if session is None:
            return {}
        host = session["host"]
        if event == "boundary":
            # A conversation just opened reads once whatever the event says; then only a
            # turn's first boundary and announced mail do.
            fresh = session.pop("fresh", False)
            first = bool(request.get("turn")) or fresh
            if first:
                self.spawn(self._state(host, "busy"))
            if not first and not self.available:
                return {}
            state = await self._begin(session, data)
            return {"inject": state["text"], "_state": state} if state else {}
        if event == "stop":
            if not request.get("may_continue"):
                self.spawn(self._state(host, "idle"))
                return {}
            if not self.available:
                await self._before_idle(host)
                if not self.available:
                    return {}
                self.spawn(self._state(host, "busy"))
            if not self.stop_delivers:
                return {"continue": "xsm: a message from another session is waiting; it follows now."}
            state = await self._begin(session, data)
            if not state:
                self.spawn(self._state(host, "idle"))
                return {}
            return {"continue": state["text"], "_state": state}
        return {}

    async def settled(self):
        """Wait for an open that a hook started. For callers that must see its result."""
        if self.binding is not None:
            await asyncio.gather(self.binding, return_exceptions=True)
        return self.current

    async def _before_idle(self, host):
        self.spawn(self._state(host, "idle"))

    async def _state(self, host, value):
        try:
            if not host.closed and host.failure is None:
                await host.update(value)
        except Exception as error:
            self.error(error)

    # -- delivery ------------------------------------------------------------------
    async def _begin(self, session, data):
        """Read the inbox and stage its text for the hook that is waiting. None when there is nothing."""
        if self.pending is not None:
            await self._drop(self.pending)
        loop = asyncio.get_running_loop()
        state = {"session": session, "data": data, "staged": asyncio.Event(), "accepted": loop.create_future(),
                 "nonce": secrets.token_hex(16), "text": None}
        self.pending = state
        self._mark(False)
        state["task"] = asyncio.create_task(session["host"].natural_boundary())
        state["task"].add_done_callback(lambda task: None if task.cancelled() else task.exception())
        staged = asyncio.create_task(state["staged"].wait())
        try:
            done, _ = await asyncio.wait((state["task"], staged), timeout=self.stage_seconds,
                                         return_when=asyncio.FIRST_COMPLETED)
            if state["staged"].is_set():
                return state
            if state["task"] in done and not state["task"].cancelled() and state["task"].exception() is None:
                if self.pending is state:
                    self.pending = None
                return None
            await self._drop(state)
            return None
        finally:
            staged.cancel()
            await asyncio.gather(staged, return_exceptions=True)

    async def _deliver(self, session, packet, options):
        state = self.pending
        if state is None or state["session"] is not session or state["accepted"].done():
            raise RuntimeError("no hook is waiting for this natural boundary")
        if options["wake"]:
            raise RuntimeError("a hook boundary cannot wake a turn")
        claims = [claim["id"] for claim in packet["claims"]]
        if claims and all(ident in self.queued for ident in claims):
            # Already handed over once with nothing to check it against. Do not put the
            # same text into the context again; the model still holds the instruction to ACK.
            return QUEUED
        state["claims"] = claims
        state["text"] = "[XSM peer context %s]\n%s" % (state["nonce"], render_inbox_packet(packet))
        state["staged"].set()
        limit = max(1, min(self.evidence_seconds + 2, options["lease_seconds"] - 1))
        return await asyncio.wait_for(asyncio.shield(state["accepted"]), limit)

    async def _watch(self, state):
        """The hook has the text. Admit it only when the host's own store shows it."""
        try:
            found = None
            if self.evidence is not None:
                found = await asyncio.wait_for(
                    self.evidence(state["session"], state["text"], state["nonce"], state["data"]),
                    self.evidence_seconds)
        except asyncio.TimeoutError:
            found = False
        except Exception as error:
            self.error(error)
            found = None
        if state["accepted"].done():
            return
        if found is None:
            self.queued.update(state.get("claims") or ())
            state["accepted"].set_result(QUEUED)
        else:
            state["accepted"].set_result(bool(found))
        await asyncio.gather(state["task"], return_exceptions=True)
        if self.pending is state:
            self.pending = None

    async def _drop(self, state):
        """The hook never took the text: let the helper release exactly what it claimed."""
        if self.pending is state:
            self.pending = None
        if not state["accepted"].done():
            state["accepted"].cancel()
        try:
            await asyncio.wait_for(asyncio.shield(state["task"]), 10)
        except asyncio.TimeoutError:
            state["task"].cancel()
            await asyncio.gather(state["task"], return_exceptions=True)
        except BaseException:
            pass

    # -- tools ---------------------------------------------------------------------
    async def describe(self):
        if self.operations is None:
            async with await XsmClient.connect(self.command, cwd=os.getcwd(), env=self.env) as client:
                self.operations = (await client.request("operations/list"))["operations"]
        return self.operations

    async def call(self, name, arguments):
        if self.current is None:
            await self.adopt()
        current = self.current
        if current is None:
            raise RuntimeError(NOT_CONNECTED)
        host = current["host"]
        if host.closed or host.failure is not None:
            current = await self.bind(current["sid"], current["cwd"])
            if current is None:
                raise RuntimeError(NOT_CONNECTED)
            host = current["host"]
        return await host.call(name, arguments)

    async def call_tool(self, params):
        """Bindings sharing one MCP connection may route using host-provided metadata."""
        return await self.call(params.get("name"), params.get("arguments") or {})

    # -- MCP stdio -----------------------------------------------------------------
    async def serve(self, reader, write):
        """Run until the host closes stdin. `write` takes one JSON-RPC object."""
        calls = set()

        async def tool(ident, params):
            try:
                result = await self.call_tool(params)
                text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
                write({"jsonrpc": "2.0", "id": ident, "result": {"content": [{"type": "text", "text": text}]}})
            except asyncio.CancelledError:
                raise
            except Exception as error:
                # A tool call always gets an answer: a client left waiting stalls the turn.
                if not isinstance(error, (RpcError, TransportError, RuntimeError, ValueError)):
                    self.error(error)
                write({"jsonrpc": "2.0", "id": ident, "result": {
                    "content": [{"type": "text", "text": "xsm: " + str(error)}], "isError": True}})
        while True:
            line = await reader.readline()
            if not line:
                break
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict) or "method" not in message:
                continue
            ident, method, params = message.get("id"), message["method"], message.get("params") or {}
            if method == "initialize":
                result = {"protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": self.server_name, "version": self.version}}
                if self.instructions:
                    result["instructions"] = self.instructions
                write({"jsonrpc": "2.0", "id": ident, "result": result})
            elif method == "tools/list":
                try:
                    tools = [{"name": item["name"], "description": item["description"],
                              "inputSchema": item["inputSchema"]} for item in await self.describe()]
                    write({"jsonrpc": "2.0", "id": ident, "result": {"tools": tools}})
                except Exception as error:
                    self.error(error)
                    write({"jsonrpc": "2.0", "id": ident, "result": {"tools": []}})
            elif method == "tools/call":
                task = asyncio.create_task(tool(ident, params))
                calls.add(task)
                task.add_done_callback(calls.discard)
            elif method == "ping":
                write({"jsonrpc": "2.0", "id": ident, "result": {}})
            elif ident is not None:
                write({"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "method not found"}})
        for task in list(calls):
            task.cancel()
        await asyncio.gather(*calls, return_exceptions=True)

    async def close(self):
        if self.closed:
            return
        self.closed = True
        if self.server is not None:
            self.server.close()
            try:
                await self.server.wait_closed()
            except Exception:
                pass
        async with self.lock:
            await self._close_current()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for path in (self.socket_path, self.beacon_path, self.marker_path):
            if path:
                try:
                    os.unlink(path)
                except OSError:
                    pass


async def run(bridge, release=None):
    """Serve MCP on this process's stdin and stdout until the host goes away."""
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader(limit=8 * 1024 * 1024)
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    out = sys.stdout

    def write(message):
        out.write(json.dumps(message, ensure_ascii=False) + "\n")
        out.flush()
    try:
        try:
            await bridge.listen()
        except Exception as error:
            # Without the socket no hook can reach this bridge; the tools still answer.
            bridge.error(error)
        await bridge.serve(reader, write)
    finally:
        await bridge.close()
        if release is not None:
            try:
                release()
            except Exception as error:
                bridge.error(error)
