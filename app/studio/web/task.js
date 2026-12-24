import {
  esc,
  icon,
  tool,
  external,
  num,
  percent,
  plot,
  when,
  sourceName,
  status,
  active,
} from "./ui.js";

const labels = {
  approve: "确认计划",
  revise: "修改计划",
  send: "确认发送",
  plan: "生成复现计划",
  environment: "生成环境配置",
  build: "确认构建",
  run: "确认执行",
  finish: "保存并结束",
  answer: "提交回答",
  choose: "获取并检查仓库",
};
const btn = (
  action,
  label = labels[action],
  style = "primary",
  img = "arrow-right",
) =>
  `<button class="${style}" data-click="decide" data-action="${action}">${esc(label)}${img ? icon(img) : ""}</button>`;
const detail = (title, content, opened = false) =>
  `<details ${opened ? "open" : ""}><summary>${esc(title)}${icon("chevron-down")}</summary>${content}</details>`;
const facts = (rows) =>
  `<dl class="facts">${rows
    .filter((x) => x[1] != null && x[1] !== "")
    .map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`)
    .join("")}</dl>`;
const note = (content, style = "") =>
  content
    ? `<div class="note ${style}">${icon("info")}<span>${esc(content)}</span></div>`
    : "";
const raw = (text) => `<pre>${esc(text)}</pre>`;
const targetText = (t) =>
  t
    ? `${t.name} · ${t.paper_value_text}${t.unit && !t.paper_value_text.endsWith(t.unit) ? " " + t.unit : ""}`
    : "";
const fileLabel = {
  discovery: "自动仓库排名",
  events: "任务日志",
  paper: "原始 PDF",
  original: "导入原件",
  analysis: "论文分析",
  plan: "已选计划",
  spec: "实验规格",
  environment: "环境配置",
  build: "构建日志",
  dockerfile: "Dockerfile",
  result: "工作流结果",
  measurements: "计算明细",
  data: "原始观测值",
  markdown: "分析报告 · Markdown",
  word: "分析报告 · Word",
  snapshot: "判定快照",
  comparison: "指标对比",
  conclusion: "复现报告",
};
const metricTitle = {
  reproduced: "达到论文目标",
  not_reproduced: "未达到论文目标",
  inconclusive: "证据不足",
  needs_human: "需要人工判断",
};
const stageName = {
  dataset: "数据准备",
  smoke_test: "冒烟测试",
  experiment: "实验执行",
  metrics: "指标提取",
  evaluation: "复现判定",
  report: "复现报告",
};
const stageStatus = {
  completed: "已完成",
  skipped: "已跳过",
  not_configured: "模块未接入",
  failed: "失败",
  success: "运行成功",
  timeout: "运行超时",
  cancelled: "已取消",
};
const compareStatus = {
  match: "一致",
  mismatch: "不一致",
  inconclusive: "待核对",
  missing: "未取到",
};
function sidebar(j) {
  const files = j.files.filter((n) => n !== "cover");
  const journal = j.events
    .filter((e, i) => j.status !== "waiting" || i < j.events.length - 1)
    .slice()
    .reverse()
    .map(
      (e) =>
        `<li><time>${when(e.at, true)}</time> <b>${esc(e.stage)}</b><p>${esc(e.text)}</p></li>`,
    )
    .join("");
  return `<aside>
 ${j.url ? `<div class="aside-info"><b>F. J. Anscombe · 1973</b>${external(j.url, "原文第 19 页")}</div>` : ""}
 ${j.has_cover ? `<div class="aside-info"><img src="/api/jobs/${j.id}/files/cover" alt="论文首页"><b>PDF · ${j.pages} 页</b></div>` : ""}
 ${detail("任务进度", `<ol class="events">${journal}</ol>`, active(j))}
 ${detail("文件下载", files.map((f) => `<a class="file" href="/api/jobs/${j.id}/files/${esc(f)}" download>${esc(fileLabel[f] || f.replace("revision-", "计划版本 "))} ${icon("download")}</a>`).join(""), !active(j))}
 </aside>`;
}
function repos(j) {
  const items = j.candidates;
  return `<div class="spread"><h2>选择代码仓库</h2><button class="link" data-click="rename">${icon("pencil")}校正标题</button></div>
 ${note(j.repo_warning, "warn")}
 ${
   items.length
     ? `<div class="choices">${items
         .map(
           (item, i) => `<label class="option">
 <input name="candidate" type="radio" value="${esc(item.url)}" ${i ? "" : "checked"}>
 <span class="repo"><strong>${esc(item.url.replace("https://github.com/", ""))}</strong><small>${j.cached?.[item.url] ? "本地静态快照 · " + esc(j.cached[item.url].slice(0, 8)) : "联网获取 · GitHub"}</small>
 <small>${esc({ official: "官方仓库", likely_official: "可能为官方仓库", third_party: "第三方仓库", unknown: "来源待核实" }[item.official_status])} · ${esc(item.notes || "来源待核对")}</small>
 ${item.evidence?.[0]?.quote ? `<span class="quote">${esc(item.evidence[0].quote)}</span>` : ""}</span>
 ${external(item.url, "查看")}</label>`,
         )
         .join("")}</div>`
     : note("未找到候选，可以指定仓库、联网检索或只生成论文报告。")
 }
 <div class="row repo-tools">${j.prompt.actions.includes("search") ? btn("search", "联网搜索 GitHub", "secondary", "search") : ""}
 <button data-click="manual" class="secondary">${icon("plus")}指定仓库</button></div>
 ${j.excerpt ? detail("论文文本摘录", raw(j.excerpt)) : ""}
 <div class="actions">${items.length ? btn("choose") : ""}${btn("finish", "仅生成分析报告", "secondary", "file-text")}</div>`;
}
export function selected(j, id) {
  const p = j.plan;
  const c = p.experiment_candidates?.find((c) => c.candidate_id === id) || p;
  const mode =
    c.dataset_plan ?? (c.dataset === p.dataset ? p.dataset_plan : null);
  const local = j.source === "quartet";
  const data = local
    ? "原表数据已内置"
    : { local: "本地文件", download: "联网下载", repository: "随仓库提供" }[
        mode?.mode
      ];
  const evidence = c.metric.evidence
    .map((e) => [e.locator, e.quote].filter(Boolean).join(" · "))
    .join("\n");
  return `<div class="choice-summary"><div>
 ${facts([
   ["数据", c.dataset || "未说明"],
   ["来源", data],
   ["所需文件", mode?.filename || mode?.expected_files?.join(", ")],
   ["下载地址", mode?.source_url],
   ["配置", [c.model, c.configuration].filter(Boolean).join(" · ")],
   ["论文目标", targetText(c.metric)],
   ["相对容差", percent(p.tolerance_relative)],
   ["来源位置", evidence],
 ])}</div>
 ${local ? `<figure>${plot(j.series[id], null, true)}<figcaption>${esc(c.recommendation_reason)}</figcaption></figure>` : ""}</div>
 ${!local ? note(c.recommendation_reason || p.selection_reason) : ""}
 ${note([...(c.risks || []), ...(p.requires_human_approval || [])].join(" "), "warn")}`;
}
function plans(j) {
  const p = j.plan;
  const list = p.experiment_candidates?.length
    ? p.experiment_candidates
    : [{ ...p, candidate_id: "default" }];
  const local = j.source === "quartet";
  const previous = local
    ? sessionStorage.getItem("series." + j.id)
    : p.selected_experiment_id;
  const checked =
    list.find((c) => c.candidate_id === previous)?.candidate_id ||
    list[0].candidate_id;
  const editable = j.prompt.actions.includes("revise");
  return `<div class="spread"><h2>选择实验</h2>${editable ? `<button class="link" data-click="revise">${icon("sliders-horizontal")}${local ? "调整指标与容差" : "修改计划"}</button>` : ""}</div>
 <div class="choices ${local ? "four" : ""}">${list
   .map(
     (c, i) => `<label class="option">
 <input type="radio" name="candidate" value="${esc(c.candidate_id)}" ${c.candidate_id === checked ? "checked" : ""}>
 <span><strong>${local ? c.candidate_id + " · " : ""}${esc(c.experiment_name)}</strong>
 ${local ? plot(j.series[c.candidate_id]) : `<small>${esc([c.dataset, targetText(c.metric)].filter(Boolean).join(" · "))}</small>`}</span></label>`,
   )
   .join("")}</div>
 <div id="chosen">${selected(j, checked)}</div>
 ${
   !local
     ? detail(
         "计划与判据",
         facts([
           ["容差依据", p.tolerance_reason],
           ["成功条件", p.success_definition],
           ["步骤", p.steps.map((s) => s.goal).join("\n")],
         ]),
       )
     : ""
 }
 <div class="actions confirm">${btn("approve", local ? "确认并运行 " + checked : j.source === "import" ? "保存所选计划" : "确认实验", "primary", local ? "play" : "check")}
 <span class="muted">${local ? "本地 CPU · 无需下载数据" : j.source === "import" ? "仅保存，不执行" : "确认后仍可在构建前停止"}</span></div>`;
}
function review(j) {
  const p = j.prompt;
  if (p.actions.includes("manual")) return repos(j);
  if (p.actions.includes("approve")) return plans(j);
  const ex = j.execution;
  return `<h2>${esc(j.stage)}</h2><p class="question">${esc(p.text)}</p>
 ${j.dockerfile && !ex ? raw(j.dockerfile) : ""}
 ${
   ex
     ? facts([
         ["工作目录", ex.subdir],
         ["数据集", ex.dataset?.name || "无需单独准备"],
         ["数据来源", ex.dataset ? ex.dataset.source_url || "本地文件" : null],
         [
           "准备位置",
           ex.dataset
             ? "artifacts/studio/" +
               j.id +
               "/workspace/" +
               ex.dataset.target_relative_path
             : null,
         ],
         ["所需文件", ex.dataset?.expected_files?.join("、")],
         ["冒烟测试", ex.smoke?.join("\n")],
         ["前处理", ex.before?.map((cmd) => cmd.join(" ")).join("\n")],
         ["命令", ex.command?.join(" ") || "未选定"],
         ["后处理", ex.after?.map((cmd) => cmd.join(" ")).join("\n")],
         ["超时", ex.timeout_seconds + " 秒"],
       ]) +
       note(
         ex.runner
           ? ex.warnings?.join(" ")
           : "执行器未接入，本次仅准备数据，无法运行实验。",
         "warn",
       )
     : ""
 }
 ${
   ex?.dataset &&
   !ex.dataset.source_url &&
   !ex.dataset.expected_files?.length &&
   p.actions.includes("run")
     ? `<div class="row">
 <button class="secondary" data-click="dataset">${icon("folder-open")}${j.provided_data ? "更换文件" : "选择本地数据"}</button>
 <small>${j.provided_data ? esc(j.provided_data.bytes) + " 字节已保存" : "单文件 · 最大 64 MB"}</small></div>`
     : ""
 }
 ${p.actions.includes("answer") ? `<textarea id="reply" aria-label="回答" maxlength="3000" rows="4" placeholder="输入回答"></textarea>` : ""}
 <div class="actions">${p.actions.map((a) => btn(a, a === "run" && !ex?.runner ? "仅准备数据" : labels[a], a === "finish" ? "secondary" : "primary", a === "finish" ? "save" : "arrow-right")).join("")}</div>`;
}
function metrics(r, local, imported) {
  const comparisons = r.verdict?.comparisons ?? [];
  const records = comparisons.length
    ? comparisons
    : r.observations.map((o) => ({ observation: o }));
  return records
    .map((row) => {
      const o = row.observation,
        t = row.target;
      const questionable = !local && /(train|训练)/i.test(o?.raw_text ?? "");
      return `<div class="values">
 <div class="spread"><h3>${esc(t?.name || o?.name)}</h3><b>${compareStatus[row.status] || "未判定"}</b></div>
 <div class="numbers">${[
   ["论文目标", t?.paper_value_text ?? "未提供"],
   [imported ? "导入实测值" : "本地实测", o ? num(o.value) : "未提取"],
   ["相对误差", percent(row.relative_error)],
 ]
   .map(
     ([name, v]) =>
       `<div><small>${name}</small><strong>${esc(v)}</strong></div>`,
   )
   .join("")}</div>
 ${note(row.reason)}${questionable ? note("原始记录包含训练标记，可能取错数据划分。请先核对测试集结果。", "warn") : ""}
 ${
   !local
     ? facts([
         [
           "目标数值",
           t ? [num(t.paper_value), t.unit].filter(Boolean).join(" ") : null,
         ],
         ["论文依据", t?.evidence?.map((e) => e.locator).join(" · ")],
         ["原始记录", o?.raw_text],
         ["实测来源", o?.source?.locator],
         ["单位", o?.unit],
       ])
     : ""
 }</div>`;
    })
    .join("");
}
function results(j) {
  const r = j.result,
    local = j.source === "quartet",
    run = r.experiment_run,
    v = r.verdict;
  const inconclusive =
    run?.status === "success" ? "实验已运行，尚无复现结论" : "尚无复现结论";
  const failure = r.stages.find((s) => s.status === "failed");
  const heading =
    r.status === "failed" || failure
      ? (v ? metricTitle[v.status] + "，" : "") +
        (stageName[failure?.stage] || "流程") +
        "失败"
      : v
        ? metricTitle[v.status]
        : inconclusive;
  const missing = r.stages
    .filter((s) => s.status === "not_configured")
    .map((s) => stageName[s.stage])
    .join("、");
  return `<div class="outcome"><div class="row"><h2>${heading}</h2>${local ? `<small>${j.verified_by_team ? "本地计算 · 团队判定已核对" : "本地基准核对"}</small>` : ""}</div>
 <p>${j.plan?.selected_experiment_id ? esc(j.plan.selected_experiment_id) + " · " : ""}${esc(r.experiment_name)} · ${run ? stageStatus[run.status] : "未记录实验运行"}${run?.exit_code != null ? ` · 退出码 ${run.exit_code}` : ""}${j.plan ? ` · 容差 ${percent(j.plan.tolerance_relative)}` : ""}</p>
 ${note(run?.error_summary, "warn")}${note(j.needs_human, "warn")}${note(missing ? "模块未接入：" + missing : "", "warn")}
 ${note(r.warnings?.join(" "), "warn")}${!local ? note(v?.summary) : ""}
 </div>
 ${
   local
     ? `<div class="chart-row"><figure>${plot(j.series[j.plan.selected_experiment_id], j.fit, true)}<figcaption>${esc(j.plan.dataset)} · y = ${num(j.fit["截距"])} + ${num(j.fit["回归斜率"])}x</figcaption></figure>
 ${facts(Object.entries(j.fit).map(([k, v]) => [k, num(v)]))}</div>`
     : ""
 }
 ${metrics(r, local, j.source === "import")}
 ${detail("各阶段状态", r.stages.map((s) => `<div class="stage"><strong>${stageName[s.stage]}</strong><span>${stageStatus[s.status]}</span><p>${esc(s.message)}</p></div>`).join(""), !v || !!failure)}
 ${local ? `<div class="actions"><button class="primary" data-click="quartet">${icon("repeat-2")}再选一组</button></div>` : ""}`;
}
function report(j) {
  const i = j.inspection;
  return `<h2>${j.analysis ? "分析报告已生成" : j.plan ? "计划已保存" : "本轮处理已结束"}</h2>
 ${j.repository ? external(j.repository, j.repository) : ""}${j.commit ? note("本地静态快照 · " + j.commit) : ""}
 ${
   i
     ? facts([
         ["依赖项", i.dependencies],
         ["入口文件", i.entries.join("\n")],
         ["提示", i.warnings.join("\n")],
       ])
     : ""
 }
 ${
   j.plan
     ? facts([
         ["已选实验", j.plan.experiment_name],
         ["数据集", j.plan.dataset],
         ["论文目标", targetText(j.plan.metric)],
       ])
     : ""
 }
 ${i?.commands.length ? detail("候选命令 · " + i.commands.length + " 条，未执行", raw(i.commands.join("\n\n"))) : ""}${!i ? note(j.events.at(-1)?.text) : ""}${note(j.needs_human, "warn")}
 ${
   j.analysis
     ? `<div class="actions">${["word", "markdown"]
         .filter((k) => j.files.includes(k))
         .map(
           (k) =>
             `<a class="secondary" href="/api/jobs/${j.id}/files/${k}">${icon("download")}${fileLabel[k]}</a>`,
         )
         .join("")}</div>`
     : ""
 }
 `;
}
export function jobPage(j) {
  let body;
  if (j.status === "waiting") body = review(j);
  else if (active(j))
    body = `<h2 class="row">${icon("loader-circle")} ${j.status === "stopping" ? "正在等待当前步骤结束" : esc(j.stage)}</h2><p class="sub">${esc(j.events.at(-1)?.text)}</p>`;
  else if (j.status !== "finished")
    body = `<h2>${j.status === "stopped" ? "任务已停止" : "本轮未完成"}</h2>${note(j.error || "已保留停止前的记录。", "warn")}${note(j.needs_human)}<a class="link" href="#/">${icon("arrow-left")}返回工作台</a>`;
  else body = j.result ? results(j) : report(j);
  return `<a href="#/" class="crumb">${icon("arrow-left")}工作台</a>
 <div class="spread heading"><div class="row">${status(j)}<span>${sourceName[j.source]}</span><span>${esc(j.stage)}</span>${j.revision ? `<span>第 ${j.revision} 版</span>` : ""}</div>
 ${["waiting", "running"].includes(j.status) ? `<button data-click="stop" class="danger">${icon("circle-stop")}停止任务</button>` : ""}</div>
 <h1 class="job-title">${esc(j.title)}</h1>
 <div class="job"><section class="work">${body}
 ${!active(j) && !j.result && (j.files.includes("paper") || j.files.includes("original") || j.source === "quartet") ? `<div class="actions"><button class="secondary" data-click="restart">${icon("rotate-ccw")}重新开始</button></div>` : ""}
 </section>${sidebar(j)}</div>`;
}
