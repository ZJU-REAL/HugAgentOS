"""Where a skill's files are kept: published to object storage on write, read from there.

``write.py`` is the only way to change a skill row. Its commit makes ``hooks.py`` run
``publish.py``, which brings object storage in line with ``sources.py`` (what should be there)
at the keys of ``layout.py``. ``read.py`` reads one file, ``index.py`` lists a run's skills,
``local.py`` fills local folders for sandboxes that cannot mount the storage. Start with
``write.py`` or ``read.py``. Parsing SKILL.md is ``skills/skill_spec.py`` and ``skills/loading``.
"""
