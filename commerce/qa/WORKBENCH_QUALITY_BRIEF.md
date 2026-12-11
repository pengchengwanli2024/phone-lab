Implement output/workbench-state.js, attaching globalThis.CommerceStatus.describe.
describe(code, capabilities={}) returns {label,tone,terminal,canCancel,canRetry}.
Known states: queued=等待执行/blue/nonterminal, running=执行中/blue/nonterminal,
cancelling=正在取消/warning/nonterminal, awaiting_input=等待补充信息/warning/nonterminal,
awaiting_review and pending_review=待审核/warning/nonterminal,
completed/succeeded/success=已完成/success/terminal,
failed=失败/danger/terminal, interrupted=已中断/warning/terminal,
cancelled=已取消/gray/terminal. Any other/null status=状态未知/gray/nonterminal.
Cancel only with capabilities.cancel === true, and only queued/running or either
waiting state (awaiting_input/awaiting_review/pending_review). Retry only with
capabilities.retry === true and failed/interrupted/cancelled. Unknown never acts.
Do not mutate capabilities. Completion never implies publishing, shop writes,
approval or fact verification. No DOM/network/model usage. Common static pure
semantics only; module-specific capabilities remain callers' responsibility.
This experiment excludes full UI acceptance. Four sequential same-host executions
retain context; no causal design or accuracy gain claimed.

Shape: preserve approved blue/white light and neutral dark/system themes, shared
kit and inline browser/Harness resources. Audit all 17 current modules and state
transitions with isolated synthetic fixtures; live review stays read-only.
Do not edit frozen crawler/backend files during ongoing 24-hour observation.
DESIGN_CRAFT_PREFLIGHT:
context=pass
product_register=product
shape_brief=pass
tokens=pass
visual_refs=pass:existing UI, tokens and prior QA captures
anti_pattern_gate=planned
mutation=open after bound experiment and rendered baseline

## 渲染基线与实现约束

已完成17模块×3主题×4宽度的204项基线，0运行异常、0整页溢出、0无名称可见控件。截图仍发现导航入口被截断和窄屏KPI局部裁切。专业模块不应混入模拟经营侧栏。

Design Craft Gate 的 super-skill 二进制未安装；使用现有tokens/组件、逐页Playwright计算样式、截图和实际交互作为审查证据，没有伪称执行该命令。
