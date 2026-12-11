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
 * Consolidated business hubs: pairs tightly coupled or absorbed secondary routes
 * into one clean in-page switcher so the sidebar stays calm and focused while
 * preserving every existing leaf URL and backend scope.
 */
export const HUB_GROUPS: HubGroup[] = [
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
    label: '订单与导入视图',
    tabs: [
      { route: 'orders', label: '跨平台订单' },
      { route: 'order-imports', label: 'CSV 订单导入' },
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
    id: 'inventory-hub',
    label: '库存与补货视图',
    tabs: [
      { route: 'products', label: '商品库存' },
      { route: 'restock', label: '补货计划测算' },
    ],
  },
  {
    id: 'platforms-hub',
    label: '店铺连接与同步视图',
    tabs: [
      { route: 'platforms', label: '平台店铺与账号' },
      { route: 'live', label: 'Ozon 快照与同步' },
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
    id: 'skills-hub',
    label: '能力与插件视图',
    tabs: [
      { route: 'skills', label: '能力库' },
      { route: 'tools', label: 'MCP 工具发现' },
    ],
  },
  {
    id: 'models-hub',
    label: '模型与选端视图',
    tabs: [
      { route: 'models', label: '模型管理' },
      { route: 'routing', label: '智能选端' },
      { route: 'usage', label: '用量与回执' },
    ],
  },
  {
    id: 'ops-governance-hub',
    label: '验收与运维视图',
    tabs: [
      { route: 'acceptance', label: '验收记录' },
      { route: 'release', label: '发布准备' },
      { route: 'backup', label: '备份与恢复' },
    ],
  },
  {
    id: 'connections-hub',
    label: '连接与权限视图',
    tabs: [
      { route: 'connections', label: '连接与授权' },
      { route: 'team-access', label: '团队与访问' },
      { route: 'memory', label: '资料与知识' },
    ],
  },
];

/** Primary sidebar hubs (~20 clean entries across 6 modules); absorbed routes tuck into HubSubTabs / secondary drawer. */
export const PRIMARY_HUB_ROUTES = new Set<string>([
  'overview',
  // Module 2: 商品管线 (5 core lifecycle + decisions kept reachable for selection QA)
  'pipeline', 'decisions', 'workspace', 'operations', 'creative', 'listing',
  // Module 3: 店铺运营 (6 hubs absorbing alerts/order-imports/deliveries/restock/live via HubSubTabs)
  'store-ops', 'orders', 'finance', 'support', 'products', 'platforms',
  // Module 4: 智能体团队 (3 hubs; legacy organization/agent tucked into secondary)
  'tasks', 'operating-control', 'assistant-team',
  // Module 5: 情报 (1 hub absorbing exposure via HubSubTabs)
  'intelligence',
  // Module 6: 系统 (5 hubs absorbing tools/routing/usage/release/backup/team-access/memory via HubSubTabs)
  'skills', 'models', 'acceptance', 'connections', 'phones',
]);

export function hubForRoute(route: string): HubGroup | undefined {
  const leaf = route.replace('old:', '');
  return HUB_GROUPS.find(group => group.tabs.some(tab => tab.route === leaf));
}

export function HubSubTabs({ route, select }: { route: string; select: (route: string) => void }) {
  const leaf = route.replace('old:', '');
  const group = hubForRoute(leaf);
  if (!group) return null;
  return (
    <nav className="r-hub-subtabs" aria-label={group.label}>
      {group.tabs.map(tab => (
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
