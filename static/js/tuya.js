/* Tuya connection pages: live state, checks, data-centre finder, call meter */
(function () {
  const $ = (id) => document.getElementById(id);
  const csrf = () => document.querySelector("[name=csrfmiddlewaretoken]")?.value
    || (document.cookie.match(/csrftoken=([^;]+)/) || [])[1] || "";
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; };

  async function post(url, data) {
    const r = await fetch(url, { method: "POST", headers: { "X-CSRFToken": csrf() }, body: data });
    if (!r.ok || !(r.headers.get("content-type") || "").includes("json")) throw new Error("bad answer");
    return r.json();
  }
  function showSteps(steps) {
    $("tuyaSteps").replaceChildren(...steps.map((s) => {
      const li = el("li", "eg-step " + s.state);
      li.append(el("b", "", s.title));
      if (s.detail) li.append(el("div", "small text-muted", s.detail));
      if (s.fix) li.append(el("div", "small", s.fix));
      return li;
    }));
  }
  async function busy(btn, text, job) {
    const old = btn.innerHTML;
    btn.disabled = true; btn.textContent = text;
    try { await job(); } catch (e) {
      showSteps([{ state: "fail", title: "No answer from EasyGuard", fix: "Reload the page and try again." }]);
    } finally { btn.disabled = false; btn.innerHTML = old; }
  }

  // ---------- settings page
  const hero = $("tuyaHero");
  if (hero) {
    const t = (k) => document.querySelector(`[data-t="${k}"]`);
    const refresh = async () => {
      if (document.hidden) return;
      try {
        const s = await (await fetch(hero.dataset.status)).json();
        hero.dataset.level = s.level; hero.dataset.push = s.push.level;
        t("title").textContent = s.title;
        t("detail").textContent = s.detail; t("detail").hidden = !s.detail;
        t("ago").textContent = s.ago === null ? "\u00a0" : s.ago < 3 ? "checked just now" : `checked ${s.ago < 120 ? s.ago + " s" : Math.round(s.ago / 60) + " min"} ago`;
        if (s.total) t("devices").textContent = `${s.responded} / ${s.total}`;
        t("push").textContent = s.push.title; t("pushDetail").textContent = s.push.detail;
      } catch (e) { /* next round */ }
    };
    refresh(); setInterval(refresh, 5000);
    $("tuyaCheck").addEventListener("click", (e) => busy(e.currentTarget, "Checking…", async () => {
      showSteps((await post(e.target.dataset.url)).steps); $("tuyaChecked").textContent = "Checked just now";
    }));
    const modal = $("tuyaModal");
    if (modal) document.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", () => {
      const f = modal.querySelector("form");
      f.reset();
      f.elements.action.value = b.dataset.act; f.elements.account.value = b.dataset.id || "";
      $("tuyaModalTitle").textContent = b.dataset.title;
      modal.querySelector("[data-m=text]").textContent = b.dataset.text;
      modal.querySelector("[data-m=force]").hidden = !b.dataset.force;
      bootstrap.Modal.getOrCreateInstance(modal).show();
    }));
    if (modal) modal.addEventListener("shown.bs.modal", () => $("tuyaPw").focus());
  }

  // ---------- account form
  const form = $("tuyaForm");
  if (!form) return;
  const send = (what) => {
    const d = new FormData(form);
    d.delete("confirm_password"); d.append("what", what);
    return post(form.dataset.try, d);
  };
  const problem = (r) => { if (r.error) showSteps([{ state: "fail", title: r.error }]); return r.error; };

  $("tuyaTest").addEventListener("click", (e) => busy(e.currentTarget, "Testing…", async () => {
    const r = await send("test");
    if (!problem(r)) { showSteps(r.steps); $("tuyaChecked").textContent = "Nothing has been saved yet."; }
  }));
  $("tuyaFind").addEventListener("click", (e) => busy(e.currentTarget, "Asking all six…", async () => {
    const r = await send("find");
    if (problem(r)) return;
    r.centres.forEach((c) => {
      const card = form.querySelector(`[data-centre="${c.key}"]`);
      card.classList.toggle("hit", c.score >= 2); card.classList.toggle("miss", !c.score);
      card.querySelector("em").textContent = c.note;
    });
    const best = r.centres[0];
    if (best.score) {
      form.querySelector(`[name=data_centre][value="${best.key}"]`).checked = true; centre();
      showSteps([{ state: best.score >= 2 ? "ok" : "warn", title: `${best.name} selected`, detail: best.note }]);
    } else {
      showSteps([{ state: "fail", title: "No data centre accepts these keys", fix: "Copy the Access ID and Access Secret again from the project's Overview page." }]);
    }
  }));
  function centre() { $("tuyaCustom").hidden = form.elements.data_centre.value !== "custom"; }
  form.querySelectorAll("[name=data_centre]").forEach((r) => r.addEventListener("change", centre));
  centre();

  function meter() {
    const poll = Math.max(+$("fPoll").value || 5, 5), plan = Math.max(+$("fPlan").value || 1, 1);
    const groups = Math.ceil(Math.max(+form.dataset.devices, 1) / 20);
    const calls = groups * Math.ceil(2592000 / poll), over = calls > plan;
    const m = $("tuyaMeter");
    m.classList.toggle("over", over); m.firstElementChild.style.width = Math.min(100, calls * 100 / plan) + "%";
    const need = Math.ceil(2592000 * groups / plan / 10) * 10, max = +$("fPoll").max;
    $("tuyaMeterText").textContent = `About ${calls.toLocaleString("en")} calls a month for ${form.dataset.devices} device(s). ` +
      (!over ? "Fits your plan." : need <= max ? `Too many: the plan would run out after about ${Math.max(1, Math.floor(30 * plan / calls))} day(s). Use ${need} seconds or more.`
        : "Too many for this plan at any allowed interval. You need a larger Tuya plan.");
  }
  ["fPoll", "fPlan"].forEach((i) => $(i).addEventListener("input", meter));
  meter();
})();
