"""tmux2rex: move tmux sessions into Rex, passively.

``scan`` reads tmux (never changes it) into a local archive, ``build``
recreates the sessions in Rex with each pane's recent scrollback and its
agent's resume command typed, unsubmitted, at the prompt, and ``start``
runs chosen queued commands once their tmux copies have exited.
"""

from importlib.metadata import version

__version__ = version("tmux2rex")
