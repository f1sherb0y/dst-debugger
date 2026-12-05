"""Python client for the dst-debugger daemon. Used by the CLI and by scenarios."""
from __future__ import annotations

import http.client
import json
import time
from urllib.parse import urlencode

from . import config


class DebuggerError(Exception):
    """An eval failed (Lua error, timeout, or the instance is not connected)."""

    def __init__(self, message: str, result: dict | None = None) -> None:
        super().__init__(message)
        self.result = result or {}


class DaemonDown(DebuggerError):
    pass


class Debugger:
    def __init__(self, port: int | None = None) -> None:
        self.port = port or config.CFG["daemon_port"]

    # ---- transport ------------------------------------------------------
    def request(self, method: str, path: str, body: str | bytes | None = None,
                timeout: float = 30.0, query: dict | None = None):
        if query:
            path += "?" + urlencode({k: v for k, v in query.items() if v is not None})
        if isinstance(body, str):
            body = body.encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(method, path, body=body)
            response = conn.getresponse()
            data = response.read()
        except TimeoutError as exc:
            raise DebuggerError(f"dst-debugger daemon request timed out ({method} {path}): {exc}") from exc
        except http.client.HTTPException as exc:
            raise DebuggerError(f"dst-debugger daemon protocol error ({method} {path}): {exc}") from exc
        except (ConnectionError, OSError) as exc:
            raise DaemonDown(f"dst-debugger daemon is not reachable on port {self.port} ({exc}); run `dst-debugger up`") from exc
        finally:
            conn.close()
        is_json = response.getheader("Content-Type", "").startswith("application/json")
        if is_json and data:
            try:
                parsed = json.loads(data.decode("utf-8"))
            except ValueError as exc:
                raise DebuggerError(f"dst-debugger daemon returned invalid JSON ({method} {path}): {exc}") from exc
        else:
            parsed = data.decode("utf-8", errors="replace")
        if response.status >= 400:
            if isinstance(parsed, dict) and parsed.get("error"):
                raise DebuggerError(f"daemon HTTP {response.status}: {parsed['error']}", parsed)
            text = parsed.strip() if isinstance(parsed, str) else str(parsed)
            raise DebuggerError(f"daemon HTTP {response.status} ({method} {path}): {text}")
        return parsed

    def alive(self) -> bool:
        try:
            return self.request("GET", "/health", timeout=1.0).strip() == "ok"
        except DebuggerError:
            return False

    # ---- eval -----------------------------------------------------------
    def eval(self, role: str, code: str, timeout: float = 10.0, connect: float = 0.0) -> dict:
        """Run Lua in an instance; returns the raw result dict (never raises on Lua errors)."""
        return self.request("POST", "/eval", code, timeout=timeout + connect + 5.0,
                            query={"role": role, "timeout": timeout, "connect": connect})

    def call(self, role: str, code: str, timeout: float = 10.0, connect: float = 0.0) -> list:
        """Run Lua and return its list of return values; raises DebuggerError on failure."""
        result = self.eval(role, code, timeout, connect)
        if not result.get("ok"):
            raise DebuggerError(f"{role}: {result.get('error')}", result)
        return result.get("values", [])

    def client(self, code: str, **kwargs):
        values = self.call("client", code, **kwargs)
        return values[0] if values else None

    def server(self, code: str, **kwargs):
        values = self.call("server", code, **kwargs)
        return values[0] if values else None

    def wait(self, role: str, expr: str, timeout: float = 10.0) -> tuple[bool, float, object]:
        """Block until the Lua expression is truthy, checked every tick inside the game."""
        code = f"return dbg.wait_until(function() return {expr} end, {timeout:g})"
        values = self.call(role, code, timeout=timeout + 5.0)
        met = bool(values[0]) if values else False
        elapsed = float(values[1]) if len(values) > 1 else 0.0
        # what the expression cost the game per frame: {ms, worst_ms, evals}
        self.last_wait_cost = values[3] if len(values) > 3 and isinstance(values[3], dict) else None
        return met, elapsed, values[2] if len(values) > 2 else None

    # ---- daemon state ---------------------------------------------------
    def status(self) -> dict:
        return self.request("GET", "/status", timeout=3.0)

    def session(self, role: str) -> dict | None:
        return self.status()["sessions"].get(role)

    def phase(self, role: str) -> str | None:
        session = self.session(role)
        if not session or not session["alive"]:
            return None
        return session["state"].get("phase")

    def wait_phase(self, role: str, phase: str, timeout: float = 120.0, progress=None) -> bool:
        deadline = time.time() + timeout
        last = object()
        while time.time() < deadline:
            session = self.session(role)
            current = session["state"].get("phase") if session and session["alive"] else None
            if current == phase and session["ready"]:
                return True
            if progress and current != last:
                progress(current)
                last = current
            time.sleep(0.25)
        return False

    def want(self, **values) -> dict:
        return self.request("POST", "/want", json.dumps(values))

    def mark(self, name: str) -> int:
        return self.request("POST", "/mark", name, query={"name": name})["seq"]

    def note(self, text: str) -> None:
        self.request("POST", "/note", text)

    def logs(self, since: int = 0, mark: str | None = None, grep: str | None = None,
             role: str | None = None, tail: int | None = None, exclude: str | None = None,
             settled: bool = False) -> dict:
        return self.request("GET", "/logs", query={
            "since": since, "mark": mark, "grep": grep, "role": role, "tail": tail, "exclude": exclude,
            "settled": "1" if settled else None})

    def forget(self, role: str) -> None:
        """Tell the daemon an instance was stopped, so its last state is not trusted."""
        try:
            self.request("POST", "/forget", "", query={"role": role})
        except DebuggerError:
            pass

    def push_preludes(self) -> None:
        self.request("POST", "/prelude", "")
