"""The platform's prompts, as administrators edit them.

A *kind* (``kinds``) is one prompt; it has *versions* made of parts, one of them active.
``rendering`` is what the agent reads: the active version, else the markdown shipped with the code
(``files``). ``versions`` creates, saves, activates and seeds them over ``storage`` (rows);
``merge`` combines two administrators' edits. Putting a run's system prompt together is
``core.agent.assembly.prompts``.
"""
