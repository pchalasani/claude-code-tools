# rexpane — say what you need, jump to the pane that's on it

With a dozen coding agents spread over a few machines, the hard part is
remembering which pane is already working on what. `rexpane` answers that.
Press a key in [Rex](https://www.superlogical.com/rex), type the task, and
pick from the two or three agent panes best placed to do it. Rex then jumps
to that pane, on whichever machine it runs. When nothing fits, the list offers
a new session instead.

It works from what Rex already knows. Claude Code, Codex and Pi report their
state to Rex, and rexpane reads those reports and the end of each agent's
screen. It needs no hooks in your agents and no changes to your sessions.

## How it works

1. **Cards.** `rexpane refresh` asks each Rex server for its agent panes. A
   pane whose agent has finished a turn since the last look gets a new card,
   built from the end of its screen. A model can condense that into a few
   lines (optional). Without one, the trimmed screen text is the card. A
   pane seen for the first time, or taken over by another agent, gets a card
   at once; otherwise a mid-turn pane waits for its turn to end, and an
   unchanged pane costs nothing.
2. **Ranking.** `rexpane rank TASK` scores every card against the task and
   keeps the best few. It also says whether the best one is a good fit.
3. **Jumping.** The Rex action shows those matches in the command palette.
   Choosing one focuses the pane and switches the app to its session. It can
   also type the task into the pane's prompt, without pressing Return.

## Install

```bash
uv tool install rexpane
```

## Set up

Run with no config file, rexpane watches the Rex server on this machine and
ranks by shared words, so it works with no model at all. To watch more
machines or use a model, write `~/.config/rexpane/config.toml`:

```toml
summarizer = "local"          # model profile that writes cards (optional)

[ranker]
kind = "llm"                  # words (default), llm, sysone, gemini
model = "local"

[models.local]                # any OpenAI-compatible endpoint
base_url = "http://gpu-box:8080/v1"
extra_body = { reasoning_effort = "low" }   # keeps a reasoning model quick

[[hosts]]
name = "laptop"               # this machine

[[hosts]]
name = "studio"
ssh = "studio"                # run rex there over SSH
rex = "/Users/me/.local/bin/rex"

[[hosts]]
name = "work"
ssh = "work-mini"
private = true                # never send this machine's screens to a model
```

Every setting:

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

Keep the cards fresh with a long-running refresh, for example in a Rex pane
or a launchd job on an always-on machine:

```bash
rexpane refresh --watch 60
```

Then add the key binding to Rex on the machine whose Rex app you use (for Rex
for Mac, that is the Mac itself):

```bash
rexpane lua --install --key cmd+shift+j     # writes ~/.config/rex/rexpane.lua
echo 'require("rexpane")' >> ~/.config/rex/init.lua
rex config reload
```

If the cards live on another machine, have Rex run rexpane there:
`rexpane lua --install --command "ssh studio /Users/me/.local/bin/rexpane"`.
The words of an ssh command reach the remote shell as they are, so keep paths
in it free of spaces.
Add `--type-task` to type the task into the chosen pane.

To jump to a pane on another machine, the app must be connected to that machine
(`rex hosts`) and have Settings → General → Client Info → Remote Control on.

## Commands

| Command | What it does |
| --- | --- |
| `rexpane refresh [--watch SECONDS]` | Update the cards from every host. |
| `rexpane cards` | List the cards. |
| `rexpane rank TASK` | The best panes for a task. |
| `rexpane focus CARD [--type TEXT] [--app LABEL]` | Focus a card's pane (and type into it, and switch that Rex app to it). |
| `rexpane lua [--install]` | Print or install the Rex action and key. |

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
