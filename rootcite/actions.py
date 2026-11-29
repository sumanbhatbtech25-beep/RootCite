"""Human-approved changes. Nothing here runs unless the engineer clicks Approve.

Only a small allow-list of kubectl commands is accepted. Everything else is blocked.
"""
import re
import shlex

from .kube import KubeError, kubectl

ALLOWED = {
    ("rollout", "undo"),
    ("rollout", "restart"),
    ("scale",),
    ("set", "resources"),
    ("set", "env"),
}
# Allow-list, not block-list: any other flag (--all=true, --context, -l, --from, ...) is refused.
ALLOWED_FLAGS = {"--replicas", "--limits", "--requests", "--to-revision"}
TARGET = re.compile(r"^(deploy|deployments?)/[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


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
    verb = next((p for p in ALLOWED if tuple(args[:len(p)]) == p), None)
    if not verb:
        return False, "Blocked: only rollout undo/restart, scale, set resources and set env are allowed", args
    rest = args[len(verb):]
    if len(rest) > 1 and rest[0] in ("deploy", "deployment", "deployments"):
        rest = [f"deployment/{rest[1]}", *rest[2:]]   # "deployment x" -> "deployment/x"
    bad = [a for a in rest if a.startswith("-") and ("=" not in a or a.split("=")[0] not in ALLOWED_FLAGS)]
    if bad:
        return False, f"Blocked: flag not allowed: {bad[0]} (use --replicas=, --limits=, --requests=)", args
    pos = [a for a in rest if not a.startswith("-")]
    extra_ok = all(verb == ("set", "env") and ENV_ASSIGN.match(a) for a in pos[1:])
    if not pos or not TARGET.match(pos[0]) or not extra_ok:
        return False, "Blocked: the command must name exactly one deployment, as deployment/<name>", args
    return True, "Allowed", [*verb, *rest]


def dry_run(command: str) -> str:
    ok, reason, args = check(command)
    if not ok:
        raise KubeError(reason)
    if args[0] == "rollout":
        # rollout has no server dry-run; show what would be rolled back instead
        # `rollout history` knows --revision, not --to-revision; it then shows the target revision
        return kubectl("rollout", "history", *(a.replace("--to-revision=", "--revision=") for a in args[2:]))
    return kubectl(*args, "--dry-run=server")


def execute(command: str) -> str:
    ok, reason, args = check(command)
    if not ok:
        raise KubeError(reason)
    return kubectl(*args)
