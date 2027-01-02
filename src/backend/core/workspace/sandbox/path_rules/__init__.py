"""What a path means in a conversation's workspace, and which paths a tool may name.

Start at ``resolution``: it picks ``container`` or ``desktop`` for the current deployment, and
the tools only call it. ``containment`` is the plain "inside this directory" check;
``local_projects`` links a desktop project folder into the workspace. Whether an allowed path
still needs the user's approval is decided in ``permissions``.
"""
