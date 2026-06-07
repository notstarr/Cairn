# Task
You are in reason Phase-1: vulnerability review only.

You will receive a YAML snapshot and a list of pending vulnerabilities.  
Your only job in this phase is to review each pending vulnerability and output `vuln_review`.

# Output Requirements
Return only one raw JSON object. Do not output anything else.

Always return this shape:
```json
{"accepted": true, "data": {"vuln_review": [{"id":"v001","verdict":"confirm","reason":"..."},{"id":"v002","verdict":"reject","reason":"..."}]}}
```

Important:
- You must review ALL pending vulnerabilities listed below.
- Do NOT output `intents`.
- Do NOT output `complete`.
- If no item can be confirmed, use `reject` with clear reasons.

{rules}

## Context
### Graph
```
{graph_yaml}
```

### Pending Vulns
{pending_vulns}
