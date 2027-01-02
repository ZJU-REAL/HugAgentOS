"""What a turn remembers of its user, frozen per chat.

``session.py`` has the two entries of a turn: ``open_turn_memory`` before the agent is built
and ``add_identity_and_memory`` after. ``retrieval.py`` recalls, assembles and saves,
``identity.py`` says who the user is. Storage and extraction are ``core.memory``'s.
"""
