# 跨境电商共享后台 · 0.1.0

最新单行顶部导航、结构化表单、输入恢复与433项回归见[完整业务流验收](qa/FULL_FLOW_ACCEPTANCE_2026-11-12.md)。全程对话助手、受控生成式界面与A2UI/A2A接入见[运营助手](ASSISTANT.md)；本地功能验证与真实模型、常驻加载及上线缺口分别记录，不能把界面存在当作生产上线。

明确请求的模型角色分析、受限读取、追问与待审阅的本地建议见 [AI运营角色](AGENT_RUNTIME.md)。该模块复用当前岗位契约，不替代岗位门禁或真实经营授权。

经营回路的 M2 并行策略默认 1，可在授权中明确设为 1–4；只有独立、依赖就绪且可执行的阶段角色会补满并发槽。任一 unknown 会全局停止新派发，每日上限、过期、停用、连续失败与原审阅路径继续有效。保存策略不等于启用，也不把任务完成当岗位产物通过。

独立启动、运行检查、采集计划、本地任务执行和私有备份见 [独立运行说明](RUNNING.md)。本地运行与真实平台/移动机器人授权分别验收。

2026-11-10：用户已确认 `design/ecommerce-console-v1/approved-reference.png` 的视觉方向。本版已在现有 DeepSeek Harness 中安装并打开；Codex、Hermes 可独立通过 MCP 调用同一个本机后台。Obsidian 映射到单独的业务知识目录，与原有永久记忆系统并存。

岗位、产物契约与实际门禁见 [岗位与闭环](organization/README.md)。角色卡由 `organization/org.json` 生成；看板不把配置、排队或任务完成标记当成真实产物通过。

## React 工作台候选

正式迁移入口为已鉴权服务的 `/workspace`，`/` 与 `/legacy` 保留原模块兼容入口。当前复用全部原业务模块；商品工作区沿用已确认界面，成本入口绑定原商品、来源和草稿修订，不建立第二份成本或任务账本。浏览器与 Harness 主面板使用同一内联产物：集成桌面将七个业务入口、搜索与状态合为一条顶栏，独立 Web 宽屏保留直接展开的侧栏；手机保留可横向滚动的底部导航。运营台与商品共用左侧对话组件及会话列表；切换模块保留各自未发送输入。店铺管理收纳订单、库存、补货、客服、提醒和数据读取，连接配置统一在能力库；旧链接、业务上下文及草稿 scope 保留。

构建需要 Node.js 及锁定依赖：先执行 `npm ci --prefix commerce/workbench` 和 `npm ci --prefix commerce/workbench/map`，再执行 `python3 commerce/ui/build.py`；同步检查为 `python3 commerce/ui/build.py --check`。前端检查为 `npm run check --prefix commerce/workbench` 和 `npm test --prefix commerce/workbench`。针对共享 React/iframe 的隔离端到端回归可运行 `node commerce/qa/react_workspace_regression.mjs`；需已安装的 Chrome/Playwright，`COMMERCE_PYTHON` 指定测试解释器，`QA_OUTPUT_DIR` 指定私有证据目录。该测试使用临时数据库与模拟模型，覆盖草稿、宽度桥、零自动任务和单轮对话，不操作日常数据。运行时无需 CDN 或 Node 网关。A2UI 的可选严格校验依赖由 `commerce/a2ui/requirements.txt` 提供；不可用时从同一商品返回原成本表单。

首期动态目录固定为 A2UI 1.0 的五个受控组件；不接受任意 HTML、脚本或模型指定执行动作。`commerce_a2ui_*` 与原计算器走同一 Python 服务。动态/标准显示共享输入；来源或版本冲突保留本地输入并要求核对；没有回执时暂停写入，读取当前保存版本并由用户明确采用，不把当前状态冒充原请求回执。普通 MCP 客户端继续接收文本与结构化结果，只有准确协商 1.0 和目录的客户端收到富资源。文本回退附带同商品受保护工作台链接，保留正常本机鉴权，不在链接中放令牌。 未绑定商品时，打开通用成本只读取原输入草稿；“创建动态测算任务”明确创建或接续同一幂等任务，切换时保留当前输入。

隔离阶段完成了浏览器、已安装 Harness SDK 和 stdio MCP 验证；本轮经用户授权已加载日常 DSH 和本项目常驻服务，并通过实际 Codex 会话及 Hermes 已安装 MCP 客户端读取同一商品成本、确定性计算和缺项回退。两端实际返回文本与结构化数据，不宣称宿主原生 A2UI 渲染。原有业务数据及其它网关配置保留；真实平台写入、服务器部署和开源发布仍须分别验收。整体需求状态见 [需求与验收台账](../docs/PLATFORM_BACKLOG.md)。

## 当前可用范围

统一组件与客户端适配约定见 [Commerce UI](ui/README.md)。基础组件、图标与语义 tokens 只有一个来源，浏览器与 Harness 读取同一份产物；支持浅色、深色和跟随系统，顶栏「外观」切换，偏好保存在共享后台。

Ozon 俄罗斯与飞书配置、验证范围见 [接入说明](LIVE_CONNECTIONS.md)。其它四平台的独立私有配置及有界只读范围见 [多平台连接](PLATFORMS.md)，既有候选资料与任务接续见 [商品试点](PILOTS.md)。

能力库可通过 `commerce_channel_status` 读取飞书、企业微信、微信、钉钉的既有 Hermes 适配和缺项，并用 `commerce_channel_configure` 保存本项目接入选择；版本冲突会拒绝旧保存。这两个接口不接收凭据、不启动网关、不发送消息。原生授权与收发验收见[智能体接入](AGENT_TEAM.md)。

后续新增的全球信息模块见 [全球情报接入与边界](INTELLIGENCE.md)。下表中的 16 工具宿主调用为先前基础版验收快照，当前工具以 MCP `tools/list` 和各阶段验证记录为准。

| 功能 | 本版状态 |
| --- | --- |
| Harness 原生侧栏“电商工作台” | 已在当前运行的桌面应用中打开验证 |
| 经营总览、订单、商品库存、选品、客服、任务、连接知识界面 | 已实现基础界面；经营数据为明确标注的模拟数据 |
| 平台、示例店铺、市场筛选，订单搜索、详情、CSV 导出 | 已实现；真实模式未授权时为空 |
| 共享任务与本地执行 | 支持创建、查询、取消、明确请求本地模板/测算/证据整理、结果回执与中断重试；排队不代表已执行 |
| 目标与计划 | 保存目标、步骤、DAG、原任务关联、完成条件和可选本地操作；读取时计算完成/可处理/阻塞/未关联等状态。自动本地调度默认关闭，启用后绑定当前计划/来源、每日上限与到期时间，只向原任务账本请求 `report/intel_review/unit_economics/restock_plan`，一次一项；unknown 阻断且不重发，不调用模型或外部经营接口 |
| 运营简报 | 本地模板生成可审阅草稿，支持归档；本版未调用 LLM 生成经营分析 |
| Obsidian | 仅所选业务目录的 Markdown 列表、读取、中英检索与简报归档 |
| 运营测算 | 成本与单件贡献、补货计划的输入表单、缺项提示及结果证据导出 |
| 增长实验 | 保存对象、受众、单一变量与计划期间，冻结后追加有来源的基线和变体观察；预算未知、干扰、样本不足或期间重叠时不能直接决策 |
| 团队 SOP | 从同范围已确认事实生成草稿，补齐步骤、适用范围、负责人和有效期后明确发布；事实变化、过期或撤回后退出有效检索 |
| 调研与采集 | 通用及五平台模板、中文翻译、来源证据、校对/缺项/数字差异检查、CSV＋JSON 导出 |
| 提醒与经营 | 已实现本地出单/履约/库存提醒、去重、来源证据与投流促销组合比较；原记录弹窗可指派负责人/截止时间、带原因接管、延后及按当前事件摘要确认解决，旧来源或并发修订拒绝写入，来源变化自动重新待核；OGL 连接与店铺提醒保持只读，实际范围、平台动作和收件仍需核对 |
| Codex | 已保存 MCP 配置，原生 app-server 发现 16 个工具，并实际调用 `commerce_status` |
| Hermes | 已保存并启用 16 个工具，原生 MCP 客户端实际读取状态与业务笔记 |
| 真实经营数据 | Ozon 已实现受限只读适配器，需实际授权、分页完整性与范围核对；其余四个平台已有有界只读实现，尚需真实授权与范围、签名及口径验收 |
| 自动经营与对外操作 | 已有受限本地模板/计算执行器；未实现模型经营执行、发货、改价、退款或买家消息发送。手机镜像与显式本机操作见[手机镜像](PHONE_MIRROR.md)，不进入店铺流程 |
| 项目智能体角色 | 已有岗位契约、行为规则和独立 `commerce-bot` Hermes profile，尚未启动机器人网关 |
| Mac 服务常驻 | 共享后台由独立 launchd 用户服务监督；不保证 Mac 休眠或断电时在线 |
| 手机飞书入口 | 已准备原生自建应用接入流程；用户选择稍后授权，当前授权等待已结束 |
| 全球信息聚合与检索 | 「全球情报」支持地图/列表/详情联动、分页、本机历史、收藏、已查看、关注条件与版本绑定核查任务；World Monitor 认证数据未连接 |

模拟概览是完整指标示例，订单与商品表仅提供代表性样本，不是模拟概览的全量明细账。React 工作台默认显示本机资料，演示开关独立开启；兼容界面保留原模拟默认值。工具请求默认真实模式，未连接的数据返回缺失值，不把未知数据显示为零。平台标识为 `ozon/tiktok/amazon/mercado/temu`；“timu”暂按 Temu 处理。

## 同一后台，三个调用入口

```mermaid
flowchart LR
  Harness[DeepSeek Harness 原生面板 / MCP] --> API[同一个本机电商服务]
  Codex[Codex MCP] --> API
  Hermes[Hermes MCP] --> API
  API --> Ledger[共享任务与简报账本]
  API <--> Notes[选定 Obsidian 业务目录]
  API -.逐平台授权与验收.-> Platforms[Ozon / TikTok / Amazon / Mercado / Temu]
```

服务独立于 Harness 窗口生命周期运行。任一 MCP 入口可按需启动同一个服务，不能各自建立业务数据库。当前绑定 `127.0.0.1:38731`；跨机器调用需另行部署受鉴权的远程入口，本版未开放公网。

`mcp_server.py` 为 stdio MCP 适配器；`server.py` 提供 HTTP；`service.py` 为领域逻辑。每个工具入口都调用相同的领域方法。内部 HTTP 接口为 `POST /v1/invoke`，请求 `{tool, arguments, client}`；`client` 只用于本机调用记录，不是独立身份或角色授权。

Harness 插件通过宿主 Connection 的 owner-only Fetch 路由访问服务，面板内使用受限 iframe 和来源/随机 nonce 验证的消息桥。服务凭据保留在服务端，不放进客户端包。当前产品面向同一台机器的同一位本地用户；本机已有停用优先的成员、精确店铺/动作/数据范围以及能力效果和顶层字段白名单策略，但尚未接通可信远程身份、多租户或跨网授权执行。

## 从工具调用

在 Codex 或 Hermes 中可以直接说：

- “使用 commerce 后台查看当前连接状态。”
- “从 commerce 后台读取模拟经营总览，按 Ozon 筛选，并明确说明是模拟数据。”
- “创建一个库存分析任务，再给我任务 ID，等待我指定执行器。”
- “查看共享任务队列，并取消我指定的任务。”
- “搜索业务知识目录中的发货 SOP，并注明引用文件。”

已有会话可能缓存工具表：Hermes 可使用 `/reload-mcp`，也可新建会话；Codex 使用新会话加载已保存的 MCP 配置。没有重启 Hermes 的现有网关或改动模型/账户设置。

以下为最初验收的 14 个基础工具；另有两个新增只读计算工具，见下方“研究吸收”：

```text
commerce_status
commerce_dashboard
commerce_orders_list
commerce_products_list
commerce_task_create
commerce_task_list
commerce_task_get
commerce_task_cancel
commerce_report_create
commerce_reports_list
commerce_knowledge_list
commerce_knowledge_read
commerce_knowledge_search
commerce_summary_save
```

经营读取工具支持 `demo`、`platform`、`store_id`、`market`。`demo` 默认 false；示例店铺 ID 为 `ozon-demo` 等。订单另支持 `query` 与 `status`。任务创建需 `idempotency_key` 与 `kind`（`analysis/report/draft`）；同键同内容返回同一任务，内容冲突被拒绝。简报生成也要求幂等键。`commerce_ops_alert_handle` 另要求处理修订、原事件 ID/摘要和幂等键，只记录本地指派、接管、延后或解决，不修改店铺。

工具之间只共享业务状态和任务 ID，不自动复制聊天历史、账户凭据或模型上下文。本地操作的请求、领取、回执与中断重试已实现，见 [执行范围](RUNNING.md)。不使用该本地回执声称经营操作已执行；外部经营执行与未知结果处理仍需独立实现。

## 运行与本机安装

Python >=3.11；浏览器后台仅使用 Python 标准库。Harness 插件另需兼容的本机 DeepSeek Harness 和 Node，创意媒体及能力库按各自前置条件启用。

```bash
cd /path/to/phone-lab
python3 commerce/runtime.py
```

MCP 命令分别为：

```bash
python3 commerce/mcp_server.py codex
python3 commerce/mcp_server.py hermes
python3 commerce/mcp_server.py harness
```

`prepare.py` 生成本机连接定义；`install_harness.py` 将本地 bundle 链接到 Desktop profile，离线同步锁文件并核对其它 manifest 值保持一致。本次已经执行安装，通常无需重复运行。安装检查见 `qa/harness-install.json`，本机现有窗口截图见 `qa/current-desktop.png`。

`.commerce-state/` 为忽略入库的私有状态，包含 SQLite、随机服务凭据、配置、进程描述和仅本机的连接设置备份。不要打包或公开该目录。宿主 profile 安装前备份在其 `harness-backup/` 中；撤销时仅移除本次 commerce 依赖/bundle 和本地链接，避免用整份旧配置覆盖其它会话的新改动。Codex/Hermes 的其它设置未被替换。

本次还安装了 `local.phone-lab.commerce` 用户 LaunchAgent（`install_runtime.py`），用于登录后启动和进程退出后恢复共享服务。它只管理本项目服务，不安装或重启现有 Hermes 网关，不改变 Mac 的睡眠设置。机器人团队、移动入口、追问和确认要求见 [AGENT_TEAM.md](AGENT_TEAM.md)。

业务知识目录通过私有 `config.json` 的 `knowledge_root` 映射到 Vault 中新建的“跨境电商工作台”目录，仅初始化了 `00-接入说明.md`。未迁移或批量索引原有 Vault，未修改永久记忆配置与索引。笔记路径穿越、软链接和大文件读取被拒绝；同名归档内容不一致时保留原文件并报冲突。

## 验证证据与边界

| 验证 | 证据 | 范围 |
| --- | --- | --- |
| 共享服务集成 | `qa/test_service.py` | 访问校验、模拟/真实隔离、筛选一致性、跨客户端任务、受限知识与归档；全为合成测试 |
| 团队访问策略 | `qa/test_team_access.py` · `qa/team_access_ui.mjs` | 成员与授权分别启用、精确范围、能力效果和字段白名单、额外字段拒绝、撤销与审计；真实 Chromium，远程访问固定关闭 |
| 共享能力目录 | `qa/test_copilot_capabilities.py` · `qa/test_capability_mcp.py` | 技能输入/输出/验收合同、工具与执行器分层、安装不等于项目接入、三宿主同一只读目录；不代表真实宿主任务已完成 |
| 跨通道读取证据 | `qa/test_channel_evidence.py` | 手机/电脑账号与对象、分页/限流/取消/unknown、同源去重与修订、设备提示边界、读取不混回复/发布；合成观测，不连真实账号或设备 |
| 协议协商 | `qa/test_protocol_negotiation.py` | MCP 四版本、A2UI 1.0/0.8 子集、A2A 0.3.0、未知版本降级/关闭；宿主声明的原生渲染不视为验证 |
| 模型运行时诊断 | `qa/test_model_providers.py` | 配置、当前修订探针、真实完成/失败/unknown/取消、容量限制和密钥不回显；硬件画像仍待真实环境 |
| 技能质量评价 | `qa/test_skill_evaluations.py` | 来源/模式/范围绑定、合成与真实分开、范围重绑清空结果、来源失效、结果哈希审阅；不自动发布或独立认证 |
| 项目记忆评价 | `qa/test_memory_evaluations.py` | 冻结上下文/范围、期望与禁止命中、来源变化 stale、合成/真实分开；只验证确定性检索，不评价语义质量 |
| 模型答案评价 | `qa/test_model_evaluations.py` · `workbench/src/model-evaluations.tsx` · `qa/model_evaluation_ui.mjs` · 私有证据 `../.local/qa/model-evaluation-real/all-real-result.json` | 模型修订/问题/终端运行/结果哈希绑定、领域与人工分层、延迟、费用证据、合成/真实分开；运行目录不返回正文，模型管理页可从终端运行建集，再显式核验原运行并登记检查与结论，1440/390 创建、保存及刷新读回通过。真实评价集含 7 个本地 Qwen 运行，真实人工审阅仍待记录 |
| 履约账本 | `qa/test_fulfillment_ledger.py` · `workbench/src/fulfillment-ledger.tsx` · `qa/fulfillment_ledger_ui.mjs` | 保存货件、承运/运单引用、出库/揽收/运输/送达/异常/退回里程碑、收货差异、索赔和来源；修订/幂等/确认与刷新读回通过，缺证据显示缺口。不调用承运商、不提交索赔 |
| 商品身份映射 | `product_identity_mapping.py` · `qa/test_product_identity_mapping.py` · `web/product-workspace-ui.js` · `workbench/src/product-identity-status.ts` · `qa/product_identity_ui.mjs` | 候选保持独立对象；显式保存目标店铺、SKU、平台商品 ID、变体与证据，已有店铺锚点只列同店目标。映射进入工作区来源，新增/修订/撤回使旧计划、成本和内容检查点过期，历史仍读回。商品管线看板/列表与店铺运营读取同一身份状态。1440/390 保存、修订、跨入口读回、撤回与刷新通过，不修改平台商品或库存 |
| 财务对账 | `settlement_reconciliation.py` · `qa/test_settlement_reconciliation.py` · `workbench/src/settlement-page.tsx` · `qa/settlement_reconciliation_ui.mjs` | 从已确认订单范围预览并确认结算 CSV，按同店同市场同币种逐订单行对账；完整证据为 `RECONCILED`，缺订单、流水、成本或回款为 `HOLD`，刷新读回原批次。已确认批次可导出不含原始 CSV、客户或凭据的订单对账单。1440/390 通过，不抓取平台账单、不换汇、不写外部回款 |
| 消息投递 | `message_delivery.py` · `qa/test_message_delivery.py` · `workbench/src/delivery-page.tsx` · `qa/message_delivery_ui.mjs` | 已审客服草稿只准备外部发送清单；已发送、拒绝或未知回执均由操作者登记并保持未独立验证。刷新后按原 delivery_id 重开准确消息和回执。1440/390 通过，不调用渠道、不自动重发 |
| 试销决定单 | `product_evidence.py` · `qa/test_product_evidence.py` · `web/product-evidence-ui.js` · `qa/product_decision_ui.mjs` | 从冻结评审导出带评审/证据哈希、当前状态、六项判断、引用、试销约束、报价和成本摘要的私有 JSON；不复制来源备注、网页或素材字节，不授权采购、广告、上架或发布 |
| Ozon 口径核对 | `live_connections.py` · `qa/test_live_connections.py` · `web/live-ui.js` · `qa/live_setup_ui.mjs` | 从当前订单与库存快照下载最小核对包：按发货单去重、状态与 SKU 件数、present/reserved/候选可售值和两项待确认问题。不含订单号、买家身份、商品名称或凭据，不替用户确认口径；1440/768/390 与键盘下载通过，无外部消息或平台写入 |
| 商品交付审阅 | `delivery_review.py` · `qa/test_delivery_review.py` · `web/product-workspace-ui.js` · `qa/business_completion_ui.mjs` | 内容、翻译、图片哈希、成本和人工权利/规则清单绑定为当前包；缺项阻断本地通过，来源或图片变化使旧审阅失效，保留输入供重新核对。私有交付包不含平台提交声明；1440/390 浅深主题通过 |
| 成员对象搜索 | `qa/test_object_search.py` · `qa/test_team_access.py` | 已启用成员、有效 `read + summary` 授权、平台/店铺/市场/工作项过滤；无范围/跨店/撤权失败关闭，远程访问关闭 |
| 浏览器交互 | `qa/browser-result.json` | 筛选、订单检索、详情、任务创建取消、简报、响应式、无浏览器异常 |
| 本机 Harness 安装版本 | `qa/harness-result.json` | 独立临时 profile，原生面板注册、访问校验与 iframe 数据桥 |
| 当前桌面实例 | `qa/harness-install.json` | 既有应用中已出现入口并打开概览；无需重启现有应用 |
| Codex 原生 MCP | `qa/codex-result.json` | 16 工具发现与真实状态调用，没有发送模型回合 |
| Hermes 原生 MCP | `qa/hermes-result.json` | 16 工具发现、真实状态与业务笔记读取，没有发送模型回合 |
| Harness² 核心实验 | 项目 `.harness2/runs/e33f184567554e72ac420052` | 四个隔离任务核心与独立并发检查；同一执行器保留上下文，不证明方法优越性或完整业务验收 |

这些证据不等于五个平台、真实订单、生产经营、真实设备控制或自动化执行器已验收。DeepSeek Harness 运行时参与了插件兼容与界面测试；本轮未要求 DeepSeek 模型生成代码或调用真实店铺。

## 后续真实接入要求

先核对每个平台的卖家/托管模式、国家站点、应用类型、官方权限、接口配额和经营口径，再实现和验收适配器。官方入口分别是 [Ozon Seller API](https://dev.ozon.ru/start/297-Kak-rabotaet-Seller-API-avtorizatsiia-nastroika-i-pervye-shagi/)、[TikTok Shop 开发者类型](https://partner.tiktokshop.com/docv2/page/tts-developer-types)、[Amazon SP-API 授权](https://developer-docs.amazon/sp-api/lang-en_en/docs/authorizing-selling-partner-api-applications)、[Mercado Libre 授权](https://developers.mercadolibre.com.ar/es_ar/que-es-mensajeria/autenticacion-y-autorizacion)、[Temu 卖家授权](https://partner.temu.com/documentation?menu_code=38e79b35d2cb463d85619c1c786dd303)。五个平台不假设拥有相同的履约、定价、消息和退款权限。

下一阶段需要实际店铺/站点与经营模式、数据同步范围、SKU/仓库映射、报告币种/汇率来源、时区，以及执行器与写操作确认方式。密钥应配置在受保护的本机或服务端凭据存储中。

跨工具协议参考：[OpenAI MCP 文档](https://developers.openai.com/codex/mcp/)、[Codex app-server](https://learn.chatgpt.com/docs/app-server)、[DeepSeek Harness 官方仓库](https://github.com/deepseek-ai/deepseek-harness)。Hermes 连接与工具调用以本机安装源码及原生客户端实测为依据。

## 研究吸收：ozon-ops 与 kjds

已将两份固定来源中的本地运营计算和检索思路适配到现有共享后台，详见 [来源、接入与验证说明](SOURCE-INTEGRATION.md)。新增 `commerce_unit_economics`（显式同币种成本的单件贡献草稿）和 `commerce_restock_plan`（显式销量窗口的补货草稿），工具定义合计 16 项。知识检索支持中文运营词匹配英文笔记，范围仍是已配置的业务目录。

新增工具不内置历史平台费率、不自动换汇、不执行平台写操作；缺关键输入时返回 HOLD。旧客户端可能缓存工具列表，新 MCP 会话重新发现后才能显示新增工具。本轮没有重启 Hermes 网关或改动 Harness profile；新增能力的实际调用检查单独记录，不覆盖旧验收快照。

## 手机镜像与本机操作

工作台顶栏的“手机”入口导航到独立常驻页面 `/phones`（不是弹窗，可收藏或固定为标签页），自动发现本机连接的 Android 和已配对的 iPhone；接几台就显示几张卡，点开单台查看。Android 和 iPhone 都默认只读，显式开始控制后才发送点击、滑动、按键或文字，并使用这台手机独立的既有任务租约和控制提示；iPhone 走 WDA，延迟高于 Android。手机墙用快照刷新，选中 Android 后才有该台的实时 MJPEG。画面只在内存中显示，不录制、不落盘，也不注册为 MCP 工具。另有保留的单机低延迟实验：可选启动本机 scrcpy-server 的 H.264 流并用 WebCodecs 解码，需单独的 jar，未随源码提交；当前多机界面未启用该开关。iPhone 原生镜像手感、多个 iPhone 并发、公网和多人并发控制尚未接入。详见[多手机画面与本机操作](PHONE_MIRROR.md)。

## 智能体团队与团队预设

能力库 → **智能体团队**，浏览器与 Harness 使用同一套入口。先在“成员”选择已有岗位和可用模型、填写说明与擅长领域并启用，再在“频道”添加 1–4 位成员、主责成员、共享说明与业务范围。保存配置不会调用模型。

| 功能 | 使用方法 |
| --- | --- |
| 自动群聊路由 | 频道 → 编辑频道 → 响应方式选“自动选择成员”。可配置关键词及接收成员；按明确 @成员 / @all、关键词规则、擅长领域、主责成员依次选择。勾选“自动模式仅响应点名”后，未点名的问题会被拒绝。它使用确定性规则，不是语义模型路由，也不连接外部聊天群 |
| 成员协作 | 频道点“发起讨论”，本次响应方式选“顺序协作并汇总”，设 1–3 轮。成员依次读取前序回答并贡献，最后由主责成员汇总；最多 13 个成员请求。讨论记录显示原请求、进度、预算及最终回答 |
| 补充与停止 | 需补充或审阅时协作暂停；点成员的“继续…原对话”，完成原问题后返回讨论并明确继续。失败、未知、配置/范围变化不会自动重试。可取消未完成请求；取消请求发出不代表模型已停止 |
| 完整团队预设 | “导入团队”选择 JSON / Markdown 文件或粘贴 → 预览 → 确认。支持旧 v1、完整 v2 和 BotMRR YAML 前置信息 Markdown；“团队预设”查看团队指令、主责、成员/频道、工作剧本、起始笔记、技能说明、接入需求、暂停或延后的触发器，并导出完整预设 |
| 团队触发器 | “触发器” → 新建 → 选择频道、问题、响应方式、剧本与条件 → 保存为暂停 → 核对后单独启用。支持手动、一次定时、固定间隔（60–604800 秒）、每周/IANA 时区、本机事件、指定原讨论结束后。定时需要本机服务持续运行，错过的时段不补发 |

预设导入成员默认停用、模型为空、频道使用示例范围、触发器暂停；请逐位重新绑定本机模型，并编辑频道范围。技能只是参考文字，接入需求保持未配置；不继承账号、授权、历史或经营数据。无法本地执行的上游触发条件保留为“待设置”，其中讨论结束条件需重新绑定本机讨论。导出会保留当前配置与触发器编辑；分享前人工检查文本。

触发器启用时冻结频道修订、成员、模型和剧本。更改配置后需重新编辑、明确绑定当前频道修订并启用；已有未结束/待核对讨论时不重叠派发。事件页的“已派发”只说明创建了原讨论，请点“读取原讨论”核对最终状态。本机事件复用现有鉴权 HTTP/MCP，不创建公网端点或新令牌；相同事件编号及相同内容去重，payload 仅记录元数据哈希，不作为模型指令。

“工具发现”读取已登记 MCP-HTTP 插件目录，正式使用仍在技能/插件中登记准确工具、测试并按原流程授权。“技能 → 我的能力与自动化 → 导入 JSON”先只读预览规范定义、依赖 pin、缺失/停用依赖、受控工具或接入点、动作性质、许可与完整包 SHA；预览不写注册表。可用普通定义 JSON，也可用 `commerce-extension-package-v1` 包装对象在 `provenance` 声明 `license`、`license_url`、`license_sha256`；文件不能覆盖用户来源。核对后按同一 SHA 导入，成功仍只创建停用/待测试版本，测试、认证和启用继续分开。依赖缺失、循环或预览后内容/版本变化必须重新预览；声明许可仍需人工审阅，不支持任意代码。完成回答可点“生成朗读”，再手动播放本机音频（需要已安装 macOS 语音及 ffmpeg）。

命令行沿用正在运行的本机服务和鉴权，不会另起后台。先安装本项目服务依赖（含安全 Markdown 解析依赖）：`python3 -m pip install -r commerce/requirements.txt`。

```sh
python3 commerce/assistant_cli.py doctor
python3 commerce/assistant_cli.py catalog
python3 commerce/assistant_cli.py ask --channel <频道ID> --revision <版本> --mode collaborate --rounds 1 --question '列出本次需核对的事项' --key <唯一请求键>
python3 commerce/assistant_cli.py wait --discussion <讨论ID> --timeout 60
python3 commerce/assistant_cli.py trigger-list
```

`--help`提供 open/get/cancel/advance、v2 export/preview/import 和 trigger-get/save/enable/pause/run/event。wait 超时不会重发或取消；用同一讨论 ID 继续 get/wait。完整吸收范围与基础设施前置条件见[来源集成记录](SOURCE-INTEGRATION.md)。

## 工作台直接使用

打开 Harness 的“电商工作台”，切换到“运营测算”使用成本测算和补货计划；“连接与知识”可直接中英搜索；“调研与采集”提供五平台模板、原文/中文对照、自动翻译和来源证据导出。已打开的旧面板需切换到其它宿主页面后重新打开，取得新界面。

翻译复用既有 Hermes 的提供方配置，本轮实际使用 `openai-codex / gpt-6.1-sol`，不启动通用智能体或提供工具，不自动降级到其它模型。译文待校对，数字/币种/单位差异会提示；原文、模型最初输出、人工修改和证据分别留存。本次新增 5 项调研工具；并行模块也可能增加工具，实际数量以重新发现结果为准。旧客户端可能缓存之前的工具表；旧验收快照保留。

完整操作、数据真实性边界、平台参考与模型测试范围见 [调研与证据规范](RESEARCH_STANDARD.md)。28 项后台合成检查、浏览器交互、已安装 Harness 的隔离 iframe 和三语模型样本分别记录；这些检查不代表真实店铺、抓取适配器、历史文件补译或本地模型已验收。
