"use strict";

(() => {
  const sp = window.SysPilot;
  if (!sp) return;
  const { $, el, levelForPercent, fetchJson, announce } = sp;

  const POLL_MS = 5000;
  const CHART_W = 560;
  const CHART_H = 120;
  const CHART_PAD = 8;

  const pfState = {
    initialized: false,
    active: false,
    timerId: null,
    isFetching: false,
    procView: "cpu",
    lastProcs: null,
  };

  function setError(message) {
    const banner = $("pf-error");
    if (message) {
      $("pf-error-msg").textContent = message;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  function setBadge(id, text, cls) {
    const node = $(id);
    node.textContent = text;
    node.className = `badge ${cls}`;
  }

  function stopPoll() {
    if (pfState.timerId !== null) {
      window.clearTimeout(pfState.timerId);
      pfState.timerId = null;
    }
  }

  function schedulePoll() {
    stopPoll();
    if (!pfState.active || document.hidden) return;
    pfState.timerId = window.setTimeout(loadAll, POLL_MS);
  }

  function renderTelemetry(data) {
    const cpu = data.cpu;
    const cpuPatternMap = {
      normal: { text: "Normal", cls: "badge-ok" },
      spike: { text: "Temp. Spike", cls: "badge-warn" },
      sustained: { text: "Sustained High", cls: "badge-high" },
    };
    const cp = cpuPatternMap[cpu.loadPattern] || cpuPatternMap.normal;
    setBadge("pf-cpu-badge", cp.text, cp.cls);
    $("pf-cpu-val").textContent = `${cpu.percent.toFixed(1)}%`;
    $("pf-cpu-bar").value = Math.max(0, Math.min(100, cpu.percent));
    $("pf-cpu-bar").className = `meter ${levelForPercent(cpu.percent).meter}`;
    const freqText = cpu.frequencyMhz ? `${(cpu.frequencyMhz / 1000).toFixed(2)} GHz` : "Freq unavailable";
    $("pf-cpu-meta").textContent = `${freqText} · ${cpu.physicalCores ?? "—"}C / ${cpu.logicalCores}T`;
    $("pf-temp-val").textContent = cpu.temperatureAvailable && cpu.temperatureC != null
      ? `${cpu.temperatureC.toFixed(1)} °C`
      : "Unavailable";
    $("pf-temp-note").textContent = cpu.temperatureNote;

    const mem = data.memory;
    const memMap = {
      normal: { text: "Normal", cls: "badge-ok" },
      elevated: { text: "Elevated", cls: "badge-warn" },
      sustained: { text: "Sustained Pressure", cls: "badge-high" },
    };
    const mp = memMap[mem.pressure] || memMap.normal;
    setBadge("pf-mem-badge", mp.text, mp.cls);
    $("pf-mem-val").textContent = `${mem.percent.toFixed(1)}%`;
    $("pf-mem-bar").value = Math.max(0, Math.min(100, mem.percent));
    $("pf-mem-bar").className = `meter ${levelForPercent(mem.percent).meter}`;
    $("pf-mem-meta").textContent = `${mem.usedGb.toFixed(2)} GB (${mem.usedMb.toFixed(0)} MB) used / ${mem.totalGb.toFixed(2)} GB total`;
    $("pf-mem-avail").textContent = `${mem.availableGb.toFixed(2)} GB (${mem.availableMb.toFixed(0)} MB) available`;

    const disk = data.disk;
    if (disk.throughputAvailable) {
      setBadge("pf-disk-badge", "Live delta", "badge-ok");
      $("pf-disk-read").textContent = `${disk.readMbPerSec.toFixed(2)} MB/s`;
      $("pf-disk-write").textContent = `${disk.writeMbPerSec.toFixed(2)} MB/s`;
      $("pf-disk-iops").textContent = `${disk.readIops.toFixed(1)} R / ${disk.writeIops.toFixed(1)} W IOPS`;
      $("pf-disk-note").textContent = disk.responseTimeNote;
    } else {
      setBadge("pf-disk-badge", "Baseline", "badge-neutral");
      $("pf-disk-read").textContent = "—";
      $("pf-disk-write").textContent = "—";
      $("pf-disk-iops").textContent = "Warming up…";
      $("pf-disk-note").textContent = disk.throughputNote || disk.responseTimeNote;
    }

    const capWrap = $("pf-capacity-strip");
    capWrap.replaceChildren();
    (disk.capacityVolumes || []).forEach((v) => {
      capWrap.appendChild(
        el("span", "badge badge-neutral", `Capacity ${v.mountpoint} ${v.percent.toFixed(1)}% (${v.freeGb.toFixed(1)} GB free)`)
      );
    });

    // Per-core CPU grid
    const grid = $("pf-cores-grid");
    grid.replaceChildren();
    (cpu.perCorePercent || []).forEach((pct, idx) => {
      const tile = el("div", "core-tile");
      const top = el("div", "core-top");
      top.appendChild(el("span", "core-name", `Core ${idx}`));
      top.appendChild(el("span", "core-val", `${pct.toFixed(0)}%`));
      const bar = document.createElement("progress");
      bar.className = `meter ${levelForPercent(pct).meter}`;
      bar.max = 100;
      bar.value = Math.max(0, Math.min(100, pct));
      bar.setAttribute("aria-label", `Core ${idx} utilization`);
      tile.appendChild(top);
      tile.appendChild(bar);
      grid.appendChild(tile);
    });

    $("pf-updated").textContent = `Updated ${new Date(data.timestamp).toLocaleTimeString()}`;
  }

  function renderRecommendations(recs) {
    const wrap = $("pf-recs");
    wrap.replaceChildren();
    const badgeMap = {
      healthy: { text: "Healthy", cls: "badge-ok" },
      info: { text: "Observation", cls: "badge-neutral" },
      warning: { text: "Review", cls: "badge-warn" },
      high: { text: "Bottleneck", cls: "badge-high" },
    };

    (recs || []).forEach((rec) => {
      const card = el("div", "flagged-item");
      const head = el("div", "flagged-head");
      head.appendChild(el("strong", "", rec.title));
      const b = badgeMap[rec.severity] || badgeMap.info;
      head.appendChild(el("span", `badge ${b.cls}`, b.text));
      card.appendChild(head);
      card.appendChild(el("p", "pf-rec-line", `Observed: ${rec.observed}`));
      card.appendChild(el("p", "pf-rec-line", `Why it matters: ${rec.reason}`));
      card.appendChild(el("p", "pf-rec-action", `Suggested check: ${rec.action}`));
      wrap.appendChild(card);
    });
  }

  function renderProcessesTable() {
    const data = pfState.lastProcs;
    const tbody = $("pf-proc-tbody");
    tbody.replaceChildren();
    if (!data) return;

    const heavyWrap = $("pf-heavy-list");
    heavyWrap.replaceChildren();
    if (data.consistentlyHeavy && data.consistentlyHeavy.length) {
      data.consistentlyHeavy.forEach((h) => {
        heavyWrap.appendChild(
          el("span", "badge badge-warn", `${h.name} (${h.consecutiveSamples} samples)`)
        );
      });
    } else {
      heavyWrap.appendChild(el("span", "meta-mono", "None detected across 3+ consecutive samples yet."));
    }

    const view = pfState.procView;
    const rows = view === "memory" ? data.topMemory : view === "disk" ? data.topDisk : data.topCpu;
    $("pf-proc-mode-note").textContent = view === "disk" && data.diskSortMode !== "delta_mb_s"
      ? "Disk I/O shows baseline order until second sample computes MB/s."
      : `Showing top ${rows.length} of ${data.totalReadable} active processes (${data.skipped} inaccessible/exited skipped).`;

    if (!rows.length) {
      const tr = document.createElement("tr");
      const td = el("td", "empty-cell", "No process statistics available.");
      td.colSpan = 5;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    rows.forEach((p) => {
      const tr = document.createElement("tr");
      tr.appendChild(el("td", "num mono-cell", p.pid));
      const nameTd = el("td", "proc-name", p.name);
      nameTd.title = p.name;
      tr.appendChild(nameTd);
      tr.appendChild(el("td", "num mono-cell", `${p.cpuPercent.toFixed(1)}%`));
      tr.appendChild(el("td", "num mono-cell", `${p.memoryMb.toFixed(1)} MB (${p.memoryPercent.toFixed(1)}%)`));
      tr.appendChild(
        el("td", "num mono-cell", p.ioRateMbPerSec != null ? `${p.ioRateMbPerSec.toFixed(2)} MB/s` : "—")
      );
      tbody.appendChild(tr);
    });
  }

  function renderHistory(data) {
    const samples = data.samples || [];
    const cpuLine = $("pf-hist-cpu");
    const memLine = $("pf-hist-mem");
    if (!samples.length) {
      cpuLine.setAttribute("points", "");
      memLine.setAttribute("points", "");
      $("pf-hist-count").textContent = "0 samples";
      $("pf-hist-note").textContent = "No historical performance samples stored yet.";
      return;
    }

    const usableH = CHART_H - CHART_PAD * 2;
    const toPts = (field) => samples.map((s, i) => {
      const x = samples.length === 1 ? CHART_W / 2 : (i / (samples.length - 1)) * CHART_W;
      const y = CHART_PAD + usableH * (1 - Math.min(1, Math.max(0, Number(s[field]) || 0) / 100));
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    }).join(" ");

    cpuLine.setAttribute("points", toPts("cpuPercent"));
    memLine.setAttribute("points", toPts("memoryPercent"));
    $("pf-hist-count").textContent = `${samples.length} sample${samples.length === 1 ? "" : "s"}`;
    const latest = samples[samples.length - 1];
    $("pf-hist-note").textContent =
      `Latest saved ${new Date(latest.recordedAt).toLocaleTimeString()} · CPU ${latest.cpuPercent.toFixed(1)}% · RAM ${latest.memoryPercent.toFixed(1)}%`;
  }

  async function loadAll() {
    if (pfState.isFetching) return;
    pfState.isFetching = true;
    const btn = $("pf-refresh");
    btn.disabled = true;

    const [snapRes, histRes] = await Promise.allSettled([
      fetchJson("/api/performance/snapshot"),
      fetchJson("/api/performance/history?limit=120"),
    ]);

    const errors = [];
    if (snapRes.status === "fulfilled") {
      renderTelemetry(snapRes.value);
      renderRecommendations(snapRes.value.recommendations);
      pfState.lastProcs = snapRes.value.processes;
      renderProcessesTable();
    } else {
      errors.push(`Performance snapshot: ${snapRes.reason.message}`);
    }

    if (histRes.status === "fulfilled") {
      renderHistory(histRes.value);
    } else {
      errors.push(`History: ${histRes.reason.message}`);
    }

    setError(errors.length ? errors.join(" · ") : null);
    pfState.isFetching = false;
    btn.disabled = false;
    schedulePoll();
  }

  function resetClearConfirm() {
    $("pf-clear-confirm").hidden = true;
    $("pf-clear").hidden = false;
  }

  async function clearHistoryConfirmed() {
    try {
      const res = await fetchJson("/api/performance/history?confirm=true", { method: "DELETE" });
      resetClearConfirm();
      const hist = await fetchJson("/api/performance/history?limit=120");
      renderHistory(hist);
      setError(null);
      announce(`Cleared ${res.deletedSamples} performance samples.`);
    } catch (err) {
      setError(`Clear history failed: ${err.message}`);
    }
  }

  function onActivate() {
    pfState.active = true;
    if (!pfState.initialized) {
      pfState.initialized = true;
      $("pf-refresh").addEventListener("click", () => {
        stopPoll();
        loadAll().then(() => announce("Performance metrics refreshed."));
      });
      $("pf-proc-view").addEventListener("change", (e) => {
        pfState.procView = e.target.value;
        renderProcessesTable();
      });
      $("pf-clear").addEventListener("click", () => {
        $("pf-clear").hidden = true;
        $("pf-clear-confirm").hidden = false;
      });
      $("pf-clear-cancel").addEventListener("click", resetClearConfirm);
      $("pf-clear-yes").addEventListener("click", clearHistoryConfirmed);
      document.addEventListener("visibilitychange", () => {
        if (document.hidden) stopPoll();
        else if (pfState.active) loadAll();
      });
    }
    loadAll();
  }

  function onDeactivate() {
    pfState.active = false;
    stopPoll();
  }

  window.SysPilotPerformance = { onActivate, onDeactivate };
})();
