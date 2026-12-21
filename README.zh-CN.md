<p align="center"><img src="assets/icon-128.png" width="88" height="88" alt="Aivela 图标"></p>

# Aivela

**你的电脑，有了自己的 AI 助手。** Aivela 是面向 Windows 的开源个人 AI 助手。认识 **Aivie**：问一句、看懂屏幕上的内容，或者把一件工作交给它——不必先换到另一个应用。

🌐 **官网：** <https://jihanuo.github.io/aivela/zh/> · [English](README.md)

<p align="center">
  <img src="https://img.shields.io/badge/license-MIT-177a72" alt="MIT 许可证">
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-1e7f94" alt="Windows">
  <img src="https://img.shields.io/badge/status-source%20%26%20development%20preview-2c6eb8" alt="源码 / 开发预览">
</p>

## Aivela 与 Aivie

**Aivela** 是你安装的产品——开源项目、Windows 应用、安装包和仓库。**Aivie** 是产品里的助手：你直接交流、交办任务的对象。一个应用，一个助手，不需要再下载别的。

Aivie 想帮你做的事：

- **随手问**：把问题或第二意见放在你正在做的事情旁边，不必先打开另一套工作台。
- **看得懂**：在你允许的范围内，结合当前窗口的内容和控件信息理解你的问题。
- **真能做**：获得授权后，在支持的应用里打开、输入、点击、保存；重要步骤会等你确认。
- **跟得上**：它结合新的观测重新检查目标，而不是照着旧截图干活；你修改要求后，旧计划中未执行的部分会被废弃，已核验的成果不会重做。

## 状态

Aivela 处于**源码 / 开发预览**阶段：目前还没有签名安装包。没有经过构建、测试或真机验收证明的能力，不称为已交付；有边界的验收记录见 [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md)。

| 状态 | 含义 | 项目 |
|---|---|---|
| 真机可用 | 在真实 Windows 环境、固定版本 OpenCode 1.19.6 与 DeepSeek 下跑通 | OpenCode + DeepSeek 运行时，任务控制（状态、暂停、恢复、修改、取消），目标跟随与标注，停止与断线处理，任务运行中 PTT 打断播报 |
| 部分通过 / 完善中 | 只在部分路径验证，或停留在组件级 | 模型触发的目标跟随订阅、人工改动后的核验再恢复、恢复选项上 UI、真实麦克风语音输入、多屏与跨屏检查 |
| 源码预览 / 方向 | 有源码和构建脚本，不承诺已发布 | 签名安装包、更完整的 Office 与跨应用场景、更多模型服务 |

已知限制：需要自备模型密钥，云模型可能按用量计费；能完成什么取决于每个应用通过 UI Automation 暴露的信息以及你选择的模型。完整证据与遗留项见验收报告。

## 工作原理

Aivie 持续维护相关窗口、控件和对象的状态，并把最新变化用于下一步：目标绑定到对象身份而不是像素位置，观测有时效，动作执行前要通过权限与当前状态检查。重要操作走独立的确认卡片，不会自动批准。

- **桌面外壳（Rust + WebView2）**：窗口、托盘、全局快捷键、音频、标注层和悬浮条。
- **本地 brain（Python）**：经过 owner 验证的会话、语音识别、任务控制器与动作日志。
- **任务运行时**：固定版本 OpenCode 1.19.6（`--runtime-hook`，自动发现或通过 `AIVELA_OPENCODE_BIN` 指定），默认生产预设为 DeepSeek。

```mermaid
flowchart LR
    U["Aivie 悬浮条 + 设置<br/>WebView2"] --> S["桌面外壳 (Rust)<br/>托盘、快捷键、音频、标注、会话 worker"]
    S <-->|owner WebSocket + 媒体帧| B["本地 brain (Python)<br/>runtime hook、规划、安全、语音识别"]
    B <--> M["模型服务<br/>默认 DeepSeek，也可用其他或本地模型"]
    B --> O["OpenCode 1.19.6<br/>任务运行时"]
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

自包含便携版本可用 `clients/windows-app/packaging/` 里的脚本（`build-portable.py` / `build-portable.ps1`）生成。密钥保存在 Windows 凭据管理器里，只交给本机的 brain 子进程。

## 安全与数据

- 开始前由你选择范围：预览不会碰应用，应用内只作用于一个绑定的窗口，控制整台电脑需要单独授权。
- 保存、发送、删除、付款等重要步骤会等待明确的确认；确认不会自动批准。
- 任务条上一直有暂停和停止，连按两次 Esc 停止一切。已经提交给应用的操作可能已经生效，因此 Aivie 显示真实状态。
- 云模型可能收到你允许发送的文本、屏幕内容或音频。详见 [SECURITY.md](SECURITY.md) 与 [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md)。

## 文档

- [docs/v1.2-r1-report.md](docs/v1.2-r1-report.md) — V1.2-R1 开发与真机验收报告（E01–E16）
- [docs/aivela-product-redesign-v2.md](docs/aivela-product-redesign-v2.md) — v2 环境化输入条产品设计
- [docs/integration-contract-r1.md](docs/integration-contract-r1.md) — runtime hook、控制桥与协议契约
- [docs/freefall-base.md](docs/freefall-base.md) — 从 Freefall for Windows 引入的源码基线

## 开源与致谢

Aivela 以 **MIT** 许可证发布（见 [LICENSE](LICENSE)）。它演化自开源的 Freefall Windows 桌面智能体工作（[`jihanuo/freefall-windows`](https://github.com/jihanuo/freefall-windows)，MIT）及其上游 [`walidboulanouar/freefall`](https://github.com/walidboulanouar/freefall)（MIT）。感谢这些项目及贡献者。

**源码基线。** 本仓库通过一次保留上游完整历史的合并，引入了 `jihanuo/freefall-windows` 仓库 `main` 分支在提交 `b04696382cfbc68164f34131794c000589c437a7` 处的完整源码树。来源 SHA、全部冲突决策以及尚待完成的产品标识工作记录在 [docs/freefall-base.md](docs/freefall-base.md)，第三方声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

**非官方产品。** Aivela 是由自身贡献者独立维护的开源项目，与 Freefall 项目及其上游作者不存在隶属、认可或发布关系，仅代表其自身。
