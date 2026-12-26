import { esc, icon, external, api, notify, popup } from "./ui.js";

const providers = {
  deepseek: {
    title: "DeepSeek 官方",
    base: "https://api.deepseek.com",
    model: "deepseek-flash",
    protocol: "chat",
    key: "https://platform.deepseek.com/api_keys",
    billing: "DeepSeek 按 API 用量收费。",
  },
  openai: {
    title: "OpenAI 官方",
    base: "https://api.openai.com/v1",
    model: "gpt-5.4-mini",
    protocol: "responses",
    key: "https://platform.openai.com/api-keys",
    billing: "OpenAI API 与 ChatGPT 订阅分开计费。",
  },
  custom: {
    title: "自定义地址",
    base: "",
    model: "",
    protocol: "responses",
    billing: "费用由所填地址的服务商收取。",
  },
};
const clean = (s) => s.trim().replace(/\/+$/, "");
const control = (action, label, ico, kind = "secondary") =>
  `<button type="button" data-model="${action}" class="${kind}">${icon(ico)}${label}</button>`;

export function modelSettings(info) {
  const saved = info.connection;
  return `<section class="model-section cap" id="model-settings">
 <div class="cap-icon ${info.verified ? "ok" : ""}">${icon("workflow")}</div>
 <div class="model-main">
 <div class="spread"><h2>模型服务</h2><span id="service-state" class="model-state ${info.verified ? "ok" : ""}">${saved ? (info.verified ? "连接已验证" : "已保存 · 未测试") : "尚未设置"}</span></div>
 <p>生成复现计划和诊断运行问题时使用。阅读论文和检查仓库无需连接模型。</p>
 ${info.status === "error" ? `<p class="error">${esc(info.summary)}</p>` : ""}
 <form id="service-form" method="post" autocomplete="off">
 <fieldset class="service-pick"><legend>选择服务</legend>
 ${Object.entries(providers)
   .map(
     ([id, p]) =>
       `<label><input type="radio" name="provider" value="${id}" ${saved?.provider === id ? "checked" : ""}><span>${p.title}</span></label>`,
   )
   .join("")}
 </fieldset>
 <div class="api-fields">
 <label for="service-address">API 地址</label>
 <input id="service-address" name="address" type="url" autocomplete="off" spellcheck="false" placeholder="https://api.example.com/v1" value="${esc(saved?.address)}" maxlength="512" required aria-describedby="address-help">
 <small id="address-help">使用第三方服务时，请填该服务商提供的地址。</small>
 <div id="service-fields" ${saved ? "" : "hidden"}>
 <div class="spread key-label"><label for="service-secret">服务密钥 <span>API Key</span></label><span id="key-link"></span></div>
 <input type="password" id="service-secret" autocomplete="new-password" autocapitalize="none" spellcheck="false" maxlength="4096" aria-describedby="key-help">
 <small id="key-help">密钥用于验证你的账户，请像密码一样保管。${info.encrypted ? "在本机由当前 Windows 账户加密保存。" : "仅在本次运行期间保存。"}</small>
 <div class="catalog-command">${control("catalog", "获取可用模型", "rotate-ccw")}
 <button type="button" class="link" id="choose-another" hidden>${icon("chevron-down")}重新选择</button>
 <small id="catalog-hint">只查询列表，不发送论文。</small></div>
 <p id="catalog-status" role="status" hidden></p>
 <div id="model-catalog" hidden>
   <label class="catalog-filter">${icon("search")}<input type="search" id="catalog-filter" aria-label="筛选模型" autocomplete="off" placeholder="按名称筛选"></label>
   <div id="catalog-options" role="group" aria-label="可选模型"></div>
 </div>
 <div class="service-options">
 <label>模型名称<input name="model" placeholder="从列表选择或手动填写" maxlength="160" value="${esc(saved?.model)}" autocomplete="off" spellcheck="false"></label>
 <label id="protocol-label">接口类型<select name="protocol"><option value="responses">Responses</option><option value="chat">Chat Completions</option></select></label>
 </div>
 <details class="service-advanced"><summary>高级设置 ${icon("chevron-down")}</summary>
 <label class="stream-check"><input name="stream" type="checkbox">流式返回 <small>逐段接收模型回复</small></label></details>
 <div class="service-destination" id="destination" hidden><span>请求将发往</span> <strong></strong></div>
 <div class="model-submit">
 <button type="submit" class="primary" id="service-save">${icon("check")}保存设置</button>
 ${saved ? control("test", "测试连接", "rotate-ccw") + control("undo", "取消修改", "x") + control("forget", "移除设置", "x", "link") : ""}
 </div>
 <small id="service-fees"></small>
 </div>
 </div></form>
 <p id="service-result" role="status" hidden></p>
 </div></section>`;
}

export function bindModel(info, route, perform) {
  const panel = document.querySelector("#model-settings");
  if (!panel) return;
  const q = (id) => panel.querySelector(id);
  const form = q("form"),
    f = form.elements;
  const saved = info.connection,
    secret = q("#service-secret"),
    feedback = q("#service-result"),
    state = q("#service-state");
  const test = q("[data-model=test]");
  let verified = info.verified;
  let testing = false;
  let names = [];
  const catalog = q("#model-catalog");
  const notice = q("#catalog-status");
  const filter = q("#catalog-filter");
  const choices = q("#catalog-options");
  const fetchButton = q("[data-model=catalog]");
  const resetList = () => {
    names = [];
    filter.value = "";
    q("#choose-another").hidden = true;
    catalog.hidden = true;
    notice.hidden = true;
    choices.replaceChildren();
  };
  const showList = () => {
    const phrase = filter.value.trim().toLowerCase();
    const matching = names.filter((name) =>
      name.toLowerCase().includes(phrase),
    );
    choices.innerHTML = matching.length
      ? matching
          .map(
            (name) =>
              `<button type="button" data-choose="${esc(name)}" aria-pressed="${name === f.model.value}">${esc(name)}${name === f.model.value ? icon("check") : ""}</button>`,
          )
          .join("")
      : "<small>没有匹配的模型，试试其他关键词。</small>";
    choices.scrollTop = 0;
    notice.textContent = phrase
      ? `匹配 ${matching.length} / ${names.length} 个模型`
      : `服务返回了 ${names.length} 个模型，请选择用于生成文本的模型。`;
  };
  const payload = () => ({
    provider: f.provider.value,
    address: f.address.value.trim(),
    protocol: f.protocol.value,
    model: f.model.value.trim(),
    stream: f.stream.checked,
    key: secret.value,
    revision: saved?.revision || "",
  });
  async function fetchModels() {
    if (!f.address.reportValidity() || !secret.reportValidity()) return;
    testing = true;
    resetList();
    feedback.hidden = true;
    notice.className = "catalog-note";
    notice.hidden = false;
    notice.textContent = "正在向服务商查询模型列表…";
    const controls = [...panel.querySelectorAll("button,input,select")];
    const body = payload();
    controls.forEach((c) => (c.disabled = true));
    try {
      const result = await api("setup/model/list", { ...body, confirm: true });
      if (!panel.isConnected) return;
      if (!result.ok) throw Error(result.message);
      names = result.models;
      catalog.hidden = false;
      showList();
    } catch (e) {
      notice.className = "model-feedback problem";
      notice.textContent = e.message;
    } finally {
      controls.forEach((c) => (c.disabled = false));
      testing = false;
      update();
      if (names.length) filter.focus({ preventScroll: true });
    }
  }
  const present = (message, failed = false) => {
    feedback.hidden = false;
    feedback.className = failed ? "model-feedback problem" : "model-feedback";
    feedback.setAttribute("role", failed ? "alert" : "status");
    feedback.textContent = message;
  };
  const run = (fn) =>
    perform(async () => {
      try {
        await fn();
      } catch (err) {
        present(err.message, true);
      }
    });
  function update() {
    const id = f.provider.value;
    const preset = providers[id];
    q("#service-fields").hidden = !preset;
    if (!preset) return;
    const base = clean(f.address.value);
    const reuse =
      saved && saved.provider === id && base === clean(saved.address);
    const unchanged =
      reuse &&
      f.model.value.trim() === saved.model &&
      f.protocol.value === saved.protocol &&
      f.stream.checked === saved.stream &&
      !secret.value;
    secret.required = !reuse;
    secret.placeholder = reuse ? "已保存，留空继续使用" : "粘贴这个服务的密钥";
    q("#protocol-label").hidden = id === "deepseek";
    q("#key-link").innerHTML = preset.key
      ? external(preset.key, "获取官方密钥")
      : "在服务商后台创建";
    q("#address-help").textContent =
      id === "custom"
        ? "支持基础地址和完整的请求地址。请确认服务商可信，生成计划会发送论文和仓库信息。"
        : "这是" +
          preset.title +
          "地址。使用第三方服务时，请改填服务商提供的地址。";
    const dest = q("#destination");
    dest.hidden = true;
    q("#catalog-hint").textContent = "只查询列表，不发送论文。";
    try {
      const url = new URL(base);
      if (
        !url.username &&
        !url.password &&
        !url.search &&
        !url.hash &&
        /^https?:$/.test(url.protocol)
      ) {
        const suffix =
          f.protocol.value === "responses" ? "/responses" : "/chat/completions";
        const path =
          url.pathname === "/" && id === "deepseek"
            ? ""
            : url.pathname === "/"
              ? "/v1"
              : url.pathname.replace(/\/(responses|chat\/completions)$/, "");
        dest.querySelector("strong").textContent = url.origin + path + suffix;
        q("#catalog-hint").textContent =
          `仅向 ${url.host} 查询列表，不发送论文。`;
        dest.hidden = false;
      }
    } catch {}
    q("#service-save").hidden = !!unchanged;
    q("#service-save").disabled = !f.model.value.trim();
    fetchButton.classList.toggle("primary", !f.model.value.trim());
    fetchButton.classList.toggle("secondary", !!f.model.value.trim());
    if (saved) {
      test.hidden = !unchanged;
      q("[data-model=undo]").hidden = !!unchanged;
      q("[data-model=forget]").hidden = !unchanged;
    }
    state.textContent = unchanged
      ? verified
        ? "连接已验证"
        : "已保存 · 未测试"
      : saved
        ? "修改未保存"
        : "尚未设置";
    state.classList.toggle("ok", !!(verified && unchanged));
    q(".cap-icon").classList.toggle("ok", !!(verified && unchanged));
    q("#service-fees").textContent =
      (unchanged
        ? "测试发送一次简短问候，可能收费，不发送论文。"
        : "保存不联网。") + preset.billing;
  }
  function select(id) {
    resetList();
    const info = saved?.provider === id ? saved : null;
    const preset = providers[id];
    f.provider.value = id;
    f.address.value = info?.address || preset.base;
    f.model.value = info?.model || preset.model;
    f.protocol.value = info?.protocol || preset.protocol;
    f.stream.checked = info?.stream ?? f.protocol.value === "responses";
    secret.value = "";
    feedback.hidden = true;
    update();
  }
  if (saved) select(saved.provider);
  if (info.busy)
    panel
      .querySelectorAll("button,input,select")
      .forEach((el) => (el.disabled = true));
  form.addEventListener("input", (e) => {
    if (e.target === filter) return showList();
    if (e.target === secret || e.target.name === "address") resetList();
    if (e.target.name === "model" && !catalog.hidden) catalog.hidden = true;
    feedback.hidden = true;
    if (e.target.name === "provider") return select(e.target.value);
    if (e.target.name === "address") {
      const base = clean(f.address.value);
      if (
        !f.provider.value ||
        (f.provider.value !== "custom" &&
          base !== providers[f.provider.value].base)
      ) {
        if (f.provider.value && f.provider.value !== "custom")
          f.model.value = "";
        f.provider.value = "custom";
        f.protocol.value = "responses";
        f.stream.checked = true;
      }
      secret.value = "";
      const protocol = base.endsWith("/responses")
        ? "responses"
        : base.endsWith("/chat/completions")
          ? "chat"
          : "";
      if (protocol) {
        f.protocol.value = protocol;
        f.stream.checked = protocol === "responses";
      }
    }
    if (e.target.name === "protocol")
      f.stream.checked = f.protocol.value === "responses";
    update();
  });
  filter.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === "ArrowDown") {
      e.preventDefault();
      const first = choices.querySelector("button");
      if (e.key === "Enter" && choices.querySelectorAll("button").length === 1)
        first.click();
      else first?.focus();
    }
  });
  choices.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      (e.key === "ArrowDown"
        ? e.target.nextElementSibling
        : e.target.previousElementSibling || filter
      )?.focus();
    }
  });
  choices.addEventListener("click", (e) => {
    const choice = e.target.closest("[data-choose]");
    if (!choice) return;
    f.model.value = choice.dataset.choose;
    catalog.hidden = true;
    q("#choose-another").hidden = false;
    notice.textContent = "已选择模型，保存后可测试连接。";
    feedback.hidden = true;
    update();
    f.model.focus({ preventScroll: true });
  });
  q("#choose-another").addEventListener("click", () => {
    filter.value = "";
    catalog.hidden = false;
    showList();
    filter.focus();
  });
  fetchButton.addEventListener("click", () => {
    if (!testing) run(fetchModels);
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    if (testing || !f.provider.value || q("#service-save").hidden) return;
    if (!f.model.value.trim())
      return present("请点击「获取可用模型」选择，或手动填写名称。", true);
    run(async () => {
      await api("setup/model/save", payload());
      secret.value = "";
      if (panel.isConnected) await route(true);
    });
  });
  panel.addEventListener("click", (e) => {
    const el = e.target.closest("[data-model]");
    if (!el || !saved || testing) return;
    const action = el.dataset.model;
    if (action === "undo") return select(saved.provider);
    if (action === "test" && !test.hidden)
      return run(async () => {
        testing = true;
        const controls = [...panel.querySelectorAll("button,input,select")];
        controls.forEach((c) => (c.disabled = true));
        state.textContent = "正在测试";
        state.classList.remove("ok");
        present("正在等待模型回复…");
        try {
          const result = await api("setup/model/test", {
            revision: saved.revision,
            confirm: true,
          });
          if (!panel.isConnected) return;
          verified = result.ok;
          update();
          if (!verified) {
            state.textContent = "连接未通过";
            const hint =
              saved.provider !== "custom"
                ? " 如果密钥来自第三方，请选择「自定义地址」并填写该服务的 API 地址。"
                : "";
            present(result.message + hint, true);
          } else present("模型已回复，可以生成复现计划。");
        } catch (error) {
          state.textContent = "未确认连接";
          throw error;
        } finally {
          controls.forEach((c) => (c.disabled = false));
          testing = false;
        }
      });
    if (action === "forget") {
      popup(
        "移除本机设置？",
        `<p>将移除本机为 ${esc(saved.label)} 保存的密钥和地址，保留所有论文任务。</p>
     <div class="actions"><button class="secondary" data-click="close">取消</button><button class="danger" id="confirm-forget">确认移除</button></div>`,
      );
      document.querySelector("#confirm-forget").onclick = () =>
        run(async () => {
          document.querySelector("#dialog").close();
          await api("setup/model/forget", { revision: saved.revision });
          await route(true);
          notify("已移除本机保存的模型设置。");
        });
    }
  });
}
