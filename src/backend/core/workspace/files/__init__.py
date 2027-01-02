"""Files: where they are stored, whose they are and what is in them.

- ``storage``   — object storage behind one interface
- ``spaces``    — the directory tree of a user or a team, and who may open it
- ``artifacts`` — files with an id: what a chat shows, whether uploaded or generated
- ``content``   — reading a file: parsers, previews, archives, validation

``uploads`` stores what a user brings in (its snapshot, its row and the copy in a space),
``folder_batch`` creates many folders at once, ``artifact_bytes`` gives the agent a file's bytes.
``edition`` is where team spaces come in. Projects are ``core.workspace.projects``.
"""
