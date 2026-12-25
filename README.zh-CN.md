<p align="center"><img src="assets/icon-128.png" width="88" height="88" alt="Aivela 图标"></p>

# Aivela

**让电脑，跟上你的想法。** Aivela 是面向 Windows 的开源高级 Computer Use Agent。**Aivie** 是 Aivela 里的助手：理解你正在使用的应用，读取内容、操作界面，帮你完成手头的工作。

🌐 **官网：** <https://jihanuo.github.io/aivela/zh/> · [产品宣传片](https://jihanuo.github.io/aivela/zh/#film) · [English](README.md) · [网站能力声明与证据](docs/website-claims.md)

📦 **开发预览版（v0.2.0，Windows x64，未签名）：** <https://github.com/jihanuo/aivela/releases/tag/v0.2.0-dev-preview> · [版本说明](docs/release-notes/v0.2.0-dev-preview.md) · [发布流程与预留渠道](docs/RELEASE.md)

<p align="center">
  <img src="https://img.shields.io/badge/license-MIT-177a72" alt="MIT 许可证">
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-1e7f94" alt="Windows">
  <img src="https://img.shields.io/badge/status-source%20%26%20development%20preview-2c6eb8" alt="源码 / 开发预览">
</p>

## Aivela 与 Aivie

**Aivela** 是产品，也是开源项目：Windows 应用、仓库与构建。**Aivie** 是其中的助手，是你直接交流、交办任务的入口。一个产品，一个助手。

Aivie 围绕四个方向构建：

- **结构化理解优先。** Aivie 利用受支持应用提供的文本、控件和页面信息。在结构化信息足够的任务中，它可以不反复截屏就理解和操作。它不声称所有应用或任务都能无需截图：自绘控件、纯图像内容和未支持应用不在这一路径内。
- **不离开当前窗口。** 浮窗与标注层让你在正在使用的应用里提问、在原位看到控件高亮，并把指导、查看与执行作为分开的模式。
- **异步协作，队列如实显示。** 你可以把任务交出去，继续做手头的事。任务在有界串行队列里逐个执行；进度只显示已核验的步骤，排队中的工作不会被显示成已生效。
- **随时调整，也随时在掌控中。** 范围由你选择，重要步骤由你确认，任何时候都可以停止。新指令会提升任务 revision 并保留已核验的成果；排队中的改动会如实标注为未生效。

Aivela 是独立项目，与 OpenAI 或 Freefall 项目不存在隶属、合作、认可或发布关系，也不暗示任何此类关系。

## 状态

Aivela 当前版本为 **v0.2.0 开发预览版**（`v0.2.0-dev-preview`）：Windows 10/11 x64 未签名便携 ZIP，附带当前用户级 `Install.cmd`（无需管理员权限）、内置本地大脑与 agent 引擎。本版本包含重构的 **Aivie Glass 界面**（React/TypeScript 展示层）、可选**本地流式按键说话**（`stt=sherpa`，本机中英双语 sherpa-onnx 模型，中间/最终字幕；运行时与模型未内置）、全新裸渐变 Aivie 图标，以及 V3 运行时基础（Office COM 适配器、受管浏览器多标签策略、本地 OCR 视觉回退、EventStream 活动视图、跨进程写资源锁）。首个开发预览版为 `v0.1.0-dev-preview`；目前仍没有签名安装包或 MSI，macOS 与 Linux 构建已预留（见 `docs/RELEASE.md`）。没有经过构建、测试或真机运行证明的能力，不称为已交付。结构化 computer use 仍需**显式开启**（`FREEFALL_COMPUTER_USE=structured`）。

### 已在真实 Windows 设备上验证（v0.1–v0.2，2026-12-23 → 2026-12-25）

以下为真实设备、真实模型运行结果（Windows 11；OpenCode 1.19.6 + DeepSeek + Cua Driver 0.82.1 structured；受管浏览器使用 Playwright 1.56.0 与系统 Edge、临时配置目录、仅限 localhost）。

| 范围 | 结果 | 证据 |
|---|---|---|
| 记事本结构化替换 + 回读 | 通过 | [docs/v2/real-e2e-2026-12-23.json](docs/v2/real-e2e-2026-12-23.json) |
| 记事本结构化替换 + 文件 &gt; 保存，精确校验文件字节，重复 &times;3 | 通过（3/3） | [docs/v2/real-e2e-save3-2026-12-23.json](docs/v2/real-e2e-save3-2026-12-23.json) |
| Windows 计算器按钮点击 + 显示回读（137 + 286 = 423） | 通过 | [docs/v2/real-e2e-calc-2026-12-23.json](docs/v2/real-e2e-calc-2026-12-23.json) |
| 文件资源管理器新建测试文件夹 | 通过 | [docs/v2/real-e2e-explorer-2026-12-23.json](docs/v2/real-e2e-explorer-2026-12-23.json) |
| 受管浏览器：localhost 测试表单、一次性确认，再保存并精确校验记事本报告 | 通过（仅 localhost） | [docs/v2/real-e2e-browser-2026-12-23.json](docs/v2/real-e2e-browser-2026-12-23.json) |
| 双任务串行队列：第一个任务进入终态后第二个才开始 | 通过 | [docs/v2/real-e2e-queue-2026-12-23.json](docs/v2/real-e2e-queue-2026-12-23.json) |
| 浮动任务条停止按钮，以及真实任务中连按 Esc ×2 | 通过 | [docs/v2/real-e2e-stopbutton-2026-12-23.json](docs/v2/real-e2e-stopbutton-2026-12-23.json)、[docs/v2/real-e2e-escape-2026-12-23.json](docs/v2/real-e2e-escape-2026-12-23.json) |
| Aivie Glass 界面（V3.1）在真实 Windows 宿主 + WebView2 上：设置、悬浮入口、快捷命令栏、引导页、旧版回退 | 通过（真实宿主检查 14/14；预览 55/55；Vitest 32/32） | [docs/v3/V3.1_UI_REDESIGN_REPORT.md](docs/v3/V3.1_UI_REDESIGN_REPORT.md)、[宿主证据](docs/v3/runs/v3.1-ui-2026-12-25/host/evidence.json)、[预览证据](docs/v3/runs/v3.1-ui-2026-12-25/preview/evidence.json) |
| 本地流式按键说话（`stt=sherpa`，中英双语 sherpa-onnx）：中间字幕 → 最终字幕 | 在公开录音样本上经真实 brain 进程 + 真实宿主/WebView2 回放验证（12/12）；**尚未进行实体麦克风/AEC 测试** | [docs/v3/runs/v3.2-ptt-streaming-2026-12-25/evidence.json](docs/v3/runs/v3.2-ptt-streaming-2026-12-25/evidence.json) |

V3.1 于 2026-12-25 先完成严格 Material 3 调整，再交付统一的 Aivie Glass React 界面（旧版 V3.0 壳通过 `AIVELA_UI_ENGINE=legacy` 保留）。V3.2 增加本地流式按键说话：本机模型产生的 `live.transcript` 中间/最终事件驱动悬浮字幕条；详见 [docs/v3/V3.1_UI_REDESIGN_REPORT.md](docs/v3/V3.1_UI_REDESIGN_REPORT.md) 与 [docs/v3/acceptance-matrix.md](docs/v3/acceptance-matrix.md)。

组件级证据：结构化网关探针 D01–D11（包括零图像负载的纯文本观测、实体跟随、过期令牌拒绝、密码字段脱敏）见 [docs/v2/v2-acceptance-matrix.md](docs/v2/v2-acceptance-matrix.md)；V2-R1 运行时与 UI 报告见 [docs/v2/r1-development-report.md](docs/v2/r1-development-report.md) 与 [docs/v2/ui-development-report.md](docs/v2/ui-development-report.md)。

### 尚未验证 / 不作声明

- **多显示器与混合 DPI** 的真机流程。
- **外部读屏软件**（如 NVDA、Narrator）与桌面 UI 的配合。
- **MSI 打包、代码签名或签名安装包**；在真实构建出现前不提供下载按钮。
- **并行资源标签调度**；任务串行执行，Aivie 不会并行写入应用。
- **任意网站或 Office 应用**（Word、Excel、PowerPoint）。受管浏览器适配器只在 localhost 测试页验证过；官网的业务表格案例是结构化示例，不代表 Excel 真机能力。
- **真人语音协作 / 全双工音频**与实体麦克风验收（Deferred）；本地流式按键说话（`sherpa-onnx`）的中间/最终字幕已在真实 brain 宿主上用公开录音样本验证（[V3.2 证据](docs/v3/runs/v3.2-ptt-streaming-2026-12-25/evidence.json)），旧版按键说话路径记录在 [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md)。
- **真实应用上的完整中途修改与恢复流程**；修改处理、revision 隔离与恢复已在组件层测试。停止与 Esc ×2 已在真实运行中验证。
- **跨应用长文档简报任务**；已验证的窄跨应用路径是受管浏览器（localhost）→ 记事本报告。

V3 补充证据（如实范围）：Office COM 适配器仅在隔离的隐藏合成文档上验证；受管浏览器多标签/公开演示登录流程使用本地夹具或公开演示页 + 临时配置目录；本地 OCR 视觉回退在合成自绘控件上验证；OmniParser v3 / Florence-2 权重为外部可选（未内置）；跨进程写锁使用两个真实进程验证；并行任务仍未开启（串行队列）。详见 [docs/website-claims.md](docs/website-claims.md) 与 [docs/v3/acceptance-matrix.md](docs/v3/acceptance-matrix.md)。

逐条声明、允许文案与证据链接见 [docs/website-claims.md](docs/website-claims.md)。有边界的 V1.2 真机记录仍见 [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md)。

## 工作原理

Aivie 持续维护相关窗口、控件和对象的状态，并把最新变化用于下一步：目标绑定到对象身份而不是像素位置，观测有时效，动作执行前要通过权限与当前状态检查。预写日志记录准备、执行中与终态，重要操作走独立的确认卡片，不会自动批准。

- **桌面外壳（Rust + WebView2）**：浮窗、设置、托盘、全局快捷键、音频、标注层与可信确认界面。
- **本地 brain（Python）**：经过 owner 验证的会话、范围策略、任务控制器、队列、动作日志、语音识别与结构化 computer use 网关。
- **任务运行时**：固定版本 OpenCode 1.19.6（`--runtime-hook`，自动发现或通过 `AIVELA_OPENCODE_BIN` 指定），默认生产预设为 DeepSeek。
- **Computer use**：结构化模式下的 Cua Driver 0.82.1，以及受管 Playwright/Edge 浏览器适配器（临时配置目录、仅限 loopback URL，从不使用用户浏览器配置）。

```mermaid
flowchart LR
    U["Aivie 浮窗 + 设置<br/>WebView2"] --> S["桌面外壳 (Rust)<br/>托盘、快捷键、音频、标注、会话 worker"]
    S <-->|owner WebSocket + 媒体帧| B["本地 brain (Python)<br/>任务控制器、队列、策略、结构化网关"]
    B <--> M["模型服务<br/>默认 DeepSeek，也可用其他或本地模型"]
    B --> O["OpenCode 1.19.6<br/>任务运行时"]
    B --> C["结构化 computer use<br/>Cua Driver / 受管浏览器"]
```

## 从源码开始

环境要求：Windows 10 或 11（x64）、WebView2 Runtime、Rust、Python 3.12，以及模型密钥（默认 DeepSeek）。默认快捷键为 `Alt+Shift+Space`（可在设置中修改）。

```powershell
# Python brain 测试与 Rust 客户端测试
python -m pytest -q tests/aivela
cargo test --locked --manifest-path clients/Cargo.toml -p freefall-app

# 构建 Windows 客户端（产物为 clients/target/debug/aivela.exe）
cargo build --locked --manifest-path clients/Cargo.toml -p freefall-app
```

结构化 computer use 需要显式开启：

```powershell
$env:FREEFALL_COMPUTER_USE = "structured"
```

自包含便携版本可用 `clients/windows-app/packaging/` 里的脚本（`build-portable.py` / `build-portable.ps1`）生成。密钥保存在 Windows 凭据管理器里，只交给本机的 brain 子进程。

## 安全与数据

- 开始前由你选择范围：预览不会碰应用，应用内只作用于一个绑定的窗口，控制整台电脑需要单独授权。
- 保存、发送、删除、付款等重要步骤会等待明确的确认；确认不会自动批准，并且绑定到具体动作。
- 任务条上一直有暂停和停止，快捷键可用时连按两次 Esc 停止一切。已提交给应用的操作可能已经生效，因此 Aivie 显示真实状态，而不是承诺可以撤销。
- 密码类控件不会被读取或操作。云模型可能收到你允许发送的文本、屏幕内容或音频。详见 [SECURITY.md](SECURITY.md) 与 [docs/website-claims.md](docs/website-claims.md)。

## 文档

- [docs/website-claims.md](docs/website-claims.md) — 官网与 README 逐条声明、证据路径与状态
- [docs/v3/V3.1_UI_REDESIGN_REPORT.md](docs/v3/V3.1_UI_REDESIGN_REPORT.md) — V3.1 Aivie Glass React 展示层交付报告（真实 Windows 宿主截图、预览/Overlay/确认卡自动化、与 V3.0 的性能对比、遗留问题）
- [docs/v3/V3.1_IPC_MAPPING.md](docs/v3/V3.1_IPC_MAPPING.md) — V3.1 UI 的 IPC/快照/窗口映射（旧 V3.0 保留在 `AIVELA_UI_ENGINE=legacy` 回退路径）
- [docs/v2/r1-development-report.md](docs/v2/r1-development-report.md) — V2-R1 生产运行时：写入安全、队列、浏览器适配器与展示桥（含真实 E2E 结果）
- [docs/v2/ui-development-report.md](docs/v2/ui-development-report.md) — V2-UI 玻璃材质、浮窗状态与标注
- [docs/v2/v2-test-report.md](docs/v2/v2-test-report.md) — 结构化 computer use 实现与探针报告
- [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md) — V1.2-R1 开发与真机验收报告（E01–E16）
- [docs/aivela-product-redesign-v2.md](docs/aivela-product-redesign-v2.md) — v2 环境化输入条产品设计
- [docs/integration-contract-r1.md](docs/integration-contract-r1.md) — runtime hook、控制桥与协议契约
- [docs/freefall-base.md](docs/freefall-base.md) — 从 Freefall for Windows 引入的源码基线

## 开源与致谢

Aivela 以 **MIT** 许可证发布（见 [LICENSE](LICENSE)）。它演化自开源的 Freefall Windows 桌面智能体工作（[`jihanuo/freefall-windows`](https://github.com/jihanuo/freefall-windows)，MIT）及其上游 [`walidboulanouar/freefall`](https://github.com/walidboulanouar/freefall)（MIT）。感谢这些项目及贡献者。

**源码基线。** 本仓库通过一次保留上游完整历史的合并，引入了 `jihanuo/freefall-windows` 仓库 `main` 分支在提交 `b04696382cfbc68164f34131794c000589c437a7` 处的完整源码树。来源 SHA、全部冲突决策以及尚待完成的产品标识工作记录在 [docs/freefall-base.md](docs/freefall-base.md)，第三方声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

**非官方产品。** Aivela 是由自身贡献者独立维护的开源项目，与 Freefall 项目及其上游作者不存在隶属、认可或发布关系，仅代表其自身。Aivie 是 Aivela 的助手名称，不暗示 OpenAI 或你选择接入的其他模型服务商的认可或背书。
