# 独立运行与本地执行

共享后台可以独立于 Harness、Codex 和 Hermes 窗口运行。浏览器使用同一套界面和数据库；三个宿主使用同一套接口。当前是单机、单用户本机版，不是已完成授权的多平台自动经营服务。

## 启动

在项目根目录使用 Python 3.11 或更新版本。后台核心只依赖 Python 标准库；A2UI 1.0 成本界面的严格校验另需 `a2ui/requirements.txt` 中的可选依赖。建议安装在项目私有虚拟环境，并用同一解释器启动后台和安装本项目常驻服务，不全局升级 Python 包。浏览器运行不需要 Node 网关、模型账户或运行时 CDN。Harness 插件另需兼容的宿主和 Node；手机控制与创意媒体工具各有独立前置条件。

```bash
python3 commerce/manage.py start
python3 commerce/manage.py open
python3 commerce/manage.py doctor
```

`start` 幂等启动同一个后台，关闭终端或聊天窗口不关闭后台。`open` 生成短时一次性本机访问票据并打开浏览器，不在终端打印票据或服务凭据。`doctor` 返回服务、执行器、采集计划及授权准备状态；`ready_local` 仅说明本地运行链路可用。

`doctor` 还按四个平台输出已保存、启用、缺快照、陈旧、读取异常和活动读取的计数，不输出店铺名称、标识、凭据或业务记录。未授权不影响本地链路就绪，仍然不代表经营验收通过。若运行进程尚未加载当前的结果限制，返回 `degraded` 和 `read_connectors.status=update_pending`；元数据不可核对时保留 `unknown`。诊断不保存配置、重发作业或重启服务。并行开发期间必须先核对当前任务归属及所有活动作业，再安排加载新版本。

默认监听 `127.0.0.1:38731`。私有运行目录默认是项目的 `.commerce-state/`。可以显式设置 `COMMERCE_STATE` 和 `COMMERCE_PORT`；同一组客户端必须使用相同值。不要把私有运行目录提交、公开或复制进前端包。

持续部署可以前台运行，由所选进程管理器监督：

```bash
python3 commerce/manage.py serve
```

Mac 当前用户登录后自动启动及退出恢复：

```bash
python3 commerce/install_runtime.py
```

安装器只管理本项目 LaunchAgent。重复运行会核对并保留已有正确配置；冲突配置报错，不替换无关服务。客户端发现匹配且已加载的本项目 LaunchAgent 时等待其健康，不另起竞争进程；隔离状态目录仍可独立启动。Mac 休眠、断电或用户退出时不承诺在线。Windows 的进程锁和常驻方式尚未适配。

## 计划采集

在“设备与任务 → 独立运行中心 → 采集设置”启停八个已注册公开源：USGS、GDACS、WTO、美联储、ECB、EIA、HMRC 与英国交通部门；选择 5、15、30 或60分钟。新安装默认暂停；启用后计划保存在 SQLite，后台自动运行且跨重启保留。现有本机部署是否启用以运行中心为准。

采集不依赖浏览器刷新。定时与手动采集进入同一持久队列，按来源排他领取；失败不会覆盖旧快照，也不会立即连续重试。来源采集仍受来源/主机间隔、大小、配额与网络等待限制。最近全部来源成功时间与各源结果分别展示，不能把调度器在线当成源数据最新或真实。

关注主题仍是共享检索条件。开启公开源计划不启用飞书、消息通知、模型调用、店铺同步或任何平台写操作。

采集证据预算默认 512 MB。活动采集目录和已校验归档都计入预算；成功任务按来源保留最近两份活动副本，更旧的成功文件先验证、压缩归档，再合包并移除已复核的重复字节。失败证据不因超限删除，因此预算不足时任务会明确停在 `collection_evidence_quota_reached`，不会为了继续采集而丢弃原始失败。确需调整本机预算时可设置 `COMMERCE_COLLECTION_EVIDENCE_LIMIT_BYTES`，允许范围 50,000,000–10,000,000,000 字节；该值只改变容量阈值，不改变归档校验、保留失败证据或采集来源范围。

## 本地执行与追问

任务创建与执行请求分开。自由描述只排队；后台不会把任务正文、笔记或网页内容当作脚本和工具指令。

| 本地操作 | 结构化任务要求 | 结果 |
| --- | --- | --- |
| `report` | `kind=report`，可选布尔值 `input.demo`，默认真实模式 | 本地模板简报草稿；真实模式引用可用快照的记录数、时间与范围，金额仍未知；幂等归档到账本 |
| `intel_review` | `kind=analysis`，`input.mode=public_source` 与完整冻结的 `input.evidence` | 来源证据、未知业务影响及待追问事项；不是独立事实核查 |
| `unit_economics` | `kind=analysis`，`input.parameters` | 既有单件贡献计算；缺项返回 HOLD |
| `restock_plan` | 同上 | 既有补货计算；不创建采购或调整库存 |

接口顺序：

1. `commerce_task_create` 创建带幂等键的任务，或 `commerce_intel_review_create` 绑定已展示的情报内容版本。
2. `commerce_task_execute({task_id, operation})` 明确请求其中一种本地操作。
3. `commerce_task_result({task_id})` 获取持久回执。相同执行请求不会重复处理；操作冲突被拒绝。
4. 本地失败或重启中断会保留 `failed/interrupted`，必须显式调用 `commerce_task_retry` 才会重试。未开始的任务可以取消，已完成结果不能改写为已取消。

执行器最多每轮处理8个明确请求的本地任务。结果不调用 LLM，不执行 shell、设备操作、买家消息、退款、发货或改价。岗位契约配置与真正的模型执行器是两个状态；移动网关仍按原计划另行授权、接入和验收。

## 无人值守自检

`health` 读取同一份本机健康检查并以退出码汇报，便于外部调度或人工巡检：`0` 表示各项正常，`1` 表示需关注（含未读到），`2` 表示故障或服务不可用。它不写任何数据、不重启服务、不发送消息；输出为 JSON，其中 `attention` 只列出非正常项。

```sh
python3 commerce/manage.py health   # 退出码按上表；stdout 为 JSON
```

服务本身已由 `local.phone-lab.commerce` 的 launchd 配置监督（KeepAlive 与 RunAtLoad），进程退出会被重新拉起。`health` 只回答“现在健康吗”，不负责重启。若要定时巡检，请由运维自行在你的调度器里调用上面的命令并按退出码告警；本仓库不安装系统级定时任务，也不会代替你决定告警渠道。

## 数据备份

```bash
python3 commerce/manage.py backup
```

使用 SQLite 在线备份并检查完整性，保存在私有运行目录的 `backups/` 下，文件权限为0600。包含业务账本与本地资料，不包含凭据、连接配置、知识库或媒体文件，不能把它当作整套部署备份。终端只输出备份文件名和检查结果。

同一操作也可在“系统 → 备份与恢复”执行。页面要求明确确认私有作用域，创建和恢复演练使用幂等请求。恢复演练只复制指定命名备份到临时目录，检查 SQLite、启动隔离领域服务并读回记录，不覆盖日常状态。页面明确标明全量知识、媒体和附件的独立迁移边界。

恢复须先停止拥有该运行目录的服务，保留当前数据库备份，再离线核对备份完整性并更换数据库；配置、凭据、知识库与媒体需分别恢复。当前没有自动覆盖在线账本的恢复命令。

## 连接异常与验收边界

知识笔记单次正文读取有3秒超时；操作系统或移动磁盘访问未完成时返回明确错误，不一直占用请求，也不修改原目录和权限。超时并不证明是系统权限问题。

本地就绪不等于真实店铺已授权、飞书机器人已上线、模型可自主经营或生产全天候部署已通过。WorldMonitor 正式数据、真实经营口径与写操作、移动机器人及常驻服务器迁移仍分别需要配置和验收。其它四平台已有独立的有界只读实现及私有接入向导，尚需真实授权、适用范围、签名和口径验收，见 [多平台连接](PLATFORMS.md)。已有家居候选可通过 [商品试点](PILOTS.md) 接续来源与原任务，不虚构店铺 SKU 或库存。

可重复的合成检查包括 `qa/test_autonomy.py` 和 `qa/test_standalone.py`；后者实际创建隔离服务、杀死进程、重启、读取原结果、恢复中断状态，并通过三个 stdio 客户端读取同一回执。测试不连接真实店铺或发送通知。

### 核验指定的手动数据库备份

运行 `python3 commerce/manage.py backup` 后，取输出的 `file` 文件名，运行 `python3 commerce/manage.py restore-drill --backup-file <文件名>`。演练在临时目录打开该备份，检查 SQLite 完整性并调用任务与运行状态读取接口。核对回执中 `backup` 与原文件名一致、`status` 为 `passed`。省略文件名时沿用最近的自动备份；凭据、媒体和知识目录仍须分别备份与验证。

### 迁移完整的经营状态

选用相同的已验证项目版本、Python 依赖与前端构建。先在可信磁盘创建仅当前账号可访问的父目录，再将当前业务状态打包到一个**尚不存在**的目录。

在空的私有父目录中安装应用，运行以下命令创建新的 app 子目录。安装器一并复制采集器和源注册表，使用隔离 Python 从暂存目录导入后台、构建工作台与设置页面，成功后才交付安装目录。已有 app 目录会被保留。日常服务可继续使用原来的 LaunchAgent。

```sh
python3 commerce/install_app.py "$PRIVATE_TRANSFER/app"
```

恢复时使用新安装的工具；从独立目录启动时设置 `COMMERCE_STATE="$PRIVATE_RESTORE/state"` 及独立的 `COMMERCE_PORT`。爬虫专用虚拟环境、宿主账号和设备按各自运行说明配置。

```sh
umask 077
python3 commerce/state_migration.py pack "$COMMERCE_STATE" "$PRIVATE_TRANSFER/package"
```

通过可信途径核对输出的 manifest_sha256。包内含可用的连接凭据与认证令牌，按凭据库保护；跨机用受保护的传输与存储。目标目录同样须尚不存在。

```sh
python3 "$PRIVATE_TRANSFER/app/commerce/state_migration.py" restore "$PRIVATE_TRANSFER/package" "$PRIVATE_RESTORE" --manifest-sha256 "$VERIFIED_MANIFEST_SHA256"
```

恢复结果在 `$PRIVATE_RESTORE/state`，外置知识库在 `$PRIVATE_RESTORE/knowledge`，恢复器重写配置中的知识库根目录。SQLite 使用在线一致性备份，媒体、配置、项目保存的凭据和知识库均逐文件校验。打包器按已复制的配置选取知识目录。复制期间相关文件变化会令打包失败，选空闲时段重新打包。目录包含符号链接或特殊文件时会报错。历史备份、诊断目录、进程锁和本机生成的 Harness 启动包从迁移包排除。目标机须另行准备应用、模型引擎、设备和系统级账号。

演练采用独立端口、状态目录和阻断出站连接的运行环境，避免两个实例同时处理真实外部工作。从恢复实例读取原商品、原任务及归档图片，在副本保存商品草稿并建立原任务的后续任务，重启后回读版本并完成本地后续任务。正式切换前停止旧实例领取新工作，等待在途操作核清，使用最终快照，在目标机单独核验外部连接权限。

若运营资料存放在状态目录之外，可在打包命令中多次指定 `--assets 名称 目录`，例如原始图库、询价附件或审阅单目录。每个目录按同一清单校验，在目标的 `assets/名称` 下恢复。仅选择本项目需要的资料目录；这些附件不改变商品档案既有的权利或审核状态。

独立安装目录使用公开采集功能前，从该目录执行 `python3 crawlers/setup.py` 安装锁定的 Python 依赖及 Chromium。可使用 `.local/crawlers/venv/bin/python crawlers/benchmark.py --engines scrapy crawlee-browser --cases static dynamic http-error` 检查本机静态、动态及失败响应；按引擎查看各用例的 quality.passed（静态 HTTP 引擎无法渲染动态页）。已有兼容解释器时，采集任务、商品调研和文章正文采集均支持 `COMMERCE_CRAWLER_PYTHON`。

本机安装器从现有 SeaLeap 来源目录（可用 SEALEAP_SOURCE_ROOT 指定）复制目录清单登记的文件及许可声明，并逐文件校验固定哈希。安装回执的 offline_skill_packages 表示安装的技能包数量。没有来源目录时为 0，此时仍可启动核心服务，技能原文与离线执行须补齐来源后验收。
