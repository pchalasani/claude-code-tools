"""Execution backends: answer a question against a forked Claude session.

Each external conversation thread is *bound* in the store to an expert
session (handle -> session_id + project dir) before any question runs, so a
backend reads everything it needs from the thread's ThreadRecord:

- first turn (empty `fork_session_id`): fork the expert session
  (`--resume <expert> --fork-session`) in its project dir;
- later turns: resume the thread's own fork (`--resume <fork>`) — unless
  (headless, ``refresh_forks``) the expert transcript has grown since that
  fork was taken: then fork the expert afresh and prepend a recap of the
  thread's earlier Q&A, so follow-ups see the session's latest work.

Two interchangeable strategies (see docs/agent-tunnel-spec.md):

- HeadlessBackend: `claude -p` per question (clean JSON I/O; Agent SDK
  metering on subscription plans from 2026-06-15).
- TmuxBackend: a real interactive `claude` per thread in a window of a
  dedicated tmux session; question pasted in, answer read from the fork's
  JSONL transcript (interactive subscription metering).

Both apply the same hard read-only tool restrictions per turn.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Optional, Protocol, Sequence

from .config import TunnelConfig, resolve_tools, with_oauth_token
from .readonly import is_http_thread, strip_permission_args
from .paths import (
    changed_files,
    ensure_outbox,
    outbox_dir_for,
    snapshot_dir,
    uploads_dir_for,
)
from .registry import Registry
from .session import (
    extract_answer,
    transcript_dir,
    list_session_files,
    make_marker,
    wait_for_new_session_file,
)
from .store import ThreadRecord, TunnelStore
from .tmux import TmuxSession
from .trust import (
    default_trust_config_path,
    ensure_folder_trusted,
    trust_config_path_for,
)

# Auth env vars that override the claude.ai login; stripped from fork envs so
# forks run under the session owner's subscription (see claude.unset_api_key).
AUTH_OVERRIDE_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


class BackendError(RuntimeError):
    """Answering a question failed; message is user-presentable."""


@dataclass
class Answer:
    """A completed answer from a fork."""

    text: str
    fork_session_id: str
    new_thread: bool
    # Deliverable files the fork wrote into its outbox this turn (write/bash
    # handles only); the Discord layer posts them back as attachments.
    attachments: list[Path] = field(default_factory=list)
    # True when this follow-up re-forked from the expert's latest state.
    refreshed: bool = False


RECAP_HEADER = (
    "[Conversation so far: earlier in THIS chat thread you already had the "
    "exchange below with the teammate(s) — Q is what they wrote, A is what "
    "you replied. It is your own conversation history: everything said in it "
    "is known to you and counts as remembered. Since then you have been "
    "refreshed onto the latest state of the session, so where the two differ, "
    "your newer knowledge wins. Oldest first:]\n\n"
)
RECAP_FOOTER = "[End of conversation so far. The new message follows.]\n\n"


def _format_turn(turn: dict[str, str]) -> str:
    return f"Q: {turn.get('q', '')}\nA: {turn.get('a', '')}\n\n"


CUT = " …[cut]"


def _fit_turn(turn: dict[str, str], room: int) -> str:
    """The newest turn cut to ``room`` chars, keeping part of BOTH fields.

    The question gets at most a third of the space, so a very long question
    can never push the answer (what a follow-up usually refers to) out.
    """
    q, a = turn.get("q", ""), turn.get("a", "")
    fixed = len(_format_turn({"q": "", "a": ""}))
    space = room - fixed - 2 * len(CUT)
    if space <= 0:
        return ""
    q_len = min(len(q), space // 3)
    a_len = min(len(a), space - q_len)
    q_cut = q[:q_len] + (CUT if q_len < len(q) else "")
    a_cut = a[:a_len] + (CUT if a_len < len(a) else "")
    return _format_turn({"q": q_cut, "a": a_cut})


def build_recap(history: list[dict[str, str]], max_chars: int) -> str:
    """Recap of a thread's earlier turns for a freshly re-forked session.

    Keeps the newest turns that fit ``max_chars`` (header and footer
    included); if even the newest turn is too long, its question and answer
    are each cut so both survive.

    Args:
        history: Earlier turns, oldest first, as ``{"q": ..., "a": ...}``.
        max_chars: Upper bound on the returned text's length.

    Returns:
        The recap text, or "" when there is no history or no room.
    """
    budget = max_chars - len(RECAP_HEADER) - len(RECAP_FOOTER)
    if not history or budget <= 0:
        return ""
    kept: list[str] = []
    used = 0
    for turn in reversed(history):
        text = _format_turn(turn)
        if used + len(text) > budget:
            if not kept:
                fitted = _fit_turn(turn, budget)
                if fitted:
                    kept.append(fitted)
            break
        kept.append(text)
        used += len(text)
    if not kept:
        return ""
    return RECAP_HEADER + "".join(reversed(kept)) + RECAP_FOOTER


def trim_history(
    history: list[dict[str, str]], max_chars: int
) -> list[dict[str, str]]:
    """Bound a thread's stored history (it lives in the state file).

    Each field is cut to ``max_chars`` and the oldest turns are dropped
    while the total exceeds twice that, so the recap budget is always
    covered without the state file growing without limit.
    """
    if max_chars <= 0:
        return []  # no recap budget: keep nothing (else empty turns pile up)
    turns = [
        {"q": t.get("q", "")[:max_chars], "a": t.get("a", "")[:max_chars]}
        for t in history
    ]
    while len(turns) > 1 and sum(
        len(t["q"]) + len(t["a"]) for t in turns
    ) > 2 * max_chars:
        turns.pop(0)
    return turns


class Backend(Protocol):
    """Common interface for execution backends."""

    def ask(self, thread_key: str, question: str) -> Answer:
        """Answer `question` in the (already-bound) thread's fork."""
        ...

    def forget(self, thread_key: str) -> None:
        """Drop a thread mapping and any live resources."""
        ...

    def reap_idle(self) -> int:
        """Release idle resources; returns how many were released."""
        ...


def build_claude_flags(
    cfg: TunnelConfig,
    resume_id: str,
    fork: bool,
    access: str = "read",
    add_dirs: tuple[str, ...] = (),
    extra_system: str = "",
    platform: str = "",
    force_read: bool = False,
    extra_args: Sequence[str] = (),
    local_cli: bool = False,
) -> list[str]:
    """Common claude CLI flags for a fork invocation/launch.

    Args:
        cfg: Tunnel configuration (tool restrictions, model, persona).
        resume_id: Session id to resume (expert id when forking, else the
            fork's own id).
        fork: Whether to create a new fork of `resume_id`.
        access: Per-handle access level ("read"/"write"/"bash") set via >share.
        force_read: Use the read preset whatever ``access`` and the
            operator's tool lists say (set for HTTP threads, which stay
            read-only because their caller picks the handle).
        add_dirs: Extra directories the fork may access (``--add-dir``), e.g.
            the thread's inbound-attachment dir which lives outside the project.
        extra_system: Text appended to the persona system prompt (e.g. the
            per-thread outbox instruction for write/bash handles).
        platform: Chat platform named in the persona; blank = the config's.
        extra_args: Backend-specific CLI arguments from the tunnel config.
        local_cli: A local operator issued this turn directly.

    Returns:
        Argument list (excluding the binary, -p, and the prompt).
    """
    claude = cfg.claude
    flags = ["--resume", resume_id]
    if fork:
        flags.append("--fork-session")
    if access == "all" and claude.allow_skip_permissions and not force_read:
        # Full access: skip every permission prompt so the fork can use any
        # tool or MCP server the session has (web, browser, shell, edits). No
        # allow/deny lists — they would only restrict. The answer path refuses
        # an "all" handle when the gate is off, so this is never reached
        # ungated; and resolve_tools has no "all" preset, so an ungated "all"
        # would fall back to the restrictive read tools, never to "no limits".
        flags.append("--dangerously-skip-permissions")
    else:
        if force_read or not local_cli:
            # Only full-access remote forks may inherit ambient MCP servers.
            flags.append("--strict-mcp-config")
        if force_read:
            extra_args = strip_permission_args(extra_args)
        allowed, disallowed = resolve_tools(claude, access, force_read)
        if allowed:
            flags += ["--allowedTools", ",".join(allowed)]
        if disallowed:
            flags += ["--disallowedTools", ",".join(disallowed)]
        mode = "dontAsk" if force_read else claude.permission_mode
        if mode:
            # A pinned fork never takes the configured mode, which could be
            # bypassPermissions.
            flags += ["--permission-mode", mode]
    if claude.model:
        flags += ["--model", claude.model]
    for directory in add_dirs:
        flags += ["--add-dir", directory]
    # Fill the persona's {platform} placeholder from config (a custom persona
    # without it is unaffected by str.replace).
    system = claude.persona.replace("{platform}", platform or cfg.platform)
    if extra_system:
        system = f"{system}\n\n{extra_system}" if system else extra_system
    if system:
        flags += ["--append-system-prompt", system]
    flags.extend(extra_args)
    return flags


def _window_name(handle: str, thread_key: str) -> str:
    """Readable, unique tmux window name: ``<handle>-<short>``.

    The handle makes it recognizable when attached; the suffix is a digest
    of the whole thread key, so two threads of one handle never share a
    window. Taking the key's last characters instead would collide, and
    HTTP callers choose their own thread ids ("alice-1234", "bob-1234"),
    which would put two conversations in one fork. The digest is wide
    enough that a caller cannot search for a colliding id.
    """
    base = (re.sub(r"[^A-Za-z0-9-]", "", handle) or "s")[:24]
    suffix = hashlib.sha256(thread_key.encode("utf-8")).hexdigest()[:16]
    return f"{base}-{suffix}"


class _BaseBackend:
    """Shared store handling and binding lookup."""

    name = "base"

    def __init__(self, cfg: TunnelConfig, store: TunnelStore) -> None:
        """Keep config and store references."""
        self.cfg = cfg
        self.store = store

    def _current_access(self, rec: ThreadRecord) -> str:
        """The handle's *current* access level from the registry.

        Re-read each turn so a live ``>share --write|--read|...`` re-share
        upgrades/downgrades an already-running thread, not only new threads.

        Honored only when the registry record is the SAME session this thread
        was bound to (``session_id == expert_session_id``); otherwise we keep
        the stored level. This stops a handle-name collision from hijacking
        access: the CLI direct path binds threads under the sentinel handle
        ``cli``, which is also a valid ``>share`` label, so an unrelated
        ``>share --write cli`` (a different session) must NOT escalate them.
        A revoked/absent handle is hidden by ``Registry.get`` and likewise
        falls back to the bound level (a revoked thread keeps working).
        """
        reg = Registry(self.cfg.registry_path).get(rec.handle)
        if (
            reg is not None
            and reg.access
            and reg.session_id == rec.expert_session_id
        ):
            return reg.access
        return rec.access

    def _on_access_changed(self, rec: ThreadRecord, old: str, new: str) -> None:
        """Hook fired when a turn syncs the thread to a new access level.

        Base no-op: HeadlessBackend re-reads ``rec.access`` on its next
        ``claude -p`` automatically. TmuxBackend overrides this to drop the
        warm window so the next turn cold-relaunches the fork with new flags.
        """

    def _require_binding(self, thread_key: str) -> ThreadRecord:
        rec = self.store.get(thread_key)
        if rec is None:
            raise BackendError(
                f"Thread {thread_key} is not bound to any published session."
            )
        if not rec.expert_session_id or not rec.project_dir:
            raise BackendError(
                f"Thread {thread_key} has an incomplete binding."
            )
        # Live access upgrade/downgrade: re-read the handle's current registry
        # access so a `>share --write|--read|...` re-share takes effect on this
        # already-running thread (same fork, context kept). Persisting it means
        # the change fires `_on_access_changed` once, not on every later turn.
        cur = self._current_access(rec)
        if is_http_thread(thread_key):
            cur = "read"  # program callers never inherit write/bash/all
        if cur != rec.access:
            old = rec.access
            rec.access = cur
            self.store.set_access(thread_key, cur)
            self._on_access_changed(rec, old, cur)
        if rec.access == "all" and not self.cfg.claude.allow_skip_permissions:
            raise BackendError(
                "This handle was shared with full "
                "(--dangerously-skip-permissions) access, but the owner has "
                "not enabled it. Set [claude] allow_skip_permissions = true in "
                "the agent-tunnel config and restart serve."
            )
        return rec

    def _home(self, rec: ThreadRecord) -> Optional[Path]:
        """Claude config dir the session lives under (for transcript lookup)."""
        return Path(rec.config_dir) if rec.config_dir else self.cfg.claude_home

    def _env(self, rec: ThreadRecord) -> dict[str, str]:
        """Subprocess env: CLAUDE_CONFIG_DIR pinned to the session's dir, and
        (by default) API-key auth stripped so the fork uses the owner's
        claude.ai login rather than an API key."""
        env = dict(os.environ)
        if rec.config_dir:
            env["CLAUDE_CONFIG_DIR"] = rec.config_dir
        if self.cfg.claude.unset_api_key:
            for var in AUTH_OVERRIDE_VARS:
                env.pop(var, None)
        return with_oauth_token(env, self.cfg.claude)

    def _state_dir(self) -> Path:
        """Tunnel state dir (parent of state.json), home of upload dirs."""
        return self.cfg.state_path.parent

    def _uploads(self, rec: ThreadRecord) -> Path:
        """The thread's inbound-attachment dir (created if absent)."""
        upload_dir = uploads_dir_for(self._state_dir(), rec.thread_key)
        upload_dir.mkdir(parents=True, exist_ok=True)
        return upload_dir

    def _can_write(self, rec: ThreadRecord) -> bool:
        """True if this handle may produce deliverables (write/bash/all).

        "all" (skip-permissions) is above bash, so it must get the outbox
        instruction too, or its generated files never get posted back.
        """
        return rec.access in ("write", "bash", "all")

    def _begin_turn(
        self, rec: ThreadRecord
    ) -> tuple[tuple[str, ...], str, Optional[Path], dict[str, tuple[int, int]]]:
        """Set up attachment I/O for a turn.

        Returns ``(add_dirs, extra_system, outbox, snapshot)``:

        - ``add_dirs``: dirs to expose via ``--add-dir``. The inbound uploads
          dir is always included so a file a colleague drops into a *warm*
          window mid-thread stays readable (the dir was granted at launch).
        - ``extra_system``: outbox instruction appended to the persona
          (write/bash handles only).
        - ``outbox``: the thread's per-thread outbox dir, or None for read.
        - ``snapshot``: pre-turn file→mtime map of the outbox, for diffing.
        """
        uploads = self._uploads(rec)
        add_dirs: tuple[str, ...] = (str(uploads),)
        extra_system = ""
        outbox: Optional[Path] = None
        snapshot: dict[str, tuple[int, int]] = {}
        if self._can_write(rec):
            outbox = ensure_outbox(Path(rec.project_dir), rec.thread_key)
            extra_system = (
                "To hand a file back to the teammate, save it into this "
                f"outbox directory:\n{outbox}\nOnly files you place there are "
                "delivered to chat; nothing else you read or edit is sent. "
                "Prefer chat-friendly formats (Markdown, CSV, plain text)."
            )
            snapshot = snapshot_dir(outbox)
        return add_dirs, extra_system, outbox, snapshot

    def _end_turn(
        self, outbox: Optional[Path], snapshot: dict[str, tuple[int, int]]
    ) -> list[Path]:
        """Files the fork created/updated in its outbox during the turn."""
        if outbox is None:
            return []
        return changed_files(outbox, snapshot)

    def _cleanup_dirs(self, rec: Optional[ThreadRecord]) -> None:
        """Best-effort removal of a thread's upload + outbox directories."""
        if rec is None:
            return
        shutil.rmtree(
            uploads_dir_for(self._state_dir(), rec.thread_key),
            ignore_errors=True,
        )
        if rec.project_dir:
            shutil.rmtree(
                outbox_dir_for(Path(rec.project_dir), rec.thread_key),
                ignore_errors=True,
            )

    def forget(self, thread_key: str) -> None:
        """Drop the thread mapping and clean up its attachment dirs."""
        rec = self.store.remove(thread_key)
        self._cleanup_dirs(rec)

    def reap_idle(self) -> int:
        """Default: nothing to reap."""
        return 0


class HeadlessBackend(_BaseBackend):
    """`claude -p` per question; prompt on stdin, JSON result on stdout.

    Note: `--bare` is NOT added automatically — on subscription-auth setups
    it can break login ("Not logged in"), since it skips loading user
    configuration. Add it via [claude] headless_extra_args if your setup
    supports it.
    """

    name = "headless"

    def _expert_size(self, rec: ThreadRecord) -> int:
        """Byte size of the expert's transcript, or -1 if it can't be read."""
        path = (
            transcript_dir(Path(rec.project_dir), self._home(rec))
            / f"{rec.expert_session_id}.jsonl"
        )
        try:
            return path.stat().st_size
        except OSError:
            return -1

    def ask(self, thread_key: str, question: str) -> Answer:
        """Run one headless turn in the thread's fork and return the answer.

        The first turn forks the expert. A follow-up resumes the thread's
        fork, unless ``refresh_forks`` is on and the expert transcript has
        grown since that fork was taken: then it forks the expert afresh and
        prepends a recap of the thread's earlier Q&A.
        """
        rec = self._require_binding(thread_key)
        size = self._expert_size(rec)
        refresh = bool(
            rec.fork_session_id
            and self.cfg.refresh_forks
            and rec.fork_base_size > 0
            and size > rec.fork_base_size
        )
        fork = not rec.fork_session_id or refresh
        resume_id = rec.expert_session_id if fork else rec.fork_session_id
        prompt = question
        if refresh:
            prompt = (
                build_recap(rec.history, self.cfg.limits.recap_max_chars)
                + question
            )
        add_dirs, extra_system, outbox, snapshot = self._begin_turn(rec)
        pinned = is_http_thread(rec.thread_key)

        argv = [
            self.cfg.claude.binary,
            "-p",
            "--output-format",
            "json",
            *build_claude_flags(
                self.cfg,
                resume_id,
                fork,
                rec.access,
                add_dirs,
                extra_system,
                platform=rec.platform,
                force_read=pinned,
                extra_args=self.cfg.claude.headless_extra_args,
                local_cli=rec.thread_key.startswith("cli:"),
            ),
        ]
        env = self._env(rec)
        try:
            result = subprocess.run(
                argv,
                input=prompt,
                capture_output=True,
                text=True,
                cwd=rec.project_dir,
                env=env,
                timeout=self.cfg.limits.answer_timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            raise BackendError(
                f"Timed out after {self.cfg.limits.answer_timeout_s:.0f}s"
            ) from exc
        except OSError as exc:
            raise BackendError(f"Could not run claude: {exc}") from exc

        token = env.get("CLAUDE_CODE_OAUTH_TOKEN")

        def scrub(text: str) -> str:
            """Never relay a login to a chat or a log (before any cut)."""
            return text.replace(token, "***") if token else text

        if result.returncode != 0:
            tail = scrub((result.stderr or result.stdout or "").strip())[-500:]
            raise BackendError(f"claude exited {result.returncode}: {tail}")
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise BackendError(
                f"Unparseable claude output: {scrub(result.stdout)[:300]}"
            ) from exc
        if data.get("is_error"):
            raise BackendError(scrub(str(data.get("result", "unknown error")))[:500])

        fork_id = data.get("session_id") or resume_id
        rec.fork_session_id = fork_id
        # The size measured before this turn is the fork's base: the fork
        # copied at least that much. A fork of an unknown base (a thread
        # from before this was tracked) gets its baseline now.
        if fork or rec.fork_base_size <= 0:
            rec.fork_base_size = max(size, 0)
        text = str(data.get("result", "")).strip()
        if text:
            rec.history = trim_history(
                [*rec.history, {"q": question, "a": text}],
                self.cfg.limits.recap_max_chars,
            )
        self.store.upsert(rec)
        if not text:
            raise BackendError("Empty answer from claude")
        return Answer(
            text=text,
            fork_session_id=fork_id,
            new_thread=fork and not refresh,
            attachments=self._end_turn(outbox, snapshot),
            refreshed=refresh,
        )


class TmuxBackend(_BaseBackend):
    """Interactive forked sessions, one tmux window per thread."""

    name = "tmux"

    # A daemon restart applies its current tool configuration to remote windows.
    _policy_epoch = uuid.uuid4().hex

    def _window_policy(self, rec: ThreadRecord) -> str:
        """Identify windows launched with the current thread's permissions."""
        if rec.thread_key.startswith("cli:"):
            # Each local CLI turn starts a separate process.
            settings = json.dumps(asdict(self.cfg.claude), sort_keys=True)
            digest = hashlib.sha256(settings.encode()).hexdigest()
            return f"cli:{rec.access}:{digest}"
        if is_http_thread(rec.thread_key):
            return f"{self._policy_epoch}:http-read"
        return f"{self._policy_epoch}:chat:{rec.access}"

    def __init__(self, cfg: TunnelConfig, store: TunnelStore) -> None:
        """Bind to the dedicated tmux session named in the config."""
        super().__init__(cfg, store)
        self.tmux = TmuxSession(cfg.tmux_session)

    def _kill_stale_window(self, rec: ThreadRecord, window: str) -> bool:
        """Kill a window this thread launched under an older naming scheme.

        The turn overwrites ``rec.tmux_window``, so nothing would address
        the old window afterwards and its fork would keep running.

        Returns:
            Whether a window was killed.
        """
        if not rec.tmux_window or rec.tmux_window == window:
            return False
        self.tmux.kill_window(rec.tmux_window)
        return True

    def _drop_unpinned_window(self, rec: ThreadRecord, window: str) -> bool:
        """Kill a restricted window with an absent or incompatible launch policy.

        A warm window keeps the flags it launched with, and a window left by
        an older build can hold wider tools while the thread's stored access
        already reads ``read``, so no access change fires to kill it. Dropping
        it sends the turn down the cold-relaunch path, which applies the pin.

        Returns:
            Whether a window was killed.

        Raises:
            BackendError: The window survived the kill, so reusing it would
                answer with whatever tools it launched with.
        """
        if rec.access == "all" and not is_http_thread(rec.thread_key):
            return False
        if self.tmux.fork_policy(window) == self._window_policy(rec):
            return False
        self.tmux.kill_window(window)
        if self.tmux.window_alive(window):
            raise BackendError(
                f"Window {window} has incompatible tool permissions and survived "
                "the kill. Close it by hand."
            )
        return True

    def _on_access_changed(self, rec: ThreadRecord, old: str, new: str) -> None:
        """Kill the warm window so the next turn cold-relaunches the fork.

        ``ask`` resumes the SAME fork (``--resume <fork>``), but
        ``build_claude_flags`` only applies the new access flags on a cold
        launch — a warm window keeps what it launched with. Killing the window
        forces the next turn down the relaunch path, so the fork comes back
        with the new tools, same fork id, full context retained.
        """
        window = rec.tmux_window or _window_name(rec.handle, rec.thread_key)
        self.tmux.kill_window(window)

    def _launch(
        self,
        window: str,
        project_dir: str,
        resume_id: str,
        fork: bool,
        rec: ThreadRecord,
        initial_prompt: Optional[str] = None,
        add_dirs: tuple[str, ...] = (),
        extra_system: str = "",
    ) -> None:
        """Launch an interactive fork in `window`.

        `config_dir` pins the fork to the session's Claude config dir (via
        `CLAUDE_CONFIG_DIR`) so it finds the transcript and the folder's trust
        — essential when the daemon runs under a different config dir than the
        shared session (e.g. work vs personal).

        `add_dirs`/`extra_system` carry the attachment wiring (inbound upload
        dir to `--add-dir`, outbox instruction appended to the persona). They
        apply only on a cold launch; a warm window keeps what it launched with.

        With `initial_prompt`, the question is passed as claude's positional
        prompt argument, so claude auto-submits it once it is ready — no
        keystroke simulation, which sidesteps the slow-to-accept-input window
        right after a cold launch. Without it, we wait for the prompt to go
        idle (used only for warm reuse paths).
        """
        config_dir = rec.config_dir
        argv = [
            self.cfg.claude.binary,
            *build_claude_flags(
                self.cfg,
                resume_id,
                fork,
                rec.access,
                add_dirs,
                extra_system,
                platform=rec.platform,
                force_read=is_http_thread(rec.thread_key),
                extra_args=self.cfg.claude.tmux_extra_args,
                local_cli=rec.thread_key.startswith("cli:"),
            ),
        ]
        if initial_prompt is not None:
            # `--` ends option parsing so a prompt beginning with "-" (e.g.
            # "- how are you?") is taken as the positional prompt, not a CLI
            # flag (which would make claude die at launch with "invalid
            # option"). Verified: `claude … -- "- text"` submits "- text".
            argv += ["--", initial_prompt]
        prefix: list[str] = []
        if self.cfg.claude.unset_api_key:
            for var in AUTH_OVERRIDE_VARS:
                prefix += ["-u", var]
        if config_dir:
            prefix.append(f"CLAUDE_CONFIG_DIR={config_dir}")
        if prefix:
            argv = ["env", *prefix, *argv]
        if self.cfg.claude.auto_trust:
            self._pretrust(project_dir, config_dir)
        self.tmux.kill_window(window)
        self.tmux.new_window(
            window, shlex.join(argv), cwd=project_dir,
            policy=self._window_policy(rec),
        )
        if initial_prompt is None:
            ready = self.tmux.wait_for_idle(
                window, idle_s=2.5, timeout_s=self.cfg.limits.launch_timeout_s
            )
        else:
            ready = True
            time.sleep(2.0)  # let claude spin up; it auto-submits the prompt
        screen = self.tmux.capture(window, lines=40).lower()
        if "trust the files" in screen or "do you trust" in screen:
            self.tmux.kill_window(window)
            raise BackendError(
                "Project folder is not trusted and auto-trust did not take. "
                "Open it once in Claude and accept the prompt, or check "
                "[claude] auto_trust / trust_config_path."
            )
        if self.tmux.pane_dead(window):
            tail = self.tmux.capture(window, lines=30).strip()[-500:]
            self.tmux.kill_window(window)
            raise BackendError(f"claude exited at launch:\n{tail}")
        if not ready:
            raise BackendError(
                "Forked session did not become ready within "
                f"{self.cfg.limits.launch_timeout_s:.0f}s"
            )

    def _pretrust(self, project_dir: str, config_dir: str = "") -> None:
        """Best-effort: mark the project folder trusted before launching,
        in the same config dir the fork will use."""
        try:
            if self.cfg.claude.trust_config_path:
                path = Path(self.cfg.claude.trust_config_path).expanduser()
            elif config_dir:
                path = trust_config_path_for(config_dir)
            else:
                path = default_trust_config_path()
            # `project_dir` is already canonical (resolved by the caller), so
            # the trust key matches the cwd/transcript paths exactly.
            ensure_folder_trusted(Path(project_dir), path)
        except Exception:
            pass  # if it fails, the trust-dialog check below reports it

    def _fork_file(
        self, project_dir: Path, fork_id: str, claude_home: Optional[Path]
    ) -> Optional[Path]:
        """Locate a fork's transcript by session id."""
        for path in list_session_files(project_dir, claude_home):
            if path.stem == fork_id:
                return path
        return None

    def ask(self, thread_key: str, question: str) -> Answer:
        """Answer a question in the thread's fork.

        Cold paths (a new fork, or a follow-up whose window was reaped) launch
        with the question as claude's initial prompt — claude auto-submits it
        once ready, sidestepping the slow-startup keystroke problem. A warm
        follow-up window is reused by pasting + Enter. The answer is read from
        the fork's JSONL transcript either way.
        """
        rec = self._require_binding(thread_key)
        window = _window_name(rec.handle, thread_key)
        self._kill_stale_window(rec, window)
        # Resolve to the canonical path so the three things keyed on it agree
        # with the directory Claude actually runs in (its process.cwd() is
        # canonical): the launch cwd, the trust-config entry, and the
        # transcript-dir lookup. A symlinked project dir would otherwise make
        # the transcript lookup miss and re-trigger the trust dialog.
        project_dir = Path(rec.project_dir).resolve()
        home = self._home(rec)
        # Tag the turn with a unique ref so its answer marker can't collide
        # with a previous turn's. Attachment turns are the motivating case:
        # their prompt prefix is otherwise identical every time, so on a warm
        # follow-up or a reaped-window relaunch (both reuse a transcript that
        # already holds the earlier turn) extract_answer could match the old
        # turn and repost its stale answer. The ref is invisible to colleagues
        # (it rides on the prompt submitted to the fork, not the chat).
        prompt = f"[ref:{uuid.uuid4().hex[:8]}] {question}"
        marker = make_marker(prompt)
        fork = not rec.fork_session_id
        add_dirs, extra_system, outbox, snapshot = self._begin_turn(rec)

        if fork:
            before = {
                p.stem for p in list_session_files(project_dir, home)
            }
            self._launch(
                window,
                str(project_dir),
                rec.expert_session_id,
                fork=True,
                rec=rec,
                initial_prompt=prompt,
                add_dirs=add_dirs,
                extra_system=extra_system,
            )
            fork_file = wait_for_new_session_file(
                project_dir,
                before=before,
                exclude=self.store.known_fork_ids(),
                deadline=time.time() + 90,
                claude_home=home,
            )
            if fork_file is None:
                raise BackendError(
                    "Fork transcript did not appear — did the fork launch?"
                )
        else:
            fork_file = self._fork_file(project_dir, rec.fork_session_id, home)
            if fork_file is None:
                raise BackendError(
                    f"Fork transcript {rec.fork_session_id} not found"
                )
            relaunch = self._drop_unpinned_window(rec, window)
            if (
                not relaunch
                and self.tmux.window_alive(window)
                and not self.tmux.pane_dead(window)
            ):
                # Warm session: paste + Enter (no startup delay when warm).
                if not self.tmux.submit_text(window, prompt):
                    raise BackendError(
                        "Question pasted but never submitted (Enter not "
                        "accepted)."
                    )
            else:
                # Window was reaped — relaunch cold with the prompt arg.
                self._launch(
                    window,
                    str(project_dir),
                    rec.fork_session_id,
                    fork=False,
                    rec=rec,
                    initial_prompt=prompt,
                    add_dirs=add_dirs,
                    extra_system=extra_system,
                )

        deadline = time.time() + self.cfg.limits.answer_timeout_s
        while True:
            if time.time() > deadline:
                raise BackendError(
                    "Timed out waiting for the answer "
                    f"({self.cfg.limits.answer_timeout_s:.0f}s)"
                )
            if self.tmux.pane_dead(window):
                tail = self.tmux.capture(window, lines=30).strip()[-500:]
                raise BackendError(f"Forked session died:\n{tail}")
            complete, text = extract_answer(fork_file, marker)
            if complete and text:
                break
            time.sleep(2.0)

        rec.fork_session_id = fork_file.stem
        rec.tmux_window = window
        self.store.upsert(rec)
        return Answer(
            text=text.strip(),
            fork_session_id=fork_file.stem,
            new_thread=fork,
            attachments=self._end_turn(outbox, snapshot),
        )

    def forget(self, thread_key: str) -> None:
        """Drop the mapping, kill its window, and clean its attachment dirs."""
        rec = self.store.remove(thread_key)
        if rec is not None and rec.tmux_window:
            self.tmux.kill_window(rec.tmux_window)
        self._cleanup_dirs(rec)

    def reap_idle(self) -> int:
        """Kill windows idle longer than the configured TTL (backstop).

        A TTL of 0 (or less) disables reaping entirely — threads then live
        until closed with !done, ``forget``, or a server kill.
        """
        ttl_s = self.cfg.limits.pane_idle_ttl_min * 60
        if ttl_s <= 0:
            return 0
        reaped = 0
        for rec in self.store.all_records():
            # A legacy blank-backend record with a live window belongs to tmux.
            if (
                not rec.tmux_window
                or effective_backend(rec, self.name) != self.name
            ):
                continue
            if time.time() - rec.last_used < ttl_s:
                continue
            if self.tmux.window_alive(rec.tmux_window):
                self.tmux.kill_window(rec.tmux_window)
                reaped += 1
            rec.tmux_window = ""
            self.store.upsert(rec)
        return reaped


def make_backend(cfg: TunnelConfig, store: TunnelStore) -> Backend:
    """Instantiate the configured backend."""
    if cfg.backend == "headless":
        return HeadlessBackend(cfg, store)
    return TmuxBackend(cfg, store)


def effective_backend(rec: Optional[ThreadRecord], default: str) -> str:
    """The backend a record belongs to.

    Prefers the record's stored ``backend``. A legacy record that predates the
    ``backend`` field loads blank yet may still own a live ``tmux_window`` —
    treat those as ``tmux`` so an upgraded (now headless-default) daemon still
    reaps and cleans up their panes. Otherwise fall back to ``default`` (the
    current config's backend).
    """
    if rec is None:
        return default
    if rec.backend:
        return rec.backend
    if rec.tmux_window:
        return "tmux"
    return default


def backend_by_name(
    cfg: TunnelConfig,
    store: TunnelStore,
    name: str,
    cache: Optional[dict[str, Backend]] = None,
) -> Backend:
    """Build (and optionally cache) the backend for an explicit name.

    Lets cleanup/reaping target a record by its *stored* backend even when the
    daemon or CLI now defaults to a different one. Pass a shared ``cache`` to
    reuse instances across many records.
    """
    if cache is None:
        cache = {}
    backend = cache.get(name)
    if backend is None:
        backend = make_backend(replace(cfg, backend=name), store)
        cache[name] = backend
    return backend


def backend_for_record(
    cfg: TunnelConfig,
    store: TunnelStore,
    rec: Optional[ThreadRecord],
    cache: Optional[dict[str, Backend]] = None,
) -> Backend:
    """Backend matching a record's *own* backend, not the current config.

    One-off management commands (``forget``, ``forks``/``--manage``) and the
    daemon's close/reap paths load the config's default backend — now
    ``headless`` — yet a record's fork may run under ``tmux``. Cleaning that up
    with the headless backend would drop the JSON state while leaving the tmux
    window and its Claude process alive, so dispatch by ``rec.backend``
    (falling back to the config when a record has no recorded backend).
    """
    name = effective_backend(rec, cfg.backend)
    return backend_by_name(cfg, store, name, cache)
