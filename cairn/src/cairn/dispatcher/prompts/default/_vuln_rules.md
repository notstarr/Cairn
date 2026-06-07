- **Vulnerability reporting**: When you discover a security issue that appears exploitable, include it in the `vulns` array. Focus on exploring and discovering — your findings will be reviewed by a separate review phase, so preliminary reports are welcome.

  **Basic rules**:
  1. You must have executed a test and observed a response that suggests the issue is real (not purely theoretical speculation)
  2. In `description`, clearly write the exploitation conditions: required role/login state, controllable parameters, target endpoint, preconditions, and the exact condition under which exploitation succeeds
  3. Save evidence: the curl command you used and the key part of the response
  4. Do not report the same issue twice (same endpoint + same attack technique)
  5. Reconnaissance results (tech stack versions, directory structures, response headers) are NOT vulnerabilities — write them into `description`/`fact.description`

  **Vuln format** — each item in the `vulns` array:
  ```json
  {
    "title": "简短标题，包含端点和攻击手法（如 GET /api/orders IDOR越权）",
    "severity": "critical|high|medium|low",
    "description": "利用条件：需要……；攻击方式：攻击者通过……；影响：可以……",
    "evidence": "curl 命令（JWT/cookie/token 等用 <token> 省略）+ 响应关键部分"
  }
  ```
  - `description` must explicitly include `利用条件` (exploit conditions). Do not only describe impact.
  - If the exploit only works under a specific account type, tenant, object ownership relation, network position, feature flag, or parameter value, write that condition in `description`.

  **Handling**:
  - Potential vulnerabilities → include in `vulns` array AND briefly mention in `description`/`fact.description`, including the exploitation conditions
  - Non-security findings (recon, anomalies, unproven suspicions) → write to `description`/`fact.description` only, so the review phase can decide whether to investigate further
