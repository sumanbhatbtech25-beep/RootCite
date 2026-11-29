"""Thin wrapper around kubectl so every other module calls the cluster the same way."""
import json
import subprocess

from . import config


class KubeError(RuntimeError):
    pass


def kubectl(*args: str, timeout: int = 60, check: bool = True) -> str:
    """Run `kubectl <args> -n <namespace>` and return stdout as text."""
    cmd = [config.KUBECTL, *args, "-n", config.NAMESPACE]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                             encoding="utf-8", errors="replace")
    except FileNotFoundError as e:
        raise KubeError("kubectl not found. Install it and make sure it is on PATH.") from e
    except subprocess.TimeoutExpired as e:
        raise KubeError(f"kubectl timed out: {' '.join(cmd)}") from e
    if check and out.returncode != 0:
        raise KubeError(f"{' '.join(cmd)} failed: {out.stderr.strip()}")
    return out.stdout


def kubectl_json(*args: str) -> dict:
    return json.loads(kubectl(*args, "-o", "json"))


def kubectl_apply_file(path: str) -> str:
    return kubectl("apply", "-f", str(path))


def kubectl_delete_file(path: str) -> str:
    return kubectl("delete", "-f", str(path), "--ignore-not-found=true")
