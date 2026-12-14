"""Export sessions with YAML front matter for indexing."""

import json
import os
import re
import stat
import sys
import tempfile
from contextlib import closing, suppress
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Any, Iterator, Optional, TextIO, Union

from claude_code_tools.codex_rollout_header import (
    header_fields, owning_header, rollout_header_id,
)
from claude_code_tools.codex_history_chain import (
    CodexHistory,
    iter_codex_history_lines,
    resolve_codex_history,
)

def _nonempty_str(value: Any) -> bool:
    """Check whether a metadata value is a usable non-empty string.

    Session files are untrusted input: a field that should hold a
    string may carry any JSON shape (``{}``, ``[]``, numbers, null).
    Only non-empty strings are accepted; everything else is ignored
    so extraction never crashes on a hostile shape (e.g. ``Path()``
    raising ``TypeError`` on a truthy non-path value).

    Args:
        value: Raw value extracted from a session line.

    Returns:
        True if the value is a non-empty ``str``.
    """
    return isinstance(value, str) and bool(value.strip())


# Claude-internal wrapper tags (local command execution wrappers,
# caveat banners, background-task completion notifications) recorded
# as plain type=user lines that were not typed by the user. This is
# the single shared source of truth for Claude wrapper-tag knowledge:
# the claude -> codex porter (port_claude_noise) consumes it too, so
# the two classifiers can never diverge.
CLAUDE_INTERNAL_WRAPPER_TAGS = frozenset(
    {
        "command-name",
        "command-message",
        "command-args",
        "command-contents",
        "local-command-caveat",
        "local-command-stdout",
        "local-command-stderr",
        "bash-input",
        "bash-stdout",
        "bash-stderr",
        "bash-notification",
        "task-notification",
    }
)

# Codex system tags (environment/context injection).
CODEX_INTERNAL_WRAPPER_TAGS = frozenset(
    {
        "environment_context",
        "user_instructions",
        "user_shell_command",
        "recommended_plugins",
        "skills_instructions",
        "apps_instructions",
        "plugins_instructions",
        "multi_agent_mode",
        "turn_aborted",
    }
)

# Known system-injected XML tags that appear at the start of messages.
# Using a whitelist of specific tags avoids filtering legitimate user
# messages that start with HTML/XML like <div> or <svg>.
NON_GENUINE_XML_TAGS = CLAUDE_INTERNAL_WRAPPER_TAGS | (
    CODEX_INTERNAL_WRAPPER_TAGS
)

# Codex-internal wrapper prefixes: message text starting with one of
# these is system-injected noise, not genuine user input. Complements
# NON_GENUINE_XML_TAGS for wrappers whose tag names the whitelist regex
# cannot match (e.g. tags containing spaces, or non-XML markers like
# the injected AGENTS.md repository-instructions block).
CODEX_WRAPPER_TEXT_PREFIXES: tuple = (
    "<environment_context>",
    "<permissions instructions>",
    "<user_instructions>",
    "<turn_aborted>",
    "<user_shell_command>",
    "<recommended_plugins>",
    "<skills_instructions>",
    "<apps_instructions>",
    "<plugins_instructions>",
    "<multi_agent_mode>",
    # Two forms: the goal-context injection Codex re-injects as its
    # own user message every turn carries attributes
    # (<codex_internal_context source="goal">), so the attribute form
    # ends at the space; a bare closing form is matched exactly.
    # Never a bare "<codex_internal_context" prefix: that would also
    # swallow genuine text starting with a longer tag name.
    "<codex_internal_context ",
    "<codex_internal_context>",
    "# AGENTS.md instructions",
)

# Regex patterns for non-genuine user messages (system-injected content).
# Messages matching any of these patterns are filtered out when finding
# the first real user message. Used for both Claude and Codex sessions.
NON_GENUINE_MSG_PATTERNS = [
    re.compile(r"^Caveat:", re.IGNORECASE),  # Caveat warnings about local commands
    re.compile(r"^\s*\[SESSION LINEAGE\]", re.IGNORECASE),  # Session continuation context
]

# Lazy import yaml to allow module to load even if not installed
try:
    import yaml
    YAML_AVAILABLE = True
except ImportError:
    yaml = None  # type: ignore
    YAML_AVAILABLE = False


def _require_yaml():
    """Raise helpful error if pyyaml is not installed."""
    if not YAML_AVAILABLE:
        raise ImportError(
            "pyyaml is required for YAML front matter export.\n"
            "Install with: pip install pyyaml\n"
            "Or reinstall claude-code-tools: uv tool install claude-code-tools"
        )


def _truncate_text(text: str, max_length: int = 200) -> str:
    """Truncate text to max length, adding ellipsis if needed."""
    text = text.strip()
    # Replace newlines with spaces for single-line display
    text = " ".join(text.split())
    if len(text) <= max_length:
        return text
    return text[: max_length - 3] + "..."


def _get_last_line_timestamp(file_path: Path) -> Optional[str]:
    """
    Efficiently read the last line of a JSONL file and extract its timestamp.

    Reads a chunk from the end of file (O(1) seek + single read).

    Args:
        file_path: Path to the JSONL file

    Returns:
        ISO timestamp string if found, None otherwise
    """
    try:
        with open(file_path, 'rb') as f:
            # Seek to end to get file size
            f.seek(0, 2)
            file_size = f.tell()
            if file_size == 0:
                return None

            # Read last 16KB (should be plenty for a JSONL line).
            # The chunk may start mid-UTF-8-character, and the file
            # may contain malformed bytes: decode tolerantly.
            chunk_size = min(16384, file_size)
            f.seek(-chunk_size, 2)
            chunk = f.read().decode('utf-8', errors='replace')

            # Split by newlines and get last non-empty line
            lines = chunk.strip().split('\n')
            last_line = lines[-1] if lines else None
            if not last_line:
                return None

            # Parse JSON and extract timestamp (tolerate non-dict
            # JSONL records like null / [] / 1)
            data = json.loads(last_line)
            if not isinstance(data, dict):
                return None
            # Only a non-empty string is a usable timestamp: a
            # truthy object/array must not become metadata.modified.
            timestamp = data.get("timestamp")
            return timestamp if _nonempty_str(timestamp) else None

    except (OSError, IOError, ValueError, RecursionError):
        # ValueError covers json.JSONDecodeError and UnicodeDecodeError
        # plus non-decode failures like oversized integer literals;
        # RecursionError covers pathologically nested final records
        # (matching the tolerant main scan).
        return None


def _iter_session_lines(
    source: Union[Path, CodexHistory], agent: str
) -> Iterator[str]:
    """Yield a session's JSONL lines; a Codex session's whole chain.

    Raises:
        CodexHistoryChainError: If a paginated Codex chain is broken.
    """
    if agent == "codex":
        yield from iter_codex_history_lines(source)
        return
    with open(source, "r", encoding="utf-8", errors="replace") as f:
        yield from f


def _extract_claude_message_text(data: dict) -> Optional[str]:
    """
    Extract text content from a Claude session message.

    Args:
        data: Parsed JSON line from Claude session

    Returns:
        Extracted text or None if not a text message
    """
    message = data.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")

    if not content:
        return None

    # Handle string content
    if isinstance(content, str):
        return content.strip() if content.strip() else None

    # Handle list of content blocks
    if isinstance(content, list):
        for block in content:
            if isinstance(block, str) and block.strip():
                return block.strip()
            if isinstance(block, dict) and block.get("type") == "text":
                # Tolerate explicitly null / non-string text values.
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    return text.strip()

    return None


def _extract_codex_message_text(data: dict) -> Optional[str]:
    """
    Extract text content from a Codex session message.

    Text blocks are classified individually: for user messages, any
    block that is system-injected wrapper noise (environment context,
    permissions instructions, etc.) is dropped while genuine blocks
    are retained, so a wrapper block in any position neither hides
    genuine input nor leaks into the extracted text.

    Args:
        data: Parsed JSON line from Codex session

    Returns:
        Extracted (genuine) text or None if no genuine text remains
    """
    payload = data.get("payload")
    if not isinstance(payload, dict) or payload.get("type") != "message":
        return None

    content = payload.get("content", [])
    if not isinstance(content, list):
        return None

    is_user = payload.get("role") == "user"
    parts = []
    for block in content:
        if not isinstance(block, dict):
            continue
        block_type = block.get("type")
        # Both input_text and output_text have text field
        if block_type in ("input_text", "output_text"):
            text = block.get("text")
            if isinstance(text, str) and text.strip():
                stripped = text.strip()
                if is_user and _is_meta_text(stripped):
                    continue
                parts.append(stripped)

    if parts:
        return "\n".join(parts)
    return None


def _is_meta_text(text: str) -> bool:
    """
    Check if a piece of message text is system-injected meta content.

    Args:
        text: The text to classify (a whole message or single block)

    Returns:
        True if the text is meta/wrapper noise, not genuine input
    """
    # Check against regex patterns (Caveat, SESSION LINEAGE, etc.)
    for pattern in NON_GENUINE_MSG_PATTERNS:
        if pattern.search(text):
            return True

    # Check if the text starts with a known system-injected XML tag
    text_stripped = text.strip()
    match = re.match(r"^<([a-z][a-z0-9_-]*)>", text_stripped)
    if match and match.group(1) in NON_GENUINE_XML_TAGS:
        return True

    # Check Codex wrapper prefixes (covers tags with spaces that the
    # whitelist regex above cannot match).
    if text_stripped.startswith(CODEX_WRAPPER_TEXT_PREFIXES):
        return True

    return False


def _is_meta_user_message(data: dict, text: str) -> bool:
    """
    Check if a user message is a meta/system-injected message.

    These include local command injections that Claude Code records
    in the session file but aren't actual user queries.

    Args:
        data: The parsed JSON data for the message
        text: The extracted text content

    Returns:
        True if this is a meta message that should be skipped
    """
    # Check isMeta flag
    if data.get("isMeta") is True:
        return True

    return _is_meta_text(text)


def extract_first_last_messages(
    session_file: Union[Path, CodexHistory], agent: str
) -> tuple[
    Optional[dict[str, str]],
    Optional[dict[str, str]],
    Optional[dict[str, str]],
]:
    """
    Extract first/last messages and the first real user message from a session.

    Args:
        session_file: Path to session JSONL file (or a resolved Codex
            history; a Codex session's whole history chain is read)
        agent: Agent type ('claude' or 'codex')

    Returns:
        Tuple of (first_msg, last_msg, first_user_msg) where each is a dict
        with 'role' and 'content' keys, or None if not found.
        first_user_msg skips meta messages (local command injections).
    """
    first_msg: Optional[dict[str, str]] = None
    last_msg: Optional[dict[str, str]] = None
    first_user_msg: Optional[dict[str, str]] = None

    try:
        with closing(_iter_session_lines(session_file, agent)) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue

                try:
                    data = json.loads(line)
                except (ValueError, RecursionError):
                    # ValueError covers json.JSONDecodeError plus
                    # non-decode failures like oversized integers.
                    continue

                # Valid JSONL records like null / [] / 1 are not
                # session lines: skip them instead of crashing.
                if not isinstance(data, dict):
                    continue

                role: Optional[str] = None
                text: Optional[str] = None

                if agent == "claude":
                    msg_type = data.get("type")
                    if msg_type in ("user", "assistant"):
                        role = msg_type
                        text = _extract_claude_message_text(data)
                elif agent == "codex":
                    if data.get("type") == "response_item":
                        payload = data.get("payload")
                        if (
                            isinstance(payload, dict)
                            and payload.get("type") == "message"
                        ):
                            # Only the string roles "user" and
                            # "assistant" are message roles; truthy
                            # arrays/objects/numbers must not leak
                            # into extracted messages.
                            raw_role = payload.get("role")
                            if raw_role in ("user", "assistant"):
                                role = raw_role
                                text = _extract_codex_message_text(
                                    data
                                )

                if role and text:
                    msg_dict = {
                        "role": role,
                        "content": _truncate_text(text),
                    }
                    if first_msg is None:
                        first_msg = msg_dict

                    # Track the first REAL user message. Wrapper/meta
                    # content is classified directly (for Codex,
                    # _extract_codex_message_text already removed
                    # injected wrapper blocks), so the first surviving
                    # non-meta user message is genuine — including in
                    # single-turn sessions.
                    if (
                        role == "user"
                        and first_user_msg is None
                        and not _is_meta_user_message(data, text)
                    ):
                        first_user_msg = msg_dict

                    # Always update last_msg to get the last one
                    last_msg = msg_dict

    except (OSError, IOError):
        pass

    return first_msg, last_msg, first_user_msg


def _is_codex_subagent_payload(payload: dict[str, Any]) -> bool:
    """Return True when a Codex ``session_meta`` payload describes a sub-agent.

    Codex names every thread ``rollout-*.jsonl``, so sub-agent threads can only
    be told apart by their spawn metadata. A spawned thread records
    ``thread_source: "subagent"``, a ``source`` object keyed by ``subagent``,
    and the id of the thread that spawned it.

    Args:
        payload: The ``payload`` object of a ``session_meta`` record.

    Returns:
        True when the payload carries any sub-agent spawn marker.
    """
    if payload.get("thread_source") == "subagent":
        return True
    source = payload.get("source")
    if isinstance(source, dict) and "subagent" in source:
        return True
    return _nonempty_str(payload.get("parent_thread_id"))


def _is_codex_exec_payload(payload: dict[str, Any]) -> bool:
    """Return True when a Codex ``session_meta`` payload describes a headless run.

    Codex records how a thread was launched: ``"exec"`` for a headless
    ``codex exec`` run (typically spawned by an orchestrating agent or script),
    ``"cli"`` for the interactive TUI. Sub-agent spawns carry an object here
    instead, and are reported by :func:`_is_codex_subagent_payload`.

    Args:
        payload: The ``payload`` object of a ``session_meta`` record.

    Returns:
        True when the thread was launched headlessly.
    """
    return payload.get("source") == "exec"


def extract_session_metadata(session_file: Path, agent: str) -> dict[str, Any]:
    """
    Extract metadata from a session JSONL file.

    Reads the first few lines to extract:
    - session_id
    - cwd (working directory)
    - git branch (if available)
    - lineage info (trim_metadata, continue_metadata)

    Args:
        session_file: Path to session JSONL file
        agent: Agent type ('claude' or 'codex')

    Returns:
        Dict with extracted metadata
    """
    # Detect sidechain from filename pattern (agent-* prefix).
    # This is more reliable than checking isSidechain field in JSON,
    # which can be set on individual messages within main sessions.
    # Claude sub-agent transcripts are written as agent-*.jsonl; Codex writes
    # every thread as rollout-*.jsonl, so Codex sub-agents are detected from
    # the session_meta record below instead.
    is_sidechain = session_file.name.startswith("agent-")

    metadata: dict[str, Any] = {
        "session_id": session_file.stem,
        "agent": agent,
        "file_path": str(session_file.absolute()),
        "cwd": None,
        "branch": None,
        "derivation_type": None,
        "is_sidechain": is_sidechain,
        "is_exec_run": False,  # Codex: launched headlessly via `codex exec`
        "session_type": None,  # "helper" for SDK/headless sessions
        "parent_session_id": None,
        "parent_session_file": None,
        "original_session_id": None,
        "trim_stats": None,
        "first_msg": None,
        "last_msg": None,
        "first_user_msg": None,
    }

    # Track session start timestamp from JSON metadata
    session_start_timestamp: str | None = None

    try:
        with open(
            session_file, "r", encoding="utf-8", errors="replace"
        ) as f:
            owner = None
            if agent == "codex":
                owner = owning_header(f, session_file)
                f.seek(0)

            for number, line in enumerate(f, start=1):
                line = line.strip()
                if not line:
                    continue

                try:
                    data = json.loads(line)
                except (ValueError, RecursionError):
                    # ValueError covers json.JSONDecodeError plus
                    # non-decode failures like oversized integers.
                    continue
                # Valid JSONL records like null / [] / 1 are not
                # session lines: skip them instead of crashing.
                if not isinstance(data, dict):
                    continue

                # A fork replays ancestor headers. Their working directory,
                # identity and lineage describe a different session.
                if (
                    owner is not None and number != owner.line
                    and (
                        data.get("type") == "session_meta"
                        or header_fields(data) is not None
                    )
                ):
                    continue

                # Extract cwd (first line with a usable string value)
                if metadata["cwd"] is None and _nonempty_str(
                    data.get("cwd")
                ):
                    metadata["cwd"] = data["cwd"]

                # Extract git branch (first line that has it)
                if metadata["branch"] is None and _nonempty_str(
                    data.get("gitBranch")
                ):
                    metadata["branch"] = data["gitBranch"]

                # Extract session ID from sessionId field if available
                if _nonempty_str(data.get("sessionId")):
                    metadata["session_id"] = data["sessionId"]

                # Extract trim_metadata (for trimmed sessions).
                # Validate the shape: a null/non-dict value (or a
                # non-string parent_file, which Path() would reject)
                # must not crash metadata extraction.
                tm = data.get("trim_metadata")
                if isinstance(tm, dict):
                    metadata["derivation_type"] = "trimmed"
                    if _nonempty_str(tm.get("parent_file")):
                        metadata["parent_session_file"] = tm["parent_file"]
                        parent_path = Path(tm["parent_file"])
                        metadata["parent_session_id"] = parent_path.stem
                    if isinstance(tm.get("stats"), dict):
                        metadata["trim_stats"] = tm["stats"]

                # Extract continue_metadata (for continued sessions).
                # Same shape validation as trim_metadata above.
                cm = data.get("continue_metadata")
                if isinstance(cm, dict):
                    metadata["derivation_type"] = "continued"
                    if _nonempty_str(cm.get("parent_session_id")):
                        metadata["parent_session_id"] = cm[
                            "parent_session_id"
                        ]
                    if _nonempty_str(cm.get("parent_session_file")):
                        metadata["parent_session_file"] = cm[
                            "parent_session_file"
                        ]

                # Extract sessionType (e.g., "helper" for SDK/headless sessions)
                if (
                    metadata["session_type"] is None
                    and _nonempty_str(data.get("sessionType"))
                ):
                    metadata["session_type"] = data["sessionType"]

                # Extract git branch for Claude from file-history-snapshot metadata
                if (
                    agent == "claude"
                    and metadata["branch"] is None
                    and data.get("type") == "file-history-snapshot"
                ):
                    snapshot_meta = data.get("metadata")
                    if not isinstance(snapshot_meta, dict):
                        snapshot_meta = {}
                    git_info = snapshot_meta.get("git")
                    if not isinstance(git_info, dict):
                        git_info = {}
                    if _nonempty_str(git_info.get("branch")):
                        metadata["branch"] = git_info["branch"]

                # Extract git branch for Codex sessions from session_meta.
                # Tolerate malformed shapes (null payload, null/non-dict
                # git) so session finders never misreport such rollouts
                # as missing.
                if agent == "codex" and data.get("type") == "session_meta":
                    payload = data.get("payload")
                    if not isinstance(payload, dict):
                        payload = {}
                    git_info = payload.get("git")
                    if not isinstance(git_info, dict):
                        git_info = {}
                    if _nonempty_str(git_info.get("branch")):
                        metadata["branch"] = git_info["branch"]
                    if _nonempty_str(payload.get("cwd")):
                        metadata["cwd"] = payload["cwd"]
                    session_id = rollout_header_id(
                        payload, session_file, bool(owner and owner.filename_is_ancestor),
                        for_export=True,
                    )
                    if session_id:
                        metadata["session_id"] = session_id
                    if _is_codex_subagent_payload(payload):
                        metadata["is_sidechain"] = True
                    if _is_codex_exec_payload(payload):
                        metadata["is_exec_run"] = True
                    if session_start_timestamp is None and _nonempty_str(
                        data.get("timestamp")
                    ):
                        session_start_timestamp = data["timestamp"]

                # Extract session start timestamp from first entry with timestamp
                if session_start_timestamp is None and _nonempty_str(
                    data.get("timestamp")
                ):
                    session_start_timestamp = data["timestamp"]

                # Stop once we have the essential metadata (cwd and branch).
                if (
                    metadata["cwd"] and metadata["branch"]
                    and (owner is None or number >= owner.line)
                ):
                    break

    except (OSError, IOError, UnicodeError):
        pass

    # Note: customTitle extraction is done in search_index.py's _extract_session_content
    # during the single-pass content extraction, to avoid an extra file scan here.

    # Get modified time from last JSONL entry's timestamp (reflects actual session
    # activity, portable across machines). Fall back to file mtime if not found.
    # A paginated Codex session's last entry is in its newest rollout file;
    # a broken history chain raises CodexHistoryChainError here.
    source: Union[Path, CodexHistory] = session_file
    last_file = session_file
    if agent == "codex":
        source = resolve_codex_history(session_file)
        last_file = source.newest_path
    last_timestamp = _get_last_line_timestamp(last_file)
    if last_timestamp:
        metadata["modified"] = last_timestamp
    else:
        try:
            stat = last_file.stat()
            metadata["modified"] = datetime.fromtimestamp(
                stat.st_mtime
            ).astimezone().isoformat()
        except OSError:
            pass

    # Use session start timestamp from JSON metadata if available,
    # otherwise fall back to file birthtime (macOS) or mtime
    if session_start_timestamp:
        metadata["created"] = session_start_timestamp
    else:
        try:
            stat = session_file.stat()
            # On macOS, st_birthtime is actual creation time; st_ctime is metadata
            # change time. Fall back to mtime if birthtime unavailable.
            if hasattr(stat, "st_birthtime"):
                metadata["created"] = datetime.fromtimestamp(
                    stat.st_birthtime
                ).astimezone().isoformat()
            else:
                metadata["created"] = datetime.fromtimestamp(
                    stat.st_mtime
                ).astimezone().isoformat()
        except OSError:
            pass

    # Count lines
    try:
        with closing(_iter_session_lines(source, agent)) as f:
            metadata["lines"] = sum(1 for _ in f)
    except (OSError, IOError, UnicodeError):
        metadata["lines"] = 0

    # Derive project name from cwd
    if metadata["cwd"]:
        metadata["project"] = Path(metadata["cwd"]).name

    # Extract first and last messages
    first_msg, last_msg, first_user_msg = extract_first_last_messages(
        source, agent
    )
    metadata["first_msg"] = first_msg
    metadata["last_msg"] = last_msg
    metadata["first_user_msg"] = first_user_msg

    return metadata


def find_original_session_id(session_file: Path) -> Optional[str]:
    """
    Trace back through lineage to find the original session ID.

    Args:
        session_file: Path to session file

    Returns:
        Original session ID or None if this is the original
    """
    try:
        from claude_code_tools.session_lineage import get_full_lineage_chain

        chain = get_full_lineage_chain(session_file)
        if chain and len(chain) > 1:
            # Last item in chain is the original
            original_file, _ = chain[-1]
            return original_file.stem
    except Exception:
        pass

    return None


def generate_yaml_frontmatter(metadata: dict[str, Any]) -> str:
    """
    Generate YAML front matter string from metadata.

    Args:
        metadata: Dict with session metadata

    Returns:
        YAML front matter string with --- delimiters

    Raises:
        ImportError: If pyyaml is not installed
    """
    _require_yaml()

    # Build ordered dict for cleaner YAML output
    yaml_data: dict[str, Any] = {}

    # Identity
    yaml_data["session_id"] = metadata.get("session_id")
    yaml_data["agent"] = metadata.get("agent")
    yaml_data["file_path"] = metadata.get("file_path")

    # Project context
    if metadata.get("project"):
        yaml_data["project"] = metadata["project"]
    if metadata.get("branch"):
        yaml_data["branch"] = metadata["branch"]
    if metadata.get("cwd"):
        yaml_data["cwd"] = metadata["cwd"]

    # Stats
    if metadata.get("lines"):
        yaml_data["lines"] = metadata["lines"]
    if metadata.get("created"):
        yaml_data["created"] = metadata["created"]
    if metadata.get("modified"):
        yaml_data["modified"] = metadata["modified"]

    # Lineage and session type
    if metadata.get("derivation_type"):
        yaml_data["derivation_type"] = metadata["derivation_type"]
    if metadata.get("is_sidechain"):
        yaml_data["is_sidechain"] = metadata["is_sidechain"]
    if metadata.get("is_exec_run"):
        yaml_data["is_exec_run"] = metadata["is_exec_run"]
    if metadata.get("parent_session_id"):
        yaml_data["parent_session_id"] = metadata["parent_session_id"]
    if metadata.get("parent_session_file"):
        yaml_data["parent_session_file"] = metadata["parent_session_file"]
    if metadata.get("original_session_id"):
        yaml_data["original_session_id"] = metadata["original_session_id"]

    # First and last messages
    if metadata.get("first_msg"):
        yaml_data["first_msg"] = metadata["first_msg"]
    if metadata.get("last_msg"):
        yaml_data["last_msg"] = metadata["last_msg"]
    if metadata.get("first_user_msg"):
        yaml_data["first_user_msg"] = metadata["first_user_msg"]

    # Trim stats (only for trimmed sessions)
    if metadata.get("trim_stats"):
        yaml_data["trim_stats"] = metadata["trim_stats"]

    yaml_str = yaml.dump(yaml_data, default_flow_style=False, sort_keys=False)
    return f"---\n{yaml_str}---\n"


def export_conversation_content(session_file: Path, agent: str) -> str:
    """
    Export conversation content (without YAML front matter).

    Reuses existing export logic from export_claude_session / export_codex_session.

    Args:
        session_file: Path to session file
        agent: Agent type ('claude' or 'codex')

    Returns:
        Formatted conversation content
    """
    output = StringIO()
    _write_conversation(session_file, agent, output)
    return output.getvalue()


def _write_conversation(session_file: Path, agent: str, output: TextIO) -> None:
    """Stream one conversation with the agent's regular transcript renderer."""
    if agent == "claude":
        from claude_code_tools.export_claude_session import export_session_to_markdown
    else:
        from claude_code_tools.export_codex_session import export_session_to_markdown

    export_session_to_markdown(session_file, output)


def _write_yaml_export(
    session_file: Path, agent: str, frontmatter: str, stream: TextIO
) -> None:
    """Write an indexed transcript to an open text stream."""
    stream.write(frontmatter)
    stream.write("\n")
    _write_conversation(session_file, agent, stream)


def export_with_yaml_frontmatter(
    session_file: Path,
    output_path: Path,
    agent: str,
    include_original_lineage: bool = True,
) -> dict[str, Any]:
    """
    Export a session with YAML front matter.

    Args:
        session_file: Path to session JSONL file
        output_path: Path for output file
        agent: Agent type ('claude' or 'codex')
        include_original_lineage: If True, trace back to find original session ID

    Returns:
        Metadata dict that was written to YAML
    """
    metadata = extract_session_metadata(session_file, agent)

    # Find original session ID if this is a derived session
    if include_original_lineage and metadata.get("derivation_type"):
        original_id = find_original_session_id(session_file)
        if original_id:
            metadata["original_session_id"] = original_id

    yaml_frontmatter = generate_yaml_frontmatter(metadata)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    # Resolve each parent strictly, allowing only the final file to be absent.
    target = output_path
    for _ in range(40):
        target = target.parent.resolve(strict=True) / target.name
        if not target.is_symlink():
            break
        target = target.parent / target.readlink()
    else:
        raise OSError(f"Too many symbolic links: {output_path}")
    try:
        existing = target.stat()
    except FileNotFoundError:
        existing = None

    if existing and not stat.S_ISREG(existing.st_mode):
        # Streams such as FIFOs cannot be replaced with a regular file.
        with target.open("w", encoding="utf-8") as stream:
            _write_yaml_export(session_file, agent, yaml_frontmatter, stream)
    elif sys.platform == "darwin" and not os.access(target.parent, 1 << 14):
        # Darwin _RMFILE_OK (sys/unistd.h). No rename or cleanup is possible.
        # Permit exclusive creation only, after rendering and encoding.
        if existing:
            raise PermissionError(f"Cannot replace export in {target.parent}")
        with StringIO(newline=os.linesep) as buffer:
            _write_yaml_export(session_file, agent, yaml_frontmatter, buffer)
            data = buffer.getvalue().encode("utf-8")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(target, flags, 0o600), "wb", 0) as destination:
            try:
                if destination.write(data) != len(data):
                    raise OSError("Incomplete export")
            except BaseException:
                # Make an unremovable partial file stale for batch export.
                os.utime(destination.fileno(), (0, 0))
                raise
    else:
        # Only publish a completed, closed file. Each writer cleans up its
        # own sibling, never the indexed name or another writer's result.
        fd, name = tempfile.mkstemp(dir=target.parent)
        staged = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                if existing:
                    # Require write access without truncating the old export.
                    with os.fdopen(os.open(target, os.O_WRONLY), "wb") as old:
                        if sys.platform == "darwin":
                            import posix

                            # COPYFILE_ACL (copyfile.h), without copying data.
                            copy_acl = getattr(posix, "_fcopyfile")
                            copy_acl(old.fileno(), stream.fileno(), 1)
                    # Group bits can be an ACL mask, not a group grant.
                    staged.chmod(existing.st_mode & 0o600)
                _write_yaml_export(session_file, agent, yaml_frontmatter, stream)
            staged.replace(target)
        except BaseException:
            with suppress(FileNotFoundError):
                staged.unlink()
            raise

    return metadata


def parse_exported_session(export_path: Path) -> tuple[dict[str, Any], str]:
    """
    Parse an exported session file with YAML front matter.

    Args:
        export_path: Path to exported .txt file

    Returns:
        Tuple of (metadata_dict, conversation_content)

    Raises:
        ValueError: If file doesn't have valid YAML front matter
        ImportError: If pyyaml is not installed
    """
    _require_yaml()

    content = export_path.read_text(encoding="utf-8")

    if not content.startswith("---\n"):
        raise ValueError("Export file does not start with YAML delimiter")

    # Find closing delimiter
    end_idx = content.find("\n---\n", 4)
    if end_idx == -1:
        raise ValueError("No closing YAML delimiter found")

    yaml_str = content[4:end_idx]
    metadata = yaml.safe_load(yaml_str)

    conversation = content[end_idx + 5:]  # Skip "\n---\n"

    return metadata, conversation
