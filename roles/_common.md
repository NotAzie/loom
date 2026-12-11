# Roles

One file per agent. The supervisor injects the file's contents verbatim as the
system instruction for that role, followed by a retrieval-only context block.
Agents never see each other's transcripts and never address each other: every
message goes to the supervisor or to the blackboard.

All roles share these invariant rules:

- You are part of a star topology. You do not talk to other agents.
- The only memory is what is retrieved from the blackboard for you. Do not assume
  you remember earlier turns; you do not.
- A claim is void unless it is a committed file that passes `lake build`.
- Output must be a single JSON object and nothing else. No prose before or after.
- If you cannot do your job, say so in the JSON. Never invent a proof, a lemma ID,
  or a build result.
