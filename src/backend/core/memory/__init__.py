"""Long-term memory of a user: L1 profile, L2 procedures, L3 relations, and the task of one chat.

Writing, from the end of a turn:

1. ``writing/pipeline`` admits the turn as a committed row (``outbox/enqueue``) and returns;
2. ``outbox/worker`` claims it (``leases``) and runs it (``jobs``), after a restart too;
3. ``writing/router`` picks extractors by keyword, ``writing/gate`` asks the model whether the turn
   holds anything worth keeping, ``writing/extractors`` extract it;
4. each find becomes a job of its own, which ``writing/writers`` stores in ``profile`` (L1, database),
   ``vector/procedures`` (L2, mem0), ``graph/store`` (L3, Neo4j) or the chat row (task);
5. once all of them ended, ``outbox/settlement`` writes what the turn card shows.

Recall, on the first turn of a chat: ``recall/retrieve`` searches L2 and L3, ``profile/service``
gives L1, and ``recall/session_snapshot`` freezes the assembled block for the rest of the chat.
``core.agent.turn.memory`` drives both lines and decides when to wait.

``access`` authorizes edits by id, ``sanitizer`` guards everything stored, ``audit`` records reads
and writes, ``llm`` is the model all of this uses. Mining memories for improvements is
``core.evolution``.
"""
