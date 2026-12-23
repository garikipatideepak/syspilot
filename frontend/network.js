"use strict";

(() => {
  const sp = window.SysPilot;
  if (!sp) return;
  const { $, el, fetchJson, announce } = sp;

  const CHART_W = 560;
  const CHART_H = 120;
  const CHART_PAD = 8;

  const netState = {
    initialized: false,
    isRunning: false,
  };

  function setError(message) {
    const banner = $("net-error");
    if (message) {
      $("net-error-msg").textContent = message;
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }

  function setPill(id, text, cls) {
    const node = $(id);
    node.textContent = text;
    node.className = `badge ${cls}`;
  }

  function renderDetailRows(dlId, rows) {
    const dl = $(dlId);
    dl.replaceChildren();
    rows.forEach(([key, value]) => {
      const row = el("div", "detail-row");
      row.appendChild(el("dt", "", key));
      row.appendChild(el("dd", "", value));
      dl.appendChild(row);
    });
  }

  function renderOverview(ov) {
    setPill("net-source", ov.source || "psutil", ov.source && ov.source !== "psutil" ? "badge-ok" : "badge-neutral");
    setPill("net-conn-badge", ov.connected ? "Connected" : "Disconnected", ov.connected ? "badge-ok" : "badge-high");

    const dnsText = Array.isArray(ov.dnsServers) && ov.dnsServers.length
      ? ov.dnsServers.join(", ")
      : "Unavailable";
    const speedText = ov.speedMbps ? `${ov.speedMbps.toLocaleString()} Mbps` : "Unavailable";

    renderDetailRows("net-overview-dl", [
      ["Active Adapter", ov.activeAdapter || "None"],
      ["Local IPv4 (local only)", ov.ipv4 || "Unavailable"],
      ["Default Gateway", ov.gateway || "Unavailable"],
      ["DNS Servers", dnsText],
      ["Link Speed", speedText],
    ]);

    const wifi = ov.wifi;
    if (!wifi) {
      setPill("net-wifi-badge", "Unavailable", "badge-neutral");
      renderDetailRows("net-wifi-dl", [
        ["Signal Strength", "Not on Wi-Fi or unavailable"],
        ["Radio Type", "—"],
        ["Link Rates (Rx / Tx)", "—"],
      ]);
      $("net-wifi-bar").value = 0;
      return;
    }

    const sig = wifi.signalPercent;
    const sigBadge = sig == null ? { text: "Unknown", cls: "badge-neutral", meter: "" }
      : sig >= 70 ? { text: "Strong", cls: "badge-ok", meter: "meter-ok" }
      : sig >= 40 ? { text: "Moderate", cls: "badge-warn", meter: "meter-warn" }
      : { text: "Weak", cls: "badge-high", meter: "meter-high" };

    setPill("net-wifi-badge", sig != null ? `${sig}% · ${sigBadge.text}` : sigBadge.text, sigBadge.cls);
    const bar = $("net-wifi-bar");
    bar.value = sig != null ? Math.max(0, Math.min(100, sig)) : 0;
    bar.className = sigBadge.meter ? `meter ${sigBadge.meter}` : "meter";
    bar.setAttribute("aria-valuetext", sig != null ? `${sig}% signal` : "Unavailable");

    const rates = wifi.receiveRateMbps != null || wifi.transmitRateMbps != null
      ? `${wifi.receiveRateMbps ?? "—"} / ${wifi.transmitRateMbps ?? "—"} Mbps`
      : "Unavailable";

    renderDetailRows("net-wifi-dl", [
      ["Signal Strength", sig != null ? `${sig}%` : "Unavailable"],
      ["Radio Type", wifi.radioType || "Unavailable"],
      ["Link Rates (Rx / Tx)", rates],
    ]);
  }

  function stabilityBadge(stability) {
    const map = {
      good: { text: "Good", cls: "badge-ok" },
      fair: { text: "Fair", cls: "badge-warn" },
      unstable: { text: "Unstable", cls: "badge-high" },
      offline: { text: "Offline", cls: "badge-high" },
    };
    return map[stability] || { text: stability || "Unknown", cls: "badge-neutral" };
  }

  function renderDiagnostics(res) {
    $("net-results").hidden = false;
    renderOverview(res.overview);

    const localMap = {
      connected: { text: "Reachable", cls: "badge-ok" },
      unreachable: { text: "Unreachable", cls: "badge-high" },
      no_adapter: { text: "No adapter", cls: "badge-high" },
      unknown: { text: "Unknown", cls: "badge-neutral" },
    };
    const netMap = {
      online: { text: "Online", cls: "badge-ok" },
      degraded: { text: "Degraded", cls: "badge-warn" },
      offline: { text: "Offline", cls: "badge-high" },
    };
    const dnsMap = {
      ok: { text: "Healthy", cls: "badge-ok" },
      partial: { text: "Partial / Mismatch", cls: "badge-warn" },
      failed: { text: "Failed", cls: "badge-high" },
      skipped: { text: "Skipped", cls: "badge-neutral" },
    };

    const loc = localMap[res.localNetwork] || localMap.unknown;
    const net = netMap[res.internet] || { text: res.internet, cls: "badge-neutral" };
    const dns = dnsMap[res.dns.status] || { text: res.dns.status, cls: "badge-neutral" };

    setPill("net-local-pill", loc.text, loc.cls);
    setPill("net-internet-pill", net.text, net.cls);
    setPill("net-dns-pill", dns.text, dns.cls);
    $("net-summary").textContent = res.summary;

    const ping = res.ping;
    const stab = stabilityBadge(ping.stability);
    setPill("net-stability-badge", stab.text, stab.cls);
    $("net-ping-target").textContent = `Target: ${ping.target} (${ping.received}/${ping.sent} replies)`;
    $("net-min-ms").textContent = ping.minMs != null ? `${ping.minMs.toFixed(1)} ms` : "—";
    $("net-avg-ms").textContent = ping.avgMs != null ? `${ping.avgMs.toFixed(1)} ms` : "—";
    $("net-max-ms").textContent = ping.maxMs != null ? `${ping.maxMs.toFixed(1)} ms` : "—";
    $("net-loss-pct").textContent = `${ping.lossPercent.toFixed(1)}%`;

    const gwNote = res.gatewayPing
      ? `Gateway (${res.gatewayPing.target}): ${res.gatewayPing.received}/${res.gatewayPing.sent} replies, avg ${res.gatewayPing.avgMs != null ? `${res.gatewayPing.avgMs.toFixed(1)} ms` : "—"}`
      : "Gateway ping: unavailable";
    $("net-gw-note").textContent = ping.error ? `${gwNote} · ${ping.error}` : gwNote;

    // DNS table
    $("net-dns-explain").textContent = res.dns.explanation;
    const tbody = $("net-dns-tbody");
    tbody.replaceChildren();
    const rows = [res.dns.system, ...(res.dns.servers || [])];
    rows.forEach((entry) => {
      const tr = document.createElement("tr");
      tr.appendChild(el("td", "mono-cell", entry.server));

      const statusTd = document.createElement("td");
      statusTd.appendChild(el("span", entry.ok ? "badge badge-ok" : "badge badge-high", entry.ok ? "Resolved" : "Failed"));
      tr.appendChild(statusTd);

      tr.appendChild(el("td", "num mono-cell", entry.responseMs != null ? `${entry.responseMs.toFixed(1)} ms` : "—"));
      const valText = entry.ok
        ? entry.addresses.join(", ")
        : (entry.error || "Lookup failed");
      const valTd = el("td", "mono-cell proc-name", valText);
      valTd.title = valText;
      tr.appendChild(valTd);
      tbody.appendChild(tr);
    });
  }

  function renderTrendSvg(samples) {
    const latLine = $("net-lat-line");
    const lossLine = $("net-loss-line");
    if (!samples.length) {
      latLine.setAttribute("points", "");
      lossLine.setAttribute("points", "");
      $("net-hist-scale").textContent = "—";
      $("net-hist-count").textContent = "0 samples";
      return;
    }

    const usableH = CHART_H - CHART_PAD * 2;
    const maxLat = Math.max(50, ...samples.map((s) => s.avgMs ?? 0));

    const latPts = samples.map((s, i) => {
      const x = samples.length === 1 ? CHART_W / 2 : (i / (samples.length - 1)) * CHART_W;
      const y = CHART_PAD + usableH * (1 - Math.min(1, (s.avgMs ?? maxLat) / maxLat));
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });
    const lossPts = samples.map((s, i) => {
      const x = samples.length === 1 ? CHART_W / 2 : (i / (samples.length - 1)) * CHART_W;
      const y = CHART_PAD + usableH * (1 - Math.min(1, (s.lossPercent ?? 0) / 100));
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });

    latLine.setAttribute("points", latPts.join(" "));
    lossLine.setAttribute("points", lossPts.join(" "));
    $("net-hist-scale").textContent = `Scale: Avg latency 0–${maxLat.toFixed(0)} ms · Loss 0–100%`;
    $("net-hist-count").textContent = `${samples.length} sample${samples.length === 1 ? "" : "s"}`;
  }

  function renderHistory(data) {
    const samples = data.samples || [];
    renderTrendSvg(samples);
    const tbody = $("net-hist-tbody");
    tbody.replaceChildren();
    if (!samples.length) {
      const tr = document.createElement("tr");
      const td = el("td", "empty-cell", "No network samples stored yet. Run diagnostics above to record history.");
      td.colSpan = 5;
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    samples.slice().reverse().slice(0, 15).forEach((s) => {
      const tr = document.createElement("tr");
      tr.appendChild(el("td", "mono-cell", new Date(s.recordedAt).toLocaleTimeString()));
      tr.appendChild(el("td", "mono-cell", s.target));
      tr.appendChild(el("td", "num mono-cell", s.avgMs != null ? `${s.avgMs.toFixed(1)} ms` : "—"));
      tr.appendChild(el("td", "num mono-cell", `${s.lossPercent.toFixed(1)}%`));
      const st = stabilityBadge(s.stability);
      const stTd = document.createElement("td");
      stTd.appendChild(el("span", `badge ${st.cls}`, st.text));
      tr.appendChild(stTd);
      tbody.appendChild(tr);
    });
  }

  async function loadOverviewAndHistory() {
    const [ovRes, histRes] = await Promise.allSettled([
      fetchJson("/api/network/overview"),
      fetchJson("/api/network/history?limit=60"),
    ]);

    if (ovRes.status === "fulfilled") {
      renderOverview(ovRes.value);
    } else {
      setError(`Network overview failed: ${ovRes.reason.message}`);
    }

    if (histRes.status === "fulfilled") {
      renderHistory(histRes.value);
    }
  }

  async function runDiagnostics() {
    if (netState.isRunning) return;
    netState.isRunning = true;
    setError(null);
    const btn = $("net-run");
    btn.disabled = true;
    btn.textContent = "Running…";

    try {
      const payload = {
        target: $("net-target").value.trim() || "1.1.1.1",
        dnsDomain: $("net-domain").value.trim() || "example.com",
        count: Number($("net-count").value) || 4,
      };
      const res = await fetchJson("/api/network/diagnostics", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      renderDiagnostics(res);
      const hist = await fetchJson("/api/network/history?limit=60");
      renderHistory(hist);
      announce("Network diagnostics completed.");
    } catch (err) {
      setError(err.message);
    } finally {
      netState.isRunning = false;
      btn.disabled = false;
      btn.textContent = "Run diagnostics";
    }
  }

  function resetClearConfirm() {
    $("net-clear-confirm").hidden = true;
    $("net-clear").hidden = false;
  }

  async function clearHistoryConfirmed() {
    try {
      const res = await fetchJson("/api/network/history?confirm=true", { method: "DELETE" });
      resetClearConfirm();
      const hist = await fetchJson("/api/network/history?limit=60");
      renderHistory(hist);
      setError(null);
      announce(`Cleared ${res.deletedSamples} network samples.`);
    } catch (err) {
      setError(`Clear history failed: ${err.message}`);
    }
  }

  function onActivate() {
    if (!netState.initialized) {
      netState.initialized = true;
      $("net-run").addEventListener("click", runDiagnostics);
      $("net-clear").addEventListener("click", () => {
        $("net-clear").hidden = true;
        $("net-clear-confirm").hidden = false;
      });
      $("net-clear-cancel").addEventListener("click", resetClearConfirm);
      $("net-clear-yes").addEventListener("click", clearHistoryConfirmed);
    }
    loadOverviewAndHistory();
  }

  window.SysPilotNetwork = { onActivate };
})();
