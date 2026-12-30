"""Local DM shortcuts. Addresses pin a conversation, never a display name."""

from . import handoff, identity, ledger, outbox, paths, resolve, send


def _last(me):
    return paths.path("last-recipient", identity.address(me)[5:] + ".json")


def remember(me, target):
    paths.write_json(_last(me), {"address": identity.address(target)}, mode=0o600)


def select(args):
    if args.get("targets") or not args.get("target"):
        raise ValueError("repo/dir requires one named session")
    found = resolve.local_named(args["target"], repo=args.get("repo"), folder=args.get("dir"))
    if found.ok:
        args["target"] = identity.address(found.record)
    return found


def choices(found):
    from .provenance import display_text
    return {identity.address(r): "%s / %s@%s [%s · %s]" % tuple(
        display_text(r.get(field) or "?") for field in ("cwd", "name", "alias", "runtime", "ref"))
        for r in found.candidates}


def hold(me, args, found):
    options = choices(found)
    if not options or args.get("attachments") or args.get("manifest_id"):
        return send.SendResult("refused", found.reason, candidates=found.candidates)
    spec = "choose:" + ":".join((args.get("priority") or "next", args.get("wake") or "auto",
                                  ",".join(sorted(options))))
    record = outbox.put(me, spec, dict(body=args.get("text"), kind=args.get("kind") or "note",
        priority=args.get("priority", "next"), wake=args.get("wake", "auto"),
        owner=identity.address(me), options=options))
    if not record:
        return send.SendResult("refused", "could not retain message")
    lines = ["%s: %s" % (label, key) for key, label in options.items()]
    return send.SendResult("refused", "choose one with xsm send --retry %s <peer:address>\n%s" %
                           (record["id"], "\n".join(lines)), record["id"])


def prepare(me, args):
    """Modify a private request copy. An existing receipt needs no dispatch."""
    retry = args.get("retry")
    if retry:
        handoff._id(retry)
        if any(args.get(k) for k in ("text", "held", "resend", "request_id", "attachments",
                                    "manifest_id", "reply_to", "last", "dir", "repo", "targets")):
            raise ValueError("retry takes only an ID and optional candidate")
        state = ledger.status(retry)
        pending = outbox.get(retry, me)
        if not state and pending and pending.get("owner") == identity.address(me):
            if args.get("target") not in pending.get("options", {}):
                raise ValueError("select one of the original peer addresses")
            args.update(text=pending["body"], request_id=retry, kind=pending["kind"],
                        wake=pending["wake"], priority=pending["priority"])
            return None
        if state.get("owner") != identity.address(me) or not state.get("recipient"):
            raise ValueError("no local request for this conversation")
        if args.get("target") and args["target"] != state["recipient"]:
            raise ValueError("retry target changed")
        if state.get("status") != "error":
            return send.recorded_result(retry, state)
        target = resolve.resolve(state["recipient"])
        if not target.ok:
            raise ValueError(target.reason)
        msg = handoff.status(target.record, retry).get("message") or {}
        if not msg or msg.get("attachments"):
            raise ValueError("original unavailable or requires explicit manifest resend")
        args.update(target=state["recipient"], text=msg["body"], kind=msg["kind"],
                    priority=msg["priority"], reply_to=msg.get("reply_to"), outcome=msg.get("outcome"),
                    wake="auto" if msg.get("wake", True) else "never", resend=retry)
    elif args.get("last"):
        if any(args.get(k) for k in ("target", "targets", "repo", "dir", "reply_to", "held", "resend")):
            raise ValueError("last replaces target")
        args["target"] = (paths.read_json(_last(me)) or {}).get("address")
        if not args["target"]:
            raise ValueError("no previous local recipient")
    elif args.get("reply_to") and not args.get("target"):
        if args.get("repo") or args.get("dir"):
            raise ValueError("a reply by ID does not take repo or dir")
        original = handoff.status(me, handoff._id(args["reply_to"]))
        msg = original.get("message") or {}
        if not msg or not msg["sender"].get("home"):
            raise ValueError("no local original for this conversation")
        args.update(target=identity.address(msg["sender"]), kind="reply")
    elif args.get("repo") or args.get("dir"):
        found = select(args)
        if not found.ok:
            return hold(me, args, found)
    return None
