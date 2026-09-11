"""Destructive classifier: non-overridable deny set and ask tier."""

from __future__ import annotations

import pytest

from app.security.destructive import classify


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /",
        "sudo rm -rf / --no-preserve-root",
        "mkfs.ext4 /dev/sda1",
        "dd if=/dev/zero of=/dev/sda",
        "shutdown -h now",
        "reboot",
        "chmod -R 777 /",
    ],
)
def test_deny_set(command):
    assert classify(command).level == "deny"


def test_fork_bomb_denied():
    assert classify(":(){ :|:& };:").level == "deny"


@pytest.mark.parametrize(
    "command",
    [
        "rm notes.txt",
        "mv a b",
        "chmod 644 config",
        "kill -9 1234",
        "systemctl restart nginx",
        "pip install requests",
    ],
)
def test_ask_tier(command):
    assert classify(command).level == "ask"


@pytest.mark.parametrize("command", ["curl http://localhost:3000/", "nmap -sV 10.0.0.1", "echo hi"])
def test_safe_commands(command):
    assert classify(command).level == "safe"
