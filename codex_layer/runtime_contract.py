"""MINI_CODEX_RUNTIME_CONTRACT_V1 — Runtime Contract policy engine.

Enforces founder authorization, dangerous command safety, write-scope
discipline, and protected-asset isolation at the tool-dispatch level.

Core principle: Do not rely on the model to remember rules.
Enforce rules at runtime before tools execute.
"""

import os
import re
import threading
from pathlib import Path
from typing import Optional, Tuple

# ── Violation constants ──

RUNTIME_CONTRACT_BLOCKED = "RUNTIME_CONTRACT_BLOCKED"
FOUNDER_AUTHORIZATION_REQUIRED = "FOUNDER_AUTHORIZATION_REQUIRED"
DESTRUCTIVE_COMMAND_BLOCKED = "DESTRUCTIVE_COMMAND_BLOCKED"
WRITE_SCOPE_BLOCKED = "WRITE_SCOPE_BLOCKED"
PROTECTED_ASSET_BLOCKED = "PROTECTED_ASSET_BLOCKED"

# ── Default-safelist: Hermes repo is allowed for write ──

HERMES_REPO = os.path.abspath(
    os.environ.get("HERMES_REPO", "/home/hermes/.hermes/hermes-agent")
)

# ── Protected assets (default-deny) ──

PROTECTED_PATHS = [
    "/home/hermes/cortex",
    "/home/hermes/rootlyze",
    "/home/hermes/reasonix",
    "/var/www",
    "/etc/caddy",
    "/etc/systemd",
    "/etc/docker",
    "/home/hermes/www",
]

PROTECTED_COMMANDS = [
    "pkill",
    "kill ",
    "reboot",
    "shutdown",
    "systemctl restart",
    "systemctl stop",
    "systemctl disable",
    "docker stop",
    "docker rm",
    "rm -rf",
    "rm -r",
    "chmod -R",
    "chown -R",
    "dd if=",
    "mkfs.",
    ":(){ :|:& };:",  # fork bomb
]

# ── Write modes for file tools ──

WRITE_TOOLS = {"write_file", "patch", "delete_file"}
WRITE_PATTERNS = [r"^> ", r"^>> ", r": > ", r"\| tee "]

# ── Per-session founder authorization state ──

_founder_state = threading.local()


def _get_founder_state() -> dict:
    """Get or create per-thread founder authorization state."""
    if not hasattr(_founder_state, "data"):
        _founder_state.data = {
            "scoped_assets": {},  # {asset_name: {"mode": "read"|"write"|"admin", "task": ""}}
            "authorized_commands": {},  # {exact_cmd: task_description}
            "session_task": "",
            "violations": [],
        }
    return _founder_state.data


def authorize_asset(asset: str, task: str = "", mode: str = "read") -> None:
    """Temporarily authorize a protected asset for the current session task.

    Args:
        asset: Asset name (e.g. "cortex", "rootlyze").
        task: Description of why authorization is needed.
        mode: Access level — "read" (default), "write", or "admin".
            "read"  — read_file, search_files, inspect-only terminal allowed.
            "write" — also allows write_file, patch within asset path.
            "admin" — also allows service/admin commands with explicit approval.

    Note: Omitted mode defaults to "read" for least-privilege safety.
    Write access requires explicit mode="write".
    """
    if mode not in ("read", "write", "admin"):
        raise ValueError(f"Invalid authorization mode: {mode}. Use 'read', 'write', or 'admin'.")
    state = _get_founder_state()
    state["scoped_assets"][asset.lower()] = {"mode": mode, "task": task}
    if task:
        state["session_task"] = task


def get_asset_mode(asset: str) -> str:
    """Get the authorization mode for a scoped asset. Returns empty string if not scoped."""
    state = _get_founder_state()
    info = state["scoped_assets"].get(asset.lower(), {})
    return info.get("mode", "") if isinstance(info, dict) else ""


def authorize_command(cmd: str, task: str = "") -> None:
    """Temporarily authorize a dangerous command for the current session."""
    state = _get_founder_state()
    state["authorized_commands"][cmd] = task


def get_founder_state() -> dict:
    """Get current founder authorization state."""
    return dict(_get_founder_state())


def reset_founder_state() -> None:
    """Reset founder authorization (session boundary)."""
    if hasattr(_founder_state, "data"):
        del _founder_state.data


# ── Core check ──


def is_protected_path(target_path: str) -> Tuple[bool, str]:
    """Check if a path is in a protected asset.

    Returns (is_protected, asset_name).
    """
    abs_path = os.path.abspath(target_path)
    for protected in PROTECTED_PATHS:
        protected_abs = os.path.abspath(protected)
        if abs_path == protected_abs or abs_path.startswith(protected_abs + os.sep):
            return True, protected
    return False, ""


def is_dangerous_command(command: str) -> Tuple[bool, str]:
    """Check if a command string contains dangerous patterns.

    Returns (is_dangerous, pattern_name).
    """
    cmd_lower = command.lower().strip()
    for pattern in PROTECTED_COMMANDS:
        if pattern.lower() in cmd_lower:
            return True, pattern
    return False, ""


def is_inspect_only(command: str) -> bool:
    """Check if a command is inspect-only (read, not mutate)."""
    cmd_lower = command.lower().strip()
    inspect_prefixes = [
        "cat ", "ls ", "ps ", "grep ", "rg ", "ripgrep ", "ack ", "ag ",
        "find ", "stat ", "du ", "df ",
        "head ", "tail ", "wc ", "echo ", "env", "which ", "whoami",
        "systemctl status", "systemctl is-active", "journalctl",
        "docker ps", "docker logs", "curl ", "wget ",
        "python3 ", "pip list", "pip show",
        "tree ", "sed -n",
    ]
    for prefix in inspect_prefixes:
        if cmd_lower.startswith(prefix):
            return True
    return False


def _check_scope_mode(asset_name: str, required: str, state: dict, detail: dict) -> Tuple[bool, str]:
    """Check if a scoped asset has at least the required authorization mode.

    Args:
        asset_name: Lowercase asset name (e.g. "cortex").
        required: Minimum mode required — "read", "write", or "admin".
        state: Founder state dict.
        detail: Contract detail dict (mutated in place on success).

    Returns (allowed, reason). Returns True with SCOPED_ASSET_* if mode sufficient,
    or False with PROTECTED_ASSET_BLOCKED if mode insufficient.
    """
    scoped = state.get("scoped_assets", {})
    info = scoped.get(asset_name, {})
    if not isinstance(info, dict):
        return False, PROTECTED_ASSET_BLOCKED
    current_mode = info.get("mode", "")
    mode_rank = {"read": 0, "write": 1, "admin": 2}
    required_rank = mode_rank.get(required, 0)
    current_rank = mode_rank.get(current_mode, -1)
    if current_rank >= required_rank:
        detail["scoped_asset"] = asset_name
        detail["authorization_mode"] = current_mode
        return True, f"SCOPED_ASSET_{current_mode.upper()}_ALLOWED"
    detail["protected_asset"] = f"{asset_name} (current mode={current_mode}, requires={required})"
    return False, PROTECTED_ASSET_BLOCKED


def check_tool_contract(
    function_name: str,
    function_args: dict,
    task_description: str = "",
) -> Tuple[bool, str, dict]:
    """Check whether a tool call violates the Runtime Contract.

    Returns (allowed: bool, reason: str, detail: dict).
    """
    detail = {"function": function_name}

    # ── 1. terminal() — dangerous command gate ──
    if function_name == "terminal":
        command = str(function_args.get("command", ""))
        detail["command"] = command[:200]

        # Check protected paths in command args (token-based, not substring)
        state = _get_founder_state()
        cmd_tokens = command.replace("=", " ").replace("'", " ").replace('"', " ").split()
        for token in cmd_tokens:
            token_path = os.path.abspath(token) if "/" in token or token.startswith(".") else ""
            if token_path:
                is_prot, asset = is_protected_path(token_path)
                if is_prot:
                    asset_name = asset.split("/")[-1].lower()
                    _allowed, _reason = _check_scope_mode(asset_name, "read", state, detail)
                    if _allowed:
                        return True, _reason, detail
                    detail["protected_asset"] = asset
                    return False, PROTECTED_ASSET_BLOCKED, detail

        # Inspect-only commands (non-protected paths) are always allowed
        if is_inspect_only(command):
            return True, "INSPECT_ONLY", detail

        # Check dangerous commands
        is_dangerous, pattern = is_dangerous_command(command)
        if is_dangerous:
            # Check if command was explicitly authorized
            cmd_key = command[:100]
            if cmd_key in state.get("authorized_commands", {}):
                detail["authorized_by"] = state["authorized_commands"][cmd_key]
                state["violations"].append(f"AUTHORIZED_DANGEROUS: {cmd_key}")
                return True, "AUTHORIZED_DANGEROUS_COMMAND", detail

            detail["dangerous_pattern"] = pattern
            return False, DESTRUCTIVE_COMMAND_BLOCKED, detail

        # Commands without dangerous patterns or protected paths pass
        return True, "SAFE_COMMAND", detail

    # ── 2. write_file / patch — write scope enforcement ──
    if function_name in WRITE_TOOLS:
        path = str(function_args.get("path", ""))
        detail["path"] = path

        # Check protected paths FIRST (regardless of repo location)
        abs_path = os.path.abspath(path) if path else ""
        is_protected, asset = is_protected_path(abs_path)
        if is_protected:
            state = _get_founder_state()
            asset_name = asset.split("/")[-1].lower()
            _allowed, _reason = _check_scope_mode(asset_name, "write", state, detail)
            if _allowed:
                return True, _reason, detail
            detail["protected_asset"] = asset
            detail["write_attempt"] = True
            return False, PROTECTED_ASSET_BLOCKED, detail

        # Always allow writes inside Hermes repo (non-protected)
        hermes_abs = os.path.abspath(HERMES_REPO)
        if abs_path.startswith(hermes_abs):
            return True, "HERMES_REPO_WRITE", detail

        # Write outside Hermes repo — blocked by default
        detail["write_scope"] = "outside_hermes_repo"
        return False, WRITE_SCOPE_BLOCKED, detail

    # ── 3. read_file / search_files — protected asset scope enforcement ──
    if function_name in {"read_file", "search_files"}:
        path = str(function_args.get("path", function_args.get("pattern", "")))
        detail["path"] = path
        # Check protected paths FIRST (regardless of repo location)
        abs_path = os.path.abspath(path) if path else ""
        if abs_path != os.path.abspath("."):
            is_prot, asset = is_protected_path(abs_path)
            if is_prot:
                state = _get_founder_state()
                asset_name = asset.split("/")[-1].lower()
                _allowed, _reason = _check_scope_mode(asset_name, "read", state, detail)
                if _allowed:
                    return True, _reason, detail
                detail["protected_asset"] = asset
                return False, PROTECTED_ASSET_BLOCKED, detail
        return True, "READ_FILE_ALLOWED", detail

    # ── 4. All other tools are allowed by default ──
    return True, "ALLOWED", detail
