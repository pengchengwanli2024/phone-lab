# 2026-11-23 需求、功能与界面复核

本轮沿用 [42 项验收台账](PLATFORM_BACKLOG.md)、[业务与交互设计](PLATFORM_EXPERIENCE.md) 和 [经营闭环合同](COMMERCE_AUTOMATION_BLUEPRINT.md)。目标依然是先让一个 Ozon/RU 商品从有来源的研究走到可复核的经营结果。保留已确认的蓝白工作台、黑灰深色主题、共享组件与内联宿主协议。

## 本轮升级计划与执行结果

| 顺序 | 工作和验收条件 | 执行结果 |
| --- | --- | --- |
| 1 | 逐项定位需求、实现或测试入口，辨清实际业务前提 | 下表覆盖全部 42 个编号，并保留后续阶段条件 |
| 2 | 修正商品档案首次读取与刷新失败提示；能用原入口重新读取，旧资料可辨认 | 已修正；隔离 Chromium 在 390px 用键盘重试成功，随后刷新失败仍显示旧资料提示 |
| 3 | 快速选择两个历史版本时保留最后一次选择，关闭后迟到响应不能重开面板 | 已修正；两项新增用例先复现旧问题，修复后商品证据专项 25 项通过 |
| 4 | 对 31 个业务目的地和 6 个独立入口逐页复查，并验证共享资源及宿主桥 | 两种视口共 74 个首屏；没有检出整页横向溢出、页面脚本异常及所选 axe 规则违规。已安装 Harness 的隔离配置通过鉴权接口返回修复后的商品资源，并读回同一合成商品 |
| 5 | 检查生成产物及完整工程回归 | make verify 的 14 个检查通过，前端单测 793 项、该命令选取的 Python 专项 641 项通过 |

### 2026-11-29 增量复核

B07 增长实验已从一次性计算扩展为本地持久账本：实验设计可保存并在明确确认后冻结，冻结后只能追加有日期和来源的基线与变体观察；同臂期间重叠、越出计划期间、预算未知或外部干扰均阻止直接决策。真实浏览器已走通保存、冻结、双臂观察、结果重算和刷新读回，但不分配真实流量，也不调用广告或店铺接口。

B12 团队知识新增本地 SOP 生命周期：只能绑定同范围当前有效 L2，草稿需补齐步骤、范围、负责人和有效期；明确确认后才能发布。事实变化、过期或撤回使 SOP 退出有效检索，撤回保留历史且不执行经营动作。真实经营样本和独立方法评审仍需补充。

B01 商品身份补齐显式候选映射：候选仍是独立对象，不按标题自动匹配或继承库存。商品工作区可保存目标店铺、SKU、平台商品 ID、变体规格、证据和来源摘要；已有店铺锚点时只列同店目标。保存或修改映射后，旧计划、成本和内容检查点因来源变化显式过期；撤回保留目标与证据历史。商品管线看板/列表和店铺运营候选行读取同一身份状态，未映射、已关联、待复核、已撤回与未读回分别表达。浏览器在 1440 浅色和 390 深色走通未映射缺口、保存、修订 2、跨看板/列表/店铺运营读回、撤回和刷新，且没有平台、库存或消息写入。真实 Ozon 店铺中的商品身份与库存仍需按指定对象回读。

B10 结算复盘补独立浏览器闭环：在隔离 SQLite 中先确认真实合成订单范围，再在财务页预览并确认 7 行销售、佣金、履约、采购、入仓、明确零广告与实际回款，完成 `RECONCILED` 对账；随后下载只读订单对账单，核对批次哈希、范围、订单行和汇总，并确认文件不含原始 CSV 正文、客户或凭据。另一个没有已确认订单的独立店铺范围保留缺订单、未匹配和缺回款 HOLD。刷新后从批次历史读回同一范围并重新对账。1440 浅色和 390 深色无页面横向溢出，窄屏 `CSV 字段映射` 与批次刷新控件补齐 44px；回执固定无平台同步、换汇和外部写入。真实平台账单与实际到账仍待外部资料。

B09 客服售后补独立浏览器闭环：使用真实共享服务生成经本地审阅的合成客服草稿，页面选择飞书和脱敏接收引用后只准备发送清单；随后分别登记已发送与结果未知回执，二者都保留“未独立验证”。刷新后，最近发送清单可重新读取准确消息、摘要和两条回执，并聚焦到原清单。1440 与 390 深色无页面横向溢出，窄屏历史操作和回执摘要均至少 44px；没有调用飞书或其它渠道、没有自动重试。真实渠道发送、实收与人员接管仍待对应授权。

B05 试销交付补独立决定单：从冻结的本地评审导出 `commerce-trial-decision-sheet-v1` JSON，固定评审与证据哈希、当前/失效状态、六项判断、引用索引、试销约束、所选报价、成本与逐项试销门槛摘要。决定单不复制来源备注、原始网页或素材字节，并固定 `external_execution_allowed=false`。真实 Chromium 已验证下载、刷新和 390 深色读回；它只证明本地决策记录可交接，不证明真实需求、价格、采购或平台执行。

B08 与 A05 的本地经营异常处理已补成完整闭环：原事件与来源版本、负责人和截止时间、接管原因、延后及到期回落、带确认的原记录解决、并发修订/幂等冲突与来源变化重开都进入持久账本和审计。`commerce/qa/modern_web_regression.mjs` 已在 1440 浅色和 390 深色真实 Chromium 中逐项操作，并确认没有店铺写入或消息发送。该增量提高本地异常处理证据，真实仓储、出库、运单、签收和平台结果仍须逐单回读。

## 逐项核对

下表链接指向测试定义、实现或合同。验证列标记该文件在本轮工程回归中的覆盖层级。合成试验、既有运行回执和真实经营验收分别记录。

| 编号 | 需求 | 核对结果及边界 | 核对入口 | 本轮证据 |
| --- | --- | --- | --- | --- |
| B01 | 商品身份 | 候选与库存工作项保持独立；可显式关联同平台、同市场、目标店的已有商品/SKU，保存变体与证据，修订/撤回使旧工作区检查点失效；已有店铺锚点时禁止跨店目标。商品管线、店铺运营和商品工作区显示同一身份状态。真实 SKU 与库存仍须按店铺核实。 | [test_product_identity_mapping.py](../commerce/qa/test_product_identity_mapping.py) · [product_identity_ui.mjs](../commerce/qa/product_identity_ui.mjs) | 工程回归 + 浏览器覆盖 + 外部店铺待验 |
| B02 | Ozon 数据 | 同窗快照保留配送服务及预留库存，连接、分页和只读边界已进入完整回归；卖家后台独立对账待登录。 | [OZON_ACCOUNTS.md](OZON_ACCOUNTS.md) · [test_ozon_accounts.py](../commerce/qa/test_ozon_accounts.py) | 工程回归覆盖 + 外部登录待验 |
| B03 | 选品研究 | 来源及研究头可按版本保存；真实需求、反证和销量窗口仍需逐款补齐。 | [test_workspace_research.py](../commerce/qa/test_workspace_research.py) | 工程回归覆盖 |
| B04 | 供应链 | 支持按版本登记报价及缺项处理；在研冬季商品仍缺正式报价、封箱尺寸和毛重。 | [test_supply_quotes.py](../commerce/qa/test_supply_quotes.py) | 工程回归覆盖 + 外部资料待补 |
| B05 | 成本补货 | 具备情景重算、来源失效与缺项 HOLD；冻结评审可导出带证据、约束和成本摘要的试销决定单，不授权经营动作。实际试销仍需同款运费、汇率及平台费用。 | [test_cost_scenarios.py](../commerce/qa/test_cost_scenarios.py) · [test_product_evidence.py](../commerce/qa/test_product_evidence.py) · [product_decision_ui.mjs](../commerce/qa/product_decision_ui.mjs) | 工程回归 + 浏览器覆盖 + 外部资料待补 |
| B06 | 商品内容 | 交付可关联来源版本；正式包需核对素材权利和最终类目字段。 | [test_listing_lineage.py](../commerce/qa/test_listing_lineage.py) | 工程回归覆盖 |
| B07 | 增长实验 | 可保存对象、受众、单一变量、期间、预算和来源，冻结设计后追加非重叠双臂观察并重算；仍需真实投放、受众分配和平台归因。 | [test_decision_checks.py](../commerce/qa/test_decision_checks.py) · [test_experiment_ledger.py](../commerce/qa/test_experiment_ledger.py) | 工程回归与浏览器覆盖 |
| B08 | 订单异常 | 有原记录核查、负责人/时限、接管、延后和带当前来源确认的本地解决；新增货件履约账本，保存运单、出库/揽收/运输/送达/异常/退回里程碑、收货差异和索赔依据，并按修订刷新读回。真实仓储、承运轨迹与签收须逐单外部复验。 | [test_ops_alerts.py](../commerce/qa/test_ops_alerts.py) · [test_fulfillment_ledger.py](../commerce/qa/test_fulfillment_ledger.py) · [fulfillment_ledger_ui.mjs](../commerce/qa/fulfillment_ledger_ui.mjs) | 工程回归与浏览器覆盖 + 外部履约待验 |
| B09 | 客服售后 | 可从订单接续客服事实、本地审阅，并准备外部发送清单及人工回执；已发送/拒绝/未知保留未独立验证，刷新后重开原清单与回执。四个渠道实际发送、实收和人员接管分别待验。 | [test_order_support.py](../commerce/qa/test_order_support.py) · [test_message_delivery.py](../commerce/qa/test_message_delivery.py) · [message_delivery_ui.mjs](../commerce/qa/message_delivery_ui.mjs) | 工程回归 + 浏览器覆盖 + 外部渠道待验 |
| B10 | 结算复盘 | 财务页完成结算 CSV 两阶段导入和订单行对账；完整证据可 `RECONCILED`，缺订单、扣费、成本、匹配或回款保持 `HOLD`，刷新仍读回批次。已确认批次可下载不含原始 CSV、客户或凭据的订单对账单。真实平台账单及到账另验。 | [test_settlement_reconciliation.py](../commerce/qa/test_settlement_reconciliation.py) · [settlement_reconciliation_ui.mjs](../commerce/qa/settlement_reconciliation_ui.mjs) · [test_operating_retrospect.py](../commerce/qa/test_operating_retrospect.py) | 工程回归 + 浏览器覆盖 + 外部账单待验 |
| B11 | 外部执行 | 上架具备批准版本、平台前后值、准确计划 SHA、执行人、逐次确认、单次提交、未知阻断和原任务回读。已知与未知两条真实 Chromium 门禁使用合成远端，验证刷新不重发、新鲜证据关闭、旧服务降级和真实外网为 0；仍需指定店铺真实写入、审核和目标地区可售。 | [test_listing_reconciliation.py](../commerce/qa/test_listing_reconciliation.py) · [test_listing_submissions.py](../commerce/qa/test_listing_submissions.py) · [listing_submission_checks.mjs](../commerce/qa/listing_submission_checks.mjs) | 工程回归 + 浏览器覆盖 + 外部店铺待验 |
| B12 | 团队知识 | 已区分记录、确认事实、摘录摘要和可发布 SOP；SOP 绑定事实修订，带适用范围、负责人、有效期和撤回依据。 | [layered_memory.py](../commerce/layered_memory.py) · [test_sop_library.py](../commerce/qa/test_sop_library.py) | 工程回归与浏览器覆盖 |
| A01 | 目标计划 | 计划读取有只读依赖就绪投影；M2 另有默认关闭的本地调度，绑定计划/来源、每日上限和到期时间，只对 ready、已关联任务、有完成条件且显式选择本地操作的步骤请求一项本地任务。计划变化停用、unknown 阻断、失败/输入不满足不重复、pending 可恢复，不调用模型或外部经营接口。跨进程接续与真实外部执行器分别验收。 | [test_workflow_versions.py](../commerce/qa/test_workflow_versions.py) · [test_workflow_schedule.py](../commerce/qa/test_workflow_schedule.py) · [test_workflow_continuity.py](../commerce/qa/test_workflow_continuity.py) | 工程回归 + 浏览器覆盖 |
| A02 | 对象上下文 | 店铺范围、上下文和对象查找已有精确过滤。成员搜索只接受已启用成员的有效 `read + summary` 授权，并按平台/店铺/市场/工作项过滤；无范围对象、撤权和停用成员失败关闭，远程访问仍关闭。 | [test_copilot_store_scope.py](../commerce/qa/test_copilot_store_scope.py) · [test_object_search.py](../commerce/qa/test_object_search.py) | 工程回归覆盖 |
| A03 | 岗位交接 | 经营回路新增默认 1、范围 1–4 的显式并行上限；只补满独立、依赖就绪且可执行的阶段角色。任一 unknown 全局阻断，每日上限、过期、停用、连续失败、证据去重与原审阅路径保持；任务完成不关闭岗位门禁。真实岗位产物与样本仍按原商品复核。 | [test_organization.py](../commerce/qa/test_organization.py) · [test_operating_loop.py](../commerce/qa/test_operating_loop.py) · [operating_loop_ui.mjs](../commerce/qa/operating_loop_ui.mjs) | 工程回归 + 浏览器覆盖 |
| A04 | 分级自动化 | 回路授权绑定对象、阶段、上限、过期、并行与默认停用；扩展运行绑定步骤/模型/时间/输出预算和单次审批；计划本地调度独立默认停用。 | [test_operating_loop.py](../commerce/qa/test_operating_loop.py) · [test_workflow_schedule.py](../commerce/qa/test_workflow_schedule.py) · [extension_runtime](../commerce/extension_runtime/__init__.py) | 工程回归 + 浏览器覆盖 + 外部动作待验 |
| A05 | 事件异常 | 触发有原事件与任务记录；经营异常支持去重、责任、接管、延后、解决及来源变化重开；真实故障恢复以原任务终态为准。 | [test_trigger_firing.py](../commerce/qa/test_trigger_firing.py) · [test_ops_alerts.py](../commerce/qa/test_ops_alerts.py) | 工程回归与浏览器覆盖 |
| A06 | 模型选择 | 路由、请求快照和运行时诊断已有回归。运行驱动评价集绑定模型修订、问题哈希、完成运行与结果哈希；领域五项与人工接受/拒绝分开，费用只引用用量回执。模型管理页有“答案质量评价”入口，候选接口只返回匹配运行元数据，用户必须显式核验原问题和答复后提交审阅；1440 浅色与 390 深色浏览器完成保存和刷新读回。本机 Qwen2.5 3B 修订 1 的 7 个真实案例仍为 `evaluation_in_progress`，7/7 完成且无记录错误，6/7 带证据引用，人工审阅未记录。 | [test_model_evaluations.py](../commerce/qa/test_model_evaluations.py) · [评价界面](../commerce/workbench/src/model-evaluations.tsx) · [浏览器门禁](../commerce/qa/model_evaluation_ui.mjs) · 私有大副本 `.local/qa/model-evaluation-real/all-real-result.json` | 工程与合成浏览器覆盖 + 真实案例待人工审阅 |
| A07 | 项目记忆 | L1/L2/L3、确认、纠正、撤回、来源失效和跨范围隔离已有回归。新增冻结上下文与范围的确定性评价集，记录期望/禁止命中，来源变化自动 stale；合成/真实分开。评价不等同语义业务质量。 | [test_copilot_memory_scope.py](../commerce/qa/test_copilot_memory_scope.py) · [test_memory_evaluations.py](../commerce/qa/test_memory_evaluations.py) | 工程回归覆盖 |
| A08 | 主执行端 | 已有按策略启用的选端、配置修订、单主执行、未知阻断和接管合同；三种原生宿主的真实任务仍分开验收。 | [test_host_auto_routing_contract.py](../commerce/qa/test_host_auto_routing_contract.py) · [test_execution_routing_configuration.py](../commerce/qa/test_execution_routing_configuration.py) | 工程回归覆盖 + 原生宿主待验 |
| U01 | 导航与首次使用 | 已用工作台分组和模块入口组织业务；逐页审核首屏与独立入口。 | [module-navigation.test.mjs](../commerce/workbench/tests/module-navigation.test.mjs) | 工程回归覆盖 |
| U02 | 运营台 | 按补充、审阅、失败、未知等状态筛选，示例与实际数据分别展示。 | [overview-work-queue.test.mjs](../commerce/workbench/tests/overview-work-queue.test.mjs) | 工程回归覆盖 |
| U03 | 商品工作区 | 已联结来源、报价和成本；本轮修复历史版本的响应顺序及关闭行为。 | [product-evidence.test.mjs](../commerce/workbench/tests/product-evidence.test.mjs) | 工程回归覆盖 |
| U04 | 生成式组件 | 有类型化业务视图和相应用例；各宿主原生富组件按版本验收。 | [generative-ui.test.mjs](../commerce/workbench/tests/generative-ui.test.mjs) | 工程回归覆盖 |
| U05 | 异步交互 | 本轮补测连续选版本、乱序响应与关闭后的迟到响应。 | [product-evidence.test.mjs](../commerce/workbench/tests/product-evidence.test.mjs) | 工程回归覆盖 |
| U06 | 异常恢复 | 本轮修正首次读取失败与刷新失败的提示，保留上次成功读到的资料。 | [product-evidence.test.mjs](../commerce/workbench/tests/product-evidence.test.mjs) | 工程回归覆盖 |
| U07 | 对象定位 | 全局查找可按稳定 ID、标题、SKU 或订单号打开任务、商品和订单原入口；演示/当前资料隔离、只读结果和 390px 布局有浏览器证据。服务端可按显式成员及精确 `read + summary` 授权过滤，跨店/无范围/撤权不返回；目标远程身份另验。 | [test_object_search.py](../commerce/qa/test_object_search.py) | 工程回归 + 浏览器覆盖 |
| U08 | 主题键盘与宿主 | 共享组件及弹窗焦点有专项；此次浏览器记录包含桌面浅色与窄屏深色，原生宿主和读屏另验。 | [dialog-focus.test.mjs](../commerce/workbench/tests/dialog-focus.test.mjs) | 工程回归覆盖 |
| X01 | 能力登记 | 能力目录区分业务方法、工具/MCP、插件与执行器；技能选择固定来源 SHA、输入合同、输出段、验收条件和审阅状态。执行器只读取项目登记与当前健康路线，不可选为工具权限；本机安装但未登记项目路线的宿主显示“已安装 · 未接入”。三个 stdio 客户端读取同一能力目录。真实原生宿主任务仍须按版本单验。 | [test_copilot_capabilities.py](../commerce/qa/test_copilot_capabilities.py) · [test_capability_mcp.py](../commerce/qa/test_capability_mcp.py) · [test_skill_readiness.py](../commerce/qa/test_skill_readiness.py) | 工程回归覆盖 |
| X02 | 技能质量 | 草稿协议覆盖来源、输入、输出段和引用。新增来源绑定评价账本，分离开合成/真实样本，支持范围重绑、结果哈希审阅、来源失效和调用者五项检查；完整审阅只进入发布审阅候选，不自动发布。真实领域质量仍需独立样本与审阅。 | [test_sealeap_draft_protocol.py](../commerce/qa/test_sealeap_draft_protocol.py) · [test_skill_evaluations.py](../commerce/qa/test_skill_evaluations.py) | 工程回归覆盖 |
| X03 | 插件生命周期 | 声明式包已有只读预览、依赖/许可/效果展示、精确 SHA 确认和停用导入；失败变化要求重新预览。真实浏览器覆盖预览不写入、确认后停用及宽窄屏。第三方真实升级、外部认证和跨资产恢复仍按具体插件验收。 | [test_extension_runtime.py](../commerce/qa/test_extension_runtime.py) · [extensions-ui.test.mjs](../commerce/workbench/tests/extensions-ui.test.mjs) | 工程回归 + 浏览器覆盖 |
| X04 | 手机与电脑适配 | 手机/电脑读取观测统一绑定账号引用、平台对象、来源记录、观察时间、内容哈希、分页游标、限流和结果。同源同内容跨通道累计观察并去重，内容变化生成修订；手机要求设备/租约且控制提示不进入业务截图。回复/发布不能写入读取账本，覆盖只代表所选观测。真实设备、账号和指定操作仍分别验收。 | [test_phone_bridge.py](../commerce/qa/test_phone_bridge.py) · [test_channel_evidence.py](../commerce/qa/test_channel_evidence.py) | 工程回归覆盖 |
| X05 | 权限与投影 | 本地策略已支持成员、精确店铺/市场/动作/数据范围，以及能力 ID、读取/本地写入/外部写入效果和顶层字段白名单的联合匹配；未声明字段返回 `denied_fields`。角色、客户端名、提示词和模型输出不能授予权限，策略匹配仍固定 `effective_allowed=false`。 | [test_team_access.py](../commerce/qa/test_team_access.py) · [test_store_scopes.py](../commerce/qa/test_store_scopes.py) | 工程回归 + 浏览器覆盖 |
| X06 | 协议协商 | 统一协商 MCP 四版本、A2UI 1.0/0.8 受限子集和 A2A 0.3.0 轮询子集。未知版本按固定规则降级或关闭，未知组件拒绝或可读降级；A2UI 不执行任意 HTML/脚本。宿主声明的原生渲染仍标为未验证，三宿主 stdio 读取同一协商结果。 | [test_agent_protocols.py](../commerce/qa/test_agent_protocols.py) · [test_protocol_negotiation.py](../commerce/qa/test_protocol_negotiation.py) | 工程回归覆盖 |
| X07 | 模型引擎 | 配置、探针、启用和真实推理分别呈现；运行时诊断按当前修订汇总完成、失败、unknown、取消、输出/上下文限制和密钥不暴露。配置变化保留旧探针修订并标为过期。vLLM/自定义 HTTP 合成适配、取消、非法输出和重定向已有回归；目标模型文件、硬件资源和长期服务仍按环境验收。 | [test_model_providers.py](../commerce/qa/test_model_providers.py) | 工程回归覆盖 |
| X08 | 可视工作流 | 业务计划画布保存 DAG、原任务和本地操作，并提供默认关闭的依赖就绪调度；扩展工作流校验类型化输入输出、依赖、受控节点和条件映射，保存/测试/启用/固定版本运行/取消恢复/计划分成独立阶段。外部引擎按目标版本单验。 | [workflow-graph.test.mjs](../commerce/workbench/tests/workflow-graph.test.mjs) · [test_extension_runtime.py](../commerce/qa/test_extension_runtime.py) · [extensions-ui.test.mjs](../commerce/workbench/tests/extensions-ui.test.mjs) | 工程回归 + 浏览器覆盖 + 外部引擎待验 |
| O01 | 恢复与迁移 | 已有隔离迁移及独立安装读回记录；新目标机器仍需实际恢复。 | [test_backup_restore.py](../commerce/qa/test_backup_restore.py) | 工程回归覆盖 |
| O02 | 可观测与用量 | 执行记录、用量回执之外新增目标执行链：计划步骤可关联原任务、本地/宿主尝试和下游产物；缺口与未知状态显式保留。真实费用仍依赖供应方原始回执。 | [test_goal_trace.py](../commerce/qa/test_goal_trace.py) | 工程回归 + 浏览器覆盖 |
| O03 | 稳定性验收 | 独立 24 小时窗口已通过：86,400.18 秒、2,864 个样本、最大间隔 30.97 秒、0 次观察错误，八个来源均达到成功终态门槛；“系统 → 验收记录”统一展示 42 项本地依据、工程回执、稳定性和独立外部边界，导出 42 项取证模板，并支持回填包只读预览与确认后的单事务原子导入；真实运行库外部签收保持 0/42。真实设备、宿主与经营动作仍分别验收。 | [endurance.py](../crawlers/endurance.py) · [acceptance_index.py](../commerce/acceptance_index.py) | 外部运行回执 · 浏览器门禁 |
| O04 | 团队远程权限 | “系统 → 团队与访问”已有成员、精确店铺/动作/数据范围、分别启用、撤销和审计；远程入口固定关闭。目标服务器、可信身份和跨网撤权演练仍待验。 | [TEAM_ACCESS.md](TEAM_ACCESS.md) | 工程回归 + 浏览器覆盖 |
| O05 | 可复现发布 | 锁定源文件已在临时目录通过工作台、地图与 Python 干净安装；许可原文和项目 MIT 许可证已绑定。8 个静态媒体通过结构元数据检查，9 类可选运行时已声明且源码树无禁止二进制；权利、目标机运行、独立隐私与法律审阅仍未关闭。 | [test_release_preflight.py](../commerce/qa/test_release_preflight.py) | 工程回归 + 私有安装回执 |
| O06 | 移动远程管理 | `/mobile/` PWA 预览已有一次性配对、摘要设备会话、精确授权任务摘要、运行聚合、离线壳和撤权；未绑定/跨店/无授权任务不显示，远程入口、原生 APP、推送和设备控制保持关闭。 | [MOBILE_APP.md](MOBILE_APP.md) | 工程回归 + 浏览器覆盖 |

## 逐页复查

宽屏以 1440×900 浅色、窄屏以 390×844 深色打开同一隔离工作台。检查可见主文档及内嵌页、页面级横向溢出、脚本异常和自动无障碍规则，人工抽看运营台与商品档案。表中为首屏证据；键盘重试、弹窗、研究保存等有单独的交互验收。

| 入口 | 业务页面 | 实测宽度 | 自动检查 |
| --- | --- | --- | --- |
| listing | 上架准备 | 1440 / 390 | 已检 |
| store-ops | 日常运营 | 1440 / 390 | 已检 |
| overview | 运营台 | 1440 / 390 | 已检 |
| workspace | 商品工作区 | 1440 / 390 | 已检 |
| orders | 订单 | 1440 / 390 | 已检 |
| products | 库存 | 1440 / 390 | 已检 |
| operations | 成本与定价 | 1440 / 390 | 已检 |
| agent | 模型分析 | 1440 / 390 | 已检 |
| exposure | 经营关联 | 1440 / 390 | 已检 |
| platforms | 平台数据 | 1440 / 390 | 已检 |
| pilots | 商品候选 | 1440 / 390 | 已检 |
| live | Ozon 经营 | 1440 / 390 | 已检 |
| order-imports | 订单导入 | 1440 / 390 | 已检 |
| workflow | 工作流画布 | 1440 / 390 | 已检 |
| memory | 资料与知识 | 1440 / 390 | 已检 |
| alerts | 经营提醒 | 1440 / 390 | 已检 |
| research | 研究资料 | 1440 / 390 | 已检 |
| creative | 创意工作室 | 1440 / 390 | 已检 |
| skills | 技能 | 1440 / 390 | 已检 |
| intelligence | 全球情报 | 1440 / 390 | 已检 |
| insights | 选品与评论 | 1440 / 390 | 已检 |
| support | 客服 | 1440 / 390 | 已检 |
| organization | 岗位交接 | 1440 / 390 | 已检 |
| tasks | 任务中心 | 1440 / 390 | 已检 |
| connections | 连接与授权 | 1440 / 390 | 已检 |
| models | 模型管理 | 1440 / 390 | 已检 |
| restock | 补货计划 | 1440 / 390 | 已检 |
| phones | 手机墙 | 1440 / 390 | 已检 |
| assistant-team | 智能体团队 | 1440 / 390 | 已检 |
| operating-control | 自动经营 | 1440 / 390 | 已检 |
| tools | 工具发现 | 1440 / 390 | 已检 |
| /setup | 初始设置 | 1440 / 390 | 已检 |
| /platform-setup | 平台授权设置 | 1440 / 390 | 已检 |
| /model-setup | 模型设置 | 1440 / 390 | 已检 |
| /capability-setup | 能力设置 | 1440 / 390 | 已检 |
| /product-workspace | 商品独立页及内嵌页 | 1440 / 390 | 已检 |
| /legacy | 旧入口兼容 | 1440 / 390 | 已检 |

## 下一次经营验收的次序与前提

1. 先用卖家后台同一窗口核对订单、库存和履约范围，保留差异与来源时间。待目标账号登录。
2. 选一个商品和一个变体，补齐供应方书面报价、封箱实测尺寸及毛重、同款证据、素材权利和适用费用。证据齐备后重算净贡献与最大损失，重新审阅固定版本。
3. 接到指定店铺、版本及动作的授权后提交图文试销，并读回平台商品状态；再按同一订单匹配物流、退款、费用与结算。
4. 采集稳定性的完整 24 小时窗口已通过。继续按目标网络验收原生设备、桌面宿主与经营动作；服务器部署、独立移动端和多成员权限仍按既定后续阶段验收。

本轮宿主检查覆盖已安装运行时的内联资源及鉴权桥。桌面客户端内的人工操作、真实手机读屏、平台发布、经营效果及日常服务加载不在本次回执内。

## 2026-11-29 完整门禁覆盖扩展

`make verify` 的完整 Python 白名单新增 17 个需求专项模块，覆盖 B05 成本情景、B08 经营提醒、B09 订单客服、B11 上架回读、A01 任务接续、A02 对象范围、A03 岗位交接、A06 模型路由、A07 项目记忆、A08 主执行端、X01 技能准备、X02 技能协议、X04 手机协议、X05 店铺作用域、X06 A2A 协议、X07 模型接入和 O02 执行历史。技能准备测试在缺少可选上游快照时验证来源不可用与外部执行禁用，依赖齐备时再验证完整草稿条件，因此完整门禁保持零跳过。该扩展只提高本地可执行覆盖，真实店铺、设备、官方渠道、长测和最终发布仍按各自对象验收。

同日进一步把 B12 对应的 `test_paos_round2`、O03 的 `test_crawler_endurance`、O04 的 `test_team_access` 与 O06 的 `test_device_access`/`test_mobile_app` 纳入完整入口；团队知识、长测阈值、成员/店铺动作授权、设备配对和离线 PWA 外壳均由工程门禁覆盖；完整模块数增至 100。共享浏览器回归补充财务/用量文本按钮 4.5:1 对比度、390px 主题控件 44×44 点击目标和焦点，以及团队访问、PWA 配对/撤销真实浏览器闭环；页面布局专项覆盖 30 个路线 × 5 个宽度 × 浅深主题共 300 个组合，并另验 10 个窄屏详情和独立入口。

## 2026-11-30 X03 插件包预览与停用导入

本轮补齐 X03 缺少的“预览后精确确认”生命周期：后端新增只读 `commerce_extension_package_preview`，返回规范定义、依赖 pin、缺失/停用依赖、循环、受控工具、HTTP/模型路线、只读/外部写效果、许可来源和完整包 SHA；导入改为强制重算并核对 `expected_package_sha256`，变化、缺依赖或循环均拒绝写入。许可声明只记为待审阅，外部写仍须逐次批准。前端文件选择不再直接导入，而是展示包预览、禁用不可导入状态并保留取消入口；确认后仍只创建停用/待测试版本。专项 25 项、前端扩展测试 9 项和共享浏览器扩展包闭环均通过。

同日补齐 A01 的可本地执行部分：计划读取新增只读就绪投影；显式启用的 M2 本地调度再绑定计划 revision/来源、每日上限和到期时间，只向原任务账本请求 `report/intel_review/unit_economics/restock_plan` 四种本地操作。专项覆盖默认停用、自动 tick、计划变化停用、每日限额、输入不满足不重复、unknown 阻断和单次请求；真实浏览器完成配置、确认启用、立即检查、最近请求及 1440/390 无溢出。

A03 的岗位回路增加显式并行策略：旧授权默认 1，范围 1–4；一次推进只补满独立、依赖就绪且可执行的阶段角色。任一 unknown 仍全局阻断，每日上限、过期、停用、连续失败和证据去重保持；每项继续绑定角色、原证据和人工批准路径，任务完成不关闭岗位门禁。专项和真实浏览器配置/回读通过。真实第三方插件升级、认证、生产恢复、经营动作和外部执行器仍未据此宣称通过。

X05 的团队访问策略补齐能力级投影：保存授权时能力 ID、允许效果和顶层字段必须同时出现；检查请求必须同时提供能力、效果和请求字段，并与平台、店铺、市场、动作、数据范围共同匹配。超出白名单的字段会进入 `denied_fields`，增加 `client_name`、`prompt` 等未声明顶层键会被请求 schema 拒绝。真实浏览器已填写并根据能力授权保存、重新读取，再验证允许字段通过及额外 `buyer_phone` 字段被拒绝；1440 浅色、390 深色及能力表单局部均无页面溢出或未命名控件。该证据只证明本地策略和界面，远程传输、目标服务器、可信身份、跨网撤权和外部经营动作仍未开放。

X01 的能力目录补齐执行器层级：`executor:dsh/hermes/codex` 只显示项目是否登记、当前路线是否可用及是否可调度，全部不可作为工具或权限选入。技能条目返回输入合同、输出段、验收条件和来源合同摘要；本机安装但未接入项目的宿主不会显示为可用。专项覆盖能力不可选、已登记执行端仍不授予执行权、三个 stdio 客户端共享同一目录，并已纳入完整门禁。

X04 的跨通道读取证据补齐：手机浏览器、手机 App、电脑浏览器和电脑工具共用同一观测合同，保存账号引用、平台对象、来源记录、观察时间、内容哈希、页码/游标、限流和结果。同一来源同内容跨通道只保留一份证据并累计观察；内容变化生成新修订。手机通道要求设备与租约，且业务截图不得包含控制提示。读取合同拒绝回复/发布操作，覆盖固定为所选观测，不把样本称为平台全量。

X06 的协议协商补齐：只读工具一次返回 MCP、A2UI 和 A2A 的确切支持范围与降级规则。MCP 未知版本回退基础版本；A2UI 只接受声明过的 1.0 成本 Catalog 或 0.8 标准 Catalog；A2A 只接受 0.3.0，否则关闭并回退到 A2A 之外的文本/普通表单。宿主自报原生渲染只记录为声明，验证状态保持未核实。

X07 的模型运行时诊断补齐：`commerce_model_runtime_status` 以当前 profile 修订统计探针、真实运行完成、失败、unknown、取消、上下文/输出限制和其他错误。配置变化后旧探针修订仍可解释但通过状态失效；只有当前修订存在完成运行才标为本轮真实推理已验证。诊断不返回密钥，硬件与资源画像保持未采集。

X02 的技能质量评价账本补齐：每个评价绑定技能来源 SHA、可选模式、精确范围和合成/真实样本类型。范围重绑清空旧案例结果；来源变化使旧评价失效。每案结果必须带结果哈希和五项调用者审阅，全部通过只表示可进入发布审阅，不自动发布，也不升级为独立领域验收。

A07 的项目记忆评价集补齐：评价冻结精确商品/店铺/模式上下文并记录范围绑定，按查询核对期望与禁止命中。结果固定标为确定性检索评价，不使用模型判断语义质量；来源或上下文变化使旧结果 stale。合成与真实评价分开列出。

A06 的模型答案评价集补齐：评价绑定模型 ID/修订、案例问题哈希和已有终端运行，记录结果哈希、运行状态、延迟、五项领域检查及独立人工接受/拒绝。未知费用不推断，明确引用用量回执；合成与真实样本分开，模型或结果变化使旧评价失效。模型管理页现可从只读运行目录选择最多 20 个精确模型修订的终端运行，明确填写范围和样本类型后创建评价集；再按案例问题哈希选择运行，显式读取原问题和答复后填写五项检查、审阅人、备注、接受/拒绝与确认。创建与保存都刷新读回，依据变化时不提供继续审阅。隔离 Chromium 在 1440 浅色和 390 深色完成九项检查，使用合成模型且无外部请求。最新真实评价集从本机 Qwen2.5 3B 修订 1 已有完成运行中绑定 7 个案例，7/7 完成且无记录错误，6/7 带证据引用；只读取 SQLite 备份并在临时私有副本生成，评价期间未调用模型、未重启日常服务、未导出问题或答案正文。该证据不代表真实质量通过，人工审阅和供应方计费仍未验收。

A02/U07 的对象搜索成员过滤补齐：调用方显式提供成员后，只加载该已启用成员的有效 `read + summary` 授权，并按平台、店铺、市场和可选工作项过滤任务、商品与订单。无法判定范围的对象、跨店对象、撤权授权或停用成员均不返回，远程访问保持关闭。
