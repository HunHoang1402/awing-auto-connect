  const STATUS_COPY = {
    STOPPED:      { label: "ĐÃ TẮT",                  cls: "",               desc: "Chạm để bật tự động duy trì kết nối Wi-Fi AWING." },
    WATCHING:     { label: "ĐANG BẬT",                cls: "s-watching",     desc: "Đang theo dõi trạng thái kết nối Internet định kỳ." },
    CONNECTED:    { label: "ĐANG BẬT · ĐÃ KẾT NỐI",   cls: "s-connected",    desc: "Kết nối Internet hoạt động ổn định." },
    RECONNECTING: { label: "ĐANG KẾT NỐI LẠI",        cls: "s-reconnecting", desc: "Đang tự động đăng nhập lại cổng Wi-Fi AWING..." },
    ERROR:        { label: "LỖI",                     cls: "s-error",        desc: "Gặp sự cố khi kết nối. Xem chi tiết ở tab Nhật ký." },
  };

  let appState = {
    status: "STOPPED",
    is_running: false,
    last_check: "Chưa kiểm tra",
    reconnect_count: 0,
    locked: false,
    has_pin: false,
    check_every: 30,
    wait_before_click: 0,
    autostart: false,
    close_to_tray: true,
    logs: [],
  };
  let settingsDirty = false;
  let themeLocked = 0;
  function applyTheme(mode) { document.documentElement.dataset.theme = mode === "dark" ? "dark" : "light"; }
  let settingsSaveTimer = null;
  let settingsSavePending = false;
  let settingsSaveInProgress = false;
  let lastLogCount = -1;
  let pinModalHandler = null;
  let toastTimer = null;

  function showToast(msg) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
  }

  function switchTab(name) {
    document.querySelectorAll(".view").forEach(v => v.classList.remove("active"));
    document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
    document.getElementById("tab-" + name).classList.add("active");
    document.querySelector(`.tab-btn[data-tab="${name}"]`).classList.add("active");
  }

  document.querySelectorAll(".tab-btn").forEach(btn => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  function formatMinutesSeconds(totalSeconds) {
    const value = Math.max(0, Number(totalSeconds) || 0);
    const minutes = Math.floor(value / 60);
    const seconds = Math.floor(value % 60);
    return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  }

  function renderState(s) {
    appState = s;
    const key = (s.status || "STOPPED").toUpperCase();
    const meta = STATUS_COPY[key] || STATUS_COPY.STOPPED;

    // Body ambient tint
    document.body.className = "state-" + key.toLowerCase();

    // Status pill & desc
    const pill = document.getElementById("statusPill");
    pill.className = "status-pill " + meta.cls;
    document.getElementById("statusText").textContent = meta.label;
    const descEl = document.getElementById("statusDesc");
    const sessLeft = s.portal_session_remaining_seconds;
    const idleLowSession = !s.is_running && s.portal_session_status === "active" && sessLeft > 0 && sessLeft < 120;
    descEl.textContent = idleLowSession ? "Tự động kết nối đang TẮT, phiên sắp hết. Bấm BẬT để giữ mạng." : meta.desc;
    descEl.style.color = idleLowSession ? "var(--amber)" : "";

    const remaining = Number(s.remaining_seconds || 0);
    const countdown = document.getElementById("countdown");
    countdown.textContent = remaining > 0
      ? `${s.countdown_label || "Còn lại"}: ${formatMinutesSeconds(remaining)}`
      : "";
    const sessionRemaining = document.getElementById("sessionRemaining");
    if (s.portal_session_status === "active") {
      sessionRemaining.textContent = formatMinutesSeconds(s.portal_session_remaining_seconds);
      sessionRemaining.title = "Thời gian còn lại do cổng AWING báo cáo";
    } else if (s.portal_session_status === "expired") {
      sessionRemaining.textContent = "00:00";
      sessionRemaining.title = "Phiên Wi-Fi đã hết hạn";
    } else if (s.portal_session_status === "checking") {
      sessionRemaining.textContent = "Đang đọc…";
      sessionRemaining.title = "Đang lấy thời hạn phiên từ cổng AWING";
    } else {
      sessionRemaining.textContent = "--:--";
      sessionRemaining.title = "Cổng AWING chưa cung cấp thời hạn phiên";
    }

    // Power button
    const wrap = document.getElementById("powerWrap");
    const running = Boolean(s.is_running) || ["WATCHING", "CONNECTED", "RECONNECTING"].includes(key);
    wrap.classList.toggle("is-on", running && key !== "RECONNECTING");
    wrap.classList.toggle("is-reconnecting", key === "RECONNECTING");
    document.getElementById("powerLabel").textContent = running ? "TẮT" : "BẬT";

    // Stats
    document.getElementById("statLastCheck").textContent = s.last_check || "Chưa kiểm tra";
    document.getElementById("statReconnects").textContent = String(s.reconnect_count ?? 0);

    // Lock UI
    const lockPill = document.getElementById("headerLockPill");
    const lockIcon = document.getElementById("headerLockIcon");
    lockPill.classList.toggle("locked", Boolean(s.locked));
    document.getElementById("headerLockText").textContent = s.locked ? "Đã khóa" : "Chưa khóa";
    lockIcon.innerHTML = s.locked
      ? '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>'
      : '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 7.6-1.7"/>';

    const pinTag = document.getElementById("pinStatusTag");
    pinTag.textContent = s.has_pin ? "Đã thiết lập" : "Chưa thiết lập";
    pinTag.classList.toggle("is-set", Boolean(s.has_pin));

    const toggleLockBtn = document.getElementById("toggleLockBtn");
    toggleLockBtn.classList.toggle("amber", !s.locked);
    document.getElementById("toggleLockLabel").textContent = s.locked ? "Mở khóa" : "Khóa điều khiển";

    const update = s.update || {};
    const updateStatus = document.getElementById("updateStatus");
    updateStatus.textContent = update.message || "Chưa kiểm tra cập nhật.";
    const checkUpdateBtn = document.getElementById("checkUpdateBtn");
    checkUpdateBtn.disabled = !update.enabled || update.status === "checking" || update.status === "downloading";
    document.getElementById("restartUpdateBtn").style.display = update.ready ? "inline-flex" : "none";
    const mainUpdateBtn = document.getElementById("mainUpdateBtn");
    const downloading = update.status === "downloading";
    mainUpdateBtn.style.display = update.ready || downloading ? "inline-flex" : "none";
    mainUpdateBtn.disabled = !update.ready;
    mainUpdateBtn.classList.toggle("primary", Boolean(update.ready));
    document.getElementById("mainUpdateLabel").textContent = update.ready ? "Update" : "Đang tải bản mới...";

    if (Date.now() - themeLocked > 3000) applyTheme(s.theme);

    // Settings inputs (don't clobber while user is editing)
    if (!settingsDirty) {
      document.getElementById("checkEveryInput").value = s.check_every ?? 30;
      document.getElementById("waitBeforeInput").value = s.wait_before_click ?? 0;
      const sw = document.getElementById("autostartSwitch");
      sw.classList.toggle("on", Boolean(s.autostart));
      sw.setAttribute("aria-checked", String(Boolean(s.autostart)));
      const closeToTraySw = document.getElementById("closeToTraySwitch");
      closeToTraySw.classList.toggle("on", s.close_to_tray !== false);
      closeToTraySw.setAttribute("aria-checked", String(s.close_to_tray !== false));
      const fastLoginSw = document.getElementById("fastLoginSwitch");
      fastLoginSw.classList.toggle("on", s.fast_login !== false);
      fastLoginSw.setAttribute("aria-checked", String(s.fast_login !== false));
    }

    // Logs
    if (Array.isArray(s.logs) && s.logs.length !== lastLogCount) {
      lastLogCount = s.logs.length;
      const consoleEl = document.getElementById("logConsole");
      consoleEl.innerHTML = "";
      for (const line of s.logs) {
        const div = document.createElement("div");
        div.className = "log-line";
        let prefix = "", body = line;
        if (line.startsWith("[") && line.indexOf("]") > 0 && line.indexOf("]") < 12) {
          const i = line.indexOf("]") + 1;
          prefix = line.slice(0, i);
          body = line.slice(i);
        }
        const low = body.toLowerCase();
        let cls = "log-info";
        if (low.includes("lỗi") || low.includes("error") || low.includes("không có kết nối") || low.includes("thất bại")) cls = "log-err";
        else if (low.includes("cảnh báo") || low.includes("kết nối lại") || low.includes("đã khóa")) cls = "log-warn";
        else if (low.includes("sẵn sàng") || low.includes("bình thường") || low.includes("đã lưu") || low.includes("thành công") || low.includes("đã kết nối")) cls = "log-ok";

        const tsSpan = document.createElement("span");
        tsSpan.className = "log-ts";
        tsSpan.textContent = prefix;
        const msgSpan = document.createElement("span");
        msgSpan.className = cls;
        msgSpan.textContent = body;
        div.appendChild(tsSpan);
        div.appendChild(msgSpan);
        consoleEl.appendChild(div);
      }
      consoleEl.scrollTop = consoleEl.scrollHeight;
    }
  }

  // PIN Verify Modal helper
  function openPinVerify(promptText, onSubmit) {
    pinModalHandler = onSubmit;
    document.getElementById("pinVerifyPrompt").textContent = promptText;
    document.getElementById("pinVerifyError").textContent = "";
    const inp = document.getElementById("pinVerifyInput");
    inp.value = "";
    document.getElementById("pinVerifyModal").classList.add("open");
    setTimeout(() => inp.focus(), 40);
  }

  function closePinVerify() {
    document.getElementById("pinVerifyModal").classList.remove("open");
    pinModalHandler = null;
  }

  async function submitPinVerify() {
    const pin = document.getElementById("pinVerifyInput").value.trim();
    if (!pin) {
      document.getElementById("pinVerifyError").textContent = "Vui lòng nhập mã PIN.";
      return;
    }
    if (pinModalHandler) {
      const err = await pinModalHandler(pin);
      if (err) {
        document.getElementById("pinVerifyError").textContent = err;
        document.getElementById("pinVerifyInput").value = "";
        document.getElementById("pinVerifyInput").focus();
      } else {
        closePinVerify();
      }
    }
  }

  document.getElementById("pinVerifyCancel").addEventListener("click", closePinVerify);
  document.getElementById("pinVerifySubmit").addEventListener("click", submitPinVerify);
  document.getElementById("pinVerifyInput").addEventListener("keydown", e => {
    if (e.key === "Enter") submitPinVerify();
    if (e.key === "Escape") closePinVerify();
  });

  // Exposed for Python native WM_CLOSE veto when locked
    window.__openClosePinModal = function() {
    openPinVerify("Nhập mã PIN để thoát ứng dụng:", async (pin) => {
      const res = await window.pywebview.api.request_close(pin);
      if (res && res.ok) return null;
      return (res && res.error) || "Mã PIN không đúng.";
    });
  };

  window.__requestStopBot = function() {
    openPinVerify("Điều khiển đang bị khóa. Nhập mã PIN để tắt tự động kết nối:", async (pin) => {
      const r2 = await window.pywebview.api.toggle_bot(pin);
      if (r2 && r2.ok) { renderState(r2.state); showToast("Đã tắt tự động kết nối."); return null; }
      return (r2 && r2.error) || "Mã PIN không đúng.";
    });
  };

  window.__requestToggleBot = function() {
    const stopping = Boolean(appState && appState.is_running);
    openPinVerify(stopping
      ? "Điều khiển đang bị khóa. Nhập mã PIN để tắt tự động kết nối:"
      : "Điều khiển đang bị khóa. Nhập mã PIN để bật tự động kết nối:", async (pin) => {
      const r2 = await window.pywebview.api.toggle_bot(pin);
      if (r2 && r2.ok) {
        renderState(r2.state);
        showToast(stopping ? "Đã tắt tự động kết nối." : "Đã bật tự động kết nối.");
        return null;
      }
      return (r2 && r2.error) || "Mã PIN không đúng.";
    });
  };

  async function requestReconnect() {
    const res = await window.pywebview.api.reconnect_now("");
    if (res && res.need_pin) {
      openPinVerify("Điều khiển đang bị khóa. Nhập mã PIN để kết nối lại:", async (pin) => {
        const r2 = await window.pywebview.api.reconnect_now(pin);
        if (r2 && r2.ok) {
          if (r2.state) renderState(r2.state);
          showToast("Đang thực hiện kết nối lại...");
          return null;
        }
        return (r2 && r2.error) || "Mã PIN không đúng.";
      });
      return;
    }
    if (res && res.state) renderState(res.state);
    showToast("Đang thực hiện kết nối lại...");
  }
  window.__requestReconnect = requestReconnect;

  // Set / Change PIN Modal
  function openSetPinModal() {
    document.getElementById("setPinTitle").textContent = appState.has_pin ? "Đổi mã PIN bảo vệ" : "Đặt mã PIN bảo vệ";
    document.getElementById("curPinGroup").style.display = appState.has_pin ? "flex" : "none";
    document.getElementById("curPinInput").value = "";
    document.getElementById("newPinInput").value = "";
    document.getElementById("confirmPinInput").value = "";
    document.getElementById("setPinError").textContent = "";
    document.getElementById("setPinModal").classList.add("open");
    setTimeout(() => (appState.has_pin ? document.getElementById("curPinInput") : document.getElementById("newPinInput")).focus(), 40);
  }

  function closeSetPinModal() {
    document.getElementById("setPinModal").classList.remove("open");
  }

  async function submitSetPin() {
    const cur = document.getElementById("curPinInput").value;
    const np = document.getElementById("newPinInput").value;
    const cp = document.getElementById("confirmPinInput").value;
    const res = await window.pywebview.api.set_pin(cur, np, cp);
    if (!res.ok) {
      document.getElementById("setPinError").textContent = res.error || "Không thể lưu mã PIN.";
      return;
    }
    renderState(res.state);
    closeSetPinModal();
    showToast("Đã cập nhật mã PIN bảo vệ.");
  }

  document.getElementById("setPinBtn").addEventListener("click", openSetPinModal);
  document.getElementById("setPinCancel").addEventListener("click", closeSetPinModal);
  document.getElementById("setPinSubmit").addEventListener("click", submitSetPin);
  ["curPinInput", "newPinInput", "confirmPinInput"].forEach(id => {
    document.getElementById(id).addEventListener("keydown", e => {
      if (e.key === "Enter") submitSetPin();
      if (e.key === "Escape") closeSetPinModal();
    });
  });

  // Power Button Action
  document.getElementById("powerBtn").addEventListener("click", window.__requestToggleBot);

  // Reconnect Now
  document.getElementById("reconnectBtn").addEventListener("click", requestReconnect);

  // Check Network
  document.getElementById("checkNetBtn").addEventListener("click", async () => {
    const btn = document.getElementById("checkNetBtn");
    const lbl = document.getElementById("checkNetLabel");
    btn.disabled = true;
    lbl.textContent = "Đang kiểm tra...";
    try {
      const res = await window.pywebview.api.check_network();
      if (res.state) renderState(res.state);
      if (res && res.checking) {
        showToast("Đang kiểm tra kết nối mạng...");
      } else if (res && res.ok) {
        showToast(res.connected ? "Internet hoạt động bình thường." : "Chưa có kết nối Internet.");
      } else if (res && res.error) {
        showToast(res.error);
      }
    } catch (e) {
      showToast("Lỗi kiểm tra mạng.");
    } finally {
      btn.disabled = false;
      lbl.textContent = "Kiểm tra mạng";
    }
  });

  document.getElementById("checkUpdateBtn").addEventListener("click", async () => {
    try {
      const update = await window.pywebview.api.check_updates();
      const state = await window.pywebview.api.get_state();
      state.update = update;
      renderState(state);
    } catch (e) {
      showToast("Không thể kiểm tra cập nhật.");
    }
  });

  document.getElementById("mainUpdateBtn").addEventListener("click", () => {
    document.getElementById("restartUpdateBtn").click();
  });

  let aboutText = "";
  document.getElementById("aboutBtn").addEventListener("click", async () => {
    try {
      const info = await window.pywebview.api.get_about_info();
      aboutText = [info.name, ...info.details.map(([key, value]) => `${key}: ${value}`)].join("\n");
      document.getElementById("aboutTitle").textContent = info.name;
      document.getElementById("aboutDetails").textContent = aboutText;
      document.getElementById("aboutModal").classList.add("open");
    } catch (error) {
      showToast("Không thể đọc thông tin phiên bản.");
    }
  });
  document.getElementById("aboutCloseBtn").addEventListener("click", () => {
    document.getElementById("aboutModal").classList.remove("open");
  });
  document.getElementById("aboutCopyBtn").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(aboutText);
    } catch (_) {
      const temp = document.createElement("textarea");
      temp.value = aboutText;
      document.body.appendChild(temp);
      temp.select();
      document.execCommand("copy");
      temp.remove();
    }
    showToast("Đã sao chép thông tin phiên bản.");
  });

  document.getElementById("restartUpdateBtn").addEventListener("click", async () => {
    const beginUpdate = async (pin) => {
      const result = await window.pywebview.api.restart_to_update(pin);
      if (result.need_pin) return result.error || "Cần xác thực mã PIN.";
      if (!result.ok) {
        showToast(result.error || "Không thể khởi chạy bộ cài.");
        return null;
      }
      showToast("Đang cài bản mới và khởi động lại ứng dụng...");
      return null;
    };

    try {
      const result = await beginUpdate("");
      if (result) {
        openPinVerify("Điều khiển đang bị khóa. Nhập mã PIN để cập nhật và khởi động lại:", async (pin) => {
          const retry = await beginUpdate(pin);
          return retry || null;
        });
      }
    } catch (e) {
      showToast("Không thể khởi chạy bộ cài cập nhật.");
    }
  });

  // Lock / Unlock
  async function handleToggleLock() {
    const res = await window.pywebview.api.toggle_lock("");
    if (res.need_set_pin) {
      switchTab("settings");
      openSetPinModal();
      return;
    }
    if (res.need_pin) {
      openPinVerify("Nhập mã PIN để mở khóa điều khiển:", async (pin) => {
        const r2 = await window.pywebview.api.toggle_lock(pin);
        if (r2.ok) { renderState(r2.state); showToast("Đã mở khóa điều khiển."); return null; }
        return r2.error || "Mã PIN không đúng.";
      });
      return;
    }
    if (res.ok) {
      renderState(res.state);
      showToast("Đã khóa điều khiển bằng mã PIN.");
    }
  }

  document.getElementById("toggleLockBtn").addEventListener("click", handleToggleLock);
  document.getElementById("headerLockPill").addEventListener("click", handleToggleLock);
  document.getElementById("themeBtn").addEventListener("click", () => {
    const mode = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    applyTheme(mode);
    themeLocked = Date.now();
    window.pywebview.api.set_theme(mode);
  });

  // Settings steppers & switch
  function scheduleSettingsSave() {
    settingsDirty = true;
    clearTimeout(settingsSaveTimer);
    settingsSaveTimer = setTimeout(saveSettings, 350);
  }

  function bindStepper(inputId, minusId, plusId, step, min, max) {
    const inp = document.getElementById(inputId);
    inp.addEventListener("input", () => { settingsDirty = true; });
    inp.addEventListener("change", scheduleSettingsSave);
    document.getElementById(minusId).addEventListener("click", () => {
      const v = Math.max(min, (parseInt(inp.value, 10) || min) - step);
      inp.value = v;
      scheduleSettingsSave();
    });
    document.getElementById(plusId).addEventListener("click", () => {
      const v = Math.min(max, (parseInt(inp.value, 10) || min) + step);
      inp.value = v;
      scheduleSettingsSave();
    });
  }
  bindStepper("checkEveryInput", "ceMinus", "cePlus", 5, 5, 3600);
  bindStepper("waitBeforeInput", "wbMinus", "wbPlus", 1, 0, 60);

  const autoSw = document.getElementById("autostartSwitch");
  function toggleAutostartSw() {
    const on = !autoSw.classList.contains("on");
    autoSw.classList.toggle("on", on);
    autoSw.setAttribute("aria-checked", String(on));
    scheduleSettingsSave();
  }
  autoSw.addEventListener("click", toggleAutostartSw);
  autoSw.addEventListener("keydown", e => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); toggleAutostartSw(); } });
  const closeToTraySw = document.getElementById("closeToTraySwitch");
  function toggleCloseToTray() {
    const on = !closeToTraySw.classList.contains("on");
    closeToTraySw.classList.toggle("on", on);
    closeToTraySw.setAttribute("aria-checked", String(on));
    scheduleSettingsSave();
  }
  const fastLoginSw = document.getElementById("fastLoginSwitch");
  function toggleFastLogin() {
    const on = !fastLoginSw.classList.contains("on");
    fastLoginSw.classList.toggle("on", on);
    fastLoginSw.setAttribute("aria-checked", String(on));
    scheduleSettingsSave();
  }
  fastLoginSw.addEventListener("click", toggleFastLogin);
  fastLoginSw.addEventListener("keydown", e => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); toggleFastLogin(); } });
  closeToTraySw.addEventListener("click", toggleCloseToTray);
  closeToTraySw.addEventListener("keydown", e => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); toggleCloseToTray(); } });

  async function saveSettings() {
    if (settingsSaveInProgress) {
      settingsSavePending = true;
      return;
    }
    settingsSavePending = false;
    settingsSaveInProgress = true;
    try {
      const ce = document.getElementById("checkEveryInput").value;
      const wb = document.getElementById("waitBeforeInput").value;
      const auto = autoSw.classList.contains("on");
      const closeToTray = closeToTraySw.classList.contains("on");
      const fastLogin = fastLoginSw.classList.contains("on");

      const doSave = async (pin) => {
        const res = await window.pywebview.api.save_settings(ce, wb, auto, pin, closeToTray, fastLogin);
        if (res.ok) {
          settingsDirty = false;
          renderState(res.state);
          showToast(res.warning ? res.warning : "Đã lưu cài đặt tự động.");
          return null;
        }
        return res;
      };

      const first = await doSave("");
      if (first && first.need_pin) {
        openPinVerify("Điều khiển đang bị khóa. Nhập mã PIN để lưu cài đặt:", async (pin) => {
          const second = await doSave(pin);
          return second ? (second.error || "Mã PIN không đúng.") : null;
        });
      } else if (first && first.error) {
        showToast(first.error);
      }
    } catch (e) {
      showToast("Không thể lưu cài đặt.");
    } finally {
      settingsSaveInProgress = false;
      if (settingsSavePending) scheduleSettingsSave();
    }
  }

  // Logs
  document.getElementById("clearLogsBtn").addEventListener("click", async () => {
    const res = await window.pywebview.api.clear_logs();
    if (res.state) renderState(res.state);
  });

  document.getElementById("openFolderBtn").addEventListener("click", async () => {
    const res = await window.pywebview.api.open_log_folder();
    if (!res.ok) showToast(res.error || "Không thể mở thư mục.");
  });

  // Bootstrap & periodic sync
  async function syncState() {
    if (!window.pywebview || !window.pywebview.api) return;
    try {
      const s = await window.pywebview.api.get_state();
      renderState(s);
    } catch (e) {}
  }

  // While the window is hidden/minimized the page stops polling and its infinite animations
  // (html.paused). The page knows by itself (document.hidden), so Python never has to call in.
  const root = document.documentElement;
  const syncPaused = () => {
    root.classList.toggle("paused", document.hidden);
    if (!document.hidden) syncState();
  };
  document.addEventListener("visibilitychange", syncPaused);
  syncPaused();

  window.addEventListener("pywebviewready", () => {
    syncState();
    setInterval(() => { if (!document.hidden) syncState(); }, 1200);
  });
