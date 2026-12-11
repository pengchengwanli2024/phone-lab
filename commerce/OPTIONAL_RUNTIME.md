# 可选运行时与私有组件

核对日期：2026-11-29。机器可读清单为 [optional-runtime.json](optional-runtime.json)。

该清单只描述运行本项目时需要外部安装或仅在本机保留的组件，不授予工具执行、设备控制、平台写入或发布权限。

| 类别 | 组件 | 分发边界 |
| --- | --- | --- |
| `external_required` | Node.js/npm、爬虫 Python 与浏览器栈 | 使用者按锁文件和安装说明自行准备，不随 Python/Web 源码分发 |
| `external_optional` | Playwright/Chromium、媒体工具、Firecrawl、AI 宿主 | 缺少时对应制作、采集、验证或宿主功能明确不可用 |
| `private_not_distributed` | ADB/scrcpy、Xcode/WDA、本地模型及私有引用 | 只允许本机私有目录或环境变量提供，不进入公开包 |

## 已声明组件

1. Node.js build tools：工作台与地图构建。
2. Playwright 与 Chromium：浏览器验证。
3. ffmpeg/ffprobe/rsvg-convert：本地媒体预览和视频分镜。
4. ADB 与 scrcpy-server：Android 受控预览；JAR 不入源码。
5. Xcode/CoreDevice 与 WebDriverAgent：iPhone 只读采集或控制；构建产物不入源码。
6. 爬虫 Python 与浏览器栈：公开来源采集。
7. 可选 Firecrawl 服务：外部容器或本机部署。
8. 本地模型服务与权重：模型文件、端点、账号和凭据均留在本机私有配置。
9. Codex、Hermes、Harness 宿主：客户端外壳和版本由各自安装维护。

## 发布检查

发布预检读取清单并检查公开源码树，拒绝以下类型的误打包运行时：

- Android APK/AAB、scrcpy-server；
- iOS IPA、xctestrun、描述文件或签名身份；
- GGUF、Safetensors、ONNX、checkpoint 等模型权重；
- 通用 JAR 和本机私有运行时二进制。

检查结果会列出相对路径，不返回私钥、凭据或设备标识。当前 9 类组件已声明，未发现误入源码的禁止产物；缺少可选命令只影响对应功能，不代表安装验收通过。清单中的 `reviewed=false` 仍要求维护者在目标机器逐项核对版本、安装方式、许可和恢复路径。

## 不包含

- 不自动安装 ADB、Xcode、媒体工具、Docker、浏览器或模型服务。
- 不把本机私有引用复制到公开候选。
- 不因命令存在于 `PATH` 就宣称真实设备、模型、渠道或宿主兼容。
- 不因清单通过就开放设备控制、外部写入或公开分发。
