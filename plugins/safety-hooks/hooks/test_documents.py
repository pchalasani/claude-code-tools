"""Text in a heredoc is not a command, unless something can run it."""
import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from command_utils import without_documents
from git_add_block_hook import check_git_add_command
from git_checkout_safety_hook import check_git_checkout_command

HOOKS_DIR = os.path.dirname(os.path.abspath(__file__))


@pytest.mark.parametrize("header", [
    "cat > notes.md <<'EOF'", "tee notes.md <<'EOF'", "git commit -F - <<'EOF'",
    "git -C /repo -c user.name=me commit -F - <<'EOF'",
    "gh pr create --body-file - <<'EOF'",
    "git add notes.md && git commit -F - <<'EOF'",
])
def test_document_text_is_not_checked(header: str) -> None:
    assert check_git_add_command(f"{header}\ngit add -A\nEOF")[0] is False
    assert not check_git_checkout_command(f"{header}\ngit checkout -- a\nEOF")[0]


# `\w*sh` also matched `push`, `publish`, `refresh` and `finish`, so a commit
# followed by a push -- the commonest shape there is -- stayed refused.
@pytest.mark.parametrize("command", [
    "git commit -F - <<'EOF'\ngit add -A\nEOF\ngit push",
    "git commit -F - <<'EOF'\ngit add -A\nEOF\ngit push origin main",
    "cat > docs/publish.md <<'EOF'\ngit add -A\nEOF",
    "cat > scripts/refresh.md <<'EOF'\ngit add -A\nEOF",
    "cat > finish.txt <<'EOF'\ngit add -A\nEOF",
])
def test_a_word_merely_ending_in_sh_is_not_a_shell(command: str) -> None:
    assert check_git_add_command(command)[0] is False


@pytest.mark.parametrize("command", [
    "git run <<'EOF'\ngit add -A\nEOF", "git -C /repo run <<'EOF'\ngit add -A\nEOF",
    "bash <<'EOF'\ngit add -A\nEOF", "cat <<'EOF' | sh\ngit add -A\nEOF",
    "cat > a <<'EOF'\ngit add -A\nEOF\nsource a",
    "cat > a <<'EOF'\ngit add -A\nEOF\nchmod +x a && ./a",
    "cat > a <<'EOF'\ngit add -A\nEOF\n. a", "cat <<EOF\n$(git add -A)\nEOF",
    "cat <<'EOF'\nx\nEOF\ngit add -A",
    "sqlite3 <<'EOF'\n.shell :; git add -A\nEOF",
    "cat <<'EOF' | sqlite3\n.shell :; git add -A\nEOF",
    "cat <<'EOF' | git run\ngit add -A\nEOF",
    "gh run-it <<'EOF'\ngit add -A\nEOF",
    "unknown-tool <<'EOF'\ngit add -A\nEOF",
])
def test_text_that_can_run_is_still_checked(command: str) -> None:
    assert "git add -A" in without_documents(command)


# The guard, not just the extractor: a body nothing runs must still leave a
# real command after it visible. `test_text_that_can_run_is_still_checked`
# asserts only that the body survives, which a do-nothing stub also satisfies.
@pytest.mark.parametrize("command", [
    "cat > notes.md <<'EOF'\nhello\nEOF\ngit add -A",
    "cat > notes.md <<'EOF'\nhello\nEOF && git add -A",
    "git commit -F - <<'EOF'\nhello\nEOF\ngit add -A",
])
def test_a_command_after_a_blanked_body_is_still_caught(command: str) -> None:
    assert check_git_add_command(command)[0] is True


def test_message_in_a_substitution_is_not_checked() -> None:
    command = "git commit -m \"$(cat <<'EOF'\ngit add -A\nEOF\n)\""
    assert check_git_add_command(command)[0] is False


# A body saved to one of these is run later by a shell, cron, make or git
# itself, with nobody executing it. Blanking it would hide the command until
# after it had run.
@pytest.mark.parametrize("header", [
    "cat >> ~/.bashrc <<'EOF'", "cat >> ~/.zshrc <<'EOF'",
    "cat >> ~/.profile <<'EOF'", "cat > ~/.bash_profile <<'EOF'",
    "tee -a ~/.zshenv <<'EOF'", "cat > /etc/profile.d/x.sh <<'EOF'",
    "cat > ~/.config/fish/config.fish <<'EOF'",
    "cat > .git/hooks/pre-commit <<'EOF'",
    "cat > /etc/cron.d/job <<'EOF'", "cat > /etc/cron.daily/job <<'EOF'",
    "cat | crontab - <<'EOF'", "cat > Makefile <<'EOF'",
    "cat > GNUmakefile <<'EOF'",
    "cat > ~/Library/LaunchAgents/x.plist <<'EOF'",
    "cat <<'EOF' >> $HOME/.bashrc", "cat <<'EOF' > \"$HOME/.zshrc\"",
])
def test_a_body_saved_where_it_runs_later_is_still_checked(header: str) -> None:
    assert "git add -A" in without_documents(f"{header}\ngit add -A\nEOF")


# The same file, spelled without a leading path. `cd` only reads text, so a
# gate that insisted on a leading `/` let every relative spelling through.
@pytest.mark.parametrize("header", [
    "cat >> .bashrc <<'EOF'", "cat > .zshrc <<'EOF'",
    "cat >> .profile <<'EOF'", "cat > .bash_profile <<'EOF'",
    "tee -a .zshenv <<'EOF'", "cat > .bash_aliases <<'EOF'",
    "cat > .envrc <<'EOF'",
    "cd ~ && cat >> .bashrc <<'EOF'",
    "cd ~ && cat > .bash_profile <<'EOF'",
    "cd .git/hooks && cat > pre-commit <<'EOF'",
    "cd .git && cat > hooks/pre-commit <<'EOF'",
    "cd ~/Library && cat > LaunchAgents/x.plist <<'EOF'",
    "cat > /var/spool/cron/crontabs/root <<'EOF'",
    "cat > ./.bashrc <<'EOF'", "cat > \"$PWD/.bashrc\" <<'EOF'",
    # A directory prefix must not defeat a name the regex lists.
    "cat > sub/Makefile <<'EOF'", "cat > /r/Makefile <<'EOF'",
    "cat > a/b/GNUmakefile <<'EOF'", "cat > ~/proj/Makefile <<'EOF'",
    # Per-user cron spools outside Debian's crontabs/ directory.
    "cat > /var/spool/cron/root <<'EOF'",
    "cat > /usr/lib/cron/tabs/root <<'EOF'",
    # sshd runs ~/.ssh/rc on every login; bash sources its completion files.
    "cat >> ~/.ssh/rc <<'EOF'", "cat >> ~/.bash_completion <<'EOF'",
    "cat > /etc/bash_completion.d/x <<'EOF'",
    "cat >> ~/.zlogout <<'EOF'",
])
def test_a_relative_path_names_the_same_dangerous_file(header: str) -> None:
    assert "git add -A" in without_documents(f"{header}\ngit add -A\nEOF")


# A path pattern can only see one token, so `cd <dir> && cat > <basename>`
# splits a dangerous directory from its file and defeats every one of them.
@pytest.mark.parametrize("command", [
    "cd .git && cd hooks && cat > pre-commit <<'EOF'\ngit add -A\nEOF",
    "cd hooks && cat > pre-commit <<'EOF'\ngit add -A\nEOF",
    "cd ~/Library/LaunchAgents && cat > x.plist <<'EOF'\ngit add -A\nEOF",
    "cd /etc/profile.d && cat > x.conf <<'EOF'\ngit add -A\nEOF",
    "cd /var/spool/cron && cat > root <<'EOF'\ngit add -A\nEOF",
    "cd ~/.ssh && cat > rc <<'EOF'\ngit add -A\nEOF",
    "cd /etc/bash_completion.d && cat > x <<'EOF'\ngit add -A\nEOF",
])
def test_changing_directory_is_not_provable(command: str) -> None:
    assert "git add -A" in without_documents(command)


# A runner fetched by a substitution is never spelled, so no list can name it.
@pytest.mark.parametrize("setting", [
    'diff.external="$(cat f)" diff', 'core.editor="$(cat f)" commit',
    'core.pager="$(cat f)" log', 'core.pager="`cat f`" show',
    'core.pager="$(tail -n1 f)" status',
])
def test_a_runner_from_a_substitution_is_not_provable(setting: str) -> None:
    command = f"cat > f <<'EOF'\ngit add -A\nEOF\ngit -c {setting}"
    assert "git add -A" in without_documents(command)


# `.` is named in _CAN_RUN_TEXT, but its boundary class omitted the quote, so
# a pager that sources the saved file slipped past.
@pytest.mark.parametrize("runner", ["'. a'", '". a"', "'source a'", "'mksh a'"])
def test_a_quoted_runner_still_runs_the_saved_file(runner: str) -> None:
    command = f"cat > a <<'EOF'\ngit add -A\nEOF\ngit -c core.pager={runner} log"
    assert "git add -A" in without_documents(command)


# A glob reaches a dangerous destination without ever spelling it out, so
# the name the patterns look for is never in the command: `cat > .bashr?`
# truncates `.bashrc` all the same. A glob anywhere ends the proof.
@pytest.mark.parametrize("destination", [
    "~/.bashr?", "~/.zshr?", "~/.ssh/r?", "/etc/cron.?/job",
    ".git/hook?/pre-commit", ".gi?/hook?/pre-commi?",
    "~/Library/LaunchAgent?/x.plist",
    # A glob in a bare filename has no slash to anchor on.
    "Makefil?", "*rc", "[M]akefile", ".bashr*", "sub/*/Makefile",
])
def test_a_glob_destination_is_not_provable(destination: str) -> None:
    command = f"cat > {destination} <<'EOF'\ngit add -A\nEOF"
    assert "git add -A" in without_documents(command)


# `core.hooksPath` and husky point git at a hooks directory that is not
# named `hooks/`, so the name list has to match whatever prefix it carries.
@pytest.mark.parametrize("destination", [
    ".husky/pre-commit", "githooks/pre-commit", ".githooks/pre-commit",
    "my-hooks/pre-push", "husky/commit-msg", "hooks/pre-commit",
    ".git/hooks/pre-commit",
])
def test_a_hooks_directory_under_any_name_still_runs(destination: str) -> None:
    command = f"cat > {destination} <<'EOF'\ngit add -A\nEOF"
    assert "git add -A" in without_documents(command)


# A shell keeps running the saved file under a restricted or renamed
# spelling, and a build file or an interpreter runs it just as surely.
@pytest.mark.parametrize("runner", [
    "'rbash a'", "'rksh a'", "'osh a'", "'ysh a'", "'lua a'", "'php a'",
    "'tclsh a'", "'deno run a'", "'bun a'", "'osascript a'", "'npx a'",
])
def test_another_runner_still_runs_the_saved_file(runner: str) -> None:
    command = f"cat > a <<'EOF'\ngit add -A\nEOF\ngit -c core.pager={runner} log"
    assert "git add -A" in without_documents(command)


# A build file the next `just` or `make` run reads is as live as a makefile.
@pytest.mark.parametrize("destination", [
    "justfile", "Justfile", ".justfile", "build.mk", "mk/all.mk",
    "/etc/profile",
])
def test_a_build_file_is_still_checked(destination: str) -> None:
    command = f"cat > {destination} <<'EOF'\ngit add -A\nEOF"
    assert "git add -A" in without_documents(command)


# The filesystem is often case-insensitive: on macOS `.Husky/pre-commit`
# IS `.husky/pre-commit`, and git runs it on the next commit regardless.
@pytest.mark.parametrize("destination", [
    ".Husky/pre-commit", "HOOKS/pre-commit", "GitHooks/pre-commit",
    "JUSTFILE", "Justfile", "MAKEFILE", "~/.BASHRC", "BUILD.MK",
])
def test_a_destination_in_another_case_is_still_checked(
    destination: str,
) -> None:
    command = f"cat > {destination} <<'EOF'\ngit add -A\nEOF"
    assert "git add -A" in without_documents(command)


# A DOT after a destination name must not end the match. `Makefile.local`
# is what `-include Makefile.local` reads, `Makefile.am` and `Makefile.in`
# BECOME the makefile that make runs, and `/etc/profile.local` is sourced
# by `/etc/profile`. Letting a trailing `.` through traded a false deny for
# a false allow, which is the wrong direction for a safety net.
@pytest.mark.parametrize("destination", [
    "Makefile.local", "Makefile.am", "Makefile.in", "Makefile.PL",
    "GNUmakefile.am", "build.mk.local", "rules.mk.in", "justfile.local",
    "/etc/profile.local",
])
def test_a_suffixed_build_file_is_still_checked(destination: str) -> None:
    command = f"cat > {destination} <<'EOF'\ngit add -A\nEOF"
    assert "git add -A" in without_documents(command)


# The cost of that is a note NAMED after a destination. `docs/makefile.md`
# and `docs/justfile.md` are documents and are refused anyway -- a false
# deny, so safe. A hyphen still ends the name, which is why
# `docs/makefile-guide.md` and `docs/etc/profile-guide.md` go through.
@pytest.mark.parametrize("header", [
    "cat > docs/etc/profile-guide.md <<'EOF'",
    "cat > docs/makefile-guide.md <<'EOF'",
    "cat > docs/just-recipes.md <<'EOF'",
])
def test_a_note_named_after_a_destination_is_still_text(header: str) -> None:
    assert "git add -A" not in without_documents(f"{header}\ngit add -A\nEOF")


# An ordinary note must still go through, or the fix buys nothing.
@pytest.mark.parametrize("header", [
    "cat > notes.md <<'EOF'", "cat > README.md <<'EOF'",
    "cat > docs/makefile-guide.md <<'EOF'", "cat > src/cronjobs.md <<'EOF'",
    "tee docs/profile.md <<'EOF'", "cat > ~/notes/today.md <<'EOF'",
    # A `hooks/` directory and the word "crontab" are ordinary in docs; only
    # a real git hook name and a real crontab path are dangerous.
    "cat > docs/hooks/overview.md <<'EOF'", "cat > src/hooks/useThing.ts <<'EOF'",
    "cat > hooks/readme.md <<'EOF'", "cat > a/hooks/guide.md <<'EOF'",
    "cat > notes/crontabs.md <<'EOF'", "cat > my-crontab-notes.txt <<'EOF'",
    "cat > plugins/safety-hooks/README.md <<'EOF'",
    "cat > docs/fish-shell.md <<'EOF'",
])
def test_an_ordinary_note_is_still_text(header: str) -> None:
    assert "git add -A" not in without_documents(f"{header}\ngit add -A\nEOF")


# The git subcommand allowlist, not a regex over the whole line, decides
# whether a git command reads its document. A line with many `git ` words
# used to make that regex backtrack quadratically, past the hook's timeout.
def test_many_git_words_stay_fast() -> None:
    command = (
        "git add -A\n" + "git " * 16000 + "\ncat > notes.md <<'EOF'\nhi\nEOF"
    )
    start = time.perf_counter()
    without_documents(command)
    assert time.perf_counter() - start < 1.0


# Re-scanning the headers left behind is quadratic in their number, and a hook
# killed at its timeout prints no decision, which guards nothing. Past the
# bound the body is inspected instead of proved inert.
@pytest.mark.parametrize("command", [
    "git add -A\n"
    + "".join(f"cat > f{i} <<'EOF'\nnote\nEOF\n" for i in range(4000)),
    "git add -A\n" + "$(" * 800 + "x" + ")" * 800
    + "\ncat > n <<'EOF'\nx\nEOF",
])
def test_an_absurd_structure_is_not_proved_inert(command: str) -> None:
    start = time.perf_counter()
    assert "git add -A" in without_documents(command)
    assert time.perf_counter() - start < 1.0


# The bound is measured without the bodies, so a genuinely long note still
# goes through: it is one header, however big the message is.
def test_a_very_long_note_is_still_text() -> None:
    body = "a line of release notes\n" * 4000
    command = f"git commit -F - <<'EOF'\n{body}git add -A\nEOF"
    assert len(command) > 90_000
    assert "git add -A" not in without_documents(command)


# `\w*sh` used to catch any shell; the named list must still cover the ones a
# document could be handed to in argument position.
@pytest.mark.parametrize("shell", [
    "mksh", "oksh", "pdksh", "posh", "yash", "xonsh", "pwsh", "bash", "zsh",
])
def test_a_shell_in_argument_position_still_reads_its_document(
    shell: str,
) -> None:
    command = (
        f"cat > a <<'EOF'\ngit add -A\nEOF\ngit -c core.pager='{shell} a' log"
    )
    assert "git add -A" in without_documents(command)


# The import of `command_utils` must sit below the `sys.path` bootstrap that
# exists to resolve it. Above it, the hook dies before printing a decision,
# and a guard that prints nothing does not guard.
@pytest.mark.parametrize("hook", [
    "git_add_block_hook.py", "git_commit_block_hook.py",
    "git_checkout_safety_hook.py",
])
def test_a_hook_still_decides_without_the_script_directory(hook: str) -> None:
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PLUGIN_ROOT"}
    for plugin_root in (os.path.dirname(HOOKS_DIR), None):
        if plugin_root is not None:
            env["CLAUDE_PLUGIN_ROOT"] = plugin_root
        else:
            env.pop("CLAUDE_PLUGIN_ROOT", None)
        proc = subprocess.run(
            [sys.executable, os.path.join(HOOKS_DIR, hook)],
            input='{"tool_name":"Bash","tool_input":{"command":"git add -A"},'
                  '"session_id":"t"}',
            capture_output=True, text=True, timeout=60,
            env={**env, "PYTHONSAFEPATH": "1"},
        )
        assert proc.returncode == 0, f"root={plugin_root}: {proc.stderr}"
        assert proc.stdout.strip(), (
            f"root={plugin_root}: hook printed no decision at all"
        )
