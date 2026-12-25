import { esc, icon } from "./ui.js";
const GiB = 1024 ** 3;
const format = (n) =>
  n < GiB ? Math.floor(n / 1024 ** 2) + " MiB" : (n / GiB).toFixed(1) + " GiB";
function table(rows) {
  return rows
    .map(
      (row) => `<div class="volume-line">
 <strong>${esc(row.drive)}</strong><span>可用 ${format(row.free)}</span><span>预留 ${format(row.needed)}</span>
 <b class="${row.shortfall ? "error" : "green"}">${row.shortfall ? "差 " + Math.ceil(row.shortfall / 1024 ** 2) + " MiB" : "可安排"}</b>
 <small>${row.parts.map((p) => esc(p.name) + " " + format(p.bytes)).join(" ＋ ")}</small></div>`,
    )
    .join("");
}
export function storage(system, working) {
  const info = system.storage;
  if (!info)
    return system.reset
      ? `<button class="secondary" data-click="default-storage">重新推荐位置</button>`
      : "";
  const editable = info.editable && !working;
  const option = (name, title) => `<label class="disk-choice">
 <span>${title}</span><select name="${name}" ${editable ? "" : "disabled"}>
 ${info.drives.map((d) => `<option value="${d.drive}" ${info.selected[name] === d.drive ? "selected" : ""} ${d.reason ? "disabled" : ""}>${esc(d.drive)}　${d.reason ? esc(d.reason) : format(d.free) + " 可用"}</option>`).join("")}
 </select><small>${esc(info.paths[name])}</small></label>`;
  const suggested = Object.keys(info.selected).every(
    (k) => info.selected[k] === info.recommended[k],
  );
  const disk = info.selected.disk;
  return `<section class="storage">
 <div class="spread"><h3>安装与存储</h3><span class="muted">${suggested ? "自动推荐" : "自选位置"}</span></div>
 <form id="storage-form">
 ${option("program", "程序目录")}${option("disk", "镜像与容器")}${option("scratch", "下载与解压")}
 ${
   editable
     ? `<div class="row"><button class="secondary" type="submit">${icon("check")}保存位置</button>
 <button class="link" type="button" data-click="default-storage">${icon("rotate-ccw")}恢复推荐</button></div>`
     : ""
 }</form>
 ${
   info.editable && system.arch === "amd64"
     ? `<div class="row package">
 ${info.cache_issue ? esc(info.cache_issue) : ""} ${info.cache_blocked ? "" : info.package_ready ? `<b class="green">${icon("check")} 本地安装包已验证 · Docker Desktop 4.103.0</b>` : `<button class="secondary" data-click="package" data-target="${esc(info.target_id)}" ${working ? "disabled" : ""}>${icon("folder-open")}使用已有安装包</button><small>可选 · 4.103.0 x64 · 约 591 MiB · 校验后存入临时盘</small>`}
 </div>`
     : ""
 }
 ${info.actual ? `<dl class="facts"><dt>程序位置</dt><dd>${esc(info.actual.program)}</dd><dt>虚拟磁盘</dt><dd>${esc(info.actual.disk)}</dd></dl>` : ""}
 ${
   info.editable
     ? `<div class="budget"><h3>${info.phase === "platform" ? "当前步骤 · Windows 组件" : "当前步骤 · Docker 安装"}</h3>
 ${table(info[info.phase])}
 ${info.phase === "platform" ? `<details><summary>后续 Docker 预算 ${icon("chevron-down")}</summary>${table(info.docker)}</details>` : ""}
 <p>预留量是工作台的估算。系统组件、账户设置和部分安装缓存仍可能写入 ${esc(info.system)}。</p>
 ${info.remaining[disk] < info.margin ? `<p class="error">${esc(disk)} 后续实验空间偏紧，虚拟磁盘会随镜像与数据增长。</p>` : ""}</div>`
     : ""
 }
 </section>`;
}
