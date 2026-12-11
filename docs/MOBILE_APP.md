# 移动 PWA 预览与配对合同

核对日期：2026-11-29。该阶段落实 O06 的本地 PWA 外壳、一次性设备配对、设备会话、撤销和离线壳；不把本机回环页面冒充已完成远程客户端。

## 当前交付

- `/mobile/`：390px 优先的独立 PWA 页面，浅色、深色、跟随系统，底部导航和安全区适配。
- `manifest.webmanifest`：`display=standalone`，作用域 `/mobile/`，本地 SVG 图标。
- Service Worker：只缓存静态离线壳、manifest 和图标；不缓存 `/v1/mobile/session`、`/v1/mobile/data` 或任何业务 API。
- 负责人登录后可从已启用团队成员生成 5 分钟一次性配对码。
- 配对成功使用独立 `HttpOnly; SameSite=Strict` 设备 Cookie；设备令牌只在内存和数据库中保存 SHA-256 摘要。
- 设备端只返回成员已启用读取授权精确匹配的任务摘要与运行聚合；任务必须绑定现有商品工作项，并精确匹配平台、店铺、市场和可选工作项。
- 摘要不含完整任务 payload、商品或订单明细、客户、金额、财务和凭据；即使授权匹配，设备也不能发送模型、审阅、修改或控制操作。
- 负责人可撤销设备；撤销或成员停用后，设备会话立即返回未授权。
- 离线时仅显示静态外壳和“当前离线”提示，不把旧 API 数据当作实时结果。

## 明确关闭

- 不在公网监听；`server.py` 仍只接受回环 Host。
- 不运行跨网服务、TLS 终止、域名或反向代理。
- 不发送模型请求，不继续任务，不审阅、上架、发消息、付款、采购或控制设备。
- 不从飞书、企业微信、微信、钉钉或手机采集中推断客户端完成。
- 不提供 iOS/Android 原生包、推送通知、后台唤醒或应用商店分发。
- 不显示未绑定工作项、跨店、未授权或已过期授权的任务；这些任务只进入汇总计数。完整会话接续、可信远程传输和目标身份体系仍待验收。

## 接口

负责人工具：

- `commerce_mobile_device_list`
- `commerce_mobile_pairing_create`
- `commerce_mobile_pairing_cancel`
- `commerce_mobile_device_revoke`

本机 PWA 路由：

- `GET /mobile/`
- `GET /mobile/manifest.webmanifest`
- `GET /mobile/sw.js`
- `GET /mobile/icon.svg`
- `POST /v1/mobile/pair`
- `GET /v1/mobile/session`
- `GET /v1/mobile/data`
- `POST /v1/mobile/logout`

实现：[device_access.py](../commerce/device_access.py) · [mobile_app.py](../commerce/mobile_app.py) · [PWA 源文件](../commerce/web/mobile/) · [合同测试](../commerce/qa/test_device_access.py) · [浏览器专项](../commerce/qa/mobile_pwa_ui.mjs)

## 验收边界

合同测试覆盖一次性配对码、摘要存储、禁用成员、过期/取消、设备与成员撤销、修订/幂等冲突，以及精确授权任务与跨店/未绑定/无授权任务隔离。浏览器专项覆盖负责人页、配对、授权任务摘要、未绑定任务不泄露、运行聚合、Service Worker、离线和在线恢复、设备撤销、浅深主题、390px 溢出和控件名称。

上述通过只证明本机 PWA 与配对合同。跨网认证、目标服务器恢复、手机实收通知、原生 App、物理设备控制、宿主版本和真实经营动作仍需分别验收。
