"use strict";

(() => {
  const sp = window.SysPilot;
  if (!sp) return;
  const { $, el, formatDuration, fetchJson, announce } = sp;

  const shState = {
    initialized: false,
    isLoading: false,
    allStartup: [],
    filterTimer: null,
  };

  function setError(message) {
    const banner = $("sh-error");
    if (message) {
      $("sh-error-msg").textContent = message;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  function statusBadge(status) {
    const map = {
      healthy: { text: "Healthy", cls: "badge-ok" },
      ok: { text: "Healthy", cls: "badge-ok" },
      warning: { text: "Review", cls: "badge-warn" },
      attention: { text: "Attention", cls: "badge-warn" },
      critical: { text: "Critical", cls: "badge-high" },
      unavailable: { text: "Unavailable", cls: "badge-neutral" },
    };
    return map[status] || { text: status || "Unknown", cls: "badge-neutral" };
  }

  function renderSummary(data) {
    const overall = statusBadge(data.overallStatus);
    const pill = $("sh-overall-badge");
    pill.textContent = overall.text;
    pill.className = `badge ${overall.cls}`;

    const areas = data.attentionAreas || [];
    $("sh-overall-note").textContent = areas.length
      ? `Attention suggested for: ${areas.join(", ")}. Read-only overview.`
      : "All readable dimensions are within healthy thresholds.";

    const grid = $("sh-dimensions");
    grid.replaceChildren();
    const labels = {
      cpu: "CPU",
      memory: "Memory (RAM)",
      storage: "Storage",
      battery: "Battery",
      network: "Network",
      startup: "Startup Entries",
      services: "Windows Services",
    };

    Object.entries(data.dimensions || {}).forEach(([key, dim]) => {
      const box = el("div", "sh-dim-card");
      const head = el("div", "sh-dim-head");
      head.appendChild(el("span", "eyebrow", labels[key] || key));
      const b = statusBadge(dim.status);
      head.appendChild(el("span", `badge ${b.cls}`, b.text));
      box.appendChild(head);
      box.appendChild(el("p", "sh-dim-summary", dim.summary));
      box.appendChild(el("span", "meta-mono", `Source: ${dim.source}`));
      grid.appendChild(box);
    });

    const boot = data.boot;
    if (boot) {
      $("sh-boot-time").textContent = new Date(boot.bootTime).toLocaleString();
      $("sh-uptime").textContent = formatDuration(boot.uptimeSeconds);
      $("sh-boot-dur").textContent = boot.bootDurationMs != null
        ? `${(boot.bootDurationMs / 1000).toFixed(2)}s`
        : "Unavailable";
      $("sh-boot-source").textContent = boot.bootPerformanceSource;
      $("sh-boot-note").textContent = boot.bootPerformanceNote;
    }
  }

  function renderStartupTable() {
    const query = $("sh-startup-filter").value.trim().toLowerCase();
    const tbody = $("sh-startup-tbody");
    tbody.replaceChildren();

    const filtered = shState.allStartup.filter((e) => {
      if (!query) return true;
      return (
        e.name.toLowerCase().includes(query)
        || e.source.toLowerCase().includes(query)
        || e.verified.executable.toLowerCase().includes(query)
        || e.verified.locationCategory.toLowerCase().includes(query)
      );
    });

    if (!filtered.length) {
      const tr = document.createElement("tr");
      const td = el("td", "empty-cell", query ? `No startup entries match "${query}".` : "No startup entries detected.");
      td.colSpan = 6;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    filtered.forEach((entry) => {
      const tr = document.createElement("tr");
      const nameTd = el("td", "proc-name", entry.name);
      nameTd.title = entry.name;
      tr.appendChild(nameTd);

      tr.appendChild(el("td", "mono-cell", entry.source));

      const statusTd = document.createElement("td");
      const en = entry.verified.enabledStatus;
      const enCls = en === "enabled" ? "badge-ok" : en === "disabled" ? "badge-neutral" : "badge-warn";
      statusTd.appendChild(el("span", `badge ${enCls}`, en));
      tr.appendChild(statusTd);

      const locText = entry.verified.exists === false
        ? `${entry.verified.locationCategory} (missing)`
        : `${entry.verified.executable} · ${entry.verified.locationCategory}`;
      const locTd = el("td", "mono-cell proc-name", locText);
      locTd.title = locText;
      tr.appendChild(locTd);

      const estTd = document.createElement("td");
      const estCls = entry.reviewStatus === "review" ? "badge-warn" : "badge-neutral";
      estTd.appendChild(el("span", `badge ${estCls}`, entry.estimatedImpact));
      tr.appendChild(estTd);

      const noteTd = el("td", "sh-note-cell", entry.explanation);
      noteTd.title = entry.explanation;
      tr.appendChild(noteTd);

      tbody.appendChild(tr);
    });
  }

  function renderStartup(data) {
    shState.allStartup = data.entries || [];
    const c = data.counts || {};
    $("sh-startup-total").textContent = String(c.total ?? 0);
    $("sh-startup-enabled").textContent = String(c.enabled ?? 0);
    $("sh-startup-disabled").textContent = String(c.disabled ?? 0);
    $("sh-startup-flagged").textContent = String(c.flagged ?? 0);
    $("sh-startup-source").textContent = data.source || "unavailable";
    $("sh-startup-rules").textContent = data.rulesNote || "";
    renderStartupTable();
  }

  function renderServices(data) {
    const c = data.counts || {};
    $("sh-svc-running").textContent = String(c.running ?? 0);
    $("sh-svc-stopped").textContent = String(c.stopped ?? 0);
    $("sh-svc-disabled").textContent = String(c.disabled ?? 0);
    $("sh-svc-auto").textContent = String(c.autoStopped ?? 0);
    $("sh-svc-summary").textContent = `Showing ${(data.services || []).length} of ${data.matched ?? 0} matching services (${c.total ?? 0} total).`;

    const tbody = $("sh-svc-tbody");
    tbody.replaceChildren();
    const rows = data.services || [];
    if (!rows.length) {
      const tr = document.createElement("tr");
      const td = el("td", "empty-cell", "No matching Windows services.");
      td.colSpan = 4;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    rows.forEach((svc) => {
      const tr = document.createElement("tr");
      const nameTd = el("td", "proc-name", svc.displayName);
      nameTd.title = `${svc.displayName} (${svc.name})`;
      tr.appendChild(nameTd);

      const stTd = document.createElement("td");
      const stCls = svc.status === "running" ? "badge-ok" : svc.flag ? "badge-warn" : "badge-neutral";
      stTd.appendChild(el("span", `badge ${stCls}`, svc.status));
      tr.appendChild(stTd);

      tr.appendChild(el("td", "mono-cell", svc.startType));

      const descText = svc.note ? `${svc.note} ${svc.description}` : svc.description;
      const descTd = el("td", "sh-note-cell", descText);
      descTd.title = descText;
      tr.appendChild(descTd);

      tbody.appendChild(tr);
    });
  }

  async function loadServices() {
    const status = $("sh-svc-status").value;
    const q = $("sh-svc-filter").value.trim();
    const params = new URLSearchParams({ status, limit: "150" });
    if (q) params.set("q", q);
    const data = await fetchJson(`/api/services?${params.toString()}`);
    renderServices(data);
  }

  async function loadAll() {
    if (shState.isLoading) return;
    shState.isLoading = true;
    const btn = $("sh-refresh");
    btn.disabled = true;
    btn.textContent = "Loading…";

    const [sumRes, stRes, svcRes] = await Promise.allSettled([
      fetchJson("/api/health/summary"),
      fetchJson("/api/startup/entries"),
      fetchJson(`/api/services?status=${encodeURIComponent($("sh-svc-status").value)}&limit=150${$("sh-svc-filter").value.trim() ? `&q=${encodeURIComponent($("sh-svc-filter").value.trim())}` : ""}`),
    ]);

    const errors = [];
    if (sumRes.status === "fulfilled") renderSummary(sumRes.value);
    else errors.push(`Summary: ${sumRes.reason.message}`);

    if (stRes.status === "fulfilled") renderStartup(stRes.value);
    else errors.push(`Startup: ${stRes.reason.message}`);

    if (svcRes.status === "fulfilled") renderServices(svcRes.value);
    else errors.push(`Services: ${svcRes.reason.message}`);

    setError(errors.length ? errors.join(" · ") : null);
    shState.isLoading = false;
    btn.disabled = false;
    btn.textContent = "Refresh";
  }

  function onActivate() {
    if (!shState.initialized) {
      shState.initialized = true;
      $("sh-refresh").addEventListener("click", () => {
        loadAll().then(() => announce("System health refreshed."));
      });
      $("sh-startup-filter").addEventListener("input", renderStartupTable);
      $("sh-svc-status").addEventListener("change", () => loadServices().catch((e) => setError(e.message)));
      $("sh-svc-filter").addEventListener("input", () => {
        if (shState.filterTimer !== null) window.clearTimeout(shState.filterTimer);
        shState.filterTimer = window.setTimeout(() => {
          loadServices().catch((e) => setError(e.message));
        }, 200);
      });
    }
    loadAll();
  }

  window.SysPilotHealth = { onActivate };
})();
