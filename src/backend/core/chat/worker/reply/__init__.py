"""The answer while it streams: apply each workflow event, publish it, save it.

Read ``chunks.py`` first. ``saving.py`` decides when the message is written,
``inflight_draft.py`` what changed since the last write, ``inflight_row.py`` the UPDATE.
``steering.py`` closes the current message when the user steps in.
"""
