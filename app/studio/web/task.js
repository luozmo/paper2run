import { experimentChoices } from "./experiments.js";
import { repositories, localReport } from "./reading.js";
import { seriesEntry } from "./series.js";
import { recoveryPage, progressText } from "./recovery.js";
import {
  esc,
  icon,
  tool,
  external,
  num,
  percent,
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
  repair: "授权模型修复",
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
  ndp: "NDP 单次运行核对",
  ndp_mse: "测试误差 · NumPy",
  ndp_stdout: "训练输出",
  ndp_stderr: "批次与诊断日志",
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
 ${j.has_cover ? `<div class="aside-info"><img src="/api/jobs/${j.id}/files/cover" alt="论文首页"><b>PDF · ${j.pages} 页</b></div>` : ""}
 ${detail("任务进度", `<ol class="events">${journal}</ol>`, j.status === "running")}
 ${detail("文件下载", files.map((f) => `<a class="file" href="/api/jobs/${j.id}/files/${esc(f)}" download>${esc(fileLabel[f] || f.replace("revision-", "计划版本 "))} ${icon("download")}</a>`).join(""), false)}
 </aside>`;
}
function review(j) {
  const p = j.prompt;
  if (p.actions.includes("manual")) return repositories(j, btn);
  if (p.actions.includes("approve")) return experimentChoices(j, btn);
  if (p.actions.includes("entry"))
    return `<h2>核对实验入口</h2>
    <p class="sub">${esc(p.text)}</p>
    <div class="choices">${j.launches
      .map(
        (
          c,
        ) => `<label class="option"><input type="radio" name="candidate" value="${esc(c.index)}">
    <span><strong>${esc(c.args.join(" "))}</strong><small>目录　${esc(c.folder)}</small>${c.chain ? `<small>${esc(c.chain)}</small>` : ""}</span></label>`,
      )
      .join("")}</div>
    <div class="actions">${btn("entry", "选择此入口")}${btn("skip_entry", "跳过实验命令", "secondary")}</div>`;
  const ex = p.actions.includes("run") ? j.execution : null;
  const building = p.actions.includes("build");
  const heading = building
    ? "核对构建方案"
    : p.actions.includes("repair")
      ? "构建未通过，是否尝试修复？"
      : p.actions.includes("environment")
        ? "准备实验环境"
        : j.stage;
  return `<h2>${esc(heading)}</h2><p class="question">${esc(p.text)}</p>
 ${
   building || p.actions.includes("environment")
     ? facts([
         ["已选实验", j.plan?.experiment_name],
         ["代码仓库", j.checkout?.project],
         ["本地版本", j.checkout?.revision?.slice(0, 12)],
       ])
     : ""
 }
 ${building && j.build_conditions?.length ? note(j.build_conditions.join(" · "), "warn") : ""}
 ${building ? detail("构建内容", raw(j.dockerfile), true) : ""}
 ${
   ex
     ? facts([
         ["工作目录", ex.subdir],
         ["数据集", ex.dataset?.name || j.plan?.dataset || "无需单独准备"],
         ["文件核对", ex.data_check?.label],
         [
           "数据来源",
           ex.dataset
             ? ex.dataset.source_url ||
               (ex.data_check?.state === "found"
                 ? "确认后优先复用已核对的仓库文件"
                 : "本地文件")
             : null,
         ],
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
         ["启动检查", ex.smoke?.join("\n")],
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
 <div class="actions">${p.actions.map((a) => btn(a, a === "run" && !ex?.runner ? "仅准备数据" : a === "run" && !ex?.command?.length ? "仅检查启动及数据" : labels[a], a === "finish" ? "secondary" : "primary", a === "finish" ? "save" : "arrow-right")).join("")}</div>`;
}
function metrics(r, imported) {
  const comparisons = r.verdict?.comparisons ?? [];
  const records = comparisons.length
    ? comparisons
    : r.observations.map((o) => ({ observation: o }));
  return records
    .map((row) => {
      const o = row.observation,
        t = row.target;
      const questionable = /(train|训练)/i.test(o?.raw_text ?? "");
      return `<div class="values">
 <div class="spread"><h3>${esc(t?.name || o?.name)}</h3><b>${questionable ? "待核实" : compareStatus[row.status] || "未判定"}</b></div>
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
 ${facts([
   [
     "目标数值",
     t ? [num(t.paper_value), t.unit].filter(Boolean).join(" ") : null,
   ],
   ["论文依据", t?.evidence?.map((e) => e.locator).join(" · ")],
   ["原始记录", o?.raw_text],
   ["实测来源", o?.source?.locator],
   ["单位", o?.unit],
 ])}</div>`;
    })
    .join("");
}
function trialResults(j) {
  const r = j.result;
  const run = r.experiment_run;
  const check = j.ndp_check;
  const success = run?.status === "success" && run.exit_code === 0;
  const measured =
    success &&
    check?.epochs === 1 &&
    Number.isFinite(check.mse) &&
    check.mse >= 0;
  const failure = r.stages.find((s) => s.status === "failed");
  const title = measured
    ? "单轮试跑完成"
    : success
      ? "训练已结束，未取得有效测试值"
      : "单轮试跑未完成";
  const links = ["ndp", "ndp_mse", "ndp_stdout", "ndp_stderr"]
    .filter((key) => j.files.includes(key))
    .map(
      (key) =>
        `<a class="secondary" download href="/api/jobs/${j.id}/files/${key}">${icon("download")}${fileLabel[key]}</a>`,
    )
    .join("");
  return `<div class="outcome"><h2>${title}</h2>
    <p>一维正弦回归 · CPU · ${run ? stageStatus[run.status] : "实验未启动"}${run?.exit_code != null ? " · 退出码 " + run.exit_code : ""}</p></div>
    ${
      measured
        ? `<div class="numbers trial-values"><div><small>测试集 MSE</small><strong>${num(check.mse)}</strong></div>
    <div><small>训练轮数</small><strong>1</strong></div>
    <div><small>容器用时</small><strong>${num(run.duration_seconds)} 秒</strong></div></div>`
        : note(
            failure?.message ||
              run?.error_summary ||
              check?.issue ||
              "没有有效的本次运行记录。",
            "warn",
          )
    }
    ${measured ? seriesEntry(j) : ""}
    ${note("单轮试跑只验证训练和测试流程，不判定是否达标。")}
    ${facts([
      ["数据集", "490 条训练曲线，10 条测试曲线"],
      ["实测来源", measured ? check.file : null],
      ["论文参考", "MSE 0.0209 ± 0.0012（均值 ± 标准误）"],
      [
        "测试取点",
        "仓库默认取 1 至 10 个点并包含首点，论文附录 G.1 规定随机取 10 个点。",
      ],
    ])}
    ${detail(
      "运行详情",
      facts([
        ["命令", run?.command?.join(" ")],
        ["仓库版本", j.commit],
        ["指标原值", measured ? String(check.mse) : null],
      ]) +
        r.stages
          .filter((s) => ["smoke_test", "experiment"].includes(s.stage))
          .map(
            (s) =>
              `<div class="stage"><strong>${s.stage === "smoke_test" ? "启动检查" : "实验执行"}</strong><span>${stageStatus[s.status]}</span><p>${esc(s.message)}</p></div>`,
          )
          .join(""),
    )}
    ${links ? `<div class="actions">${links}</div>` : ""}`;
}
function results(j) {
  if (j.trial) return trialResults(j);
  const r = j.result,
    run = r.experiment_run,
    v = r.verdict;
  const inconclusive =
    run?.status === "success" ? "实验已运行，尚无复现结论" : "尚无复现结论";
  const failure = r.stages.find((s) => s.status === "failed");
  const uncertain =
    v &&
    (run?.status !== "success" ||
      !v.comparisons?.length ||
      v.comparisons.some(
        (c) =>
          !c.observation ||
          /(train|训练)/i.test(c.observation.raw_text) ||
          (c.target?.unit || "") !== (c.observation.unit || ""),
      ));
  const heading =
    j.ndp_check?.mse != null &&
    run?.status === "success" &&
    run?.exit_code === 0
      ? "已取得单次测试结果，论文结论待核对"
      : uncertain
        ? "暂时无法判断" +
          (failure ? "，" + stageName[failure.stage] + "失败" : "")
        : r.status === "failed" || failure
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
  return `<div class="outcome"><div class="row"><h2>${heading}</h2>
 <p>${j.plan?.selected_experiment_id ? esc(j.plan.selected_experiment_id) + " · " : ""}${esc(r.experiment_name)} · ${run ? stageStatus[run.status] : "未记录实验运行"}${run?.exit_code != null ? ` · 退出码 ${run.exit_code}` : ""}${j.plan ? ` · 容差 ${percent(j.plan.tolerance_relative)}` : ""}</p>
 ${note(run?.error_summary, "warn")}${note(j.needs_human, "warn")}${note(missing ? "模块未接入：" + missing : "", "warn")}
 ${note(r.warnings?.join(" "), "warn")}${v ? detail("后台原始判定", note(v.summary)) : ""}
 </div>
 ${j.ndp_check ? note(j.ndp_check.issue || "第 " + j.ndp_check.epochs + " 轮测试 MSE 为 " + num(j.ndp_check.mse) + "。" + j.ndp_check.note, "warn") : ""}
 ${metrics(r, j.source === "import")}
 ${detail("各阶段状态", r.stages.map((s) => `<div class="stage"><strong>${stageName[s.stage]}</strong><span>${stageStatus[s.status]}</span><p>${esc(s.message)}</p></div>`).join(""), !v || !!failure)}
 `;
}
function report(j) {
  if (j.analysis && j.files.includes("markdown")) return localReport(j);
  const i = j.inspection;
  return `<h2>${j.plan ? "复现计划已保存" : j.analysis ? "分析报告已生成" : "本轮处理已结束"}</h2>
 ${j.repository ? external(j.repository, j.repository) : ""}${j.commit ? detail("仓库版本", raw(j.commit)) : ""}
 ${
   i
     ? detail(
         "仓库检查详情",
         facts([
           ["依赖项", i.dependencies],
           ["入口文件", i.entries.join("\n")],
           ["提示", i.warnings.join("\n")],
         ]),
       )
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
function pipeline(j) {
  const steps = ["论文分析", "复现计划", "环境准备", "实验运行", "结果对比"];
  const i = j.result
    ? 4
    : /执行|数据准备|冒烟/.test(j.stage)
      ? 3
      : /环境/.test(j.stage) || j.checkpoint === "build"
        ? 2
        : j.plan || j.stage === "复现计划"
          ? 1
          : 0;
  return `<ol class="pipeline">${steps.map((s, n) => `<li class="${i === n ? "current" : ""}" ${i === n ? 'aria-current="step"' : ""}><b>${n + 1}</b>${s}</li>`).join("")}</ol>`;
}
function nextStep(j, setup) {
  if (active(j) || !j.checkpoint || j.result || j.recovery) return "";
  const key = j.checkpoint;
  const label = {
    example: "重新获取论文",
    paper: "重新选择仓库",
    analysis: "生成复现计划",
    environment: "准备实验环境",
    review: "继续确认计划",
    build: "检查环境并查看构建方案",
    execution: "核对实验并继续",
  }[key];
  const required =
    setup &&
    (!j.trial && !setup.model.ready && !["build", "execution"].includes(key)
      ? "连接后可生成复现计划"
      : "");
  const ref =
    j.reference && !j.plan
      ? `<h3>示例实验 · ${esc(j.reference.experiment)}</h3>${facts([
          ["数据集", j.reference.dataset],
          ["论文目标", j.reference.metric + " · " + j.reference.target],
          ["原文位置", j.reference.source],
        ])}<small>以上为预先整理的论文信息，尚未执行实验。</small>`
      : "";
  return `<section class="setup-inline">${ref}
 <div class="actions">
 ${j.sample === "ndp" && j.reference && key === "analysis" ? `<button class="primary" data-click="trial">${icon("play")}单轮试跑 · 无需密钥</button>` : ""}
 ${required ? `<a class="${j.sample === "ndp" && key === "analysis" ? "secondary" : "primary"}" href="#/settings/${j.id}/model">${icon("sliders-horizontal")}连接模型服务</a><span class="muted">${key === "analysis" ? "下一步可生成复现计划" : label + "需要模型服务"}</span>` : `<button class="primary" data-click="resume">${label} ${icon("arrow-right")}</button>`}
 ${!required && !j.trial && j.status === "error" && ["analysis", "review", "environment"].includes(key) ? `<a class="link" href="#/settings/${j.id}/model">${icon("sliders-horizontal")}修改模型设置</a>` : ""}
 <a class="link" href="#/">稍后继续</a></div></section>`;
}
export function jobPage(j, setup) {
  let body;
  if (j.recovery) body = recoveryPage(j, setup);
  else if (j.status === "waiting") body = review(j);
  else if (active(j))
    body = `<h2 class="row">${icon("loader-circle")} ${j.status === "stopping" ? "正在等待当前步骤结束" : esc(j.stage)}</h2><p class="sub" role="status">${esc(j.events.at(-1)?.text)}</p>${j.build_progress && j.checkpoint === "build" ? `<p class="muted">${progressText(j.build_progress)}</p>` : ""}`;
  else if (j.status !== "finished")
    body = `<h2>${j.status === "stopped" ? "任务已停止" : "本轮未完成"}</h2>${note(j.error || "已保留停止前的记录。", "warn")}${note(j.needs_human)}<a class="link" href="#/">${icon("arrow-left")}返回工作台</a>`;
  else body = j.result ? results(j) : report(j);
  return `<a href="#/" class="crumb">${icon("arrow-left")}工作台</a>
 <div class="spread heading"><div class="row">${status(j)}<span>${j.sample ? "示例论文" : sourceName[j.source]}</span><span>${esc(j.stage)}</span>${j.revision ? `<span>第 ${j.revision} 版</span>` : ""}</div>
 ${["waiting", "running"].includes(j.status) ? `<button data-click="stop" class="danger">${icon("circle-stop")}停止任务</button>` : ""}</div>
 <h1 class="job-title">${esc(j.title)}</h1>
 ${pipeline(j)}<div class="job"><section class="work">${j.status === "finished" ? nextStep(j, setup) : ""}${body}${j.status !== "finished" ? nextStep(j, setup) : ""}
 ${!active(j) && !j.result && !j.checkpoint && (j.files.includes("paper") || j.files.includes("original")) ? `<div class="actions"><button class="secondary" data-click="restart">${icon("rotate-ccw")}重新开始</button></div>` : ""}
 </section>${sidebar(j)}</div>`;
}
