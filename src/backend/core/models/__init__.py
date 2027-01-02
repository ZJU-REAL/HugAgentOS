"""Model endpoints: which ones are configured, and how to call them.

- ``config`` answers "which model does this role or provider mean" from memory; the rows behind it
  are ``repository``. ``selection`` and ``selection_hook`` are the user's choice in a chat.
- ``chat/`` builds the model an agent runs on; start at ``chat/factory``. ``providers/`` has the
  vendors and their model classes, ``failover`` puts a chain of them behind one model.
- ``completions/`` is one question, one answer, without an agent; ``retrieval/`` embeddings and
  reranking; ``vision/`` images for models that cannot see; ``audio_transcription`` dictation.
- ``probing/`` asks an endpoint what it can do, when it is saved; ``thinking/`` is how thinking is
  switched and where replies carry it. A request only reads what probing recorded.

``http_clients`` holds the connections every call shares, ``usage`` records each request.
Role names, limits and protocol names are in ``constants``.
"""
