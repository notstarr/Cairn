# 小程序渗透测试环境

## 环境说明
* 当前是微信小程序渗透测试的 Kali 容器，安装了所有常见安全工具
* 通过 MCP 连接了 **First 调试框架**，可以直接控制宿主机上运行的微信小程序
* First MCP 工具直接调用工具名即可；普通 Kali 工具（curl、nuclei、ffuf、playwright 等）正常使用
* **小程序 API 后端有 WAF，但 WAF 只检查请求头，不检查客户端 IP。只要携带从 `get_captured_requests` 抓到的完整原始 headers，直接 curl 可以绕过 WAF**

## First MCP 工具列表

| 工具 | 用途 |
|------|------|
| `check_connection` | 检查 First 是否已连接到小程序运行时 |
| `get_miniapp_info` | 获取 appid、版本号、所有页面路由列表 |
| `get_user_credentials` | 读取当前登录用户的 token、openid、session_key 等凭证 |
| `dump_all_storage` | 导出小程序 localStorage 全部键值 |
| `read_storage` | 读取指定 key 的 storage 值 |
| `get_app_global_data` | 读取 App 实例的 globalData（全局变量、用户信息等） |
| `get_current_page` | 获取当前页面路径和页面数据 |
| `navigate_to_route` | 跳转到指定页面路由，触发页面逻辑和网络请求 |
| `execute_js` | 在小程序运行时执行任意 JavaScript，可调用 wx.request 等 API |
| `start_network_capture` | 安装 wx.request Hook，开始捕获后续所有网络请求 |
| `get_captured_requests` | 获取已捕获的请求列表（URL、method、headers、body、响应） |
| `replay_request` | 在小程序上下文内重放一个请求（可修改任意参数，绕过 WAF） |
| `intercept_network_requests` | 拦截并实时修改网络请求 |
| `set_request_headers` | 全局注入自定义请求头 |
| `find_api_endpoints` | 从解包源码中静态提取 API 端点 |
| `scan_sensitive_info` | 扫描源码中的硬编码密钥、token、URL、配置等敏感信息 |
| `inject_hook_script` | 向小程序注入自定义 Hook 脚本 |
| `get_all_routes` | 列出所有可访问的页面路由 |
| `bypass_auth_check` | 尝试绕过页面鉴权跳转限制 |
| `get_cloud_calls` | 获取已捕获的云函数调用记录 |
| `call_cloud_function` | 直接调用指定云函数（不经过 WAF） |
| `enable_cloud_function_hook` | Hook 云函数调用，监控参数和返回值 |
| `list_decompiled_apps` | 列出已解包的小程序（可读取源码文件） |

## 注意事项
* First 操作的是宿主机上真实运行的小程序，`navigate_to_route` 会真实切换页面，云函数调用是真实的
* `start_network_capture` 后需要触发页面操作才会捕获到请求
* 不要局限使用mcp进行渗透测试，按需调用即可

## WAF 绕过：curl 重放工作流

WAF 只验证请求头，不检查 IP。用 `get_captured_requests` 抓到真实请求后，**把所有 headers 原样复制给 curl**。

流程：
1. `start_network_capture` 开始抓包
2. 触发目标页面操作（导航、点击等），产生真实请求
3. `get_captured_requests` 取出请求，复制其中**全部** headers 和 URL
4. 用 curl 携带这些 headers 重放原始请求，确认可正常返回
5. 在保持 headers 不变的前提下，修改 body 参数（替换他人 ID、越权字段等）进行测试

**注意**：缺少任何一个 header 都可能被 WAF 拦截；session 有效期有限，抓到请求后立即测试。

## 不算漏洞的情况

以下发现**不构成可报告的漏洞**，不要上报，也不要花时间深入测试：

* **CORS 配置问题**：单纯的 Allow-Origin 反射、通配符等，除非能结合可利用子域（有 XSS 或子域接管）构造完整攻击链
* **明文存储非敏感数据**：localStorage 存用户 ID、昵称、偏好设置等非凭证数据不算漏洞
* **用户本人的数据可见**：能查到自己的手机号、订单、地址等是正常功能，不是漏洞
* **测试环境暴露**：测试域名/API 可访问，但无法读写敏感数据、无法影响生产环境
* **框架/服务器版本泄露**：HTTP 头暴露版本号、框架报错信息等，单独不构成漏洞
* **CDN/静态资源配置**：静态资源域名的 CORS 允许任意来源（静态资源本身无需保密）
* **Source Map 泄露**：JS 源码可还原，但如果没能从中获取可利用的密钥或发现新攻击面
* **公开数据接口**：无需认证返回商品列表、活动信息等本就公开的业务数据

