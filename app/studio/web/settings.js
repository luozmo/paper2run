import { storage } from "./storage.js";
import { modelSettings } from "./models.js";
import { esc, icon, external, popup, api } from "./ui.js";
export function settings(info, cap, id, focus) {
  const { model, system, actions, last, advice } = info;
  const task = !!id && /^[a-f0-9]{16}$/.test(id);
  const engineOnly = task && focus === "engine",
    modelOnly = task && focus === "model",
    fromQueue = task && focus === "experiments";
  const button = (key, style = "secondary") =>
    actions[key]
      ? `<button class="${style}" data-click="configure" data-id="${key}" ${last.running ? "disabled" : ""}>${icon(key === "verify" || key === "check_docker" ? "rotate-ccw" : key.includes("install") ? "download" : "arrow-right")}${esc(actions[key].label)}</button>`
      : "";
  const item = (
    ico,
    title,
    description,
    buttons,
    details = "",
    ok = false,
  ) => `<section class="cap">
 <div class="cap-icon ${ok ? "ok" : ""}">${icon(ico)}</div>
 <div><h2>${title}</h2><p>${esc(description)}</p>${details}</div>
 <div class="row">${buttons}</div></section>`;
  const previous = task
    ? `<a class="crumb" href="#/job/${esc(id)}">${icon("arrow-left")}返回论文任务</a>`
    : "";
  if (fromQueue)
    return `<a class="crumb" href="#/job/${id}">${icon("arrow-left")}返回实验列表</a>
    <div class="page-title"><h1>配置 AI 模型</h1></div>
    <p>${model.ready ? "模型设置已保存。返回实验列表后，可以继续运行选中的实验。" : "Paper2Run 将使用你选择的模型分析论文和代码，准备实验环境与数据。调用模型可能收费。"}</p>
    ${modelSettings(model)}
    ${model.ready ? `<div class="actions"><a class="primary" href="#/job/${id}">返回实验列表 ${icon("arrow-right")}</a></div>` : ""}`;
  if (modelOnly)
    return `${previous}<div class="page-title"><h1>准备生成复现计划</h1></div>
  ${modelSettings(model)}
  ${model.ready ? `<div class="actions"><a class="primary" href="#/job/${id}">返回任务核对计划请求 ${icon("arrow-right")}</a></div>` : ""}`;
  return `${previous}<div class="page-title spread"><h1>${engineOnly ? "准备本机运行环境" : "运行设置"}</h1>
 <button class="secondary" data-click="check-setup" ${last.running ? "disabled" : ""}>${icon("rotate-ccw")}重新检查</button></div>
 ${last.message ? `<div role="status" class="note ${last.ok || last.running ? "" : "warn"}">${icon(last.running ? "loader-circle" : "info")}<span>${esc(last.message)}</span>${engineOnly ? "" : button("diagnose")}</div>` : ""}
 ${advice && !engineOnly ? `<section class="advice"><h3>AI 诊断建议</h3><p>${esc(advice.cause)}</p><p>${esc(advice.why)}</p>${button(advice.next)}</section>` : ""}
 ${engineOnly ? "" : item("file-text", "论文与代码分析", "本地读取与分析已就绪。", `<a class="link" href="#/">上传论文 ${icon("arrow-right")}</a>`, "", true)}
 ${engineOnly ? "" : modelSettings(model)}
 ${item(
   "play",
   "运行论文实验",
   system.message,
   system.space_warning
     ? `<span class="storage-blocked">${esc(system.space_warning)}${system.reset ? `<button class="link" data-click="default-storage">重新检测</button>` : ""}</span>`
     : engineOnly && system.ready
       ? ""
       : button(system.action, engineOnly ? "primary" : "secondary"),
   `${system.older_windows ? `<p class="win-notice">Windows 10 已过常规支持期，当前 Docker 版本的兼容性需要实测。</p>` : ""}<details><summary>运行条件 ${icon("chevron-down")}</summary>
 <p>${esc(system.detail)}</p><p>WSL · ${esc(system.wsl === "missing" ? "未安装" : system.wsl)}<br>虚拟机平台 · ${system.platform == null ? "待核对" : system.platform ? "已启用" : "未启用"}<br>Docker · ${esc(system.docker === "missing" ? "未检测到" : system.docker)}</p>
 <p>${cap.runner ? "包含实验执行器" : "此版本仅能准备数据"} · ${cap.metrics ? "包含指标比较" : "此版本不含指标判定"}</p>
 ${external(system.url, "官方安装说明")}</details>`,
   system.ready && cap.runner,
 )}
 ${storage(system, last.running)}
 ${engineOnly ? `<div class="actions"><button class="${system.ready ? "primary" : "secondary"}" data-click="resume-environment" data-id="${id}" ${last.running ? "disabled" : ""}>${system.ready ? "继续原任务" : "已处理，检查后继续"} ${icon("arrow-right")}</button></div>` : task ? `<div class="actions"><a class="primary" href="#/job/${id}">返回论文任务 ${icon("arrow-right")}</a></div>` : ""}`;
}
export async function permission(action) {
  const request = await api("setup/prepare", { action });
  popup(
    request.label,
    `<p class="question">${esc(request.detail)}</p><small>本次确认 2 分钟内有效。</small>
 <div class="actions"><button type="button" class="secondary" data-click="close">暂不处理</button><button type="button" class="primary" data-click="approve-setup" data-id="${esc(action)}" data-ticket="${esc(request.ticket)}">${icon("check")}确认${esc(request.label)}</button></div>`,
  );
}
