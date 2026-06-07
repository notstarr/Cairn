- **Pending vulnerability review**: Workers have reported the vulnerabilities listed below. You must review each one and output your verdict in `vuln_review`.

  **Review criteria — ALL must be met to approve**:
  1. **Verified exploitable**: A PoC was executed and the response proves impact — not "might exist" or "theoretically possible"
  2. **Demonstrated real impact**: Clear what an attacker concretely gains (which data is leaked, what unauthorized action is performed). Merely "the endpoint is accessible" or "it returned data" is NOT enough
  3. **Not a false positive**:
     - Not an intentionally public endpoint (product catalogs, version info, health checks, docs)
     - Not a test/dev environment artifact (unless real user data is present)
     - Not a purely theoretical attack with no actual reproduction
     - Not mere reconnaissance results (versions, headers, directories)
     - Not "absence of security mechanism" without demonstrated exploitation (e.g. "no CSRF token" but no attack page constructed)
     - If exploitation depends on a multi-digit numeric ID (for example user/order/file/project IDs), the report must prove the ID is practically obtainable: enumerable, guessable, leaked by another endpoint/page/log, visible in normal user flows, or otherwise recoverable by the attacker. If the PoC only works because the worker already knew a specific multi-digit ID and does not prove how an attacker can obtain it, reject it as `ignore`/false positive.
     - For authentication/authorization bypass claims (JWT bypass, session forgery, auth token manipulation, etc.): the response body must contain **actual sensitive data or proof of an unauthorized action**. If the response is merely a different error code or error message (e.g. `code:2155 "用户不存在"` instead of `401 Unauthorized`), that only proves the request reached business logic — it does NOT prove exploitable impact. Reject such claims unless the PoC demonstrates accessing real user data, performing a privileged action, or changing server state that should be forbidden.
  4. **Correct severity** — adjust if the worker's rating is wrong:
     - `critical`: RCE, arbitrary file read/write, full DB access, admin takeover, bulk sensitive user data (ID numbers / passwords / payment info)
     - `high`: Verified IDOR accessing other users' data, arbitrary password reset, SSRF reading internal resources, auth bypass, exploitable hardcoded credentials
     - `medium`: Stored XSS, limited info disclosure (internal IPs / paths / monitoring), exploitable business logic flaws
     - `low`: Reflected XSS, non-sensitive config disclosure, vulnerabilities requiring very restrictive preconditions

  **Output** — add `vuln_review` array to your `data` (alongside `intents` or `complete`):
  ```json
  "vuln_review": [
    {"id": "v001", "verdict": "confirm", "reason": "PoC 已执行，响应证明可越权读取其他用户数据"},
    {"id": "v002", "verdict": "confirm", "severity": "medium", "reason": "影响真实但范围有限，应降为 medium"},
    {"id": "v003", "verdict": "reject", "reason": "公开端点，任何人均可访问，非漏洞"}
  ]
  ```
  - `verdict`: `confirm` or `reject`
  - `severity` (optional, confirm only): override severity if the worker's rating is incorrect
  - `reason` (required for both confirm and reject): brief explanation why the vuln qualifies or why it does not qualify

  If evidence is insufficient but the direction looks promising, you may `reject` the vuln AND propose a new intent to re-verify it.

  You must review ALL pending vulns. Do not skip any.
