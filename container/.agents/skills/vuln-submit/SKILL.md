---
name: vuln-submit
description: 当你确认发现了合格的漏洞、需要填写 vulns 数组时，先读取本 skill 了解字段格式和示例
---

## 漏洞提交格式

在最终 JSON 输出的 `data` 中包含 `vulns` 数组即可提交漏洞，系统会自动提取入库。不需要调用任何 API 或执行任何命令。

所有漏洞字段必须使用中文（简体中文）填写。

### 字段要求

```json
{
  "title": "简短标题，包含具体端点和攻击手法（如 POST /api/v1/orders IDOR越权）",
  "severity": "critical|high|medium|low",
  "description": "攻击者可以……，影响是……（300字以内）",
  "evidence": "复现证据：curl 命令（JWT/cookie/token 等长凭据用 <token> 省略）+ 响应关键部分，能说明漏洞成立即可"
}
```

### 示例

```json
{
  "accepted": true,
  "data": {
    "description": "测试了 /api/v1/admin 端点，发现 /api/v1/orders 存在IDOR越权漏洞（详见vulns）。其余admin端点均需认证，未发现其他可利用漏洞。",
    "vulns": [
      {
        "title": "GET /api/v1/orders IDOR越权访问任意订单",
        "severity": "critical",
        "description": "任意已认证用户可通过遍历 org_id 参数访问所有组织的订单数据，泄露订单金额、收件人姓名、手机号、地址等敏感信息",
        "evidence": "curl -H 'Authorization: Bearer <token>' 'https://target/api/v1/orders?org_id=1'\n\n响应关键部分: {\"orders\":[{\"name\":\"张三\",\"phone\":\"13800138000\",...}]}"
      }
    ]
  }
}
```

若未确认任何漏洞，省略 `vulns` 字段或设为空数组。
