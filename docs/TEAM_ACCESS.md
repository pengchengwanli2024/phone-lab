# 团队与访问合同

核对日期：2026-11-29。适用范围是本机负责人对 O04 的成员、店铺、动作和数据范围配置，以及 O06 后续可信传输所需的最小策略基础。当前版本不开放公网或跨机器入口。

## 边界

- 本机负责人是唯一有效身份，服务仍只监听回环地址。
- 角色名称、成员名称、MCP client、技能文字和模型输出都不能产生权限。
- 新成员、新授权和修改后的授权默认停用；启用成员与启用授权是两个独立确认步骤。
- 授权按平台、店铺引用、市场、可选商品工作项、动作和数据范围精确匹配，不使用名称推断。
- 撤销成员会停用该成员全部授权；撤销授权只停止未来匹配，不撤回已完成的外部动作。
- 响应始终标明 `remote_access.enabled=false`。即使 `policy_allowed=true`，`effective_allowed` 仍为 false，原因是 `trusted_remote_transport_not_configured`。
- 审批、付款、采购、广告、上架、消息和设备控制仍需各自领域的对象审批、执行器和回读，不由本页授权直接触发。

## 动作与数据范围

允许登记的动作：

| 动作 | 含义 |
| --- | --- |
| `read` | 读取业务摘要与已授权资料 |
| `draft` | 编辑本地业务草稿 |
| `review` | 记录本地审阅 |
| `execute_local` | 执行既有本地计算或整理任务 |
| `execute_external` | 未来受控平台动作；当前执行器逐项独立验收 |
| `send_message` | 未来客服或通知发送；当前不调用渠道 |
| `manage_connections` | 未来连接管理；当前不授予凭据或网关权限 |

允许登记的数据范围：

| 数据范围 | 含义 |
| --- | --- |
| `summary` | 对象摘要 |
| `evidence` | 来源与证据 |
| `drafts` | 内容、研究、报价等草稿 |
| `orders` | 订单和履约 |
| `finance` | 成本、费用、结算和回款 |
| `devices` | 设备状态；不授予控制 |
| `runtime` | 任务与运行状态 |

## 状态与写入

1. 保存成员：生成 `teammember_*`，状态为 `disabled`，修订递增。
2. 启用成员：明确确认后变为 `active`；没有授权仍然不能匹配。
3. 保存授权：按成员与精确范围生成 `teamgrant_*`，始终保持 `enabled=false`。
4. 启用授权：成员必须为 `active`，请求校验修订、确认和幂等键。
5. 撤销授权或成员：状态和审计写入同一 SQLite 事务，旧审批和历史任务保留。
6. 冲突、同键异参和撤销后的写入均拒绝；旧输入由页面保留。

工具入口：

- `commerce_team_access_get`
- `commerce_team_member_save`
- `commerce_team_member_enable`
- `commerce_team_member_revoke`
- `commerce_team_grant_save`
- `commerce_team_grant_enable`
- `commerce_team_grant_revoke`
- `commerce_team_access_check`

实现：[team_access.py](../commerce/team_access.py) · 页面：[team-access-page.tsx](../commerce/workbench/src/team-access-page.tsx) · 合同测试：[test_team_access.py](../commerce/qa/test_team_access.py) · 浏览器专项：[team_access_ui.mjs](../commerce/qa/team_access_ui.mjs)

## 尚未关闭

- 目标服务器、域名、TLS、可信身份提供方和跨网访问策略未选择。
- 设备或浏览器配对、撤销传播、离线重连和跨机撤权演练未实现。
- 真实成员、真实店铺和操作权限由负责人另行确认；本页不读取个人资料或凭据。
- 完整 O06 独立客户端、同会话接续、模型选择、任务审阅和设备控制另行交付。
