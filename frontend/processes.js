"use strict";

(() => {
  const sp = window.SysPilot;
  if (!sp) return;
  const { $, el, formatBytes, fetchJson, announce } = sp;

  const CHART_W = 560;
  const CHART_H = 120;
  const CHART_PAD = 8;

  const piState = {
    initialized: false,
    tracked: new Set(),
    isLoading: false,
    confirmingClear: false,
  };

  function setPiError(message) {
    const banner = $("pi-error");
    if (message) {
      $("pi-error-msg").textContent = message;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  function severityBadge(severity) {
    if (severity === "high") return { text: "High", cls: "badge badge-high" };
    if (severity === "elevated") return { text: "Elevated", cls: "badge badge-warn" };
    return { text: "Normal", cls: "badge badge-ok" };
  }

  function renderThresholds(t) {
    $("pi-thresholds").textContent =
      `Rules: Elevated CPU ≥ ${t.cpuElevatedPercent}% · High CPU ≥ ${t.cpuHighPercent}% (per-core sum) · ` +
      `Elevated RAM ≥ ${t.memoryElevatedPercent}% or ${formatBytes(t.memoryElevatedMb * 1024 * 1024)} · ` +
      `High RAM ≥ ${t.memoryHighPercent}% or ${formatBytes(t.memoryHighMb * 1024 * 1024)}`;
  }

  function renderFlagged(flagged) {
    const list = $("pi-flagged-list");
    list.replaceChildren();
    if (!flagged.length) {
      list.appendChild(
        el("p", "section-sub", "No active processes currently exceed CPU or memory thresholds (System Idle Process excluded).")
      );
      return;
    }

    flagged.forEach((proc) => {
      const card = el("div", "flagged-item");
      const top = el("div", "flagged-head");
      const title = el("strong", "", `${proc.name} (PID ${proc.pid})`);
      const b = severityBadge(proc.severity);
      top.appendChild(title);
      top.appendChild(el("span", b.cls, b.text));
      card.appendChild(top);
      card.appendChild(el("p", "section-sub", proc.explanation));
      list.appendChild(card);
    });
  }

  function renderTopTable(procs) {
    const tbody = $("pi-top-tbody");
    tbody.replaceChildren();
    if (!procs.length) {
      const tr = document.createElement("tr");
      const td = el("td", "empty-cell", "No process data returned.");
      td.colSpan = 7;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    procs.forEach((proc) => {
      const tr = document.createElement("tr");
      tr.appendChild(el("td", "num mono-cell", proc.pid));

      const nameTd = el("td", "proc-name", proc.name);
      nameTd.title = proc.name;
      tr.appendChild(nameTd);

      tr.appendChild(el("td", "num mono-cell", `${proc.cpuPercent.toFixed(1)}%`));
      tr.appendChild(el("td", "num mono-cell", `${proc.cpuNormalizedPercent.toFixed(1)}%`));
      tr.appendChild(el("td", "num mono-cell", `${proc.memoryMb.toFixed(1)} MB (${proc.memoryPercent.toFixed(1)}%)`));

      const sevTd = document.createElement("td");
      const b = severityBadge(proc.severity);
      const pill = el("span", b.cls, b.text);
      pill.title = proc.explanation;
      sevTd.appendChild(pill);
      tr.appendChild(sevTd);

      const actTd = document.createElement("td", "num");
      const isTracked = piState.tracked.has(proc.name.toLowerCase());
      const btn = el("button", isTracked ? "btn btn-secondary btn-sm" : "btn btn-primary btn-sm", isTracked ? "Untrack" : "Track");
      btn.type = "button";
      btn.addEventListener("click", () => toggleTrack(proc.name, isTracked));
      actTd.appendChild(btn);
      tr.appendChild(actTd);

      tbody.appendChild(tr);
    });
  }

  function renderHistorySelect(trackedNames) {
    const select = $("hist-process");
    const previous = select.value;
    select.replaceChildren();

    const allOpt = el("option", "", "All tracked processes");
    allOpt.value = "";
    select.appendChild(allOpt);

    trackedNames.forEach((name) => {
      const opt = el("option", "", name);
      opt.value = name;
      select.appendChild(opt);
    });

    if (previous && trackedNames.includes(previous)) {
      select.value = previous;
    } else if (!previous && trackedNames.length === 1) {
      select.value = trackedNames[0];
    }
  }

  function renderTrendSvg(lineId, samples, field, maxValue) {
    const line = $(lineId);
    if (!samples.length) {
      line.setAttribute("points", "");
      return;
    }
    const usableH = CHART_H - CHART_PAD * 2;
    const denom = Math.max(1, maxValue);
    const coords = samples.map((s, i) => {
      const x = samples.length === 1
        ? CHART_W / 2
        : (i / (samples.length - 1)) * CHART_W;
      const val = Math.max(0, Number(s[field]) || 0);
      const y = CHART_PAD + usableH * (1 - Math.min(1, val / denom));
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    line.setAttribute("points", coords.join(" "));
  }

  function renderHistory(data) {
    piState.tracked = new Set(data.tracked.map((n) => n.toLowerCase()));
    renderHistorySelect(data.tracked);

    const summary = $("hist-summary");
    const samples = data.samples || [];
    const selected = $("hist-process").value;

    if (!data.tracked.length) {
      summary.textContent = "No processes tracked yet. Click Track next to any process above to record SQLite history.";
      renderTrendSvg("hist-cpu-line", [], "cpuPercent", 100);
      renderTrendSvg("hist-mem-line", [], "memoryMb", 100);
      $("hist-scale").textContent = "—";
      $("hist-samples-count").textContent = "0 samples";
      return;
    }

    if (!samples.length) {
      summary.textContent = `Tracking ${data.tracked.length} process(es). Waiting for recorded samples (click Record sample or wait 10s during polling).`;
      renderTrendSvg("hist-cpu-line", [], "cpuPercent", 100);
      renderTrendSvg("hist-mem-line", [], "memoryMb", 100);
      $("hist-scale").textContent = "—";
      $("hist-samples-count").textContent = "0 samples";
      return;
    }

    const filtered = selected ? samples.filter((s) => s.name === selected) : samples;
    const maxCpu = Math.max(100, ...filtered.map((s) => s.cpuPercent));
    const maxMem = Math.max(64, ...filtered.map((s) => s.memoryMb));
    renderTrendSvg("hist-cpu-line", filtered, "cpuPercent", maxCpu);
    renderTrendSvg("hist-mem-line", filtered, "memoryMb", maxMem);

    const latest = filtered[filtered.length - 1];
    summary.textContent = latest
      ? `Latest: ${latest.name} (PID ${latest.pid}) · CPU ${latest.cpuPercent.toFixed(1)}% · RAM ${latest.memoryMb.toFixed(1)} MB`
      : `${filtered.length} recorded sample(s)`;
    $("hist-scale").textContent = `Scale: CPU 0–${maxCpu.toFixed(0)}% · RAM 0–${maxMem.toFixed(0)} MB`;
    $("hist-samples-count").textContent = `${filtered.length} sample${filtered.length === 1 ? "" : "s"}`;
  }

  async function loadHistory() {
    const selected = $("hist-process").value;
    const params = new URLSearchParams({ limit: "120" });
    if (selected) params.set("name", selected);
    const data = await fetchJson(`/api/processes/history?${params.toString()}`);
    renderHistory(data);
  }

  async function loadIntelligence() {
    if (piState.isLoading) return;
    piState.isLoading = true;
    const sortBy = $("pi-sort").value;
    const btn = $("pi-refresh");
    btn.disabled = true;
    btn.textContent = "Loading…";

    try {
      const [intelRes, histRes] = await Promise.allSettled([
        fetchJson(`/api/processes/intelligence?sortBy=${encodeURIComponent(sortBy)}`),
        fetchJson(`/api/processes/history?limit=120${$("hist-process").value ? `&name=${encodeURIComponent($("hist-process").value)}` : ""}`),
      ]);

      if (histRes.status === "fulfilled") {
        renderHistory(histRes.value);
      }

      if (intelRes.status === "fulfilled") {
        const data = intelRes.value;
        renderThresholds(data.thresholds);
        renderFlagged(data.flaggedProcesses);
        renderTopTable(data.topProcesses);
        $("pi-meta").textContent = `${data.totalProcesses} readable processes · ${data.logicalCores} logical cores`;
        setPiError(null);
      } else {
        setPiError(`Process intelligence failed: ${intelRes.reason.message}`);
      }
    } catch (err) {
      setPiError(err.message);
    } finally {
      piState.isLoading = false;
      btn.disabled = false;
      btn.textContent = "Refresh";
    }
  }

  async function toggleTrack(name, currentlyTracked) {
    try {
      if (currentlyTracked) {
        await fetchJson(`/api/processes/history/track/${encodeURIComponent(name)}`, { method: "DELETE" });
        announce(`Stopped tracking ${name}.`);
      } else {
        await fetchJson("/api/processes/history/track", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ name }),
        });
        announce(`Tracking ${name}.`);
      }
      await loadIntelligence();
    } catch (err) {
      setPiError(`Tracking update failed: ${err.message}`);
    }
  }

  async function recordSampleNow() {
    const btn = $("hist-record");
    btn.disabled = true;
    try {
      const res = await fetchJson("/api/processes/history/sample", { method: "POST" });
      await loadHistory();
      setPiError(null);
      announce(res.inserted > 0 ? `Recorded ${res.inserted} sample(s).` : "No new sample recorded (track a process or wait 10s).");
    } catch (err) {
      setPiError(`Sample recording failed: ${err.message}`);
    } finally {
      btn.disabled = false;
    }
  }

  function resetClearConfirm() {
    piState.confirmingClear = false;
    $("hist-clear-confirm").hidden = true;
    $("hist-clear").hidden = false;
  }

  async function clearHistoryConfirmed() {
    try {
      const res = await fetchJson("/api/processes/history?confirm=true", { method: "DELETE" });
      resetClearConfirm();
      await loadHistory();
      setPiError(null);
      announce(`Cleared ${res.deletedSamples} stored samples.`);
    } catch (err) {
      setPiError(`Clear history failed: ${err.message}`);
    }
  }

  function onActivate() {
    if (!piState.initialized) {
      piState.initialized = true;
      $("pi-refresh").addEventListener("click", loadIntelligence);
      $("pi-sort").addEventListener("change", loadIntelligence);
      $("hist-process").addEventListener("change", () => loadHistory().catch((e) => setPiError(e.message)));
      $("hist-record").addEventListener("click", recordSampleNow);
      $("hist-clear").addEventListener("click", () => {
        piState.confirmingClear = true;
        $("hist-clear").hidden = true;
        $("hist-clear-confirm").hidden = false;
      });
      $("hist-clear-cancel").addEventListener("click", resetClearConfirm);
      $("hist-clear-yes").addEventListener("click", clearHistoryConfirmed);
    }
    loadIntelligence();
  }

  window.SysPilotProcesses = { onActivate };
})();
