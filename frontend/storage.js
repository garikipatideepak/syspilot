"use strict";

(() => {
  const sp = window.SysPilot;
  if (!sp) return;
  const { $, el, formatBytes, fetchJson, announce } = sp;

  const stState = {
    initialized: false,
    activeJobId: null,
    pollTimer: null,
    selectedPresetId: null,
  };

  function setError(message) {
    const banner = $("st-error");
    if (message) {
      $("st-error-msg").textContent = message;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  function stopPoll() {
    if (stState.pollTimer !== null) {
      window.clearTimeout(stState.pollTimer);
      stState.pollTimer = null;
    }
  }

  function updateButtons(running) {
    $("st-start").disabled = running;
    $("st-cancel").hidden = !running;
    $("st-cancel").disabled = !running;
  }

  function renderPresets(presets) {
    const wrap = $("st-presets");
    wrap.replaceChildren();
    if (!presets.length) {
      wrap.appendChild(el("p", "section-sub", "No preset folders detected."));
      return;
    }

    presets.forEach((preset) => {
      const btn = el("button", "preset-chip", preset.label);
      btn.type = "button";
      btn.dataset.presetId = preset.id;
      btn.addEventListener("click", () => {
        stState.selectedPresetId = preset.id;
        $("st-path").value = "";
        wrap.querySelectorAll(".preset-chip").forEach((c) => c.classList.remove("is-active"));
        btn.classList.add("is-active");
        $("st-target-hint").textContent = `Selected preset: ${preset.label}`;
      });
      wrap.appendChild(btn);
    });
  }

  function renderProgress(job) {
    const card = $("st-progress-card");
    card.hidden = false;
    const statusMap = {
      running: { text: "Scanning…", cls: "badge badge-warn" },
      completed: { text: "Completed", cls: "badge badge-ok" },
      cancelled: { text: "Cancelled", cls: "badge badge-neutral" },
      failed: { text: "Failed", cls: "badge badge-high" },
    };
    const badge = statusMap[job.status] || statusMap.failed;
    $("st-status-badge").textContent = badge.text;
    $("st-status-badge").className = badge.cls;
    $("st-target-label").textContent = job.targetLabel;
    $("st-prog-files").textContent = job.filesScanned.toLocaleString();
    $("st-prog-folders").textContent = job.foldersScanned.toLocaleString();
    $("st-prog-size").textContent = formatBytes(job.totalBytes);
    $("st-prog-errors").textContent = job.skippedErrors.toLocaleString();
    $("st-prog-links").textContent = job.skippedLinks.toLocaleString();
    $("st-prog-time").textContent = `${(job.elapsedMs / 1000).toFixed(2)}s`;
  }

  function renderCategories(categories) {
    const wrap = $("st-categories");
    wrap.replaceChildren();
    categories.forEach((cat) => {
      const row = el("div", "cat-row");
      const head = el("div", "cat-head");
      const label = cat.category.charAt(0).toUpperCase() + cat.category.slice(1);
      head.appendChild(el("span", "cat-name", `${label} (${cat.count.toLocaleString()})`));
      head.appendChild(el("span", "meta-mono", `${formatBytes(cat.sizeBytes)} · ${cat.percent.toFixed(1)}%`));
      const bar = document.createElement("progress");
      bar.className = `meter cat-bar cat-${cat.category}`;
      bar.max = 100;
      bar.value = Math.max(0, Math.min(100, cat.percent));
      bar.setAttribute("aria-label", `${label} storage share`);
      bar.setAttribute("aria-valuetext", `${cat.percent.toFixed(1)}%`);
      row.appendChild(head);
      row.appendChild(bar);
      wrap.appendChild(row);
    });
  }

  function renderFolders(folders) {
    const tbody = $("st-folders-tbody");
    tbody.replaceChildren();
    if (!folders.length) {
      const tr = document.createElement("tr");
      const td = el("td", "empty-cell", "No subfolders found inside the selected directory.");
      td.colSpan = 4;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    folders.forEach((f) => {
      const tr = document.createElement("tr");
      const pathTd = el("td", "proc-name mono-cell", f.relativePath);
      pathTd.title = f.relativePath;
      tr.appendChild(pathTd);
      tr.appendChild(el("td", "num mono-cell", f.fileCount.toLocaleString()));
      tr.appendChild(el("td", "num mono-cell", formatBytes(f.sizeBytes)));
      tr.appendChild(el("td", "num mono-cell", `${f.percent.toFixed(1)}%`));
      tbody.appendChild(tr);
    });
  }

  function renderFiles(files) {
    const tbody = $("st-files-tbody");
    tbody.replaceChildren();
    if (!files.length) {
      const tr = document.createElement("tr");
      const td = el("td", "empty-cell", "No readable files found.");
      td.colSpan = 4;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    files.forEach((f) => {
      const tr = document.createElement("tr");
      const pathTd = el("td", "proc-name mono-cell", f.relativePath);
      pathTd.title = f.relativePath;
      tr.appendChild(pathTd);
      const catTd = document.createElement("td");
      catTd.appendChild(el("span", "badge badge-neutral", f.category));
      tr.appendChild(catTd);
      tr.appendChild(el("td", "num mono-cell", formatBytes(f.sizeBytes)));
      tr.appendChild(el("td", "num mono-cell", `${f.percent.toFixed(1)}%`));
      tbody.appendChild(tr);
    });
  }

  function renderTempFiles(result) {
    $("st-temp-summary").textContent =
      result.tempFilesCount > 0
        ? `${result.tempFilesCount.toLocaleString()} flagged (${formatBytes(result.tempFilesBytes)}) — review manually; SysPilot never deletes files.`
        : "No temporary or log files detected in this scan.";

    const tbody = $("st-temp-tbody");
    tbody.replaceChildren();
    if (!result.tempFiles.length) {
      const tr = document.createElement("tr");
      const td = el("td", "empty-cell", "None found.");
      td.colSpan = 3;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    result.tempFiles.forEach((f) => {
      const tr = document.createElement("tr");
      const pathTd = el("td", "proc-name mono-cell", f.relativePath);
      pathTd.title = f.relativePath;
      tr.appendChild(pathTd);
      tr.appendChild(el("td", "num mono-cell", formatBytes(f.sizeBytes)));
      tr.appendChild(el("td", "", f.reason));
      tbody.appendChild(tr);
    });
  }

  function renderResults(result) {
    $("st-results").hidden = false;
    renderCategories(result.categories);
    renderFolders(result.largestFolders);
    renderFiles(result.largestFiles);
    renderTempFiles(result);
  }

  async function pollScan(jobId) {
    try {
      const job = await fetchJson(`/api/storage/scans/${encodeURIComponent(jobId)}`);
      renderProgress(job);

      if (job.status === "running") {
        stState.pollTimer = window.setTimeout(() => pollScan(jobId), 350);
        return;
      }

      stState.activeJobId = null;
      updateButtons(false);
      if (job.result) {
        renderResults(job.result);
      }
      if (job.status === "failed") {
        setError(job.error || "Storage scan failed.");
      } else {
        announce(`Storage scan ${job.status}.`);
      }
    } catch (err) {
      stopPoll();
      stState.activeJobId = null;
      updateButtons(false);
      setError(`Scan status error: ${err.message}`);
    }
  }

  async function startScan() {
    setError(null);
    const customPath = $("st-path").value.trim();
    const payload = customPath
      ? { path: customPath }
      : stState.selectedPresetId
        ? { presetId: stState.selectedPresetId }
        : null;

    if (!payload) {
      setError("Select a preset folder or enter a directory path before scanning.");
      return;
    }

    stopPoll();
    updateButtons(true);
    $("st-results").hidden = true;

    try {
      const job = await fetchJson("/api/storage/scans", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      stState.activeJobId = job.jobId;
      renderProgress(job);
      announce(`Started read-only scan of ${job.targetLabel}.`);
      pollScan(job.jobId);
    } catch (err) {
      updateButtons(false);
      setError(err.message);
    }
  }

  async function cancelScan() {
    if (!stState.activeJobId) return;
    $("st-cancel").disabled = true;
    try {
      await fetchJson(`/api/storage/scans/${encodeURIComponent(stState.activeJobId)}/cancel`, {
        method: "POST",
      });
      announce("Cancellation requested.");
    } catch (err) {
      setError(`Cancel failed: ${err.message}`);
    }
  }

  async function loadPresets() {
    try {
      const data = await fetchJson("/api/storage/presets");
      renderPresets(data.presets || []);
    } catch (err) {
      setError(`Could not load folder presets: ${err.message}`);
    }
  }

  function onActivate() {
    if (!stState.initialized) {
      stState.initialized = true;
      $("st-start").addEventListener("click", startScan);
      $("st-cancel").addEventListener("click", cancelScan);
      $("st-path").addEventListener("input", () => {
        if ($("st-path").value.trim()) {
          stState.selectedPresetId = null;
          $("st-presets").querySelectorAll(".preset-chip").forEach((c) => c.classList.remove("is-active"));
          $("st-target-hint").textContent = "Custom directory path entered.";
        } else {
          $("st-target-hint").textContent = "Select a preset or enter a folder path.";
        }
      });
      loadPresets();
    }
  }

  window.SysPilotStorage = { onActivate };
})();
