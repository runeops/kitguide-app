"""KG-producer-on-a1 (A1, A7): structural boundaries around hub egress.

- Only tools/guildhub/gate.py imports a network module or names the transport, and inside it the transport is
  called from one place, Gate._send, after Gate._open (which checks the allowlist, the URL, the credential, the
  signed-out latch and the local consent grant). So the transport's send is reachable only through those checks.
- The desktop UI never opens HTTP (no fetch, XMLHttpRequest, WebSocket); the CSP and capability stay as they were.
- No file under tools/ holds a signing seed (the synthetic test seeds and the RFC 8032 seeds live only in tests).
"""
import ast
import json
from pathlib import Path
import re
import unittest

from kg_producer_support import OTHER_SEED, SEED

from guildhub import gate

ROOT = Path(__file__).resolve().parents[1]
GUILDHUB = ROOT / "tools" / "guildhub"
DESKTOP = ROOT / "tools" / "desktop"
NETWORK_MODULES = {"urllib", "http", "socket", "ssl", "asyncio", "requests", "httpx", "aiohttp", "ftplib", "smtplib",
                   "xmlrpc", "socketserver", "selectors"}


def guildhub_sources():
    return sorted(path for path in GUILDHUB.glob("*.py"))


def imported_roots(tree):
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            roots.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "__import__":
            roots.add("__import__")
    return roots


class OnlyTheGateReachesTheNetwork(unittest.TestCase):
    def test_only_gate_py_imports_a_network_module_in_guildhub(self):
        found = {}
        for path in guildhub_sources():
            roots = imported_roots(ast.parse(path.read_text(encoding="utf-8")))
            if roots & (NETWORK_MODULES | {"__import__", "importlib"}):
                found[path.name] = sorted(roots & (NETWORK_MODULES | {"__import__", "importlib"}))
        self.assertEqual(set(found), {"gate.py"}, found)
        self.assertEqual(found["gate.py"], ["http", "ssl", "urllib"])

    def test_the_transport_is_called_only_in_gate_send_after_the_checks(self):
        tree = ast.parse((GUILDHUB / "gate.py").read_text(encoding="utf-8"))
        calls = []  # (enclosing function, line) of every call through the transport attribute
        for func in ast.walk(tree):
            if not isinstance(func, ast.FunctionDef):
                continue
            for node in ast.walk(func):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "_transport"):
                    calls.append((func.name, node.lineno))
        self.assertEqual([name for name, _ in calls], ["_send"])
        send = next(f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == "_send")
        opens = [n.lineno for n in ast.walk(send) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr == "_open"]
        self.assertTrue(opens and min(opens) < calls[0][1], "Gate._send must run Gate._open before the transport")
        opened = next(f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == "_open")
        names = {n.attr if isinstance(n, ast.Attribute) else n.id if isinstance(n, ast.Name) else n.value
                 for n in ast.walk(opened) if isinstance(n, (ast.Attribute, ast.Name))
                 or (isinstance(n, ast.Constant) and isinstance(n.value, str))}
        for check in ("has_consent", "signed_out_device", "_credentials", "_allowlist"):
            self.assertIn(check, names, f"Gate._open no longer checks {check}")
        senders = [f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)
                   and any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "_send"
                           for n in ast.walk(f))]
        self.assertEqual(sorted(senders), ["heartbeat", "upload"])

    def test_nothing_outside_the_gate_names_the_transport_or_the_hub_paths(self):
        offenders = []
        for path in (ROOT / "tools").rglob("*.py"):
            if path == GUILDHUB / "gate.py" or "node_modules" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if re.search(r"urllib_transport|\._transport\b|_send\(|/v1/(upload|heartbeat)", text):
                offenders.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(offenders, [])

    def test_the_production_allowlist_is_empty(self):
        self.assertEqual(gate.HUB_ORIGINS, frozenset())


class DesktopBoundaries(unittest.TestCase):
    def test_csp_and_capabilities_are_unchanged(self):
        config = json.loads((DESKTOP / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        csp = config["app"]["security"]["csp"]
        connect = re.search(r"connect-src ([^;]*)", csp).group(1).split()
        self.assertEqual(connect, ["ipc:", "http://ipc.localhost"])
        capability = json.loads((DESKTOP / "src-tauri" / "capabilities" / "main.json").read_text(encoding="utf-8"))
        self.assertEqual(capability["permissions"], ["core:default"])

    def test_ui_code_never_opens_http(self):
        offenders = []
        for path in sorted((DESKTOP / "src").rglob("*.ts*")):
            if ".test." in path.name:
                continue
            text = path.read_text(encoding="utf-8")
            if re.search(r"\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|\bimport\s*\(\s*['\"]https?:", text):
                offenders.append(path.name)
        self.assertEqual(offenders, [])


class NoSeedInTools(unittest.TestCase):
    def test_no_tools_file_holds_a_test_or_rfc_seed(self):
        seeds = [SEED.hex(), OTHER_SEED.hex(), "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
                 "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
                 "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7"]
        offenders = []
        for path in (ROOT / "tools").rglob("*"):
            if not path.is_file() or "node_modules" in path.parts or "target" in path.parts:
                continue
            text = path.read_bytes().decode("utf-8", errors="replace").lower()
            if any(seed in text for seed in seeds) or "range(1, 33)" in text:
                offenders.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
