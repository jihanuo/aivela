"""接线示例（只读参考）：主线如何调用 E 组观测工具与需要补齐的事件字段。

本文件不被产品代码导入，只展示：
  1. 主线所有权事件的事件模板（18 必填 + 红线/指标所需可选字段）；
  2. 主线调用本组工具的推荐入口（直接调用函数或子进程 CLI 均可）；
  3. 缺失埋点的最小需求（当前主线日志没有全量 P4.1 时序埋点，缺时间戳不可补造）。

执行 `python wiring_example.py` 仅打印模板 JSON，不写文件、不启动任务、不发送输入。
"""

from __future__ import annotations

import json
from pathlib import Path

try:  # 作为包导入时
    from . import schema as S
    from . import report as R
    from . import run as RUN
except ImportError:  # 直接作为脚本执行（cwd 为本目录）
    import schema as S  # type: ignore
    import report as R  # type: ignore
    import run as RUN  # type: ignore

# 主线独占的 P4.1 事件名（producer="MAIN"）；A–F 不得冒充。
MAINLINE_EVENTS = {
    "audio.onset": "真实样点 + 独立 VAD 起点（用 A 采样时基，不用 ASR 返回时间）",
    "speech.end": "真实样点 + 独立 VAD 终点（保留端点判断延迟）",
    "vad.end": "独立 VAD 边界（用于 stage.vad）",
    "word.rendered": "有效词渲染帧回执；可选 valid=true（屏幕实际绘制，不是 ASR partial）",
    "prefix.stable": "候选稳定",
    "target.resolved": "目标解析",
    "preview.presented": "预览呈现；可选 valid=true（纯动画/空候选/缓存不得标 valid）",
    "clause.confirmed": "独立子句确认（B 类）",
    "action.admitted": "动作准入；可选 authorized/write/business_key/action_id",
    "driver.begin": "驱动开始；可选 action_id/authorized/write/business_key/idempotent/keys_down/keys_up/buttons_down/buttons_up/release_only/kind",
    "revision.accepted": "改令新版本被接受（接管后允许新版本动作的依据）",
    "new_target.presented": "新目标呈现",
    "local.blocked": "本地冻结",
    "gateway.blocked": "Gateway 冻结",
    "writer.settled": "写入者结算",
    "resume.checked": "显式恢复开始",
    "frame.ready": "渲染帧就绪",
    "frame.sent": "渲染帧发出",
    "model.event": "模型事件",
    "cursor.presented": "光标呈现",
    "hotkey.begin": "唤醒热键按下（用于首帧延迟）",
    "ui.first_frame": "悬浮条首帧渲染回执（用于首帧延迟）",
    "volume.indicator": "本地音量指示可见（用于真实起声到指示）",
    "correction.onset": "纠正起声（用于两侧冻结延迟）",
    "correction.end": "纠正说完（用于新目标呈现延迟）",
    "network.offline": "断网时段开始（长稳报告）",
    "network.online": "断网时段结束（长稳报告）",
}

EVENT_BASE_FIELDS = list(S.REQUIRED_FIELDS)


def mainline_event_template(seq: int = 1, t_ns: int = 1_200_000_000, **optional) -> dict:
    """一个合法 P4.1 MAIN 事件模板；真实运行中缺上游标识保持 null，禁止推测绑定。"""
    event = {
        "schema": "p4.1",
        "producer": "MAIN",
        "run_id": "r-main-001",
        "session_id": "s01",
        "turn_id": "u01",
        "task_id": "t01",
        "attempt_id": "att-001",
        "revision": 0,
        "capture_epoch": 1,
        "display_epoch": None,
        "seq": seq,
        "event": "preview.presented",
        "clock_id": "host1",
        "t_ns": t_ns,
        "error_ns": 0,
        "level": "L1",
        "source": "synthetic",
        "result": "ok",
        "action_id": "act-001",
        "valid": True,
    }
    event.update(optional)
    return event


def summarize_via_api(manifest_path: str, event_paths: list[str], out_dir: str) -> int:
    """推荐接线方式 1：进程内调用（只读）。返回退出码 0/1/2/3。"""
    code, _payload = RUN.run_summarize(manifest_path, event_paths, out_dir)
    return code


def validate_via_api(manifest_path: str, event_paths: list[str]) -> int:
    code, _payload = RUN.run_validate(manifest_path, event_paths)
    return code


MAINLINE_NOTES = {
    "clock": "所有参与计时的 main 事件需提供 error_ns（同钟已校准可写 0）；跨钟须由 manifest calibrations 提供偏移/误差/有效区间。",
    "render": "word.rendered / preview.presented(valid) / ui.first_frame / volume.indicator 必须来自实际渲染/采样回执，不能由 partial.first 或计时器推测。",
    "redline": "driver.begin/action.admitted 需带 action_id、authorized、write、business_key、idempotent；释放只允许 release_only/keys_up/buttons_up，且仅释放 AI 自己按下的键鼠；Keys/buttons 状态通过 keys_down/buttons_down 可追踪。",
    "verify": "external.effect/verify.end 需带 action_id；verify.end 由 D 组独立回读提供 anchor_error_dip 与 misclick。",
    "in_flight": "接管前已派发的 driver.begin/action.admitted 由本组自动列提交/完成/复核证据，主线不要把它标成已撤销。",
    "null": "缺上游标识写 null，禁止推测绑定或拼接到最近任务；改令通过 manifest revision_map 显式映射旧新版本。",
    "missing": "当前 phase3-stream.json 只有两次 VAD 到回读时延，缺 speech.end/driver.begin/真实麦克风等字段不可补造；先补埋点再统计。",
}


if __name__ == "__main__":
    out = {
        "mainline_events": MAINLINE_EVENTS,
        "required_fields": EVENT_BASE_FIELDS,
        "example_event": mainline_event_template(),
        "notes": MAINLINE_NOTES,
        "api": {
            "validate": "run.run_validate(manifest_path, event_paths, compat=False, out_dir=None)",
            "summarize": "run.run_summarize(manifest_path, event_paths, out_dir)",
            "monitor": "run.run_monitor(manifest_path, out_dir, interval=60, minutes=120, self_test=False)",
        },
    }
    print(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True))