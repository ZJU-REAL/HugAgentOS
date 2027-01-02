"""A tool call that waits for a person.

``confirmation/`` asks for permission (or a design choice), ``user_questions`` puts the model's
own questions. Both keep their open requests in ``store``, which every API worker shares: any
worker may take the answer, only the tool call that asked acts on it. ``human_interaction`` tells
the watchdogs that a run is waiting, not stuck.
"""
