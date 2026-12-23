"use strict";

(() => {
  const sp = window.SysPilot;
  if (!sp) return;
  const { $, el, fetchJson, announce } = sp;

  const aiState = {
    initialized: false,
    isRunning: false,
    lastQuestion: "",
    sessionResults: [],
  };

  function setError(message) {
    const banner = $("ai-error");
    if (message) {
      $("ai-error-msg").textContent = message;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  function severityBadge(severity) {
    const map = {
      high: { text: "High", cls: "badge-high" },
      medium: { text: "Medium", cls: "badge-warn" },
      low: { text: "Low", cls: "badge-neutral" },
      informational: { text: "Informational", cls: "badge-ok" },
    };
    return map[severity] || map.informational;
  }

  function renderSuggestions(questions) {
    const wrap = $("ai-suggestions");
    wrap.replaceChildren();
    (questions || []).forEach((q) => {
      const btn = el("button", "preset-chip", q);
      btn.type = "button";
      btn.addEventListener("click", () => {
        $("ai-question").value = q;
        runDiagnosis(q, false);
      });
      wrap.appendChild(btn);
    });
  }

  function renderHistoryComparison(cmp) {
    const box = el("div", "ai-cmp-box");
    box.appendChild(el("strong", "ai-cmp-title", "Historical Comparison"));
    if (!cmp || !cmp.sufficient) {
      box.appendChild(el("p", "section-sub", cmp?.note || "Not enough historical data yet."));
      return box;
    }

    const parts = [
      `Compared against ${cmp.sampleCount} saved samples.`,
      `CPU avg ${cmp.cpuAvgPercent.toFixed(1)}% (delta ${cmp.cpuDeltaPercent >= 0 ? "+" : ""}${cmp.cpuDeltaPercent.toFixed(1)}%)`,
      `RAM avg ${cmp.memoryAvgPercent.toFixed(1)}% (delta ${cmp.memoryDeltaPercent >= 0 ? "+" : ""}${cmp.memoryDeltaPercent.toFixed(1)}%)`,
    ];
    if (cmp.diskAvgReadMbPerSec != null || cmp.diskAvgWriteMbPerSec != null) {
      parts.push(`Disk avg ${cmp.diskAvgReadMbPerSec ?? "—"} R / ${cmp.diskAvgWriteMbPerSec ?? "—"} W MB/s`);
    }
    box.appendChild(el("p", "section-sub", parts.join(" · ")));
    if (Array.isArray(cmp.trackedProcessChanges) && cmp.trackedProcessChanges.length) {
      box.appendChild(el("p", "meta-mono", `Tracked changes: ${cmp.trackedProcessChanges.join(" · ")}`));
    }
    return box;
  }

  function renderResultsFeed() {
    const feed = $("ai-feed");
    feed.replaceChildren();
    $("ai-clear-session").hidden = aiState.sessionResults.length === 0;
    $("ai-refresh").disabled = !aiState.lastQuestion || aiState.isRunning;

    if (!aiState.sessionResults.length) {
      feed.appendChild(
        el("p", "section-sub", "Choose a suggested question or type your own above to run a local diagnostic analysis.")
      );
      return;
    }

    aiState.sessionResults.forEach((res) => {
      const card = el("article", "card ai-result-card");
      const head = el("div", "card-head wrap");
      const titleBox = document.createElement("div");
      titleBox.appendChild(el("h3", "ai-question-title", res.question));
      const meta = `Intent: ${res.matchedIntent} · ${new Date(res.timestamp).toLocaleTimeString()} · ${res.mode}`;
      titleBox.appendChild(el("p", "meta-mono", meta));
      head.appendChild(titleBox);
      head.appendChild(el("span", "badge badge-neutral", "Local analysis"));
      card.appendChild(head);

      if (res.matchedNote) {
        card.appendChild(el("p", "ai-note", res.matchedNote));
      }

      card.appendChild(el("p", "net-summary", res.summary));

      const findingsWrap = el("div", "ai-findings");
      (res.findings || []).forEach((f) => {
        const item = el("div", "flagged-item");
        const fh = el("div", "flagged-head");
        fh.appendChild(el("strong", "", f.finding));
        const b = severityBadge(f.severity);
        fh.appendChild(el("span", `badge ${b.cls}`, b.text));
        item.appendChild(fh);

        if (Array.isArray(f.supportingMeasurements) && f.supportingMeasurements.length) {
          const ul = el("ul", "ai-meas-list");
          f.supportingMeasurements.forEach((m) => ul.appendChild(el("li", "mono-cell", m)));
          item.appendChild(ul);
        }

        item.appendChild(el("p", "pf-rec-line", f.explanation));
        item.appendChild(el("p", "pf-rec-action", `Recommended check: ${f.recommendation}`));
        findingsWrap.appendChild(item);
      });
      card.appendChild(findingsWrap);

      card.appendChild(renderHistoryComparison(res.historyComparison));

      if (Array.isArray(res.unavailableMetrics) && res.unavailableMetrics.length) {
        const uBox = el("div", "ai-unavail");
        uBox.appendChild(el("span", "eyebrow", "Unavailable metrics: "));
        uBox.appendChild(document.createTextNode(res.unavailableMetrics.join(" · ")));
        card.appendChild(uBox);
      }

      feed.appendChild(card);
    });
  }

  async function runDiagnosis(question, refresh = false) {
    const cleaned = (question || "").trim();
    if (!cleaned) {
      setError("Enter a diagnostic question first.");
      return;
    }
    if (aiState.isRunning) return;

    aiState.isRunning = true;
    aiState.lastQuestion = cleaned;
    setError(null);
    $("ai-submit").disabled = true;
    $("ai-submit").textContent = "Analyzing…";
    $("ai-refresh").disabled = true;

    try {
      const res = await fetchJson("/api/assistant/diagnose", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        timeoutMs: 20000,
        body: JSON.stringify({ question: cleaned, refresh }),
      });
      aiState.sessionResults.unshift(res);
      if (aiState.sessionResults.length > 10) aiState.sessionResults.pop();
      renderResultsFeed();
      announce("Local diagnosis completed.");
    } catch (err) {
      setError(err.message);
    } finally {
      aiState.isRunning = false;
      $("ai-submit").disabled = false;
      $("ai-submit").textContent = "Diagnose";
      $("ai-refresh").disabled = !aiState.lastQuestion;
    }
  }

  async function loadQuestions() {
    try {
      const data = await fetchJson("/api/assistant/questions");
      renderSuggestions(data.questions || []);
    } catch (err) {
      setError(`Could not load suggested questions: ${err.message}`);
    }
  }

  function onActivate() {
    if (!aiState.initialized) {
      aiState.initialized = true;
      $("ai-form").addEventListener("submit", (e) => {
        e.preventDefault();
        runDiagnosis($("ai-question").value, false);
      });
      $("ai-refresh").addEventListener("click", () => {
        if (aiState.lastQuestion) runDiagnosis(aiState.lastQuestion, true);
      });
      $("ai-clear-session").addEventListener("click", () => {
        aiState.sessionResults = [];
        renderResultsFeed();
        announce("Cleared session results.");
      });
      loadQuestions();
      renderResultsFeed();
    }
  }

  window.SysPilotAssistant = { onActivate };
})();
