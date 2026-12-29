import {esc, icon} from "./ui.js";

const labels = {new:"未运行",saved:"已保留进度",pending:"排队中",running:"运行中",paused:"已暂停",failed:"未完成",done:"已完成"};
const needsModel = row => row.status === "failed" && row.reason === "请先在设置中连接模型服务，再继续实验。";

let returningSelection;

export function configurationList(id, labels, selected, readOnly=false, runs=[]) {
  const entries = Object.entries(labels || {});
  if (!entries.length) return "";
  const total = entries.length;
  return `<details class="configuration-list" data-expand="configs-${esc(id)}" data-group="${esc(id)}">
    <summary><span>${readOnly ? total+" 种配置" : "已选 "+(selected ? Object.keys(selected).length : total)+" / "+total+" 种配置"}</span>${icon("chevron-down")}</summary>
    ${entries.map(([key,label]) => {
      const n = runs.filter(r=>r.condition===key).length;
      return readOnly ? `<div>${esc(label)}${runs.length ? `<small>${n ? n+" 条记录" : "暂无记录"}</small>` : ""}</div>`
        : `<label><input type="checkbox" name="config" value="${esc(key)}" ${!selected || selected[key] ? "checked":""}>${esc(label)}</label>`;
    }).join("")}</details>`;
}

export function configurationChoices(ids) {
  const selections = {};
  for (const el of document.querySelectorAll(".configuration-list[data-group]")) {
    if (ids && !ids.includes(el.dataset.group)) continue;
    if (el.querySelector("[name=config]"))
      selections[el.dataset.group] = Array.from(el.querySelectorAll("[name=config]:checked"), n => n.value);
  }
  return selections;
}

export function restoreConfigurations(choices) {
  for (const el of document.querySelectorAll(".configuration-list[data-group]")) {
    const selected = choices?.[el.dataset.group];
    if (!selected) continue;
    const boxes = el.querySelectorAll("[name=config]");
    if (!boxes.length) continue;
    for (const box of boxes) box.checked = selected.includes(box.value);
    el.querySelector("summary span").textContent = `已选 ${selected.length} / ${boxes.length} 种配置`;
  }
}

const duration = minutes => minutes < 60 ? minutes + " 分钟" : minutes / 60 + " 小时";

export function runMode(rows, minutes = 60) {
  const repeated = rows.some(r=>r.policy.known && !r.policy.internal && r.policy.count>1);
  return `<div class="run-options">
    ${repeated ? `<label class="run-mode">新实验的运行方式
    <select id="run-mode">
      <option value="once">每种配置先运行一次</option>
      <option value="paper">按论文次数运行</option>
    </select></label>` : ""}
    <label class="run-mode">每组实验时限
      <select id="experiment-minutes">
        ${[10,30,60,120,180].map(n => `<option value="${n}" ${n===minutes?"selected":""}>${duration(n)}</option>`).join("")}
      </select>
    </label>
  </div>`;
}

export function updateSelection() {
  const button = document.querySelector('[data-click="queue-start"]');
  if (!button) return;
  const count = document.querySelectorAll("[name=queue-pick]:checked").length;
  button.disabled = !count;
  button.classList.toggle("primary",count>0);
  button.classList.toggle("secondary",!count);
  button.innerHTML = icon("play")+"运行选中实验"+(count ? "（"+count+"）" : "");
}

export function rememberSelection(id) {
  const ids = Array.from(document.querySelectorAll("[name=queue-pick]:checked"), el => el.value);
  returningSelection = {
    id, ids: new Set(ids), choices:configurationChoices(),
    mode: document.querySelector("#run-mode")?.value,
    minutes: document.querySelector("#experiment-minutes")?.value,
  };
}

export function restoreSelection(id) {
  if (returningSelection?.id !== id || !document.querySelector(".queue-execution")) return;
  const {mode, minutes, ids, choices} = returningSelection;
  restoreConfigurations(choices);
  returningSelection = null;
  for (const el of document.querySelectorAll("[name=queue-pick]")) el.checked = ids.has(el.value);
  const run = document.querySelector("#run-mode"), time = document.querySelector("#experiment-minutes");
  if (run && mode) run.value = mode;
  if (time && minutes) time.value = minutes;
}
function score(value, unit) {
  return value == null ? "暂无" : esc(Number(value.toFixed(6)) + (unit || ""));
}

function resultDetails(j, r, c, canRestart) {
  const p = r.policy, target = c.metric, unit = r.runs[0]?.unit;
  if (r.measurements || r.runs.some(run=>run.files?.length || run.measurements?.length)) {
    const measures = r.measurements || [];
    const shown = new Set();
    const measure = (m,i) => {
      if (!m || shown.has(i)) return "";
      shown.add(i);
      const label = p.internal || m.values?.filter(v=>v!=null).length === 1 ? "实测值" :
        ({mean:"平均值",median:"中位数",min:"最小值",max:"最大值"}[p.aggregate] || "汇总");
      return `<div class="finding"><strong>${m.condition ? esc(r.conditions[m.condition])+" · " : r.quick?"论文对照项 · ":""}${esc(m.name)}</strong>${m.derived?"<small>由实验输出整理</small>":""}<dl>
        ${m.value != null ? `<dt>${label}</dt><dd>${score(m.value,m.unit)}</dd>` : ""}
        ${m.spread != null ? `<dt>标准差</dt><dd>${score(m.spread,m.unit)}</dd>` : ""}
        ${m.reference != null ? `<dt>论文报告值</dt><dd>${score(m.reference,m.unit)}</dd>` : ""}
      </dl></div>`;
    };
    const placed = new Set();
    function output(i,n) {
      const file = r.runs[i]?.files?.[n], key = i+"-"+n;
      if (!file || placed.has(key)) return "";
      placed.add(key);
      const url = `/api/jobs/${encodeURIComponent(j.id)}/results/${encodeURIComponent(r.batch)}/${i}/${n}`;
      const image = file.kind.startsWith("image/");
      return `<a class="result-output" href="${url}" ${image?'target="_blank" rel="noopener"':"download"}>
        ${image ? `<img src="${url}" loading="lazy" alt="${esc(file.name)}">` : ""}
        <span>${r.conditions ? esc(r.conditions[r.runs[i].condition])+" · " : ""}第 ${r.runs[i].repetition || i+1} 次 · ${esc(file.name)}</span></a>`;
    }
    const findings = (r.sections || []).map(section=>`<section class="finding">
      <h3>${esc(section.title)}</h3><p>${esc(section.body)}</p>
      ${section.metrics.map(i=>measure(measures[i],i)).join("")}<div class="result-files">${(section.figures||[]).map(([i,n])=>output(i,n)).join("")}</div></section>`).join("");
    const files = r.runs.flatMap((run,i)=>(run.files || []).map((file,n)=>output(i,n))).join("");
    const missing = (c.metrics || []).filter(t=>!measures.some(m=>m.name===t.name));
    const mismatched = (c.metrics || []).filter(t=>measures.some(m=>m.name===t.name && m.unit!==(t.unit||"")));
    return `<div class="queue-results">
      ${findings ? '<small>AI 解读</small>'+findings : ""}
      ${measures.map(measure).join("")}
      ${mismatched.length ? `<p>实测与论文使用的单位不同，以下项目未计算差值：${esc(mismatched.map(t=>t.name).join("、"))}</p>` : ""}
      ${missing.length && !findings && !r.evidence_gap && r.status === "done" ? `<p>尚未按名称匹配的论文指标：${esc(missing.map(t=>t.name).join("、"))}</p>` : ""}
      ${files ? '<h3>实验产出</h3><div class="result-files">'+files+'</div>' : ""}
      ${r.verdict ? `<p>${esc(r.verdict)}</p>` : ""}
      <details class="queue-records" data-expand="runs-${esc(r.batch || r.id)}">
        <summary>每次运行记录 ${icon("chevron-down")}</summary>
        ${r.runs.map((run,i)=>`<p>${run.condition ? esc(r.conditions[run.condition])+" · " : ""}第 ${run.repetition || i+1} 次${r.mixed && run.method?" · 方案 "+esc(run.method):""}${run.seed!=null?" · 种子 "+esc(run.seed):""}</p>
          ${(run.measurements || measures.map(m=>({...m,value:m.values[i]}))).map(m=>`<div class="spread"><span>${esc(m.name)}</span><span>${score(m.value,m.unit)}</span></div>`).join("")}`).join("")}
      </details>
      ${canRestart ? `<button class="link" data-click="queue-restart" data-id="${esc(r.id)}">${icon("rotate-ccw")}重新运行并保留本组记录</button>` : ""}
    </div>`;
  }
  const reference = target?.paper_value_text ?? target?.paper_value;
  const aggregate = p.internal ? "脚本报告" : p.aggregate === "mean" ? "本次平均值" : "本次实测";
  return `<div class="queue-results">
    ${r.verdict ? `<p>${esc(r.verdict)}</p>` : ""}
    ${target?.name ? `<p class="muted">${esc(target.name)}</p>` : ""}
    <dl>
      ${r.summary?.value != null ? `<dt>${aggregate}</dt><dd>${score(r.summary.value,unit)}</dd>` : ""}
      ${reference != null ? `<dt>论文报告值</dt><dd>${esc(reference)}${!String(reference).endsWith(target.unit) ? esc(target.unit || "") : ""}</dd>` : ""}
      ${r.summary?.spread != null ? `<dt>标准差</dt><dd>${score(r.summary.spread,unit)}</dd>` : ""}
    </dl>
    <details class="queue-records" data-expand="runs-${esc(r.batch || r.id)}"><summary>每次运行记录 ${icon("chevron-down")}</summary>
    ${r.runs.some(x=>x.seed!=null) && !p.seeds?.length ? "<small>本次使用 Paper2Run 选取的随机种子。</small>" : ""}
    ${r.runs.map((run,i)=>`<div class="spread"><span>${p.internal?"脚本报告": "第 "+(i+1)+" 次"}${run.seed!=null?" · 种子 "+esc(run.seed):""}</span><span>${score(run.value,run.unit)}</span></div>`).join("")}
    </details>
    ${canRestart ? `<button class="link" data-click="queue-restart" data-id="${esc(r.id)}">${icon("rotate-ccw")}重新运行并保留本组记录</button>` : ""}
  </div>`;
}

export function hasResults(q) {
  return q.rows.some(r => r.runs.length) || q.history.some(r => r.runs.length);
}

function coverage(r) {
  if (r.status !== "done") return "部分结果";
  if (r.conditions) return Object.keys(r.conditions).length+" 种配置";
  if (r.evidence_gap && !r.measurements?.length) return "缺少目标结果";
  if (r.quick) return "已运行一次";
  return r.evidence_gap ? "部分结果" : "已完成";
}

export function experimentResults(j, connection) {
  const {rows, history} = j.queue;
  const current = rows.filter(r => r.runs.length);
  const previous = history.filter(r => r.runs.length);
  const items = new Set([...current, ...previous].map(r => r.id));
  function entry(r, index) {
    const c = j.plan.experiment_candidates.find(c => c.candidate_id === r.id) || j.plan;
    const label = coverage(r);
    return `<details class="queue-item queue-complete" data-expand="report-${esc(r.batch || r.id)}" ${index === 0 ? "open" : ""}>
      <summary class="queue-line"><strong>${esc(c.experiment_name)}</strong>
        <span class="queue-status">${label}</span>
        <span class="queue-view">${r.runs.length} 条记录 ${icon("chevron-down")}</span>
      </summary>
      ${resultDetails(j, r, c, false)}
    </details>`;
  }
  return `<section class="queue results-page">
    <div class="spread"><h2>复现结果</h2><span>${items.size} 项实验有运行记录</span></div>
    ${downloads(j, connection)}
    ${current.map(entry).join("")}
    ${previous.length ? '<h3>历史运行记录</h3>' + previous.map((r,i) => entry(r,i+current.length)).join("") : ""}
  </section>`;
}

function downloads(j, connection) {
  const q = j.queue;
  const word = q.report_ready
    ? `<a href="/api/jobs/${esc(j.id)}/export/report" class="link" download>${icon("download")}完整复现报告（Word）</a>`
    : j.status === "running" || j.status === "stopping"
      ? `<span role="status">${j.stage === "复现报告" ? "AI 正在撰写复现报告…" : "本轮运行结束后生成报告"}</span>`
      : connection
        ? `<button class="link" data-click="queue-report" data-service="${esc(connection.revision)}">${icon("rotate-ccw")}${q.report_error ? "重试撰写报告" : "用 AI 撰写报告"}</button>`
        : `<a class="link" href="#/settings/${esc(j.id)}/experiments">连接模型撰写报告</a>`;
  return `<div class="result-downloads">
    ${word}
    <a href="/api/jobs/${esc(j.id)}/export/data" class="link" download>${icon("download")}复现实验数据（ZIP）</a></div>
    ${!q.report_ready && q.report_error ? `<p role="alert" class="queue-warning">${esc(q.report_error)}</p>` : ""}`;
}

export function experimentQueue(j, connection) {
  const q = j.queue, rows = q.rows, list = j.plan.experiment_candidates;
  const running = q.phase === "running";
  const candidate = id => list.find(c => c.candidate_id === id) || j.plan;
  const left = rows.filter(r => r.status !== "done");
  const needSetup = !running && !connection && rows.some(r => r.status !== "done" || r.quick);
  const allBlocked = needSetup;
  const settings = `href="#/settings/${esc(j.id)}/experiments" data-model-link`;
  const count = rows.length - left.length;
  const current = running && q.order.includes(q.current) ? rows.find(r => r.id === q.current) : null;
  const preparing = running && j.stage === "环境预检";
  const title = running ? (q.pause ? "本次运行结束后暂停" : preparing ? "正在准备实验环境" : q.order.length > 1 ? "正在依次运行" : "正在运行实验") :
    q.environment_blocked ? "环境准备已暂停" : q.storage_blocked ? "实验数据未能保存" : q.phase === "paused" ? "队列已暂停" : "全部实验";

  function results(r, c, history) {
    return resultDetails(j, r, c, !history && !running);
  }
  function render(r, history = false) {
    const c = candidate(r.id), p = r.policy;
    const active = !history && current === r && r.status === "running";
    const inactive = ["running","pending"].includes(r.status) && !active;
    const step = active && r.current ?
      (j.stage === "实验准备" ? "正在准备数据和运行方式" :
       r.conditions ? "正在执行第 " + r.current + " 轮配置对照" : "正在运行第 " + r.current + " 次") : "";
    const previousSetup = !history && needsModel(r);
    const excluded = running && previousSetup && !q.order.includes(r.id);
    const state = preparing && current === r ? "准备中" : excluded ? "本次未选择" : previousSetup && connection ? "待运行" :
      inactive ? (!history && running && q.order.includes(r.id) ? "排队中" : "已暂停") : labels[r.status];
    const chosen = !history && !running && r.status !== "done";
    const waiting = needSetup && !history;
    const progress = r.conditions ? `<small>${r.runs.length} 条记录</small>` : !p.internal && p.known && p.count > 1 && (r.runs.length || active)
      ? `<small>${r.runs.length} / ${p.count} 次</small>` : "";
    const status = `<span class="queue-status">${r.status==="done" ? coverage(r) : state}${r.quick?"":progress}</span>`;
    const name = esc(c.experiment_name);
    if (r.status === "done" && r.runs.length) {
      const remaining = Object.fromEntries(Object.entries(j.experiment_notes?.[r.id]?.conditions || {})
        .filter(([key]) => !r.conditions?.[key]));
      return `<details class="queue-item queue-complete" data-expand="result-${esc(r.batch || r.id)}">
        <summary class="queue-line"><strong>${name}</strong>${status}
          <span class="queue-view">查看结果 ${icon("chevron-down")}</span></summary>
        ${r.quick && !running && !history && connection ? `<button class="secondary" data-click="queue-complete" data-id="${esc(r.id)}">${icon("play")}${r.conditions ? "每种配置" : ""}补齐剩余 ${p.count-1} 次</button>`:""}
        ${!running && !history && connection && Object.keys(remaining).length ?
          `<div class="additional-configs"><b>尚未选择的配置</b>${configurationList(r.id, remaining)}
          <button class="secondary" data-click="queue-one" data-id="${esc(r.id)}">${icon("play")}补跑选中配置</button></div>` : ""}
        ${results(r,c,history)}</details>`;
    }
    const action = r.status === "paused" || r.status === "saved" || inactive ? "继续运行" : r.status === "failed" && !previousSetup ? "重试" : "开始运行";
    return `<div class="queue-item">
      <div class="queue-line">
      <label>${chosen ? `<input type="checkbox" name="queue-pick" value="${esc(r.id)}">` : ""}
      <span><strong>${name}</strong>${step ? `<small>${step}</small>` : ""}</span></label>
      ${status}
      ${chosen && !waiting ? `<button class="link queue-one" data-click="queue-one" data-id="${esc(r.id)}" aria-label="${action} · ${name}">${icon("play")}${action}</button>` : ""}
      </div>
      ${configurationList(r.id, chosen && !r.runs.length ? j.experiment_notes?.[r.id]?.conditions : r.conditions, r.conditions, !chosen || !!r.runs.length, r.runs)}
      ${r.agent_progress ? `<p class="agent-progress"><strong>AI 进展</strong> ${esc(r.agent_progress)}</p>` : ""}
      ${!previousSetup && r.reason ? `<p class="queue-warning">${esc(r.reason)}</p>` : ""}
      ${r.failure ? `<details class="queue-error" data-expand="failure-${esc(r.id)}">
        <summary>失败详情 ${icon("chevron-down")}</summary>
        <p>${esc(r.failure.stage)} · ${esc(r.failure.kind)}</p>
        ${r.failure.diagnostic ? `<p>${esc(r.failure.diagnostic)}</p>` : ""}
      </details>` : ""}
      ${r.timeout_report ? `<p class="agent-progress"><strong>AI 分析</strong> ${esc(r.timeout_report)}</p>` : ""}
      ${r.runs.length ? `<details data-expand="result-${esc(r.batch || r.id)}"><summary>查看已有结果 ${icon("chevron-down")}</summary>${results(r,c,history)}</details>` : ""}
    </div>`;
  }
  const pending = q.order.map(id=>rows.find(r=>r.id===id)).filter(r=>r && r.status!=="done");
  const held = rows.filter(r => q.held?.includes(r.id));
  function orderList(group, heading, paused) {
    if (!group.length) return "";
    return `<section class="queue-order"><b>${heading} · ${group.length} 项</b>
      <ol>${group.map(r=>{
        const name = esc(candidate(r.id).experiment_name);
        const progress = r.conditions ? "已取得 "+new Set(r.runs.map(run=>run.condition)).size+" / "+Object.keys(r.conditions).length+" 种配置的记录" : r.quick ? "先运行一次" : r.policy.internal ? "由脚本汇总" : r.policy.known ?
          "已完成 "+r.runs.length+" / "+r.policy.count+" 次，剩余 "+Math.max(0,r.policy.count-r.runs.length)+" 次" : "单次运行";
        const phase = current === r ? (preparing ? "准备中" : "正在运行") : r.status === "pending" && running ? "等待中" : "";
        return `<li><div class="queue-entry"><span>${phase?`<b>${phase}</b> `:""}${name}<small>${progress}</small></span>
          ${paused ? `<button class="link" data-click="queue-remove" data-id="${esc(r.id)}" aria-label="移出本轮 · ${name}">${icon("x")}移出本轮</button>` : ""}
        </div></li>`;
      }).join("")}</ol></section>`;
  }
  const queueList = running ? orderList(pending,"本轮运行",false)+orderList(held,"已暂停，本轮不运行",false)
    : q.phase === "paused" ? orderList(pending,"继续后将依次运行",true) : "";
  return `<section class="queue queue-execution" data-service="${esc(connection?.revision || "")}">
    <div class="spread"><h2>${title}</h2><span>已完成 ${count} / ${rows.length} 项</span></div>
    ${hasResults(q) ? `<a class="link results-link" href="#/job/${esc(j.id)}/results">查看复现结果与下载 ${icon("arrow-right")}</a>` : ""}
    ${queueList}
    ${running ? `<p class="muted">每组实验时限 · ${duration(q.experiment_minutes ?? 60)}</p>`
      : left.length || rows.some(r => r.quick) ? runMode(rows, q.experiment_minutes) : ""}
    ${j.error || q.issue ? `<p class="queue-warning" role="alert">${esc(q.storage_blocked ? q.issue : j.error || q.issue)}</p>`:""}
    ${needSetup ? `<div class="queue-setup">
      <div><b>继续实验前请配置 AI 模型</b>
      <p>模型将用于准备实验、处理运行错误和解读结果。配置后可返回这里继续，调用模型可能收费。</p></div>
      <a class="primary" ${settings}>${icon("sliders-horizontal")}去配置 AI 模型</a>
    </div>` : ""}
    ${allBlocked ? "" : `<div class="actions">${running ? `<button class="secondary" data-click="queue-pause" ${q.pause?"disabled":""}>${icon("pause")}暂停队列</button>` :
      `${q.phase==="paused" && pending.length?`<button class="primary" data-click="queue-resume">${icon("play")}继续队列</button>`:""}
       ${left.length?`<button class="secondary" data-click="queue-start" disabled>${icon("play")}运行选中实验</button>
       <button class="secondary" data-click="queue-all">依次运行全部实验（${left.length}）</button>`:""}`}
    </div>`}
    ${!running && connection ? `<p class="muted">依次使用本机资源，跳过已完成项。准备、修复和解读实验时可能向 ${esc(connection.label)} 发送论文、代码和运行摘要，服务商可能收费。</p>`:""}
    ${rows.map(r=>render(r)).join("")}
    ${q.history.length?`<details data-expand="history"><summary>历史运行记录</summary>${q.history.map(r=>render(r,true)).join("")}</details>`:""}
  </section>`;
}
