"""L2: procedures in mem0, on Milvus or pgvector.

``client`` holds the one mem0 instance and ``call_store``, the way in for every call; ``procedures``
writes, ``entries`` is what users manage, ``expiry`` the nightly removal, ``rebuild`` moves everything
to another embedding model, ``health`` the breaker reads and writes share. Searching is
``core.memory.recall.retrieve``.
"""
