# Windows 原生适配与 Harness 插件：主线整合清单

日期：2026-11-25。**状态：已核对差异，未执行整合。** 本清单的目标是保留 `main` 的业务能力，把必要的原生 Windows 启动与 Harness 插件改动迁入；不是发布、部署、启用账户或接管设备的批准。

## 1. 基线与实施边界

| 项目 | 本次核对结果 |
|---|---|
| 本地来源 | `refs/heads/restore-2026-11-16`，`e2c92bf8b5d759e110d326422692cbb4e210b7fa`，**加工作区未提交增量**。仅取该提交得不到 Windows 适配。 |
| 目标 | 本机 `refs/heads/main` = `refs/remotes/origin/main` = `43a638a1f509a7cb0005324be7e9825010d706c6`；未联网刷新远端。来源提交是其祖先，目标多 3 个提交。 |
| 清点口径 | 写本清单前，16 个已跟踪修改、8 个未跟踪文件、0 项已暂存。7 个已跟踪路径主线也动过；另外 9 个主线未动；8 个新增路径均不在目标树。清单自身不计入这 24 项。 |
| 建议首期范围 | 原生 Windows：本机共享后台、浏览器工作台、实际 MCP stdio、Harness 安装及打开面板。**保留主线的 WSL2 部署路线**，不默认替代它；不将手机控制、采集长测、本地模型进程托管或工程沙箱算入首期。 |

实施前：保留当前工作目录原状；在独立、干净的主线候选目录操作，使用专用临时状态和空闲回环端口。先复核分支与下表文件指纹，再核对本机私有并行开发登记和目标文件实际哈希。任一文件漂移即重新比对，不覆盖其他会话增量。不要整体复制原目录、切换这个脏工作区、带入日常数据库或重启日常网关。

以下“指纹”为源工作文件原始字节的 **Git blob ID 前 12 位**（按 `git hash-object --no-filters` 取得，保留实际行尾）；用于发现漂移，不是发布签名。动作均为待办。

## 2. 七个两边都改过的文件：从主线文件上合，不用旧文件替换

| 源路径 | 指纹 | 合入什么 | 主线不能丢什么／验收点 |
|---|---|---|---|
| `commerce/runtime.py` | `be12cfaf0b54` | 合入锁回退；后台子进程显式使用 UTF-8，保留调用方其他环境。 | 保留 `request(..., timeout=...)` 校验、分工具超时、错误响应关闭和 macOS supervisor 识别。并发冷启动只出现一个服务；启动等待与业务请求超时分别测。 |
| `commerce/server.py` | `24bd2f9cc7e5` | **只移植锁导入**。 | 保留主线按需载入内嵌文档、HTML 压缩协商、多 Ozon 账户路由、指定运费工具的大请求限制及退出清理。隔离验 HTTP 鉴权、首屏、合法大请求和非白名单超限拒绝。 |
| `commerce/media_plugin_connections.py` | `596e68167971` | **只移植锁导入**。 | 保留 `creative_edit_local_render_required`；剪辑或带交付承诺的请求不能因移植走远端绑定。用合成请求测拒绝，不启动提供方。 |
| `commerce/platform_connections/__init__.py` | `0edb32706029` | **只移植锁导入**。 | 保留 storefront 字段校验、`draft_create_reviewed` 的布尔及平台限制、设置向导预选平台。并发配置不串店，拒绝非法输入，不用真实账户。 |
| `commerce/harness/index.js` | `4fd9cb635c12` | 两处 Python 子进程加 `-X utf8`；60 秒只作为后台冷启动等待的候选值，实测后定。 | 主线页面 stdout 为 **16 MiB**，不要退回旧版 8 MiB。保留 `parseInvokeBody`、400/413 错误和 `requestTimeout(tool,…)`；页面渲染超时与冷启动超时不混用。 |
| `commerce/harness/package.json` | `5c7e957771b6` | 合并 locale/icon 的 exports 以及 `files` 中的语言、图标、说明资源。 | 用集合并集，不替换数组；保留主线 `invoke-body.js` 和 `@deepseek-ai/dsh-client-ui-file-actions`。检查发布文件清单和私有链接安装（两种布局不要混同）。 |
| `commerce/README.md` | `ff4cb09cbec3` | 重写 Windows/Harness 安装段：由私有 bundle 生成器解析占位符，再按实测宿主版本安装。 | 保留主线商品证据、多店、经营预算与统一验收文档。同步修正运行章节“Windows 未验证”的笼统表述；在候选实测前标为待验，不声称全栈支持。 |

## 3. 九个仅工作区修改的文件：其中五个只需迁移导入

| 源路径 | 指纹 | 处置与检查 |
|---|---|---|
| `commerce/crawler_feed_bridge.py` | `f93c94aec15c` | 迁移锁导入；在临时目录做两个进程并发发布，结果不互相覆盖。 |
| `commerce/evidence_capacity.py` | `60593d513e44` | 迁移锁导入；验证非阻塞争用，不把“已被占用”报告为可归档。 |
| `commerce/local_release.py` | `7e5da9e8ea82` | 迁移锁导入；在隔离候选验证占锁时拒绝操作，不触碰日常服务。 |
| `commerce/native_feed_capture.py` | `32695330cca8` | 迁移锁导入；用合成记录验证并发持久化及释放，不采集真机。 |
| `commerce/social_intel/store.py` | `2163c3285fb8` | 迁移锁导入；从实际服务入口导入该子包，并验证临时状态互斥。 |
| `commerce/harness/cordis.patch.yml` | `1ccc67c90c92` | 合入 Harness stdio 的 `-X utf8` 参数，保留解释器、入口两个占位符。模板不能直接作为已解析的安装包；与生成器共用同一份参数定义。 |
| `commerce/harness_local_bundle.py` | `1721a7bcbc67` | 迁移 UTF-8 读写、私有解释器路径和显示资源。**不照搬覆盖目录的实现**：优先在新的专用空目录生成；拒绝非自有目录、链接／junction，不递归删除未知目录。普通 Windows 用户无创建符号链接权限时，须有经过验证的替代方式或清晰报错。验证目标主线的 JS 相对导入仍能解析。 |
| `commerce/prepare.py` | `468d4ed2b6f3` | **先改输出边界，再迁移参数**。当前第 22 行会把已经解析的本机 Python 和入口绝对路径写回已跟踪的 `commerce/harness/cordis.patch.yml`；不要在共享检出直接运行。输出应只进私有目录；三类客户端连接文件不入库。验生成前后跟踪模板逐字节不变。 |
| `README.md` | `25a6922239f1` | 不直接迁移“Windows 上已验证”的结论。改为分开列出原生 Windows、WSL2、macOS 的版本与通过项；区分运行已打包资源和重建开发环境的前置条件。 |

## 4. 八个未跟踪文件：显式纳入，不从安装目录反向拷贝

| 源路径 | 指纹 | 处置与检查 |
|---|---|---|
| `commerce/portable_fcntl.py` | `4982e9260483` | 核心依赖，须与使用者一起交付。POSIX 转发原生接口；Windows 用首字节锁，仅承诺现有独占阻塞／非阻塞两种模式。阻塞实现有 60 秒上限，不等价于无限等待。验跨进程争用、关闭／异常退出释放、文件位置恢复；无效描述符与真实争用不可混淆。 |
| `commerce/harness/icon.svg` | `0eef42c9e7ce` | 与包导出一起纳入；检查实际图标、可见性和隐私。 |
| `commerce/harness/locale/en.json` | `9306f0b27aa8` | 校验英文标题、说明、detail 路径与实际插件启停行为。 |
| `commerce/harness/locale/zh.json` | `b53d6a342f46` | 校验中文编码及所指文档；不把面板打开描述为店铺就绪。 |
| `commerce/harness/docs/DETAIL.md` | `5eead478cb84` | 核对英文说明引用 `preview.svg`，实际安装后可读。 |
| `commerce/harness/docs/DETAIL.zh.md` | `24b01d71d441` | 核对中文说明引用 `preview.zh.svg`，路径大小写一致。 |
| `commerce/harness/docs/preview.svg` | `10e3e3d718d0` | 发布前人工审阅图像、文字和外部引用；只把它当说明示意图。 |
| `commerce/harness/docs/preview.zh.svg` | `10e3e3d718d0` | 当前与英文预览字节相同。两个文档引用不同文件名；若要去重须同步更新引用并验证两种语言，不能只删一个文件。 |

## 5. 主线独有的依赖：只搬上面 24 项仍不够

在目标提交 `43a638a` 的 `commerce/` 中发现 **13 个直接导入 `fcntl` 的模块**。上表只覆盖其中 9 个调用方；其余 4 个如下。这里区分启动必经和可选路径，不能一律跳过或一律宣称支持。

| 主线路径（行号基于目标提交） | 为什么影响整合 | 首期处置 |
|---|---|---|
| `commerce/engineering/__init__.py:4,88` | `commerce/mcp_server.py:5` 和 `commerce/service.py:91` 顶层导入；即使不运行工程任务，也会影响 stdio 和后台启动。 | 解决模块导入与非阻塞锁；保留 `engineering/workspace.py` 对 macOS 沙箱的限制，Windows 不得因此取得工程执行能力。 |
| `commerce/ozon_accounts.py:8,92` | `commerce/service.py:46` 顶层导入，使用阻塞锁串行化账户配置。 | 接入兼容锁；用两个合成账户验证竞争、切换和隔离。私有账户文件在 Windows 上按有效 ACL 验证，不能用 POSIX mode 数字作证明。 |
| `commerce/creative_shot_cache.py:3,48` | 渲染路径经 `creative_story_render.py` 使用非阻塞锁；主界面能打开不证明渲染可用。 | 若纳入本期，单测缓存争用与恢复；否则仅在调用该能力时明确报不支持，不拖垮共享后台。 |
| `commerce/local_model_supervisor.py:9,197` | 不仅用锁，还多处校验 `os.getuid()`、所有者和目录／日志权限。 | 默认把原生 Windows 本地模型**进程托管**列为不支持；不要删除权限检查换绿灯。若另行移植，需等价的 ACL、进程归属和停止验收。 |

`monitor/control.py` 和 `crawlers/endurance.py` 仍依赖 Unix 锁，属排除范围，不做全仓机械替换。现有 WSL2 的部署、探测和冒烟脚本继续独立维护；不要为了原生路线调整用户机器的 WSL、设备或防火墙。

## 6. 合入顺序与放行门槛

按以下顺序在**隔离候选**中实施；每组单独留可回退的差异和回执。以下复选框均未勾选：旧恢复分支通过的测试不能代替目标候选的验收。

- [ ] **A｜锁与启动。** 先加兼容层、9 个已有调用点及第 5 节启动必经点；可选能力以实测结果标记。用两个独立进程测抢锁、超时和退出释放。在空的私有状态目录、独占回环端口并发冷启动，只出现一个可用服务；无凭据请求受拒，授权只读请求成功；停止后可重新取得锁。POSIX 路径也回归。
- [ ] **B｜私有 bundle 与宿主桥。** 合入生成器、模板、JS、包清单及 7 个显示资源。沿用主线 `commerce/qa/test_harness_local_bundle.py`，再覆盖有空格与中文的目录、默认用户权限、重复生成、未知目标拒绝。检查共享模板无绝对路径，主线 `invoke-body.js` 和 `workbench/src/transport.mjs` 能实际解析。测试启动／请求两类超时、合法 CSV 载荷和非法请求的状态码；不扩大普通工具的请求上限。
- [ ] **C｜传输、构建和宿主分层验。** 直接对候选的隔离服务跑三种 stdio 入口的握手、工具列表和一次合成只读调用；再用独立 Harness 配置实际打开面板，验证中文、窄屏、键盘焦点和往返调用。浏览器通过不代替 Harness，stdio 通过不代替 Codex/Hermes 原生 GUI。记录最终 HTML 字节数及主线预算结果；不得回退到旧版 8 MiB 限额。
- [ ] **D｜保住主线回归。** 在主线支持环境执行 `docs/VERIFYING.md` 的完整门禁；原生 Windows 另记环境、依赖、未跑项与直接失败原因。地图依赖、行尾和按字节计算的资源清单要在干净检出核对；不能用跳过测试、跳过哈希或改生成产物掩盖差异。WSL2 单列验收，不报为原生 Windows 通过。
- [ ] **E｜文档、脱敏、交付。** 最后更新两份 README 的安装方法和兼容矩阵。按实际暂存清单、待发布历史及附件检查；人工审阅三份 SVG，绝不纳入私有 bundle、绝对路径、凭据、数据库、日志、运行截图。公开发布或部署均须另行批准。

**停止条件：** 基线／指纹变化、无法证明设备或进程归属、需要降低沙箱或私有权限、生成器修改共享模板、候选测试会连接日常后台，或任何必要门禁失败，即停止该组，不把它标为已整合。保留原工作区与 WSL2 路线。清单的完成不代表上述任务已完成。
