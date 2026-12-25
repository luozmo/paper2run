import { esc, icon, external, popup, api } from "./ui.js";
export function settings(info, cap, id) {
  const { model, system, actions, last, advice } = info;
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
  const previous = id
    ? `<a class="crumb" href="#/job/${esc(id)}">${icon("arrow-left")}返回论文任务</a>`
    : "";
  return `${previous}<div class="page-title spread"><h1>运行设置</h1>
 <button class="secondary" data-click="check-setup" ${last.running ? "disabled" : ""}>${icon("rotate-ccw")}重新检查</button></div>
 ${last.message ? `<div role="status" class="note ${last.ok || last.running ? "" : "warn"}">${icon(last.running ? "loader-circle" : "info")}<span>${esc(last.message)}</span>${button("diagnose")}</div>` : ""}
 ${advice ? `<section class="advice"><h3>AI 诊断建议</h3><p>${esc(advice.cause)}</p><p>${esc(advice.why)}</p>${button(advice.next)}</section>` : ""}
 ${item("file-text", "论文与代码分析", "本地读取与分析已就绪。", `<a class="link" href="#/">上传论文 ${icon("arrow-right")}</a>`, "", true)}
 ${item(
   "workflow",
   "生成复现计划",
   model.ready
     ? "本地组件与凭据文件已找到。尚未验证账户和余额。"
     : model.runtime_ready
       ? "需要本机模型凭据。"
       : model.install_blocked || !actions.install
         ? model.summary
         : "需要准备本地模型组件。" + (model.install_note || ""),
   button("install", "primary") +
     (model.credentials_ready && !model.runtime_ready
       ? ""
       : button(
           "configure",
           model.runtime_ready && !model.ready ? "primary" : "secondary",
         )),
   `<details><summary>模型与版本 ${icon("chevron-down")}</summary><p>${esc(cap.model)} · Node ${esc(model.node_version || "未配置")} · DSH ${esc(model.dsh_version || "未配置")}</p>${button("verify")}</details>`,
   model.ready,
 )}
 ${item(
   "play",
   "运行论文实验",
   system.space_warning || system.message,
   system.space_warning
     ? `<span class="muted">空间不足 · 已暂停</span>`
     : button(system.action),
   `<details><summary>运行条件 ${icon("chevron-down")}</summary>
 <p>${esc(system.detail)}</p><p>Windows 运行组件 · ${esc(system.wsl)}<br>Docker · ${esc(system.docker)}</p>
 <p>${cap.runner ? "包含实验执行器" : "此版本仅能准备数据"} · ${cap.metrics ? "包含指标比较" : "此版本不含指标判定"}</p>
 ${external(system.url, "官方安装说明")}</details>`,
   system.ready && cap.runner,
 )}
 ${id ? `<div class="actions"><a class="primary" href="#/job/${esc(id)}">返回论文任务 ${icon("arrow-right")}</a></div>` : ""}`;
}
export async function permission(action) {
  const request = await api("setup/prepare", { action });
  popup(
    request.label,
    `<p class="question">${esc(request.detail)}</p>
 <div class="actions"><button type="button" class="secondary" data-click="close">暂不处理</button><button type="button" class="primary" data-click="approve-setup" data-id="${esc(action)}" data-ticket="${esc(request.ticket)}">${icon("check")}确认${esc(request.label)}</button></div>`,
  );
}
