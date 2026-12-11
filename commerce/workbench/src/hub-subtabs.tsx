export interface HubTab {
  route: string;
  label: string;
}

export interface HubGroup {
  id: string;
  label: string;
  tabs: HubTab[];
}

/**
 * Consolidated business hubs: maps all retained leaf routes cleanly onto
 * <=15 top-level pages (13 core + 2 optional plugins) via in-page sub-tabs
 * while preserving every existing leaf URL, deep link, and backend scope.
 */
export const HUB_GROUPS: HubGroup[] = [
  {
    id: 'discovery-hub',
    label: '选品与调研视图',
    tabs: [
      { route: 'pipeline', label: '商品管线' },
      { route: 'pilots', label: '商品候选' },
      { route: 'research', label: '研究资料' },
      { route: 'insights', label: '评论与草稿' },
      { route: 'decisions', label: '决策检查' },
    ],
  },
  {
    id: 'product-hub',
    label: '商品工作区视图',
    tabs: [
      { route: 'workspace', label: '商品工作区' },
      { route: 'workflow', label: '工作流画布' },
    ],
  },
  {
    id: 'cost-hub',
    label: '成本与补货视图',
    tabs: [
      { route: 'operations', label: '成本与定价' },
      { route: 'restock', label: '补货计划' },
    ],
  },
  {
    id: 'launch-hub',
    label: '内容与上架视图',
    tabs: [
      { route: 'listing', label: '上架准备' },
      { route: 'creative', label: '创意工作室' },
      { route: 'ozon-wizard', label: 'Ozon 向导' },
    ],
  },
  {
    id: 'store-daily',
    label: '日常经营视图',
    tabs: [
      { route: 'store-ops', label: '日常运营' },
      { route: 'alerts', label: '全部提醒与核对' },
    ],
  },
  {
    id: 'orders-hub',
    label: '订单与财务视图',
    tabs: [
      { route: 'orders', label: '跨平台订单' },
      { route: 'order-imports', label: 'CSV 订单导入' },
      { route: 'finance', label: '财务对账' },
    ],
  },
  {
    id: 'support-hub',
    label: '客服与消息视图',
    tabs: [
      { route: 'support', label: '客服会话与回复' },
      { route: 'deliveries', label: '消息投递回执' },
    ],
  },
  {
    id: 'inventory-stores-hub',
    label: '库存与店铺连接视图',
    tabs: [
      { route: 'products', label: '商品库存' },
      { route: 'platforms', label: '平台店铺与账号' },
      { route: 'live', label: 'Ozon 快照与同步' },
    ],
  },
  {
    id: 'tasks-hub',
    label: '任务与分析视图',
    tabs: [
      { route: 'tasks', label: '任务中心' },
      { route: 'agent', label: '模型分析' },
      { route: 'organization', label: '岗位交接' },
    ],
  },
  {
    id: 'intel-hub',
    label: '全球情报视图',
    tabs: [
      { route: 'intelligence', label: '全球情报看板' },
      { route: 'exposure', label: '经营关联复核' },
    ],
  },
  {
    id: 'models-skills-hub',
    label: '能力与模型视图',
    tabs: [
      { route: 'models', label: '模型管理' },
      { route: 'routing', label: '智能选端' },
      { route: 'usage', label: '用量与回执' },
      { route: 'skills', label: '能力库' },
      { route: 'tools', label: '工具发现' },
    ],
  },
  {
    id: 'connections-governance-hub',
    label: '连接与运维视图',
    tabs: [
      { route: 'connections', label: '连接与授权' },
      { route: 'team-access', label: '团队与访问' },
      { route: 'memory', label: '资料与知识' },
      { route: 'acceptance', label: '验收记录' },
      { route: 'release', label: '发布准备' },
      { route: 'backup', label: '备份与恢复' },
    ],
  },
];

/** 13 core native pages + 2 cleanly isolatable optional plugin pages = 15 max. */
export const PRIMARY_HUB_ROUTES = new Set<string>([
  // Surface 1: 运营台 (1)
  'overview',
  // Surface 2: 商品管线 (4)
  'pipeline', 'workspace', 'operations', 'listing',
  // Surface 3: 店铺运营 (4)
  'store-ops', 'orders', 'support', 'products',
  // Surface 4: 智能体团队 (2)
  'tasks', 'operating-control',
  // Surface 5: 系统 (2)
  'models', 'connections',
  // Optional Plugins (2; hidden when disabled via OptionalPluginRegistry)
  'intelligence', 'phones',
]);

export function hubForRoute(route: string): HubGroup | undefined {
  const leaf = route.replace('old:', '');
  return HUB_GROUPS.find(group => group.tabs.some(tab => tab.route === leaf));
}

export function HubSubTabs({
  route,
  select,
  hiddenRoutes,
}: {
  route: string;
  select: (route: string) => void;
  hiddenRoutes?: ReadonlySet<string>;
}) {
  const leaf = route.replace('old:', '');
  const group = hubForRoute(leaf);
  if (!group) return null;
  const visibleTabs = hiddenRoutes?.size
    ? group.tabs.filter(tab => !hiddenRoutes.has(tab.route))
    : group.tabs;
  if (visibleTabs.length < 2) return null;
  return (
    <nav className="r-hub-subtabs" aria-label={group.label}>
      {visibleTabs.map(tab => (
        <button
          key={tab.route}
          type="button"
          className="r-hub-subtab"
          aria-current={leaf === tab.route ? 'page' : undefined}
          onClick={() => select(tab.route)}
        >
          {tab.label}
        </button>
      ))}
    </nav>
  );
}
