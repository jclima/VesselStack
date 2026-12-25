from __future__ import annotations

import json
import socket
from pathlib import Path
import unittest
from unittest import mock

from common import port_probe

ROOT = Path("/opt/vesselstack")


def docker_line(ident="abc123", name="vesselstack-ais-catcher", image="ghcr.io/jvde-github/ais-catcher:v0.70",
                ports="0.0.0.0:8100->8100/tcp", state="running", project="vesselstack",
                service="ais-catcher", directory="/opt/vesselstack"):
    return json.dumps([ident, name, image, ports, state, project, service, directory])


def ss_line(host="0.0.0.0", port=8100, name="ais-catcher", pid=42):
    return f'LISTEN 0 128 {host}:{port} 0.0.0.0:* users:(("{name}",pid={pid},fd=3))'


class PortProbeTests(unittest.TestCase):
    def setUp(self):
        self.endpoint = {"service": "ais-catcher", "label": "AIS-catcher", "key": "AIS_WEB_PORT", "host": "0.0.0.0", "port": 8100}

    def lines(self, docker=(), ss=()):
        def fake(command):
            return list(docker if command[0] == "docker" else ss)
        return mock.patch.object(port_probe, "_lines", side_effect=fake)

    def test_current_managed_container_is_exempt_during_update(self):
        with self.lines(docker=[docker_line()]), mock.patch.object(port_probe, "_available", return_value=False):
            self.assertEqual(port_probe.inspect_ports([self.endpoint], ROOT), [])

    def test_foreign_container_with_same_service_is_duplicate(self):
        row = docker_line(ident="old", name="boat-ais", project="other-stack", directory="/srv/old")
        with self.lines(docker=[row]), mock.patch.object(port_probe, "_available", return_value=False):
            result = port_probe.inspect_ports([self.endpoint], ROOT)
        self.assertEqual(result[0]["kind"], "duplicate")
        self.assertIsNone(result[0]["suggested"])

    def test_same_image_on_a_different_port_is_duplicate(self):
        row = docker_line(ident="old", name="renamed", service="unrelated-name", ports="127.0.0.1:8101->8100/tcp", project="other", directory="/srv/old")
        with self.lines(docker=[row]), mock.patch.object(port_probe, "_available", return_value=True):
            result = port_probe.inspect_ports([self.endpoint], ROOT)
        self.assertEqual(result[0]["kind"], "duplicate")

    def test_unidentified_loopback_socket_blocks_wildcard(self):
        with socket.socket() as listener, self.lines():
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            endpoint = dict(self.endpoint, port=listener.getsockname()[1])
            result = port_probe.inspect_ports([endpoint], ROOT)
            self.assertEqual(result[0]["kind"], "unknown")
            self.assertIsNone(result[0]["suggested"])

    def kinds(self, docker=(), ss=(), available=True):
        with self.lines(docker=docker, ss=ss), mock.patch.object(port_probe, "_available", return_value=available):
            return [row["kind"] for row in port_probe.inspect_ports([self.endpoint], ROOT)]

    def test_other_copy_on_another_port_is_only_a_warning_with_own_container(self):
        foreign = docker_line(ident="foreign", directory="/srv/other", ports="0.0.0.0:8101->8100/tcp")
        for state in ("running", "exited"):
            own = docker_line(state=state, ports="0.0.0.0:8100->8100/tcp" if state == "running" else "")
            self.assertEqual(self.kinds(docker=[own, foreign]), ["copy"], state)
        with mock.patch.object(Path, "read_text", return_value="0::/system.slice/ais-old.service"):
            self.assertEqual(self.kinds(docker=[docker_line()], ss=[ss_line(port=8101)]), ["copy"])
        # A new installation keeps the refusal.
        self.assertEqual(self.kinds(docker=[foreign]), ["duplicate"])

    def test_other_copy_on_our_port_is_refused_even_with_own_container(self):
        foreign = docker_line(ident="foreign", directory="/srv/other", ports="0.0.0.0:8100->8100/tcp")
        self.assertEqual(self.kinds(docker=[docker_line(state="exited", ports=""), foreign], available=False), ["duplicate"])
        with mock.patch.object(Path, "read_text", return_value="0::/system.slice/ais-old.service"):
            self.assertEqual(self.kinds(docker=[docker_line()], ss=[ss_line()], available=False), ["duplicate"])

    def test_unidentified_listener_on_our_port_is_still_refused_beside_a_copy(self):
        own = docker_line(state="exited", ports="")
        foreign = docker_line(ident="foreign", directory="/srv/other", ports="")
        self.assertEqual(self.kinds(docker=[own, foreign], available=False), ["unknown"])

    def test_own_created_container_is_ignored(self):
        leftover = docker_line(ident="leftover", name="1a2b_vesselstack-ais-catcher", state="created", ports="")
        self.assertEqual(self.kinds(docker=[docker_line(), leftover]), [])
        # It does not count as proof that the service is installed either.
        foreign = docker_line(ident="foreign", directory="/srv/other", ports="")
        self.assertEqual(self.kinds(docker=[leftover, foreign]), ["duplicate"])
        # Somebody else's created container still counts.
        self.assertEqual(self.kinds(docker=[docker_line(ident="x", directory="/srv/other", state="created", ports="")]), ["duplicate"])

    def test_docker_only_tcp_publications_reserve_suggestions(self):
        row = docker_line(name="web", service="web", project="other", image="nginx",
                          ports="0.0.0.0:8100->80/tcp, 0.0.0.0:8101->81/tcp, 0.0.0.0:8102->82/udp")
        with self.lines(docker=[row]), mock.patch.object(port_probe, "_available", return_value=True):
            result = port_probe.inspect_ports([self.endpoint], ROOT)
        self.assertEqual(result[0]["suggested"], 8102)

    def test_host_network_container_is_identified_from_cgroup(self):
        ha = dict(self.endpoint, service="homeassistant", port=8123, key="")
        row = docker_line(ports="", ident="container-id", service="homeassistant",
                          name="vesselstack-homeassistant", image="homeassistant/home-assistant:latest")
        with self.lines(docker=[row], ss=[ss_line(port=8123, name="python3", pid=77)]), \
             mock.patch.object(Path, "read_text", return_value="0::/docker/container-id"), \
             mock.patch.object(port_probe, "_available", return_value=False):
            self.assertEqual(port_probe.inspect_ports([ha], ROOT), [])

    def test_native_signalk_migration_checks_working_directory(self):
        endpoint = dict(self.endpoint, service="signalk", port=3000, key="")
        with self.lines(ss=[ss_line(port=3000, name="node")]), \
             mock.patch.object(Path, "read_text", return_value="0::/system.slice/vesselstack-signalk.service"), \
             mock.patch.object(port_probe.os, "readlink", side_effect=[str(ROOT / "signalk-server"), "/srv/other"]):
            self.assertEqual(port_probe.inspect_ports([endpoint], ROOT), [])
            self.assertEqual(port_probe.inspect_ports([endpoint], ROOT)[0]["kind"], "duplicate")

    def test_native_ais_process_on_another_install_is_duplicate(self):
        with self.lines(ss=[ss_line(name="ais-catcher", pid=55)]), \
             mock.patch.object(Path, "read_text", return_value="0::/system.slice/ais-old.service"), \
             mock.patch.object(port_probe, "_available", return_value=False):
            result = port_probe.inspect_ports([self.endpoint], ROOT)
        self.assertEqual(result[0]["kind"], "duplicate")

    def test_boat_chat_and_control_panel_systemd_units_are_owned(self):
        endpoints = [dict(self.endpoint, service="boat-chat", label="Boat Chat", key="BOAT_CHAT_PORT", port=3001),
                     dict(self.endpoint, service="control-panel", label="Control Panel", key="CONTROL_PANEL_PORT", port=3002)]
        ss = [ss_line(port=3001, name="python", pid=11), ss_line(port=3002, name="python", pid=12)]
        with self.lines(ss=ss), mock.patch.object(Path, "read_text", side_effect=["0::/system.slice/vesselstack-chat.service", "0::/system.slice/vesselstack-control-panel.service"]), mock.patch.object(port_probe.os, "readlink", return_value="/opt/vesselstack"), mock.patch.object(port_probe, "_available", return_value=False):
            self.assertEqual(port_probe.inspect_ports(endpoints, ROOT), [])

    def test_unrelated_listener_gets_available_port_avoiding_reserved(self):
        ss = [ss_line(port=8100, name="nginx", pid=7)]
        def available(host, port):
            return port == 8102
        with self.lines(ss=ss), mock.patch.object(Path, "read_text", return_value="0::/system.slice/nginx.service"), mock.patch.object(port_probe, "_available", side_effect=available):
            result = port_probe.inspect_ports([self.endpoint, dict(self.endpoint, service="other", port=8101)], ROOT)
        self.assertEqual(result[0]["kind"], "busy")
        self.assertEqual(result[0]["suggested"], 8102)

    def test_unknown_python_listener_has_no_suggestion(self):
        with self.lines(ss=[ss_line(name="python3", pid=8)]), mock.patch.object(Path, "read_text", return_value="0::/system.slice/unknown.service"), mock.patch.object(port_probe, "_available", return_value=False):
            result = port_probe.inspect_ports([self.endpoint], ROOT)
        self.assertEqual(result[0]["kind"], "unknown")
        self.assertIsNone(result[0]["suggested"])

    def test_configured_fixed_port_has_no_suggestion(self):
        first = dict(self.endpoint, service="one", key="", port=8100)
        second = dict(self.endpoint, service="two", key="", port=8100)
        with self.lines(), mock.patch.object(port_probe, "_available", return_value=True):
            result = port_probe.inspect_ports([first, second], ROOT)
        self.assertEqual(result[0]["kind"], "configured")
        self.assertIsNone(result[0]["suggested"])

    def test_udp_ipv6_and_docker_proxy_without_publish_are_ignored(self):
        # ss is invoked with -t, so UDP is absent from its realistic output.
        # IPv6 loopback is intentionally ignored by the IPv4 probe.
        with self.lines(docker=[docker_line(ports="")], ss=['LISTEN 0 128 [::1]:8100 [::]:* users:(("nginx",pid=10,fd=3))']), mock.patch.object(port_probe, "_available", return_value=True):
            self.assertEqual(port_probe.inspect_ports([self.endpoint], ROOT), [])


if __name__ == "__main__":
    unittest.main()
