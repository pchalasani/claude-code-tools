"""Configuration for voxtype.

Config lives at ``~/.config/voxtype/config.toml`` (TOML, stdlib
``tomllib``). CLI flags override file values; every field has a sensible
default so voxtype runs with no config file at all.
"""

from __future__ import annotations

import difflib
import math
import platform
import sys
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from .postprocess import (
    VALID_CONTEXTS,
    VALID_FORMATS,
    VALID_NEWLINES,
    VALID_PROVIDERS,
    VALID_STRUCTURES,
    VALID_STYLES,
)


def default_engine() -> str:
    """Best engine this machine can run out of the box.

    Apple Silicon gets the Apple-GPU MLX engine (best accuracy AND
    speed); everything else gets the CPU Parakeet engine (moonshine
    ships no Intel-macOS wheels, so it can't be the fallback).
    """
    if sys.platform == "darwin" and platform.machine() == "arm64":
        return "parakeet-mlx"
    return "parakeet"

# Legacy path from when this tool shipped as "voice-type" inside
# claude-code-tools; still honored so existing configs keep working.
_LEGACY_CONFIG_PATH = Path.home() / ".config" / "voice-type" / "config.toml"
_CONFIG_PATH = Path.home() / ".config" / "voxtype" / "config.toml"
DEFAULT_CONFIG_PATH = (
    _LEGACY_CONFIG_PATH
    if _LEGACY_CONFIG_PATH.exists() and not _CONFIG_PATH.exists()
    else _CONFIG_PATH
)

VALID_MODES = ("toggle", "vad", "wake")

VALID_ENGINES = ("moonshine", "parakeet", "parakeet-mlx")

VALID_SEGMENTATIONS = ("vad", "hold")

# Parakeet engines support the "hold" (whole-take) segmentation; the
# moonshine streaming engine does not.
_PARAKEET_ENGINES = ("parakeet", "parakeet-mlx")

# Sentinel `segmentation` default; resolved per engine/mode by
# default_segmentation() in Config.__post_init__.
_AUTO_SEGMENTATION = "auto"


def default_segmentation(engine: str, mode: str) -> str:
    """Best segmentation for an ``engine``/``mode`` combo.

    "hold" (record the whole take, transcribe on toggle-off — maximum
    accuracy, a single edit to undo) is the recommended default, but it
    only works with a parakeet engine in toggle mode; every other
    combination falls back to "vad" (per-pause typing), which is what the
    moonshine, wake, and vad paths require anyway.
    """
    if engine in _PARAKEET_ENGINES and mode == "toggle":
        return "hold"
    return "vad"


# Parakeet model builds published by k2-fsa (see engine_parakeet.MODELS).
VALID_PARAKEET_MODELS = ("v3-int8", "v2-fp16")

# Mirrors moonshine_voice.ModelArch; kept local so config validation
# doesn't require importing the (optional) moonshine dependency.
VALID_MODEL_ARCHS = (
    "tiny",
    "base",
    "tiny-streaming",
    "base-streaming",
    "small-streaming",
    "medium-streaming",
)

# Modifier keys that may serve as a double-tap toggle trigger. Must stay
# in sync with hotkey.DOUBLE_TAP_KEYS (a test enforces it); kept here so
# config validation never imports the (pynput-backed) hotkey module.
VALID_DOUBLE_TAP_KEYS = (
    "left_alt",
    "right_alt",
    "left_cmd",
    "right_cmd",
    "left_ctrl",
    "right_ctrl",
    "left_shift",
    "right_shift",
)


@dataclass
class Config:
    """Runtime settings for voxtype.

    Attributes:
        mode: Activation mode. "toggle" starts paused (hotkey starts
            dictation), "vad" starts dictating immediately, "wake" starts
            passive and activates on the wake word.
        ask_mode: Running plain ``voxtype`` (no arguments) in a terminal
            first asks whether to use toggle or always-on (hands-free)
            mode, with ``mode`` as the default answer. false skips the
            question; so does passing any argument, or ``mode = "wake"``.
        engine: Transcription backend: "parakeet-mlx" (default on
            Apple Silicon), "parakeet" (default elsewhere), or
            "moonshine" (requires the voxtype[moonshine] extra).
        segmentation: "vad" types each utterance when you pause;
            "hold" records everything between toggle-on and toggle-off
            and transcribes the whole take at once (full context, no
            mid-sentence chopping; parakeet + toggle mode only). Defaults
            to "hold" when the engine is parakeet-family and mode is
            "toggle" (see default_segmentation), else "vad".
        parakeet_model: Parakeet build: "v3-int8" (multilingual,
            ~490 MB) or "v2-fp16" (English, ~1.1 GB, higher precision).
        parakeet_threads: CPU threads for decoding (4 benchmarks
            fastest for v3-int8 on Apple Silicon; 8 helps v2-fp16).
        strip_fillers: Drop standalone filler words (uh, um, ...) from
            typed text.
        soften_swearing: Type "fucking" as "freaking", "fuck" as "hell"
            and "shit" as "stuff", whether or not LLM cleanup ran.
        overlay: Show the floating ghost indicator while recording
            (macOS only; ignored elsewhere). The ghost is hidden while
            paused/passive — its presence IS the recording indicator.
        overlay_flex: How much the ghost's face flexes/wobbles its
            shape (1.0 = default; higher = more flexible, calmer < 1.0).
        overlay_speed: Overall animation speed multiplier (1.0 =
            default; lower = slower/gentler motion).
        overlay_opacity: Whole-ghost opacity, 0.1 (barely there) to
            1.0 (as drawn). Lower it if the ghost hides text under it.
        keepalive_minutes: Re-decode a short silent clip after this
            many minutes without a decode (parakeet-mlx only). Under
            system-wide memory pressure macOS evicts an idle model to
            compressed memory/swap, and the next take then pays a
            multi-second page-in stall; the periodic throwaway decode
            keeps the model's ~1.7 GB recently-used so eviction is
            far less likely, and any page-in cost lands in an idle
            moment instead of on a take. 0 disables (default);
            max 1440 (a day).
        save_audio: Keep the audio of this many recent pieces in
            ~/.cache/voxtype/audio (parakeet engines), listed with their
            text in index.txt, to diagnose missing words. 0 (default)
            saves nothing.
        post_process: Clean each transcript with an LLM before typing
            it: punctuation, casing, self-corrections (and, with the
            cerebras provider, paragraphs and lists). Off by default;
            any failure types the raw transcript.
        post_process_provider: "s1-mini" (local "S1-mini" by
            "Superwhisper" via llama.cpp's llama-server) or "cerebras"
            (gpt-oss-120b over Cerebras's API — sends transcripts to an
            external service; needs CEREBRAS_API_KEY).
        post_process_format: Cerebras formatting mode: "auto"
            (paragraphs and lists when appropriate), "paragraphs" (no
            lists), or "minimal" (no added structure).
        post_process_newlines: How line breaks in cleaned text are
            typed: "shift_enter" (new line without submitting),
            "flatten" (one line), or "auto" (shift_enter for cerebras,
            flatten for s1-mini). A bare Enter is never typed.
        post_process_log_text: Log each take's before/after text.
        post_process_context_words: Cerebras only: send up to this many
            words of text typed in the last 30 minutes with each take,
            as context for spelling names and terms. 0 turns this off.
        post_process_cerebras_model: Cerebras model id.
        post_process_style: Control-line styling: casual, semi-casual,
            semi-formal, or formal.
        post_process_structure: "prose" or "lists".
        post_process_context: "general" or "email".
        post_process_timeout: Seconds a take may spend in cleanup before
            it is typed raw (0.5–60); 0 means the provider default
            (4 s for s1-mini, 2 s for cerebras).
        post_process_model: Path to a local GGUF; empty means download
            the pinned S1-mini Q4_K_M (~462 MiB) on first use.
        post_process_server: Name or path of the llama-server binary.
        model_arch: Moonshine model architecture name (moonshine engine
            only).
        language: Language tag understood by Moonshine (e.g. "en").
        hotkey: Global toggle hotkey in pynput syntax, e.g. "<ctrl>+;".
        double_tap_key: A second way to toggle recording, alongside
            ``hotkey``: tap this modifier key twice, alone (e.g.
            "right_alt" — the right Option key — for laptop use where
            a chord is awkward). One of VALID_DOUBLE_TAP_KEYS; empty
            disables. The key is never swallowed, so it keeps working
            as a modifier; macOS only.
        double_tap_ms: Maximum gap between the two taps, press to
            press, in milliseconds (50–2000).
        wake_word: Phrase that activates dictation in "wake" mode.
        wake_word_aliases: Alternate spellings the transcriber may
            produce for the wake word (e.g. "claud", "clawed"); any
            of them activates dictation too.
        stop_phrase: Spoken phrase that deactivates dictation. Only
            heard with VAD segmentation: a "hold" take is raw audio
            until toggle-off (nothing is transcribed mid-take), so in
            hold mode stop with the hotkey, or Esc to cancel.
        submit_phrases: Phrases that press Enter when spoken as an
            entire utterance (e.g. say "go" alone to submit); "send",
            "end it", "extend it", "standard" and the like are how the
            transcriber often hears "send it" said alone.
        submit_suffixes: Phrases that, ending an utterance, type the
            words before them and then press Enter ("fix the build,
            send it"); "senate", "senator" and "sendit" are how the
            transcriber often hears "send it".
        show_suffixes: Phrases that, ending an utterance, type the held
            text without pressing Enter, for review ("..., ok show");
            "ok sure", "ok shore", "ok shall we" and "ok so me" are how the
            transcriber often hears "ok show" and "ok show me"; a
            submit phrase then sends it.
        show_phrases: Phrases that act like a show phrase only when
            spoken as an entire utterance: "show me" alone, and mishearings
            of "ok show me" ("ok show you", "ok for me"), too common at the
            end of a sentence to be suffixes.
        wait_for_submit: Hands-free mode ("vad") only: hold the text
            back until a submit phrase or suffix, then clean and type
            it all at once. False types each piece at every pause.
        idle_timeout: Seconds of silence after which "wake" mode re-arms.
        held_gap: Hands-free hold only: when you start talking again
            after a silence longer than this many seconds, with text
            still held from before it, the ghost shows a note that the
            old text is kept (Shift+Esc drops it). 0 turns this off.
        held_max_words: Hands-free hold only: releasing more than this
            many held words asks first: Enter types all, L only the
            last piece, Esc none. What is not typed is saved to
            ``dropped.txt`` next to the config. 0 turns this off.
        trailing_space: Append a space after each typed utterance.
        sounds: Play a system sound on activate/deactivate (macOS).
        sound_start: Sound when recording starts — a macOS system
            sound name (see /System/Library/Sounds) or a file path.
        sound_stop: Sound when recording stops (same forms).
        copy_to_clipboard: Also place each dictation session's text on
            the clipboard (overwrites it per utterance).
        paste_hotkey: Optional global chord (e.g. "<cmd>+<ctrl>+v")
            that types the LAST session's transcript at the cursor —
            rescues dictation that went to the wrong window. Empty
            disables.
        cancel_hotkey: Chord that cancels a recording in progress,
            discarding everything (default Escape). Only intercepted
            WHILE recording, and never in hands-free mode ("vad");
            otherwise the key passes through to the focused app. Empty
            disables.
        discard_hotkey: Hands-free mode ("vad") only: chord that throws
            away everything held since the last submit, types nothing,
            and keeps listening (default Shift+Escape). Passes through
            to the focused app when not listening. Empty disables.
    """

    mode: str = "toggle"
    ask_mode: bool = True
    engine: str = field(default_factory=default_engine)
    # "auto" is a sentinel resolved in __post_init__ to the best
    # segmentation for the resolved engine/mode (hold for parakeet +
    # toggle, else vad). An explicit "vad"/"hold" is left untouched.
    segmentation: str = _AUTO_SEGMENTATION
    parakeet_model: str = "v3-int8"
    parakeet_threads: int = 4
    mlx_model: str = "mlx-community/parakeet-tdt-0.6b-v3"
    strip_fillers: bool = True
    soften_swearing: bool = False
    overlay: bool = True
    overlay_flex: float = 1.0
    overlay_speed: float = 1.0
    overlay_opacity: float = 1.0
    keepalive_minutes: float = 0.0
    save_audio: int = 0
    post_process: bool = False
    post_process_provider: str = "s1-mini"
    post_process_format: str = "auto"
    post_process_newlines: str = "auto"
    post_process_log_text: bool = True
    post_process_context_words: int = 300
    post_process_cerebras_model: str = "gpt-oss-120b"
    post_process_style: str = "semi-formal"
    post_process_structure: str = "prose"
    post_process_context: str = "general"
    post_process_timeout: float = 0.0
    post_process_model: str = ""
    post_process_server: str = "llama-server"
    model_arch: str = "medium-streaming"
    language: str = "en"
    hotkey: str = "<ctrl>+;"
    double_tap_key: str = ""
    double_tap_ms: float = 400
    wake_word: str = "claude"
    wake_word_aliases: list[str] = field(default_factory=list)
    stop_phrase: str = "stop listening"
    submit_phrases: list[str] = field(
        default_factory=lambda: [
            "over", "go", "submit", "send", "end it", "sunday", "said it",
            "so neat", "extend it", "extended", "stand it", "ascend it",
            "standard",
        ]
    )
    submit_suffixes: list[str] = field(
        default_factory=lambda: [
            "ok go", "okay go", "now go", "go do it", "go to it",
            "send it", "senate", "senator", "senators", "sendit",
            "over and out",
        ]
    )
    show_suffixes: list[str] = field(
        default_factory=lambda: [
            "ok show", "okay show", "ok sure", "okay sure", "ok show me",
            "okay show me", "ok shall we", "okay shall we", "ok so me",
            "okay so me", "ok shore", "okay shore", "now show me",
            "type it", "tap it",
        ]
    )
    show_phrases: list[str] = field(
        default_factory=lambda: [
            "show me", "ok show you", "okay show you", "ok for me", "okay for me",
        ]
    )
    wait_for_submit: bool = True
    idle_timeout: float = 20.0
    held_gap: float = 600.0
    held_max_words: int = 300
    trailing_space: bool = True
    sounds: bool = True
    sound_start: str = "Glass"
    sound_stop: str = "Bottle"
    copy_to_clipboard: bool = False
    paste_hotkey: str = ""
    cancel_hotkey: str = "<esc>"
    discard_hotkey: str = "<shift>+<esc>"

    def __post_init__(self) -> None:
        # Resolve the smart segmentation default now that engine and mode
        # are known (either may have been overridden). Leaves an explicit
        # "vad"/"hold" from the config file or a flag untouched.
        if self.segmentation == _AUTO_SEGMENTATION:
            self.segmentation = default_segmentation(self.engine, self.mode)

    def validate(self) -> None:
        """Raise ``ValueError`` if any field has an invalid type or value.

        Every field is type-checked before it is dereferenced, so junk
        values (None, wrong types) raise a descriptive ``ValueError``
        rather than an ``AttributeError``/``TypeError``.
        """
        if self.mode not in VALID_MODES:
            raise ValueError(
                f"invalid mode {self.mode!r}; must be one of {VALID_MODES}"
            )
        if self.engine not in VALID_ENGINES:
            raise ValueError(
                f"invalid engine {self.engine!r}; "
                f"must be one of {VALID_ENGINES}"
            )
        if self.segmentation not in VALID_SEGMENTATIONS:
            raise ValueError(
                f"invalid segmentation {self.segmentation!r}; "
                f"must be one of {VALID_SEGMENTATIONS}"
            )
        if self.segmentation == "hold" and (
            self.engine not in _PARAKEET_ENGINES
            or self.mode != "toggle"
        ):
            raise ValueError(
                'segmentation "hold" requires a parakeet engine and '
                'mode "toggle" (wake/vad modes need per-utterance VAD)'
            )
        if self.parakeet_model not in VALID_PARAKEET_MODELS:
            raise ValueError(
                f"invalid parakeet_model {self.parakeet_model!r}; "
                f"must be one of {VALID_PARAKEET_MODELS}"
            )
        if (
            not isinstance(self.parakeet_threads, int)
            or isinstance(self.parakeet_threads, bool)
            or not 1 <= self.parakeet_threads <= 32
        ):
            raise ValueError(
                "parakeet_threads must be an integer between 1 and 32"
            )
        if self.model_arch not in VALID_MODEL_ARCHS:
            raise ValueError(
                f"invalid model_arch {self.model_arch!r}; "
                f"must be one of {VALID_MODEL_ARCHS}"
            )
        if not isinstance(self.mlx_model, str) or not self.mlx_model.strip():
            raise ValueError(
                f"mlx_model must be a non-empty string (a HuggingFace "
                f"model id), got {self.mlx_model!r}"
            )
        for name in (
            "strip_fillers", "soften_swearing", "trailing_space",
            "wait_for_submit", "sounds", "overlay", "post_process",
            "post_process_log_text",
        ):
            value = getattr(self, name)
            if not isinstance(value, bool):
                raise ValueError(
                    f"{name} must be a boolean (true/false), "
                    f"got {value!r}"
                )
        for name in ("language", "hotkey", "wake_word", "stop_phrase"):
            value = getattr(self, name)
            if not isinstance(value, str):
                raise ValueError(
                    f"{name} must be a string, got {value!r}"
                )
        for name in ("overlay_flex", "overlay_speed"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(
                value, (int, float)
            ):
                raise ValueError(f"{name} must be a number, got {value!r}")
            if not 0.0 <= value <= 5.0:
                raise ValueError(
                    f"{name} must be between 0 and 5, got {value!r}"
                )
        if (
            isinstance(self.overlay_opacity, bool)
            or not isinstance(self.overlay_opacity, (int, float))
            or (
                isinstance(self.overlay_opacity, float)
                and not math.isfinite(self.overlay_opacity)
            )
            or not 0.1 <= self.overlay_opacity <= 1.0
        ):
            raise ValueError(
                "overlay_opacity must be a number between 0.1 and 1.0, "
                f"got {self.overlay_opacity!r}"
            )
        if not isinstance(self.double_tap_key, str) or (
            self.double_tap_key and
            self.double_tap_key not in VALID_DOUBLE_TAP_KEYS
        ):
            raise ValueError(
                f"double_tap_key must be empty or one of "
                f"{VALID_DOUBLE_TAP_KEYS}, got {self.double_tap_key!r}"
            )
        if (
            isinstance(self.double_tap_ms, bool)
            or not isinstance(self.double_tap_ms, (int, float))
            or (
                isinstance(self.double_tap_ms, float)
                and not math.isfinite(self.double_tap_ms)
            )
            or not 50 <= self.double_tap_ms <= 2000
        ):
            raise ValueError(
                "double_tap_ms must be a number of milliseconds between "
                f"50 and 2000, got {self.double_tap_ms!r}"
            )
        if isinstance(self.keepalive_minutes, bool) or not isinstance(
            self.keepalive_minutes, (int, float)
        ):
            raise ValueError(
                f"keepalive_minutes must be a number of minutes, "
                f"got {self.keepalive_minutes!r}"
            )
        if isinstance(self.keepalive_minutes, float) and not math.isfinite(
            self.keepalive_minutes
        ):
            # TOML accepts nan/inf literals; NaN would make the idle
            # comparison permanently false, silently disabling the
            # feature while looking enabled.
            raise ValueError(
                f"keepalive_minutes must be finite, "
                f"got {self.keepalive_minutes!r}"
            )
        if not 0 <= self.keepalive_minutes <= 1440:
            # The upper bound also keeps huge TOML integers out of the
            # engine, where float(minutes) * 60.0 would overflow.
            raise ValueError(
                "keepalive_minutes must be between 0 and 1440 "
                "(a day); 0 disables"
            )
        if (
            isinstance(self.save_audio, bool)
            or not isinstance(self.save_audio, int)
            or not 0 <= self.save_audio <= 1000
        ):
            raise ValueError(
                "save_audio must be a whole number from 0 to 1000, "
                f"got {self.save_audio!r}"
            )
        self._validate_post_process()
        if self.mode == "wake" and not self.wake_word.strip():
            raise ValueError('mode "wake" requires a non-empty wake_word')
        if isinstance(self.idle_timeout, bool) or not isinstance(
            self.idle_timeout, (int, float)
        ):
            raise ValueError(
                f"idle_timeout must be a number of seconds, "
                f"got {self.idle_timeout!r}"
            )
        if isinstance(self.idle_timeout, float) and not math.isfinite(
            self.idle_timeout
        ):
            # TOML accepts nan/inf literals; NaN would make the wake-mode
            # expiry comparison permanently false and infinity would
            # silently disable re-arming. Only floats can be non-finite:
            # Python ints are always finite, and math.isfinite() would
            # raise OverflowError on ints too large for a float.
            raise ValueError(
                f"idle_timeout must be finite, got {self.idle_timeout!r}"
            )
        if self.idle_timeout <= 0:
            raise ValueError("idle_timeout must be positive")
        for name in (
            "submit_phrases", "submit_suffixes", "show_suffixes",
            "show_phrases",
        ):
            value = getattr(self, name)
            if not isinstance(value, list) or any(
                not isinstance(p, str) or not p.strip() for p in value
            ):
                raise ValueError(
                    f"{name} must be a list of non-empty strings"
                )
        if not isinstance(self.wake_word_aliases, list) or any(
            not isinstance(p, str) or not p.strip()
            for p in self.wake_word_aliases
        ):
            raise ValueError(
                "wake_word_aliases must be a list of non-empty strings"
            )
        for field_name in (
            "sound_start",
            "sound_stop",
            "paste_hotkey",
            "cancel_hotkey",
            "discard_hotkey",
        ):
            if not isinstance(getattr(self, field_name), str):
                raise ValueError(f"{field_name} must be a string")
        if not isinstance(self.copy_to_clipboard, bool):
            raise ValueError("copy_to_clipboard must be a boolean")
        if not isinstance(self.ask_mode, bool):
            raise ValueError("ask_mode must be a boolean")
        words = self.post_process_context_words
        if isinstance(words, bool) or not isinstance(words, int) or words < 0:
            raise ValueError(
                "post_process_context_words must be a whole number >= 0"
            )
        for name in ("held_gap", "held_max_words"):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or value < 0
            ):
                raise ValueError(f"{name} must be a number >= 0")


    def _validate_post_process(self) -> None:
        """Validate the ``post_process_*`` fields (see ``validate``)."""
        for name, valid in (
            ("post_process_style", VALID_STYLES),
            ("post_process_structure", VALID_STRUCTURES),
            ("post_process_context", VALID_CONTEXTS),
            ("post_process_provider", VALID_PROVIDERS),
            ("post_process_format", VALID_FORMATS),
            ("post_process_newlines", VALID_NEWLINES),
        ):
            value = getattr(self, name)
            # The model was trained on exactly these values; anything
            # else risks hallucinated output.
            if value not in valid:
                raise ValueError(
                    f"invalid {name} {value!r}; must be one of {valid}"
                )
        t = self.post_process_timeout
        if (
            isinstance(t, bool)
            or not isinstance(t, (int, float))
            or (isinstance(t, float) and not math.isfinite(t))
            or not (t == 0 or 0.5 <= t <= 60)
        ):
            raise ValueError(
                "post_process_timeout must be 0 (provider default) or a "
                f"number of seconds between 0.5 and 60, got {t!r}"
            )
        if (
            not isinstance(self.post_process_cerebras_model, str)
            or not self.post_process_cerebras_model.strip()
        ):
            raise ValueError(
                "post_process_cerebras_model must be a non-empty string"
            )
        if not isinstance(self.post_process_model, str):
            raise ValueError("post_process_model must be a string")
        if (
            not isinstance(self.post_process_server, str)
            or not self.post_process_server.strip()
        ):
            raise ValueError("post_process_server must be a non-empty string")


_TRUE_WORDS = ("true", "yes", "on", "1")
_FALSE_WORDS = ("false", "no", "off", "0")


def _convert_set_value(key: str, kind: str, raw: str) -> Any:
    """Convert one ``--set`` value to the type of config field ``key``.

    Args:
        key: Config field name (underscore form).
        kind: The field's annotation as a string, e.g. ``"bool"``.
        raw: The text after ``=``.

    Returns:
        The value as the field's type.

    Raises:
        ValueError: If ``raw`` can't be read as that type.
    """
    text = raw.strip()
    if kind == "bool":
        if text.lower() in _TRUE_WORDS:
            return True
        if text.lower() in _FALSE_WORDS:
            return False
        raise ValueError(f"--set {key}: expected true or false, got {raw!r}")
    try:
        if kind == "int":
            return int(text)
        if kind == "float":
            return float(text)
    except ValueError:
        raise ValueError(
            f"--set {key}: expected a number, got {raw!r}"
        ) from None
    if kind.startswith("list"):
        if text.startswith("["):
            try:
                return tomllib.loads(f"v = {text}")["v"]
            except tomllib.TOMLDecodeError as e:
                raise ValueError(f"--set {key}: bad list {raw!r}: {e}") from None
        return [part.strip() for part in text.split(",") if part.strip()]
    return raw


def parse_set_overrides(items: list[str] | None) -> dict[str, Any]:
    """Turn ``--set KEY=VALUE`` items into config overrides.

    Each item works like the line ``KEY = VALUE`` in the config file.
    ``KEY`` may use hyphens or underscores. The value is read as the
    field's type: booleans accept true/false/yes/no/on/off/1/0, lists
    take comma-separated items or a TOML array, and strings are taken
    as written. Later items win over earlier ones.

    Args:
        items: Raw ``KEY=VALUE`` strings, or ``None``.

    Returns:
        Field name to converted value.

    Raises:
        ValueError: On a missing ``=``, an unknown key, or a bad value.
    """
    kinds = {f.name: str(f.type) for f in fields(Config)}
    out: dict[str, Any] = {}
    for item in items or []:
        key, sep, raw = item.partition("=")
        if not sep:
            raise ValueError(f"--set expects KEY=VALUE, got {item!r}")
        name = key.strip().replace("-", "_")
        if name not in kinds:
            close = difflib.get_close_matches(name, kinds, n=1)
            hint = f" (did you mean {close[0]}?)" if close else ""
            raise ValueError(f"--set: unknown config key {key!r}{hint}")
        out[name] = _convert_set_value(name, kinds[name], raw)
    return out


def load_config(
    path: Path | None = None, overrides: dict[str, Any] | None = None
) -> Config:
    """Load config from TOML, apply overrides, and validate.

    Args:
        path: Config file path; defaults to ``DEFAULT_CONFIG_PATH``. A
            missing file is fine (defaults are used). Passing an explicit
            path that doesn't exist is an error.
        overrides: Field values (e.g. from CLI flags) that take precedence
            over the file. ``None`` values are ignored.

    Returns:
        A validated ``Config``.
    """
    explicit = path is not None
    path = path or DEFAULT_CONFIG_PATH
    data: dict[str, Any] = {}
    if path.exists():
        with open(path, "rb") as f:
            data = tomllib.load(f)
    elif explicit:
        raise FileNotFoundError(f"config file not found: {path}")

    for key in _RETIRED_KEYS:
        data.pop(key, None)
    known = {f.name for f in fields(Config)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(
            f"unknown config keys in {path}: {sorted(unknown)}"
        )
    if overrides:
        data.update({k: v for k, v in overrides.items() if v is not None})
    cfg = Config(**data)
    cfg.validate()
    return cfg


# Keys from earlier releases that no longer do anything; a config that
# still sets one keeps loading.
_RETIRED_KEYS = ("held_check_words",)


def sample_config() -> str:
    """Return a commented sample config file as a string."""
    return f'''\
# voxtype configuration (~/.config/voxtype/config.toml)
# Every key is optional; the values below are the defaults.

# Activation mode:
#   "toggle" - start paused; the hotkey starts/stops dictation
#   "vad"    - start dictating immediately (hands-free; text waits for
#              a submit phrase, see wait_for_submit)
#   "wake"   - start passive; saying the wake word starts dictation
mode = "toggle"

# Plain `voxtype` (no arguments) first asks: toggle or always-on? The
# answer above is the default. false starts in `mode` without asking.
ask_mode = true

# Transcription backend (default: the best this machine can run):
#   "parakeet-mlx" - Parakeet-TDT 0.6b v3 on the Apple GPU via MLX:
#                    fp16 accuracy at ~40x realtime — best accuracy
#                    AND speed (default on Apple Silicon)
#   "parakeet"     - Parakeet-TDT 0.6b v3 on CPU via sherpa-onnx
#                    (default elsewhere; ~490 MB download)
#   "moonshine"    - Moonshine streaming models (needs the
#                    voxtype[moonshine] extra; no Intel-macOS build)
engine = "{default_engine()}"

# HuggingFace model id for the parakeet-mlx engine.
mlx_model = "mlx-community/parakeet-tdt-0.6b-v3"

# How speech becomes text (parakeet engine, toggle mode only):
#   "vad"  - each utterance types when you pause
#   "hold" - record from toggle-on to toggle-off, transcribe the whole
#            take at once: full context, no mid-sentence chopping
# Left UNSET so the smart default applies: "hold" for a parakeet engine
# in toggle mode, otherwise "vad" — this stays valid if you later change
# mode/engine below. Uncomment one to pin it ("hold" needs a parakeet
# engine + toggle mode):
# segmentation = "hold"
# segmentation = "vad"

# Parakeet build: "v3-int8" (multilingual, ~490 MB download) or
# "v2-fp16" (English-only, ~1.1 GB, higher precision = better accuracy)
parakeet_model = "v3-int8"

# CPU threads for Parakeet decoding. 4 is fastest for v3-int8 on
# Apple Silicon (~32x realtime); v2-fp16 benefits from 8 (~16x).
parakeet_threads = 4

# Floating ghost indicator (macOS): shown ONLY while recording — a
# little blue ghost whose mouth opens with your voice; hidden when
# paused/waiting. Click-through; never steals focus.
overlay = true
# How much the ghost's face flexes its shape (higher = more flexible).
overlay_flex = 1.0
# Overall animation speed (lower = slower, gentler motion).
overlay_speed = 1.0
# Whole-ghost opacity, 0.1–1.0. Lower it (e.g. 0.6) if the ghost hides
# the text underneath it.
overlay_opacity = 1.0

# Remove standalone filler words (uh, um, ...) from typed text.
strip_fillers = true

# Type "fucking", "fuck" and "shit" as "freaking", "hell" and "stuff".
soften_swearing = false

# Keep the model's memory warm (parakeet-mlx only): after this many
# minutes without a decode, quietly decode a short silent clip so the
# idle model stays recently-used and macOS is far less likely to
# evict it to swap — otherwise the first take after a long pause can
# stall for seconds paging it back in. Keeps ~1.7 GB in active use.
# 0 disables; max 1440 (a day). Trade-off: the keepalive briefly
# pauses capture (~0.2 s on a warm model); it avoids takes and waits
# 30 s after any hotkey, but a press landing exactly as it starts can
# clip the first moment of dictation.
keepalive_minutes = 0.0

# Keep the audio of this many recent pieces in ~/.cache/voxtype/audio
# (text in index.txt), to find out why words went missing. 0: off.
save_audio = 0

# Optional LLM cleanup of each transcript before it is typed:
# punctuation, casing, dropped self-corrections ("Tuesday, I mean
# Wednesday" -> "Wednesday"). Any failure, timeout, or suspicious
# output types the raw transcript. Submit/stop phrases are matched on
# the raw text, before cleanup.
post_process = false
# Provider:
#   "s1-mini"  - local "S1-mini" by "Superwhisper" (Apache-2.0, English
#                only) via llama.cpp's llama-server (`brew install
#                llama.cpp`); ~462 MiB model downloaded on first use.
#   "cerebras" - gpt-oss-120b via Cerebras's API: also splits long
#                dictations into paragraphs and lists. SENDS EACH
#                TRANSCRIPT TO AN EXTERNAL SERVICE; needs the
#                CEREBRAS_API_KEY environment variable.
post_process_provider = "s1-mini"
# Cerebras formatting: auto (paragraphs + lists when appropriate) |
# paragraphs (no lists) | minimal (no added structure)
post_process_format = "auto"
# Line breaks in cleaned text: "shift_enter" types them as Shift+Enter
# (a new line without sending, in chat apps and editors); "flatten"
# types everything on one line; "auto" = shift_enter for cerebras,
# flatten for s1-mini. Use "flatten" if you dictate into a plain shell,
# where Shift+Enter acts like Enter. A bare Enter is never typed
# mid-take.
post_process_newlines = "auto"
# Log each take's full before/after text (false: timings only).
post_process_log_text = true
# Cerebras: send up to this many words of what you typed in the last
# 30 minutes (usually your previous message or two) with each take, so
# names and terms are spelled the same way. 0 turns this off.
post_process_context_words = 300
# Cerebras model id.
post_process_cerebras_model = "gpt-oss-120b"
# Styling (s1-mini): casual | semi-casual | semi-formal | formal
post_process_style = "semi-formal"
# Structure (s1-mini): prose | lists ("lists" puts "first...,
# second..." items on numbered lines)
post_process_structure = "prose"
# Context (s1-mini): general | email
post_process_context = "general"
# Seconds a take may spend in cleanup before it is typed raw; 0 means
# the provider default (4 s for s1-mini, 2 s for cerebras).
post_process_timeout = 0.0
# Path to a local GGUF instead of the pinned download (empty = default).
post_process_model = ""
# llama-server binary name or path.
post_process_server = "llama-server"

# Moonshine model: tiny | base | tiny-streaming | base-streaming |
# small-streaming | medium-streaming (most accurate; ~245M params)
model_arch = "medium-streaming"

# Language tag (e.g. "en", "es", "ja"). Non-English models are under
# the non-commercial Moonshine Community License.
language = "en"

# Global toggle hotkey, pynput syntax. Examples: "<ctrl>+;",
# "<ctrl>+<alt>+d", "<cmd>+<shift>+v"
hotkey = "<ctrl>+;"

# A second way to toggle recording (macOS): tap a modifier key twice,
# on its own — handy on the laptop keyboard where a chord is awkward.
# One of: left_alt right_alt left_cmd right_cmd left_ctrl right_ctrl
# left_shift right_shift ("alt" is the Option key). The key still works
# normally as a modifier. Empty disables.
double_tap_key = ""
# Max gap between the two taps, press to press, in milliseconds.
double_tap_ms = 400

# Wake word / stop phrase. The wake word is used in "wake" mode; the
# stop phrase deactivates dictation wherever utterances are
# transcribed as you pause (segmentation "vad"). A "hold" take is raw
# audio until toggle-off — no phrase can be heard mid-take — so stop
# with the hotkey (or Esc to cancel) instead. Matching is case- and
# punctuation-insensitive.
wake_word = "claude"

# Alternate spellings the transcriber may produce for your wake word --
# check the terminal's 'heard (awaiting wake word)' lines and add
# whatever it actually printed, e.g.:
# wake_word_aliases = ["claud", "clod", "clawed"]
wake_word_aliases = []

stop_phrase = "stop listening"

# Saying one of these as an ENTIRE utterance (pause, say it, pause)
# presses Enter in the focused app -- e.g. to submit a prompt. "send",
# "end it", "extend it", "standard" and the like are how the transcriber
# often hears "send it" said alone. Set to [] to disable.
submit_phrases = ["over", "go", "submit", "send", "end it", "sunday", "said it",
    "so neat", "extend it", "extended", "stand it", "ascend it", "standard"]

# Ending a dictation with one of these types the words before it, then
# presses Enter -- no pause needed: "fix the build, send it".
# Set to [] to disable.
submit_suffixes = [
    "ok go", "okay go", "now go", "go do it", "go to it", "send it",
    "senate", "senator", "senators", "sendit", "over and out",
]

# Hands-free mode: ending with one of these types the held text WITHOUT
# Enter, so you can review it; then say a submit phrase ("go") to send.
# "ok sure", "ok shore", "ok shall we" and "ok so me" are how the
# transcriber often hears "ok show" and "ok show me".
show_suffixes = [
    "ok show", "okay show", "ok sure", "okay sure", "ok show me",
    "okay show me", "ok shall we", "okay shall we", "ok so me",
    "okay so me", "ok shore", "okay shore", "now show me", "type it",
    "tap it",
]

# Like show_suffixes, but only as an ENTIRE utterance ("show me" alone,
# mishearings of "ok show me"): too common at the end of a sentence.
show_phrases = ["show me", "ok show you", "okay show you", "ok for me", "okay for me"]

# Hands-free mode ("vad") only: hold the text back until you say a
# submit phrase or suffix, then clean and type it all at once, so pauses
# to think never split it. Ctrl+; or "stop listening" types what is held
# without Enter. false types each piece at every pause.
wait_for_submit = true

# Hands-free hold: starting to talk after more than this many seconds
# of silence, with words still held from before, shows a note on the
# ghost that they are kept (Shift+Esc drops them). 0 turns this off.
held_gap = 600.0

# Hands-free hold: before typing more than this many held words (say,
# the TV it heard while you were away), a prompt above the ghost asks:
# Enter types all, L only your last part, Esc none. What is not typed
# is saved to dropped.txt next to this file. 0 turns this off.
held_max_words = 300

# In "wake" mode, go back to passive after this many seconds of silence.
idle_timeout = 20.0

# Append a space after each typed utterance.
trailing_space = true

# Chimes when recording toggles on/off (macOS only). Set sounds = false
# to turn the toggle chimes off entirely (or run with --no-sounds). The
# sound_start/sound_stop names are system sounds from
# /System/Library/Sounds (Glass, Hero, Ping, Tink, Bottle, ...) or
# absolute paths to audio files.
sounds = true          # false = silent (no chime on start/stop)
sound_start = "Glass"
sound_stop = "Bottle"

# Also keep each dictation session's text on the clipboard.
copy_to_clipboard = false

# Optional global chord that RE-TYPES the last session's transcript at
# the cursor — rescues dictation typed into the wrong window. Empty
# string disables.
paste_hotkey = ""

# Cancel a recording in progress, discarding everything. Only
# intercepted WHILE recording, and never in hands-free mode ("vad");
# otherwise the key reaches the focused app normally. Empty string
# disables.
cancel_hotkey = "<esc>"

# Hands-free mode ("vad") only: throw away everything held since the last
# submit, type nothing, keep listening. Empty disables.
discard_hotkey = "<shift>+<esc>"
'''


def write_sample_config(path: Path | None = None, force: bool = False) -> Path:
    """Write the sample config to ``path``, creating parent dirs.

    Args:
        path: Destination; defaults to ``DEFAULT_CONFIG_PATH``.
        force: Overwrite an existing file.

    Returns:
        The path written.
    """
    path = path or DEFAULT_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    if force:
        path.write_text(sample_config())
        return path
    try:
        # Exclusive create: an exists-then-write sequence would silently
        # overwrite a config created concurrently between the two steps.
        with open(path, "x") as f:
            f.write(sample_config())
    except FileExistsError:
        raise FileExistsError(
            f"{path} exists (use --force to overwrite)"
        ) from None
    return path
