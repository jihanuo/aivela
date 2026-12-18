<p align="center"><img src="assets/icon-128.png" width="88" height="88" alt="Aivela 图标"></p>

# Aivela

**说话，它就点击。** Aivela 是一个开源的桌面语音与屏幕操作智能体：看懂你的屏幕，听懂你自然语言说的话，并在你的应用里完成任务 —— 支持任意模型，云端或本地皆可。

🌐 **官网：** <https://jihanuo.github.io/aivela/zh/> · [English](README.md)

## 这是什么

大多数 AI 工具等着你往聊天框里打字，而 Aivela 更像桌面伙伴：

- **看见**：屏幕画面与目标应用的无障碍树提供上下文
- **听见**：按住 `Ctrl+Alt+Space` 说话，或打开 Live 语音持续对话
- **执行**：在真实应用里点击、输入、滚动、拖拽 —— 可在后台不移动指针，或在 Drive 模式使用真实鼠标键盘
- **安全**：默认 Dry-run；风险操作弹出不会自批准的倒计时确认卡片；Private 模式只绑定一个应用并失败关闭；按两次 Esc 立即停止一切

界面是清新的薄荷绿→天蓝 **助手工作台**（不是聊天软件）：窄图标栏、命令栏、当前任务时间线、回答卡片、活动记录；History 与 Settings 为应用内页面，并支持深色主题。

## 状态

Aivela 是正在启动的新独立智能体产品，基于我们已经可用的开源 Windows 桌面智能体。品牌化、首个预览版本与最终仓库结构正在推进中。完整愿景、功能与路线图见 [官网](https://jihanuo.github.io/aivela/zh/)。

## 运行时：OpenCode 任务后端（开发中）

Aivela 正在 `src/aivela/runtime/opencode/` 下加入承载长时、多步任务的后端：它以实例级随机密码启动一个仅监听回环地址的 `opencode serve` 子进程，使用隔离的工作/配置/数据目录与环境变量白名单；通过固定版本 OpenCode **1.19.6** 的 `/api` 接口通信（已验证的契约见 `src/aivela/runtime/opencode/API_CONTRACT.md`）；并对外提供统一的任务接口 —— `submit`、`status`、`steer`、`interrupt`、`resume`、`events`：一个任务对应一个 OpenCode 会话，`submit` 在提示被受理后立即返回，`resume` 是本地适配器，先读取历史再决定是否继续。

该模块完全可离线测试（`tests/aivela/`，不联网、不操作桌面）：

```powershell
python -m pytest -q tests/aivela
```

如需针对真实的固定版本二进制运行那一条生命周期测试，请把 `AIVELA_OPENCODE_BIN` 指向它。该后端尚未接入桌面应用；原生 Planner 仍是默认。

## 开源与致谢

Aivela 以 **MIT** 许可证发布（见 [LICENSE](LICENSE)）。它演化自开源的 Freefall Windows 桌面智能体工作（[`jihanuo/freefall-windows`](https://github.com/jihanuo/freefall-windows)，MIT）及其上游 [`walidboulanouar/freefall`](https://github.com/walidboulanouar/freefall)（MIT）。感谢这些项目及贡献者。

**源码基线。** 本仓库通过一次保留上游完整历史的合并，引入了 `jihanuo/freefall-windows` 仓库 `main` 分支在提交 `b04696382cfbc68164f34131794c000589c437a7` 处的完整源码树。来源 SHA、全部冲突决策以及尚待完成的产品标识工作记录在 [docs/freefall-base.md](docs/freefall-base.md)，第三方声明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

**非官方产品。** Aivela 是由自身贡献者独立维护的开源项目，与 Freefall 项目及其上游作者不存在隶属、认可或发布关系，仅代表其自身。
