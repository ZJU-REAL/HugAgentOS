"""Message conversion: stored rows, context items and AgentScope messages into each other.

``history`` reads stored rows, ``adapter`` is the only place items and messages meet,
``live_input`` renders what a running turn adds. ``provenance`` has the default policy of every
role and block type, shared by the first two; ``prompt_items`` lists the system prompt's
sections as items.
"""
