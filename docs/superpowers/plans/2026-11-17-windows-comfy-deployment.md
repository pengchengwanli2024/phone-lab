# Windows 本地部署与 ComfyUI 接入实施计划

**目标：** 在 Windows 上测试部署现有电商后台和 Web 工作台，接入本机 ComfyUI；生成端保留原文件，调用端下载校验后登记到自己的数据库和素材目录。

**架构：** 现有后台依赖 POSIX 文件锁与进程接口，采用 WSL2 运行，不改共享业务源码。ComfyUI 优先复用 Windows 现有安装。独立安装包只包含运行源码与静态资源，使用新的 Windows 私有状态目录；不迁移 Mac 的店铺授权、任务或数据库。

**技术：** Python 3.12+、WSL2、PowerShell、现有 Python 锁定依赖、FFmpeg、ComfyUI HTTP API。

## 约束与验收

- 不重启或修改 Mac 日常后台，不覆盖其它会话的 UI/运行源。
- ZIP 不包含 `.commerce-state`、`.local`、密钥、环境文件、设备记录、QA结果或 node_modules；记录包内逐文件SHA256。
- 解包前校验路径、文件类型和全部哈希，发布目录按内容版本隔离，不覆盖现有发布。
- 安装后先用全新临时状态测试认证HTTP、Web页面、媒体配置目录和SQLite完整性，再允许启动新实例。
- WSL缺失、SSH超时、ComfyUI/模型缺失必须报告原状态，不把本机测试当成Windows验收。
- 连接恢复后核对Windows身份、WSL、显卡、驱动、ComfyUI节点及模型；再绑定真实API工作流并实测图片/视频和调用端素材入库。
- 未见角度与细节需要实物参考；生成结果保持待审阅。UGC人物、动作、口播与音轨按实际输出分别验收。

## 执行

- [x] 为打包排除、软链接、篡改与目录穿越编写实际ZIP测试，先确认失败；最终7项通过。
- [x] 实现 `scripts/windows/bundle.py`、`install_wsl.py`、`smoke.py` 和PowerShell部署/只读探测入口；PowerShell实机执行待验。
- [x] 打包实际源码，解包到独占目录，在Mac和Linux容器运行真实后台HTTP；合成图片/视频素材回收和未知不重发专项通过。
- [x] 执行项目要求的 `make verify`。原目录生成资源不同步，隔离副本构建修正；候选静态/生成同步/类型/前端单测/Python单测通过，但完整浏览器订单iframe切换等待超时，保留失败，未声称全量通过。
- [ ] 通过SSH部署到Windows并测试ComfyUI图片/视频，核验生成端与调用端真实文件。

当前外部依赖：已绑定密钥的Windows SSH在TCP阶段超时，不能观察远端环境。最后一项必须在连接恢复后执行。
