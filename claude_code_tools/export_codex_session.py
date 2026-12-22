#!/usr/bin/env python3
"""Export Codex session using Claude Code's built-in export format."""

import argparse
import json
import os
import sys
import textwrap
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Optional, TextIO

from claude_code_tools.codex_history_chain import (
    CodexHistoryChainError,
    codex_thread_files,
    is_codex_segment_file,
    iter_codex_history_lines,
    resolve_codex_history,
)
from claude_code_tools.session_utils import default_export_path

# Max line width for exported content (for better display in view mode)
EXPORT_WRAP_WIDTH = 100


def wrap_text_preserve_prefix(
    text: str,
    prefix: str,
    width: int = EXPORT_WRAP_WIDTH,
) -> list[str]:
    """
    Wrap text to specified width, preserving the prefix on the first line.

    Subsequent lines are indented to align with the first line's content.

    Args:
        text: Text to wrap
        prefix: Prefix for first line (e.g., "> " or "⏺ ")
        width: Maximum line width

    Returns:
        List of wrapped lines
    """
    if not text.strip():
        return [prefix]

    # Calculate subsequent indent (spaces to align with content after prefix)
    subsequent_indent = " " * len(prefix)

    wrapped = textwrap.fill(
        text,
        width=width,
        initial_indent=prefix,
        subsequent_indent=subsequent_indent,
        break_long_words=False,
        break_on_hyphens=False,
    )
    return wrapped.split("\n")


def export_session_programmatic(
    session_id_or_path: str,
    output_path: Optional[Path] = None,
    codex_home: Optional[str] = None,
    verbose: bool = False
) -> Path:
    """
    Export a Codex session programmatically.

    This is a programmatic interface to the export functionality, useful for
    other tools that need to export sessions and get the output path.

    Args:
        session_id_or_path: Session file path or session ID (full or partial)
        output_path: Optional output file path. If None, auto-generates in
            exported-sessions/ directory
        codex_home: Optional custom Codex home directory
        verbose: If True, print progress messages

    Returns:
        Path to the exported file

    Raises:
        FileNotFoundError: If session cannot be found
        CodexHistoryChainError: If a paginated history chain is broken
        SystemExit: If partial ID matches multiple sessions
    """
    # Resolve session file; a broken history chain fails before any
    # output file is created
    session_file = resolve_session_path(session_id_or_path, codex_home=codex_home)
    resolve_codex_history(session_file)

    # Generate default output path if not provided
    if output_path is None:
        output_path = default_export_path(session_file, "codex")

    # Ensure output directory exists
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if verbose:
        print(f"📄 Exporting session: {session_file.name}")
        print(f"📝 Output file: {output_path}")
        print()

    # Export to file
    with open(output_path, 'w') as f:
        stats = export_session_to_markdown(session_file, f, verbose=verbose)

    if verbose:
        # Print statistics
        print(f"✅ Export complete!")
        print(f"   User messages: {stats['user_messages']}")
        print(f"   Assistant messages: {stats['assistant_messages']}")
        print(f"   Tool calls: {stats['tool_calls']}")
        print(f"   Tool results: {stats['tool_results']}")
        print(f"   Skipped items: {stats['skipped']}")
        print()
        print(f"📄 Exported to: {output_path}")

    return output_path


def resolve_session_path(session_id_or_path: str, codex_home: Optional[str] = None) -> Path:
    """
    Resolve a session ID or path to a full file path.

    Args:
        session_id_or_path: Either a full path or a session UUID
        codex_home: Optional custom Codex home directory (defaults to ~/.codex)

    Returns:
        Resolved Path object

    Raises:
        FileNotFoundError: If session cannot be found
    """
    path = Path(session_id_or_path)

    # If it's already a valid path, use it (a paginated-history segment
    # maps to its session's base file, the session's handle)
    if path.exists():
        return _codex_base_file(path)

    # Otherwise, treat it as a session ID and try to find it
    session_id = session_id_or_path.strip()
    base_dir = Path(codex_home).expanduser() if codex_home else Path.home() / ".codex"

    # Search through Codex sessions directory (organized by date: YYYY/MM/DD)
    sessions_dir = base_dir / "sessions"
    if sessions_dir.exists():
        for jsonl_file in sessions_dir.rglob("*.jsonl"):
            if session_id in jsonl_file.name:
                return _codex_base_file(jsonl_file)

    # Not found
    raise FileNotFoundError(
        f"Session '{session_id}' not found in Codex sessions directory: {sessions_dir}"
    )


def _codex_base_file(path: Path) -> Path:
    """Map a paginated-history segment file to its session's base file.

    Args:
        path: A Codex rollout file (base or segment) or any other file.

    Returns:
        The base rollout of the segment's session when it exists,
        otherwise ``path`` unchanged (the chain readers accept any
        rollout of the session).
    """
    if not is_codex_segment_file(path):
        return path
    bases = [f for f in codex_thread_files(path) if not is_codex_segment_file(f)]
    return bases[0] if bases else path


def simplify_tool_args(tool_input: dict) -> str:
    """
    Simplify tool arguments for compact display.

    Args:
        tool_input: Tool input dictionary

    Returns:
        Simplified string representation of arguments
    """
    if not tool_input:
        return ""

    # Common single-argument tools - just show the value
    if len(tool_input) == 1:
        key, value = list(tool_input.items())[0]
        # For common args like 'command', 'file_path', 'pattern', etc., just show the value
        if key in ['command', 'file_path', 'pattern', 'path', 'query', 'url', 'prompt']:
            if isinstance(value, str) and len(value) < 100:
                return value

    # For multiple arguments or complex cases, show key=value pairs
    parts = []
    for key, value in tool_input.items():
        if isinstance(value, str):
            # Quote if contains spaces or special chars
            if ' ' in value or any(c in value for c in [',', '(', ')']):
                parts.append(f'{key}="{value}"')
            else:
                parts.append(f'{key}={value}')
        elif isinstance(value, bool):
            parts.append(f'{key}={str(value).lower()}')
        elif isinstance(value, (int, float)):
            parts.append(f'{key}={value}')
        else:
            # For complex types, use compact JSON
            parts.append(f'{key}={json.dumps(value)}')

    return ', '.join(parts)


def indent_continuation(text: str, indent: str = "   ") -> str:
    """
    Indent continuation lines in multi-line text.

    Args:
        text: Text to process
        indent: Indent string for continuation lines

    Returns:
        Text with continuation lines indented
    """
    lines = text.split('\n')
    if len(lines) <= 1:
        return text

    # First line stays as-is, rest get indented
    result = [lines[0]]
    result.extend(indent + line for line in lines[1:])
    return '\n'.join(result)


IMAGE_TYPES = ("input_image", "image")
IMAGE_PLACEHOLDER = "[Image]"


def _is_image_block(block: object) -> bool:
    """Recognize image content while keeping filename-only records visible."""
    if not isinstance(block, dict) or block.get("type") not in IMAGE_TYPES:
        return False
    source = block.get("source")
    data = source.get("data") if isinstance(source, dict) else None
    return any(
        isinstance(value, str) and value
        for value in (block.get("image_url"), block.get("data"), data)
    ) or (isinstance(source, str) and source.startswith("data:image/"))



def _render_tool_output(output: object) -> str:
    """Render Codex content arrays without dumping embedded images.

    Older rollouts store a JSON envelope in a string. Keep arbitrary
    command output (including JSON arrays printed by a command) literal.
    """
    if isinstance(output, str):
        try:
            envelope = json.loads(output)
        except (ValueError, RecursionError):
            return output
        if isinstance(envelope, dict):
            output = envelope.get("output", output)
            if isinstance(output, list) and not any(map(_is_image_block, output)):
                return str(output) if output else ""
    elif isinstance(output, dict):
        output = output.get("output", output)

    if not isinstance(output, list):
        return str(output) if output else ""

    parts = []
    for block in output:
        if not isinstance(block, dict):
            parts.append(str(block))
            continue
        kind = block.get("type")
        if _is_image_block(block):
            parts.append(IMAGE_PLACEHOLDER)
        elif (
            kind in ("input_text", "output_text", "text")
            and isinstance(block.get("text"), str)
            and block.keys() == {"type", "text"}
        ):
            parts.append(block["text"])
        else:
            # Keep unfamiliar tool content visible rather than dropping it.
            parts.append(str(block))
    return "\n".join(parts)


def export_session_to_markdown(
    session_file: Path,
    output_file: TextIO,
    verbose: bool = False
) -> dict:
    """
    Export Codex session using Claude Code's built-in export format.

    Format:
        User messages: "> " prefix on first line, plain text continuation
        Assistant messages: "⏺ " prefix on first line, plain text continuation
        Tool calls: "⏺ ToolName(args)"
        Tool results: "  ⎿  output" with indented continuation lines

    Args:
        session_file: Path to session JSONL file (the base rollout of a
            paginated session; its full history chain is exported)
        output_file: Output file handle
        verbose: If True, show progress

    Returns:
        Stats dict with counts

    Raises:
        CodexHistoryChainError: If a paginated history chain is broken.
    """
    stats = {
        "user_messages": 0,
        "assistant_messages": 0,
        "tool_calls": 0,
        "tool_results": 0,
        "skipped": 0
    }

    # A paginated session's history spans several rollout files: read
    # the whole chain (a non-paginated rollout reads just itself).
    with closing(iter_codex_history_lines(session_file)) as f:
        for line_num, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue

            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                if verbose:
                    print(f"⚠️  Line {line_num}: Invalid JSON, skipping", file=sys.stderr)
                stats["skipped"] += 1
                continue

            # Only process response_item types
            msg_type = data.get("type")
            if msg_type != "response_item":
                stats["skipped"] += 1
                continue

            # Get payload
            payload = data.get("payload", {})
            payload_type = payload.get("type")

            # Process MESSAGE type (user or assistant)
            if payload_type == "message":
                role = payload.get("role")
                content = payload.get("content", [])

                if not isinstance(content, list):
                    stats["skipped"] += 1
                    continue

                for content_block in content:
                    if not isinstance(content_block, dict):
                        continue

                    block_type = content_block.get("type")
                    if role == "user" and block_type in IMAGE_TYPES:
                        output_file.write(f"> {IMAGE_PLACEHOLDER}\n\n")
                        stats["user_messages"] += 1
                        continue

                    text = content_block.get("text", "").strip()

                    # USER TEXT MESSAGE (input_text)
                    if role == "user" and block_type == "input_text" and text:
                        for para in text.split('\n\n'):
                            if para.strip():
                                wrapped = wrap_text_preserve_prefix(para, "> ")
                                for line in wrapped:
                                    output_file.write(f"{line}\n")
                                output_file.write("\n")
                        stats["user_messages"] += 1

                    # ASSISTANT TEXT MESSAGE (output_text)
                    elif role == "assistant" and block_type == "output_text" and text:
                        for para in text.split('\n\n'):
                            if para.strip():
                                wrapped = wrap_text_preserve_prefix(para, "⏺ ")
                                for line in wrapped:
                                    output_file.write(f"{line}\n")
                                output_file.write("\n")
                        stats["assistant_messages"] += 1

            # Process FUNCTION_CALL type
            elif payload_type == "function_call":
                tool_name = payload.get("name", "Unknown")
                arguments = payload.get("arguments", "{}")

                # Parse arguments if it's a JSON string
                try:
                    args_dict = json.loads(arguments) if isinstance(arguments, str) else arguments
                except:
                    args_dict = {}

                # Format in Claude Code style
                args_str = simplify_tool_args(args_dict)
                if args_str:
                    output_file.write(f"⏺ {tool_name}({args_str})\n\n")
                else:
                    output_file.write(f"⏺ {tool_name}()\n\n")
                stats["tool_calls"] += 1

            # Process CUSTOM_TOOL_CALL type
            elif payload_type == "custom_tool_call":
                tool_name = payload.get("name", "Unknown")
                tool_input = payload.get("input", "")

                # Parse input if it's JSON
                try:
                    if isinstance(tool_input, str):
                        args_dict = json.loads(tool_input)
                    else:
                        args_dict = tool_input if isinstance(tool_input, dict) else {}
                except:
                    args_dict = {}

                args_str = simplify_tool_args(args_dict)
                if args_str:
                    output_file.write(f"⏺ {tool_name}({args_str})\n\n")
                else:
                    output_file.write(f"⏺ {tool_name}()\n\n")
                stats["tool_calls"] += 1

            # Render standard and custom tool results.
            elif payload_type in ("function_call_output", "custom_tool_call_output"):
                text = _render_tool_output(payload.get("output")) or "(No content)"
                indented = indent_continuation(text, indent="     ")
                output_file.write(f"  ⎿  {indented}\n\n")
                stats["tool_results"] += 1

            # Skip other types (reasoning, event_msg, session_meta, turn_context, etc.)
            else:
                stats["skipped"] += 1

    return stats


def main():
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Export Codex session using Claude Code's built-in format"
    )
    parser.add_argument(
        "session_file",
        nargs='?',
        help="Session file path or session ID"
    )
    parser.add_argument(
        "--output",
        "-o",
        type=Path,
        help="Output text file path (.txt) - defaults to exported-sessions/codex/<session-id>.txt"
    )
    parser.add_argument(
        "--codex-home",
        type=str,
        help="Path to Codex home directory (default: ~/.codex)"
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Show progress and statistics"
    )

    args = parser.parse_args()

    # Handle session file resolution
    if args.session_file is None:
        print(f"Error: No session file provided", file=sys.stderr)
        print(f"Usage: export-codex-session <session-file-or-id> --output <file.md>", file=sys.stderr)
        sys.exit(1)

    # Resolve session ID or path to full path
    try:
        session_file = resolve_session_path(args.session_file, codex_home=args.codex_home)
        resolve_codex_history(session_file)
    except (FileNotFoundError, CodexHistoryChainError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    # Generate default output path if not provided
    if args.output is None:
        args.output = default_export_path(session_file, "codex")

    # Ensure output directory exists
    args.output.parent.mkdir(parents=True, exist_ok=True)

    if args.verbose:
        print(f"📄 Exporting session: {session_file.name}")
        print(f"📝 Output file: {args.output}")
        print()

    # Export to markdown
    with open(args.output, 'w') as f:
        stats = export_session_to_markdown(session_file, f, verbose=args.verbose)

    # Print statistics
    print(f"✅ Export complete!")
    print(f"   User messages: {stats['user_messages']}")
    print(f"   Assistant messages: {stats['assistant_messages']}")
    print(f"   Tool calls: {stats['tool_calls']}")
    print(f"   Tool results: {stats['tool_results']}")
    print(f"   Skipped items: {stats['skipped']}")
    print()
    print(f"📄 Output: {args.output}")


if __name__ == "__main__":
    main()
