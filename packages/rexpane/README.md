# rexpane — find the right agent pane in Rex

`rexpane` is an add-on for [Rex](https://www.superlogical.com/rex), the terminal
app from Superlogical. It finds the Rex pane where a coding agent is already
working on what you need, and jumps to it. You need Rex to use it.

Press a key in Rex, type what you want to do, and pick from the two or three
closest agent panes. Rex goes straight to that pane, even when it runs on
another machine. If nothing fits, the list offers a new session instead.

It is for people who run many Claude Code, Codex or Pi sessions in Rex and lose
track of which pane is doing what. Those agents already report their state to
Rex; rexpane reads those reports and the end of each agent's screen. It needs no
hooks in your agents and no changes to your sessions.

## Quick start

You need Rex and [uv](https://docs.astral.sh/uv/). You don't need a config file,
an API key or a model.

1. Install it:

   ```bash
   uv tool install rexpane
   ```

2. Leave this running in a Rex pane. It keeps the list of agent panes fresh:

   ```bash
   rexpane refresh --watch 60
   ```

3. Add the key to Rex:

   ```bash
   rexpane lua --install --key cmd+shift+j   # writes ~/.config/rex/rexpane.lua
   echo 'require("rexpane")' >> ~/.config/rex/init.lua
   rex config reload
   ```

Now press Cmd+Shift+J in Rex and type what you want to do.

This finds panes by the words they share with what you typed. Everything below
is optional.

## Optional: better matches with Gemini

With a Gemini API key, Google's Gemini Decision 1 model picks the panes instead.
In our test on 25 real panes it put the right one first 12 times out of 12;
shared words managed 7.

1. Get a key from [Google AI Studio](https://aistudio.google.com/apikey) and put
   the line `GEMINI_API_KEY=...` in a file only you can read.
2. Create `~/.config/rexpane/config.toml`:

   ```toml
   [ranker]
   kind = "gemini"
   env_file = "/Users/me/.config/rexpane/gemini.env"
   ```

If the key is missing or Gemini doesn't answer, rexpane goes back to shared words
and says why. This sends shortened screen text from your agent panes to Google;
see [Privacy](#privacy).

## Optional: more than one machine

Run the refresh on one machine that is always on, and list every machine in its
`~/.config/rexpane/config.toml`:

```toml
[[hosts]]
name = "studio"               # this machine

[[hosts]]
name = "laptop"
ssh = "laptop"                # run rex there over SSH
rex = "/Users/me/.local/bin/rex"

[[hosts]]
name = "work"
ssh = "work-mini"
private = true                # never send this machine's screens to a model
```

If you use the Rex app on a different machine from that one, install the key there
like this, so that Rex runs rexpane over SSH. Keep paths in the command free of
spaces:

```bash
rexpane lua --install --command "ssh studio /Users/me/.local/bin/rexpane"
```

To jump to a pane on another machine, the Rex app must be connected to that machine
(`rex hosts`) and have Settings → General → Client Info → Remote Control on.

## Optional: refresh in the background

On a Mac, launchd can run the refresh for you, so you don't need a pane for it.
Save this as `~/Library/LaunchAgents/rexpane-refresh.plist`, with your own home
folder in it:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>rexpane-refresh</string>
  <key>ProgramArguments</key>
  <array>
    <string>/Users/me/.local/bin/rexpane</string>
    <string>refresh</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/Users/me/.local/bin:/opt/homebrew/bin:/usr/bin:/bin</string>
  </dict>
  <key>StartInterval</key><integer>60</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardErrorPath</key>
  <string>/Users/me/Library/Logs/rexpane-refresh.log</string>
</dict>
</plist>
```

Then start it:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/rexpane-refresh.plist
```

## Optional: your own model

A model you run yourself, or any other OpenAI-compatible server, can rank the
panes. It can also shorten each card, which is what `summarizer` turns on. You
don't need a summarizer: without one, a card is the end of the pane's screen.

```toml
summarizer = "local"          # optional: this model shortens the cards

[ranker]
kind = "llm"                  # and this one ranks them
model = "local"

[models.local]
base_url = "http://gpu-box:8080/v1"
extra_body = { reasoning_effort = "low" }   # keeps a reasoning model quick
```

A top-level key such as `summarizer` goes above every `[section]` in the file.

## How it works

1. **Cards.** A card is rexpane's note on one agent pane. `rexpane refresh`
   asks each Rex server for its agent panes and writes a card for each, from the
   end of its screen. A model can shorten that to a few lines (optional). When
   an agent finishes a turn, its card is rewritten. A pane in the middle of a
   turn waits until the turn ends, unless it is new or another agent has taken
   it over. An unchanged pane costs nothing.
2. **Ranking.** `rexpane rank TASK` scores every card against the task and
   keeps the best few. It also says whether the best one is a good fit.
3. **Jumping.** The Rex action shows those matches in the command palette.
   Choosing one focuses the pane and switches the app to its session. It can
   also type the task into the pane's prompt, without pressing Return.

## Settings

All of these go in `~/.config/rexpane/config.toml`, and all have defaults:

| Key | Default | Meaning |
| --- | --- | --- |
| `hosts` | this machine | Rex servers: `name`, `ssh`, `rex`, `summarizer`, `private`. |
| `apps` | `["claude-code", "codex", "pi"]` | Agents whose panes get cards. |
| `summarizer` | none | Model profile that writes cards; per host too. |
| `ranker` | `words` | `kind`: `words`, `llm` (with `model`), `sysone` (`backend`), `gemini` (`api_key_env`, `env_file`). |
| `models.NAME` | — | `base_url`, `model`, `api_key_env`, `timeout`, `extra_body`. |
| `tail_lines` | 100 | Lines of screen read per card. |
| `top` | 3 | Matches to show. |
| `min_score` | 0.5 | 0 to 1; below this the list leads with "Start a new session". |
| `state_dir` | `~/.local/state/rexpane` | Where the cards live. |

## Commands

| Command | What it does |
| --- | --- |
| `rexpane refresh [--watch SECONDS]` | Update the cards from every host. |
| `rexpane cards` | List the cards. |
| `rexpane rank TASK` | The best panes for a task. |
| `rexpane focus CARD [--type TEXT] [--app LABEL]` | Focus a card's pane (and type into it, and switch that Rex app to it). |
| `rexpane lua [--install] [--type-task]` | Print or install the Rex action and key. `--type-task` also types the task into the chosen pane. |

`refresh`, `rank` and `focus` take `--json`. Every JSON answer carries
`"ran": true`, and `refresh` reports each host's `ok` and `error` separately,
so a host that couldn't be reached never looks like a host with no agents.

## Rankers

- `words` needs nothing and answers instantly. It weighs words the task
  shares with each card, and rare words count more.
- `llm` sends one request with every card, shortened, to an OpenAI-compatible
  model. With a local 27B model and 50 panes it takes about 4 seconds.
- `sysone` asks a System One decision model one yes/no question per pane, in
  a single call. It needs the `sysone` client installed beside rexpane.
- `gemini` asks Google's Gemini Decision 1 the same questions, in one call. It
  tells look-alike sessions apart: on 25 real panes, a dozen of them proposals
  in one folder, it put the right pane first for 12 of 12 tasks (words: 7),
  in about a third of a second. It reads the key from `$GEMINI_API_KEY`
  (`api_key_env` names another variable), or else from the dotenv file
  `env_file`, since the Rex action runs without your shell's environment.

If the configured ranker fails, or the Rex action's 15 seconds run out, rexpane
falls back to `words` and says why.

## Privacy

Cards hold the end of each agent's screen, and they stay in `state_dir` on
the machine running `refresh`. Screen text goes to a model only for hosts with
a `summarizer`, and, shortened, when the ranker is `llm`, `sysone` or `gemini`. Set
`private = true` on a host to keep its screens away from every model: its
cards keep the raw screen text, and model rankers see only each pane's name,
session and folder. `summarizer = false` turns off summaries alone.
