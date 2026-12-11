# Phone Lab 跨境电商工作台

本项目供经营者和小团队在本机处理商品研究、成本测算、上架审阅和订单跟进。浏览器与 Harness 共用界面，Codex、Hermes 等客户端通过 MCP 接入同一后台。店铺范围、演示模式、资料版本和平台回执决定每一步能做什么。

## 在本机打开

已有本地运行环境时，从项目根目录执行：

```sh
python3 commerce/manage.py start
python3 commerce/manage.py doctor
python3 commerce/manage.py open
```

`start` 支持重复运行。`doctor` 返回 `ready_local` 时，本地服务就绪。`open` 用一次性票据打开已认证的工作台。新环境依赖、私有状态目录及常驻方式见[运行手册](commerce/RUNNING.md)。

## 按业务流开发

| 经营任务 | 实现与验收入口 |
| --- | --- |
| 从市场信号得到可审阅的商品候选 | [选品研究规范](commerce/RESEARCH_STANDARD.md)、[商品证据工作区](docs/PRODUCT_EVIDENCE_WORKBENCH.md) |
| 从准确 SKU、可比报价与费用得到成本判断 | [经营闭环合同](docs/COMMERCE_AUTOMATION_BLUEPRINT.md)、[预算约束](docs/OPERATING_BUDGET.md) |
| 从商品事实和图文草稿进入上架审阅 | [上架证据血缘](docs/LISTING_LINEAGE.md)、[店铺账户范围](docs/OZON_ACCOUNTS.md) |
| 从一个线索走到可审阅的上架准备 | [Ozon 选品到上架向导](docs/OZON_SELECTION_WIZARD.md) |
| 从订单跟进至库存、包裹、售后与结算 | [业务任务地图](docs/COMMERCE_TASK_MAP.md)、[需求验收台账](docs/PLATFORM_BACKLOG.md) |
| 处理订单、履约与库存异常 | [经营提醒操作与合同](commerce/OPERATIONS_ALERTS.md) |
| 用采集与设备补充证据 | [网页采集](crawlers/README.md)、[Android](android/README.md)、[iOS](ios/README.md) |

## 工程入口

- [项目对齐与升级顺序](docs/PROJECT_ALIGNMENT.md)连接产品要求、已有能力和待验收事项。
- [共享服务](commerce/README.md)说明 HTTP/MCP 接入。[并行开发登记](commerce/WORK_COORDINATION.md)记录共享文件的变动。
- [验证说明](docs/VERIFYING.md)列出 `make verify-fast` 和 `make verify` 的依赖、覆盖与回执。前端修改后从源码构建，保留浏览器按需加载与 Harness 离线内嵌两条路径。
- [开源准备](OPEN_SOURCE.md)说明发布检查。设备、凭据和真实经营资料保存在私有运行目录。
