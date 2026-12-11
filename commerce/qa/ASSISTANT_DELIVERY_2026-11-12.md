# 运营助手交付与上线检查

日期：2026-11-12。**本文为同日较早的助手专项快照；后续已完成扁平单行导航、采集依赖恢复及433项全量回归，最新结果和边界见[完整业务流验收](FULL_FLOW_ACCEPTANCE_2026-11-12.md)。**实际实现见[使用说明](../ASSISTANT.md)。实施依据见[计划](../../docs/superpowers/plans/2026-11-12-conversational-workbench.md)与[原设计](../../docs/superpowers/specs/2026-11-12-commerce-workflow-ui-design.md)。

## 交付状态

| 项目 | 状态 | 本轮证据 |
| --- | --- | --- |
| 持久会话与有界模型上下文 | verified | 原子发送、幂等、重载、6轮同范围上下文、40轮分页、46轮旧任务恢复测试 |
| 全模块入口与生成式交互 | verified | 受控A2UI问题表单、明确发送、建议审阅、关联任务与回执；打开不启动模型 |
| 范围正确性 | verified | 单店简报与KPI一致；订单来源指纹、原任务不改写、旧范围确认被拒绝 |
| 局部故障与可访问交互 | verified | 模拟知识读取失败不阻断经营；键盘、Esc、焦点和光标恢复、窄屏热区检查 |
| 浏览器主题与尺寸 | verified | 19模块×3主题选项×390/768/1024/1440=228组合，无页面溢出、无名称按钮、无标签输入；助手另有12组合集成检查 |
| Python核心回归 | verified | 360项，359通过、1跳过；固定技能源/采集环境等6个依赖型测试模块单独列为未包含，不能称全量测试通过 |
| 原创意视频回归 | verified | 17项，16通过、1跳过；发现可选OCR逐帧超时后增加总预算，加固测试3项通过 |
| HTTP与MCP | verified | 5项实际传输验收：鉴权、Host/Origin、A2A、重放、取消、重建服务、三路stdio工具与共享记录 |
| A2UI/A2A适配器 | verified / 受限子集 | 10项协议测试；固定版本和不支持能力见协议说明，不宣称完整兼容 |
| 当前安装Harness原生桥接 | verified | 0.2.2-rc.1临时profile/state，合成模型多轮、生成表单、原生iframe、分组导航、测算与主题；未重启用户实例 |
| image参与 | verified | 实际生成、查看、保存方向稿；布局与卡片还原为可编辑代码，未把整屏图作产品页面 |
| 独立代码复核 | verified / 已修重要项 | 发现三轮上下文丢失及A2A跨范围旧消息重放失败，均已增加失败回归并修复通过 |
| 真实模型 | verified / 本机Codex | 复用现有ChatGPT登录；真实演示订单查询、三轮预算记忆、只读证据、建议审阅和演示简报去重全部通过；Hermes早期失败记录保留 |
| Codex适配器回归 | verified | 9项，含真实子进程、私有环境、错误脱敏；独立复核发现的残存子进程问题已RED/GREEN修复；其它相关agent41项、copilot15项通过 |
| 常驻服务真实模型浏览器 | verified | Chrome实际加载共享界面、发送合成订单问题并显示Codex回答；刷新后重开助手恢复记录，无JS异常；使用当前服务与现有登录，未替换合成模型 |
| 当前常驻服务加载本轮代码 | verified / 本机 | 持服务接入锁、复核无活动任务并备份数据库后，仅重载本项目电商服务；Codex路线、worker及新工具读取实际通过；其它网关与手机不动 |
| Codex/Hermes原生宿主新功能 | not_executed | stdio客户端验收通过；当前原生宿主版本与缓存需另验，Hermes本机CLI缺失 |
| 真店铺、手机与通知 | not_executed | 未执行新平台写操作、设备控制或消息发送；不重用文章的安装与Routine提示作为授权 |
| 读屏、真机键盘、系统外观切换 | not_executed | 浏览器尺寸、ARIA及主题选项检查不替代这些实际环境 |
| 公网部署与公开发布 | needs_input | 本机模型已确定并实测；公网目标与访问边界未确定，原始目录及附件需继续脱敏，未公开发布或宣称公网在线 |

核心回归命令与排除清单记录在本轮私有日志；适合单独重复的检查：

```sh
python3 commerce/ui/build.py --check
python3 commerce/qa/test_copilot.py
python3 commerce/qa/test_agent_protocols.py
python3 commerce/qa/test_copilot_transport.py
python3 commerce/qa/test_workflow_continuity.py
python3 commerce/qa/test_creative_budget.py
python3 commerce/qa/test_codex_provider.py
node commerce/qa/copilot_ui_isolated.mjs
node commerce/qa/copilot_browser.mjs
```

原本机运行诊断仍报告公开采集环境不可用；本轮没有修改其计划、恢复环境或把旧快照说成最新。read-only doctor的ready_local只描述本地服务，不代表整套经营或上线验收通过。

## 本机 Codex 接入补验

用户明确授权直接使用 DeepSeek 或 Codex 后，检查到已有 Codex CLI 与 ChatGPT 登录，选择该入口，未索取或创建API密钥。私有 `agent-model.json` 只保存provider/model；不复制认证、不继承用户MCP或插件。实际CLI版本0.167.0-alpha.3.2，配置模型 `gpt-6.1-sol`，不能据此声称其它版本已验收。

真实模型在演示订单范围读取到1笔8,990RUB；另一份隔离合成会话在三轮后仍保留首轮1,379元预算，最终建议经过范围/结果哈希审阅，并得到去重的本地演示简报完成回执。该回执只代表本地简报生成，不代表店铺经营、采购或其它外部操作完成。当前常驻服务也已通过真实模型调用，原测试模型没有替代此项验收。

独立复核指出取消时仅等待首进程会遗留忽略TERM的子进程；新增真实进程组失败回归后修复。错误信息只回传固定代码，CLI诊断与临时输入输出不回显，超过100秒或取消后清理所属进程组，不自动重新提交模型请求。

## 证据与回退

私有证据：`.commerce-state/verification/assistant-upgrade-20261112/`，包括源码基线哈希、RED/GREEN日志、浏览器与Harness截图、传输回执、image方向图及真实模型早期失败记录；Codex补验新增 `codex-business-smoke.json`、`codex-multiturn.json`、`codex-local-activation.json`、`codex-current-browser.json`与截图、`codex-final-regression.json`。早期348项回归的6项视频失败保留原日志；定位可选OCR累计耗时后，最终360项回归通过，未修改旧测试等待时间掩盖失败。

原始目录不是Git仓库。回退时应核对本轮文件与当前哈希，按模块撤销接缝，不能整体恢复旧app.js或覆盖并行会话的后续增量。测试状态、日志、截图、凭据和数据库不得打入公开包；本轮未写公开副本或Git历史。
