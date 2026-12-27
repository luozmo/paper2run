import {esc, icon} from "./ui.js";

const labels = {new:"未运行",pending:"排队中",running:"运行中",paused:"已暂停",failed:"未完成",done:"已完成"};
const missingLaunch = row => row.status === "failed" && row.reason === "没有找到对应的实验命令。";
const needsModel = row => missingLaunch(row) || (row.status === "failed" &&
  row.reason === "本机没有这项实验的可复用配置。连接模型服务后可自动准备。");

let returningSelection;

export function rememberSelection(id) {
  const ids = Array.from(document.querySelectorAll("[name=queue-pick]:checked"), el => el.value);
  returningSelection = {id, ids: new Set(ids)};
}
function score(value, unit) {
  return value == null ? "暂无" : esc(Number(value.toFixed(6)) + (unit || ""));
}

export function experimentQueue(j, connection) {
  const q = j.queue, rows = q.rows, list = j.plan.experiment_candidates;
  const running = q.phase === "running";
  const candidate = id => list.find(c => c.candidate_id === id) || j.plan;
  const left = rows.filter(r => r.status !== "done");
  const blocked = left.filter(needsModel);
  const needSetup = !running && !connection && blocked.length > 0;
  const allBlocked = needSetup && blocked.length === left.length;
  const settings = `href="#/settings/${esc(j.id)}/experiments" data-model-link`;
  const selection = returningSelection?.id === j.id ? returningSelection.ids : null;
  returningSelection = null;
  const count = rows.length - left.length;
  const current = rows.find(r => r.id === q.current);
  const title = running ? (q.pause ? "本次运行结束后暂停" : "正在依次运行") :
    q.phase === "paused" ? "队列已暂停" : "全部实验";
  const recommended = left.find(r=>r.id === j.plan.selected_experiment_id) || left[0];
  function render(r, history = false) {
    const c = candidate(r.id), p = r.policy;
    const total = p.internal ? 1 : p.count;
    const step = running && r.status === "running" && r.current ? "正在运行第 " + r.current + " 次" : "";
    const previousSetup = !history && needsModel(r);
    const excluded = running && previousSetup && !q.order.includes(r.id);
    const state = excluded ? "本次未选择" : previousSetup && connection ? "待运行" :
      !running && ["running","pending"].includes(r.status) ? "已暂停" : labels[r.status];
    const unit = r.runs[0]?.unit;
    const metric = r.summary?.value != null ? score(r.summary.value,unit) : "";
    const target = c.metric;
    const chosen = !history && !running && r.status !== "done";
    const checked = selection ? selection.has(r.id) : r === recommended;
    const waiting = previousSetup && !running && !connection;
    return `<div class="queue-item">
      <label>${chosen ? `<input type="checkbox" name="queue-pick" value="${esc(r.id)}" ${checked?"checked":""}>` : ""}
      <span><b>${esc(c.experiment_name)}</b>
      <small>论文 · ${esc(target.name)}　${esc(target.paper_value_text)}${esc(target.unit || "")}</small>
      ${step ? `<small>${step}</small>` : ""}</span></label>
      <div class="queue-status"><b>${metric || state}</b><small>${metric && p.aggregate==="mean" ? "平均值 · " : ""}${p.internal ? "脚本汇总" : p.known ? r.runs.length+" / "+total+" 次" : "单次测量"}</small></div>
      ${missingLaunch(r) && !running && !history ? `<p class="queue-warning">上次未能确定实验的启动方式，尚未开始训练。${connection ? "再次运行时，AI 会查阅作者的说明和代码。" : `<a class="link" ${settings}>去配置 AI 模型 ${icon("arrow-right")}</a>`}</p>`
        : waiting ? `<p class="queue-warning">需要 AI 模型准备实验环境和数据。<a class="link" ${settings}>去配置 AI 模型 ${icon("arrow-right")}</a></p>`
        : previousSetup ? ""
        : r.reason || r.verdict ? `<p class="${r.reason?"queue-warning":""}">${esc(r.reason || r.verdict)}</p>` : ""}
      ${r.runs.length ? `<details><summary>查看测量记录 ${icon("chevron-down")}</summary>
      ${r.runs.some(x=>x.seed!=null) && !p.seeds?.length ? "<small>本次使用 Paper2Run 选取的随机种子。</small>" : ""}
      ${r.runs.map((run,i)=>`<div class="spread"><span>${p.internal?"脚本报告": "第 "+(i+1)+" 次"}${run.seed!=null?" · 种子 "+esc(run.seed):""}</span><b>${score(run.value,run.unit)}</b></div>`).join("")}
      ${r.summary?.spread!=null?"标准差 "+score(r.summary.spread,unit):""}
      ${!history && !running?`<button class="link" data-click="queue-restart" data-id="${esc(r.id)}">${icon("rotate-ccw")}重新运行并保留本组记录</button>`:""}</details>`:""}
    </div>`;
  }
  return `<section class="queue" data-service="${esc(connection?.revision || "")}">
    <div class="spread"><h2>${title}</h2><span>已完成 ${count} / ${rows.length} 项</span></div>
    ${running && current ? `<p>第 ${q.order.indexOf(current.id)+1} 项，共 ${q.order.length} 项 · ${esc(candidate(current.id).experiment_name)}</p>` : ""}
    ${j.error ? `<p class="queue-warning">${esc(j.error)}</p>`:""}
    ${needSetup ? `<div class="queue-setup">
      <div><b>有 ${blocked.length} 项实验需要先配置 AI 模型</b>
      <p>这些实验需要另外准备环境或数据。本工作台尚未配置 AI 模型，配置后可返回这里继续。调用模型可能收费。</p></div>
      <a class="primary" ${settings}>${icon("sliders-horizontal")}去配置 AI 模型</a>
    </div>` : ""}
    ${allBlocked ? "" : `<div class="actions">${running ? `<button class="secondary" data-click="queue-pause" ${q.pause?"disabled":""}>${icon("pause")}暂停队列</button>` :
      `${q.phase==="paused"?`<button class="primary" data-click="queue-resume">${icon("play")}继续队列</button>`:""}
       ${left.length?`<button class="primary" data-click="queue-start">${icon("play")}运行选中实验</button>
       <button class="secondary" data-click="queue-all">依次运行全部实验（${left.length}）</button>`:""}`}
    </div>`}
    ${!running && !needSetup ? `<p class="muted">依次使用本机资源，跳过已完成项。${connection ? "准备和修复实验时可能向 "+esc(connection.label)+" 发送论文、代码和运行摘要，服务商可能收费。" : `本机已有配置的实验可以直接运行。其他实验可能需要 AI 协助。<a class="link" ${settings}>配置 AI 模型 ${icon("arrow-right")}</a>`}</p>`:""}
    ${rows.map(r=>render(r)).join("")}
    ${q.history.length?`<details><summary>历史成绩</summary>${q.history.map(r=>render(r,true)).join("")}</details>`:""}
  </section>`;
}
