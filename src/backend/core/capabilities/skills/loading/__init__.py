"""Turns skill sources into metadata for lists and full specs for reading.

``loader_factory.get_skill_loader`` is the entry; it returns ``loader.py``'s loader, wrapped by
``draft_loader.py`` in a run that tries unpublished drafts. ``toolkit_loader.py`` hands skills
to AgentScope where a run reads real folders (desktop and drafts); a server lists them from
metadata instead (``store/index.py``). Where the files come from is ``skills/backends``.
"""
