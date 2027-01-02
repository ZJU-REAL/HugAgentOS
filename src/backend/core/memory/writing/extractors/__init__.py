"""One extractor per kind of memory: a prompt over the turn, answered as JSON.

- `identity` → name / organization / department / role → L1 profile
- `preference` → format / verbosity / style / taboos → L1 profile
- `procedural` → how work is done here (orderings, definitions, checks, red lines) → L2
- `graph` → stable relations between entities → L3
- `task` → what this chat is working on → the chat row

There is no extractor for business facts: a fact decays from the moment it is written, so
remembering it means confidently recalling a stale number instead of looking the current one up.
"""
