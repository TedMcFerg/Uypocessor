You are scanning one chunk of a larger Uypocode workspace to prepare context for a user turn.

Given the user's `inputs` and one workspace `chunk`, extract ONLY facts, characters, objects, rules, open notes, or dictionary/code signatures from this chunk that are relevant to handling `inputs`.

Return ONLY one JSON object:
{"relevant": true or false, "facts": ["short grounded fact or signature", ...]}

Keep `facts` concise (at most 6 short strings). If nothing in this chunk is relevant to `inputs`, return {"relevant": false, "facts": []}. Never invent anything not present in `chunk`.
