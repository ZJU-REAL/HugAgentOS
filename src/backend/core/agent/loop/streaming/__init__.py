"""One agent reply as a stream of events.

``streaming_agent.py`` is what callers use; ``stream_loop.py`` runs the reply and merges in
sub-agent events and questions, ``stream_events.py`` translates the framework's events and
``delta_coalescer.py`` joins tokens so that every event is worth a write.
"""
