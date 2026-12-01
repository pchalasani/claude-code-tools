#!/usr/bin/env python3
"""
Continue a Codex session that's running out of context.

This tool helps you continue working when a Codex session is approaching
the context limit. It:
1. Traces the session lineage to find all parent sessions
2. Creates a new Codex session with analysis prompt
3. Uses codex exec --json to run analysis programmatically
4. Hands off to interactive Codex to continue the task
"""

import argparse
import datetime
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import timezone
from pathlib import Path
from typing import List, Optional, Tuple

from claude_code_tools.codex_history_chain import (
    CodexHistoryChainError,
    is_codex_single_file,
    resolve_codex_history,
)
from claude_code_tools.export_codex_session import resolve_session_path
from claude_code_tools.session_utils import (
    build_rollover_prompt,
    build_session_file_list,
    get_session_uuid,
)


# Derivation label for the 2nd..Nth rollout file of one paginated session.
CODEX_HISTORY_SEGMENT = "codex history segment"


def expand_codex_history_files(
    chronological_chain: List[Tuple[Path, str]],
) -> List[Tuple[Path, str]]:
    """Expand each paginated Codex session into its rollout files.

    A long Codex session's history spans a base file plus segment
    files. The rollover prompt hands the new agent raw JSONL paths,
    so each paginated entry is replaced by its chain's files, oldest
    first: the base keeps the entry's derivation type and every later
    file is labelled :data:`CODEX_HISTORY_SEGMENT`. Non-paginated and
    non-Codex entries are kept unchanged, and a file already listed
    (an input that was expanded before) is not repeated.

    Args:
        chronological_chain: ``(path, derivation_type)`` tuples,
            oldest first.

    Returns:
        The expanded chain, oldest first.

    Raises:
        CodexHistoryChainError: If a paginated history chain is broken.
    """
    expanded: List[Tuple[Path, str]] = []
    seen: set[Path] = set()
    for path, derivation_type in chronological_chain:
        links = resolve_codex_history(path).links
        labels = [derivation_type]
        for parent in links[:-1]:
            # A parent file may hold lines past the point its child
            # inherits (e.g. an interrupted, rewound turn): say where
            # the history really continues.
            label = CODEX_HISTORY_SEGMENT
            if parent.end_byte_offset != parent.path.stat().st_size:
                lines = _count_lines(parent.path, parent.end_byte_offset)
                label += f" (inherits only lines 1-{lines} of the previous file)"
            labels.append(label)
        for link, label in zip(links, labels):
            if link.path not in seen:
                seen.add(link.path)
                expanded.append((link.path, label))
    return expanded


def _count_lines(path: Path, end_byte_offset: Optional[int]) -> int:
    """Count the lines in the first ``end_byte_offset`` bytes of a file."""
    remaining = path.stat().st_size if end_byte_offset is None else end_byte_offset
    count = 0
    with open(path, "rb") as f:
        while remaining > 0:
            chunk = f.read(min(remaining, 1 << 20))
            if not chunk:
                break
            count += chunk.count(b"\n")
            remaining -= len(chunk)
    return count


def codex_continue(
    session_id_or_path: str,
    codex_home: Optional[str] = None,
    verbose: bool = False,
    custom_prompt: Optional[str] = None,
    precomputed_session_files: Optional[List[Path]] = None,
    quick_rollover: bool = False,
) -> None:
    """
    Continue a Codex session in a new session with full context.

    Args:
        session_id_or_path: Session to continue (file path or session ID)
        codex_home: Optional custom Codex home directory
        verbose: If True, show detailed progress
        custom_prompt: Optional custom instructions for summarization
        precomputed_session_files: If provided, skip lineage tracing and use
            these JSONL session files directly. Used by continue_with_options()
            to avoid duplicate work.
        quick_rollover: If True, just present lineage and wait for user input
            instead of running analysis to extract context (context rollover).
    """
    print("🔄 Codex Rollover - Transferring context to fresh session")
    print()

    # Resolve session file path
    try:
        session_file = resolve_session_path(session_id_or_path, codex_home=codex_home)
    except FileNotFoundError as e:
        print(f"❌ Error: {e}", file=sys.stderr)
        sys.exit(1)

    # Use precomputed session files if provided, otherwise trace lineage
    if precomputed_session_files is not None:
        # Skip lineage tracing - use precomputed data
        all_session_files = precomputed_session_files
        print(f"ℹ️  Using {len(all_session_files)} parent session file(s)")
        print()
        # Still need derivation types for the file list - trace from last file
        from claude_code_tools.session_lineage import get_full_lineage_chain
        try:
            lineage_chain = get_full_lineage_chain(all_session_files[-1])
            chronological_chain = list(reversed(lineage_chain))
        except Exception:
            # Fall back to assuming all are original (shouldn't happen)
            chronological_chain = [(p, "original") for p in all_session_files]
    else:
        # Step 1: Trace continuation lineage to find all parent sessions
        print("Step 1: Tracing session lineage...")

        from claude_code_tools.session_lineage import get_full_lineage_chain

        try:
            # Get full lineage chain (newest first, ending with original)
            lineage_chain = get_full_lineage_chain(session_file)

            if len(lineage_chain) > 1:
                print(f"✅ Found {len(lineage_chain)} session(s) in lineage:")
                # Use shared formatter (expects chronological order)
                chronological = list(reversed(lineage_chain))
                print(build_session_file_list(chronological))
                print()

            # Collect all session files in chronological order (oldest first)
            # lineage_chain is newest-first, so reverse it
            # Keep both path and derivation_type for building file list
            chronological_chain = list(reversed(lineage_chain))
            all_session_files = [path for path, _ in chronological_chain]

        except Exception as e:
            print(f"⚠️  Warning: Could not trace lineage: {e}", file=sys.stderr)
            # Fall back to just the current session
            all_session_files = [session_file]
            chronological_chain = [(session_file, "original")]

    # A paginated Codex session's history spans several rollout files:
    # list them all so the new session reads the whole history.
    try:
        chronological_chain = expand_codex_history_files(chronological_chain)
        all_session_files = [
            path
            for path, _ in expand_codex_history_files(
                [(path, "original") for path in all_session_files]
            )
        ]
    except CodexHistoryChainError as e:
        print(f"❌ Error: {e}", file=sys.stderr)
        sys.exit(1)

    # Step 2: Build prompt based on rollover type and number of session files
    # Codex-specific sub-agent instruction (more generic than Claude's)
    subagent_instruction = "parallel sub-agents (if available)"

    # Use shared prompt builder
    analysis_prompt = build_rollover_prompt(
        all_session_files=all_session_files,
        chronological_chain=chronological_chain,
        quick_rollover=quick_rollover,
        custom_prompt=custom_prompt,
        subagent_instruction=subagent_instruction,
    )

    # Step 3: Create new Codex session with analysis prompt and capture thread_id
    # For context rollover, use a smaller/cheaper model for the analysis step
    # Then resume with default model so user gets full capability
    from claude_code_tools.config import codex_rollover_model
    analysis_model = codex_rollover_model() if not quick_rollover else None

    if quick_rollover:
        print("Step 2: 🚀 Creating session with lineage info...")
    else:
        print("Step 2: 🤖 Creating session and analyzing history...")
        print(f"   Analyzing {len(all_session_files)} session file(s)...")
        print(f"   Using model: {analysis_model}")
    print()

    try:
        # Use codex exec --json with analysis prompt to create session and analyze
        # For context rollover: use smaller model for analysis (cheaper/faster)
        # For quick rollover: use default model (no --model flag)
        if analysis_model:
            cmd = ["codex", "exec", "--json", "--model", analysis_model, analysis_prompt]
        else:
            cmd = ["codex", "exec", "--json", analysis_prompt]

        if verbose:
            print(f"$ codex exec --json '<prompt>'")

        # Run and capture JSON stream
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=True
        )

        # Parse JSON lines to extract thread_id from thread.started event
        thread_id = None
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                if event.get("type") == "thread.started":
                    thread_id = event.get("thread_id")
                    break
            except json.JSONDecodeError:
                continue

        if not thread_id:
            raise ValueError("Could not extract thread_id from codex exec output")

        print(f"✅ Session created and analysis complete: {thread_id}")
        print()

    except subprocess.CalledProcessError as e:
        print(f"❌ Error creating session: {e}", file=sys.stderr)
        if e.stderr:
            print(f"   {e.stderr}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"❌ Error: {e}", file=sys.stderr)
        sys.exit(1)

    # Inject continue_metadata into new session file
    try:
        new_session_file = resolve_session_path(thread_id, codex_home)

        # Create metadata
        metadata_fields = {
            "continue_metadata": {
                "parent_session_id": get_session_uuid(session_file.name),
                "parent_session_file": str(session_file.absolute()),
                "continued_at": datetime.datetime.now(timezone.utc).isoformat(),
            }
        }

        # Read the new session file and modify first line -- only when it
        # holds the whole history: rewriting a paginated base would shift
        # the byte offsets its segments inherit.
        if new_session_file.exists() and not is_codex_single_file(
            new_session_file
        ):
            print(
                "⚠️  Not adding continue_metadata: the new session already "
                "spans several rollout files",
                file=sys.stderr,
            )
        elif new_session_file.exists():
            with open(new_session_file, "r") as f:
                lines = f.readlines()

            if lines:
                try:
                    # Parse first line and add metadata fields
                    first_line_data = json.loads(lines[0])
                    # Remove trim_metadata if present - a session is either continued
                    # OR trimmed, not both. continue_metadata.parent_session_file
                    # preserves ancestry.
                    first_line_data.pop("trim_metadata", None)
                    first_line_data.update(metadata_fields)
                    lines[0] = json.dumps(first_line_data) + "\n"

                    # Write back the modified file
                    with open(new_session_file, "w") as f:
                        f.writelines(lines)

                    if verbose:
                        print(f"✅ Added continue_metadata to new session")
                        print()
                except json.JSONDecodeError:
                    # If first line is malformed, skip adding metadata
                    if verbose:
                        print(f"⚠️  Could not add metadata (first line malformed)", file=sys.stderr)
    except Exception as e:
        # Don't fail the whole operation if metadata injection fails
        if verbose:
            print(f"⚠️  Could not add continue_metadata: {e}", file=sys.stderr)

    # Step 3: Resume in interactive mode - hand off to Codex
    # Resume with default model (not the mini model used for analysis)
    from claude_code_tools.config import codex_default_model
    default_model = codex_default_model()

    print("Step 3: 🚀 Launching interactive Codex session...")
    print(f"   Session ID: {thread_id}")
    if default_model:
        print(f"   Model: {default_model}")
        resume_cmd = f'codex resume {shlex.quote(thread_id)} -c model="{default_model}"'
    else:
        print(f"   (Using codex default model)")
        resume_cmd = f"codex resume {shlex.quote(thread_id)}"
    print(f"$ {resume_cmd}")
    print()
    print("=" * 70)
    print()

    # Launch interactive Codex session
    exit_code = os.system(resume_cmd)
    sys.exit(exit_code >> 8)  # Exit with codex's exit code


def main():
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Continue a Codex session that's running out of context",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Example workflow:
  1. Exit your current Codex session when running low on context
  2. Note the session ID or file path
  3. Run: codex-continue <session-file-or-id>
  4. Codex will analyze the old session and continue the task

The tool will:
  - Trace the session lineage to find all parent sessions
  - Create a new Codex session
  - Analyze the JSONL session files directly
  - Launch interactive Codex to continue working
        """
    )
    parser.add_argument(
        "session",
        help="Session to continue (file path or session ID, supports partial matching)"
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
        help="Show detailed progress"
    )
    parser.add_argument(
        "--prompt",
        type=str,
        help="Custom instructions for summarization"
    )

    args = parser.parse_args()

    try:
        codex_continue(
            args.session,
            codex_home=args.codex_home,
            verbose=args.verbose,
            custom_prompt=args.prompt
        )
    except KeyboardInterrupt:
        print("\n\n⚠️  Interrupted by user", file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        print(f"\n❌ Unexpected error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
