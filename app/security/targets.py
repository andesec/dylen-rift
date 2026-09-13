"""Static target extraction from shell commands.

ScopeGate must see every network destination before a command runs. This module
splits a command into pipelines/sequences, identifies the tool in each
sub-command, and extracts URLs, hosts, IPs, and CIDRs.

Commands whose destination cannot be proven statically (command substitution,
variables in a target position, ``eval``, ``bash -c``, interpreters) are
reported as opaque so the gate can deny them by default.
"""

from __future__ import annotations

import ipaddress
import re
import shlex
from dataclasses import dataclass, field

# Tools whose arguments carry the network destination.
NETWORK_TOOLS = {
    "curl",
    "wget",
    "httpie",
    "http",
    "https",
    "nmap",
    "nc",
    "ncat",
    "netcat",
    "dig",
    "host",
    "nslookup",
    "whois",
    "openssl",
    "ffuf",
    "feroxbuster",
    "gobuster",
    "dirb",
    "wfuzz",
    "nuclei",
    "sqlmap",
    "ping",
    "ping6",
    "traceroute",
    "tracepath",
    "ssh",
    "scp",
    "sftp",
    "ftp",
    "telnet",
    "masscan",
    "nikto",
    "wpscan",
    "smbclient",
    "smbmap",
    "hydra",
    "sslscan",
    "testssl",
    "dnsrecon",
    "dnsenum",
    "amass",
    "whatweb",
}

# Interpreters can reach the network but the destination is not statically visible.
INTERPRETERS = {"python", "python3", "python2", "perl", "node", "php", "ruby", "lua", "irb", "pwsh", "powershell"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "csh", "tcsh"}
CONTROL_OPERATORS = {"|", "||", "&&", ";", "&"}

_URL_SEARCH = re.compile(r"[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s'\"()]+")
_IPV4 = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
_IPV6 = re.compile(r"^[0-9A-Fa-f:]+:[0-9A-Fa-f:]+$")
_HOST = re.compile(r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+$")
_BARE_HOSTS = {"localhost"}


@dataclass
class TargetAnalysis:
    """Result of statically analyzing one shell command."""

    targets: list[str] = field(default_factory=list)
    is_network: bool = False
    tool: str | None = None
    opaque_reason: str | None = None

    @property
    def is_opaque(self) -> bool:
        """Return True when the destination cannot be proven statically."""
        return self.opaque_reason is not None


def primary_tool(command: str) -> str | None:
    """Return the first sub-command's tool basename, for permission rules."""
    commands = _split_commands(command)
    if not commands or not commands[0]:
        return None
    return _basename(commands[0][0])


def analyze_command(command: str) -> TargetAnalysis:
    """Analyze a command for network targets and opaque destination constructs."""
    analysis = TargetAnalysis()
    if not command or not command.strip():
        return analysis

    # Shell substitutions hide the destination from static analysis.
    if _has_opaque_construct(command):
        analysis.opaque_reason = "destination cannot be resolved statically (command substitution or variable)"
        return analysis

    commands = _split_commands(command)
    for tokens in commands:
        if not tokens:
            continue
        tool = _basename(tokens[0])
        analysis.tool = analysis.tool or tool

        if tool == "eval":
            analysis.opaque_reason = "'eval' can build a destination at runtime"
            return analysis
        if tool in INTERPRETERS:
            analysis.opaque_reason = f"interpreter '{tool}' can reach the network without a static destination"
            return analysis
        if tool in SHELLS and _has_flag(tokens, "-c"):
            analysis.opaque_reason = f"shell '{tool} -c' can reach the network without a static destination"
            return analysis

        if _has_wildcard_redirect(tokens):
            analysis.opaque_reason = "wildcard redirect can move data to an unknown path"
            return analysis

        if tool in NETWORK_TOOLS:
            analysis.is_network = True
            if any("$" in token for token in tokens[1:]):
                analysis.opaque_reason = "variable in a network command argument prevents static resolution"
                return analysis
            for token in tokens[1:]:
                analysis.targets.extend(_extract_from_token(token))

    # De-duplicate while preserving order.
    analysis.targets = list(dict.fromkeys(analysis.targets))
    return analysis


def classify_target(token: str) -> str | None:
    """Classify a single token as url/cidr/ip/domain, or None."""
    value = _strip_host_port(token)
    if _URL_SEARCH.search(token):
        return "url"
    if "/" in value:
        try:
            ipaddress.ip_network(value, strict=False)
            return "cidr"
        except ValueError:
            return None
    if _IPV4.match(value) or (_IPV6.match(value) and ":" in value):
        try:
            ipaddress.ip_address(value)
            return "ip"
        except ValueError:
            return None
    if value.lower() in _BARE_HOSTS or _HOST.match(value):
        return "domain"
    return None


def _extract_from_token(token: str) -> list[str]:
    """Extract one or more targets from a single shell token."""
    found: list[str] = []
    match = _URL_SEARCH.search(token)
    if match:
        found.append(match.group(0))
        return found
    if token.startswith("-"):
        # Option value form: --url=http://host, -H=host, etc.
        _, _, value = token.partition("=")
        if value and value != token:
            return _extract_from_token(value)
        return found
    if classify_target(token):
        found.append(token)
    return found


def _split_commands(command: str) -> list[list[str]]:
    """Split a command into sub-commands on pipeline/sequence operators."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars="|&;")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return [command.split()]

    commands: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token in CONTROL_OPERATORS:
            if current:
                commands.append(current)
                current = []
            continue
        current.append(token)
    if current:
        commands.append(current)
    return commands


def _has_opaque_construct(command: str) -> bool:
    """Detect substitution forms that hide the destination from the parser."""
    return bool(re.search(r"\$\(|`|\$\{|<\(", command))


def _has_flag(tokens: list[str], flag: str) -> bool:
    """Return True when a combined short-flag token contains the given flag."""
    for token in tokens:
        if token.startswith("-") and not token.startswith("--") and flag.lstrip("-") in token[1:]:
            return True
    return False


def _has_wildcard_redirect(tokens: list[str]) -> bool:
    """Return True when a redirect targets a glob path."""
    for index, token in enumerate(tokens):
        if token in {">", ">>"} and index + 1 < len(tokens) and "*" in tokens[index + 1]:
            return True
    return False


def strip_host_port(token: str) -> str:
    """Remove a host:port suffix, handling bracketed IPv6."""
    if token.startswith("["):
        end = token.find("]")
        if end != -1:
            return token[1:end]
    if token.count(":") == 1:
        host, _, port = token.partition(":")
        if port.isdigit():
            return host
    return token


_strip_host_port = strip_host_port


def _basename(token: str) -> str:
    """Return the command name without any directory prefix."""
    return token.rsplit("/", 1)[-1].lower()
