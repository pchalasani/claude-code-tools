"""The commented sample config file that ``voxtype --init`` writes."""

from __future__ import annotations

from pathlib import Path

from .config import DEFAULT_CONFIG_PATH, default_engine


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

# Hands-free with wait_for_submit only. pause_hotkey pauses and resumes
# listening; once it is set, the main hotkey submits instead (types what
# is held, then Enter). show_hotkey types what is held without Enter.
# Examples: "<ctrl>+<shift>+;" and "<ctrl>+.". Empty disables.
pause_hotkey = ""
show_hotkey = ""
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
