"""KG-producer-on-a1 (A4, A7, A9): the state file and its lock, across real processes.

- Signed requests are serialized per device across processes, not only threads: a file lock beside the state file
  (guild-sharing.lock) is held from the read-assign-persist step through the transport's answer. A second process
  that holds it makes the Gate refuse with state_busy (nothing sent); two processes sending at once never share a
  stamp. The child processes are real (sys.executable) and use the platform's own lock (fcntl or msvcrt).
- A present state file must hold every key that carries safety state; only keys added after the first version may
  be missing. A partial record is state_unreadable, never a reset to defaults.
- An error code that is not a string is unrecognized_error, never an exception.

Nothing here contacts a hub: the transports are recording fakes.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest

from kg_producer_support import FakeHub, grant, header, make_gate, refusal, reply, temp_home

from guildhub import gate, sharing_state

TESTS = Path(__file__).resolve().parent

# A child that holds the home's lock until a line arrives on stdin.
HOLDER = """
import sys
sys.path.insert(0, sys.argv[1])
from kg_producer_support import ROOT  # noqa: F401  (puts tools/ on the path)
from guildhub import sharing_state
store = sharing_state.StateStore(sys.argv[2], lock_wait=5)
with store.lock:
    print("held", flush=True)
    sys.stdin.readline()
"""

# A child that waits for a line on stdin, then sends N heartbeats with a fixed clock and prints the stamps sent.
SENDER = """
import json, sys
sys.path.insert(0, sys.argv[1])
from kg_producer_support import FakeHub, header, make_gate, T0
from guildhub import gate
hub = FakeHub()
g = make_gate(sys.argv[2], hub, clock=lambda: T0)
print("ready", flush=True)
sys.stdin.readline()
busy = 0
for _ in range(int(sys.argv[3])):
    try:
        g.heartbeat()
    except gate.GateRefused as refused:
        busy += 1
        print(refused.code, file=sys.stderr)
print(json.dumps({"stamps": [int(header(r, "Kitguide-Timestamp")) for r in hub.calls], "refused": busy}), flush=True)
"""


def child(script, *args):
    return subprocess.Popen([sys.executable, "-B", "-c", script, str(TESTS), *map(str, args)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


class SerializedAcrossProcesses(unittest.TestCase):
    """A4: one signed request at a time per device, whichever process sends it."""

    def setUp(self):
        self.home = temp_home(self)
        grant(self.home)

    def stop(self, process):
        if process.poll() is None:
            try:
                process.communicate("\n", timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()

    def hold(self):
        holder = child(HOLDER, self.home)
        self.addCleanup(self.stop, holder)
        self.assertEqual(holder.stdout.readline().strip(), "held", holder.stderr.read() if holder.poll() is not None else "")
        return holder

    def test_the_lock_wait_outlasts_the_transport_timeout(self):
        self.assertGreater(sharing_state.LOCK_WAIT_SECONDS, gate.TIMEOUT_SECONDS)
        self.assertLessEqual(sharing_state.LOCK_WAIT_SECONDS, 30)

    def test_a_lock_held_by_another_process_refuses_state_busy_and_sends_nothing(self):
        holder = self.hold()
        hub = FakeHub()
        g = make_gate(self.home, hub, lock_wait=0.2)
        started = time.monotonic()
        for call in (g.heartbeat, lambda: g.upload(b"{}")):
            with self.assertRaises(gate.GateRefused) as caught:
                call()
            self.assertEqual(caught.exception.code, "state_busy")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(hub.calls, [])
        self.assertFalse(sharing_state.state_path(self.home).exists(), "nothing was assigned or persisted")
        holder.communicate("\n", timeout=30)
        self.assertEqual(holder.returncode, 0)
        response = g.heartbeat()
        self.assertTrue(response.ok)
        self.assertEqual(len(hub.calls), 1)

    def test_a_status_read_while_another_process_holds_the_lock_is_state_busy(self):
        sharing_state.StateStore(self.home).update(lambda state: state.update(last_sent_ms=1_800_000_000_000))
        self.hold()
        hub = FakeHub()
        g = make_gate(self.home, hub, lock_wait=0.2)
        self.assertEqual(g.refusal(), "state_busy")
        with self.assertRaises(sharing_state.StateBusy):
            sharing_state.StateStore(self.home, lock_wait=0.2).load()
        self.assertEqual(hub.calls, [])

    def test_two_processes_sending_at_once_never_share_a_stamp(self):
        count = 60
        senders = [child(SENDER, self.home, count) for _ in range(2)]
        for sender in senders:
            self.addCleanup(self.stop, sender)
            self.assertEqual(sender.stdout.readline().strip(), "ready", sender.stderr.read() if sender.poll() is not None else "")
        for sender in senders:  # both start sending at once
            sender.stdin.write("\n")
            sender.stdin.flush()
        stamps = []
        for sender in senders:
            out, err = sender.communicate(timeout=120)
            self.assertEqual(sender.returncode, 0, err)
            result = json.loads(out.strip().splitlines()[-1])
            self.assertEqual(result["refused"], 0, err)
            self.assertEqual(len(result["stamps"]), count)
            self.assertEqual(result["stamps"], sorted(result["stamps"]))
            stamps += result["stamps"]
        self.assertEqual(len(set(stamps)), 2 * count, "a stamp was assigned twice")
        self.assertEqual(sharing_state.StateStore(self.home).load()["last_sent_ms"], max(stamps))

    def test_nested_use_inside_a_held_lock_does_not_deadlock(self):
        store = sharing_state.StateStore(self.home, lock_wait=0.2)
        with store.lock:
            with store.lock:
                store.update(lambda s: s.update(last_sent_ms=5))
            self.assertEqual(store.load()["last_sent_ms"], 5)
        hub = FakeHub()
        make_gate(self.home, hub, lock_wait=0.2).heartbeat()
        self.assertEqual(len(hub.calls), 1)

    def test_the_lock_is_held_through_the_transport_answer(self):
        seen = []

        def on_call(request):
            probe = subprocess.run([sys.executable, "-B", "-c", PROBE, str(TESTS), str(self.home)],
                                   capture_output=True, text=True, timeout=60)
            seen.append(probe.stdout.strip())
        make_gate(self.home, FakeHub(on_call=on_call), lock_wait=0.2).heartbeat()
        self.assertEqual(seen, ["state_busy"])

    def test_a_linked_or_unopenable_lock_file_is_state_unreadable(self):
        lock = self.home / sharing_state.LOCK_FILE
        lock.mkdir()
        hub = FakeHub()
        with self.assertRaises(gate.GateRefused) as caught:
            make_gate(self.home, hub, lock_wait=0.2).heartbeat()
        self.assertEqual(caught.exception.code, "state_unreadable")
        lock.rmdir()
        real = self.home.parent / "lock-elsewhere"
        real.write_bytes(b"")
        try:
            os.symlink(real, lock)
        except (OSError, NotImplementedError):
            self.skipTest("this platform cannot create a symlink here")
        with self.assertRaises(gate.GateRefused) as caught:
            make_gate(self.home, hub, lock_wait=0.2).heartbeat()
        self.assertEqual(caught.exception.code, "state_unreadable")
        self.assertEqual(hub.calls, [])


# A child that tries the home's lock once, briefly, and prints what it got.
PROBE = """
import sys
sys.path.insert(0, sys.argv[1])
from kg_producer_support import ROOT  # noqa: F401
from guildhub import sharing_state
try:
    with sharing_state.StateStore(sys.argv[2], lock_wait=0.1).lock:
        print("acquired")
except sharing_state.StateBusy:
    print("state_busy")
"""


FIRST_VERSION = {"schema": 1, "last_sent_ms": 1_800_000_000_123, "clock_offset_ms": 0, "signed_out_device": None,
                 "accepted_digest": None, "next_allowed_ms": 0, "last_attempt_ms": 0, "status": None}


class PartialRecordsAreUnreadable(unittest.TestCase):
    """A4/A7: a present state file holds every safety key, or nothing is sent."""

    def setUp(self):
        self.home = temp_home(self)
        grant(self.home)
        self.path = sharing_state.state_path(self.home)

    def write(self, record):
        self.path.write_text(json.dumps(record), encoding="utf-8")

    def test_a_partial_record_is_state_unreadable_through_load_and_the_gate(self):
        partial = [{"schema": 1}, {}] + [{k: v for k, v in FIRST_VERSION.items() if k != key} for key in FIRST_VERSION]
        for record in partial:
            with self.subTest(keys=sorted(record)):
                self.write(record)
                with self.assertRaises(sharing_state.StateUnreadable):
                    sharing_state.StateStore(self.home).load()
                hub = FakeHub()
                with self.assertRaises(gate.GateRefused) as caught:
                    make_gate(self.home, hub).heartbeat()
                self.assertEqual(caught.exception.code, "state_unreadable")
                self.assertEqual(hub.calls, [])
                self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), record, "never rewritten")

    def test_a_complete_record_and_one_without_the_later_keys_still_load(self):
        complete = {**sharing_state.DEFAULTS, **FIRST_VERSION}
        for record in (complete, FIRST_VERSION):
            with self.subTest(keys=len(record)):
                self.write(record)
                self.assertEqual(sharing_state.StateStore(self.home).load(), complete)
                hub = FakeHub()
                make_gate(self.home, hub).heartbeat()
                self.assertEqual(int(header(hub.calls[0], "Kitguide-Timestamp")), FIRST_VERSION["last_sent_ms"] + 1)

    def test_a_missing_file_is_the_default_state(self):
        self.assertFalse(self.path.exists())
        self.assertEqual(sharing_state.StateStore(self.home).load(), sharing_state.DEFAULTS)


class ErrorCodeTypes(unittest.TestCase):
    """A6 groundwork kept in a1: only a string error code is looked up."""

    def test_an_error_that_is_not_a_string_is_unrecognized(self):
        for value in ([], ["auth_stale"], {}, {"auth_stale": 1}, 1, 1.5, None, True, False):
            with self.subTest(value=value):
                response = gate.parse_response(reply(401, {"ok": False, "error": value}))
                self.assertEqual((response.status, response.ok, response.error), (401, False, "unrecognized_error"))
        self.assertEqual(gate.parse_response(refusal(401, "auth_stale")).error, "auth_stale")


class ReadingCreatesNothing(unittest.TestCase):
    """Reading the state before anything was ever sent touches no file and no folder (the off-by-default posture)."""

    def test_a_read_with_no_state_file_creates_no_lock_file(self):
        home = temp_home(self)
        store = sharing_state.StateStore(home)
        self.assertEqual(store.load(), sharing_state.DEFAULTS)
        self.assertEqual(sorted(p.name for p in home.iterdir()), [])

    def test_a_read_in_a_missing_folder_does_not_create_it(self):
        home = temp_home(self) / "not-yet"
        self.assertEqual(sharing_state.StateStore(home).load(), sharing_state.DEFAULTS)
        self.assertFalse(home.exists())

    def test_the_gate_refusal_and_a_refused_send_create_nothing(self):
        home = temp_home(self)
        hub = FakeHub()
        g = make_gate(home, hub, allowlist=())
        self.assertEqual(g.refusal(), "hub_not_configured")
        with self.assertRaises(gate.GateRefused):
            g.heartbeat()
        self.assertEqual(sorted(p.name for p in home.iterdir()), [])
        self.assertEqual(hub.calls, [])

    def test_the_lock_file_appears_with_the_first_write(self):
        home = temp_home(self)
        store = sharing_state.StateStore(home)
        store.update(lambda state: state.update(last_sent_ms=1_800_000_000_000))
        self.assertEqual(sorted(p.name for p in home.iterdir()), ["guild-sharing-state.json", "guild-sharing.lock"])


if __name__ == "__main__":
    unittest.main()
