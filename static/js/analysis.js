/**
 * Failure Symptom Audit - Frontend Logic (v3)
 * - Stage fixed to BFT (hidden)
 * - PN free-text input
 * - Server multi-select dropdown
 * - Path hidden, only View / Download actions
 */
(function () {
    "use strict";

    const PROJECT_KEY = window.CURRENT_PROJECT_KEY || "log_system";
    const FIXED_STAGE = "BFT";
    let currentSymptom = null;
    let trendChart = null;
    let lastSnData = [];
    let allServers = [];
    let selectedServers = [];  // empty = ALL

    function qs(sel) { return document.querySelector(sel); }
    function qsa(sel) { return document.querySelectorAll(sel); }
    function pad(n) { return String(n).padStart(2, "0"); }
    function toLocalInput(d) {
        return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()) +
            "T" + pad(d.getHours()) + ":" + pad(d.getMinutes());
    }
    function fromLocalInput(val) {
        if (!val) return null;
        return val.replace("T", " ") + ":00";
    }

    function getFilters() {
        var pnVal = (qs("#pnInput").value || "").trim();
        return {
            project_key: PROJECT_KEY,
            symptom: currentSymptom,
            start_time: fromLocalInput(qs("#startTime").value),
            end_time: fromLocalInput(qs("#endTime").value),
            stages: FIXED_STAGE,
            pns: pnVal || null,
            servers: selectedServers.length ? selectedServers.join(",") : null
        };
    }

    function buildQuery(params) {
        var p = new URLSearchParams();
        Object.entries(params).forEach(function (entry) {
            var k = entry[0], v = entry[1];
            if (v !== null && v !== undefined && v !== "") p.append(k, v);
        });
        return p.toString();
    }

    function apiGet(path, params) {
        return fetch(path + "?" + buildQuery(params))
            .then(function (r) {
                return r.text().then(function (text) {
                    try { return JSON.parse(text); }
                    catch (e) {
                        throw new Error("API returned non-JSON (status " + r.status + ")");
                    }
                });
            })
            .then(function (j) {
                if (j.status === "error") throw new Error(j.message || "API error");
                return j.data !== undefined ? j.data : j;
            });
    }

    // ---------- Time quick ----------
    window.setTimeRange = function (range, btn) {
        qsa(".btn-tq").forEach(function (b) { b.classList.remove("active"); });
        if (btn) btn.classList.add("active");
        var now = new Date();
        var start = new Date(now);
        if (range === "30m") start = new Date(now.getTime() - 30 * 60 * 1000);
        else if (range === "1h") start = new Date(now.getTime() - 60 * 60 * 1000);
        else if (range === "2h") start = new Date(now.getTime() - 2 * 60 * 60 * 1000);
        else if (range === "since12") {
            start = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 12, 0, 0);
            if (start > now) start = new Date(start.getTime() - 24 * 60 * 60 * 1000);
        } else if (range === "today") {
            start = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 0, 0, 0);
        }
        qs("#startTime").value = toLocalInput(start);
        qs("#endTime").value = toLocalInput(now);
    };

    function initTimeRange() {
        setTimeRange("today", qs('.btn-tq[data-range="today"]'));
    }

    // ---------- Server multi-select ----------
    window.toggleMs = function (panelId) {
        var panel = qs("#" + panelId);
        var wasOpen = panel.classList.contains("open");
        qsa(".ms-panel").forEach(function (p) { p.classList.remove("open"); });
        if (!wasOpen) panel.classList.add("open");
    };

    document.addEventListener("click", function (e) {
        if (!e.target.closest(".ms-dropdown")) {
            qsa(".ms-panel").forEach(function (p) { p.classList.remove("open"); });
        }
    });

    function renderServerOptions(values) {
        var container = qs("#serverOptions");
        if (!values.length) {
            container.innerHTML = '<div class="px-3 py-2 text-muted small">Loading...</div>';
            return;
        }
        container.innerHTML = values.map(function (v) {
            var checked = selectedServers.length === 0 || selectedServers.indexOf(v) >= 0 ? "checked" : "";
            return '<label><input type="checkbox" value="' + esc(v) + '" ' + checked +
                ' onchange="onServerChange()"> ' + esc(v) + '</label>';
        }).join("");
    }

    window.onServerChange = function () {
        var checks = qsa("#serverOptions input[type=checkbox]");
        var selected = [];
        var allChecked = true;
        checks.forEach(function (c) {
            if (c.checked) selected.push(c.value);
            else allChecked = false;
        });
        selectedServers = allChecked ? [] : selected;
        qs("#serverLabel").textContent = selectedServers.length === 0 ? "ALL" :
            (selectedServers.length <= 2 ? selectedServers.join(", ") : selectedServers.length + " selected");
    };

    window.msSelectAll = function (type) {
        if (type === "server") {
            qsa("#serverOptions input[type=checkbox]").forEach(function (c) { c.checked = true; });
            onServerChange();
        }
    };

    window.msClearAll = function (type) {
        if (type === "server") {
            qsa("#serverOptions input[type=checkbox]").forEach(function (c) { c.checked = false; });
            onServerChange();
        }
    };

    function loadServers() {
        fetch("/api/get_servers?project_key=" + PROJECT_KEY)
            .then(function (r) { return r.json(); })
            .then(function (j) {
                allServers = (j.servers || j.data || []).slice().sort();
                renderServerOptions(allServers);
                selectedServers = [];
                qs("#serverLabel").textContent = "ALL";
            })
            .catch(function () {
                allServers = [];
                renderServerOptions([]);
            });
    }

    // ---------- Top Symptoms ----------
    function loadTopSymptoms() {
        var f = getFilters();
        apiGet("/api/analysis/top_symptoms", {
            project_key: f.project_key,
            start_time: f.start_time,
            end_time: f.end_time,
            stages: f.stages,
            pns: f.pns,
            servers: f.servers,
            limit: 15
        }).then(function (data) {
            var tabs = qs("#symptomTabs");
            tabs.innerHTML = "";
            if (!data || data.length === 0) {
                tabs.innerHTML = '<span class="text-muted small">No failure symptoms found in this time range</span>';
                currentSymptom = null;
                return;
            }
            data.forEach(function (item, idx) {
                var btn = document.createElement("button");
                btn.className = "symptom-tab" + (idx === 0 ? " active" : "");
                btn.textContent = "#" + item.rank + " " + item.symptom + " (" + item.count + ")";
                btn.dataset.symptom = item.symptom;
                btn.onclick = function () { selectSymptom(item.symptom, btn); };
                tabs.appendChild(btn);
            });
            if (data.length > 0) selectSymptom(data[0].symptom, tabs.querySelector(".symptom-tab"));
        }).catch(function (err) {
            console.error(err);
            qs("#symptomTabs").innerHTML = '<span class="text-danger small">' + esc(err.message) + '</span>';
        });
    }

    function selectSymptom(symptom, btnEl) {
        currentSymptom = symptom;
        qsa(".symptom-tab").forEach(function (b) { b.classList.remove("active"); });
        if (btnEl) btnEl.classList.add("active");
        qs("#symptomTitle").textContent = symptom;
        loadAllPanels();
    }

    function loadAllPanels() {
        if (!currentSymptom) return;
        loadSummary();
        loadTrend();
        loadPnDist();
        loadAffectedSns();
    }

    function loadSummary() {
        var f = getFilters();
        apiGet("/api/analysis/summary", {
            project_key: f.project_key,
            symptom: f.symptom,
            start_time: f.start_time,
            end_time: f.end_time,
            stages: f.stages,
            pns: f.pns,
            servers: f.servers
        }).then(function (d) {
            qs("#cardTotal").textContent = (d.total_events || 0).toLocaleString();
            qs("#cardFirstPass").textContent = (d.first_pass_loss || 0).toLocaleString() + " units";
            qs("#cardNtf").textContent = "+" + (d.ntf_recovered || 0).toLocaleString() + " units";
            qs("#cardNtfRate").textContent = (d.ntf_rate || 0) + "% NTF rate";
            qs("#cardHardFail").textContent = (d.hard_fail || 0).toLocaleString() + " units";
            qs("#cardUniqueSn").textContent = (d.unique_sns || 0).toLocaleString() + " S/Ns";
            qs("#cardFixtures").textContent = (d.fixture_count || 0) + " fixtures";
            qs("#cardTopFixture").textContent = "Top: " + (d.top_fixture || "—");

            var tbody = qs("#fixtureBody");
            if (!d.fixture_rank || d.fixture_rank.length === 0) {
                tbody.innerHTML = '<tr><td colspan="4" class="empty-box">No fixture data</td></tr>';
                return;
            }
            var maxEvents = d.fixture_rank[0].events || 1;
            tbody.innerHTML = d.fixture_rank.map(function (fx) {
                var barW = Math.round((fx.events / maxEvents) * 100);
                return '<tr><td><div class="fw-semibold" style="font-size:0.82rem;">' + esc(fx.fixture) +
                    '</div><div class="fixture-bar"><div class="fixture-bar-fill" style="width:' + barW +
                    '%"></div></div></td><td><span class="fw-bold" style="color:#ea580c;">' + fx.events +
                    '</span> <span class="text-muted">(' + fx.share + '%)</span></td><td>' + fx.share +
                    '%</td><td><button class="btn-audit" onclick="auditFixture(\'' + esc(fx.fixture) +
                    '\')">Audit \u2197</button></td></tr>';
            }).join("");
        }).catch(function (err) { console.error("summary error", err); });
    }

    function loadTrend() {
        var f = getFilters();
        apiGet("/api/analysis/trend", {
            project_key: f.project_key,
            symptom: f.symptom,
            start_time: f.start_time,
            end_time: f.end_time,
            stages: f.stages,
            pns: f.pns,
            servers: f.servers,
            bucket: "hour"
        }).then(function (data) {
            data = data || [];
            var labels = data.map(function (d) {
                var t = d.time || "";
                return t.length >= 13 ? t.slice(5, 13) : t;
            });
            var values = data.map(function (d) { return d.count; });
            var ctx = qs("#trendChart").getContext("2d");
            if (trendChart) trendChart.destroy();
            var maxVal = Math.max.apply(null, values.concat([1]));
            var bgColors = values.map(function (v) {
                return v >= maxVal * 0.7 ? "#ef4444" : "#6366f1";
            });
            trendChart = new Chart(ctx, {
                type: "bar",
                data: {
                    labels: labels,
                    datasets: [{
                        label: "Fail Events", data: values,
                        backgroundColor: bgColors, borderRadius: 3, barPercentage: 0.7
                    }]
                },
                options: {
                    responsive: true, maintainAspectRatio: true,
                    plugins: {
                        legend: { display: false },
                        tooltip: {
                            callbacks: {
                                title: function (items) {
                                    return (data[items[0].dataIndex] || {}).time || "";
                                }
                            }
                        }
                    },
                    scales: {
                        x: { ticks: { font: { size: 10 }, maxRotation: 45 }, grid: { display: false } },
                        y: { beginAtZero: true, ticks: { font: { size: 10 }, stepSize: 1 }, grid: { color: "#f1f5f9" } }
                    }
                }
            });
        }).catch(function (err) { console.error("trend error", err); });
    }

    function loadPnDist() {
        var f = getFilters();
        apiGet("/api/analysis/pn_distribution", {
            project_key: f.project_key,
            symptom: f.symptom,
            start_time: f.start_time,
            end_time: f.end_time,
            stages: f.stages,
            pns: f.pns,
            servers: f.servers
        }).then(function (data) {
            var tbody = qs("#pnBody");
            if (!data || data.length === 0) {
                tbody.innerHTML = '<tr><td colspan="3" class="empty-box">No PN data</td></tr>';
                return;
            }
            tbody.innerHTML = data.map(function (r) {
                return '<tr><td class="fw-semibold">' + esc(r.pn) +
                    '</td><td style="color:#ea580c;font-weight:600;">' + r.events +
                    '</td><td>' + r.unique_sns + '</td></tr>';
            }).join("");
        }).catch(function (err) { console.error("pn error", err); });
    }

    function loadAffectedSns() {
        var f = getFilters();
        apiGet("/api/analysis/affected_sns", {
            project_key: f.project_key,
            symptom: f.symptom,
            start_time: f.start_time,
            end_time: f.end_time,
            stages: f.stages,
            pns: f.pns,
            servers: f.servers,
            limit: 300
        }).then(function (data) {
            lastSnData = data || [];
            var tbody = qs("#snBody");
            qs("#snCountHint").textContent = "Showing " + lastSnData.length + " fail runs";
            if (lastSnData.length === 0) {
                tbody.innerHTML = '<tr><td colspan="8" class="empty-box">No affected S/Ns</td></tr>';
                return;
            }
            tbody.innerHTML = lastSnData.map(function (r) {
                var server = esc(r.server_name);
                var path = esc(r.relative_path);
                var dlHref = "/api/download/" + encodeURIComponent(r.server_name) + "/" +
                    encodeURIComponent(r.relative_path) + "?project_key=" + PROJECT_KEY;
                return '<tr>' +
                    '<td class="fw-semibold font-monospace" style="font-size:0.78rem;">' + esc(r.sn) + '</td>' +
                    '<td>' + esc(r.fixture_id) + '</td>' +
                    '<td>' + esc(r.pn) + '</td>' +
                    '<td class="font-monospace" style="font-size:0.75rem;">' + esc(r.log_time) + '</td>' +
                    '<td><span class="badge bg-info-subtle text-info" style="font-size:0.7rem;">' + esc(r.stage) + '</span></td>' +
                    '<td class="status-fail">' + esc(r.status) + '</td>' +
                    '<td style="font-size:0.75rem;">' + server + '</td>' +
                    '<td><div class="path-actions">' +
                    '<button class="btn-xs view" onclick="openLogPreview(\'' + server + '\',\'' + path + '\')">' +
                    '<i class="bi bi-eye"></i> View</button> ' +
                    '<a class="btn-xs dl" href="' + dlHref + '"><i class="bi bi-download"></i></a>' +
                    '</div></td></tr>';
            }).join("");
        }).catch(function (err) { console.error("sn error", err); });
    }

    window.openLogPreview = function (server, path) {
        var modal = new bootstrap.Modal(qs("#previewModal"));
        qs("#previewTitle").textContent = (path.split("/").pop() || path);
        qs("#previewContent").textContent = "Loading...";
        var dlUrl = "/api/download/" + encodeURIComponent(server) + "/" +
            encodeURIComponent(path) + "?project_key=" + PROJECT_KEY;
        qs("#previewDownloadBtn").href = dlUrl;
        modal.show();
        fetch(dlUrl)
            .then(function (r) {
                if (!r.ok) throw new Error("HTTP " + r.status);
                return r.text();
            })
            .then(function (text) {
                if (text.length > 500000) text = text.slice(0, 500000) + "\n\n... [truncated] ...";
                qs("#previewContent").textContent = text || "(empty file)";
            })
            .catch(function (err) {
                qs("#previewContent").textContent =
                    "無法預覽。\n原因: " + err.message + "\n請改用 Download。\n\nServer: " +
                    server + "\nPath: " + path;
            });
    };

    window.auditFixture = function (fixtureId) {
        var f = getFilters();
        apiGet("/api/analysis/fixture_detail", {
            project_key: f.project_key,
            symptom: f.symptom,
            fixture_id: fixtureId,
            start_time: f.start_time,
            end_time: f.end_time,
            stages: f.stages,
            pns: f.pns,
            servers: f.servers
        }).then(function (data) {
            if (!data || !data.length) { alert("No detail for: " + fixtureId); return; }
            var sns = [], seen = {};
            data.forEach(function (d) {
                if (d.sn && !seen[d.sn]) { seen[d.sn] = true; sns.push(d.sn); }
            });
            alert("Fixture: " + fixtureId + "\nFail runs: " + data.length +
                "\nUnique S/Ns: " + sns.length + "\n\n" + sns.slice(0, 30).join("\n") +
                (sns.length > 30 ? "\n... +" + (sns.length - 30) : ""));
        }).catch(function (err) { alert(err.message); });
    };

    window.exportSNs = function () {
        if (!lastSnData.length) { alert("No data"); return; }
        var headers = ["sn", "fixture_id", "pn", "log_time", "stage", "status", "server_name", "relative_path", "error_code"];
        var rows = lastSnData.map(function (r) {
            return headers.map(function (h) {
                return '"' + String(r[h] || "").replace(/"/g, '""') + '"';
            }).join(",");
        });
        var csv = "\uFEFF" + [headers.join(",")].concat(rows).join("\n");
        var blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
        var url = URL.createObjectURL(blob);
        var a = document.createElement("a");
        a.href = url;
        a.download = "fail_sns_" + (currentSymptom || "x").replace(/\s+/g, "_") + "_" + Date.now() + ".csv";
        a.click();
        URL.revokeObjectURL(url);
    };

    window.applyFilters = function () { loadTopSymptoms(); };

    window.resetFilters = function () {
        selectedServers = [];
        qs("#serverLabel").textContent = "ALL";
        qsa("#serverOptions input").forEach(function (c) { c.checked = true; });
        qs("#pnInput").value = "";
        initTimeRange();
        loadTopSymptoms();
    };

    function esc(s) {
        if (s === null || s === undefined) return "";
        var d = document.createElement("div");
        d.textContent = String(s);
        return d.innerHTML;
    }

    document.addEventListener("DOMContentLoaded", function () {
        initTimeRange();
        loadServers();
        loadTopSymptoms();
    });
})();
