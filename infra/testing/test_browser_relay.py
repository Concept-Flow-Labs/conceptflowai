"""Offline stdio/socketpair and ownership tests: no Docker or TCP listeners."""

import json
import os
import selectors
import socket
import subprocess
import sys
import threading
import time
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import browser_fixture as fixture
import browser_host_relay as host
from browser_tcp_relay import pump

IDENTIFIER = "a" * 32
CONTAINER = "b" * 64
NAMESPACE = "c" * 64


def configuration():
    return {
        "docker_binary": "/usr/local/bin/docker",
        "docker_host": "unix:///fixture.sock",
        "container_id": CONTAINER,
        "namespace_owner_id": NAMESPACE,
        "image_id": "sha256:" + "d" * 64,
        "helper_sha256": host.HELPER_SHA256,
    }


def inspection():
    return {
        "Id": CONTAINER,
        "Image": "sha256:" + "d" * 64,
        "Name": f"/cfa-browser-{IDENTIFIER}-relay",
        "Config": {"Labels": {host.LABEL: IDENTIFIER, host.LABEL + ".role": "relay"}},
        "HostConfig": {
            "NetworkMode": "container:" + NAMESPACE,
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
        },
        "State": {"Running": True},
        "Mounts": [],
    }


class RelaySafetyTests(unittest.TestCase):
    def test_container_backend_eof_closes_real_stdout_and_preserves_reverse_drain(self):
        stream, backend = socket.socketpair()
        program = """
import functools, socket, sys
import browser_tcp_relay as relay
descriptor = int(sys.argv[1])
identifier = sys.argv[2]
relay.socket.create_connection = lambda *args, **kwargs: socket.socket(fileno=descriptor)
relay.pump = functools.partial(relay.pump, idle_seconds=3, lifetime_seconds=5)
sys.argv = ['relay', '--port', '5432', '--run-id', identifier]
raise SystemExit(relay.main())
"""
        process = subprocess.Popen(
            [sys.executable, "-B", "-u", "-c", program, str(stream.fileno()), IDENTIFIER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            pass_fds=(stream.fileno(),),
            env={
                "PATH": os.defpath,
                "PYTHONPATH": str(Path(__file__).parent.resolve()),
                "CFA_BROWSER_FIXTURE_ID": IDENTIFIER,
            },
        )
        stream.close()
        try:
            assert process.stdout is not None and process.stdin is not None
            backend.settimeout(2)
            backend.shutdown(socket.SHUT_WR)
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                self.assertTrue(selector.select(2), "Backend EOF must precede child idle expiry")
            self.assertEqual(process.stdout.read(1), b"")
            self.assertIsNone(process.poll())
            process.stdin.write(b"reverse direction remains open")
            process.stdin.flush()
            self.assertEqual(backend.recv(1024), b"reverse direction remains open")
            process.stdin.close()
            self.assertEqual(backend.recv(1024), b"")
            self.assertEqual(process.wait(timeout=2), 0)
        finally:
            backend.close()
            if process.poll() is None:
                process.kill()
                process.wait(timeout=2)
            for pipe in (process.stdin, process.stdout):
                if pipe is not None:
                    pipe.close()

    def test_forward_cleanup_releases_capacity_even_when_kill_wait_times_out(self):
        listeners = {name: Mock() for name in host.TARGET_PORTS}
        client = Mock()
        listeners["postgres"].accept.return_value = (client, ("127.0.0.1", 40000))
        key = SimpleNamespace(fileobj=listeners["postgres"], data="postgres")
        selector = Mock()
        selector.select.return_value = [(key, selectors.EVENT_READ)]
        selector_context = Mock()
        selector_context.__enter__ = Mock(return_value=selector)
        selector_context.__exit__ = Mock(return_value=False)
        executor, slots, process = Mock(), Mock(), Mock()
        slots.acquire.return_value = True
        process.poll.return_value = None
        process.wait.side_effect = subprocess.TimeoutExpired("owned-fixture-exec", 3)
        with (
            patch.object(host, "validate_listeners"),
            patch.object(host, "connection_command", return_value=(["owned-fixture-exec"], {})),
            patch.object(host.threading, "BoundedSemaphore", return_value=slots),
            patch.object(host, "ThreadPoolExecutor", return_value=executor),
            patch.object(host.selectors, "DefaultSelector", return_value=selector_context),
            patch.object(host.time, "monotonic", side_effect=[0, 0, host.MAX_LIFETIME_SECONDS + 1]),
        ):
            host.run_host_relay(configuration(), IDENTIFIER, listeners, Mock())
        forward = executor.submit.call_args.args[0]
        with (
            patch.object(host, "connection_command", return_value=(["owned-fixture-exec"], {})),
            patch.object(host.subprocess, "Popen", return_value=process),
            patch.object(host, "pump", return_value=False),
            self.assertRaises(subprocess.TimeoutExpired),
        ):
            forward(client, 5432)
        client.close.assert_called_once()
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.call_count, 2)
        process.stdin.close.assert_called_once()
        process.stdout.close.assert_called_once()
        slots.release.assert_called_once()

    def test_python_launcher_normalization_keeps_start_argv_and_foreign_executable_fences(self):
        arguments = f"{fixture.SCRIPT} _child --run-id {IDENTIFIER} --role relay"
        timestamp = "Thu Nov 19 11:22:11 2026"
        original = f"{timestamp}     {fixture.sys.executable} {arguments}"
        canonical = fixture.canonical_process_identity(original)
        base = str(Path(getattr(fixture.sys, "_base_executable", fixture.sys.executable)).resolve())
        self.assertEqual(
            fixture.canonical_process_identity(f"{timestamp} {base} {arguments}"), canonical
        )
        for changed in (
            f"Fri Nov 20 11:22:11 2026 {base} {arguments}",
            f"{timestamp} /foreign/python {arguments}",
            f"{timestamp} {base} {arguments} --unexpected",
            f"{timestamp} {base} {arguments.replace(IDENTIFIER, 'f' * 32)}",
        ):
            self.assertNotEqual(fixture.canonical_process_identity(changed), canonical)

    def test_bound_loopback_streams_are_relistened_without_nonportable_acceptconn_query(self):
        def socket_option(level, option):
            self.assertEqual(level, socket.SOL_SOCKET)
            if option != socket.SO_TYPE:
                raise OSError(42, "unsupported")
            return socket.SOCK_STREAM

        listeners = {name: Mock(family=socket.AF_INET) for name in host.TARGET_PORTS}
        for index, listener in enumerate(listeners.values()):
            listener.getsockname.return_value = ("127.0.0.1", 40000 + index)
            listener.getsockopt.side_effect = socket_option
        host.validate_listeners(listeners)
        for listener in listeners.values():
            listener.getsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_TYPE)
            listener.listen.assert_called_once_with(host.MAX_CONNECTIONS)
        for update in ("address", "family", "type", "listen"):
            listener = Mock(family=socket.AF_INET)
            listener.getsockname.return_value = ("127.0.0.1", 40000)
            listener.getsockopt.return_value = socket.SOCK_STREAM
            if update == "address":
                listener.getsockname.return_value = ("0.0.0.0", 40000)
            elif update == "family":
                listener.family = socket.AF_UNIX
            elif update == "type":
                listener.getsockopt.return_value = socket.SOCK_DGRAM
            else:
                listener.listen.side_effect = OSError(22, "invalid")
            with self.assertRaises(host.RelayError):
                host.validate_listeners(dict.fromkeys(host.TARGET_PORTS, listener))

    def test_relay_failure_diagnostics_accept_only_fixed_codes(self):
        self.assertEqual(
            fixture.relay_failure_code(host.RelayError("BROWSER_RELAY_OWNERSHIP_INVALID")),
            "BROWSER_RELAY_OWNERSHIP_INVALID",
        )
        for error in (
            ValueError("private fixture contents"),
            host.RelayError("BROWSER_RELAY_FAILED: private fixture contents"),
            host.RelayError("postgresql://private:secret@127.0.0.1/fixture"),
        ):
            self.assertEqual(fixture.relay_failure_code(error), "BROWSER_RELAY_FAILED")
            self.assertNotIn("private", json.dumps(fixture.relay_failure_origin(error)))
        self.assertEqual(
            fixture.relay_failure_origin(PermissionError(1, "private path")),
            {"type": "PermissionError", "errno": 1},
        )

    def test_client_half_close_signals_backend_eof_and_drains_late_response(self):
        stream, client = socket.socketpair()
        reader, source = os.pipe()
        destination, writer = os.pipe()
        writer_pipe = os.fdopen(writer, "wb", buffering=0)
        requests = []
        responses = []

        def backend():
            value = bytearray()
            while data := os.read(destination, 1024):
                value.extend(data)
            requests.append(bytes(value))
            os.write(source, b"late backend reply")
            os.close(source)

        def caller():
            client.settimeout(2)
            client.sendall(b"half closed request")
            client.shutdown(socket.SHUT_WR)
            value = bytearray()
            while data := client.recv(1024):
                value.extend(data)
            responses.append(bytes(value))

        backend_thread = threading.Thread(target=backend)
        client_thread = threading.Thread(target=caller)
        try:
            backend_thread.start()
            client_thread.start()
            close = Mock(wraps=writer_pipe.close)
            self.assertTrue(
                pump(stream, reader, writer, idle_seconds=1, lifetime_seconds=2, close_writer=close)
            )
            backend_thread.join(timeout=2)
            client_thread.join(timeout=2)
            self.assertFalse(backend_thread.is_alive())
            self.assertFalse(client_thread.is_alive())
            self.assertEqual(requests, [b"half closed request"])
            self.assertEqual(responses, [b"late backend reply"])
            close.assert_called_once()
            self.assertTrue(writer_pipe.closed)
            replacement_reader, replacement_writer = os.pipe()
            try:
                writer_pipe.close()  # caller cleanup is idempotent even after descriptor reuse
                os.write(replacement_writer, b"safe")
                self.assertEqual(os.read(replacement_reader, 4), b"safe")
            finally:
                os.close(replacement_reader)
                os.close(replacement_writer)
        finally:
            stream.close()
            client.close()
            writer_pipe.close()
            os.close(reader)
            os.close(destination)

    def test_every_connection_requires_exact_owned_id_namespace_and_private_container(self):
        result = Mock(returncode=0, stdout=json.dumps([inspection()]).encode())
        with patch.object(host.subprocess, "run", return_value=result) as inspect:
            command, environment = host.connection_command(configuration(), IDENTIFIER, 5432)
        self.assertEqual(inspect.call_args.args[0][-1], CONTAINER)
        self.assertEqual(environment, {"PATH": os.defpath, "DOCKER_HOST": "unix:///fixture.sock"})
        self.assertEqual(
            command[:4], ["/usr/local/bin/docker", "container", "exec", "--interactive"]
        )
        self.assertIn(CONTAINER, command)
        self.assertIn(host.HELPER_SOURCE, command)
        self.assertNotIn("--privileged", command)
        for mutate in (
            lambda doc: doc.update(Id="e" * 64),
            lambda doc: doc.update(Name="/unrelated"),
            lambda doc: doc["Config"]["Labels"].update({host.LABEL: "f" * 32}),
            lambda doc: doc["HostConfig"].update(NetworkMode="bridge"),
            lambda doc: doc["HostConfig"].update(PortBindings={"9000/tcp": []}),
            lambda doc: doc["HostConfig"].update(ReadonlyRootfs=False),
            lambda doc: doc["HostConfig"].update(CapDrop=[]),
            lambda doc: doc.update(Mounts=[{"Type": "bind", "Source": "/project"}]),
        ):
            document = deepcopy(inspection())
            mutate(document)
            with (
                patch.object(
                    host.subprocess,
                    "run",
                    return_value=Mock(returncode=0, stdout=json.dumps([document]).encode()),
                ),
                self.assertRaises(host.RelayError),
            ):
                host.connection_command(configuration(), IDENTIFIER, 5432)

    def test_foreign_ports_ids_daemons_and_helper_drift_fail_before_docker_exec(self):
        with patch.object(host.subprocess, "run", side_effect=AssertionError("must stay offline")):
            for port in (22, 8000, 8081, 55432):
                with self.assertRaises(host.RelayError):
                    host.connection_command(configuration(), IDENTIFIER, port)
            for update in (
                {"docker_host": "ssh://remote"},
                {"container_id": "development"},
                {"helper_sha256": "f" * 64},
            ):
                with self.assertRaises(host.RelayError):
                    host.connection_command(configuration() | update, IDENTIFIER, 9000)

    def test_binary_payloads_and_half_close_round_trip_without_logging(self):
        stream, peer = socket.socketpair()
        reader, source = os.pipe()
        destination, writer = os.pipe()
        request = b"\x00fixture\xffrequest\r\n"
        response = b"\x00fixture\xfeanswer\r\n"
        received = []

        def backend():
            peer.settimeout(2)
            data = bytearray()
            while value := peer.recv(1024):
                data.extend(value)
            received.append(bytes(data))
            peer.sendall(response)
            peer.close()

        thread = threading.Thread(target=backend)
        try:
            os.write(source, request)
            os.close(source)
            source = -1
            thread.start()
            self.assertTrue(pump(stream, reader, writer, idle_seconds=1, lifetime_seconds=2))
            self.assertEqual(os.read(destination, 1024), response)
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(received, [request])
        finally:
            stream.close()
            peer.close()
            for descriptor in (reader, source, destination, writer):
                if descriptor >= 0:
                    os.close(descriptor)

    def test_idle_byte_and_cancellation_limits_close_the_transport(self):
        for mode in ("idle", "bytes", "cancel"):
            stream, peer = socket.socketpair()
            reader, source = os.pipe()
            destination, writer = os.pipe()
            try:
                if mode == "bytes":
                    os.write(source, b"over-limit")
                before = time.monotonic()
                self.assertFalse(
                    pump(
                        stream,
                        reader,
                        writer,
                        idle_seconds=0.02,
                        lifetime_seconds=0.05,
                        max_bytes=1,
                        should_stop=(lambda: True) if mode == "cancel" else None,
                    )
                )
                self.assertLess(time.monotonic() - before, 1)
            finally:
                stream.close()
                peer.close()
                for descriptor in (reader, source, destination, writer):
                    os.close(descriptor)

    def test_api_reservations_are_held_for_both_loopbacks_and_only_handed_to_api(self):
        ipv4, ipv6 = Mock(), Mock()
        ipv4.fileno.return_value = 3
        ipv6.fileno.return_value = 4
        with patch.object(fixture.socket, "socket", side_effect=[ipv4, ipv6]):
            listeners = fixture.reserve_api_listeners()
        ipv4.bind.assert_called_once_with(("127.0.0.1", 8000))
        ipv6.bind.assert_called_once_with(("::1", 8000))
        ipv4.close.assert_not_called()
        ipv6.close.assert_not_called()
        with (
            patch.object(fixture.subprocess, "Popen", return_value=Mock(pid=123)) as process,
            patch.object(fixture, "process_identity", return_value="owned"),
        ):
            fixture.start_process("api", IDENTIFIER, Path("/private/fixture"), listeners)
            self.assertEqual(process.call_args.kwargs["pass_fds"], (3, 4))
            fixture.start_process("artifact", IDENTIFIER, Path("/private/fixture"), listeners)
            self.assertEqual(process.call_args.kwargs["pass_fds"], ())
        with patch.object(fixture.socket, "socket", side_effect=[ipv4, ipv6]):
            ipv6.bind.side_effect = OSError("fixture IPv6 collision")
            with self.assertRaises(fixture.FixtureError):
                fixture.reserve_api_listeners()
        ipv4.close.assert_called_once()
        ipv6.close.assert_called_once()

    def test_default_dependencies_create_no_bridge_or_docker_publication(self):
        docker = Mock()
        docker.network.side_effect = AssertionError("no bridge")
        docker.container.side_effect = AssertionError("no publish")
        docker.volume.side_effect = lambda role: fixture.Resource(
            "volume", f"cfa-browser-{IDENTIFIER}-{role}", role
        )
        docker.private_container.side_effect = lambda role, *args, **kwargs: fixture.Resource(
            "container", f"cfa-browser-{IDENTIFIER}-{role}", role
        )
        docker.require_owned.return_value = {"Id": NAMESPACE}
        with patch.object(fixture.isolated, "wait_ready"):
            _, _, ports = fixture.create_dependencies(
                docker,
                {name: name for name in ("postgres", "redis", "silo")},
                Path("/private/fixture"),
                "relay",
            )
        self.assertEqual(ports, {})
        calls = docker.private_container.call_args_list
        self.assertEqual([call.args[0] for call in calls], ["postgres", "redis", "silo"])
        self.assertEqual(
            [call.args[2] for call in calls],
            ["none", "container:" + NAMESPACE, "container:" + NAMESPACE],
        )
        self.assertIn("56379", " ".join(calls[1].args[-1]))
        self.assertNotIn("0.0.0.0", json.dumps([call.args[-1] for call in calls]))


if __name__ == "__main__":
    unittest.main()
