"""From a finished turn to stored memories; start at ``pipeline``.

``router`` and ``gate`` decide which ``extractors`` run, ``trajectory`` gives them the messages
before the turn, ``writers`` stores what they found. The jobs that run these are in
``core.memory.outbox``.
"""
