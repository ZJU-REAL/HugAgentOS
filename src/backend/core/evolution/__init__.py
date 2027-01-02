"""The learning loop: finished turns become evidence, evidence becomes candidates, and an approved
candidate changes what the agent uses — reversibly.

One cycle, in the order of its folders:

1. ``evidence/``   — after every turn: its trace events and Episode; later, the evidence pack,
   attribution and lineage of a candidate
2. ``cycle/``      — reads episodes, finds what recurs or fails, and files candidates
   (``cycle/candidates``, one file per kind). ``trigger`` decides when, ``loop`` runs it for
   everybody and ``personal`` for one user
3. ``drafting/``   — what a candidate says: the text a model writes, the profile the statistics suggest
4. ``assessment/`` — judging: are two requests the same, is a sequence worth a skill, does it all help
5. ``release/``    — approval, stages, going live, and back (``undo``)

Beside it: ``profiles/`` is the released configuration a run reads, ``settlement/`` tells the user
what a turn taught the system. ``runtime_binding`` freezes which asset versions a run uses,
``contract`` and ``ir`` are the shapes of an asset and of a change, ``prefs`` the user's switch,
``edition`` what this edition may draw on.

The administrator's console is enterprise-only (``edition_ee/routes/admin_evolution.py``).
"""
