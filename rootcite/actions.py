"""Human-approved changes. Nothing here runs unless the engineer clicks Approve.

Only a small allow-list of kubectl commands is accepted. Everything else is blocked.
"""
import shlex

from .kube import KubeError, kubectl

ALLOWED = {
    ("rollout", "undo"),
    ("rollout", "restart"),
    ("scale",),
    ("set", "resources"),
    ("set", "env"),
}
FORBIDDEN_WORDS = {"delete", "drain", "cordon", "exec", "cp", "replace", "patch", "--force", "--all"}


def parse(command: str) -> list[str]:
    parts = shlex.split(command.strip())
    if parts and parts[0] == "kubectl":
        parts = parts[1:]
    # drop any namespace flag; we always use the configured namespace
    clean, skip = [], False
    for p in parts:
        if skip:
            skip = False
            continue
        if p in ("-n", "--namespace"):
            skip = True
            continue
        if p.startswith("--namespace="):
            continue
        clean.append(p)
    return clean


def check(command: str) -> tuple[bool, str, list[str]]:
    """Return (allowed, reason, args)."""
    try:
        args = parse(command)
    except ValueError as e:
        return False, f"Could not parse command: {e}", []
    if not args:
        return False, "Empty command", []
    if any(a in FORBIDDEN_WORDS for a in args):
        return False, "Blocked: destructive or unsafe kubectl verb/flag", args
    if not any(tuple(args[:len(p)]) == p for p in ALLOWED):
        return False, "Blocked: only rollout undo/restart, scale, set resources and set env are allowed", args
    return True, "Allowed", args


def dry_run(command: str) -> str:
    ok, reason, args = check(command)
    if not ok:
        raise KubeError(reason)
    if args[0] == "rollout":
        # rollout has no server dry-run; show what would be rolled back instead
        return kubectl("rollout", "history", *args[2:])
    return kubectl(*args, "--dry-run=server")


def execute(command: str) -> str:
    ok, reason, args = check(command)
    if not ok:
        raise KubeError(reason)
    return kubectl(*args)
