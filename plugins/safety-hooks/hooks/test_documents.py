"""Text in a heredoc is not a command, unless something can run it."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from command_utils import without_documents
from git_add_block_hook import check_git_add_command
from git_checkout_safety_hook import check_git_checkout_command


@pytest.mark.parametrize("header", [
    "cat > notes.md <<'EOF'", "tee notes.md <<'EOF'", "git commit -F - <<'EOF'",
    "git -C /repo -c user.name=me commit -F - <<'EOF'",
    "gh pr create --body-file - <<'EOF'",
    "git add notes.md && git commit -F - <<'EOF'",
])
def test_document_text_is_not_checked(header):
    assert check_git_add_command(f"{header}\ngit add -A\nEOF")[0] is False
    assert not check_git_checkout_command(f"{header}\ngit checkout -- a\nEOF")[0]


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
def test_text_that_can_run_is_still_checked(command):
    assert "git add -A" in without_documents(command)


def test_message_in_a_substitution_is_not_checked():
    command = "git commit -m \"$(cat <<'EOF'\ngit add -A\nEOF\n)\""
    assert check_git_add_command(command)[0] is False
