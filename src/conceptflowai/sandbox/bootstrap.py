"""Fixed container entrypoint; generated source executes only after confinement checks."""

import ast
import json
import math
import os
import socket
import struct
import sys
from typing import Any

MAX_REQUEST = 1_048_576
MAX_RESULT = 262_144


def _bounded(value: Any, depth: int = 0, budget: list[int] | None = None) -> None:
    remaining = budget if budget is not None else [10_000]
    remaining[0] -= 1
    if depth > 32 or remaining[0] < 0:
        raise ValueError
    if value is None or type(value) is bool:
        return
    if type(value) is int and abs(value) <= 9_007_199_254_740_991:
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is str:
        value.encode("utf-8")
        return
    if type(value) is list:
        for item in value:
            _bounded(item, depth + 1, remaining)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for key, item in value.items():
            key.encode("utf-8")
            _bounded(item, depth + 1, remaining)
        return
    raise ValueError


def network_is_isolated(probe: dict[str, Any]) -> bool:
    names = probe.get("interfaces")
    flags = probe.get("interface_flags", {})
    states = probe.get("interface_states", {})
    if (
        not isinstance(names, list)
        or len(names) != len(set(names))
        or "lo" not in names
        or not set(names).issubset({"lo", "tunl0", "ip6tnl0"})
        or not isinstance(flags, dict)
        or not isinstance(states, dict)
        or set(flags) != set(names)
        or set(states) != set(names)
        or any(type(flags[name]) is not int for name in names)
        or not flags["lo"] & 1
        or any(flags[name] & 1 or states[name] != "down" for name in names if name != "lo")
    ):
        return False
    for key in ("ipv4_address_interfaces", "ipv6_address_interfaces", "route_interfaces"):
        values = probe.get(key)
        if not isinstance(values, list) or any(value != "lo" for value in values):
            return False
    return True


def _probe() -> dict[str, Any]:
    import fcntl

    with open("/proc/self/status", encoding="ascii") as stream:
        status = dict(line.rstrip().split(":", 1) for line in stream if ":" in line)
    values = {}
    for name in ("memory.max", "pids.max", "cpu.max"):
        with open("/sys/fs/cgroup/" + name, encoding="ascii") as stream:
            values[name] = stream.read(100).strip()
    names = sorted(os.listdir("/sys/class/net"))
    flags, states = {}, {}
    ipv4 = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
        for name in names:
            with open("/sys/class/net/" + name + "/flags", encoding="ascii") as stream:
                flags[name] = int(stream.read(20).strip(), 16)
            with open("/sys/class/net/" + name + "/operstate", encoding="ascii") as stream:
                states[name] = stream.read(20).strip()
            try:
                fcntl.ioctl(connection.fileno(), 0x8915, struct.pack("256s", name.encode()))
            except OSError as error:
                if error.errno != 99:  # Linux EADDRNOTAVAIL: no IPv4 address assigned.
                    raise
            else:
                ipv4.append(name)
    with open("/proc/net/if_inet6", encoding="ascii") as stream:
        ipv6 = [line.split()[-1] for line in stream if line.strip()]
    with open("/proc/net/route", encoding="ascii") as stream:
        routes = [line.split()[0] for line in list(stream)[1:] if line.strip()]
    with open("/proc/net/ipv6_route", encoding="ascii") as stream:
        routes.extend(line.split()[-1] for line in stream if line.strip())
    return {
        "uid": os.getuid(),
        "nnp": status.get("NoNewPrivs", "").strip(),
        "seccomp": status.get("Seccomp", "").strip(),
        "caps": status.get("CapEff", "").strip(),
        "interfaces": names,
        "interface_flags": flags,
        "interface_states": states,
        "ipv4_address_interfaces": ipv4,
        "ipv6_address_interfaces": ipv6,
        "route_interfaces": sorted(set(routes)),
        "cgroups": values,
        "root_read_only": bool(os.statvfs("/").f_flag & os.ST_RDONLY),
    }


def main() -> None:
    # OS isolation is supplied and checked by the broker. Python import/AST
    # restrictions are deliberately not presented as a security boundary.
    original = os.dup(1)
    reply = {"ok": False, "code": "SANDBOX_EXECUTION_FAILED"}
    try:
        confinement = _probe()
        if (
            confinement["uid"] != 10001
            or confinement["nnp"] != "1"
            or confinement["seccomp"] != "2"
            or confinement["caps"] != "0000000000000000"
            or not network_is_isolated(confinement)
            or confinement["root_read_only"] is not True
            or confinement["cgroups"]
            != {"memory.max": "268435456", "pids.max": "16", "cpu.max": "100000 100000"}
        ):
            raise ValueError
        request = json.loads(sys.stdin.buffer.read(MAX_REQUEST + 1))
        if request == {"operation": "probe"}:
            reply = {"ok": True, "result": _probe()}
        elif (
            isinstance(request, dict)
            and set(request) == {"operation", "source", "inputs"}
            and request["operation"] == "execute"
        ):
            with open(os.devnull, "w") as sink:
                os.dup2(sink.fileno(), 1)
                os.dup2(sink.fileno(), 2)
            scope: dict[str, Any] = {"__name__": "__python_function__"}
            tree = ast.parse(request["source"], "<python-function>")
            entry = next(
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef) and node.name == "main"
            )
            args = entry.args
            keyword_inputs = not (
                [arg.arg for arg in args.posonlyargs + args.args] == ["inputs"]
                and not (args.kwarg or args.kwonlyargs or args.defaults)
            )
            exec(compile(tree, "<python-function>", "exec"), scope)
            result = (
                scope["main"](**request["inputs"])
                if keyword_inputs
                else scope["main"](request["inputs"])
            )
            _bounded(result)
            encoded = json.dumps(
                result, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode()
            if len(encoded) > MAX_RESULT:
                reply = {"ok": False, "code": "SANDBOX_OUTPUT_LIMIT"}
            else:
                reply = {"ok": True, "result": result}
    except BaseException:
        pass
    try:
        encoded = json.dumps(
            reply, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode()
        with os.fdopen(original, "wb", closefd=True) as output:
            output.write(encoded)
    except BaseException:
        pass


if __name__ == "__main__":
    main()
