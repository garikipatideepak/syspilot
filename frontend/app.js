"use strict";

const POLL_INTERVAL_MS = 3000;
const FETCH_TIMEOUT_MS = 10000;
const SPARK_MAX_POINTS = 24;
const SPARK_WIDTH = 240;
const SPARK_HEIGHT = 56;
const SPARK_PAD = 4;

const state = {
  userPaused: false,
  timerId: null,
  filterTimerId: null,
  liveReqId: 0,
  isFetchingStatic: false,
  lastUpdatedAt: null,
  lastProcesses: [],
  totalProcesses: 0,
  matchedProcesses: 0,
  skippedProcesses: 0,
  cpuHistory: [],
  memHistory: [],
  errors: {},
};

const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function announce(message) {
  const node = $("status-announcer");
  node.textContent = "";
  window.setTimeout(() => {
    node.textContent = message;
  }, 10);
}

function formatBytes(bytes) {
  if (typeof bytes !== "number" || !Number.isFinite(bytes) || bytes < 0) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(unit >= 3 ? 2 : 1)} ${units[unit]}`;
}

function formatDuration(seconds) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "—";
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const parts = [];
  if (d > 0) parts.push(`${d}d`);
  if (h > 0 || d > 0) parts.push(`${h}h`);
  parts.push(`${m}m`);
  return parts.join(" ");
}

function levelForPercent(pct) {
  if (pct >= 90) return { label: "High", badge: "badge-high", meter: "meter-high" };
  if (pct >= 70) return { label: "Elevated", badge: "badge-warn", meter: "meter-warn" };
  return { label: "Normal", badge: "badge-ok", meter: "meter-ok" };
}

function setBadge(id, text, variant) {
  const node = $(id);
  node.textContent = text;
  node.className = `badge ${variant}`;
}

function setMeter(id, value, variant, valueText) {
  const node = $(id);
  const clamped = Math.max(0, Math.min(100, Number(value) || 0));
  node.value = clamped;
  node.className = variant ? `meter ${variant}` : "meter";
  if (valueText) node.setAttribute("aria-valuetext", valueText);
}

function updateStreamStatus() {
  const chip = $("stream-chip");
  const label = $("stream-label");
  const hasError = Object.keys(state.errors).length > 0;

  if (hasError) {
    chip.className = "chip chip-error";
    label.textContent = state.userPaused ? "Paused · Error" : "Degraded";
  } else if (state.userPaused) {
    chip.className = "chip chip-paused";
    label.textContent = "Paused";
  } else if (document.hidden) {
    chip.className = "chip chip-paused";
    label.textContent = "Idle (tab hidden)";
  } else {
    chip.className = "chip chip-live";
    label.textContent = "Live · 3s";
  }

  const toggle = $("toggle-auto");
  toggle.textContent = state.userPaused ? "Resume" : "Pause";
  toggle.setAttribute(
    "aria-label",
    state.userPaused ? "Resume automatic polling" : "Pause automatic polling"
  );

  if (state.lastUpdatedAt) {
    const timeText = state.lastUpdatedAt.toLocaleTimeString();
    $("last-updated").textContent = hasError ? `${timeText} (stale)` : `Updated ${timeText}`;
  }
}

function setError(key, message) {
  if (message) {
    state.errors[key] = message;
  } else {
    delete state.errors[key];
  }
  const messages = Object.values(state.errors);
  if (messages.length > 0) {
    $("error-message").textContent = messages.join(" · ");
    $("error-banner").hidden = false;
  } else {
    $("error-banner").hidden = true;
  }
  updateStreamStatus();
}

async function fetchJson(url, options = {}) {
  const timeoutMs = options.timeoutMs || FETCH_TIMEOUT_MS;
  const { timeoutMs: _omit, ...fetchOpts } = options;
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const headers = { Accept: "application/json", ...(fetchOpts.headers || {}) };
    const res = await fetch(url, {
      ...fetchOpts,
      headers,
      signal: controller.signal,
    });
    let payload = null;
    try {
      payload = await res.json();
    } catch {
      throw new Error(`Unexpected response from ${url}`);
    }
    if (!res.ok) {
      const msg = payload?.error?.message || `Request failed (${res.status})`;
      throw new Error(msg);
    }
    return payload;
  } catch (err) {
    if (err.name === "AbortError") {
      throw new Error(`Timed out after ${timeoutMs / 1000}s`);
    }
    throw err;
  } finally {
    window.clearTimeout(timer);
  }
}

function pushHistory(list, value) {
  list.push(Math.max(0, Math.min(100, Number(value) || 0)));
  if (list.length > SPARK_MAX_POINTS) list.shift();
}

function renderSparkline(lineId, areaId, captionId, samples) {
  const line = $(lineId);
  const area = $(areaId);
  const caption = $(captionId);

  if (samples.length === 0) {
    line.setAttribute("points", "");
    area.setAttribute("points", "");
    caption.textContent = "Collecting live samples…";
    return;
  }

  const usableH = SPARK_HEIGHT - SPARK_PAD * 2;
  const coords = samples.map((val, idx) => {
    const x = samples.length === 1
      ? SPARK_WIDTH / 2
      : (idx / (SPARK_MAX_POINTS - 1)) * SPARK_WIDTH;
    // Right-align recent samples while the buffer warms up.
    const alignedX = samples.length === 1
      ? SPARK_WIDTH
      : SPARK_WIDTH - ((samples.length - 1 - idx) / (SPARK_MAX_POINTS - 1)) * SPARK_WIDTH;
    const y = SPARK_PAD + usableH * (1 - val / 100);
    return [samples.length < 2 ? x : alignedX, y];
  });

  if (coords.length === 1) {
    const y = coords[0][1].toFixed(1);
    line.setAttribute("points", `0,${y} ${SPARK_WIDTH},${y}`);
    area.setAttribute("points", `0,${SPARK_HEIGHT} 0,${y} ${SPARK_WIDTH},${y} ${SPARK_WIDTH},${SPARK_HEIGHT}`);
    caption.textContent = "1 live sample (building trend…)";
    return;
  }

  const pts = coords.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(" ");
  const firstX = coords[0][0].toFixed(1);
  const lastX = coords[coords.length - 1][0].toFixed(1);
  line.setAttribute("points", pts);
  area.setAttribute("points", `${firstX},${SPARK_HEIGHT} ${pts} ${lastX},${SPARK_HEIGHT}`);

  const min = Math.min(...samples);
  const max = Math.max(...samples);
  caption.textContent = `${samples.length} samples · min ${min.toFixed(0)}% / max ${max.toFixed(0)}%`;
}

function renderSnapshot(data) {
  const cpuPct = data.cpu.percent;
  const cpuLevel = levelForPercent(cpuPct);
  $("cpu-value").textContent = `${cpuPct.toFixed(1)}%`;
  setBadge("cpu-badge", cpuLevel.label, cpuLevel.badge);
  setMeter("cpu-bar", cpuPct, cpuLevel.meter, `${cpuPct.toFixed(1)}% CPU used`);
  const freqText = data.cpu.frequencyMhz ? `${(data.cpu.frequencyMhz / 1000).toFixed(2)} GHz · ` : "";
  const phys = data.cpu.physicalCores ?? "—";
  $("cpu-meta").textContent = `${freqText}${phys}C / ${data.cpu.logicalCores}T`;

  const memPct = data.memory.percent;
  const memLevel = levelForPercent(memPct);
  $("mem-value").textContent = `${memPct.toFixed(1)}%`;
  setBadge("mem-badge", memLevel.label, memLevel.badge);
  setMeter("mem-bar", memPct, memLevel.meter, `${memPct.toFixed(1)}% memory used`);
  $("mem-meta").textContent = `${formatBytes(data.memory.usedBytes)} / ${formatBytes(data.memory.totalBytes)}`;

  pushHistory(state.cpuHistory, cpuPct);
  pushHistory(state.memHistory, memPct);
  renderSparkline("cpu-spark-line", "cpu-spark-area", "cpu-trend-label", state.cpuHistory);
  renderSparkline("mem-spark-line", "mem-spark-area", "mem-trend-label", state.memHistory);

  const swapPct = data.swap.percent;
  if (data.swap.available === false) {
    $("swap-value").textContent = "N/A";
    setBadge("swap-badge", "Unavailable", "badge-neutral");
    setMeter("swap-bar", 0, "", "Swap counters unavailable");
    $("swap-meta").textContent = "Counters unavailable";
  } else if (data.swap.totalBytes <= 0) {
    $("swap-value").textContent = "N/A";
    setBadge("swap-badge", "None", "badge-neutral");
    setMeter("swap-bar", 0, "", "No swap allocated");
    $("swap-meta").textContent = "No swap allocated";
  } else {
    const swapLevel = levelForPercent(swapPct);
    $("swap-value").textContent = `${swapPct.toFixed(1)}%`;
    setBadge("swap-badge", swapLevel.label, swapLevel.badge);
    setMeter("swap-bar", swapPct, swapLevel.meter, `${swapPct.toFixed(1)}% swap used`);
    $("swap-meta").textContent = `${formatBytes(data.swap.usedBytes)} / ${formatBytes(data.swap.totalBytes)}`;
  }

  const bat = data.battery;
  if (!bat.available) {
    $("bat-value").textContent = "N/A";
    setBadge("bat-badge", "No battery", "badge-neutral");
    setMeter("bat-bar", 0, "", "No battery detected");
    $("bat-meta").textContent = "Desktop or sensor unavailable";
  } else {
    const batPct = bat.percent ?? 0;
    const batBadge = bat.powerPlugged
      ? { text: "Plugged in", variant: "badge-ok" }
      : batPct <= 20
        ? { text: "Low", variant: "badge-high" }
        : { text: "On battery", variant: "badge-warn" };
    $("bat-value").textContent = `${batPct.toFixed(0)}%`;
    setBadge("bat-badge", batBadge.text, batBadge.variant);
    setMeter(
      "bat-bar",
      batPct,
      batPct <= 20 && !bat.powerPlugged ? "meter-high" : "meter-ok",
      `${batPct.toFixed(0)}% battery charge`
    );
    $("bat-meta").textContent = bat.secondsLeft != null
      ? `Est. ${formatDuration(bat.secondsLeft)} left`
      : (bat.powerPlugged ? "AC power connected" : "Estimate unavailable");
  }

  renderCores(data.cpu.perCorePercent);
  renderDisks(data.disks);
  state.lastUpdatedAt = new Date(data.timestamp);
  updateStreamStatus();
}

function renderCores(perCore) {
  const grid = $("cores-grid");
  grid.replaceChildren();
  grid.removeAttribute("role");
  if (!Array.isArray(perCore) || perCore.length === 0) {
    grid.appendChild(el("p", "section-sub", "Per-core data unavailable."));
    $("cores-summary").textContent = "—";
    return;
  }

  const peak = Math.max(...perCore);
  $("cores-summary").textContent = `${perCore.length} threads · Peak ${peak.toFixed(1)}%`;

  perCore.forEach((pct, idx) => {
    const level = levelForPercent(pct);
    const tile = el("div", "core-tile");
    const top = el("div", "core-top");
    top.appendChild(el("span", "core-name", `Core ${idx}`));
    top.appendChild(el("span", "core-val", `${pct.toFixed(0)}%`));
    const bar = document.createElement("progress");
    bar.className = `meter ${level.meter}`;
    bar.max = 100;
    bar.value = Math.max(0, Math.min(100, pct));
    bar.setAttribute("aria-label", `Core ${idx} usage`);
    bar.setAttribute("aria-valuetext", `${pct.toFixed(1)}%`);
    tile.appendChild(top);
    tile.appendChild(bar);
    grid.appendChild(tile);
  });
}

function renderDisks(disks) {
  const list = $("disks-list");
  list.replaceChildren();
  list.removeAttribute("role");
  if (!Array.isArray(disks) || disks.length === 0) {
    $("disks-count").textContent = "0 volumes";
    list.appendChild(el("p", "section-sub", "No readable fixed disk volumes found."));
    return;
  }

  $("disks-count").textContent = `${disks.length} volume${disks.length === 1 ? "" : "s"}`;
  disks.forEach((disk) => {
    const level = levelForPercent(disk.percent);
    const item = el("div", "disk-item");

    const head = el("div", "disk-head");
    head.appendChild(el("span", "disk-name", `${disk.mountpoint} · ${disk.filesystem}`));
    head.appendChild(el("span", `badge ${level.badge}`, `${disk.percent.toFixed(1)}% · ${level.label}`));

    const bar = document.createElement("progress");
    bar.className = `meter ${level.meter}`;
    bar.max = 100;
    bar.value = Math.max(0, Math.min(100, disk.percent));
    bar.setAttribute("aria-label", `Disk ${disk.mountpoint} usage`);
    bar.setAttribute("aria-valuetext", `${disk.percent.toFixed(1)}% used`);

    const stats = el("div", "disk-stats");
    stats.appendChild(el("span", "", `Used: ${formatBytes(disk.usedBytes)}`));
    stats.appendChild(el("span", "", `Free: ${formatBytes(disk.freeBytes)}`));
    stats.appendChild(el("span", "", `Total: ${formatBytes(disk.totalBytes)}`));

    item.appendChild(head);
    item.appendChild(bar);
    item.appendChild(stats);
    list.appendChild(item);
  });
}

function renderDetailList(dlId, rows) {
  const dl = $(dlId);
  dl.replaceChildren();
  rows.forEach(([key, value]) => {
    const row = el("div", "detail-row");
    row.appendChild(el("dt", "", key));
    row.appendChild(el("dd", "", value));
    dl.appendChild(row);
  });
}

function renderHardware(hw) {
  setBadge("hw-source", hw.detailsSource, hw.detailsSource === "psutil+cim" ? "badge-ok" : "badge-neutral");
  const modelText = [hw.manufacturer, hw.model].filter(Boolean).join(" ");
  if (modelText) {
    $("system-subtitle").textContent = `${modelText} · ${hw.os}`;
  } else {
    $("system-subtitle").textContent = `${hw.os} · ${hw.architecture || "Windows"}`;
  }

  renderDetailList("hardware-dl", [
    ["Operating System", `${hw.os} (${hw.osVersion})`],
    ["Architecture", hw.architecture || "—"],
    ["Processor", hw.cpuName || "—"],
    ["Cores / Threads", `${hw.physicalCores ?? "—"} physical / ${hw.logicalCores} logical`],
    ["Installed Memory", `${hw.totalMemoryGb} GB`],
    ["System Model", modelText || "Unavailable"],
    ["Uptime", formatDuration(hw.uptimeSeconds)],
    ["Last Boot", new Date(hw.bootTime).toLocaleString()],
  ]);
}

function renderBatteryDetails(bat) {
  setBadge("bat-source", bat.source, bat.source === "psutil+wmi" ? "badge-ok" : "badge-neutral");
  if (!bat.available) {
    renderDetailList("battery-dl", [
      ["Status", "No battery detected"],
      ["Health", "Not applicable"],
    ]);
    return;
  }

  const healthText = bat.healthPercent !== null
    ? `${bat.healthPercent.toFixed(1)}%`
    : (bat.designCapacityMwh === null && bat.fullChargeCapacityMwh !== null
      ? "Unavailable (design capacity not exposed)"
      : "Unavailable");

  renderDetailList("battery-dl", [
    ["Charge", `${bat.percent.toFixed(1)}%`],
    ["Power Source", bat.powerPlugged === null ? "Unknown" : (bat.powerPlugged ? "AC Power" : "Battery")],
    ["Full Charge Capacity", bat.fullChargeCapacityMwh ? `${bat.fullChargeCapacityMwh.toLocaleString()} mWh` : "Unavailable"],
    ["Design Capacity", bat.designCapacityMwh ? `${bat.designCapacityMwh.toLocaleString()} mWh` : "Not exposed by firmware/WMI"],
    ["Estimated Health", healthText],
    ["Cycle Count", bat.cycleCount !== null ? String(bat.cycleCount) : "Unavailable"],
  ]);
}

function syncSortHeaders(sortBy) {
  const map = {
    name: { th: "th-name", dir: "ascending", arrow: "▲" },
    cpu: { th: "th-cpu", dir: "descending", arrow: "▼" },
    memory: { th: "th-memory", dir: "descending", arrow: "▼" },
  };
  Object.entries(map).forEach(([key, cfg]) => {
    const th = $(cfg.th);
    const ind = th.querySelector(".sort-ind");
    if (key === sortBy) {
      th.setAttribute("aria-sort", cfg.dir);
      ind.textContent = cfg.arrow;
    } else {
      th.setAttribute("aria-sort", "none");
      ind.textContent = "";
    }
  });
}

function renderProcesses() {
  const query = $("proc-filter").value.trim();
  const tbody = $("proc-tbody");
  tbody.replaceChildren();

  const shown = state.lastProcesses.length;
  const matched = state.matchedProcesses;
  const matchNote = query ? ` matching "${query}"` : "";
  $("proc-summary").textContent =
    (query
      ? `Showing ${shown} of ${matched}${matchNote} (${state.totalProcesses} total readable)`
      : `Showing ${shown} of ${state.totalProcesses} readable processes`) +
    (state.skippedProcesses > 0 ? ` · ${state.skippedProcesses} inaccessible/exited skipped` : "");

  if (shown === 0) {
    const tr = document.createElement("tr");
    const td = el("td", "empty-cell", query ? `No processes match "${query}".` : "No processes returned.");
    td.colSpan = 6;
    tr.appendChild(td);
    tbody.appendChild(tr);
    return;
  }

  state.lastProcesses.forEach((proc) => {
    const tr = document.createElement("tr");
    tr.appendChild(el("td", "num mono-cell", proc.pid));

    const nameTd = el("td", "proc-name", proc.name);
    nameTd.title = proc.name;
    tr.appendChild(nameTd);

    const statusTd = document.createElement("td");
    const statusClass = proc.status === "running" ? "proc-status proc-status-running" : "proc-status";
    statusTd.appendChild(el("span", statusClass, proc.status));
    tr.appendChild(statusTd);

    tr.appendChild(el("td", "num mono-cell", proc.cpuPercent.toFixed(1)));
    tr.appendChild(el("td", "num mono-cell", proc.memoryMb.toFixed(1)));

    const shareTd = document.createElement("td", "num mono-cell");
    const bar = document.createElement("progress");
    bar.className = `meter meter-inline ${levelForPercent(proc.memoryPercent).meter}`;
    bar.max = 100;
    bar.value = Math.max(0, Math.min(100, proc.memoryPercent));
    bar.setAttribute("aria-label", `${proc.name} memory share`);
    bar.setAttribute("aria-valuetext", `${proc.memoryPercent.toFixed(1)}%`);
    shareTd.appendChild(bar);
    shareTd.appendChild(document.createTextNode(`${proc.memoryPercent.toFixed(1)}%`));
    tr.appendChild(shareTd);

    tbody.appendChild(tr);
  });
}

async function loadLive() {
  stopPolling();
  const reqId = ++state.liveReqId;
  const sortBy = $("proc-sort").value;
  const limit = $("proc-limit").value;
  const query = $("proc-filter").value.trim();
  const procUrl = new URLSearchParams({ sortBy, limit });
  if (query) procUrl.set("q", query);

  syncSortHeaders(sortBy);

  const [snapRes, procRes] = await Promise.allSettled([
    fetchJson("/api/system/snapshot"),
    fetchJson(`/api/system/processes?${procUrl.toString()}`),
  ]);

  // Discard stale responses when a newer request has already started.
  if (reqId !== state.liveReqId) return;

  if (snapRes.status === "fulfilled") {
    renderSnapshot(snapRes.value);
    setError("snapshot", null);
  } else {
    setError("snapshot", `Snapshot: ${snapRes.reason.message}`);
  }

  if (procRes.status === "fulfilled") {
    state.lastProcesses = procRes.value.processes;
    state.totalProcesses = procRes.value.totalProcesses;
    state.matchedProcesses = procRes.value.matchedProcesses ?? procRes.value.totalProcesses;
    state.skippedProcesses = procRes.value.skippedProcesses;
    renderProcesses();
    setError("processes", null);
  } else {
    setError("processes", `Processes: ${procRes.reason.message}`);
  }

  scheduleNextPoll();
}

async function loadStaticDetails() {
  if (state.isFetchingStatic) return;
  state.isFetchingStatic = true;

  const [hwRes, batRes] = await Promise.allSettled([
    fetchJson("/api/system/hardware"),
    fetchJson("/api/system/battery"),
  ]);

  if (hwRes.status === "fulfilled") {
    renderHardware(hwRes.value);
    setError("hardware", null);
  } else {
    setError("hardware", `Hardware: ${hwRes.reason.message}`);
  }

  if (batRes.status === "fulfilled") {
    renderBatteryDetails(batRes.value);
    setError("battery", null);
  } else {
    setError("battery", `Battery: ${batRes.reason.message}`);
  }

  state.isFetchingStatic = false;
}

function stopPolling() {
  if (state.timerId !== null) {
    window.clearTimeout(state.timerId);
    state.timerId = null;
  }
}

function scheduleNextPoll() {
  stopPolling();
  if (state.userPaused || document.hidden) return;
  state.timerId = window.setTimeout(loadLive, POLL_INTERVAL_MS);
}

async function handleManualRefresh() {
  const btn = $("btn-refresh");
  btn.disabled = true;
  btn.textContent = "Refreshing…";
  btn.setAttribute("aria-busy", "true");
  try {
    await Promise.all([loadLive(), loadStaticDetails()]);
    announce("System metrics refreshed.");
  } finally {
    btn.disabled = false;
    btn.textContent = "Refresh";
    btn.removeAttribute("aria-busy");
  }
}

function activateTab(tabId) {
  const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
  tabs.forEach((tab) => {
    const selected = tab.id === tabId;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
    const panel = $(tab.getAttribute("aria-controls"));
    if (panel) panel.hidden = !selected;
  });

  if (tabId !== "tab-performance" && window.SysPilotPerformance) {
    window.SysPilotPerformance.onDeactivate();
  }

  if (tabId === "tab-processes" && window.SysPilotProcesses) {
    window.SysPilotProcesses.onActivate();
  } else if (tabId === "tab-storage" && window.SysPilotStorage) {
    window.SysPilotStorage.onActivate();
  } else if (tabId === "tab-network" && window.SysPilotNetwork) {
    window.SysPilotNetwork.onActivate();
  } else if (tabId === "tab-health" && window.SysPilotHealth) {
    window.SysPilotHealth.onActivate();
  } else if (tabId === "tab-performance" && window.SysPilotPerformance) {
    window.SysPilotPerformance.onActivate();
  } else if (tabId === "tab-assistant" && window.SysPilotAssistant) {
    window.SysPilotAssistant.onActivate();
  }
}

function initTabs() {
  const tabs = Array.from(document.querySelectorAll('[role="tab"]'));
  tabs.forEach((tab, idx) => {
    tab.addEventListener("click", () => activateTab(tab.id));
    tab.addEventListener("keydown", (e) => {
      let nextIdx = null;
      if (e.key === "ArrowRight") nextIdx = (idx + 1) % tabs.length;
      else if (e.key === "ArrowLeft") nextIdx = (idx - 1 + tabs.length) % tabs.length;
      else if (e.key === "Home") nextIdx = 0;
      else if (e.key === "End") nextIdx = tabs.length - 1;
      if (nextIdx !== null) {
        e.preventDefault();
        tabs[nextIdx].focus();
        activateTab(tabs[nextIdx].id);
      }
    });
  });
}

function init() {
  initTabs();
  $("toggle-auto").addEventListener("click", () => {
    state.userPaused = !state.userPaused;
    if (state.userPaused) {
      stopPolling();
      announce("Automatic polling paused.");
    } else {
      loadLive();
      announce("Automatic polling resumed.");
    }
    updateStreamStatus();
  });

  $("btn-refresh").addEventListener("click", handleManualRefresh);
  $("btn-retry").addEventListener("click", handleManualRefresh);

  $("proc-sort").addEventListener("change", () => {
    loadLive();
  });

  $("proc-limit").addEventListener("change", () => {
    loadLive();
  });

  $("proc-filter").addEventListener("input", () => {
    if (state.filterTimerId !== null) window.clearTimeout(state.filterTimerId);
    state.filterTimerId = window.setTimeout(loadLive, 200);
  });

  document.querySelectorAll(".sort-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sortBy = btn.dataset.sort;
      if (sortBy && $("proc-sort").value !== sortBy) {
        $("proc-sort").value = sortBy;
        loadLive();
      }
    });
  });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopPolling();
    } else if (!state.userPaused) {
      loadLive();
    }
    updateStreamStatus();
  });

  syncSortHeaders($("proc-sort").value);
  updateStreamStatus();
  loadLive();
  loadStaticDetails();
}

window.SysPilot = { $, el, formatBytes, formatDuration, levelForPercent, fetchJson, announce };

document.addEventListener("DOMContentLoaded", init);
