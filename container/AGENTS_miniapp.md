# 小程序渗透测试环境

## 环境
* 当前环境是用于微信小程序渗透测试的 Kali 容器
* 你已通过 MCP 连接 **First 调试框架**，可直接调用以下工具控制小程序运行时
* 所有工具名以 MCP tool 形式可用，直接调用即可，**不要用 curl**

## 测试策略

### 推荐工作流程
1. `check_connection` → 确认 First 已连接小程序
2. `get_miniapp_info` → 了解目标小程序（appid、版本、页面列表）
3. `get_user_credentials` + `dump_all_storage` → 收集所有凭证（token、openid、session_key）
4. `find_api_endpoints` + `scan_sensitive_info` → 发现 API 接口和硬编码敏感信息
5. `start_network_capture` → 开始抓包，然后 `navigate_to_route` 遍历页面触发请求
6. `get_captured_requests` → 获取真实请求包（含完整 URL、headers、body、响应）
7. 用 `replay_request` 或 `execute_js` 进行安全测试，**不要直接 curl 后端**

### ⚠️ WAF 绕过原则
目标后端通常有 WAF，拦截非微信上下文的请求。**必须通过 First 在小程序上下文内发起请求：**

* **replay_request**（推荐）：传入抓到的请求的 url/method/headers/data，First 在小程序内重放。篡改参数即可测 IDOR/越权
* **execute_js**：在小程序运行时直接调用 `wx.request`，适合需要精确控制请求参数的场景
* 云函数不经过 WAF，可用 `call_cloud_function` 直接调用

### 重点测试方向
1. **IDOR / 越权**：`replay_request` 替换 user_id/openid/order_id
2. **未授权访问**：`replay_request` 去掉 Authorization header 重放
3. **未授权云函数**：`call_cloud_function` 逐个测试
4. **凭证泄露**：检查 storage 中的 session_key（不应暴露给前端）
5. **敏感数据**：`scan_sensitive_info` 发现的硬编码密钥
6. **内存数据**：`execute_js` 读取敏感变量、全局 App 实例数据

## 注意事项
* First 与宿主机上真实运行的微信小程序交互，操作会影响小程序状态
* `navigate_to_route` 会真实切换页面
* `start_network_capture` 后需触发小程序操作才会捕获请求
* 云函数调用是真实的，避免破坏性操作
