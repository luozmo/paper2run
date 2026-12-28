"""Studio-only reader notes in the existing planning call and safe display fields."""

import json
import re
from functools import wraps
from app.dsh_agent import extract_json_object

INSTRUCTIONS = """
工作台增加一项输出约定。把原本严格符合上述结构的计划放在 plan 内，另附 reader_notes。
逐表检查正文、附录和脚注，纳入作者实际执行的实验和不同划分，不把引用的他人结果当成本论文实验。每项 reader_notes 还需提供 repetitions 对象。
字段 count 为该实验报告的独立运行次数，未知填 null。aggregate 取 mean、median、max、min、single。spread 仅明确时填 sample 或 population，其他填 null。internal 仅在作者命令本身执行完整重复并输出汇总时为 true。
核对仓库脚本的真实参数，seed_flag 填可用的随机种子长选项或 null，seeds 只填论文明确指定的整数序列。不要把训练轮次或交叉验证折数当重复次数。不同表格分别取证。
只返回一个 JSON 对象，格式为 {"plan": {...}, "reader_notes": {"候选编号": {"task":"一句话描述具体任务","difference":"与相邻实验的区别及选择理由","meaning":"论文指标的含义和本次应看什么"}}}。
按 candidate_id 一一对应。没有候选时用 default。读者是没有读过论文、不了解这个领域的大学生。
task 说清对象、已知线索和要判断什么。difference 说明研究者想验证什么、哪个条件改变了、什么时候值得选这一项。
meaning 解释论文中的指标怎样读，区分论文成绩和本次尚未测量的结果。数值由页面从计划填入，说明中无需重复。
反例 “根据输入预测类别，与真实标签比较”。正例 “根据影评的用词，判断观众喜欢还是不喜欢这部电影”。
如果研究比较了两组，说明哪一组去掉了哪些信息，以及比较能回答什么问题。
普通准确率 85% 表示每百条约分对 85 条。F1 衡量找得准和找得全的平衡，不能这样换算。
示例仅供写作参考。每项只使用本论文和仓库中有依据的事实；缺少信息就留空。不要复制原文、数字串、参数、代码、路径、字段、依赖或内部评分。
同时在计划中准确写明数据集名称、版本、划分、格式和必要文件。没有证据表明需要人工提供时不要推定为本地文件。不能猜测网址、许可或已下载状态。
"""

_INTERNAL = re.compile(
    r"(?i)(?:https?://|[a-z]:\\|[\\/]|\b(?:python|pip install|dockerfile|import|def|class|from|return|print|chmod|bash|sudo|requirements|torch|numpy|pandas|json|dataset_plan|candidate_id|evidence|source_url|paper_value|requires_human_approval|command|script|raw_text)\b|[{}<>;=\x60]|--|\w+_\w+|\.(?:py|txt|csv|sh|yaml|toml)\b|(?:\d+\.?\d*\s+){3,}|[A-Z]{3,}_[A-Z]+)"
)


def plain(value, limit=220):
    if not isinstance(value, str) or len(value) > limit or _INTERNAL.search(value):
        return ""
    return " ".join(value.split())


def location(evidence):
    for item in evidence or []:
        text = item.get("locator") or ""
        match = re.search(r"(?i)(?:table|表|figure|图)\s*\d{1,3}[a-z]?\b", text)
        if match:
            return match[0]
        if type(item.get("page")) is int and 0 < item["page"] < 10000:
            return f"第 {item['page']} 页"
    return ""


def planning(agent, **kwargs):
    """Wrap only this agent's planning transport. Shared CLI schema stays strict."""
    runner = getattr(agent, "_runner", None)
    notes = {}
    if runner is None:
        return agent.plan_reproduction(**kwargs), notes

    @wraps(runner)
    def send(prompt, workspace, session):
        response = runner(prompt + INSTRUCTIONS, workspace, session)
        result = extract_json_object(response)
        if isinstance(result.get("plan"), dict):
            if isinstance(result.get("reader_notes"), dict):
                notes.update(result["reader_notes"])
            return json.dumps(result["plan"], ensure_ascii=False)
        return response

    agent._runner = send
    try:
        plan = agent.plan_reproduction(**kwargs)
    finally:
        agent._runner = runner
    return plan, notes


def descriptions(plan, notes):
    rows = {}
    seen = set()
    for item in plan.experiment_candidates or [plan]:
        key = getattr(item, "candidate_id", "default")
        raw = notes.get(key, {})
        if not isinstance(raw, dict):
            raw = {}
        line = {}
        if isinstance(raw.get("repetitions"), dict):
            from .queueing import protocol
            rule = protocol(item.model_dump(mode="json"), raw["repetitions"])
            if not rule["known"]:
                rule["count"] = None
            line["repetitions"] = rule
        for field in ("task", "difference", "meaning"):
            text = plain(raw.get(field))
            if (
                not text
                or text in seen
                or re.search(
                    r"根据输入预测类别|与真实标签比较|比较不同配置的效果|实验效果|每百条|每\s*100\s*条|\d+(?:\.\d+)?%|已达到|已复现",
                    text,
                )
            ):
                continue
            if field == "task" and (len(text) < 10 or text == item.experiment_name):
                continue
            seen.add(text)
            line[field] = text
        line["location"] = location(
            [e.model_dump(mode="json") for m in item.targets for e in m.evidence]
        )
        if not line.get("task"):
            reason = plain(
                getattr(item, "recommendation_reason", None) or plan.selection_reason
            )
            if (
                reason not in seen
                and len(reason) > 12
                and re.search(r"判断|预测|测量|比较|识别|生成|检测|分辨|估计", reason)
            ):
                line["task"] = reason
                seen.add(reason)
        if item.metric and re.fullmatch(r"(?i)accuracy|acc|准确率", item.metric.name):
            value = item.metric.paper_value
            if 0 <= value <= 1 and item.metric.unit != "%":
                value *= 100
            if 0 <= value <= 100:
                line["meaning"] = (
                    f"按普通准确率计算，论文中每 100 个样本约有 {value:.1f} 个判断正确。运行后看同一划分的准确率。"
                )
        rows[key] = line
    return rows


def display(state):
    """A reader view, never the checkpoint or the raw model response."""

    def pick(obj, keys):
        return {k: obj[k] for k in keys.split() if k in obj}

    def facts(obj):
        item = pick(obj, "candidate_id selected_experiment_id tolerance_relative")
        for key in ("experiment_name", "dataset"):
            item[key] = plain(obj.get(key))
        metrics = ([obj["metric"]] if obj.get("metric") else []) + obj.get("metrics", [])
        item["metrics"] = [target(m) for m in metrics]
        item["metric"] = item["metrics"][0] if metrics else {}
        item["expected_outputs"] = [plain(s) for s in obj.get("expected_outputs", [])]
        return item

    def target(obj):
        info = pick(obj, "paper_value")
        info["name"] = plain(obj.get("name"), 80)
        info["unit"] = plain(obj.get("unit"), 20)
        info["paper_value_text"] = str(obj.get("paper_value", ""))
        info["evidence"] = [{"locator": location(obj.get("evidence"))}]
        return info

    def observation(obj):
        return {
            "name": plain(obj.get("name")),
            "value": obj.get("value"),
            "unit": plain(obj.get("unit"), 20),
            "training_value": bool(
                re.search("train|训练", obj.get("raw_text") or "", re.I)
            ),
        }

    view = pick(
        state,
        "id run_id model_calls remote_pending created updated status version source checkpoint pages has_cover revision trial sample analysis restored blocker repository commit reference recovery series display_order cached execution_failure",
    )
    view["paused_reason"] = plain(state.get("paused_reason"))
    view["can_continue"] = bool(state.get("can_continue"))
    view["service_label"] = str(state.get("service_label") or "")[:140]
    view["prompt"] = None
    view["title"] = plain(state.get("title"), 320) or "论文任务"
    view["stage"] = plain(state.get("stage")) or "任务进度"
    view["error"] = plain(state.get("error"), 300) or (
        "本次操作未完成，请查看进度并重新核对。" if state.get("error") else ""
    )
    if state.get("recovery"):
        view["error"] = state["recovery"]["message"]
    view["diagnosis"] = plain(state.get("diagnosis"), 350)
    view["repo_warning"] = plain(state.get("repo_warning"))
    view["checkout"] = pick(state.get("checkout") or {}, "project revision kind")
    view["build_progress"] = pick(
        state.get("build_progress") or {}, "base builds calls reads reused facts"
    )
    view["events"] = [
        {**pick(e, "at stage"), "text": plain(e.get("text"), 240) or "已记录本次进度。"}
        for e in state.get("events", [])
    ]
    if state.get("prompt"):
        p = state["prompt"]
        view["prompt"] = {
            **pick(p, "id kind actions options"),
            "text": (
                p["text"] if p.get("kind") == "consent" else plain(p.get("text"), 420)
            )
            or "请核对当前操作，确认后继续。",
        }
    if state.get("candidates"):
        view["candidates"] = [pick(c, "url") for c in state["candidates"]]
        view["candidate_links"] = {
            url: pick(v, "page role origin")
            for url, v in state.get("candidate_links", {}).items()
        }
    if state.get("launches"):
        view["launches"] = [
            {
                "index": c["index"],
                "name": plain(c["args"][1].split("/")[-1].removesuffix(".py"))
                if len(c["args"]) > 1
                else "",
            }
            for c in state["launches"]
        ]
    if plan := state.get("plan"):
        view["plan"] = facts(plan)
        view["plan"]["experiment_candidates"] = [
            facts(c) for c in plan.get("experiment_candidates", [])
        ]
        view["experiment_notes"] = {}
        for key, entry in (state.get("experiment_notes") or {}).items():
            note = {
                k: plain(entry.get(k))
                for k in (
                    "group",
                    "task",
                    "difference",
                    "meaning",
                    "metric_help",
                    "location",
                )
            }
            note["data"] = {"label": plain(entry.get("data", {}).get("label"))}
            view["experiment_notes"][key] = note
    if ex := state.get("execution"):
        view["execution"] = pick(ex, "runner device timeout_seconds")
        view["execution"]["has_experiment"] = bool(ex.get("command"))
        check = ex.get("data_check") or {}
        view["execution"]["data_check"] = pick(
            check,
            "state admission usage ready count missing_count can_upload files filename license version rows publisher",
        )
        view["execution"]["data_check"].update(
            label=plain(check.get("label")), name=plain(check.get("name"))
        )
        if re.fullmatch(
            r"https://(?:github\.com|archive\.ics\.uci\.edu|physionet\.org|kaggle\.com|zenodo\.org|openml\.org|huggingface\.co|doi\.org)/[\w./+%-]+",
            check.get("source") or "",
        ):
            view["execution"]["data_check"]["source"] = check["source"]
    if state.get("provided_data"):
        view["provided_data"] = True
    if result := state.get("result"):
        output = pick(result, "status")
        output["experiment_name"] = plain(result.get("experiment_name"))
        output["stages"] = [
            pick(row, "stage status") for row in result.get("stages", [])
        ]
        output["observations"] = [
            observation(o) for o in result.get("observations", [])
        ]
        if run := result.get("experiment_run"):
            output["experiment_run"] = pick(run, "status exit_code duration_seconds")
        if verdict := result.get("verdict"):
            output["verdict"] = pick(verdict, "status")
            output["verdict"]["comparisons"] = [
                {
                    **pick(c, "status relative_error"),
                    "target": target(c.get("target") or {}),
                    "observation": observation(c["observation"])
                    if c.get("observation")
                    else None,
                }
                for c in verdict.get("comparisons", [])
            ]
        view["result"] = output
        trial = (state.get("investigation") or {}).get("observed", {}).get("trial", {})
        view["measurements"] = [observation(o) for o in trial.get("measurements", [])]
    if state.get("ndp_check"):
        view["ndp_check"] = pick(state["ndp_check"], "mse epochs")
    return view
