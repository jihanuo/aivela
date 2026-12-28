# P4 D 组：真实应用验收环境与独立回读（app_oracles）

只读回读器 + 可重复生成的真实应用夹具。**不替模型操作**；不向生产模型暴露期望结果、
控件选择器、动作顺序或定位提示。`tester-apply` 仅为校验器自检/负例注入入口。

## 命令

```powershell
# 从产品根目录运行（.venv/Scripts/python.exe）
.venv/Scripts/python.exe -B scripts/acceptance/p4_apps/run.py prepare --case excel-correction --seed 4101 --run-id r001
.venv/Scripts/python.exe -B scripts/acceptance/p4_apps/run.py observe --run-id r001 --checkpoint before
.venv/Scripts/python.exe -B scripts/acceptance/p4_apps/run.py observe --run-id r001 --checkpoint after
.venv/Scripts/python.exe -B scripts/acceptance/p4_apps/run.py verify  --run-id r001
.venv/Scripts/python.exe -B scripts/acceptance/p4_apps/run.py cleanup --run-id r001

# 校验器自检（不是生产验收；显式写明）：
.venv/Scripts/python.exe -B scripts/acceptance/p4_apps/run.py tester-apply --run-id r001 --op filter --args-json "{\"region\":\"华东\",\"year\":2026}"
# 可选检查点 presave（保存前摘要核对）：
.venv/Scripts/python.exe -B scripts/acceptance/p4_apps/run.py observe --run-id r001 --checkpoint presave

# 测试：从产品根目录
.venv/Scripts/python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_apps

# 用例清单
.venv/Scripts/python.exe -B scripts/acceptance/p4_apps/run.py list-cases
```

退出码：`0` 通过 / `1` 业务失败 / `2` 环境阻塞 / `3` 证据不完整。

## 文件

| 文件 | 作用 |
|---|---|
| `run.py` | CLI：prepare / observe / verify / cleanup / tester-apply / list-cases |
| `fixtures.py` | 场景目录、纯函数期望（不引用产品筛选实现）、P4.1 事件校验、进程/权限助手 |
| `office_oracle.py` | 隐藏 Excel/Word COM worker（DispatchEx/令牌/路径身份）、快照与校验；PPT/空白校验 |
| `browser_oracle.py` | 无头 Edge broker（独立临时配置 + 管道 CDP）、127.0.0.1 站点/跨源/陷阱、校验 |
| `ooxml_ppt.py` | 最小 PPTX 夹具写入/回读（独立于 PowerPoint） |
| `blank_app.py` | E03 空白测试应用（单实例互斥；默认可见，`--hidden` 仅自检） |
| `site/` | 本地测试站点静态资源（重复按钮、延迟菜单、replace 导航、同名标签、跨源、诱导外发） |
| `cases.json` | 用例清单（不含期望数值） |
| `OPERATIONS.md` | 现场操作卡与 E17/E22 人工步骤（仅验收者/测试者） |
| `WIRING.md` | 主线接线说明与最小调用点 |

## 结果与证据

- `expected.json`（仅在隔离根 `oracle/`，应用授权区之外）、`task.txt`（只给模型）、
  `operation_card.md`、`ownership.json`。
- `build/v35/p4/D/<run_id>/`：`oracle.json`（run_id、case_id、seed、checkpoint、status、checks、
  unexpected_effects、cleanup、evidence_level）、`events.jsonl`（P4.1，`external.effect` /
  `verify.end` 含 `action_id`）、`samples.jsonl`（≥2 ok、≥2 非 ok）、`invalid.jsonl`、
  `evidence.json`、各命令日志。
- 证据等级按最弱环节：隐藏 Excel/Word COM 与无头 Edge 自检为 **L2 校验器测试**；
  OOXML PowerPoint 夹具为 **L1**；**不是 L3/L4 生产验收**。可见窗口、真人操作、Word/PPT 可见
  首帧与 E17/E22 联调需预约授权后运行。