#!/usr/bin/env python3
"""Delete Claude Code or Codex session files with confirmation."""

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional, Tuple

from claude_code_tools.codex_history_chain import (
    CodexHistoryChainError,
    codex_thread_files,
    is_codex_segment_file,
    resolve_codex_history,
)
from claude_code_tools.session_utils import get_session_uuid, resolve_session_path


def session_files_to_delete(session_file: Path) -> list[Path]:
    """List every file that belongs to a session.

    A paginated Codex session spans a base rollout plus segment files
    (see :mod:`claude_code_tools.codex_history_chain`); all of them
    are deleted together. Any other session is just its one file.

    Args:
        session_file: The session's transcript (a Codex base file).

    Returns:
        The files to delete, the given file first.
    """
    try:
        paginated = resolve_codex_history(session_file).is_paginated
    except CodexHistoryChainError:
        paginated = True  # a broken chain still owns all its files
    if not paginated and not is_codex_segment_file(session_file):
        return [session_file]
    given = Path(os.path.abspath(session_file))
    others = [f for f in codex_thread_files(session_file) if f != given]
    return [session_file, *others]


def get_session_info(session_file: Path, whole_chain: bool = True) -> dict:
    """
    Extract session information for display.

    A paginated Codex session's info covers its whole history chain.

    Args:
        session_file: Path to session file
        whole_chain: If False, read only this one file

    Returns:
        Dict with session metadata (lines, date_range, last_user_msg, etc.)

    Raises:
        CodexHistoryChainError: If a paginated history chain is broken.
    """
    history = resolve_codex_history(session_file) if whole_chain else None
    lines: Iterable[str]
    if history is not None and history.is_paginated:
        lines = history.iter_text_lines()  # streamed: chains can be GBs
    else:
        with open(session_file, 'r') as f:
            lines = f.readlines()

    total_lines = 0
    first_timestamp = None
    last_timestamp = None
    last_user_msg = None

    for line in lines:
        total_lines += 1
        try:
            data = json.loads(line.strip())

            # Extract timestamp
            timestamp = None
            if 'timestamp' in data:
                timestamp = data['timestamp']
            elif 'created_at' in data:
                timestamp = data['created_at']

            if timestamp:
                if first_timestamp is None:
                    first_timestamp = timestamp
                last_timestamp = timestamp

            # Look for last user message
            msg_type = data.get('type')

            # Claude Code format
            if msg_type == 'user':
                message = data.get('message', {})
                content = message.get('content', [])
                if isinstance(content, list):
                    for item in content:
                        if isinstance(item, dict) and item.get('type') == 'text':
                            text = item.get('text', '').strip()
                            if text:
                                last_user_msg = text
                elif isinstance(content, str):
                    last_user_msg = content.strip()

            # Codex format
            elif msg_type == 'response_item':
                payload = data.get('payload', {})
                if payload.get('type') == 'message' and payload.get('role') == 'user':
                    content = payload.get('content', [])
                    if isinstance(content, list):
                        for item in content:
                            if isinstance(item, dict) and item.get('type') == 'input_text':
                                text = item.get('text', '').strip()
                                if text:
                                    last_user_msg = text

        except (json.JSONDecodeError, KeyError):
            continue

    return {
        'total_lines': total_lines,
        'first_timestamp': first_timestamp,
        'last_timestamp': last_timestamp,
        'last_user_msg': last_user_msg,
    }


def format_timestamp(ts: Optional[str]) -> str:
    """Format timestamp for display."""
    if not ts:
        return 'Unknown'

    try:
        # Try ISO format
        dt = datetime.fromisoformat(ts.replace('Z', '+00:00'))
        return dt.strftime('%Y-%m-%d %H:%M:%S')
    except:
        return ts


def confirm_deletion(
    session_file: Path, info: dict, files: Optional[list[Path]] = None
) -> bool:
    """
    Show session info and ask for confirmation.

    Args:
        session_file: Path to session file
        info: Session metadata dict
        files: Every file that will be deleted, when more than one

    Returns:
        True if user confirms deletion, False otherwise
    """
    print("\n" + "=" * 70)
    print("SESSION DELETION CONFIRMATION")
    print("=" * 70)
    print(f"\nFile: {session_file}")
    for extra in (files or [])[1:]:
        print(f"      {extra}")
    print(f"Session ID: {get_session_uuid(session_file.stem)}")
    print(f"\nTotal lines: {info['total_lines']}")

    # Date range
    first = format_timestamp(info['first_timestamp'])
    last = format_timestamp(info['last_timestamp'])
    if first != 'Unknown' or last != 'Unknown':
        print(f"Date range: {first} → {last}")

    # Last user message
    if info['last_user_msg']:
        # Truncate if too long
        msg = info['last_user_msg']
        if len(msg) > 200:
            msg = msg[:200] + "..."
        print(f"\nLast user message:")
        print(f"  {msg}")

    print("\n" + "=" * 70)
    response = input("\nAre you sure you want to DELETE this session? (yes/no): ").strip().lower()
    return response in ['yes', 'y']


def delete_resolved_session(session_file: Path, *, force: bool = False) -> None:
    """Confirm and delete one already-resolved session transcript.

    Args:
        session_file: Exact transcript selected by the shared resolver.
        force: Whether to skip the final destructive confirmation.
    """
    files = session_files_to_delete(session_file)
    try:
        info = get_session_info(session_file)
    except CodexHistoryChainError as error:
        # Still deletable: show what the base file alone holds.
        print(f"Warning: {error}", file=sys.stderr)
        info = get_session_info(session_file, whole_chain=False)
    except Exception as error:
        print(f"Error reading session file: {error}", file=sys.stderr)
        sys.exit(1)

    if not force and not confirm_deletion(session_file, info, files):
        print("\nDeletion cancelled.")
        return

    try:
        # Newest segment first, base last: an interrupted delete
        # leaves a shorter but still consistent chain.
        for path in reversed(files):
            path.unlink()
        print(f"\n✅ Session deleted: {get_session_uuid(session_file.stem)}")
    except Exception as error:
        print(f"\n❌ Error deleting session: {error}", file=sys.stderr)
        sys.exit(1)


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Delete Claude Code or Codex session files with confirmation"
    )
    parser.add_argument(
        "session_file",
        help="Session file path or session ID (supports partial matching)"
    )
    parser.add_argument(
        "--claude-home",
        type=str,
        help="Path to Claude home directory (default: ~/.claude or $CLAUDE_CONFIG_DIR)"
    )
    parser.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="Skip confirmation prompt (use with caution!)"
    )

    args = parser.parse_args()

    # Resolve session file
    try:
        session_file = resolve_session_path(args.session_file, claude_home=args.claude_home)
    except FileNotFoundError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except SystemExit:
        # resolve_session_path calls sys.exit for multiple matches
        sys.exit(1)

    delete_resolved_session(session_file, force=args.force)


if __name__ == "__main__":
    main()
