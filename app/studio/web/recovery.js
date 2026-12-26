import { esc, icon } from "./ui.js";

export function progressText(p) {
  if (!p) return "";
  const items = [
    ["builds", "次构建"],
    ["calls", "次模型请求"],
    ["reads", "次文件读取"],
    ["reused", "次复用"],
    ["skipped", "次跳过重复读取"],
  ];
  return items
    .filter(([k]) => Number.isInteger(p[k]))
    .map(([k, n]) => p[k] + " " + n)
    .join(" · ");
}

export function recoveryPage(j, setup) {
  const r = j.recovery;
  const connect = r.code === "connection";
  const source = ["repository", "environment"].includes(r.code);
  const previous = ["legacy_loop", "legacy_limit"].includes(r.code);
  const beforeBuild = r.phase === "build";
  const title = connect
    ? "运行环境需要检查"
    : beforeBuild
      ? "实验环境尚未建好"
      : "任务停在运行准备阶段";
  const message =
    source && j.error && !/exceeded|Traceback/i.test(j.error)
      ? j.error
      : r.message;
  const action = connect
    ? "重新检查并继续"
    : source
      ? "核实恢复的文件"
      : previous
        ? "核验仓库并继续"
        : "重新检查构建方案";
  const stats = progressText(r.counts);
  const details =
    ["missing_file", "model_stop", "build_failed"].includes(r.code) &&
    j.error &&
    j.error !== message
      ? esc(j.error)
      : "";
  const saved = [
    j.plan?.experiment_name && ["已选实验", j.plan.experiment_name],
    j.files.includes("environment") && [
      "环境方案",
      j.files.includes("dockerfile")
        ? "方案和构建文件已保留"
        : "方案已保存，需恢复构建文件",
    ],
    beforeBuild && ["基础环境", r.base_label],
    stats && ["上次处理", stats],
  ].filter(Boolean);
  return `<section class="resume-panel">
    <div class="spread"><h2>${title}</h2><span class="hold">${beforeBuild || connect ? "训练尚未开始" : "已保存"}</span></div>
    <p class="problem-text">${esc(message)}</p>
    ${details ? `<p class="sub">${details}</p>` : ""}
    <dl class="resume-facts">${saved.map(([key, value]) => `<dt>${key}</dt><dd>${esc(value)}</dd>`).join("")}</dl>
    <h3>从这里继续</h3>
    <p class="sub">${source ? "请先恢复原文件。" : "检查已有文件和本机运行条件，无需重传论文。"}${beforeBuild ? "确认构建前不会下载镜像。" : "运行前仍需确认。"}本机检查不使用模型，模型修复另行确认。</p>
    <div class="actions">
      <button class="${source ? "secondary" : "primary"}" data-click="resume">${icon("rotate-ccw")}${action}</button>
      ${connect ? `<a class="secondary" href="#/settings/${j.id}/engine">${icon("sliders-horizontal")}处理运行环境</a>` : ""}
      ${r.code === "provider" || (!setup?.model?.ready && r.counts.builds) ? `<a class="secondary" href="#/settings/${j.id}/model">检查模型服务</a>` : ""}
      <a class="link" href="#/history">保留任务，稍后继续</a>
    </div>
    <div class="resume-files">
      <a class="link" download href="/api/jobs/${j.id}/files/diagnostics">${icon("download")}导出脱敏诊断</a>
      <small>仅含失败类别、处理次数和进度</small>
    </div>
  </section>`;
}
