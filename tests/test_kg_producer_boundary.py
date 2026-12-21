"""KG-producer-on-a (A1, A7, A8): structural boundaries around hub egress, and the bridge wiring.

- Only tools/guildhub/gate.py imports a network module or names the transport, and inside it the transport is
  called from one place, Gate._send, after Gate._open (which checks the allowlist, the URL, the credential, the
  signed-out latch and the local consent grant). So the transport's send is reachable only through those checks.
- The desktop UI never opens HTTP (no fetch, XMLHttpRequest, WebSocket); the CSP and capability stay as they were.
- No file under tools/ holds a signing seed (the synthetic test seeds and the RFC 8032 seeds live only in tests).
- The bridge's sharing status is a read action and its tick is inert by default: nothing is sent or written.
"""
import ast
import json
from pathlib import Path
import re
import socket
import unittest
from unittest.mock import patch

from kg_producer_support import OTHER_SEED, SEED, FakeHub, make_gate, temp_home

from desktop_bridge import READ_ACTIONS, Desktop
from guildhub import gate, sharing_state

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
        self.assertEqual(sorted(senders), ["consent_grant", "consent_revoke", "device_status", "forget_me", "guild_addons",
                                           "heartbeat", "my_consents", "pair", "upload"])

    def test_nothing_outside_the_gate_names_the_transport_or_the_hub_paths(self):
        offenders = []
        for path in (ROOT / "tools").rglob("*.py"):
            if path == GUILDHUB / "gate.py" or "node_modules" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if re.search(r"urllib_transport|\._transport\b|_send\(|/v1/(upload|heartbeat|devices/|enroll/begin|login/begin|consent/|me\b|guild/addons)", text):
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
        self.assertEqual(capability["permissions"], ["core:default", "updater:default"])  # updater-plugin-v1

    def test_ui_code_never_opens_http(self):
        offenders = []
        for path in sorted((DESKTOP / "src").rglob("*.ts*")):
            if ".test." in path.name:
                continue
            text = path.read_text(encoding="utf-8")
            if re.search(r"\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|\bimport\s*\(\s*['\"]https?:", text):
                offenders.append(path.name)
        self.assertEqual(offenders, [])

    def test_the_sharing_component_uses_tokens_only(self):
        text = (DESKTOP / "src" / "GuildSharingStatus.tsx").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", text), "raw hex color")
        self.assertNotRegex(text, r"style=|\.css['\"]|tailwind|shadcn|@keyframes|animation|transition")
        self.assertRegex(text, r"from '\./api'")

    def test_the_rust_host_allows_the_two_sharing_actions(self):
        main = (DESKTOP / "src-tauri" / "src" / "main.rs").read_text(encoding="utf-8")
        self.assertIn('Self::GuildSharingStatus => "guild_sharing_status"', main)
        self.assertIn('Self::GuildSharingTick => "guild_sharing_tick"', main)
        for variant, name in (("Status", "status"), ("BeginUrl", "begin_url"), ("Pair", "pair"), ("Check", "check"), ("ClearKey", "clear_key")):
            self.assertIn(f'Self::GuildPairing{variant} => "guild_pairing_{name}"', main)
        for variant in ("Status", "Preview", "Grant", "Revoke", "Check"):  # slice 10a, dark: no UI calls them yet
            self.assertIn(f'Self::GuildConsent{variant} => "guild_consent_{variant.lower()}"', main)
            self.assertRegex(main, rf"enum Action \{{[^}}]*\bGuildConsent{variant}\b")
        for variant, name in (("Status", "_status"), ("", ""), ("ClearLocal", "_clear_local")):  # slice 11a, dark
            self.assertIn(f'Self::GuildForget{variant} => "guild_forget{name}"', main)
            self.assertRegex(main, rf"enum Action \{{[^}}]*\bGuildForget{variant}\b")
        self.assertIn('Self::GuildMatrixView => "guild_matrix_view"', main)  # slice 12b, dark
        self.assertRegex(main, r"enum Action \{[^}]*\bGuildMatrixView\b")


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


class BridgeActions(unittest.TestCase):
    def setUp(self):
        self.home = temp_home(self)
        self.app = Desktop(self.home)

    def test_status_is_a_read_action_and_the_tick_is_not(self):
        self.assertIn("guild_sharing_status", READ_ACTIONS)
        self.assertNotIn("guild_sharing_tick", READ_ACTIONS)

    def test_by_default_status_and_tick_are_off_and_send_or_write_nothing(self):
        def refuse(*args, **kwargs):
            raise AssertionError("no network in the default build")
        before = sorted(p.name for p in self.home.iterdir())
        with patch.object(gate, "urllib_transport", refuse), patch.object(socket.socket, "connect", refuse):
            status = self.app.request("guild_sharing_status", {})
            ticked = self.app.request("guild_sharing_tick", {})
        for value in (status, ticked):
            self.assertEqual((value["state"], value["reason"]), ("off", "hub_not_configured"))
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), before)
        self.assertFalse(sharing_state.state_path(self.home).exists())
        self.assertIsNone(self.app.job)  # the tick is never recorded as the desktop job

    def test_the_tick_waits_for_a_running_action(self):
        class Busy:
            def is_alive(self):
                return True
        self.app._worker = Busy()
        with self.assertRaises(Exception):
            self.app.request("guild_sharing_tick", {})
        self.assertEqual(self.app.request("guild_sharing_status", {})["state"], "off")

    def test_any_producer_exception_comes_back_as_a_typed_status_never_its_text(self):
        from guildhub import producer
        keys = {"state", "reason", "reasons", "source", "observed_at", "received_at", "expires_at"}
        failures = [(sharing_state.StateUnreadable("LEAKED-DETAIL-7f3a"), "state_unreadable"),
                    (RuntimeError("LEAKED-TEXT"), "sharing_failed"), (KeyError("LEAKED-KEY"), "sharing_failed"),
                    (OSError(5, "LEAKED-OS"), "sharing_failed")]
        for failure, code in failures:
            for action, name in (("guild_sharing_status", "status"), ("guild_sharing_tick", "tick")):
                with self.subTest(action=action, failure=type(failure).__name__):
                    def boom(*args, **kwargs):
                        raise failure
                    with patch.object(producer, name, boom):
                        value = self.app.request(action, {})
                    self.assertEqual(set(value), keys)
                    self.assertEqual((value["state"], value["reason"], value["reasons"]), ("error", code, []))
                    self.assertNotIn("LEAKED", json.dumps(value))
                    self.assertIsNone(self.app.job)

    def test_an_unreadable_state_file_through_the_bridge_is_typed(self):
        from guildhub import producer
        sharing_state.state_path(self.home).write_text("{not json", encoding="utf-8")
        hub = FakeHub()
        with patch.object(producer, "default_gate", lambda home: make_gate(home, hub)):
            for action in ("guild_sharing_status", "guild_sharing_tick"):
                with self.subTest(action=action):
                    value = self.app.request(action, {})
                    self.assertEqual((value["state"], value["reason"]), ("error", "state_unreadable"))
        self.assertEqual(hub.calls, [])


if __name__ == "__main__":
    unittest.main()
