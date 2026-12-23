"""Shared MCP framing and schema enforcement. No domain data lives here."""

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
PROTOCOL = "2025-06-18"
VERSION = "0.1.1"
MAX_LINE = 65536
Object = dict[str, Any]


@dataclass(frozen=True)
class Tool:
    function: Callable[..., Object]
    description: str
    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    open_world: bool = False
    idempotent: bool = True

    def describe(self) -> Object:
        properties = {
            key: {"type": "string", "maxLength": 512, "pattern": r"\S"}
            for key in self.required + self.optional
        }
        return {
            "name": self.function.__name__,
            "description": self.description,
            "inputSchema": {
                "type": "object",
                "properties": properties,
                "required": list(self.required),
                "additionalProperties": False,
            },
            "annotations": {
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": self.idempotent,
                "openWorldHint": self.open_world,
            },
        }

    def accepts(self, args: Any) -> bool:
        return (
            isinstance(args, dict)
            and set(self.required) <= args.keys() <= set(self.required + self.optional)
            and all(
                isinstance(v, str) and v.strip() and len(v) <= 512
                for v in args.values()
            )
        )


def error(request_id: Any, code: int, message: str) -> Object:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


class Session:
    def __init__(self, name: str, instructions: str, tools: list[Tool]):
        self.name = name
        self.instructions = instructions
        self.tools = {tool.function.__name__: tool for tool in tools}
        self.phase = "new"

    def dispatch(self, obj: Any) -> Object | None:
        if (
            isinstance(obj, dict)
            and obj.get("jsonrpc") == "2.0"
            and "method" not in obj
            and "id" in obj
            and ("result" in obj or "error" in obj)
        ):
            return None
        valid_id = (
            obj.get("id")
            if isinstance(obj, dict) and type(obj.get("id")) in (int, str)
            else None
        )
        if (
            not isinstance(obj, dict)
            or obj.get("jsonrpc") != "2.0"
            or not isinstance(obj.get("method"), str)
            or "result" in obj
            or "error" in obj
            or ("id" in obj and type(obj["id"]) not in (int, str))
        ):
            return error(valid_id, -32600, "Invalid Request")
        method = obj["method"]
        params = obj.get("params", {})
        if "id" not in obj:
            if (
                method == "notifications/initialized"
                and self.phase == "initializing"
                and (params is None or isinstance(params, dict))
            ):
                self.phase = "ready"
            return None

        rid = obj["id"]
        invalid = error(rid, -32602, "Invalid params")
        if not isinstance(params, dict) or not isinstance(
            params.get("_meta", {}), dict
        ):
            return invalid
        result: Object
        if method == "initialize":
            client = params.get("clientInfo")
            requested = params.get("protocolVersion")
            if (
                self.phase != "new"
                or not isinstance(requested, str)
                or not isinstance(params.get("capabilities"), dict)
                or not isinstance(client, dict)
                or not all(isinstance(client.get(k), str) for k in ("name", "version"))
            ):
                return invalid
            self.phase = "initializing"
            result = {
                "protocolVersion": requested if requested in PROTOCOLS else PROTOCOL,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": self.name, "version": VERSION},
                "instructions": self.instructions,
            }
        elif method == "ping":
            result = {}
        elif method not in ("tools/list", "tools/call"):
            return error(rid, -32601, "Method not found")
        elif self.phase != "ready":
            return error(
                rid,
                -32002,
                "Server not initialized: send notifications/initialized after the initialize response.",
            )
        elif method == "tools/list":
            if params.keys() - {"_meta"}:
                return invalid
            result = {"tools": [t.describe() for t in self.tools.values()]}
        else:
            name = params.get("name")
            args = params.get("arguments", {})
            if not isinstance(name, str) or params.keys() - {
                "name",
                "arguments",
                "_meta",
            }:
                return invalid
            tool = self.tools.get(name)
            if tool is None:
                return error(
                    rid,
                    -32602,
                    "Unknown tool. Available: " + ", ".join(self.tools),
                )
            if not tool.accepts(args):
                req = ", ".join(tool.required) or "none"
                opt = ", ".join(tool.optional) or "none"
                return error(
                    rid,
                    -32602,
                    f"Invalid arguments for {name}. Required: {req}; optional: {opt}; "
                    "each must be a nonblank string of at most 512 characters.",
                )
            try:
                value = {
                    **tool.function(**args),
                    "not_legal_advice": True,
                    "disclaimer": self.instructions,
                }
            except Exception:
                # Do not expose inputs, paths or internal exceptions to a client.
                return error(rid, -32603, "Internal error")
            result = {
                "content": [
                    {"type": "text", "text": json.dumps(value, allow_nan=False)}
                ],
                "structuredContent": value,
                "isError": False,
            }
        return {"jsonrpc": "2.0", "id": rid, "result": result}


def unique_object(pairs: list[tuple[str, Any]]) -> Object:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate key")
    return obj


def reject_constant(token: str) -> None:
    raise ValueError("Non-JSON number")


MAX_JSON_DEPTH = 64


def _check_json_depth(text: str, limit: int = MAX_JSON_DEPTH) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
            if depth > limit:
                raise ValueError("JSON nesting depth exceeded")
        elif ch in "}]":
            depth -= 1


def serve(session: Session) -> None:
    stream = sys.stdin.buffer
    try:
        while line := stream.readline(MAX_LINE + 1):
            reply: Object | None
            if len(line) > MAX_LINE:
                while line and not line.endswith(b"\n"):
                    line = stream.readline(MAX_LINE + 1)
                reply = error(
                    None,
                    -32600,
                    f"Request too large (limit {MAX_LINE} bytes per line).",
                )
            elif not line.strip():
                continue
            else:
                try:
                    text = line.decode("utf-8")
                    _check_json_depth(text)
                    request = json.loads(
                        text,
                        parse_constant=reject_constant,
                        object_pairs_hook=unique_object,
                    )
                    reply = session.dispatch(request)
                except (ValueError, RecursionError):
                    reply = error(None, -32700, "Parse error")
            if reply is not None:
                sys.stdout.buffer.write(
                    json.dumps(reply, allow_nan=False).encode("ascii") + b"\n"
                )
                sys.stdout.buffer.flush()
    except (BrokenPipeError, KeyboardInterrupt):
        return


def run_cli(
    session: Session,
    check_fn: Callable[[], tuple[bool, str]],
    argv: list[str] | None = None,
) -> None:
    args = sys.argv[1:] if argv is None else list(argv)
    if args in (["-h"], ["--help"]):
        print(f"Usage: {session.name} [--check | --version | --help]")
        print("Runs the offline read-only MCP server over stdio when invoked without flags.")
        return
    if args == ["--version"]:
        print(f"{session.name} {VERSION}")
        return
    if args == ["--check"]:
        ok, detail = check_fn()
        tool_names = ", ".join(session.tools)
        print(
            f"{session.name} {VERSION} | tools: {tool_names} | data: {'OK' if ok else 'FAIL'} ({detail})"
        )
        if not ok:
            raise SystemExit(1)
        return
    if args:
        print(f"Usage: {session.name} [--check | --version | --help]", file=sys.stderr)
        raise SystemExit(2)
    if sys.stdin.isatty():
        print(
            "MCP stdio server; waiting for a client. Run with --check to verify the install.",
            file=sys.stderr,
        )
    serve(session)


def main(argv: list[str] | None = None) -> None:
    """Entry point selecting one of the two legal MCP servers."""
    args = sys.argv[1:] if argv is None else list(argv)
    if args in (["-h"], ["--help"]):
        print(
            "Usage: open-legal-mcp {ok_clemency_ora_mcp|citation_check_mcp} "
            "[--check|--version|--help] [server options]"
        )
        return
    if args == ["--version"]:
        print(f"open-legal-mcp {VERSION}")
        return
    if args and args[0] == "ok_clemency_ora_mcp":
        import ok_clemency_ora_mcp

        ok_clemency_ora_mcp.main(args[1:])
    elif args and args[0] == "citation_check_mcp":
        import citation_check_mcp

        citation_check_mcp.main(args[1:])
    else:
        print(
            "Usage: open-legal-mcp {ok_clemency_ora_mcp|citation_check_mcp} "
            "[--check|--version|--help] [server options]",
            file=sys.stderr,
        )
        raise SystemExit(2)
