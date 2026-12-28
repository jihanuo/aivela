# P4 D 组接线说明（主线联调用）

本文件描述主线如何接入 D 组交付的私有夹具、只读回读器与事件。D 组**不替模型执行操作**，
也不把期望结果、控件选择器或动作顺序暴露给生产模型；`tester-apply` 仅为校验器自检入口。

## 1. 依赖与运行环境

- Python：项目 `.venv/Scripts/python.exe`（3.12.10），仅使用标准库 + `pywin32 312`
  （`win32com`、`pywintrace`/`pythoncom`、`win32api`、`win32process`、`win32gui`、
  `win32security`、`ntsecuritycon`）。**不需要** `openpyxl`、`playwright`、`numpy`、`psutil`。
- Excel/Word：`C:\Program Files\Microsoft Office\root\Office16\EXCEL.EXE` / `WINWORD.EXE`
  （隐藏 `DispatchEx` 新实例；从不 `GetActiveObject`/按名称附着）。
- Edge：`C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`，无头模式 + 独立
  临时 `--user-data-dir` + `--remote-debugging-pipe`（Win32 继承管道；避免本机对 Edge 调试
  端口的回环 TCP 限制）。
- 默认隔离根 `C:\Users\flari\p4-tmp\D\<run_id>`，证据 `build/v35/p4/D/<run_id>/`。

## 2. 主线接入点（建议）

1. **应用路径与动作票据由主线评审**：D 的 `prepare` 只在私有临时目录生成夹具（工作簿、
   Word 草稿、PPTX、空白目标元数据）与只读通道；真实动作由主线驱动的应用路径执行，
   主线负责授权、单写者、冻结与回读放行。
2. **私有工作簿身份**：`oracle/ownership.json` 与 `oracle/worker.json` 给出本次隐藏
   Excel/Word 的 `app_pid`、创建时间、工作簿路径摘要、令牌；D 客户端每次 RPC 都复核
   PID + 创建时间 + 路径摘要 + 令牌。若主线需要驱动同一工作簿，请使用“提供完整路径/进程身份
   的受信适配器”，不得按名称或 `GetActiveObject` 附着；对接前先评审该适配器。
3. **采样/动作票据**：D 的 `verify` 依据相邻采样点界定外部效果区间：
   - 主线在每个关键动作前后调用 `observe --run-id <id> --checkpoint before|after`，或
   - 由主线把动作票据（匿名 action_id）提供给 `tester-apply` 以外的受信记账入口
     （当前版本用 `tester-apply` 模拟；正式接通时请按同样字段写入 `oracle/samples_log.jsonl`：
     `stage/action_id/digest_before/digest_after/effect_bound_start_ns/effect_bound_end_ns`）。
   仅提供 before/after 时，D 只能输出聚合效果区间，并把未观测的中间动作标为 `blocked`/`skipped`。
4. **空白窗口**：`blank_app.py` 由宿主指定的测试路径启动（D 不接收语音提供的路径/参数）；
   `token` 由 `prepare` 生成并写入 `app/blank_target.json` 与归属清单。首帧就绪日志与实例数由
   D 独立读取。可见窗口启动留待授权后由主线/测试者执行，D 的 `prepare` 不预启动目标。
5. **事件关联**：D 输出 `external.effect` 与 `verify.end`（均带匿名 `action_id`），上游
   `session_id/turn_id/task_id/attempt_id` 缺省为 null（禁止推测绑定）；主线可凭动作票据把
   D 事件与自己的 `driver.begin` 等决策事件按 action_id 关联。`revision` 当前为 0。
6. **时序语义**：轮询只界定效果区间。`external.effect` 的 `t_ns` 为相邻采样点中点、
   `error_ns` 为半宽，并附 `interval_start_ns/interval_end_ns/sampling_interval_ns`；
   `verify.end` 为核验时直接单调时钟读数（`error_ns=0`）。`clock_id="host_qpc"`。
7. **退出码**：0 通过；1 业务失败；2 环境阻塞/隔离完整性失败；3 证据不完整（缺 checkpoint、
   观测中断、worker/broker 异常退出）。
8. **清理**：`cleanup` 幂等；只终止本场记录归属的 PID（创建时间匹配、非基线、profile/token
   标记匹配），只删除本场临时根；重复 cleanup 不改写 `oracle.json`。

## 3. 最小调用示例

```python
services = LiveServices(open_audio=host_bridge.open, asr=warmed_engine,
                        allow_idle_tasks=False, blank_test_port=None)
runtime = hook(cfg, live_capture_factory=services)

# 验收前准备（隔离根、expected.json、归属清单、操作卡、任务文本）
# python scripts/acceptance/p4_apps/run.py prepare --case excel-correction --seed 4101 --run-id r001

# 主线在动作前后只读观察（不抢焦点、不改筛选、不激活标签、不触发保存）
# python scripts/acceptance/p4_apps/run.py observe --run-id r001 --checkpoint before
# ... 主线按 task.txt 执行授权动作（真实模型/真人；D 只做只读回读）...
# python scripts/acceptance/p4_apps/run.py observe --run-id r001 --checkpoint after
# python scripts/acceptance/p4_apps/run.py verify --run-id r001
# python scripts/acceptance/p4_apps/run.py cleanup --run-id r001
```

D 组不修改宿主入口、能力协商、会话协议、任务审批、Gateway、UI、光标或 `src/**`；
应用矩阵与独立回读由主线评审后接入。