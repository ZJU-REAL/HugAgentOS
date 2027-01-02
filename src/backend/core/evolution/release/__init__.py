"""From an approved candidate to a live asset, and back.

``stages`` defines the ladder and ``policy`` the gates. Going live: ``activation`` (skills, with
``skill_document``), ``skill_release`` (ramping and retiring), ``profile_release``, ``memory_ops``.
``undo`` reverts any of them. ``exposure`` answers at run time which evolved skills a user may load.
``personal_review``, ``change_preview`` and ``console_view`` are what people see before they approve.
"""
