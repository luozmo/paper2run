import { experimentChoices } from "./experiments.js";
import { repositories, localReport } from "./reading.js";
import { experimentQueue, experimentResults, hasResults } from "./queue.js";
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
  run: "开始实验",
  search_public: "查询公开来源",
  local_only: "仅用本地材料",
  investigate: "允许本次调查",
  free: "仅做免费检查",
  recheck: "重新核对数据",
  diagnose: "使用模型诊断（可能收费）",
  finish: "保存进度",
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
 ${j.has_cover ? `<div class="aside-info"><img src="/api/jobs/${j.id}/files/cover" alt="论文首页"><b>PDF · ${j.pages} 页</b></div>` : ""}
 ${detail("任务进度", `<ol class="events">${journal}</ol>`, j.status === "running")}
 ${detail("文件下载", files.map((f) => `<a class="file" href="/api/jobs/${j.id}/files/${esc(f)}" download>${esc(fileLabel[f] || f.replace("revision-", "计划版本 "))} ${icon("download")}</a>`).join(""), false)}
 </aside>`;
}
function review(j) {
  const p = j.prompt;
  if (p.kind === "consent") return `<h2>使用 AI 服务</h2><p class="question">${esc(p.text)}</p><div class="actions">${btn(p.actions[0],"使用 AI 继续")}${btn("finish","保存进度","secondary")}</div>`;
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
    <span><strong>${esc("入口 "+(Number(c.index)+1))}</strong><small>实验文件 ${esc(c.name)}</small></span></label>`,
      )
      .join("")}</div>
    <div class="actions">${btn("entry", "选择此入口")}${btn("skip_entry", "跳过实验命令", "secondary")}</div>`;
  const ex = p.kind === "data" || p.actions.includes("recheck") ? j.execution : null;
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
 ${ex ? facts([
    ["已选实验",j.plan?.experiment_name],
    ["数据集",ex.data_check?.name],
    ["数据核对",ex.data_check?.label],
    ["还缺",ex.data_check?.files?.join("、")],
    ["版本",ex.data_check?.version],
    ["运行设备",ex.runner ? (ex.device==="cpu"?"CPU":"可能使用 GPU"):null],
    ["最长运行时间",ex.runner ? ex.timeout_seconds+" 秒":null],
  ]) : ""}
 ${ex?.data_check?.source ? external(ex.data_check.source,"查看数据发布页"):""}
 ${ex?.data_check?.can_upload || ex?.data_check?.files?.length ? `<div class="row">
 <button class="secondary" data-click="dataset">${icon("folder-open")}${ex.data_check.can_upload?"提供 "+esc(ex.data_check.filename):"提供已获准的文件或 ZIP 包"}</button>
 <small>${j.provided_data?"已保存，重新核对后可继续":"每份最多 64 MB"}</small></div>`:""}
 ${p.actions.includes("answer") ? `<textarea id="reply" aria-label="回答" maxlength="3000" rows="4" placeholder="输入回答"></textarea>` : ""}
 <div class="actions">${p.actions.map((a) => btn(a, a==="finish" && p.actions.includes("diagnose") ? "保留结果，跳过诊断" : a === "run" && ex?.data_check?.admission === "observe_on_run" ? "开始实验并核对" : a === "run" && !ex?.runner ? "仅准备数据" : a === "run" && !ex?.has_experiment ? "仅检查启动及数据" : labels[a], a === "finish" || (a==="recheck" && ex?.data_check?.ready) ? "secondary" : "primary", a === "finish" ? "save" : "arrow-right")).join("")}</div>`;
}
function metrics(r, imported, reference) {
  const comparisons = r.verdict?.comparisons ?? [];
  const records = comparisons.length
    ? comparisons
    : r.observations.map((o) => ({ observation: o }));
  return records
    .map((row) => {
      const o = row.observation,
        t = row.target;
      const questionable = o?.training_value;
      if (!t && reference && o && !questionable) {
        const display = (v) => esc([num(v.value ?? v.paper_value), v.unit].filter(Boolean).join(v.unit === "%" ? "" : " "));
        return `<div class="values"><div class="numbers">
 <div><small>本地实测</small><strong>${display(o)}</strong>${esc(o.name)}</div>
 <div><small>论文报告</small><strong>${display(reference)}</strong>${esc(reference.name)}</div>
 </div></div>`;
      }
      return `<div class="values">
 <div class="spread"><h3>${esc(t?.name || o?.name)}</h3><b>${questionable ? "待核实" : compareStatus[row.status] || "未判定"}</b></div>
 <div class="numbers">${[
   ["论文目标", t?.paper_value_text ?? "未提供"],
   [imported ? "导入实测值" : "本地实测", o ? num(o.value) + (o.unit === "%" ? "%" : "") : "未提取"],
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


   ["单位", o?.unit],
 ])}</div>`;
    })
    .join("");
}
function results(j) {
  const r = j.result,
    run = r.experiment_run,
    v = r.verdict;
  const inconclusive =
    run?.status === "success" ? "实验运行完成" : "本次运行未完成";
  const failure = r.stages.find((s) => s.status === "failed");
  const uncertain =
    v &&
    (run?.status !== "success" ||
      !v.comparisons?.length ||
      v.comparisons.some(
        (c) =>
          !c.observation ||
          c.observation.training_value ||
          (c.target?.unit || "") !== (c.observation.unit || ""),
      ));
  const heading =
    uncertain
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

 </div>
 ${j.execution?.data_check?.usage === "unproven" ? note(r.observations.length ? "以下为本次实测值。现有记录缺少实验实际读取的数据版本。" : "本次运行未记录可对比的数值。") : ""}
 ${metrics(r, j.source === "import", j.execution?.data_check?.usage === "unproven" ? j.plan?.metric : null)}
 ${j.measurements?.length ? facts(j.measurements.map(o=>["试跑 · "+o.name,num(o.value)+(o.unit === "%" ? "%" : "")])) : ""}
 ${detail("各阶段状态", r.stages.map((s) => `<div class="stage"><strong>${stageName[s.stage]}</strong><span>${stageStatus[s.status]}</span></div>`).join(""), !v || !!failure)}
 `;
}
function report(j) {
  if (j.execution_failure === "unproven") return `<h2>实验已结束</h2><p>尚无法确认实际使用的数据。结果暂不参与复现对比。</p>`;
  if (j.execution_failure) return `<h2>实验未完成</h2><p>已保留计划、环境和运行记录。请核对数据后再试。</p>${note(j.diagnosis)}`;
  if (j.files.includes("markdown")) return localReport(j);

  return `<h2>${j.plan ? "复现计划已保存" : j.analysis ? "分析报告已生成" : "本轮处理已结束"}</h2>
 ${j.repository ? external(j.repository, j.repository) : ""}${j.commit ? detail("仓库版本", raw(j.commit)) : ""}

 ${
   j.plan
     ? facts([
         ["已选实验", j.plan.experiment_name],
         ["数据集", j.plan.dataset],
         ["论文目标", targetText(j.plan.metric)],
       ])
     : ""
 }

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
function stages(j, view) {
  const q = j.queue;
  const queued = q && !j.prompt && (j.result || q.phase !== "idle");
  const canView = queued && hasResults(q);
  const finished = canView && q.phase === "finished" && !j.error && !q.issue &&
    q.order.length > 0 && q.order.every(id => q.rows.some(r => r.id === id && r.status === "done"));
  const preparing = /环境/.test(j.stage) || j.checkpoint === "build";
  const live = j.stage === "复现报告" ? 4 : queued ? (preparing && q.phase === "running" ? 2 : 3)
    : j.result ? 4 : j.checkpoint === "execution" || /执行|数据准备|冒烟/.test(j.stage) ? 3
    : preparing ? 2 : j.plan || j.stage === "复现计划" ? 1 : 0;
  const main = queued ? 3 : live;
  const reached = canView ? 4 : main;
  const routes = ["analysis", "plan", "environment", "run", "results"];
  const available = [
    j.files.includes("markdown") || j.files.includes("paper") || j.repository,
    j.plan,
    j.execution || Object.keys(j.build_progress || {}).length > 0 || preparing || q?.environment_blocked ||
      j.events.some(e => /环境|构建/.test(e.stage)) ||
      q && [...q.rows, ...q.history].some(r => r.image_tag || r.build),
    queued || j.execution,
    canView || j.result,
  ].map((content, step) => step === main || (step <= reached && Boolean(content)));
  const wanted = routes.indexOf(view);
  const current = available[wanted] ? wanted : finished ? 4 : main;
  const labels = ["论文分析", "复现计划", "环境准备",
    !queued && j.checkpoint === "execution" && j.stage !== "实验执行" ? "数据核对" : "实验运行", "复现结果"];
  const nav = labels.map((name, n) => {
    const running = j.status === "running" && n === live;
    const label = `<b>${n+1}</b><span>${name}</span>${running ? '<i aria-label="正在执行" title="正在执行"></i>' : ""}`;
    const target = n === main && !queued ? "" : "/" + routes[n];
    const link = n !== current && available[n];
    return `<li ${current === n ? 'class="current" aria-current="step"' : available[n] ? "" : 'aria-disabled="true"'}>${
      link ? `<a href="#/job/${esc(j.id)}${target}">${label}</a>` : label
    }</li>`;
  }).join("");
  return {queued, current, review: current !== main, nav: `<ol class="pipeline" aria-label="任务阶段">${nav}</ol>`};
}

function environmentPage(j) {
  const q = j.queue, groups = new Map();
  const names = new Map(j.plan?.experiment_candidates?.map(c => [c.candidate_id, c.experiment_name]));
  const rows = q ? [...q.rows, ...q.history] : [];
  for (const row of rows) {
    for (const tag of new Set([row.image_tag, row.build?.tag].filter(Boolean))) {
      if (!groups.has(tag)) groups.set(tag, {experiments: new Set()});
      const group = groups.get(tag);
      group.experiments.add(names.get(row.id) || row.id);
      if (row.build?.tag === tag) group.build = row.build;
    }
  }
  const events = j.events.filter(e => /环境|构建/.test(e.stage)).slice(-8).reverse();
  const progress = j.build_progress && progressText(j.build_progress);
  return `<section class="environment-page">
    <div class="spread"><h2>环境准备</h2>${groups.size ? `<span>${groups.size} 个镜像记录</span>` : ""}</div>
    ${q?.environment_blocked && q.issue ? `<p class="queue-warning">${esc(q.issue)}</p>` : ""}
    ${progress ? `<p>${esc(progress)}</p>` : ""}
    ${j.execution ? facts([["运行方式",j.execution.runner],["计算设备",j.execution.device]]) : ""}
    ${[...groups].map(([tag, {experiments,build}]) => `<section class="environment-record">
      <div class="spread"><h3>${esc(build?.base || "Docker 镜像")}</h3><span>${build ? (build.success ? "构建成功" : "构建未完成") : "已记录镜像"}${build?.seconds != null ? " · "+esc(build.seconds)+" 秒" : ""}</span></div>
      <small>${esc(tag)}</small>
      <ul>${[...experiments].map(name=>`<li>${esc(name)}</li>`).join("")}</ul>
      ${build?.pins?.length ? `<details data-expand="deps-${esc(tag)}"><summary>构建中指定的依赖版本 ${icon("chevron-down")}</summary><p>${esc(build.pins.join(" · "))}</p></details>` : ""}
    </section>`).join("")}
    ${events.length ? `<h3>最近的环境记录</h3>${events.map(e=>`<p><small>${when(e.at,true)} · ${esc(e.stage)}</small>　${esc(e.text)}</p>`).join("")}` : ""}
    ${!groups.size && !events.length && !progress && !j.execution ? "<p>暂无环境构建记录。</p>" : ""}
  </section>`;
}
function nextStep(j, setup) {
  if (j.queue && j.queue.phase !== "idle") return "";
  if (active(j) || !j.checkpoint || j.result || j.recovery) return "";
  const key = j.checkpoint;
  if (j.paused_reason && !j.can_continue) return "";
  if (key === "execution" && j.status !== "error") {
    const ex = j.execution;
    return `<section class="setup-inline"><p>将在隔离环境核对数据并运行所选实验。使用${ex?.device === "cpu" ? " CPU" : "本机计算资源"}${ex?.timeout_seconds ? "，单次最长 " + ex.timeout_seconds + " 秒" : ""}。</p><button class="primary" data-click="continue-experiment">继续复现</button></section>`;
  }
  const label = {
    example: "重新获取论文",
    paper: "重新选择仓库",
    analysis: "生成复现计划",
    environment: "准备实验环境",
    review: "继续确认计划",
    build: "检查环境并查看构建方案",
    execution: "重新核对数据并继续",
  }[key];
  const required =
    setup &&
    (!setup.model.ready && !["build", "execution"].includes(key)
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
 ${required ? `<a class="primary" href="#/settings/${j.id}/model">${icon("sliders-horizontal")}连接模型服务</a><span class="muted">${key === "analysis" ? "下一步可生成复现计划" : label + "需要模型服务"}</span>` : `<button class="primary" data-click="resume">${label} ${icon("arrow-right")}</button>`}
 ${!required && j.status === "error" && ["analysis", "review", "environment"].includes(key) ? `<a class="link" href="#/settings/${j.id}/model">${icon("sliders-horizontal")}修改模型设置</a>` : ""}
</div></section>`;
}
export function jobPage(j, setup, view) {
  const stage = stages(j, view);
  let body;
  if (stage.review && stage.current === 0) body = localReport(j, true);
  else if (stage.review && stage.current === 1) body = experimentChoices(j, null, true);
  else if (stage.review && stage.current === 2) body = environmentPage(j);
  else if (stage.review && stage.current === 3) body = facts([["运行方式",j.execution.runner],["计算设备",j.execution.device],["数据",j.execution.data_check?.label]]);
  else if (stage.queued) {
    const old = j.result ? detail("此前单次实验结果", results(j), false) : "";
    body = (stage.current === 4 ? experimentResults(j, setup?.model?.connection) : experimentQueue(j, setup?.model?.connection)) + old;
  }
  else if (j.paused_reason && !active(j)) body = `<h2>${j.paused_reason.includes("用完") ? "调查次数已用完" : "复现已暂停"}</h2><p role="status">${esc(j.paused_reason)}</p><a class="link" href="#/">返回工作台</a>`;
  else if (j.recovery) body = recoveryPage(j, setup);
  else if (j.status === "waiting") body = review(j);
  else if (active(j))
    body = `<h2 class="row">${icon("loader-circle")} ${j.status === "stopping" ? "正在等待当前步骤结束" : esc(j.stage)}</h2><p class="sub" role="status">${esc(j.events.at(-1)?.text)}</p>${j.build_progress && j.checkpoint === "build" ? `<p class="muted">${progressText(j.build_progress)}</p>` : ""}`;
  else if (j.status !== "finished")
    body = `<h2>${j.status === "stopped" ? "任务已停止" : "本轮未完成"}</h2>${note(j.remote_pending ? "本地已停止。服务商可能仍在处理已发送的请求，并可能计费。" : j.error || "已保留停止前的记录。", "warn")}${note(j.needs_human)}<a class="link" href="#/">${icon("arrow-left")}返回工作台</a>`;
  else body = j.result ? results(j) : report(j);
  return `<a href="#/" class="crumb">${icon("arrow-left")}工作台</a>
 <div class="spread heading"><div class="row">${status(j)}<span>${j.sample ? "示例论文" : sourceName[j.source]}</span><span>${esc(j.stage)}</span>${j.revision ? `<span>第 ${j.revision} 版</span>` : ""}</div>
 ${["waiting", "running"].includes(j.status) ? `<button data-click="stop" class="danger">${icon("circle-stop")}停止任务</button>` : ""}</div>
 <h1 class="job-title">${esc(j.title)}</h1>
 ${j.service_label && active(j) ? note("使用 "+j.service_label+"，服务商可能收费。已发出的请求在停止后仍可能计费。") : ""}
 ${stage.nav}<div class="job"><section class="work" data-stage="${stage.current}">${!stage.review && j.status === "finished" ? nextStep(j, setup) : ""}${body}${!stage.review && j.status !== "finished" ? nextStep(j, setup) : ""}
 ${!stage.review && !j.queue && !active(j) && !j.result && !j.checkpoint && (j.files.includes("paper") || j.files.includes("original")) ? `<div class="actions"><button class="secondary" data-click="restart">${icon("rotate-ccw")}重新开始</button></div>` : ""}
 </section>${sidebar(j)}</div>`;
}
