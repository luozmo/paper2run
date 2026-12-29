"""One research question owns a session. Keep its configuration measurements distinct."""
from collections import Counter
import json
from pathlib import Path

from . import findings


def select(state, keys, choices=None):
    if choices is None:
        choices = {}
    if not isinstance(choices, dict) or not choices.keys() <= set(keys):
        raise ValueError("请核对实验和配置的选择。")
    result = {}
    for key in keys:
        labels = state.get("experiment_notes", {}).get(key, {}).get("conditions", {})
        if not labels and key not in choices:
            continue
        ids = choices.get(key, list(labels))
        if not isinstance(ids, list) or not ids or not all(isinstance(k, str) and k in labels for k in ids):
            raise ValueError("每项实验至少选择一种有效配置。")
        result[key] = {k: labels[k] for k in labels if k in ids}
    return result


def next_round(row, count):
    done = Counter(r["condition"] for r in row["runs"])
    index = min(done[c] for c in row["conditions"])
    pending = {k: v for k, v in row["conditions"].items() if done[k] == index and index < count}
    return index, pending


def requested(action, pending):
    keys = action.get("conditions", list(pending))
    if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k in pending for k in keys):
        raise ValueError("run.conditions 只能列出本轮 pending 中尚未测量的配置编号。")
    if len(keys) != len(set(keys)):
        raise ValueError("同一个配置在一轮内只能列一次。")
    return keys


def points(result, keys, index, seed):
    """Only accept explicit, attributable evidence. A single file can support multiple conditions."""
    files = findings.files(result)
    manifest = next((f for f in files if f["name"] == "measurements.json"), None)
    records = []
    if manifest:
        files.remove(manifest)
        if (Path(result.output_dir) / manifest["name"]).stat().st_size > 2 * 1024**2:
            raise ValueError("measurements.json 过大，请只保留配置和测量摘要。")
        records = json.loads((Path(result.output_dir) / manifest["name"]).read_bytes())
        if not isinstance(records, list):
            raise ValueError("measurements.json 必须为列表。")
    grouped = {k: {} for k in keys}
    associated = {k: set() for k in keys}
    names = {f["name"] for f in files}
    for entry in records:
        if not isinstance(entry, dict):
            raise ValueError("每条配置测量应为对象。")
        key = entry.get("condition", keys[0] if len(keys) == 1 else None)
        if not isinstance(key, str) or key not in grouped:
            raise ValueError("每条测量必须注明本次 run 中的 condition 编号。")
        refs = entry.get("files", [])
        if not isinstance(refs, list) or not all(isinstance(n, str) for n in refs):
            raise ValueError("files 应为输出附件名称列表。")
        associated[key].update(names.intersection(refs))
        if refs and "value" not in entry:
            continue
        name, value, unit = entry.get("name"), entry.get("value"), entry.get("unit") or ""
        if (not isinstance(name, str) or not name.strip() or len(name) > 240
                or not isinstance(unit, str) or len(unit) > 40
                or type(value) not in (float, int) or not -1e308 < value < 1e308):
            raise ValueError("配置测量需要名称、有限数值和可选的单位。")
        if name in grouped[key]:
            raise ValueError(f"{key} 的同一指标出现多次，请为不同指标提供不同名称。")
        grouped[key][name] = dict(name=name, value=value, unit=unit, derived=True)
    covered = set().union(*associated.values())
    complete = []
    for key in keys:
        if not grouped[key] and not associated[key]:
            continue
        outputs = [f for f in files if f["name"] in associated[key]
                   or (not complete and f["name"] not in covered)]
        complete.append(findings.record(
            [], outputs, extra=list(grouped[key].values()), condition=key,
            repetition=index+1, seed=seed, run=Path(result.log_path).parent.name,
        ))
    return complete
