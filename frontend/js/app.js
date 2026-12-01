// Nutritional Insights Phase 3: login gate + dashboard. Data calls carry a Bearer session token.
(() => {
    "use strict";

    const query = new URLSearchParams(location.search);
    const API = (query.get("api") || window.APP_CONFIG?.apiBaseUrl || "/api").replace(/\/+$/, "");
    const TOKEN_KEY = "ni_session_token";

    const MACROS = ["protein", "carbs", "fat"];
    const MACRO_COLORS = { protein: "#2563eb", carbs: "#d97706", fat: "#db2777" };
    const DIET_COLORS = { dash: "#0891b2", keto: "#7c3aed", mediterranean: "#059669", paleo: "#ea580c", vegan: "#65a30d" };
    const PALETTE = ["#2563eb", "#d97706", "#db2777", "#059669", "#7c3aed", "#0891b2", "#ea580c", "#65a30d", "#9ca3af"];

    const state = {
        diet: "all", search: "", sort: "protein", order: "desc", page: 1, pageSize: 10, k: 3,
        recipesOpen: false, clustersOpen: false, scatter: [], log: [], token: localStorage.getItem(TOKEN_KEY) || "", user: null, dashboardStarted: false,
        pending2fa: null, pendingEmail: "",
    };
    const charts = {};
    const latest = {};
    const $ = (id) => document.getElementById(id);

    const cap = (s) => String(s).replace(/\b\w/g, (c) => c.toUpperCase());
    const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    const fmt = (n, digits = 1) => (n === null || n === undefined ? "–" : Number(n).toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits }));
    const dietColor = (diet, i = 0) => DIET_COLORS[diet] || PALETTE[i % PALETTE.length];
    const logAxis = (text) => ({
        type: "logarithmic",
        title: { display: true, text },
        ticks: { maxRotation: 0, callback: (v) => (Number.isInteger(Math.log10(v)) ? Number(v).toLocaleString() : "") },
    });

    // ---------- session ----------

    function setToken(token) {
        state.token = token || "";
        if (token) localStorage.setItem(TOKEN_KEY, token);
        else localStorage.removeItem(TOKEN_KEY);
    }

    function authHeaders() {
        return state.token ? { Authorization: `Bearer ${state.token}` } : {};
    }

    function showLogin(message) {
        $("dashboard").classList.add("hidden");
        $("userBox").classList.add("hidden");
        $("loginScreen").classList.remove("hidden");
        if (message) loginAlert(message);
    }

    function showDashboard(user) {
        state.user = user;
        $("loginScreen").classList.add("hidden");
        $("dashboard").classList.remove("hidden");
        $("userBox").classList.remove("hidden");
        $("userName").textContent = user.name;
        $("userEmail").textContent = user.email;
        $("userProvider").textContent = user.provider === "github" ? "GitHub" : user.provider === "google" ? "Google" : "Email";
        renderTotpPanel(user);
        if (!state.dashboardStarted) {
            state.dashboardStarted = true;
            loadInsights();
            loadSecurity();
        }
    }

    function loginAlert(message) {
        const box = $("loginAlert");
        box.textContent = message;
        box.classList.toggle("hidden", !message);
    }

    async function authApi(endpoint, options = {}) {
        const res = await fetch(`${API}/${endpoint}`, {
            ...options,
            headers: { Accept: "application/json", "Content-Type": "application/json", ...authHeaders(), ...(options.headers || {}) },
        });
        let body;
        try { body = await res.json(); } catch { body = { error: `Unexpected response (HTTP ${res.status})` }; }
        if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
        return body;
    }

    async function restoreSession() {
        // OAuth callback lands here with ?token=...; store it and clean the URL.
        const urlToken = query.get("token");
        if (urlToken) {
            setToken(urlToken);
            history.replaceState(null, "", location.pathname);
        }
        if (query.get("twofactor") === "1" && query.get("pending")) {
            state.pending2fa = query.get("pending");
            state.pendingEmail = query.get("email") || "";
            history.replaceState(null, "", location.pathname);
            showLogin();
            $("totpRow").classList.remove("hidden");
            $("totpCode").focus();
            return;
        }
        if (!state.token) return showLogin();
        try {
            const { user } = await authApi("auth/me");
            showDashboard(user);
        } catch {
            setToken("");
            showLogin();
        }
    }

    async function submitLogin(register) {
        loginAlert("");
        const email = $("authEmail").value.trim();
        const password = $("authPassword").value;
        const name = $("authName").value.trim();
        if (register && !name) return loginAlert("Enter your name.");
        if (!email || !password) return loginAlert("Enter your email and password.");
        const btn = register ? $("registerBtn") : $("loginBtn");
        btn.disabled = true;
        try {
            const body = register ? { email, password, name } : { email, password };
            const res = await authApi(register ? "auth/register" : "auth/login", { method: "POST", body: JSON.stringify(body) });
            if (res.twoFactorRequired) {
                state.pending2fa = res.pending;
                state.pendingEmail = email;
                $("totpRow").classList.remove("hidden");
                $("totpCode").focus();
                loginAlert("");
                return;
            }
            setToken(res.token);
            showDashboard(res.user);
        } catch (err) {
            loginAlert(err.message);
        } finally {
            btn.disabled = false;
        }
    }

    async function submitTotp() {
        loginAlert("");
        const code = $("totpCode").value.trim();
        if (!/^\d{6}$/.test(code)) return loginAlert("Enter the 6-digit code from your authenticator app.");
        $("totpBtn").disabled = true;
        try {
            const { token, user } = await authApi("auth/2fa/verify", { method: "POST", body: JSON.stringify({ email: state.pendingEmail, pending: state.pending2fa, code }) });
            state.pending2fa = null;
            $("totpRow").classList.add("hidden");
            $("totpCode").value = "";
            setToken(token);
            showDashboard(user);
        } catch (err) {
            loginAlert(err.message);
        } finally {
            $("totpBtn").disabled = false;
        }
    }

    async function logout() {
        try { await authApi("auth/logout", { method: "POST", body: "{}" }); } catch { /* token already invalid: fine */ }
        setToken("");
        state.user = null;
        state.dashboardStarted = false;
        state.pending2fa = null;
        $("totpRow").classList.add("hidden");
        showLogin();
    }

    // ---------- API ----------

    async function api(endpoint, params = {}) {
        const qs = new URLSearchParams(
            Object.entries(params).filter(([, v]) => v !== "" && v !== null && v !== undefined && v !== "all")
        ).toString();
        const url = `${API}/${endpoint}${qs ? `?${qs}` : ""}`;
        const started = performance.now();
        let res;
        try {
            res = await fetch(url, { headers: { Accept: "application/json", ...authHeaders() } });
        } catch (err) {
            logRequest(endpoint, qs, "network error", null, performance.now() - started, null);
            setStatus("error", "Cannot reach the Azure Function");
            throw new Error(`Could not reach ${url}. Check that the Function App is running and that its CORS settings allow ${location.origin}.`);
        }
        let body;
        try {
            body = await res.json();
        } catch {
            body = { error: `Unexpected non-JSON response (HTTP ${res.status}) from ${url}` };
        }
        const roundTrip = performance.now() - started;
        logRequest(endpoint, qs, res.status, body.meta?.executionTimeMs, roundTrip, body.meta?.cache);
        if (body.meta) showMeta(body.meta, roundTrip);
        if (res.status === 401) {
            setToken("");
            state.dashboardStarted = false;
            showLogin("Your session expired. Log in again.");
            throw new Error(body.error || "Session expired");
        }
        if (!res.ok) {
            if (res.status >= 500) setStatus("error", "Azure Function returned an error");
            throw new Error(body.error || `HTTP ${res.status}`);
        }
        setStatus("ok", `Connected · ${new URL(url, location.href).host}`);
        return body;
    }

    function setStatus(kind, text) {
        $("statusDot").className = `status-dot status-${kind}`;
        $("statusText").textContent = text;
    }

    function showAlert(message) {
        $("alert").textContent = message;
        $("alert").classList.remove("hidden");
    }

    function hideAlert() {
        $("alert").classList.add("hidden");
    }

    function showMeta(meta, roundTrip) {
        $("metaExec").textContent = `${fmt(meta.executionTimeMs)} ms${meta.coldStart ? " (cold start)" : ""}`;
        $("metaRoundTrip").textContent = `${fmt(roundTrip, 0)} ms`;
        if (meta.cache) {
            $("metaCache").textContent = meta.cache === "memory" ? "Warm memory hit" : meta.cache === "blob" ? "Precomputed blob cache" : "Cache rebuilt (source changed)";
        }
        if (meta.dataset) {
            const d = meta.dataset;
            $("metaBlob").textContent = `${d.storageAccount}/${d.container}/${d.blob}`;
            $("metaBlob").title = `${d.cleanRows.toLocaleString()} clean rows · cache ${d.cacheVersion} built ${d.cacheBuiltAt} in ${d.cacheBuildMs} ms · ETag ${d.etag}`;
            $("metaBlobModified").textContent = d.blobLastModified ? new Date(d.blobLastModified).toLocaleString() : "–";
        }
        const inst = meta.instance || {};
        $("metaInstance").textContent = `${inst.app} · ${inst.region}`;
        $("metaInstance").title = `Python ${inst.python} · generated ${meta.generatedAt}`;
    }

    function logRequest(endpoint, qs, status, fnMs, roundTrip, cache) {
        state.log.unshift({ time: new Date(), request: `GET /${endpoint}${qs ? `?${decodeURIComponent(qs)}` : ""}`, status, fnMs, roundTrip, cache });
        state.log.length = Math.min(state.log.length, 10);
        $("logBody").innerHTML = state.log.map((r) => {
            const ok = typeof r.status === "number" && r.status < 400;
            return `<tr class="border-t">
                <td class="px-4 py-2 whitespace-nowrap">${r.time.toLocaleTimeString()}</td>
                <td class="px-4 py-2"><code>${esc(r.request)}</code></td>
                <td class="px-4 py-2 font-semibold ${ok ? "text-green-700" : "text-red-700"}">${esc(r.status)}</td>
                <td class="px-4 py-2 text-right">${fmt(r.fnMs)}</td>
                <td class="px-4 py-2 text-right">${fmt(r.roundTrip, 0)}</td>
                <td class="px-4 py-2">${esc(r.cache ?? "–")}</td>
            </tr>`;
        }).join("");
    }

    function busy(id, on) {
        $(id).disabled = on;
    }

    // ---------- charts ----------

    function drawChart(key, canvasId, config) {
        if (charts[key]) charts[key].destroy();
        charts[key] = new Chart($(canvasId), config);
    }

    function renderSummary(s) {
        $("sumRecipes").textContent = s.recipes.toLocaleString();
        $("sumRecipesSub").textContent = `${s.dietTypes} diet type${s.dietTypes === 1 ? "" : "s"} · ${s.cuisines} cuisines`;
        if (state.diet === "all") {
            $("sumTopLabel").textContent = "Highest-protein diet";
            $("sumTopDiet").textContent = cap(s.highestProteinDiet.diet);
            $("sumTopDietSub").textContent = `${fmt(s.highestProteinDiet.avgProtein)} g protein per recipe on average`;
        } else {
            $("sumTopLabel").textContent = "Highest-protein recipe";
            $("sumTopDiet").textContent = `${fmt(s.highestProteinRecipe.protein, 0)} g`;
            $("sumTopDietSub").textContent = s.highestProteinRecipe.name;
        }
        $("sumMacros").textContent = `${fmt(s.avgProtein, 0)} / ${fmt(s.avgCarbs, 0)} / ${fmt(s.avgFat, 0)}`;
        $("sumRatio").textContent = fmt(s.medianProteinToCarbs, 2);
        $("sumRatioSub").textContent = `median carbs : fat is ${fmt(s.medianCarbsToFat, 2)}`;
    }

    function renderBar(avg) {
        drawChart("bar", "barChart", {
            type: "bar",
            data: {
                labels: avg.labels.map(cap),
                datasets: MACROS.map((m) => ({ label: cap(m), data: avg.series[m], backgroundColor: MACRO_COLORS[m], borderRadius: 3 })),
            },
            options: {
                maintainAspectRatio: false,
                scales: { y: { beginAtZero: true, title: { display: true, text: "Average grams per recipe" } } },
                plugins: { tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${fmt(c.parsed.y)} g` } } },
            },
        });
    }

    function renderScatter() {
        const log = $("scatterLog").checked;
        const byDiet = {};
        for (const p of state.scatter) {
            if (log && (p.protein <= 0 || p.carbs <= 0)) continue;
            (byDiet[p.diet] ||= []).push({ x: p.protein, y: p.carbs, name: p.name });
        }
        const axis = (text) => (log ? logAxis(`${text}, log scale`) : { beginAtZero: true, title: { display: true, text } });
        drawChart("scatter", "scatterPlot", {
            type: "scatter",
            data: {
                datasets: Object.entries(byDiet).map(([diet, data], i) => ({
                    label: cap(diet), data, backgroundColor: `${dietColor(diet, i)}99`, borderColor: dietColor(diet, i), pointRadius: 3,
                })),
            },
            options: {
                maintainAspectRatio: false,
                scales: { x: axis("Protein (g)"), y: axis("Carbs (g)") },
                plugins: { tooltip: { callbacks: { label: (c) => `${c.raw.name}: ${fmt(c.raw.x)} g protein, ${fmt(c.raw.y)} g carbs` } } },
            },
        });
    }

    function heatColor(v) {
        const mix = (a, b, t) => Math.round(a + (b - a) * t);
        const [from, to] = v >= 0 ? [[243, 244, 246], [29, 78, 216]] : [[243, 244, 246], [220, 38, 38]];
        const t = Math.min(1, Math.abs(v));
        return `rgb(${mix(from[0], to[0], t)}, ${mix(from[1], to[1], t)}, ${mix(from[2], to[2], t)})`;
    }

    function renderHeatmap(corr) {
        const box = $("heatmap");
        box.style.gridTemplateColumns = `auto repeat(${corr.labels.length}, 1fr)`;
        let html = `<div></div>${corr.labels.map((l) => `<div class="hm-label">${esc(l)}</div>`).join("")}`;
        corr.matrix.forEach((row, i) => {
            html += `<div class="hm-label pr-2">${esc(corr.labels[i])}</div>`;
            row.forEach((v, j) => {
                const text = v === null ? "–" : v.toFixed(2);
                const color = v === null ? "#e5e7eb" : heatColor(v);
                const ink = v !== null && Math.abs(v) > 0.55 ? "#fff" : "#1f2937";
                html += `<div class="hm-cell" style="background:${color};color:${ink}" title="${esc(cap(corr.labels[i]))} vs ${esc(corr.labels[j])}: r = ${text}">${text}</div>`;
            });
        });
        html += `<div class="hm-legend"><span>−1</span><span class="hm-scale"></span><span>+1</span></div>`;
        box.innerHTML = html;
    }

    function renderPie(dist) {
        const colors = dist.labels.map((l, i) => (l === "other" ? "#9ca3af" : dist.by === "diet" ? dietColor(l, i) : PALETTE[i % PALETTE.length]));
        const total = dist.values.reduce((a, b) => a + b, 0);
        $("pieCaption").textContent = dist.by === "diet"
            ? "Recipe distribution by diet type."
            : `Recipe distribution by cuisine within the ${cap(state.diet)} diet.`;
        drawChart("pie", "pieChart", {
            type: "pie",
            data: { labels: dist.labels.map(cap), datasets: [{ data: dist.values, backgroundColor: colors, borderColor: "#fff", borderWidth: 2 }] },
            options: {
                maintainAspectRatio: false,
                plugins: {
                    legend: { position: "right" },
                    tooltip: { callbacks: { label: (c) => `${c.label}: ${c.parsed.toLocaleString()} recipes (${((c.parsed / total) * 100).toFixed(1)}%)` } },
                },
            },
        });
    }

    function fillDietOptions(diets) {
        const select = $("dietSelect");
        if (select.options.length > 1) return;
        for (const d of diets) select.add(new Option(cap(d), d));
        select.value = state.diet;
    }

    // ---------- loaders ----------

    async function loadInsights() {
        const ticket = (latest.insights = (latest.insights || 0) + 1);
        busy("insightsBtn", true);
        try {
            const { data } = await api("insights", { diet: state.diet });
            if (ticket !== latest.insights) return;
            hideAlert();
            fillDietOptions(data.dietTypes);
            renderSummary(data.summary);
            renderBar(data.averageMacros);
            state.scatter = data.scatter;
            renderScatter();
            renderHeatmap(data.correlations);
            renderPie(data.distribution);
            $("chartScope").textContent = state.diet === "all"
                ? `All ${data.summary.recipes.toLocaleString()} recipes`
                : `${data.summary.recipes.toLocaleString()} ${cap(state.diet)} recipes`;
        } catch (err) {
            showAlert(err.message);
        } finally {
            busy("insightsBtn", false);
        }
    }

    async function loadRecipes() {
        const ticket = (latest.recipes = (latest.recipes || 0) + 1);
        state.recipesOpen = true;
        $("recipesPanel").classList.remove("hidden");
        busy("recipesBtn", true);
        try {
            const { data } = await api("recipes", {
                diet: state.diet, search: state.search, sort: state.sort, order: state.order, page: state.page, pageSize: state.pageSize,
            });
            if (ticket !== latest.recipes) return;
            hideAlert();
            state.page = data.page;
            $("recipesBody").innerHTML = data.items.length
                ? data.items.map((r) => `<tr class="border-t hover:bg-gray-50">
                    <td class="px-4 py-2">${esc(r.name)}</td>
                    <td class="px-4 py-2"><span class="diet-pill" style="background:${dietColor(r.diet)}">${esc(r.diet)}</span></td>
                    <td class="px-4 py-2 capitalize">${esc(r.cuisine)}</td>
                    <td class="px-4 py-2 text-right">${fmt(r.protein)}</td>
                    <td class="px-4 py-2 text-right">${fmt(r.carbs)}</td>
                    <td class="px-4 py-2 text-right">${fmt(r.fat)}</td>
                    <td class="px-4 py-2 text-right">${fmt(r.proteinToCarbs, 2)}</td>
                </tr>`).join("")
                : `<tr><td colspan="7" class="px-4 py-6 text-center text-gray-500">No recipes match these filters.</td></tr>`;
            const scope = state.diet === "all" ? "" : ` in ${cap(state.diet)}`;
            $("recipesCaption").textContent = `${data.total.toLocaleString()} recipes${scope}${state.search ? ` matching “${state.search}”` : ""}`;
            renderPagination(data);
        } catch (err) {
            showAlert(err.message);
        } finally {
            busy("recipesBtn", false);
        }
    }

    function renderPagination({ page, totalPages, total, pageSize }) {
        const box = $("pagination");
        const wanted = new Set([1, totalPages, page - 1, page, page + 1].filter((n) => n >= 1 && n <= totalPages));
        const pages = [...wanted].sort((a, b) => a - b);
        const btn = (label, target, extra = "") =>
            `<button class="px-3 py-1 bg-gray-300 rounded hover:bg-gray-400" data-page="${target}" ${extra}>${label}</button>`;
        let html = btn("Previous", page - 1, page <= 1 ? "disabled" : "");
        pages.forEach((n, i) => {
            if (i > 0 && n - pages[i - 1] > 1) html += `<span class="px-1 text-gray-500">…</span>`;
            html += btn(n, n, n === page ? 'aria-current="page"' : "");
        });
        html += btn("Next", page + 1, page >= totalPages ? "disabled" : "");
        box.innerHTML = html;
        $("pageInfo").textContent = `Page ${page} of ${totalPages.toLocaleString()} · ${total.toLocaleString()} recipes · ${pageSize} per page`;
    }

    async function loadClusters() {
        const ticket = (latest.clusters = (latest.clusters || 0) + 1);
        state.clustersOpen = true;
        $("clustersPanel").classList.remove("hidden");
        busy("clustersBtn", true);
        try {
            const { data } = await api("clusters", { diet: state.diet, k: state.k });
            if (ticket !== latest.clusters) return;
            hideAlert();
            const total = data.clusters.reduce((a, c) => a + c.size, 0);
            const name = (c) => `C${c.id + 1} · ${c.label}`;
            drawChart("clusters", "clusterChart", {
                type: "scatter",
                data: {
                    datasets: data.clusters.map((c) => ({
                        label: name(c),
                        data: data.points.filter((p) => p.cluster === c.id && p.protein > 0 && p.fat > 0).map((p) => ({ x: p.protein, y: p.fat, name: p.name })),
                        backgroundColor: `${PALETTE[c.id]}99`, borderColor: PALETTE[c.id], pointRadius: 3,
                    })),
                },
                options: {
                    maintainAspectRatio: false,
                    scales: { x: logAxis("Protein (g), log scale"), y: logAxis("Fat (g), log scale") },
                    plugins: { tooltip: { callbacks: { label: (c) => `${c.raw.name}: ${fmt(c.raw.x)} g protein, ${fmt(c.raw.y)} g fat` } } },
                },
            });
            $("clustersBody").innerHTML = data.clusters.map((c) => `<tr class="border-t">
                <td class="px-3 py-2 whitespace-nowrap"><span class="diet-pill" style="background:${PALETTE[c.id]}">C${c.id + 1}</span> ${esc(c.label)}</td>
                <td class="px-3 py-2 text-right">${c.size.toLocaleString()} <span class="text-gray-500">(${((c.size / total) * 100).toFixed(0)}%)</span></td>
                <td class="px-3 py-2 text-right whitespace-nowrap">${fmt(c.centroid.protein, 0)} / ${fmt(c.centroid.carbs, 0)} / ${fmt(c.centroid.fat, 0)}</td>
                <td class="px-3 py-2"><span class="diet-pill" style="background:${dietColor(c.topDiet)}">${esc(c.topDiet)}</span></td>
            </tr>`).join("");
            const scope = state.diet === "all" ? "" : `${cap(state.diet)} `;
            $("clustersCaption").textContent = `${data.k} clusters over ${total.toLocaleString()} ${scope}recipes · features: ${data.features.join(", ")}`;
        } catch (err) {
            showAlert(err.message);
        } finally {
            busy("clustersBtn", false);
        }
    }

    function reloadOpenPanels() {
        if (state.recipesOpen) loadRecipes();
        if (state.clustersOpen) loadClusters();
    }

    // ---------- security & compliance panel + TOTP enrollment ----------

    async function loadSecurity() {
        try {
            const res = await fetch(`${API}/security`, { headers: { Accept: "application/json" } });
            const body = await res.json();
            if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
            $("securityChecks").innerHTML = body.checks.map((c) => `
                <div class="flex items-start gap-2 p-2 rounded border ${c.ok ? "border-green-200 bg-green-50" : "border-amber-200 bg-amber-50"}">
                    <span class="${c.ok ? "text-green-700" : "text-amber-700"} font-bold">${c.ok ? "✓" : "!"}</span>
                    <div><p class="font-semibold">${esc(c.label)}</p><p class="text-xs text-gray-600">${esc(c.detail)}</p></div>
                </div>`).join("");
        } catch (err) {
            $("securityChecks").innerHTML = `<p class="text-red-700">Security status unavailable: ${esc(err.message)}</p>`;
        }
    }

    function totpAlert(message) {
        $("totpAlert").textContent = message || "";
        $("totpAlert").classList.toggle("hidden", !message);
    }

    function renderTotpPanel(user) {
        const isPassword = user.provider === "password";
        $("totpPanel").classList.toggle("hidden", !isPassword);
        if (!isPassword) return;
        $("totpStatus").textContent = user.twoFactor ? "Two-factor is ON for this account. Every login needs a 6-digit code." : "Two-factor is OFF. Add an authenticator app for a second login factor.";
        $("totpSetupBtn").classList.toggle("hidden", user.twoFactor);
        $("totpDisableBtn").classList.toggle("hidden", !user.twoFactor);
        $("totpEnableCode").classList.add("hidden");
        $("totpEnableBtn").classList.add("hidden");
        $("totpSecret").classList.add("hidden");
        totpAlert("");
    }

    async function totpSetup() {
        totpAlert("");
        try {
            const { secret, uri } = await authApi("auth/2fa/setup", { method: "POST", body: "{}" });
            $("totpSecret").textContent = `Add this secret to your authenticator app (or open the otpauth link): ${secret} - ${uri}`;
            $("totpSecret").classList.remove("hidden");
            $("totpEnableCode").classList.remove("hidden");
            $("totpEnableBtn").classList.remove("hidden");
            $("totpEnableCode").focus();
        } catch (err) {
            totpAlert(err.message);
        }
    }

    async function totpToggle(enable) {
        totpAlert("");
        const code = $("totpEnableCode").value.trim();
        if (!/^\d{6}$/.test(code)) return totpAlert("Enter the 6-digit code from your authenticator app.");
        try {
            const { user } = await authApi(enable ? "auth/2fa/enable" : "auth/2fa/disable", { method: "POST", body: JSON.stringify({ code }) });
            $("totpEnableCode").value = "";
            state.user = user;
            renderTotpPanel(user);
            loadSecurity();
        } catch (err) {
            totpAlert(err.message);
        }
    }

    // ---------- GDPR account erasure ----------

    function deleteAlert(message) {
        $("deleteAlert").textContent = message || "";
        $("deleteAlert").classList.toggle("hidden", !message);
    }

    async function deleteAccount() {
        deleteAlert("");
        $("deleteYesBtn").disabled = true;
        try {
            await authApi("auth/account", { method: "DELETE" });
            setToken("");
            state.user = null;
            state.dashboardStarted = false;
            state.pending2fa = null;
            $("deleteConfirm").classList.add("hidden");
            $("totpRow").classList.add("hidden");
            showLogin("Your account and all its data were deleted.");
        } catch (err) {
            deleteAlert(err.message);
        } finally {
            $("deleteYesBtn").disabled = false;
        }
    }

    // ---------- wiring ----------

    function init() {
        $("apiBase").textContent = API;
        if (!window.Chart) {
            showAlert("Chart.js could not be loaded from the CDN, so charts cannot be drawn.");
        } else {
            Chart.defaults.font.family = "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif";
            Chart.defaults.color = "#4b5563";
        }

        $("loginBtn").addEventListener("click", () => submitLogin(false));
        $("registerBtn").addEventListener("click", () => submitLogin(true));
        $("authPassword").addEventListener("keydown", (e) => { if (e.key === "Enter") submitLogin(false); });
        $("totpBtn").addEventListener("click", submitTotp);
        $("totpCode").addEventListener("keydown", (e) => { if (e.key === "Enter") submitTotp(); });
        $("githubBtn").addEventListener("click", () => { location.href = `${API}/auth/github/start`; });
        $("googleBtn").addEventListener("click", () => { location.href = `${API}/auth/google/start`; });
        $("logoutBtn").addEventListener("click", logout);
        $("tabLogin").addEventListener("click", () => setAuthMode(false));
        $("tabRegister").addEventListener("click", () => setAuthMode(true));
        $("securityRefreshBtn").addEventListener("click", loadSecurity);
        $("totpSetupBtn").addEventListener("click", totpSetup);
        $("totpEnableBtn").addEventListener("click", () => totpToggle(true));
        $("totpDisableBtn").addEventListener("click", () => totpToggle(false));
        $("totpEnableCode").addEventListener("keydown", (e) => { if (e.key === "Enter") totpToggle(true); });

        $("insightsBtn").addEventListener("click", () => loadInsights());
        $("recipesBtn").addEventListener("click", () => { state.page = 1; loadRecipes(); });
        $("clustersBtn").addEventListener("click", loadClusters);
        $("scatterLog").addEventListener("change", renderScatter);

        $("dietSelect").addEventListener("change", (e) => {
            state.diet = e.target.value;
            state.page = 1;
            loadInsights();
            reloadOpenPanels();
        });

        let timer;
        $("searchInput").addEventListener("input", (e) => {
            clearTimeout(timer);
            timer = setTimeout(() => {
                state.search = e.target.value.trim();
                state.page = 1;
                loadRecipes();
            }, 350);
        });

        $("sortSelect").addEventListener("change", (e) => {
            [state.sort, state.order] = e.target.value.split(":");
            state.page = 1;
            loadRecipes();
        });

        $("kSelect").addEventListener("change", (e) => {
            state.k = Number(e.target.value);
            if (state.clustersOpen) loadClusters();
        });

        $("resetBtn").addEventListener("click", () => {
            Object.assign(state, { diet: "all", search: "", sort: "protein", order: "desc", page: 1 });
            $("dietSelect").value = "all";
            $("searchInput").value = "";
            $("sortSelect").value = "protein:desc";
            loadInsights();
            reloadOpenPanels();
        });

        $("pagination").addEventListener("click", (e) => {
            const target = e.target.closest("button[data-page]");
            if (!target || target.disabled) return;
            state.page = Number(target.dataset.page);
            loadRecipes();
        });

        $("cleanupInfoBtn").addEventListener("click", () => $("cleanupInfo").classList.toggle("hidden"));

        $("deleteAccountBtn").addEventListener("click", () => { deleteAlert(""); $("deleteConfirm").classList.remove("hidden"); });
        $("deleteNoBtn").addEventListener("click", () => $("deleteConfirm").classList.add("hidden"));
        $("deleteYesBtn").addEventListener("click", deleteAccount);

        restoreSession();
    }

    function setAuthMode(register) {
        $("nameRow").classList.toggle("hidden", !register);
        $("tabLogin").classList.toggle("bg-blue-600", !register);
        $("tabLogin").classList.toggle("text-white", !register);
        $("tabRegister").classList.toggle("bg-blue-600", register);
        $("tabRegister").classList.toggle("text-white", register);
        $("loginBtn").classList.toggle("hidden", register);
        $("registerBtn").classList.toggle("hidden", !register);
        loginAlert("");
    }

    init();
})();
