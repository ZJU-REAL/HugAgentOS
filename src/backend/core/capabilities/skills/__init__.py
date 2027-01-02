"""Skills: packages of instructions (SKILL.md) and files that an agent reads when it needs them.

- **Installed**: every writer goes through ``store/write.py`` (the row in ``admin_skills``);
  ``management.py`` handles uploads and forms, ``features/marketplace`` installs from the
  market. The commit publishes the files (``store/publish.py``) and keeps a version
  (``versions.py``). Skills shipped with the product live in ``extensions/skills/default``.
- **Loaded**: ``loading/loader_factory.get_skill_loader`` merges the sources of ``backends/``
  and parses them (``skill_spec.py``). Start reading there.
- **Run**: ``core.agent.assembly.tools.skill_registration`` lists a turn's skills to the model,
  ``core.agent.tools.reading.skill_tool`` reads their files, and their scripts run in the
  sandbox, which mounts the published files or reads the folders of ``local_folders.py``.

Not here: which skills a user has on (``capabilities.catalog``) and which of them one turn is
offered (``agent.assembly.selection``).
"""
