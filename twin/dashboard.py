"""Digital-twin dashboard (specs 05, 08, 09, 10) — stdlib http.server only.

Two roles in one page:

  * **Control panel** — pick the active use case (spec 08, persists to
    `config/active.yaml`) and a model + triage backend + Context Visualizer export per
    edge device (specs 09/10, persists to the device YAML).
  * **Live twin** (spec 05) — start an in-process TwinEngine (twin/engine.py) that runs
    the whole chain (sim → edge → central → state mirror) with no broker, then render the
    per-machine panels, message timeline, central diagnosis, scorecard, and fault-injection
    buttons by polling `/api/state`.

Run:  python3 -m twin.dashboard   (then open http://localhost:8077)
No new dependencies: stdlib http.server + pyyaml (already required) + the rest of the repo.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

from common import obs, ollama, scenarios
from edge import slm
from sim import faults as sim_faults
from twin.engine import TwinEngine

# Security (spec 14 R1, tightened by spec 16 R4): bind localhost by default. When a token
# is set (or auto-generated for a non-local bind), EVERY endpoint requires it — GETs leak
# ground truth/metrics/config, and the old scheme injected the token into the page for any
# unauthenticated visitor, which gated nothing. The operator supplies it once via
# `http://host:8077/?token=…`; the page keeps it in sessionStorage from then on.
BIND = os.environ.get("DASHBOARD_BIND", "127.0.0.1")
TOKEN = os.environ.get("DASHBOARD_TOKEN")
if not TOKEN and BIND not in ("127.0.0.1", "localhost"):
    TOKEN = secrets.token_urlsafe(16)
    print(f"[dashboard] non-local bind → generated auth token: {TOKEN}")
if TOKEN:
    print(f"[dashboard] auth required — open http://<host>:<port>/?token={TOKEN}")

# Ollama model names: tag charset only — anything else could inject YAML through the
# config write (spec 16 R4).
MODEL_RE = re.compile(r"^[A-Za-z0-9._:\-]+$")

ROOT = Path(__file__).resolve().parent.parent       # repo root
STATIC = Path(__file__).resolve().parent / "static"
SCENARIOS = ROOT / "config" / "scenarios"
ACTIVE = ROOT / "config" / "active.yaml"
CV_STATES = ROOT / "twin" / "cv_states"

# A single running twin engine (demo mode), guarded by a lock since the HTTP server is
# threaded. None when stopped.
_engine: TwinEngine | None = None
_engine_lock = threading.Lock()

# Compose/MQTT mode (spec 06): when MQTT_HOST is set the device containers do the real
# work over the broker — the dashboard observes the mirror's shared state.json and injects
# faults by publishing to the sims' control topics, instead of running its own engine.
MQTT_MODE = bool(os.environ.get("MQTT_HOST"))
STATE_FILE = os.environ.get("TWIN_STATE_FILE")
_mqtt = {"client": None}


def _mqtt_client():
    if _mqtt["client"] is None:
        from common import mqtt_helpers
        _mqtt["client"] = mqtt_helpers.connect("localhost", 1883, client_id="dashboard")
    return _mqtt["client"]


def _sim_control_topic(machine: str) -> str | None:
    """The control topic the given machine's simulator listens on (read from its sim
    config), so fault buttons can inject over MQTT in compose mode."""
    cases = scenarios.registry(str(SCENARIOS))
    for case in cases.values():
        for pair in case.get("devices", []):
            scfg = _load(ROOT / pair["sim"])
            if scfg.get("machine") == machine:
                return scfg.get("control_topic")
    return None


def _faults_for(usecase: str) -> dict:
    """machine -> [applicable fault names] for the use case's devices (injection buttons)."""
    out = {}
    for d in _devices(usecase):
        m = d["machine"]
        out[m] = [f for f in sorted(sim_faults.FAULTS) if sim_faults.applies_to(f, m)]
    return out


# ----------------------------------------------------------------------- yaml utils
def _load(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _set_top_scalar(path: Path, key: str, value: str) -> None:
    """Replace a top-level `key: ...` line in-place, preserving comments/layout."""
    text = path.read_text(encoding="utf-8")
    pat = re.compile(rf"^({re.escape(key)}:\s*)(.*?)(\s*(#.*)?)$", re.MULTILINE)
    rendered = value if not isinstance(value, str) else f'"{value}"'
    if pat.search(text):
        text = pat.sub(lambda m: f"{m.group(1)}{rendered}{m.group(3)}", text, count=1)
    else:  # key absent — append it
        text = text.rstrip("\n") + f"\n{key}: {rendered}\n"
    path.write_text(text, encoding="utf-8")


def _set_cv_enabled(path: Path, enabled: bool) -> None:
    """Flip `enabled:` nested under `context_window:` (the only nested key we touch)."""
    lines = path.read_text(encoding="utf-8").splitlines()
    in_cw = False
    for i, ln in enumerate(lines):
        if re.match(r"^context_window:\s*(#.*)?$", ln):
            in_cw = True
            continue
        if in_cw:
            if re.match(r"^\s+enabled:", ln):
                indent = ln[: len(ln) - len(ln.lstrip())]
                lines[i] = f"{indent}enabled: {'true' if enabled else 'false'}"
                break
            if ln and not ln[0].isspace():  # left the block without finding it
                break
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ------------------------------------------------------------------------- api data
def _active_usecase() -> str:
    return _load(ACTIVE).get("use_case", "factory")


def _devices(usecase: str) -> list[dict]:
    cases = scenarios.registry(str(SCENARIOS))
    case = cases.get(usecase, {})
    out = []
    for pair in case.get("devices", []):
        edge_path = ROOT / pair["edge"]
        cfg = _load(edge_path)
        out.append({
            "device_id": cfg.get("device_id"),
            "machine": cfg.get("machine"),
            "model": cfg.get("model"),
            "triage_backend": cfg.get("triage_backend", "rules"),
            "cv_enabled": bool((cfg.get("context_window") or {}).get("enabled")),
            "config": pair["edge"],
            "cv_state": f"twin/cv_states/{cfg.get('device_id')}.json",
        })
    return out


def _config_path(device_id: str) -> Path | None:
    for case in scenarios.registry(str(SCENARIOS)).values():
        for pair in case.get("devices", []):
            p = ROOT / pair["edge"]
            if _load(p).get("device_id") == device_id:
                return p
    return None


# --------------------------------------------------------------------------- server
class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):  # quieter console
        pass

    def _token_ok(self) -> bool:
        """When a token is set, every request must carry it — header or ?token= query —
        compared in constant time (spec 16 R4)."""
        if not TOKEN:
            return True
        supplied = self.headers.get("X-Auth-Token") or urllib.parse.parse_qs(
            urllib.parse.urlparse(self.path).query).get("token", [""])[0]
        return hmac.compare_digest(supplied or "", TOKEN)

    # ------------------------------------------------------------------------- GET
    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/healthz":
            # Liveness only — no state, no config, no token. Container orchestrators and
            # the Compose smoke test need a probe that works before anyone has a
            # credential (improvement spec #5). Never add anything sensitive here.
            return self._json({"ok": True, "service": "twin-dashboard",
                               "mqtt_mode": MQTT_MODE})
        if not self._token_ok():                        # GETs leak state too (spec 16 R4)
            return self._json({"error": "unauthorized"}, 401)
        self.path = path                                # strip ?token=… for routing
        if self.path in ("/", "/index.html"):
            return self._send_static("index.html", "text/html")
        if self.path == "/api/usecases":
            return self._json({"usecases": scenarios.registry(str(SCENARIOS)), "active": _active_usecase()})
        if self.path == "/api/active":
            return self._json({"use_case": _active_usecase()})
        if self.path == "/api/models":
            return self._json({"models": ollama.list_models(),
                               "ollama_host": ollama.default_host()})
        if self.path == "/api/devices":
            uc = _active_usecase()
            return self._json({"use_case": uc, "devices": _devices(uc),
                               "cv_states_dir": str(CV_STATES)})
        if self.path == "/api/faults":
            return self._json({"faults": _faults_for(_active_usecase())})
        if self.path == "/api/mode":
            return self._json({"mqtt": MQTT_MODE, "state_file": bool(STATE_FILE)})
        if self.path == "/metrics":     # Prometheus text (spec 14 R4)
            body = obs.metrics.prometheus().encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        if self.path == "/api/state":
            if STATE_FILE:  # compose mode: read the mirror's shared state.json
                try:
                    with open(STATE_FILE, "r", encoding="utf-8") as fh:
                        return self._json({"running": True, "state": json.load(fh)})
                except (OSError, ValueError):
                    return self._json({"running": False, "waiting": True})
            with _engine_lock:
                if _engine is None:
                    return self._json({"running": False})
                return self._json({"running": True, "state": _engine.get_state()})
        self._json({"error": "not found"}, 404)

    def _send_static(self, name, ctype):
        f = STATIC / name
        if not f.exists():
            return self._json({"error": "missing static"}, 404)
        # NOTE: the token is deliberately NOT injected into the page (spec 16 R4) — an
        # unauthenticated GET / must never hand out the credential. The page reads it from
        # its own ?token= URL / sessionStorage instead.
        body = f.read_text(encoding="utf-8").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        """Mutating endpoints require a CSRF header, and the auth token when one is set. A
        cross-origin browser can't set a custom header without CORS, so this blocks drive-by
        CSRF; the token gates non-local access (spec 14 R1 / spec 16 R4)."""
        if self.headers.get("X-Requested-With") != "dashboard":
            return False
        return self._token_ok()

    # ------------------------------------------------------------------- twin demo
    def _twin_start(self, payload):
        global _engine
        uc = payload.get("use_case") or _active_usecase()
        edge_backend = payload.get("edge_backend")        # None|rules|slm
        central_backend = payload.get("central_backend")  # None|rules|llm
        with _engine_lock:
            if _engine is not None:
                _engine.stop()
            try:
                _engine = TwinEngine(uc, tick_hz=float(payload.get("tick_hz", 2.0)),
                                     edge_backend=edge_backend, central_backend=central_backend)
                _engine.start()
            except Exception as exc:  # bad config etc. — report, don't crash the server
                _engine = None
                return self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)
        return self._json({"running": True, "use_case": uc})

    def _twin_stop(self):
        global _engine
        with _engine_lock:
            if _engine is not None:
                _engine.stop()
                _engine = None
        return self._json({"running": False})

    def _twin_fault(self, payload, clear):
        machine = payload.get("machine")
        if MQTT_MODE:  # compose: publish to the sim's control topic over the broker
            from common import messages, mqtt_helpers
            topic = _sim_control_topic(machine)
            if not topic:
                return self._json({"error": f"no control topic for {machine}"}, 400)
            # Through the SimControl contract (improvement #3) — same shape the CLI sends.
            msg = (messages.SimControl(action="clear") if clear else messages.SimControl(
                action="inject", fault=payload.get("fault"),
                severity=float(payload.get("severity", 0.7)))).to_payload()
            mqtt_helpers.publish_json(_mqtt_client(), topic, msg, qos=1)
            return self._json({"ok": True, "via": "mqtt", "topic": topic})
        with _engine_lock:
            if _engine is None:
                return self._json({"error": "twin not running"}, 409)
            try:
                if clear:
                    _engine.clear(machine)
                else:
                    _engine.inject(machine, payload["fault"],
                                   severity=float(payload.get("severity", 0.7)))
            except (KeyError, ValueError) as exc:
                return self._json({"error": str(exc)}, 400)
        return self._json({"ok": True})

    # ------------------------------------------------------------------------ POST
    def do_POST(self):
        # All POSTs mutate (config writes, fault injection, twin lifecycle) → privileged.
        if not self._authorized():
            return self._json({"error": "unauthorized"}, 401)
        length = int(self.headers.get("Content-Length", 0))
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._json({"error": "bad json"}, 400)

        if self.path == "/api/active":
            uc = payload.get("use_case")
            if uc not in scenarios.registry(str(SCENARIOS)):
                return self._json({"error": "unknown use_case"}, 400)
            _set_top_scalar(ACTIVE, "use_case", uc)
            return self._json({"use_case": uc, "devices": _devices(uc)})

        if self.path == "/api/twin/start":
            return self._twin_start(payload)
        if self.path == "/api/twin/stop":
            return self._twin_stop()
        if self.path in ("/api/twin/inject", "/api/twin/clear"):
            return self._twin_fault(payload, clear=self.path.endswith("clear"))

        m = re.match(r"^/api/device/([^/]+)/(model|backend|cv)$", self.path)
        if m:
            dev, field = m.group(1), m.group(2)
            path = _config_path(dev)
            if path is None:
                return self._json({"error": "unknown device"}, 404)
            if field == "model":
                model = str(payload.get("model", ""))
                # Charset check blocks YAML injection through the config write; when the
                # live Ollama install is reachable, also require a model it actually has
                # (spec 16 R4).
                if not MODEL_RE.match(model):
                    return self._json({"error": "invalid model name"}, 400)
                installed = ollama.list_models()
                if installed and model not in installed:
                    return self._json({"error": f"model '{model}' not in Ollama "
                                                f"(installed: {', '.join(installed)})"}, 400)
                _set_top_scalar(path, "model", model)
            elif field == "backend":
                if payload.get("backend") not in ("rules", "slm"):
                    return self._json({"error": "backend must be rules|slm"}, 400)
                _set_top_scalar(path, "triage_backend", payload["backend"])
            elif field == "cv":
                _set_cv_enabled(path, bool(payload.get("enabled")))
            return self._json({"ok": True, "device": dev,
                               "devices": _devices(_active_usecase())})

        self._json({"error": "not found"}, 404)


def main() -> int:
    port = int(os.environ.get("DASHBOARD_PORT", "8077"))
    srv = ThreadingHTTPServer((BIND, port), Handler)   # localhost by default (spec 14 R1)
    print(f"[dashboard] http://{BIND}:{port}  (Ollama: {ollama.default_host()}"
          + (", auth token required)" if TOKEN else ")"))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
