<div align="center">

<a href="https://pchalasani.github.io/claude-code-tools/">
<img src="assets/title-blade-runner-theme.png" alt="CLAUDE CODE TOOLS"
     width="500"/>
</a>

CLI tools, skills, agents, hooks, and plugins for enhancing productivity with Claude Code and other coding agents.

[![Documentation](https://img.shields.io/badge/%F0%9F%93%96-documentation-blue)](https://pchalasani.github.io/claude-code-tools/)
[![claude-code-tools on PyPI](https://img.shields.io/pypi/v/claude-code-tools?label=claude-code-tools&color=blue)](https://pypi.org/project/claude-code-tools/)
[![claude-code-tools installs/week](https://img.shields.io/pypi/dw/claude-code-tools?label=installs&color=2563eb)](https://pypistats.org/packages/claude-code-tools)
[![aichat-search](https://img.shields.io/crates/v/aichat-search?label=aichat-search&color=orange)](https://crates.io/crates/aichat-search)
[![Mentioned in Awesome Codex CLI](https://awesome.re/mentioned-badge.svg)](https://github.com/RoggeOhta/awesome-codex-cli)

</div>

## [Full Documentation →](https://pchalasani.github.io/claude-code-tools/)

Everything — installation, every tool, plugins, and guides — lives in the
docs. Click a card below to jump to a feature, or
**[read the full docs](https://pchalasani.github.io/claude-code-tools/)**.

Skills install with one command (`-s` picks one skill, `-g` installs for
every project). Most work in any agent; a few are Claude Code and Codex
only (see the [Plugins page](https://pchalasani.github.io/claude-code-tools/getting-started/plugins/)).
Needs Node.js 22.20 or newer for `npx`:

```bash
npx skills add pchalasani/claude-code-tools -s voxtype-install
```

<div align="center">

<table>
<tr>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/getting-started/">
<img src="assets/card-quickstart.svg" alt="quick start" width="300"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/getting-started/plugins/">
<img src="assets/card-plugins.svg" alt="plugins" width="300"/>
</a>
</td>
</tr>
</table>

<table>
<tr>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/aichat/">
<img src="assets/card-aichat.svg" alt="aichat" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/voxtype/">
<img src="assets/card-voxtype.svg" alt="voxtype" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/tmux-cli/">
<img src="assets/card-tmux.svg" alt="tmux-cli" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/amux/">
<img src="assets/card-amux.svg" alt="amux" width="200"/>
</a>
</td>
</tr>
<tr>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/agent-tunnel/">
<img src="assets/card-agent-tunnel.svg" alt="agent-tunnel" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/lmsh/">
<img src="assets/card-lmsh.svg" alt="lmsh" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/vault/">
<img src="assets/card-vault.svg" alt="vault" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/env-safe/">
<img src="assets/card-env-safe.svg" alt="env-safe" width="200"/>
</a>
</td>
</tr>
<tr>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/plugins-detail/safety-hooks/">
<img src="assets/card-safety.svg" alt="safety" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/sasy-guard/">
<img src="assets/card-sasy-guard.svg" alt="sasy-guard" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/statusline/">
<img src="assets/card-statusline.svg" alt="statusline" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/fix-session/">
<img src="assets/card-session-repair.svg" alt="session repair" width="200"/>
</a>
</td>
</tr>
<tr>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/integrations/google-docs/">
<img src="assets/card-gdocs.svg" alt="gdocs" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/integrations/google-sheets/">
<img src="assets/card-gsheets.svg" alt="gsheets" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/integrations/alt-llm-providers/">
<img src="assets/card-alt.svg" alt="alt" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/plugins-detail/voice/">
<img src="assets/card-voice.svg" alt="voice" width="200"/>
</a>
</td>
</tr>
<tr>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/aichat/port/">
<img src="assets/card-session-port.svg" alt="Claude &lt;-&gt; Codex session porting" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/github-wake/">
<img src="assets/card-github-wake.svg"
     alt="github-wake: wake on a GitHub comment" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/msg/">
<img src="assets/card-msg.svg" alt="msg: inter-agent comms" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/plugins-detail/visual-brief/">
<img src="assets/card-visual-brief.svg" alt="Visual Brief" width="200"/>
</a>
</td>
</tr>
<tr>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/tmux2rex/">
<img src="assets/card-tmux2rex.svg"
     alt="tmux2rex: move tmux to Rex, restore after a crash" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/tools/jev-prose/">
<img src="assets/card-jev-prose.svg"
     alt="jev-prose: catch AI-isms as you write" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/plugins-detail/writing/">
<img src="assets/card-writing.svg"
     alt="writing plugin: prose style and de-AI skills" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/plugins-detail/workflow/">
<img src="assets/card-workflow.svg"
     alt="workflow plugin" width="200"/>
</a>
</td>
</tr>
<tr>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/plugins-detail/dynamic-workflow/">
<img src="assets/card-dynamic-workflow.svg"
     alt="dynamic-workflow: durable parallel Codex workers" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/plugins-detail/langroid/">
<img src="assets/card-langroid.svg"
     alt="langroid plugin" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/integrations/local-llms/">
<img src="assets/card-local-llms.svg"
     alt="local LLMs" width="200"/>
</a>
</td>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/guides/zsh-setup/">
<img src="assets/card-zsh-setup.svg"
     alt="zsh setup" width="200"/>
</a>
</td>
</tr>
<tr>
<td align="center" colspan="4">
<a href="https://pchalasani.github.io/claude-code-tools/tools/rexpane/">
<img src="assets/card-rexpane.svg"
     alt="rexpane: jump to the Rex agent pane on a task" width="200"/>
</a>
</td>
</tr>
<tr>
<td align="center" colspan="4">
<a href="https://pchalasani.github.io/claude-code-tools/guides/claude-to-codex/">
<img src="assets/card-codex-dynamic-workflows.svg"
     alt="Codex Dynamic Workflows" width="416"/>
</a>
</td>
</tr>
</table>

<table>
<tr>
<td align="center">
<a href="https://pchalasani.github.io/claude-code-tools/development/">
<img src="assets/card-dev.svg" alt="development" width="300"/>
</a>
</td>
<td align="center">
<a href="LICENSE">
<img src="assets/card-license.svg" alt="license" width="300"/>
</a>
</td>
</tr>
</table>

</div>
