(() => {
    const $ = (id) => document.getElementById(id);
    const urlParams = new URLSearchParams(window.location.search);
    const urlPid = urlParams.get("pid");
    if (urlPid) {
        document.title = `C4D AI Copilot [${urlPid}]`;
    }

    const state = {
        settings: null,
        models: [],
        messages: [],
        attachments: [],
        mcpUrl: "",
        sessionId: "",
        running: false,
        eventSource: null,
        pendingConfirmId: "",
        cliStatuses: {},
    };

    const CLI_META = [
        { id: "gemini-cli", title: "Google Gemini 账号 (Antigravity agy)", desc: "免费额度 / AI Pro / AI Ultra / Workspace" },
        { id: "claude-cli", title: "Claude 账号 (Claude Code)", desc: "Claude Pro / Max 订阅（需 Node.js）" },
        { id: "codex-cli", title: "OpenAI 账号 (Codex CLI)", desc: "ChatGPT Plus / Pro 订阅（需 Node.js）" },
    ];

    async function apiGet(url) {
        const res = await fetch(url);
        return res.json();
    }

    async function apiPost(url, body = {}) {
        const res = await fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
        });
        return res.json();
    }

    function escapeHtml(str) {
        return String(str || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
    }

    function renderMarkdown(md) {
        let text = escapeHtml(md || "");
        // Fenced code blocks
        text = text.replace(/```(\w*)\n([\s\S]*?)```/g, (_, _lang, code) => `<pre><code>${code}</code></pre>`);
        // Inline code
        text = text.replace(/`([^`\n]+)`/g, "<code>$1</code>");
        // Bold
        text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
        // Paragraphs / line breaks
        return text
            .split(/\n{2,}/)
            .map((p) => (p.startsWith("<pre>") ? p : `<p>${p.replace(/\n/g, "<br/>")}</p>`))
            .join("");
    }

    function scrollBottom() {
        const el = $("chatArea");
        el.scrollTop = el.scrollHeight;
    }

    function setRunning(flag) {
        state.running = flag;
        $("sendBtn").classList.toggle("hidden", flag);
        $("stopBtn").classList.toggle("hidden", !flag);
        $("promptInput").disabled = false;
    }

    function populateModelSelect(models, currentModel) {
        const sel = $("modelSelect");
        sel.innerHTML = "";
        (models || []).forEach((m) => {
            const opt = document.createElement("option");
            opt.value = m.id;
            opt.textContent = m.label || m.id;
            sel.appendChild(opt);
        });
        if (currentModel !== undefined) {
            if (![...sel.options].some((o) => o.value === currentModel) && currentModel) {
                const opt = document.createElement("option");
                opt.value = currentModel;
                opt.textContent = currentModel;
                sel.appendChild(opt);
            }
            sel.value = currentModel;
        }
    }

    function renderAttachments() {
        const bar = $("attachmentBar");
        if (!state.attachments.length) {
            bar.classList.add("hidden");
            bar.innerHTML = "";
            return;
        }
        bar.classList.remove("hidden");
        bar.innerHTML = "";
        state.attachments.forEach((att, idx) => {
            const pill = document.createElement("span");
            pill.className = "att-pill";
            pill.innerHTML = `<span>📎 ${escapeHtml(att.name)}</span><button data-idx="${idx}" title="移除">✕</button>`;
            pill.querySelector("button").onclick = () => {
                state.attachments.splice(idx, 1);
                renderAttachments();
            };
            bar.appendChild(pill);
        });
    }

    function createToolCardElement(tc) {
        const det = document.createElement("details");
        det.className = `tool-card ${tc.status || "running"}`;
        det.dataset.callId = tc.id || "";
        const icon = tc.status === "done" ? "✅" : tc.status === "error" ? "❌" : "⏳";
        det.innerHTML = `
            <summary>
                <span>${icon} <strong>${escapeHtml(tc.name)}</strong></span>
                <span style="color:var(--text-muted);font-size:11px;">${tc.status === "running" ? "执行中…" : "点击展开"}</span>
            </summary>
            <div class="tool-card-body">
                <div style="font-size:11px;color:var(--text-muted);">参数</div>
                <pre class="tc-args">${escapeHtml(JSON.stringify(tc.args || {}, null, 2))}</pre>
                <div class="tc-res-wrap ${tc.result ? "" : "hidden"}">
                    <div style="font-size:11px;color:var(--text-muted);">结果</div>
                    <pre class="tc-res">${tc.result ? escapeHtml(JSON.stringify(tc.result, null, 2).slice(0, 3000)) : ""}</pre>
                </div>
                <div class="tc-img-wrap"></div>
            </div>
        `;
        if (tc.previewUrl) {
            const img = document.createElement("img");
            img.className = "preview-img";
            img.src = tc.previewUrl;
            img.onclick = () => openLightbox(tc.previewUrl);
            det.querySelector(".tc-img-wrap").appendChild(img);
            det.open = true;
        }
        return det;
    }

    function openLightbox(src) {
        $("lightboxImg").src = src;
        $("lightboxModal").classList.remove("hidden");
    }

    function renderMessages() {
        const area = $("chatArea");
        const welcome = $("welcomeBox");
        [...area.querySelectorAll(".msg")].forEach((el) => el.remove());

        if (!state.messages.length) {
            welcome.classList.remove("hidden");
            return;
        }
        welcome.classList.add("hidden");

        state.messages.forEach((m) => {
            const wrap = document.createElement("div");
            wrap.className = `msg ${m.role}`;

            if (m.attachments && m.attachments.length) {
                const row = document.createElement("div");
                row.className = "msg-att-row";
                m.attachments.forEach((a) => {
                    if (a.previewUrl) {
                        const img = document.createElement("img");
                        img.className = "msg-att-thumb";
                        img.src = a.previewUrl;
                        img.onclick = () => openLightbox(a.previewUrl);
                        row.appendChild(img);
                    } else {
                        const chip = document.createElement("span");
                        chip.className = "msg-att-chip";
                        chip.textContent = `📎 ${a.name || "文件"}`;
                        row.appendChild(chip);
                    }
                });
                wrap.appendChild(row);
            }

            if (m.toolCalls && m.toolCalls.length) {
                m.toolCalls.forEach((tc) => wrap.appendChild(createToolCardElement(tc)));
            }

            if (m.content) {
                const bubble = document.createElement("div");
                bubble.className = "msg-bubble";
                bubble.innerHTML = m.role === "assistant" ? renderMarkdown(m.content) : escapeHtml(m.content).replace(/\n/g, "<br/>");
                wrap.appendChild(bubble);
            }

            area.appendChild(wrap);
        });
        scrollBottom();
    }

    async function refreshState() {
        try {
            const data = await apiGet("/api/state");
            if (!data.ok) return;
            state.settings = data.settings;
            state.models = data.models || [];
            state.messages = data.messages || [];
            state.mcpUrl = data.mcpUrl || "";
            state.sessionId = data.sessionId || "";

            const d = data.doc || {};
            const ver = d.c4dVersion || "Cinema 4D";
            const ren = d.renderer ? ` · ${d.renderer}` : "";
            $("docStatus").textContent = `${ver}${ren} · ${d.docName || "Untitled.c4d"} · PID ${data.pid}`;
            $("mcpLabel").textContent = `MCP :${data.port}`;

            $("providerSelect").value = data.activeProvider;
            const curModel = ((data.settings.providers || {})[data.activeProvider] || {}).model || "";
            populateModelSelect(state.models, curModel);
            renderMessages();
        } catch (err) {
            $("docStatus").textContent = "与 Cinema 4D 连接中断，请重新打开面板";
            $("mcpDot").classList.remove("online");
        }
    }

    async function uploadFileObj(file) {
        return new Promise((resolve) => {
            const reader = new FileReader();
            reader.onload = async () => {
                try {
                    const res = await apiPost("/api/upload", {
                        name: file.name || `paste_${Date.now()}.png`,
                        mimeType: file.type || "application/octet-stream",
                        base64: reader.result,
                    });
                    if (res.ok && res.attachment) {
                        state.attachments.push(res.attachment);
                        renderAttachments();
                    }
                } catch (_e) {}
                resolve();
            };
            reader.readAsDataURL(file);
        });
    }

    async function sendPrompt(overrideText) {
        if (state.running) return;
        const input = $("promptInput");
        const text = (overrideText !== undefined ? overrideText : input.value).trim();
        if (!text && !state.attachments.length) return;

        const atts = [...state.attachments];
        if (overrideText === undefined) input.value = "";
        state.attachments = [];
        renderAttachments();

        state.messages.push({ role: "user", content: text || "(附带参考文件)", attachments: atts });
        renderMessages();

        // Create live assistant container
        const area = $("chatArea");
        const liveWrap = document.createElement("div");
        liveWrap.className = "msg assistant";
        const toolsBox = document.createElement("div");
        toolsBox.style.cssText = "display:flex;flex-direction:column;gap:6px;width:100%;";
        const bubble = document.createElement("div");
        bubble.className = "msg-bubble";
        bubble.innerHTML = `<span style="color:var(--text-muted);">思考中…</span>`;
        liveWrap.appendChild(toolsBox);
        liveWrap.appendChild(bubble);
        area.appendChild(liveWrap);
        scrollBottom();

        setRunning(true);
        const startRes = await apiPost("/api/chat/send", { text, attachments: atts });
        if (!startRes.ok) {
            bubble.innerHTML = `<span style="color:var(--danger);">发送失败：${escapeHtml(startRes.error)}</span>`;
            setRunning(false);
            return;
        }

        const blocks = new Map();
        const blockOrder = [];

        function updateLiveText() {
            const combined = blockOrder.map((k) => blocks.get(k)).join("\n\n");
            bubble.innerHTML = combined ? renderMarkdown(combined) : `<span style="color:var(--text-muted);">执行中…</span>`;
            scrollBottom();
        }

        const es = new EventSource(`/api/chat/stream?runId=${encodeURIComponent(startRes.runId)}`);
        state.eventSource = es;

        es.addEventListener("text_delta", (e) => {
            const d = JSON.parse(e.data);
            if (!blocks.has(d.blockId)) {
                blocks.set(d.blockId, "");
                blockOrder.push(d.blockId);
            }
            blocks.set(d.blockId, blocks.get(d.blockId) + (d.delta || ""));
            updateLiveText();
        });

        es.addEventListener("text_block", (e) => {
            const d = JSON.parse(e.data);
            if (!blocks.has(d.blockId)) blockOrder.push(d.blockId);
            blocks.set(d.blockId, d.content || "");
            updateLiveText();
        });

        es.addEventListener("tool_start", (e) => {
            const d = JSON.parse(e.data);
            toolsBox.appendChild(createToolCardElement(d));
            scrollBottom();
        });

        es.addEventListener("tool_end", (e) => {
            const d = JSON.parse(e.data);
            const card = toolsBox.querySelector(`[data-call-id="${CSS.escape(d.id)}"]`);
            if (card) {
                card.className = `tool-card ${d.ok ? "done" : "error"}`;
                card.querySelector("summary").innerHTML = `
                    <span>${d.ok ? "✅" : "❌"} <strong>${escapeHtml(d.name)}</strong></span>
                    <span style="color:var(--text-muted);font-size:11px;">点击展开</span>
                `;
                const wrap = card.querySelector(".tc-res-wrap");
                wrap.classList.remove("hidden");
                card.querySelector(".tc-res").textContent = JSON.stringify(d.result, null, 2).slice(0, 3000);
                if (d.previewUrl) {
                    const img = document.createElement("img");
                    img.className = "preview-img";
                    img.src = d.previewUrl;
                    img.onclick = () => openLightbox(d.previewUrl);
                    card.querySelector(".tc-img-wrap").appendChild(img);
                    card.open = true;
                }
            }
            scrollBottom();
        });

        es.addEventListener("confirm_script", (e) => {
            const d = JSON.parse(e.data);
            state.pendingConfirmId = d.confirmId;
            $("confirmCode").textContent = d.code || "";
            $("confirmModal").classList.remove("hidden");
        });

        es.addEventListener("done", async () => {
            es.close();
            state.eventSource = null;
            setRunning(false);
            await refreshState();
        });

        es.addEventListener("error", (e) => {
            let errText = "连接中断";
            try {
                if (e.data) errText = JSON.parse(e.data).error || errText;
            } catch (_x) {}
            bubble.innerHTML = `<span style="color:var(--danger);">❌ ${escapeHtml(errText)}</span>`;
            es.close();
            state.eventSource = null;
            setRunning(false);
        });
    }

    // ---------------- Settings Modal ----------------
    async function renderCliCards() {
        const box = $("cliCards");
        box.innerHTML = `<div style="color:var(--text-muted);font-size:12px;">正在检测 CLI 安装与登录状态…</div>`;
        const res = await apiGet("/api/cli/status");
        state.cliStatuses = res.statuses || {};
        box.innerHTML = "";

        CLI_META.forEach((meta) => {
            const st = state.cliStatuses[meta.id] || {};
            const isDefault = state.settings && state.settings.activeProvider === meta.id;
            const badgeClass = st.loggedIn ? "ok" : st.installed ? "warn" : "";
            const badgeText = st.loggedIn
                ? `已登录${st.account ? " · " + st.account : ""}`
                : st.installed
                ? "已安装 · 未登录"
                : "未安装";

            const card = document.createElement("div");
            card.className = "cli-card";
            card.innerHTML = `
                <div class="cli-card-top">
                    <div>
                        <div style="font-weight:600;font-size:13px;">${meta.title} ${isDefault ? '<span style="color:var(--accent-hover);font-size:11px;">(当前默认)</span>' : ""}</div>
                        <div style="font-size:11px;color:var(--text-muted);">${meta.desc}</div>
                    </div>
                    <span class="cli-badge ${badgeClass}">${escapeHtml(badgeText)}</span>
                </div>
                <div class="cli-actions">
                    ${!st.installed ? `<button data-act="install">一键安装</button>` : ""}
                    ${st.installed && !st.loggedIn ? `<button data-act="login" class="primary">浏览器登录</button>` : ""}
                    ${st.loggedIn ? `<button data-act="use" class="${isDefault ? "" : "primary"}">${isDefault ? "已设为默认" : "设为默认"}</button>` : ""}
                    ${st.loggedIn ? `<button data-act="logout">退出登录</button>` : ""}
                </div>
                <div class="status-msg" data-msg></div>
            `;

            const msgEl = card.querySelector("[data-msg]");
            card.querySelectorAll("button[data-act]").forEach((btn) => {
                btn.onclick = async () => {
                    const act = btn.dataset.act;
                    btn.disabled = true;
                    if (act === "install") {
                        msgEl.textContent = "正在安装中，请稍候（可能需要 10~60 秒）…";
                        const r = await apiPost("/api/cli/install", { cliType: meta.id });
                        msgEl.textContent = r.ok ? "安装成功！" : `安装失败：${r.error}`;
                        msgEl.className = `status-msg ${r.ok ? "ok" : "err"}`;
                        await renderCliCards();
                    } else if (act === "login") {
                        msgEl.textContent = "正在拉起浏览器授权登录，请在浏览器中完成确认…";
                        const r = await apiPost("/api/cli/login", { cliType: meta.id });
                        msgEl.textContent = r.ok ? "登录成功！" : `登录未完成：${r.error}`;
                        msgEl.className = `status-msg ${r.ok ? "ok" : "err"}`;
                        await renderCliCards();
                    } else if (act === "logout") {
                        await apiPost("/api/cli/logout", { cliType: meta.id });
                        await renderCliCards();
                    } else if (act === "use") {
                        state.settings.activeProvider = meta.id;
                        await apiPost("/api/settings", state.settings);
                        await refreshState();
                        await renderCliCards();
                    }
                    btn.disabled = false;
                };
            });

            box.appendChild(card);
        });
    }

    async function loadApiProviderForm(pid) {
        const cfg = (state.settings.providers || {})[pid] || {};
        $("apiBaseUrl").value = cfg.baseUrl || "";
        $("apiKeyInput").value = cfg.apiKey || "";
        $("apiModelInput").value = cfg.model || "";
        $("apiTestResult").textContent = "";
        const mRes = await apiGet(`/api/models?provider=${encodeURIComponent(pid)}`);
        const dl = $("apiModelDatalist");
        dl.innerHTML = "";
        (mRes.models || []).forEach((m) => {
            const opt = document.createElement("option");
            opt.value = m.id;
            opt.label = m.label || m.id;
            dl.appendChild(opt);
        });
    }

    function loadGeneralForm() {
        const g = (state.settings && state.settings.general) || {};
        $("securityModeSelect").value = g.securityMode || "auto";
        $("languageSelect").value = g.language || "zh";
        $("autoSnapCheckbox").checked = g.autoSnapWindow !== false;
        $("customInstructionsInput").value = g.customInstructions || "";
        $("generalSaveMsg").textContent = "";
    }

    async function openSettingsModal() {
        $("settingsModal").classList.remove("hidden");
        await renderCliCards();
        await loadApiProviderForm($("apiProviderEdit").value);
        loadGeneralForm();
    }

    // ---------------- History Modal ----------------
    async function renderHistoryList() {
        const onlyCur = $("historyOnlyCurrent").checked;
        const q = $("historySearchInput").value.trim().toLowerCase();
        const res = await apiGet(`/api/sessions?onlyCurrent=${onlyCur ? "1" : "0"}`);
        const list = $("historyList");
        list.innerHTML = "";
        const items = (res.sessions || []).filter((s) => {
            if (!q) return true;
            return (s.title || "").toLowerCase().includes(q) || (s.docName || "").toLowerCase().includes(q);
        });
        if (!items.length) {
            list.innerHTML = `<div style="color:var(--text-muted);text-align:center;padding:24px;">暂无历史对话</div>`;
            return;
        }
        items.forEach((s) => {
            const row = document.createElement("div");
            row.className = `history-item ${s.id === state.sessionId ? "active" : ""}`;
            const timeStr = s.updatedAt ? new Date(s.updatedAt * 1000).toLocaleString() : "";
            row.innerHTML = `
                <div style="min-width:0;flex:1;">
                    <div style="font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escapeHtml(s.title)}</div>
                    <div class="history-item-meta">${escapeHtml(s.docName || "未保存工程")} · ${s.messageCount} 条消息 · ${timeStr}</div>
                </div>
                <button class="icon-btn" data-del title="删除">🗑</button>
            `;
            row.onclick = async (e) => {
                if (e.target.closest("[data-del]")) return;
                await apiPost("/api/sessions/load", { sessionId: s.id });
                $("historyModal").classList.add("hidden");
                await refreshState();
            };
            row.querySelector("[data-del]").onclick = async (e) => {
                e.stopPropagation();
                await apiPost("/api/sessions/delete", { sessionId: s.id });
                await renderHistoryList();
                await refreshState();
            };
            list.appendChild(row);
        });
    }

    // ---------------- Wire Events ----------------
    $("sendBtn").onclick = () => sendPrompt();
    $("stopBtn").onclick = async () => {
        await apiPost("/api/chat/stop");
        setRunning(false);
    };

    $("promptInput").addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            sendPrompt();
        }
    });

    document.querySelectorAll(".chip").forEach((chip) => {
        chip.onclick = () => sendPrompt(chip.dataset.prompt);
    });

    $("providerSelect").onchange = async (e) => {
        if (!state.settings) return;
        state.settings.activeProvider = e.target.value;
        await apiPost("/api/settings", state.settings);
        await refreshState();
    };

    $("modelSelect").onchange = async (e) => {
        if (!state.settings) return;
        const pid = state.settings.activeProvider;
        state.settings.providers[pid] = state.settings.providers[pid] || {};
        state.settings.providers[pid].model = e.target.value;
        await apiPost("/api/settings", state.settings);
    };

    $("newChatBtn").onclick = async () => {
        await apiPost("/api/sessions/new");
        await refreshState();
    };

    $("mcpStatus").onclick = async () => {
        if (!state.mcpUrl) return;
        try {
            await navigator.clipboard.writeText(state.mcpUrl);
            const old = $("mcpLabel").textContent;
            $("mcpLabel").textContent = "已复制 MCP URL";
            setTimeout(() => ($("mcpLabel").textContent = old), 1500);
        } catch (_e) {}
    };

    // Attachments: file picker, paste, drag & drop
    $("attachBtn").onclick = () => $("fileInput").click();
    $("fileInput").onchange = async (e) => {
        for (const f of e.target.files) await uploadFileObj(f);
        e.target.value = "";
    };

    $("promptInput").addEventListener("paste", async (e) => {
        const items = (e.clipboardData || {}).items || [];
        for (const item of items) {
            if (item.kind === "file") {
                const f = item.getAsFile();
                if (f) await uploadFileObj(f);
            }
        }
    });

    let dragCounter = 0;
    window.addEventListener("dragenter", (e) => {
        e.preventDefault();
        dragCounter++;
        $("dropOverlay").classList.remove("hidden");
    });
    window.addEventListener("dragleave", (e) => {
        e.preventDefault();
        dragCounter = Math.max(0, dragCounter - 1);
        if (dragCounter === 0) $("dropOverlay").classList.add("hidden");
    });
    window.addEventListener("dragover", (e) => e.preventDefault());
    window.addEventListener("drop", async (e) => {
        e.preventDefault();
        dragCounter = 0;
        $("dropOverlay").classList.add("hidden");
        for (const f of e.dataTransfer.files || []) await uploadFileObj(f);
    });

    // Confirm script modal
    $("approveScriptBtn").onclick = async () => {
        $("confirmModal").classList.add("hidden");
        if (state.pendingConfirmId) {
            await apiPost("/api/chat/confirm", { confirmId: state.pendingConfirmId, approved: true });
            state.pendingConfirmId = "";
        }
    };
    $("declineScriptBtn").onclick = async () => {
        $("confirmModal").classList.add("hidden");
        if (state.pendingConfirmId) {
            await apiPost("/api/chat/confirm", { confirmId: state.pendingConfirmId, approved: false });
            state.pendingConfirmId = "";
        }
    };

    // History modal
    $("historyBtn").onclick = async () => {
        $("historyModal").classList.remove("hidden");
        await renderHistoryList();
    };
    $("closeHistoryBtn").onclick = () => $("historyModal").classList.add("hidden");
    $("historyCloseFooterBtn").onclick = () => $("historyModal").classList.add("hidden");
    $("historySearchInput").oninput = renderHistoryList;
    $("historyOnlyCurrent").onchange = renderHistoryList;
    $("historyNewChatBtn").onclick = async () => {
        await apiPost("/api/sessions/new");
        $("historyModal").classList.add("hidden");
        await refreshState();
    };

    // Settings modal
    $("settingsBtn").onclick = openSettingsModal;
    $("closeSettingsBtn").onclick = () => $("settingsModal").classList.add("hidden");
    document.querySelectorAll(".tab-btn").forEach((btn) => {
        btn.onclick = () => {
            document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
            document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
            btn.classList.add("active");
            $(`tab-${btn.dataset.tab}`).classList.add("active");
        };
    });

    $("apiProviderEdit").onchange = (e) => loadApiProviderForm(e.target.value);

    $("fetchModelsBtn").onclick = async () => {
        const pid = $("apiProviderEdit").value;
        $("apiTestResult").textContent = "正在拉取最新模型列表…";
        $("apiTestResult").className = "status-msg";
        const r = await apiPost("/api/models/fetch", {
            provider: pid,
            config: {
                baseUrl: $("apiBaseUrl").value.trim(),
                apiKey: $("apiKeyInput").value.trim(),
                model: $("apiModelInput").value.trim(),
            },
        });
        if (r.ok) {
            const dl = $("apiModelDatalist");
            dl.innerHTML = "";
            (r.models || []).forEach((m) => {
                const opt = document.createElement("option");
                opt.value = m.id;
                dl.appendChild(opt);
            });
            $("apiTestResult").textContent = `已拉取 ${(r.models || []).length} 个模型`;
            $("apiTestResult").className = "status-msg ok";
        } else {
            $("apiTestResult").textContent = `拉取失败：${r.error}`;
            $("apiTestResult").className = "status-msg err";
        }
    };

    $("testApiBtn").onclick = async () => {
        const pid = $("apiProviderEdit").value;
        $("apiTestResult").textContent = "正在测试连接…";
        $("apiTestResult").className = "status-msg";
        const r = await apiPost("/api/provider/test", {
            provider: pid,
            config: {
                baseUrl: $("apiBaseUrl").value.trim(),
                apiKey: $("apiKeyInput").value.trim(),
                model: $("apiModelInput").value.trim(),
            },
        });
        $("apiTestResult").textContent = r.message || (r.ok ? "连接成功" : "连接失败");
        $("apiTestResult").className = `status-msg ${r.ok ? "ok" : "err"}`;
    };

    $("setDefaultApiBtn").onclick = async () => {
        const pid = $("apiProviderEdit").value;
        state.settings.activeProvider = pid;
        state.settings.providers[pid] = {
            baseUrl: $("apiBaseUrl").value.trim(),
            apiKey: $("apiKeyInput").value.trim(),
            model: $("apiModelInput").value.trim(),
        };
        await apiPost("/api/settings", state.settings);
        $("apiTestResult").textContent = "已保存并设为默认引擎！";
        $("apiTestResult").className = "status-msg ok";
        await refreshState();
    };

    $("saveGeneralBtn").onclick = async () => {
        state.settings.general = {
            securityMode: $("securityModeSelect").value,
            language: $("languageSelect").value,
            autoSnapWindow: $("autoSnapCheckbox").checked,
            customInstructions: $("customInstructionsInput").value,
        };
        await apiPost("/api/settings", state.settings);
        $("generalSaveMsg").textContent = "通用设置已保存！";
        $("generalSaveMsg").className = "status-msg ok";
    };

    $("lightboxModal").onclick = () => $("lightboxModal").classList.add("hidden");

    // Init & periodic health sync (for .c4d file switches)
    refreshState();
    setInterval(async () => {
        if (state.running) return;
        try {
            const h = await apiGet("/health");
            if (h.ok) {
                const ver = h.c4dVersion || "Cinema 4D";
                const ren = h.renderer ? ` · ${h.renderer}` : "";
                $("docStatus").textContent = `${ver}${ren} · ${h.docName || "Untitled.c4d"} · PID ${h.pid}`;
                $("mcpDot").classList.add("online");
            }
        } catch (_e) {
            $("mcpDot").classList.remove("online");
        }
    }, 4000);
})();
