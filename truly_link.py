"""
truly_link — lets an app plug into Truly, Ian's offline assistant (connection contract truly_connection = 1, v1.1).

Shared, word for word, by Storm (MR-DIGG/Storm-Desktop) and the Storm Toolkit (Dusk, Mono, Ward).
Standard library only. Nothing here runs on import.

What it does for an app:
  * finds Truly's folder (a sibling "Truly" folder next to the app's own folder, unless told otherwise);
  * writes <Truly>/connections/<id>/truly-connection.toml with the app's command list and a random secret made
    on first run (kept in that file; never shared between installs). The file is only rewritten when its
    content would actually change, because Truly switches a connection off whenever its file changes;
  * runs a tiny web server on 127.0.0.1 that answers Truly's requests:
        GET  /truly/v1/health            -> {"ok": true}
        POST /truly/v1/actions/<name>    -> {"ok": true, "summary", "output"}  or  {"ok": false, "error"}
        POST /truly/v1/quit              -> {"ok": true}, then the app closes (or says why it stays)
    Every request must carry the right X-Truly-Secret header (403 otherwise). Requests from web pages
    (an Origin header) and requests for another host name are refused too.
  * runs each command on the app's main (UI) thread: the app calls `link.pump()` from its own loop every
    few tens of milliseconds, and the web server waits for the result.
"""
from __future__ import annotations

import hmac
import json
import os
import queue
import secrets
import string
import sys
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

BACKGROUND_FLAG = "--truly-background"
FILE_NAME = "truly-connection.toml"
EFFECTS = ("look", "make", "change", "remove")
ARG_TYPES = ("text", "number", "yes_no")
MAX_TIMEOUT_S = 30
MAX_OUTPUT = 20_000


def background_mode(argv: list[str] | None = None) -> bool:
    """True when Truly started the app: no window, just do the work and listen."""
    return BACKGROUND_FLAG in (sys.argv if argv is None else argv)


class Failed(Exception):
    """Raise from a command with a message written for Ian: Truly passes it on."""


@dataclass
class Arg:
    type: str = "text"
    required: bool = False
    help: str = ""
    default: object = None


@dataclass
class Action:
    name: str
    description: str
    effect: str                                  # look | make | change | remove
    handler: Callable[[dict], object]            # args -> "text" or ("summary", "output"); raise Failed on error
    args: dict[str, Arg] = field(default_factory=dict)
    timeout_s: int = 10


# ───────────────────────────── finding Truly ─────────────────────────────

def find_truly_folder(app_dir: Path, override: str = "") -> Path | None:
    """Truly's app folder: `override` if given, else a "Truly" folder beside the app's folder
    (Projects\\Storm Desktop -> Projects\\Truly). It must hold Truly.exe or a connections folder."""
    cands = []
    if override:
        p = Path(os.path.expandvars(os.path.expanduser(override)))
        cands.append(p.parent if p.suffix.lower() == ".exe" else p)
    if os.environ.get("TRULY_HOME"):
        cands.append(Path(os.environ["TRULY_HOME"]))
    cands += [app_dir.parent / "Truly", app_dir.parent.parent / "Truly"]
    for c in cands:
        try:
            if (c / "Truly.exe").is_file() or (c / "connections").is_dir():
                return c
        except OSError:
            continue
    return None


# ───────────────────────────── the connection file ─────────────────────────────

def _q(s: str) -> str:
    """A TOML basic string (JSON's escapes are a subset TOML accepts)."""
    return json.dumps(str(s), ensure_ascii=False)


def _num(v) -> str:
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def new_secret(n: int = 40) -> str:
    abc = string.ascii_letters + string.digits
    return "".join(secrets.choice(abc) for _ in range(n))


def read_secret(path: Path) -> str | None:
    try:
        import tomllib
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    s = data.get("secret")
    return s if isinstance(s, str) and len(s) >= 24 else None


def manifest_text(*, app_id: str, name: str, description: str, maker: str, secret: str, uses_internet: bool,
                  port: int, actions: list[Action], start: str | None, start_wait_s: int,
                  close_after_idle_s: int, notices: list[tuple[str, str]] = ()) -> str:
    out = [
        "truly_connection = 1",
        f"# Written by {name} itself. It rewrites this file only if its commands or location change;",
        "# the secret below was made at random on this PC the first time it ran.",
        "",
        f"id = {_q(app_id)}",
        f"name = {_q(name)}",
        f"description = {_q(description)}",
        f"maker = {_q(maker)}",
        f"secret = {_q(secret)}",
        f"uses_internet = {'true' if uses_internet else 'false'}",
        "",
        "[reach]",
        'kind = "http"',
        f'url = "http://127.0.0.1:{int(port)}"',
    ]
    if start:
        out += [f"start = {_q(start)}",
                f"start_args = [{_q(BACKGROUND_FLAG)}]",
                f"start_wait_s = {int(start_wait_s)}",
                f"close_after_idle_s = {int(close_after_idle_s)}"]
    for a in actions:
        out += ["", "[[actions]]", f"name = {_q(a.name)}", f"description = {_q(a.description)}",
                f"effect = {_q(a.effect)}", f"timeout_s = {int(a.timeout_s)}"]
        for an, spec in a.args.items():
            out += [f"[actions.args.{an}]", f"type = {_q(spec.type)}",
                    f"required = {'true' if spec.required else 'false'}"]
            if spec.help:
                out.append(f"help = {_q(spec.help)}")
            if spec.default is not None:
                d = spec.default
                out.append("default = " + ("true" if d is True else "false" if d is False else
                                           _num(d) if isinstance(d, (int, float)) else _q(d)))
    for n, d in notices:
        out += ["", "[[notices]]", f"name = {_q(n)}", f"description = {_q(d)}"]
    return "\n".join(out) + "\n"


def check_actions(actions: list[Action]):
    import re
    seen = set()
    for a in actions:
        assert re.fullmatch(r"[a-z][a-z0-9_]{0,40}", a.name), a.name
        assert a.name not in seen, a.name
        assert a.effect in EFFECTS, (a.name, a.effect)
        assert 0 < a.timeout_s <= MAX_TIMEOUT_S, a.name
        for an, spec in a.args.items():
            assert re.fullmatch(r"[a-z][a-z0-9_]{0,40}", an), (a.name, an)
            assert spec.type in ARG_TYPES, (a.name, an)
        seen.add(a.name)
    assert 0 < len(actions) <= 30


# ───────────────────────────── arguments ─────────────────────────────

def coerce_args(action: Action, raw) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise Failed("the request's args weren't a list of named values")
    out = {}
    for an, spec in action.args.items():
        v = raw.get(an)
        if v is None or (isinstance(v, str) and not v.strip() and spec.type != "text"):
            if spec.required:
                raise Failed(f"'{an}' is needed ({spec.help or spec.type})")
            out[an] = spec.default
            continue
        if spec.type == "number":
            if isinstance(v, bool):
                raise Failed(f"'{an}' should be a number")
            try:
                v = float(str(v).strip().rstrip("%"))
            except ValueError:
                raise Failed(f"'{an}' should be a number, not {v!r}")
        elif spec.type == "yes_no":
            if isinstance(v, str):
                t = v.strip().lower()
                if t in ("yes", "y", "true", "on", "1"):
                    v = True
                elif t in ("no", "n", "false", "off", "0"):
                    v = False
                else:
                    raise Failed(f"'{an}' should be yes or no, not {v!r}")
            else:
                v = bool(v)
        else:
            v = str(v).strip()
            if spec.required and not v:
                raise Failed(f"'{an}' is empty")
        out[an] = v
    return out


# ───────────────────────────── the link ─────────────────────────────

class Link:
    """One app's connection to Truly. Typical use:

        link = Link("dusk", "Dusk", "Dims the screen…", 47651, actions, app_dir=APP_DIR,
                    start=sys.executable if frozen else None, on_quit=...)
        if link.install():   # writes/updates the connection file; False if Truly isn't on this PC
            link.serve()     # starts the 127.0.0.1 server
        ... and call link.pump() from the UI loop.
    """

    def __init__(self, app_id: str, name: str, description: str, port: int, actions: list[Action], *,
                 app_dir: Path, maker: str = "Storm Toolkit", uses_internet: bool = False,
                 start: str | Path | None = None, start_wait_s: int = 20, close_after_idle_s: int = 0,
                 truly_dir: str = "", on_quit: Callable[[str], tuple[bool, str]] | None = None,
                 log: Callable[[str], None] | None = None):
        check_actions(actions)
        self.app_id, self.name, self.description, self.port = app_id, name, description, port
        self.actions = {a.name: a for a in actions}
        self.app_dir, self.maker, self.uses_internet = Path(app_dir), maker, uses_internet
        self.start = str(start).replace("\\", "/") if start else None
        self.start_wait_s, self.close_after_idle_s = start_wait_s, close_after_idle_s
        self.truly_override = truly_dir
        self.on_quit = on_quit
        self.log = log or (lambda _t: None)
        self.secret: str | None = None
        self.folder: Path | None = None
        self.file: Path | None = None
        self._jobs: "queue.Queue[tuple]" = queue.Queue()
        self._server: ThreadingHTTPServer | None = None
        self.calls = 0

    # -- file --------------------------------------------------------------------------------
    def install(self) -> bool:
        """Write (or keep) the connection file. Returns False if Truly isn't on this PC or the file can't be
        written; the app then just runs without the connection."""
        try:
            self.folder = find_truly_folder(self.app_dir, self.truly_override)
            if self.folder is None:
                self.log("Truly connection: Truly's folder wasn't found; not connecting")
                return False
            d = self.folder / "connections" / self.app_id
            self.file = d / FILE_NAME
            secret = read_secret(self.file) if self.file.exists() else None
            text = manifest_text(app_id=self.app_id, name=self.name, description=self.description,
                                 maker=self.maker, secret=secret or new_secret(),
                                 uses_internet=self.uses_internet, port=self.port,
                                 actions=list(self.actions.values()), start=self.start,
                                 start_wait_s=self.start_wait_s, close_after_idle_s=self.close_after_idle_s)
            old = self.file.read_text(encoding="utf-8") if self.file.exists() else None
            if old != text:
                d.mkdir(parents=True, exist_ok=True)
                tmp = d / (FILE_NAME + ".tmp")
                tmp.write_text(text, encoding="utf-8", newline="\n")
                os.replace(tmp, self.file)
                self.log(f"Truly connection: {'updated' if old else 'wrote'} {self.file}")
            self.secret = read_secret(self.file)
            return bool(self.secret)
        except OSError as e:
            self.log(f"Truly connection: couldn't write the connection file ({e})")
            return False

    # -- server ------------------------------------------------------------------------------
    def serve(self) -> bool:
        if not self.secret:
            return False
        link = self

        class Handler(BaseHTTPRequestHandler):
            server_version = f"{self.name}-truly/1"
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):          # quiet: no console in the exe
                pass

            def _send(self, code: int, obj: dict):
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _allowed(self) -> bool:
                if self.headers.get("Origin"):
                    self._send(403, {"ok": False, "error": "requests from web pages aren't accepted"})
                    return False
                host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
                if host not in ("127.0.0.1", "localhost", "::1"):
                    self._send(403, {"ok": False, "error": "wrong host"})
                    return False
                got = self.headers.get("X-Truly-Secret") or ""
                if not hmac.compare_digest(got.encode("utf-8"), link.secret.encode("utf-8")):
                    self._send(403, {"ok": False, "error": "wrong or missing X-Truly-Secret"})
                    return False
                return True

            def _body(self) -> dict | None:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 1_000_000:
                    self._send(413, {"ok": False, "error": "request too large"})
                    return None
                raw = self.rfile.read(n) if n else b""
                if not raw.strip():
                    return {}
                try:
                    data = json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    self._send(400, {"ok": False, "error": "the request wasn't JSON"})
                    return None
                if not isinstance(data, dict):
                    self._send(400, {"ok": False, "error": "the request wasn't a JSON object"})
                    return None
                return data

            def do_GET(self):
                if not self._allowed():
                    return
                if self.path.split("?")[0] == "/truly/v1/health":
                    self._send(200, {"ok": True})
                else:
                    self._send(404, {"ok": False, "error": "unknown address"})

            def do_POST(self):
                if not self._allowed():
                    return
                body = self._body()
                if body is None:
                    return
                path = self.path.split("?")[0]
                if path == "/truly/v1/quit":
                    self._send(200, link._quit(str(body.get("reason") or "")))
                elif path.startswith("/truly/v1/actions/"):
                    name = path[len("/truly/v1/actions/"):]
                    a = link.actions.get(name)
                    if a is None:
                        self._send(404, {"ok": False, "error": f"{link.name} doesn't have a command called '{name}'"})
                    else:
                        self._send(200, link._run(a, body.get("args")))
                else:
                    self._send(404, {"ok": False, "error": "unknown address"})

        try:
            srv = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        except OSError as e:
            self.log(f"Truly connection: port {self.port} is busy ({e}); not listening")
            return False
        srv.daemon_threads = True
        self._server = srv
        threading.Thread(target=srv.serve_forever, name="truly-link", daemon=True).start()
        self.log(f"Truly connection: listening on 127.0.0.1:{self.port}")
        return True

    def stop(self):
        if self._server is not None:
            threading.Thread(target=self._server.shutdown, daemon=True).start()
            self._server = None

    # -- running work on the app's own thread -------------------------------------------------
    def pump(self):
        """Call from the app's UI loop: runs whatever Truly asked for, on that thread."""
        while True:
            try:
                fn, box, done = self._jobs.get_nowait()
            except queue.Empty:
                return
            try:
                box["value"] = fn()
            except BaseException as e:          # noqa: BLE001 - every failure goes back to Truly as text
                box["error"] = e
            done.set()

    def _on_main(self, fn, timeout_s: float):
        box: dict = {}
        done = threading.Event()
        self._jobs.put((fn, box, done))
        if not done.wait(timeout_s):
            raise TimeoutError
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _run(self, a: Action, raw_args) -> dict:
        try:
            args = coerce_args(a, raw_args)
            res = self._on_main(lambda: a.handler(args), max(1, min(a.timeout_s, MAX_TIMEOUT_S)) - 0.5)
            self.calls += 1
            if isinstance(res, tuple):
                summary, output = str(res[0]), str(res[1])
            else:
                summary = output = str(res if res is not None else "Done.")
            return {"ok": True, "summary": summary.splitlines()[0][:200] if summary else "Done",
                    "output": output[:MAX_OUTPUT]}
        except Failed as e:
            return {"ok": False, "error": str(e) or "it didn't work"}
        except TimeoutError:
            return {"ok": False, "error": f"{self.name} was busy and didn't finish in time"}
        except Exception as e:                  # noqa: BLE001
            self.log(f"Truly connection: {a.name} failed: {e!r}")
            return {"ok": False, "error": f"{self.name} hit a problem: {e}"}

    def _quit(self, reason: str) -> dict:
        if self.on_quit is None:
            return {"ok": True}
        try:
            closing, note = self._on_main(lambda: self.on_quit(reason), 8)
        except Exception as e:                  # noqa: BLE001
            return {"ok": False, "error": f"{self.name} couldn't close: {e}"}
        out = {"ok": True, "closing": bool(closing)}
        if note:
            out["summary"] = note
        return out
