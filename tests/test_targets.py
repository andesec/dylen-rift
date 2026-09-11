"""Static target extraction and opaque-command detection tests."""

from __future__ import annotations

from app.security.targets import analyze_command, primary_tool


def test_extracts_url_from_curl():
    analysis = analyze_command("curl -s -X POST http://localhost:3000/rest/user/login -d '{}'")
    assert "http://localhost:3000/rest/user/login" in analysis.targets
    assert analysis.is_network


def test_extracts_host_and_cidr():
    assert "example.com" in analyze_command("dig example.com").targets
    assert "10.0.0.0/24" in analyze_command("nmap -sV 10.0.0.0/24").targets
    assert "10.0.0.5" in analyze_command("ping -c 1 10.0.0.5").targets


def test_local_command_is_not_network():
    analysis = analyze_command("echo hello && ls -la")
    assert not analysis.is_network
    assert analysis.targets == []


def test_command_substitution_is_opaque():
    assert analyze_command("curl http://$(cat host.txt)/").is_opaque


def test_variable_in_target_is_opaque():
    assert analyze_command("curl http://$HOST/").is_opaque


def test_eval_is_opaque():
    assert analyze_command("eval 'curl http://example.com/'").is_opaque


def test_shell_dash_c_is_opaque():
    assert analyze_command("bash -c 'curl http://example.com/'").is_opaque


def test_interpreter_is_opaque():
    assert analyze_command("python3 -c 'import requests'").is_opaque


def test_primary_tool():
    assert primary_tool("curl -s http://x/ | grep y") == "curl"
    assert primary_tool("nmap 10.0.0.1") == "nmap"
