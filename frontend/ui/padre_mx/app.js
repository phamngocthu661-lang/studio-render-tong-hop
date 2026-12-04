/* ==============================================================================
   DRAMA NHẬT STUDIO — FRONTEND APPLICATION LOGIC (V2.0 - BATCH & CUSTOM OUTPUT)
   ============================================================================== */

document.addEventListener("DOMContentLoaded", () => {
  // State
  let currentMode = "single"; // "single" hoặc "batch"
  let selectedResolution = "1920x1080";
  let selectedFps = 24;
  let batchQueue = []; // [{ id, name, script_text, count, duration }]
  let currentResults = [];
  let socket = null;

  // DOM Elements
  const tabSingle = document.getElementById("tab-single");
  const tabBatch = document.getElementById("tab-batch");
  const tabAdas = document.getElementById("tab-adas");
  const singleScriptSection = document.getElementById("single-script-section");
  const batchScriptSection = document.getElementById("batch-script-section");
  const adasScriptSection = document.getElementById("adas-script-section");
  const projectNameGroup = document.getElementById("project-name-group");
  const projectNameInput = document.getElementById("script-title") || document.getElementById("project-name");
  const legacyProjectNameInput = document.getElementById("project-name");
  const channelNameInput = document.getElementById("channel-name");
  const scriptTextInput = document.getElementById("script-input") || document.getElementById("script-text");
  const legacyScriptTextInput = document.getElementById("script-text");
  const scriptStats = document.getElementById("script-stats");
  const charCountEl = document.getElementById("char-count");
  const estDurationEl = document.getElementById("est-duration");
  const estScenesEl = document.getElementById("est-scenes");
  const btnLoadSample = document.getElementById("btn-load-sample");
  const btnClearScript = document.getElementById("btn-clear-script");
  const outputDirInput = document.getElementById("output-dir");

  // Single file browse
  const singleFileInput = document.getElementById("single-file-input");
  const btnBrowseSingle = document.getElementById("btn-browse-single");

  // Batch elements
  const batchFilesInput = document.getElementById("batch-files-input");
  const btnBrowseBatch = document.getElementById("btn-browse-batch");
  const batchQueueContainer = document.getElementById("batch-queue-container");
  const queueCount = document.getElementById("queue-count");
  const queueList = document.getElementById("queue-list");
  const btnClearQueue = document.getElementById("btn-clear-queue");

  // Stock & Settings
  const stockSelect = document.getElementById("stock-select");
  const availableStockCount = document.getElementById("available-stock-count");
  const autoDeleteStock = document.getElementById("auto-delete-stock");
  const targetStockHoursInput = document.getElementById("target-stock-hours");
  const btnAutoReplenishMain = document.getElementById("btn-auto-replenish-main");
  const btnAutoReplenishModal = document.getElementById("btn-auto-replenish-modal");
  const mainReplenishMsg = document.getElementById("main-replenish-msg");
  const autoEnsureStock = document.getElementById("auto-ensure-stock");
  const cloudNoteLinkMain = document.getElementById("cloud-note-link-main");
  const cloudNoteLinkModal = document.getElementById("cloud-note-link-modal");
  const cloudNoteUrlText = document.getElementById("cloud-note-url-text");
  const cloudNoteCountMain = document.getElementById("cloud-note-count-main");
  const cloudNoteCountModal = document.getElementById("cloud-note-count-modal");
  const btnSyncCloudMain = document.getElementById("btn-sync-cloud-main");
  const btnSyncCloudModal = document.getElementById("btn-sync-cloud-modal");
  const cloudSyncMsg = document.getElementById("cloud-sync-msg");
  const bgmVolSlider = document.getElementById("bgm-vol");
  const bgmVolVal = document.getElementById("bgm-vol-val");

  // Preview Elements
  const previewContainer = document.getElementById("preview-container");
  const previewResTag = document.getElementById("preview-res-tag");
  const previewSubText = document.getElementById("preview-sub-text");
  const previewWatermarkText = document.getElementById("preview-watermark-text");

  // Control & Progress Elements
  const btnProduce = document.getElementById("btn-produce");
  const btnProduceLabel = document.getElementById("btn-produce-label");
  const progressSection = document.getElementById("progress-section");
  const progressMsg = document.getElementById("progress-msg");
  const progressPct = document.getElementById("progress-pct");
  const progressBar = document.getElementById("progress-bar");
  const progressStageName = document.getElementById("progress-stage-name");
  const progressTime = document.getElementById("progress-time");
  const deliverablesBox = document.getElementById("deliverables-box");
  const deliverablesTitle = document.getElementById("deliverables-title");

  // Deliverables Buttons
  const btnWatchVideo = document.getElementById("btn-watch-video");
  const btnOpenDir = document.getElementById("btn-open-dir");
  const btnCopySrt = document.getElementById("btn-copy-srt");
  const btnCopyChapters = document.getElementById("btn-copy-chapters");

  // Stock Modal Elements
  const btnOpenStockModal = document.getElementById("btn-open-stock-modal");
  const stockModal = document.getElementById("stock-modal");
  const btnCloseStockModal = document.getElementById("btn-close-stock-modal") || document.getElementById("btn-close-modal");
  const stockTableBody = document.getElementById("stock-table-body");
  const modalTotalStocks = document.getElementById("modal-total-stocks");
  const btnCleanupUsedStocks = document.getElementById("btn-cleanup-used-stocks");
  const btnRescanStocks = document.getElementById("btn-rescan-stocks");
  const ytUrlInput = document.getElementById("yt-url");
  const btnYtDownload = document.getElementById("btn-yt-download");
  const ytDownloadMsg = document.getElementById("yt-download-msg");

  // Folder Pickers & Stock Dir
  const btnBrowseOutputDir = document.getElementById("btn-browse-output-dir");
  const btnBrowseStockDir = document.getElementById("btn-browse-stock-dir");
  const btnModalBrowseStockDir = document.getElementById("btn-modal-browse-stock-dir");
  const btnApplyModalStockDir = document.getElementById("btn-apply-modal-stock-dir");
  const currentStookPath = document.getElementById("current-stook-path");
  const modalStookDirInput = document.getElementById("modal-stook-dir-input");

  // License Elements
  const btnOpenLicenseModal = document.getElementById("btn-open-license-modal");
  const licenseBadgeText = document.getElementById("license-badge-text");
  const licenseModal = document.getElementById("license-modal");
  const btnCloseLicenseModal = document.getElementById("btn-close-license-modal");
  const licenseHwidText = document.getElementById("license-hwid-text");
  const btnCopyHwid = document.getElementById("btn-copy-hwid");
  const licModalStatus = document.getElementById("lic-modal-status");
  const licModalPlan = document.getElementById("lic-modal-plan");
  const licModalExpiry = document.getElementById("lic-modal-expiry");
  const licenseKeyInput = document.getElementById("license-key-input");
  const btnActivateLicense = document.getElementById("btn-activate-license");
  const licenseModalMsg = document.getElementById("license-modal-msg");
  let isLicenseValid = false;
  window.__initErrors = [];

  function safeSetup(fn, label) {
    try {
      fn();
    } catch (err) {
      window.__initErrors.push({ label, error: String((err && err.stack) || err) });
      console.error(`[InitApp] Lỗi khởi tạo module ${label}:`, err);
    }
  }

  async function initApp() {
    safeSetup(setupLicenseSystem, "LicenseSystem");
    safeSetup(setupModeTabs, "ModeTabs");
    safeSetup(setupSingleFileLoader, "SingleFileLoader");
    safeSetup(setupBatchUploader, "BatchUploader");
    safeSetup(setupFolderPickers, "FolderPickers");
    safeSetup(setupResolutionSelectors, "ResolutionSelectors");
    safeSetup(setupFpsSelectors, "FpsSelectors");
    safeSetup(setupLivePreviewListeners, "LivePreviewListeners");
    safeSetup(setupStockModal, "StockModal");
    safeSetup(setupProductionTrigger, "ProductionTrigger");
    safeSetup(setupChatGPTAndADASSystem, "ChatGPTAndADASSystem");
    safeSetup(setupTelemetryPolling, "TelemetryPolling");
    await checkLicenseStatus();
    await loadConfig();
    await loadStocks();
    connectWebSocket();
  }

  const escapeHtml = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  function setSelectValueSafe(selEl, targetVal) {
    if (!selEl) return false;
    const val = String(targetVal ?? "").trim();
    const opts = Array.from(selEl.options || []);
    if (val && opts.some((o) => o.value === val)) {
      selEl.value = val;
      return true;
    }
    if (opts.length > 0 && !opts.some((o) => o.value === selEl.value)) {
      selEl.value = opts[0].value;
    }
    return false;
  }

  function shortVoiceOptionLabel(nameStr) {
    const s = String(nameStr || "").replace(/\s*\(VoiceStudio Clone\)\s*/gi, "").trim();
    return s.length > 34 ? s.slice(0, 24) + "..." + s.slice(-8) : s;
  }

  function populateVoicePresetSelects(presets, selectedId = "") {
    const list = Array.isArray(presets) ? presets : [];
    const optionsHtml = list
      .map((p) => `<option value="${escapeHtml(p.id)}" title="${escapeHtml(p.name)}">${escapeHtml(shortVoiceOptionLabel(p.name))}</option>`)
      .join("");
    ["voice-preset-select", "adas-voice-select"].forEach((selId) => {
      const sel = document.getElementById(selId);
      if (!sel) return;
      if (list.length > 0) {
        sel.innerHTML = optionsHtml;
      }
      if (selectedId) {
        setSelectValueSafe(sel, selectedId);
      }
    });
  }

  // Nhóm nút chọn một trong nhiều: chỉ một nút có class active.
  function markActive(buttons, isActive) {
    buttons.forEach((btn) => {
      const on = isActive(btn);
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  // Hộp thoại được mở và đóng bằng cách đổi style/class ở nhiều nơi. Theo dõi thay đổi đó để đưa con trỏ bàn phím
  // vào hộp thoại khi mở và trả về nút đã bấm khi đóng.
  function setupDialogFocus() {
    const shown = (el) => getComputedStyle(el).display !== "none";
    document.querySelectorAll(".ui-dialog").forEach((dlg) => {
      let wasOpen = shown(dlg);
      let returnTo = null;
      new MutationObserver(() => {
        const open = shown(dlg);
        if (open === wasOpen) return;
        wasOpen = open;
        if (open) {
          returnTo = document.activeElement;
          const target = dlg.querySelector('[aria-label="Đóng"]');
          if (target) target.focus();
        } else if (returnTo && document.contains(returnTo)) {
          returnTo.focus();
        }
      }).observe(dlg, { attributes: true, attributeFilter: ["style", "class"] });
    });
  }

  // Menu thao tác: nút có data-ui-menu mở phần tử .ui-menu đứng ngay sau nó.
  let openUiMenuKey = null;
  let uiMenuOpenedAt = 0;
  const uiMenuOf = (btn) => (btn ? btn.nextElementSibling : null);

  function closeUiMenu(returnFocus = false) {
    document.querySelectorAll('[data-ui-menu][aria-expanded="true"]').forEach((btn) => {
      btn.setAttribute("aria-expanded", "false");
      uiMenuOf(btn).hidden = true;
      if (returnFocus) btn.focus();
    });
    openUiMenuKey = null;
  }

  function openUiMenu(btn) {
    closeUiMenu();
    const menu = uiMenuOf(btn);
    menu.style.maxHeight = "";
    menu.hidden = false;
    const r = btn.getBoundingClientRect();
    const gap = 6;
    const edge = 8;
    const below = window.innerHeight - r.bottom - gap - edge;
    const above = r.top - gap - edge;
    const openUp = menu.offsetHeight > below && above > below;
    menu.style.maxHeight = `${Math.max(120, openUp ? above : below)}px`;
    menu.style.left = `${Math.max(edge, Math.min(window.innerWidth - menu.offsetWidth - edge, r.right - menu.offsetWidth))}px`;
    menu.style.top = `${openUp ? r.top - gap - menu.offsetHeight : r.bottom + gap}px`;
    btn.setAttribute("aria-expanded", "true");
    openUiMenuKey = btn.dataset.uiMenu;
    uiMenuOpenedAt = Date.now();
  }

  // Danh sách dự án được vẽ lại định kỳ: mở lại menu của đúng dự án đang xem.
  function restoreUiMenu() {
    if (!openUiMenuKey || !openUiMenuKey.startsWith("row:")) return;
    const btn = [...document.querySelectorAll("[data-ui-menu]")].find((b) => b.dataset.uiMenu === openUiMenuKey);
    if (btn) openUiMenu(btn);
    else openUiMenuKey = null;
  }

  function setupUiMenus() {
    // Bắt sự kiện sớm (capture) vì một số nút trong menu chặn sự kiện lan ra ngoài.
    document.addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-ui-menu]");
      if (btn) {
        if (btn.getAttribute("aria-expanded") === "true") closeUiMenu();
        else openUiMenu(btn);
        return;
      }
      const item = ev.target.closest(".ui-menu > button");
      if (item) {
        // Nút đang xử lý sẽ tự khóa và hiện tiến trình, nên giữ menu mở để người dùng thấy.
        setTimeout(() => { if (!item.disabled) closeUiMenu(); }, 0);
      } else if (!ev.target.closest(".ui-menu")) {
        closeUiMenu();
      }
    }, true);
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && openUiMenuKey) closeUiMenu(true);
    });
    document.addEventListener("scroll", (ev) => {
      // Trang vừa cuộn xong có thể báo trễ: không để sự kiện đó đóng menu mới mở.
      if (Date.now() - uiMenuOpenedAt < 250) return;
      if (openUiMenuKey && !(ev.target.closest && ev.target.closest(".ui-menu"))) closeUiMenu();
    }, true);
    window.addEventListener("resize", () => closeUiMenu());
  }

  // 1. Setup 4-Tab Studio Navigation & Mode Tabs
  function switchStudioTab(targetTabId) {
    if (!targetTabId) return;
    const mainArea = document.getElementById("app-main");
    if (mainArea) mainArea.scrollTop = 0;
    document.querySelectorAll(".tab-pane").forEach((pane) => {
      if (pane.id === targetTabId) {
        pane.style.display = "flex";
        pane.classList.remove("hidden");
        pane.classList.add("active");
      } else {
        pane.style.display = "none";
        pane.classList.add("hidden");
        pane.classList.remove("active");
      }
    });

    document.querySelectorAll(".main-tab-btn").forEach((btn) => {
      const btnTarget = btn.dataset.tabTarget || btn.dataset.target;
      if (btnTarget === targetTabId) {
        btn.classList.add("active", "bg-surface-container", "text-primary-container", "border-b-2", "border-primary-container", "font-bold", "shadow-sm");
        btn.classList.remove("text-on-surface-variant", "border-transparent", "font-medium", "font-semibold");
      } else {
        btn.classList.remove("active", "bg-surface-container", "text-primary-container", "border-b-2", "border-primary-container", "font-bold", "shadow-sm");
        btn.classList.add("text-on-surface-variant", "border-transparent", "font-semibold");
      }
    });

    document.querySelectorAll(".quick-tab-jump").forEach((pill) => {
      const pillTarget = pill.dataset.tabTarget || pill.dataset.target || pill.dataset.jump;
      const dot = pill.querySelector(".sub-dot");
      if (pillTarget === targetTabId) {
        pill.className = "quick-tab-jump px-3 py-1.5 rounded-lg bg-primary-container/10 border border-primary-container/40 text-primary-container font-headline font-bold text-xs flex items-center gap-2 shadow-[0_0_12px_rgba(0,230,118,0.12)] transition-all";
        if (dot) dot.classList.remove("hidden");
      } else {
        pill.className = "quick-tab-jump px-3 py-1.5 rounded-lg bg-surface-container-low/60 hover:bg-surface-container border border-outline-variant/20 text-on-surface-variant hover:text-on-surface font-headline font-medium text-xs flex items-center gap-2 transition-all";
        if (dot) dot.classList.add("hidden");
      }
    });

    if (targetTabId === "tab-render") {
      if (batchQueue.length > 0 && (!scriptTextInput || !scriptTextInput.value.trim())) {
        currentMode = "batch";
        updateBatchButtonLabel();
      } else {
        currentMode = "single";
        if (btnProduceLabel) {
          btnProduceLabel.innerText = "Bắt đầu dựng video";
        }
      }
    }
  }

  function setupModeTabs() {
    document.querySelectorAll(".main-tab-btn, .quick-tab-jump").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.tabTarget || btn.dataset.target || btn.dataset.jump;
        if (target) switchStudioTab(target);
      });
    });

    // Nút mở nhanh tab khác (ví dụ: mở Cài đặt từ tab đang làm việc)
    document.querySelectorAll("[data-goto-tab]").forEach((btn) => {
      btn.addEventListener("click", () => switchStudioTab(btn.dataset.gotoTab));
    });

    const btnHeaderTerminal = document.getElementById("btn-header-terminal");
    if (btnHeaderTerminal) {
      btnHeaderTerminal.addEventListener("click", () => {
        switchStudioTab("tab-diagnostics");
        const cmdInput = document.getElementById("terminal-quick-input");
        if (cmdInput) setTimeout(() => cmdInput.focus(), 100);
      });
    }

    if (tabSingle) {
      tabSingle.addEventListener("click", () => {
        currentMode = "single";
        tabSingle.className = "mode-tab active px-3 py-1.5 rounded-md bg-primary-container/15 text-primary-container border border-primary-container/40 text-[11px] font-headline font-bold flex items-center gap-1.5 transition-all shadow-[0_0_12px_rgba(0,230,118,0.15)]";
        if (tabBatch) {
          tabBatch.className = "mode-tab px-3 py-1.5 rounded-md text-on-surface-variant text-[11px] font-headline font-semibold hover:text-on-surface hover:bg-surface-container-low/50 flex items-center gap-1.5 transition-all border border-transparent";
        }
        if (tabAdas) tabAdas.classList.remove("active");
        if (singleScriptSection) {
          singleScriptSection.style.display = "flex";
          singleScriptSection.classList.remove("hidden");
        }
        if (batchScriptSection) {
          batchScriptSection.style.display = "none";
          batchScriptSection.classList.add("hidden");
        }
        if (projectNameGroup) projectNameGroup.style.display = "block";
        if (btnProduceLabel) btnProduceLabel.innerText = "Bắt đầu dựng video";
      });
    }

    if (tabBatch) {
      tabBatch.addEventListener("click", () => {
        currentMode = "batch";
        tabBatch.className = "mode-tab active px-3 py-1.5 rounded-md bg-primary-container/15 text-primary-container border border-primary-container/40 text-[11px] font-headline font-bold flex items-center gap-1.5 transition-all shadow-[0_0_12px_rgba(0,230,118,0.15)]";
        if (tabSingle) {
          tabSingle.className = "mode-tab px-3 py-1.5 rounded-md text-on-surface-variant text-[11px] font-headline font-semibold hover:text-on-surface hover:bg-surface-container-low/50 flex items-center gap-1.5 transition-all border border-transparent";
        }
        if (tabAdas) tabAdas.classList.remove("active");
        if (singleScriptSection) {
          singleScriptSection.style.display = "none";
          singleScriptSection.classList.add("hidden");
        }
        if (batchScriptSection) {
          batchScriptSection.style.display = "block";
          batchScriptSection.classList.remove("hidden");
        }
        if (projectNameGroup) projectNameGroup.style.display = "none";
        updateBatchButtonLabel();
      });
    }

    const btnToggleAdas = document.getElementById("btn-toggle-adas-body");
    if (btnToggleAdas && adasScriptSection) {
      btnToggleAdas.addEventListener("click", () => {
        const isHidden = adasScriptSection.style.display === "none";
        adasScriptSection.style.display = isHidden ? "block" : "none";
        btnToggleAdas.innerText = isHidden ? "🔽 Thu gọn / Mở rộng" : "▶️ Mở rộng Trạm AI";
      });
    }
  }

  function updateBatchButtonLabel() {
    if (!btnProduceLabel) return;
    if (currentMode === "batch") {
      btnProduceLabel.innerText = batchQueue.length > 0
        ? `Dựng ${batchQueue.length} video`
        : "Bắt đầu dựng video";
    } else {
      btnProduceLabel.innerText = "Bắt đầu dựng video";
    }
  }

  // 2. Single File Loader & Sample/Clear Buttons
  function setupSingleFileLoader() {
    if (btnBrowseSingle && singleFileInput) {
      btnBrowseSingle.addEventListener("click", () => singleFileInput.click());
      singleFileInput.addEventListener("change", (e) => {
        const file = e.target.files[0];
        if (!file) return;

        const reader = new FileReader();
        reader.onload = (event) => {
          currentMode = "single";
          if (scriptTextInput) {
            scriptTextInput.value = event.target.result;
            scriptTextInput.dispatchEvent(new Event("input"));
          }
          if (legacyScriptTextInput && legacyScriptTextInput !== scriptTextInput) {
            legacyScriptTextInput.value = event.target.result;
          }
          const baseName = file.name.replace(/\.[^/.]+$/, "");
          if (projectNameInput) projectNameInput.value = baseName;
          if (legacyProjectNameInput && legacyProjectNameInput !== projectNameInput) {
            legacyProjectNameInput.value = baseName;
          }
          updateBatchButtonLabel();
        };
        reader.readAsText(file, "utf-8");
      });
    }

    if (btnLoadSample && scriptTextInput) {
      btnLoadSample.addEventListener("click", () => {
        currentMode = "single";
        const sampleScript = [
          "定年退職の日、夫は「お前とは別に暮らす」と冷たく言い放った。",
          "三十年間、家族のために尽くしてきた私に突きつけられたのは、一枚の離婚届だった。",
          "だが、私が静かに差し出した三十年前の家計ノートを開いた瞬間、夫の顔から血の気が引いていった。",
          "そこには、夫が忘れていたある重大な秘密と、毎月振り込まれ続けていた謎の口座記録が残されていたのだ。"
        ].join("\n");
        scriptTextInput.value = sampleScript;
        if (projectNameInput && !projectNameInput.value.trim()) {
          projectNameInput.value = "K1_DRAMA_SAMPLE";
        }
        scriptTextInput.dispatchEvent(new Event("input"));
        updateBatchButtonLabel();
      });
    }

    if (btnClearScript && scriptTextInput) {
      btnClearScript.addEventListener("click", () => {
        scriptTextInput.value = "";
        scriptTextInput.dispatchEvent(new Event("input"));
      });
    }
  }

  // 3. Batch Uploader & Queue Management
  function setupBatchUploader() {
    if (btnBrowseBatch && batchFilesInput) {
      btnBrowseBatch.addEventListener("click", () => batchFilesInput.click());
      batchFilesInput.addEventListener("change", async (e) => {
        const files = Array.from(e.target.files);
        if (files.length === 0) return;

        for (const file of files) {
          const text = await readFileAsText(file);
          const name = file.name.replace(/\.[^/.]+$/, "");
          const sentences = text.split("\n").filter(l => l.trim().length > 0);

          batchQueue.push({
            id: `job_${Date.now()}_${Math.random().toString(36).substr(2, 4)}`,
            name: name,
            script_text: text,
            sentences_count: sentences.length
          });
        }

        currentMode = "batch";
        renderBatchQueue();
        updateBatchButtonLabel();
        batchFilesInput.value = "";
      });
    }

    if (btnClearQueue) {
      btnClearQueue.addEventListener("click", () => {
        batchQueue = [];
        currentMode = "single";
        renderBatchQueue();
        updateBatchButtonLabel();
      });
    }
  }

  function readFileAsText(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = (e) => resolve(e.target.result);
      reader.onerror = reject;
      reader.readAsText(file, "utf-8");
    });
  }

  function renderBatchQueue() {
    if (!batchQueueContainer || !queueCount || !queueList) return;
    if (batchQueue.length === 0) {
      batchQueueContainer.style.display = "none";
      return;
    }

    batchQueueContainer.style.display = "block";
    queueCount.innerText = batchQueue.length;
    queueList.innerHTML = "";

    batchQueue.forEach((job, idx) => {
      const item = document.createElement("div");
      item.className = "queue-item";
      item.innerHTML = `
        <div>
          <span style="color: var(--accent-green); font-weight: 700; margin-right: 6px;">#${idx+1}</span>
          <span class="queue-item-name">${job.name}</span>
          <span class="queue-item-meta">(${job.sentences_count} câu)</span>
        </div>
        <button type="button" class="queue-item-del" data-idx="${idx}">&times;</button>
      `;
      queueList.appendChild(item);
    });

    // Sự kiện xóa từng item
    document.querySelectorAll(".queue-item-del").forEach(btn => {
      btn.addEventListener("click", () => {
        const idx = parseInt(btn.dataset.idx);
        batchQueue.splice(idx, 1);
        if (batchQueue.length === 0) currentMode = "single";
        renderBatchQueue();
        updateBatchButtonLabel();
      });
    });
  }

  // 3b. Setup Folder Pickers (Thư mục lưu thành phẩm & Kho Stock)
  function syncStoragePathsToUI(sp) {
    if (!sp || typeof sp !== "object") return;
    const pDir = sp.projects_dir || "";
    const fDir = sp.final_video_dir || pDir || "";
    const ssdDir = sp.ssd_staging_dir || "";
    const useSsd = sp.use_ssd_staging !== undefined ? Boolean(sp.use_ssd_staging) : true;

    const adasProjInput = document.getElementById("adas-projects-dir-input");
    const renderProjInput = document.getElementById("render-projects-dir");
    const adasFinalInput = document.getElementById("adas-final-video-dir-input");
    const adasSsdChk = document.getElementById("adas-use-ssd-staging");
    const renderSsdChk = document.getElementById("render-use-ssd-staging");
    const ssdBadge = document.getElementById("adas-ssd-staging-badge");

    if (pDir) {
      if (adasProjInput) adasProjInput.value = pDir;
      if (renderProjInput) renderProjInput.value = pDir;
    }
    if (fDir) {
      if (adasFinalInput) adasFinalInput.value = fDir;
      if (outputDirInput) outputDirInput.value = fDir;
    }
    if (adasSsdChk) adasSsdChk.checked = useSsd;
    if (renderSsdChk) renderSsdChk.checked = useSsd;
    if (ssdBadge && ssdDir) {
      ssdBadge.innerText = `Thư mục tạm: ${ssdDir}`;
    }
    const linkBadge = document.getElementById("adas-projects-link-badge");
    if (linkBadge) {
      if (sp.projects_dir_is_linked_external) {
        const rsStr = Array.isArray(sp.projects_dir_link_reasons) && sp.projects_dir_link_reasons.length
          ? ` (${sp.projects_dir_link_reasons.join(", ")})`
          : "";
        linkBadge.innerText = `Thư mục liên kết ngoài${rsStr}: nút Xóa trong app không xóa file trên đĩa.`;
        linkBadge.classList.remove("hidden");
      } else {
        linkBadge.classList.add("hidden");
      }
    }
  }

  async function updateStoragePathsBackend(payload, showAlert = false) {
    try {
      const res = await fetch("/api/storage-paths", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload || {})
      });
      const data = await res.json();
      if (res.ok && data.success) {
        syncStoragePathsToUI(data);
        if (data.restore_summary && Array.isArray(data.restore_summary.ideas)) {
          if (typeof window.__renderSavedIdeasGlobal === "function") {
            window.__renderSavedIdeasGlobal(data.restore_summary.ideas);
          }
        }
        const rs = data.restore_summary || {};
        appendInstantLogToUI(
          `📂 Đã cập nhật đường dẫn: Folder Project=[${data.projects_dir}] | Nơi Chứa Video Cuối=[${data.final_video_dir}] | Đã load ${rs.total_count ?? 0} dự án (${rs.script_done_count ?? 0} KB xong, ${rs.video_done_count ?? 0} MP4).`,
          "SYSTEM",
          "INFO"
        );
        if (showAlert) {
          alert(
            `✅ Đã cập nhật đường dẫn & nạp dự án thành công!\n\n` +
            `📂 1. Folder Project: ${data.projects_dir}\n` +
            `🎬 2. Nơi Chứa Video Cuối: ${data.final_video_dir}\n` +
            `⚡ Render SSD Staging: ${data.use_ssd_staging ? "ĐANG BẬT (Tự chuyển MP4 sang Nơi Chứa Video Cuối)" : "ĐANG TẮT"}\n\n` +
            `📊 Đã load: ${rs.total_count ?? 0} dự án (${rs.script_done_count ?? 0} kịch bản xong, ${rs.video_done_count ?? 0} video MP4)`
          );
        }
        return data;
      } else {
        alert("❌ Không thể cập nhật đường dẫn: " + (data.detail || "Lỗi không xác định"));
      }
    } catch (e) {
      console.error("Lỗi cập nhật đường dẫn:", e);
      alert("❌ Lỗi kết nối khi cập nhật đường dẫn: " + e.message);
    }
    return null;
  }

  function setupFolderPickers() {
    async function browseAndPickFolder(btnEl, dialogTitle, onPicked) {
      if (!btnEl) return;
      btnEl.disabled = true;
      const origHtml = btnEl.innerHTML;
      btnEl.innerText = "Đang mở…";
      try {
        const res = await fetch("/api/browse-directory", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ title: dialogTitle })
        });
        const data = await res.json();
        if (data && data.path) {
          await onPicked(data.path);
        }
      } catch (e) {
        console.error("Lỗi khi mở hộp thoại chọn thư mục:", e);
        alert("Không thể mở hộp thoại chọn thư mục: " + e.message);
      } finally {
        btnEl.disabled = false;
        btnEl.innerHTML = origHtml;
      }
    }

    // 1A. Nút Chọn Folder Project (Tab 1 & Tab 2)
    const btnAdasPickProj = document.getElementById("btn-adas-pick-projects-dir");
    const btnRenderPickProj = document.getElementById("btn-browse-projects-dir");
    [btnAdasPickProj, btnRenderPickProj].forEach(btn => {
      if (btn) {
        btn.addEventListener("click", () => {
          browseAndPickFolder(btn, "Chọn Folder Project (Chứa Dự Án / Kịch Bản)", async (pickedPath) => {
            await updateStoragePathsBackend({ projects_dir: pickedPath }, true);
          });
        });
      }
    });

    // 1B. Nút Chọn Nơi Chứa Video Cuối (Tab 1 & Tab 2)
    const btnAdasPickFinal = document.getElementById("btn-adas-pick-final-video-dir");
    [btnAdasPickFinal, btnBrowseOutputDir].forEach(btn => {
      if (btn) {
        btn.addEventListener("click", () => {
          browseAndPickFolder(btn, "Chọn Nơi Chứa Video Cuối (Ổ Lưu MP4 Sau Khi Render SSD)", async (pickedPath) => {
            await updateStoragePathsBackend({ final_video_dir: pickedPath }, true);
          });
        });
      }
    });

    // 1B-2. Nút Tự Chọn Folder Lưu Tạm (SSD Staging)
    const btnAdasPickSsd = document.getElementById("btn-adas-pick-ssd-staging-dir");
    if (btnAdasPickSsd) {
      btnAdasPickSsd.addEventListener("click", () => {
        browseAndPickFolder(btnAdasPickSsd, "Chọn Thư Mục Lưu Tạm Khi Render (SSD Staging)", async (pickedPath) => {
          await updateStoragePathsBackend({ ssd_staging_dir: pickedPath, use_ssd_staging: true }, true);
        });
      });
    }

    // 1C. Nhấn Enter trên các ô nhập đường dẫn Folder Project / Nơi Chứa Video Cuối
    const adasProjInput = document.getElementById("adas-projects-dir-input");
    const renderProjInput = document.getElementById("render-projects-dir");
    [adasProjInput, renderProjInput].forEach(inp => {
      if (inp) {
        inp.addEventListener("keydown", async (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            const val = inp.value.trim();
            if (val) await updateStoragePathsBackend({ projects_dir: val }, true);
          }
        });
        inp.addEventListener("change", async () => {
          const val = inp.value.trim();
          if (val) await updateStoragePathsBackend({ projects_dir: val }, false);
        });
      }
    });

    const adasFinalInput = document.getElementById("adas-final-video-dir-input");
    [adasFinalInput, outputDirInput].forEach(inp => {
      if (inp) {
        inp.addEventListener("keydown", async (e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            const val = inp.value.trim();
            if (val) await updateStoragePathsBackend({ final_video_dir: val }, true);
          }
        });
        inp.addEventListener("change", async () => {
          const val = inp.value.trim();
          if (val) await updateStoragePathsBackend({ final_video_dir: val }, false);
        });
      }
    });

    // 1D. Checkbox Bật/Tắt Render SSD Staging
    const adasSsdChk = document.getElementById("adas-use-ssd-staging");
    const renderSsdChk = document.getElementById("render-use-ssd-staging");
    [adasSsdChk, renderSsdChk].forEach(chk => {
      if (chk) {
        chk.addEventListener("change", async () => {
          await updateStoragePathsBackend({ use_ssd_staging: chk.checked }, false);
        });
      }
    });

    // 1E. Nút Mở Nơi Chứa Video Cuối
    const btnOpenFinalDir = document.getElementById("btn-adas-open-final-video-dir");
    if (btnOpenFinalDir) {
      btnOpenFinalDir.addEventListener("click", async () => {
        const fPath = (adasFinalInput && adasFinalInput.value.trim()) || (outputDirInput && outputDirInput.value.trim()) || "projects";
        await openSystemFolder(fPath);
      });
    }

    // 2. Nút chọn kho stock ngoài màn hình chính
    if (btnBrowseStockDir) {
      btnBrowseStockDir.addEventListener("click", async () => {
        await pickAndChangeStockDir(btnBrowseStockDir, "Chọn thư mục kho");
      });
    }

    // 3. Nút chọn kho stock trong Modal
    if (btnModalBrowseStockDir) {
      btnModalBrowseStockDir.addEventListener("click", async () => {
        await pickAndChangeStockDir(btnModalBrowseStockDir, "Chọn");
      });
    }

    // 4. Nút Áp Dụng đường dẫn kho stock gõ tay/dán trong Modal
    if (btnApplyModalStockDir && modalStookDirInput) {
      btnApplyModalStockDir.addEventListener("click", async () => {
        const customPath = modalStookDirInput.value.trim();
        if (!customPath) {
          alert("Vui lòng nhập hoặc dán đường dẫn thư mục Kho Stock!");
          return;
        }
        await applyNewStockDirectory(customPath);
      });

      modalStookDirInput.addEventListener("keydown", async (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          const customPath = modalStookDirInput.value.trim();
          if (customPath) {
            await applyNewStockDirectory(customPath);
          }
        }
      });
    }
  }

  async function pickAndChangeStockDir(btnElement, originalText) {
    if (btnElement) {
      btnElement.disabled = true;
      btnElement.innerText = "Đang mở…";
    }
    try {
      const res = await fetch("/api/browse-directory", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: "Chọn Thư Mục Chứa Video Stock Nền" })
      });
      const data = await res.json();
      if (data && data.path) {
        await applyNewStockDirectory(data.path);
      }
    } catch (e) {
      console.error("Lỗi chọn kho stock:", e);
      alert("Lỗi khi mở chọn kho stock: " + e.message);
    } finally {
      if (btnElement) {
        btnElement.disabled = false;
        btnElement.innerText = originalText;
      }
    }
  }

  async function applyNewStockDirectory(newPath) {
    try {
      const res = await fetch("/api/stocks/set-directory", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ directory: newPath })
      });
      const data = await res.json();
      if (res.ok && data.success) {
        await loadStocks();
        alert(`✅ Đã chuyển sang kho Stock mới thành công!\n📁 Đường dẫn: ${newPath}\n📊 Tổng cộng: ${data.data.total} video (${data.data.available_count} khả dụng)`);
      } else {
        alert("❌ Lỗi chuyển kho stock: " + (data.detail || "Thư mục không tồn tại hoặc không hợp lệ"));
      }
    } catch (e) {
      alert("❌ Lỗi kết nối khi cập nhật kho stock: " + e.message);
    }
  }

  // 4. Load Config từ Backend
  async function loadConfig() {
    try {
      const res = await fetch("/api/config");
      const data = await res.json();
      if (data.gpu_name) {
        const gpuEl = document.getElementById("gpu-name");
        if (gpuEl) gpuEl.innerText = data.gpu_name;
      }
      if (data.storage_paths) {
        syncStoragePathsToUI(data.storage_paths);
      } else {
        syncStoragePathsToUI(data);
        try {
          const spRes = await fetch("/api/storage-paths");
          if (spRes.ok) {
            const spData = await spRes.json();
            syncStoragePathsToUI(spData);
          }
        } catch (_) {}
      }
    } catch (e) {
      console.warn("Không thể tải config:", e);
    }
  }

  // 5. Resolution & FPS
  function setupResolutionSelectors() {
    const btns = document.querySelectorAll("#resolution-grid .res-card");
    btns.forEach(btn => {
      btn.addEventListener("click", () => {
        markActive(btns, (b) => b === btn);
        selectedResolution = btn.dataset.res;
        updatePreviewDimensions();
      });
    });
  }

  function setupFpsSelectors() {
    const pills = document.querySelectorAll("#fps-pills .pill");
    pills.forEach(pill => {
      pill.addEventListener("click", () => {
        markActive(pills, (p) => p === pill);
        selectedFps = parseInt(pill.dataset.fps);
        updatePreviewDimensions();
      });
    });
  }

  function updatePreviewDimensions() {
    if (previewResTag) {
      previewResTag.innerText = `${selectedResolution} @ ${selectedFps}FPS`;
    }
    const specRes = document.getElementById("spec-res");
    if (specRes) specRes.innerText = selectedResolution;
    const specFps = document.getElementById("spec-fps");
    if (specFps) specFps.innerText = `${selectedFps} FPS`;

    const resPill = document.getElementById("preview-spec-res-pill");
    if (resPill) {
      const labelMap = {
        "1920x1080": "1920x1080 (Full HD)",
        "1280x720": "1280x720 (HD)",
        "2560x1440": "2560x1440 (2K QHD)",
        "3840x2160": "3840x2160 (4K UHD)",
        "1080x1920": "1080x1920 (Shorts 9:16)"
      };
      resPill.innerText = labelMap[selectedResolution] || selectedResolution;
    }
    const fpsPill = document.getElementById("preview-spec-fps-pill");
    if (fpsPill) {
      fpsPill.innerText = `${selectedFps} FPS`;
    }
    const masterTag = document.getElementById("preview-master-tag");
    if (masterTag) {
      masterTag.innerText = selectedResolution === "1080x1920" ? "SHORTS 9:16 • MASTER" : "16:9 • MASTER";
    }

    if (previewContainer) {
      if (selectedResolution === "1080x1920") {
        previewContainer.style.aspectRatio = "9 / 16";
        previewContainer.style.maxHeight = "480px";
        previewContainer.style.margin = "0 auto";
      } else {
        previewContainer.style.aspectRatio = "16 / 9";
        previewContainer.style.maxHeight = "none";
      }
    }
  }

  // 6. Live Preview & 5-Layer Timeline Playback Controller
  let previewSentencesList = [
    "定年退職の日、夫は「お前とは別に暮らす」と冷たく言い放った。",
    "三十年間、家族のために尽くしてきた私に突きつけられたのは、一枚の離婚届だった。",
    "だが、私が静かに差し出した三十年前の家計ノートを開いた瞬間、夫の顔から血の気が引いていった。",
    "そこには、夫が忘れていたある重大な秘密と、毎月振り込まれ続けていた謎の口座記録が残されていたのだ。"
  ];
  let previewCurrentIdx = 0;
  let previewTotalEstSec = 1390;
  let previewPlayInterval = null;

  function formatSecToTimecode(sec, includeFrames = false) {
    const s = Math.max(0, Math.floor(sec || 0));
    const hh = String(Math.floor(s / 3600)).padStart(2, "0");
    const mm = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
    const ss = String(s % 60).padStart(2, "0");
    if (includeFrames) {
      const ff = String((s * 7) % (selectedFps || 24)).padStart(2, "0");
      return `${hh}:${mm}:${ss}:${ff}`;
    }
    return `${hh}:${mm}:${ss}`;
  }

  function renderPreviewTimelinePosition(idx) {
    const total = Math.max(1, previewSentencesList.length);
    previewCurrentIdx = Math.max(0, Math.min(total - 1, idx));
    const curSentence = previewSentencesList[previewCurrentIdx] || "";
    if (previewSubText && curSentence) {
      previewSubText.innerText = curSentence;
    }
    const pct = total > 1 ? Math.round(((previewCurrentIdx + 1) / total) * 100) : 18;
    const curSec = Math.round((pct / 100) * previewTotalEstSec);

    const scrubFill = document.getElementById("preview-scrub-fill");
    const scrubThumb = document.getElementById("preview-scrub-thumb");
    const recTimer = document.getElementById("preview-rec-timer");
    const timeCur = document.getElementById("preview-time-cur");
    const timeTotal = document.getElementById("preview-time-total");
    const sceneBadge = document.getElementById("preview-scene-badge");
    const segCounter = document.getElementById("preview-segment-counter");

    if (scrubFill) scrubFill.style.width = `${pct}%`;
    if (scrubThumb) scrubThumb.style.left = `${pct}%`;
    if (recTimer) recTimer.innerText = formatSecToTimecode(curSec, true);
    if (timeCur) timeCur.innerText = formatSecToTimecode(curSec, false);
    if (timeTotal) timeTotal.innerText = formatSecToTimecode(previewTotalEstSec, false);
    if (sceneBadge) {
      sceneBadge.innerText = `SCENE #${String(previewCurrentIdx + 1).padStart(3, "0")} / ${String(total).padStart(3, "0")}`;
    }
    if (segCounter) {
      segCounter.innerText = `Câu #${previewCurrentIdx + 1} / ${total}`;
    }
  }

  function setupLivePreviewListeners() {
    if (channelNameInput && previewWatermarkText) {
      previewWatermarkText.innerText = channelNameInput.value.trim() || ".";
      channelNameInput.addEventListener("input", () => {
        previewWatermarkText.innerText = channelNameInput.value.trim() || ".";
      });
    }

    // 5-Layer Visibility Toggles
    document.querySelectorAll(".preview-layer-toggle").forEach((btn) => {
      btn.addEventListener("click", () => {
        const rawLayer = btn.dataset.layer || "1";
        const layerId = rawLayer.startsWith("preview-layer-") ? rawLayer : `preview-layer-${rawLayer}`;
        const layerEl = document.getElementById(layerId);
        if (!layerEl) return;
        const isHidden = layerEl.style.opacity === "0";
        layerEl.style.opacity = isHidden ? "" : "0";
        btn.style.opacity = isHidden ? "1" : "0.4";
      });
    });

    // Timeline Prev / Next / Play / Scrub / Fullscreen
    const btnPrevScene = document.getElementById("btn-preview-prev-scene");
    const btnNextScene = document.getElementById("btn-preview-next-scene");
    const btnPlayToggle = document.getElementById("btn-preview-play-toggle");
    const playIcon = document.getElementById("preview-play-icon");
    const scrubBar = document.getElementById("preview-scrub-bar");
    const btnFullscreen = document.getElementById("btn-preview-fullscreen");

    if (btnPrevScene) {
      btnPrevScene.addEventListener("click", () => {
        renderPreviewTimelinePosition(previewCurrentIdx - 1);
      });
    }
    if (btnNextScene) {
      btnNextScene.addEventListener("click", () => {
        renderPreviewTimelinePosition(previewCurrentIdx + 1);
      });
    }
    if (btnPlayToggle) {
      btnPlayToggle.addEventListener("click", () => {
        if (previewPlayInterval) {
          clearInterval(previewPlayInterval);
          previewPlayInterval = null;
          if (playIcon) playIcon.innerText = "play_arrow";
        } else {
          if (playIcon) playIcon.innerText = "pause";
          previewPlayInterval = setInterval(() => {
            const nextIdx = (previewCurrentIdx + 1) % Math.max(1, previewSentencesList.length);
            renderPreviewTimelinePosition(nextIdx);
          }, 2200);
        }
      });
    }
    if (scrubBar) {
      scrubBar.addEventListener("click", (e) => {
        const rect = scrubBar.getBoundingClientRect();
        if (!rect.width) return;
        const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
        const targetIdx = Math.floor(ratio * Math.max(1, previewSentencesList.length - 1));
        renderPreviewTimelinePosition(targetIdx);
      });
    }
    if (btnFullscreen && previewContainer) {
      btnFullscreen.addEventListener("click", () => {
        if (!document.fullscreenElement) {
          previewContainer.requestFullscreen().catch(() => {});
        } else {
          document.exitFullscreen().catch(() => {});
        }
      });
    }

    if (scriptTextInput) {
      let debounceTimer = null;
      scriptTextInput.addEventListener("input", () => {
        const rawText = scriptTextInput.value;
        const text = rawText.trim();
        if (text) currentMode = "single";
        if (legacyScriptTextInput && legacyScriptTextInput !== scriptTextInput) {
          legacyScriptTextInput.value = rawText;
        }
        if (charCountEl) {
          charCountEl.innerText = `${text.length.toLocaleString()}`;
        }

        clearTimeout(debounceTimer);
        debounceTimer = setTimeout(async () => {
          if (!text) {
            if (scriptStats) scriptStats.innerText = "0 câu | ~00:00";
            if (estDurationEl) estDurationEl.innerText = "~00:00";
            if (estScenesEl) estScenesEl.innerText = "0";
            return;
          }

          try {
            const res = await fetch("/api/preview-script", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ script_text: text })
            });
            const data = await res.json();
            if (scriptStats) {
              scriptStats.innerText = `${data.sentence_count} câu | ~${data.estimated_formatted}`;
            }
            if (estDurationEl) {
              estDurationEl.innerText = `~${data.estimated_formatted}`;
            }
            if (estScenesEl) {
              estScenesEl.innerText = `${data.sentence_count}`;
            }
            if (data.estimated_seconds) {
              previewTotalEstSec = data.estimated_seconds;
            }
            if (data.sample_sentences && data.sample_sentences.length > 0 && previewSubText) {
              previewSubText.innerHTML = data.sample_sentences.slice(0, 2).join("<br>");
            }
          } catch (e) {
            console.error(e);
          }
        }, 300);
      });
    }

    // Bidirectional BGM Volume Sliders (Tab 2 #bgm-vol-render <-> Tab 3 #bgm-vol)
    const bgmVolRender = document.getElementById("bgm-vol-render");
    const bgmVolLabelRender = document.getElementById("bgm-vol-label-render");
    const bgmVolLabelTab3 = document.getElementById("bgm-vol-label");

    function syncBgmVolumeUI(rawVal) {
      const num = parseFloat(rawVal);
      const pct = num <= 1.0 ? Math.round(num * 100) : Math.round(num);
      const floatVal = (pct / 100).toFixed(2);
      if (bgmVolSlider) {
        const max1 = parseFloat(bgmVolSlider.max || "1");
        bgmVolSlider.value = max1 <= 1.0 ? floatVal : String(pct);
      }
      if (bgmVolRender) {
        const max2 = parseFloat(bgmVolRender.max || "1");
        bgmVolRender.value = max2 <= 1.0 ? floatVal : String(pct);
      }
      if (bgmVolVal) bgmVolVal.innerText = `${pct}%`;
      if (bgmVolLabelTab3) bgmVolLabelTab3.innerText = `${pct}%`;
      if (bgmVolLabelRender) bgmVolLabelRender.innerText = `${pct}%`;
    }

    if (bgmVolSlider) {
      bgmVolSlider.addEventListener("input", () => syncBgmVolumeUI(bgmVolSlider.value));
    }
    if (bgmVolRender) {
      bgmVolRender.addEventListener("input", () => syncBgmVolumeUI(bgmVolRender.value));
    }
  }

  // 7. Quản lý kho Stock (2 Chế Độ: 1. Dùng Stock Tải Về Tự Động & 2. Dùng Stock Sẵn Có)
  let currentStockSourceMode = "auto_download";

  function syncStockModeUI(modeVal) {
    currentStockSourceMode = (modeVal === "local_available") ? "local_available" : "auto_download";
    const mainModeSel = document.getElementById("stock-source-mode-select");
    const modalModeSel = document.getElementById("modal-stock-source-mode-select");
    const autoDlBox = document.getElementById("stock-auto-download-box");
    if (mainModeSel && mainModeSel.value !== currentStockSourceMode) {
      mainModeSel.value = currentStockSourceMode;
    }
    if (modalModeSel && modalModeSel.value !== currentStockSourceMode) {
      modalModeSel.value = currentStockSourceMode;
    }
    if (autoDlBox) {
      // Phần tự tải chỉ hiện khi chọn nguồn tự tải về.
      autoDlBox.style.display = currentStockSourceMode === "auto_download" ? "" : "none";
    }
    if (autoDeleteStock) {
      if (currentStockSourceMode === "local_available") {
        autoDeleteStock.checked = false;
      } else {
        autoDeleteStock.checked = true;
      }
    }
    if (autoEnsureStock) {
      if (currentStockSourceMode === "local_available") {
        autoEnsureStock.checked = false;
      } else {
        autoEnsureStock.checked = true;
      }
    }
  }

  async function switchStockSourceModeBackend(newMode) {
    syncStockModeUI(newMode);
    try {
      const res = await fetch("/api/stocks/mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: currentStockSourceMode })
      });
      if (res.ok) {
        await loadStocks();
      }
    } catch (e) {
      console.warn("Lỗi chuyển chế độ Stock:", e);
    }
  }

  async function loadStocks() {
    try {
      const res = await fetch("/api/stocks");
      const data = await res.json();

      if (data.stock_source_mode) {
        syncStockModeUI(data.stock_source_mode);
      }

      const isLocalMode = currentStockSourceMode === "local_available";
      const availFiles = data.available_count || 0;
      const availUses = data.available_uses_count !== undefined ? data.available_uses_count : availFiles;
      const rawHours = data.available_raw_hours !== undefined ? data.available_raw_hours : 0;
      const targetHrs = data.target_stock_hours || (targetStockHoursInput ? parseFloat(targetStockHoursInput.value) || 30 : 30);
      if (targetStockHoursInput && data.target_stock_hours) {
        targetStockHoursInput.value = data.target_stock_hours;
        updateReplenishButtonLabels(data.target_stock_hours);
      }
      if (availableStockCount) {
        availableStockCount.innerText = isLocalMode
          ? `${availFiles} video có sẵn, ${rawHours} giờ`
          : `${availFiles} video dùng được, ${rawHours} giờ, ${availUses} lượt dùng`;
      }
      if (modalTotalStocks) {
        modalTotalStocks.innerText = isLocalMode
          ? `${data.total || 0} video trong kho · ${rawHours} giờ`
          : `${data.total || 0} video trong kho · ${rawHours} giờ dùng được · ${availUses} lượt chưa dùng`;
      }

      // Cập nhật hiển thị đường dẫn kho stock hiện tại
      if (data.current_stook_dir) {
        if (currentStookPath) currentStookPath.innerText = data.current_stook_dir;
        if (modalStookDirInput) modalStookDirInput.value = data.current_stook_dir;
      }

      // Cập nhật thông tin Note Online chống trùng riêng của Mexico Ông Già
      if (data.used_links_count !== undefined) {
        if (cloudNoteCountMain) cloudNoteCountMain.innerText = `${data.used_links_count} liên kết`;
        if (cloudNoteCountModal) cloudNoteCountModal.innerText = data.used_links_count;
      }
      if (data.cloud_note_url) {
        if (cloudNoteLinkMain) {
          cloudNoteLinkMain.href = data.cloud_note_url;
          cloudNoteLinkMain.innerText = data.cloud_note_url.replace(/^https?:\/\//, "");
        }
        if (cloudNoteLinkModal) cloudNoteLinkModal.href = data.cloud_note_url;
        if (cloudNoteUrlText) cloudNoteUrlText.innerText = data.cloud_note_url;
      }

      const defaultOptText = isLocalMode
        ? "Tự động xoay vòng video có sẵn"
        : "Tự động chọn video chưa dùng";

      stockSelect.innerHTML = `<option value="auto_unique">${defaultOptText}</option>`;
      if (data.items && data.items.length > 0) {
        data.items.forEach(item => {
          const maxUses = item.max_uses || 1;
          const usedCount = item.usage_count || 0;
          const isFullyUsed = !isLocalMode && (usedCount >= maxUses || item.status === "used");
          const opt = document.createElement("option");
          opt.value = item.id;
          if (isFullyUsed) {
            opt.disabled = true;
            opt.innerText = `Đã dùng · ${item.name} (${item.duration_formatted})`;
            opt.style.color = "#ff6666";
            opt.style.background = "#2a1515";
          } else if (isLocalMode) {
            opt.innerText = `${item.name} (${item.duration_formatted}) · đã dùng ${usedCount} lần`;
          } else {
            opt.innerText = `${item.name} (${item.duration_formatted})`;
          }
          stockSelect.appendChild(opt);
        });

        renderStockTable(data.items);
        renderInlineStockRolls(data.items);
      } else {
        stockSelect.innerHTML = `<option value="auto_unique">Kho chưa có video .mp4</option>`;
        renderStockTable([]);
        renderInlineStockRolls([]);
      }
    } catch (e) {
      console.warn("Lỗi tải kho stock:", e);
    }
  }

  function renderInlineStockRolls(items) {
    const inlineList = document.getElementById("inline-stock-rolls-list");
    if (!inlineList) return;
    if (!items || items.length === 0) {
      inlineList.innerHTML = `<div class="p-3 rounded-lg bg-surface-container-lowest/80 border border-outline-variant/20 text-center text-xs text-on-surface-variant">Kho STOOK hiện đang trống. Bấm <strong>Tải Sẵn Đủ 30 Tiếng Stock</strong> bên trên để tự động nạp video 720p mới!</div>`;
      return;
    }
    const isLocalMode = currentStockSourceMode === "local_available";
    inlineList.innerHTML = items.slice(0, 25).map((item) => {
      const maxUses = item.max_uses || 1;
      const usedCount = item.usage_count || 0;
      const isFullyUsed = !isLocalMode && (usedCount >= maxUses || item.status === "used");
      if (!isFullyUsed) {
        return `
          <div class="inline-stock-item flex items-center justify-between p-2 rounded-lg bg-surface-container-lowest/80 border border-outline-variant/20 hover:border-secondary-container/40 transition-colors cursor-pointer" data-stock-id="${item.id}">
            <div class="flex items-center gap-2.5 min-w-0">
              <div class="w-8 h-6 rounded bg-secondary-container/20 border border-secondary-container/40 flex items-center justify-center shrink-0">
                <span class="material-symbols-outlined text-secondary-container text-[14px]">movie</span>
              </div>
              <span class="font-mono text-xs text-on-surface truncate">${item.name}</span>
            </div>
            <div class="flex items-center gap-3 shrink-0">
              <span class="text-[10px] font-mono text-on-surface-variant">720p • ${item.duration_formatted || "30:00"}</span>
              <span class="px-1.5 py-0.5 rounded bg-primary-container/15 text-primary-container font-mono text-[9px] font-bold">Khả dụng</span>
            </div>
          </div>
        `;
      } else {
        return `
          <div class="flex items-center justify-between p-2 rounded-lg bg-surface-container-lowest/40 border border-outline-variant/10 opacity-60">
            <div class="flex items-center gap-2.5 min-w-0">
              <div class="w-8 h-6 rounded bg-surface-container-high border border-outline-variant/30 flex items-center justify-center shrink-0">
                <span class="material-symbols-outlined text-on-surface-variant text-[14px]">lock</span>
              </div>
              <span class="font-mono text-xs text-on-surface-variant line-through truncate">${item.name}</span>
            </div>
            <div class="flex items-center gap-3 shrink-0">
              <span class="text-[10px] font-mono text-on-surface-variant">Đã dùng (${item.size_mb || 0}MB)</span>
              <span class="px-1.5 py-0.5 rounded bg-error-container/30 text-error font-mono text-[9px] font-bold">Chờ xóa</span>
            </div>
          </div>
        `;
      }
    }).join("");

    inlineList.querySelectorAll(".inline-stock-item").forEach((el) => {
      el.addEventListener("click", () => {
        const sid = el.dataset.stockId;
        if (stockSelect && sid) {
          stockSelect.value = sid;
        }
      });
    });
  }

  function renderStockTable(items) {
    if (!stockTableBody) return;
    if (!items || items.length === 0) {
      stockTableBody.innerHTML = `<tr><td colspan="6" class="ui-table-empty">Kho chưa có video. Dán link YouTube hoặc bấm Tự tìm và tải.</td></tr>`;
      return;
    }

    const isLocalMode = currentStockSourceMode === "local_available";
    stockTableBody.innerHTML = "";
    items.forEach(item => {
      const tr = document.createElement("tr");
      const maxUses = item.max_uses || 1;
      const usedCount = item.usage_count || 0;
      const isFullyUsed = !isLocalMode && (usedCount >= maxUses || item.status === "used");
      const [state, stateCls, after] = isLocalMode
        ? [`Có sẵn, đã dùng ${usedCount} lần`, "ok", "Giữ file, dùng xoay vòng"]
        : (isFullyUsed ? ["Đã dùng, đã khóa", "bad", "Không dùng lại"] : ["Chưa dùng", "ok", "Xóa sau khi dùng"]);
      const projects = item.used_in_projects && item.used_in_projects.length > 0 ? item.used_in_projects.join(", ") : "—";
      tr.innerHTML = `
        <td>${escapeHtml(item.name)}</td>
        <td>${escapeHtml(item.duration_formatted)}</td>
        <td>${escapeHtml(item.size_mb)} MB</td>
        <td class="${stateCls}">${state}</td>
        <td class="muted">${escapeHtml(projects)}</td>
        <td class="muted">${after}</td>
      `;
      stockTableBody.appendChild(tr);
    });
  }

  function updateReplenishButtonLabels(hrs) {
    const h = hrs || (targetStockHoursInput ? parseFloat(targetStockHoursInput.value) || 30 : 30);
    if (btnAutoReplenishMain && !btnAutoReplenishMain.disabled) {
      btnAutoReplenishMain.innerText = `Tải đủ ${h} giờ`;
    }
    if (btnAutoReplenishModal && !btnAutoReplenishModal.disabled) {
      btnAutoReplenishModal.innerText = `Tự tìm và tải đủ ${h} giờ`;
    }
  }

  function setupStockModal() {
    const mainModeSel = document.getElementById("stock-source-mode-select");
    const modalModeSel = document.getElementById("modal-stock-source-mode-select");
    if (mainModeSel) {
      mainModeSel.addEventListener("change", () => {
        switchStockSourceModeBackend(mainModeSel.value);
      });
    }
    if (modalModeSel) {
      modalModeSel.addEventListener("change", () => {
        switchStockSourceModeBackend(modalModeSel.value);
      });
    }

    if (targetStockHoursInput) {
      targetStockHoursInput.addEventListener("input", () => {
        updateReplenishButtonLabels(parseFloat(targetStockHoursInput.value) || 30);
      });
    }

    async function runAutoReplenishStock() {
      if (currentStockSourceMode === "local_available") {
        await switchStockSourceModeBackend("auto_download");
      }
      const targetHrs = targetStockHoursInput ? (parseFloat(targetStockHoursInput.value) || 30) : 30;
      if (btnAutoReplenishMain) {
        btnAutoReplenishMain.disabled = true;
        btnAutoReplenishMain.innerText = "Đang tải…";
      }
      if (btnAutoReplenishModal) {
        btnAutoReplenishModal.disabled = true;
        btnAutoReplenishModal.innerText = "Đang tải…";
      }
      if (mainReplenishMsg) {
        mainReplenishMsg.classList.remove("hidden");
        mainReplenishMsg.style.display = "block";
        mainReplenishMsg.style.color = "var(--accent-cyan)";
        mainReplenishMsg.innerText = `⏳ Đang kiểm tra kho Stock (Mục tiêu: ${targetHrs} tiếng). Nếu thiếu hệ thống sẽ tự động tải từ Pexels / Pixabay / YouTube và cắt thành các part 30 phút...`;
      }
      if (ytDownloadMsg) {
        ytDownloadMsg.style.color = "var(--accent-cyan)";
        ytDownloadMsg.innerText = `⏳ Đang tự động tìm video 720p mới (Pexels / Pixabay / YouTube) và tải bù cho đủ ${targetHrs} tiếng...`;
      }

      try {
        const res = await fetch("/api/stocks/auto-replenish", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ target_hours: targetHrs, slice_minutes: 30 })
        });
        const data = await res.json();
        if (res.ok && data.success) {
          const msg = data.message || `✅ Đã đảm bảo kho có đủ ${data.current_hours}h / ${targetHrs}h!`;
          if (mainReplenishMsg) {
            mainReplenishMsg.style.color = "var(--accent-green)";
            mainReplenishMsg.innerText = msg;
          }
          if (ytDownloadMsg) {
            ytDownloadMsg.style.color = "var(--accent-green)";
            ytDownloadMsg.innerText = msg;
          }
          await loadStocks();
        } else {
          const errMsg = `❌ Lỗi tải bù tự động: ${data.error || "Không thể tải thêm video"}`;
          if (mainReplenishMsg) {
            mainReplenishMsg.style.color = "var(--accent-red)";
            mainReplenishMsg.innerText = errMsg;
          }
          if (ytDownloadMsg) {
            ytDownloadMsg.style.color = "var(--accent-red)";
            ytDownloadMsg.innerText = errMsg;
          }
        }
      } catch (e) {
        const errMsg = `❌ Lỗi kết nối: ${e.message}`;
        if (mainReplenishMsg) {
          mainReplenishMsg.style.color = "var(--accent-red)";
          mainReplenishMsg.innerText = errMsg;
        }
        if (ytDownloadMsg) {
          ytDownloadMsg.style.color = "var(--accent-red)";
          ytDownloadMsg.innerText = errMsg;
        }
      } finally {
        if (btnAutoReplenishMain) btnAutoReplenishMain.disabled = false;
        if (btnAutoReplenishModal) btnAutoReplenishModal.disabled = false;
        updateReplenishButtonLabels(targetHrs);
      }
    }

    if (btnAutoReplenishMain) {
      btnAutoReplenishMain.addEventListener("click", runAutoReplenishStock);
    }
    if (btnAutoReplenishModal) {
      btnAutoReplenishModal.addEventListener("click", runAutoReplenishStock);
    }

    async function runSyncCloudNote() {
      if (btnSyncCloudMain) {
        btnSyncCloudMain.disabled = true;
        btnSyncCloudMain.innerText = "Đang đồng bộ…";
      }
      if (btnSyncCloudModal) {
        btnSyncCloudModal.disabled = true;
        btnSyncCloudModal.innerText = "Đang đồng bộ…";
      }
      if (cloudSyncMsg) {
        cloudSyncMsg.style.color = "var(--accent-cyan)";
        cloudSyncMsg.innerText = "⏳ Đang đồng bộ danh sách link Stock đã tải lên File Note Online riêng của Mexico Ông Già...";
      }
      if (mainReplenishMsg) {
        mainReplenishMsg.classList.remove("hidden");
        mainReplenishMsg.style.display = "block";
        mainReplenishMsg.style.color = "var(--accent-cyan)";
        mainReplenishMsg.innerText = "⏳ Đang đồng bộ danh sách link Stock với File Note Online riêng của Mexico Ông Già...";
      }

      try {
        const res = await fetch("/api/stocks/sync-cloud-note", { method: "POST" });
        const data = await res.json();
        if (res.ok && data.success) {
          const noteUrl = data.cloud_note_url || "https://rentry.co/mexico-ong-gia-stock-8a9b2c";
          const totalIds = data.total_synced_ids !== undefined ? data.total_synced_ids : 0;
          const pulledNew = data.new_from_cloud !== undefined ? data.new_from_cloud : 0;
          const msg = `✅ Đã đồng bộ File Note Online Mexico (${noteUrl})! Tổng số link đã khóa: ${totalIds} link (Nhận mới từ máy khác: +${pulledNew} | Đẩy lên Note: ${data.pushed_to_cloud ? "Thành công" : "Đã khớp"}).`;
          if (cloudSyncMsg) {
            cloudSyncMsg.style.color = "var(--accent-green)";
            cloudSyncMsg.innerText = msg;
          }
          if (mainReplenishMsg) {
            mainReplenishMsg.style.color = "var(--accent-green)";
            mainReplenishMsg.innerText = msg;
          }
          await loadStocks();
        } else {
          const errMsg = `⚠️ Không thể đồng bộ Note Online lúc này: ${data.error || "Mất kết nối mạng (Đang dùng bộ nhớ chống trùng cục bộ)"}`;
          if (cloudSyncMsg) {
            cloudSyncMsg.style.color = "var(--accent-gold)";
            cloudSyncMsg.innerText = errMsg;
          }
          if (mainReplenishMsg) {
            mainReplenishMsg.style.color = "var(--accent-gold)";
            mainReplenishMsg.innerText = errMsg;
          }
        }
      } catch (e) {
        const errMsg = `❌ Lỗi kết nối khi đồng bộ Note Online: ${e.message}`;
        if (cloudSyncMsg) {
          cloudSyncMsg.style.color = "var(--accent-red)";
          cloudSyncMsg.innerText = errMsg;
        }
      } finally {
        if (btnSyncCloudMain) {
          btnSyncCloudMain.disabled = false;
          btnSyncCloudMain.innerText = "Đồng bộ";
        }
        if (btnSyncCloudModal) {
          btnSyncCloudModal.disabled = false;
          btnSyncCloudModal.innerText = "Đồng bộ";
        }
      }
    }

    if (btnSyncCloudMain) {
      btnSyncCloudMain.addEventListener("click", runSyncCloudNote);
    }
    if (btnSyncCloudModal) {
      btnSyncCloudModal.addEventListener("click", runSyncCloudNote);
    }

    if (btnOpenStockModal && stockModal) {
      btnOpenStockModal.addEventListener("click", () => {
        stockModal.style.display = "flex";
        stockModal.classList.remove("hidden");
        loadStocks();
      });
    }

    if (btnCloseStockModal && stockModal) {
      btnCloseStockModal.addEventListener("click", () => {
        stockModal.style.display = "none";
        stockModal.classList.add("hidden");
      });
    }

    window.addEventListener("click", (e) => {
      if (e.target === stockModal && stockModal) {
        stockModal.style.display = "none";
        stockModal.classList.add("hidden");
      }
    });

    if (btnRescanStocks) {
      btnRescanStocks.addEventListener("click", async () => {
        btnRescanStocks.innerText = "Đang quét…";
        await fetch("/api/stocks/scan", { method: "POST" });
        await loadStocks();
        btnRescanStocks.innerHTML = `<span class="material-symbols-outlined">sync</span>Quét lại`;
      });
    }

    const btnResetAllStocks = document.getElementById("btn-reset-all-stocks");
    if (btnResetAllStocks) {
      btnResetAllStocks.addEventListener("click", async () => {
        btnResetAllStocks.disabled = true;
        btnResetAllStocks.innerText = "Đang đặt lại…";
        try {
          await fetch("/api/stocks/reset-all", { method: "POST" });
          await loadStocks();
        } catch (e) {
          alert("Lỗi đặt lại lượt dùng: " + e.message);
        } finally {
          btnResetAllStocks.disabled = false;
          btnResetAllStocks.innerText = "Đặt lại lượt dùng";
        }
      });
    }

    if (btnCleanupUsedStocks) {
      btnCleanupUsedStocks.addEventListener("click", async () => {
        if (!confirm("Bạn có chắc chắn muốn xóa tất cả các file video stock ĐÃ DÙNG khỏi ổ cứng để giải phóng dung lượng đĩa?\n\n(Lưu ý: Hệ thống vẫn lưu vĩnh viễn lịch sử trên Link Note Online để bảo đảm TUYỆT ĐỐI KHÔNG BAO GIỜ bị tải trùng lại).")) {
          return;
        }
        btnCleanupUsedStocks.disabled = true;
        btnCleanupUsedStocks.innerText = "Đang xóa…";
        try {
          const res = await fetch("/api/stocks/cleanup-used", { method: "POST" });
          const data = await res.json();
          alert(data.message || `Đã dọn dẹp ${data.deleted_count} file stock đã dùng!`);
          await loadStocks();
        } catch (e) {
          alert("Lỗi dọn dẹp: " + e.message);
        } finally {
          btnCleanupUsedStocks.disabled = false;
          btnCleanupUsedStocks.innerText = "Xóa file đã dùng…";
        }
      });
    }

    if (btnYtDownload) {
      btnYtDownload.addEventListener("click", async () => {
        const url = ytUrlInput ? ytUrlInput.value.trim() : "";
        if (!url) {
          alert("Vui lòng dán link YouTube!");
          return;
        }
        await triggerYtDownload(url, false);
      });
    }

    async function triggerYtDownload(url, forceDownload) {
      btnYtDownload.disabled = true;
      btnYtDownload.innerText = "Đang tải…";
      ytDownloadMsg.style.color = "var(--accent-cyan)";
      ytDownloadMsg.innerText = "Đang tải video rồi cắt thành đoạn 30 phút…";

      try {
        const res = await fetch("/api/stocks/download-youtube", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url: url, slice_minutes: 30, force: forceDownload })
        });
        const data = await res.json();
        if (data.success) {
          ytDownloadMsg.style.color = "var(--accent-green)";
          ytDownloadMsg.innerText = `Đã tải và cắt thành ${data.parts_count} đoạn 30 phút.`;
          ytUrlInput.value = "";
          await loadStocks();
        } else if (data.already_exists) {
          ytDownloadMsg.style.color = "var(--accent-cyan)";
          ytDownloadMsg.innerHTML = `Video này đã có trong kho: ${escapeHtml(data.error)}<br><button type="button" id="btn-force-yt-download" class="ui-btn">Vẫn tải lại và ghi đè</button>`;
          const btnForce = document.getElementById("btn-force-yt-download");
          if (btnForce) {
            btnForce.addEventListener("click", () => triggerYtDownload(url, true));
          }
        } else {
          ytDownloadMsg.style.color = "var(--accent-red)";
          ytDownloadMsg.innerText = `Không tải được: ${data.error || "không rõ lý do"}`;
        }
      } catch (e) {
        ytDownloadMsg.style.color = "var(--accent-red)";
        ytDownloadMsg.innerText = `Mất kết nối: ${e.message}`;
      } finally {
        btnYtDownload.disabled = false;
        btnYtDownload.innerText = "Tải và cắt";
      }
    }
  }

  // 8. Bắt đầu sản xuất
  function setupProductionTrigger() {
    if (btnProduce) btnProduce.addEventListener("click", async () => {
      await checkLicenseStatus();
      if (!isLicenseValid) {
        if (licenseModal) licenseModal.style.display = "flex";
        return;
      }

      const outputDir = outputDirInput.value.trim() || null;
      const channel = channelNameInput.value.trim() || ".";
      const rawBgm = bgmVolSlider ? parseFloat(bgmVolSlider.value) : 8;
      const bgmVol = isNaN(rawBgm) ? 0.08 : (rawBgm <= 1.0 ? rawBgm : rawBgm / 100.0);

      // KIỂM TRA QUY ĐỊNH NGHIÊM NGẶT: TUYỆT ĐỐI KHÔNG DÙNG LẠI STOCK ĐÃ DÙNG
      if (stockSelect && stockSelect.value && stockSelect.value !== "auto_unique") {
        const selOpt = stockSelect.options[stockSelect.selectedIndex];
        if (selOpt && selOpt.disabled) {
          alert("❌ Video stock này đã qua sử dụng! Theo quy định nghiêm ngặt, tuyệt đối không được dùng lại stock đã dùng.\nVui lòng chọn video khả dụng khác hoặc chọn 'Tự động chọn Stock chưa dùng (Chống trùng 100%)'.");
          return;
        }
      }

      let endpoint = "/api/start";
      let payload = {};
      const isLocalStockMode = currentStockSourceMode === "local_available";
      const shouldDeleteUsedStocks = !isLocalStockMode && (autoDeleteStock ? autoDeleteStock.checked : true);
      const shouldAutoEnsureStock = !isLocalStockMode && (autoEnsureStock ? autoEnsureStock.checked : true);
      const targetStockHours = targetStockHoursInput ? (parseFloat(targetStockHoursInput.value) || 30.0) : 30.0;
      const effectiveStockSelection = (stockSelect && stockSelect.value && stockSelect.value !== "auto_unique")
        ? stockSelect.value
        : currentStockSourceMode;

      if (currentMode === "adas") {
        const runAllBtn = document.getElementById("btn-adas-run-all");
        if (runAllBtn) runAllBtn.click();
        return;
      }

      if (currentMode === "single") {
        const script = scriptTextInput ? scriptTextInput.value.trim() : "";
        if (!script) {
          // Chế độ mặc định (Đã ẩn Kịch Bản Đơn thủ công): Lấy trực tiếp dự án từ Kho ADAS để xuất Video MP4
          const targetSel = document.getElementById("render-adas-target-select");
          const chosenTarget = targetSel ? targetSel.value : "ALL_READY";
          if (chosenTarget && chosenTarget !== "ALL_READY") {
            await triggerRenderOnly([chosenTarget], false);
            return;
          }
          const res = await fetch("/api/adas/ideas");
          if (res.ok) {
            const data = await res.json();
            const readyIds = (data.ideas || [])
              .filter((it) => (!!it.has_script && (it.pure_char_count || 0) >= 35000) && (!it.has_video_mp4 || it.status !== "COMPLETED_VIDEO"))
              .map((it) => it.ma_id);
            if (readyIds.length > 0) {
              await triggerRenderOnly(readyIds, true);
              return;
            }
            alert("Hiện chưa có dự án nào trong Kho ADAS đang chờ xuất MP4 (Hoặc toàn bộ đã xuất xong MP4).\n\nBạn có thể chọn 1 mã cụ thể ở mục 'Kịch bản cần xuất' bên trái để xuất lại!");
            return;
          }
          return;
        }

        endpoint = "/api/start";
        payload = {
          script_text: script,
          project_name: projectNameInput ? (projectNameInput.value.trim() || null) : null,
          output_dir: outputDir,
          channel_name: channel,
          resolution: selectedResolution,
          fps: selectedFps,
          stock_selection: effectiveStockSelection,
          bgm_volume: bgmVol,
          delete_used_stocks: shouldDeleteUsedStocks,
          auto_ensure_stock_hours: shouldAutoEnsureStock,
          target_stock_hours: targetStockHours,
          voice_config: getCurrentVoiceConfigFromUI()
        };
      } else {
        // BATCH MODE
        if (batchQueue.length === 0) {
          alert("Hàng đợi kịch bản đang trống! Vui lòng bấm 'Chọn Nhiều File Kịch Bản (.txt)' trước.");
          return;
        }

        endpoint = "/api/start-batch";
        payload = {
          jobs: batchQueue.map(j => ({ name: j.name, script_text: j.script_text })),
          output_dir: outputDir,
          channel_name: channel,
          resolution: selectedResolution,
          fps: selectedFps,
          stock_selection: effectiveStockSelection,
          bgm_volume: bgmVol,
          delete_used_stocks: shouldDeleteUsedStocks,
          auto_ensure_stock_hours: shouldAutoEnsureStock,
          target_stock_hours: targetStockHours,
          voice_config: getCurrentVoiceConfigFromUI()
        };
      }

      btnProduce.disabled = true;
      btnProduce.style.opacity = "0.6";
      showRenderProgress();
      deliverablesBox.style.display = "none";
      progressBar.style.width = "2%";
      progressPct.innerText = "2%";
      progressMsg.innerText = "Đang bắt đầu tiến trình...";

      try {
        const res = await fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (!res.ok) {
          throw new Error(data.detail || "Không thể khởi động");
        }
      } catch (e) {
        alert("Lỗi: " + e.message);
        btnProduce.disabled = false;
        btnProduce.style.opacity = "1";
        progressSection.style.display = "none";
      }
    });

    // Deliverables Buttons
    if (btnWatchVideo) {
      btnWatchVideo.addEventListener("click", async () => {
        const target = currentResults.length > 0 ? currentResults[0] : null;
        if (target && target.final_video) {
          await openSystemVideo(target.final_video);
        }
      });
    }

    if (btnOpenDir) {
      btnOpenDir.addEventListener("click", async () => {
        const target = currentResults.length > 0 ? currentResults[0] : null;
        const targetPath = (target && target.project_dir) ? target.project_dir : (outputDirInput ? outputDirInput.value.trim() : "");
        if (targetPath) {
          await openSystemFolder(targetPath);
        }
      });
    }

    if (btnCopySrt) {
      btnCopySrt.addEventListener("click", () => {
        const target = currentResults.length > 0 ? currentResults[0] : null;
        if (target && target.subtitles_srt) {
          navigator.clipboard.writeText(target.subtitles_srt);
          alert("Đã sao chép đường dẫn file SRT: " + target.subtitles_srt);
        }
      });
    }

    if (btnCopyChapters) {
      btnCopyChapters.addEventListener("click", () => {
        const target = currentResults.length > 0 ? currentResults[0] : null;
        if (target && target.timestamps_txt) {
          navigator.clipboard.writeText(target.timestamps_txt);
          alert("Đã sao chép đường dẫn file Chapters: " + target.timestamps_txt);
        }
      });
    }
  }

  // 9. WebSocket Tiến Trình Thời Gian Thực
  let _statusPollTimer = null;
  let _wsReconnectTimer = null;

  function connectWebSocket() {
    if (_wsReconnectTimer) {
      clearTimeout(_wsReconnectTimer);
      _wsReconnectTimer = null;
    }
    const protocol = location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${protocol}//${location.host}/ws`;

    socket = new WebSocket(wsUrl);

    socket.onopen = () => {
      console.log("[WebSocket] Kết nối thời gian thực thành công!");
    };

    socket.onmessage = (event) => {
      try {
        const state = JSON.parse(event.data);
        handleStateUpdate(state);
      } catch (e) {
        console.error("Lỗi parse WebSocket message:", e);
      }
    };

    socket.onclose = () => {
      if (_wsReconnectTimer) clearTimeout(_wsReconnectTimer);
      _wsReconnectTimer = setTimeout(connectWebSocket, 3000);
    };

    // Đồng bộ ngay khi kết nối và giữ duy nhất 1 bộ đếm lặp mỗi 2.5 giây (tránh nhân bản timer khi reconnect)
    const syncStatusNow = async () => {
      try {
        const res = await fetch("/api/status");
        if (res.ok) {
          const state = await res.json();
          handleStateUpdate(state);
        }
      } catch (e) {
        // Bỏ qua lỗi tạm thời
      }
    };
    syncStatusNow();
    if (_statusPollTimer) {
      clearInterval(_statusPollTimer);
    }
    _statusPollTimer = setInterval(syncStatusNow, 2500);
  }

  let latestVideoPipelineState = null;
  let lastSavedIdeasCache = [];
  let lastAdasIdeasLoadTs = 0;
  let lastAdasStepKey = "";

  // Hiện tiến độ dựng video. Khi chưa chạy (idle), phần này chỉ có một dòng.
  function showRenderProgress(status = "running") {
    progressSection.style.display = "block";
    progressSection.dataset.state = status;
  }

  function handleStateUpdate(state) {
    if (!state) return;

    if (state.type === "sys_log" && state.entry) {
      pushLogEntryToConsole(state.entry);
      return;
    }

    if (state.type === "adas_update" && state.adas_state) {
      updateADASLiveUI(state.adas_state);
      const now = Date.now();
      const stepKey = `${state.adas_state.status || ""}|${state.adas_state.current_ma_id || ""}|${state.adas_state.current_step || ""}`;
      if (stepKey !== lastAdasStepKey || (now - lastAdasIdeasLoadTs >= 4000)) {
        lastAdasStepKey = stepKey;
        lastAdasIdeasLoadTs = now;
        const listEl = document.getElementById("adas-ideas-list");
        // Không ghi đè DOM khi người dùng đang rê chuột vào danh sách dự án để bấm nút Mở Folder / Xem / Render
        if (!listEl || !listEl.matches(":hover")) {
          loadSavedIdeas();
        }
      }
      return;
    }

    const prevStatus = latestVideoPipelineState ? latestVideoPipelineState.status : null;
    const prevPct = latestVideoPipelineState ? Math.round(latestVideoPipelineState.progress || 0) : -1;
    latestVideoPipelineState = state;
    if (state.hardware_load) {
      const g = Math.round(state.hardware_load.gpu_percent || 0);
      const c = Math.round(state.hardware_load.cpu_percent || 0);
      const balEl = document.getElementById("gpu-balancer-badge");
      if (balEl) {
        balEl.innerText = `⚡ Tự cân đối 90%: GPU ${g}% • CPU ${c}%`;
      }
      const gpuPctEl = document.getElementById("gauge-gpu-pct");
      const gpuBarEl = document.getElementById("gauge-gpu-bar");
      const cpuPctEl = document.getElementById("gauge-cpu-pct");
      const cpuBarEl = document.getElementById("gauge-cpu-bar");
      if (gpuPctEl) gpuPctEl.innerText = `${g}%`;
      if (gpuBarEl) gpuBarEl.style.width = `${Math.max(4, Math.min(100, g))}%`;
      if (cpuPctEl) cpuPctEl.innerText = `${c}%`;
      if (cpuBarEl) cpuBarEl.style.width = `${Math.max(4, Math.min(100, c))}%`;
    }
    const curPct = Math.round(state.progress || 0);
    if (lastSavedIdeasCache.length > 0 && (prevStatus !== state.status || prevPct !== curPct)) {
      renderSavedIdeasList(lastSavedIdeasCache);
    }

    if (state.status === "running") {
      showRenderProgress();
      deliverablesBox.style.display = "none";
      btnProduce.disabled = true;
      btnProduce.style.opacity = "0.6";

      const pct = Math.max(2, Math.min(100, state.progress || 0));
      progressBar.style.width = `${pct}%`;
      progressPct.innerText = `${pct.toFixed(0)}%`;
      progressMsg.innerText = state.message || "Đang xử lý...";

      const totalJobs = state.batch_total || 1;
      const activeJobs = Array.isArray(state.active_jobs) ? state.active_jobs : [];
      const doneJobsCount = typeof state.completed_count === "number" ? state.completed_count : ((state.results || []).length);
      const pendingJobsCount = typeof state.pending_count === "number" ? state.pending_count : Math.max(0, totalJobs - doneJobsCount - activeJobs.length);

      progressStageName.innerText = `${activeJobs.length} đang chạy · ${doneJobsCount}/${totalJobs} xong · ${pendingJobsCount} chờ`;

      const sec = state.elapsed_seconds || 0;
      const m = Math.floor(sec / 60);
      const s = sec % 60;
      progressTime.innerText = `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;

      renderActiveVideoJobBoxes(activeJobs);
    } else if (state.status === "completed") {
      progressBar.style.width = "100%";
      progressPct.innerText = "100%";
      showRenderProgress("completed");
      progressMsg.innerText = state.message || "Đã dựng xong video";
      progressStageName.innerText = "Đã xong";
      btnProduce.disabled = false;
      btnProduce.style.opacity = "1";
      renderActiveVideoJobBoxes([]);

      currentResults = state.results || [];
      deliverablesBox.style.display = "block";
      deliverablesTitle.innerText = currentResults.length > 1
        ? `Đã xuất xong ${currentResults.length} video`
        : "Đã xuất xong video";

      loadStocks();
    } else if (state.status === "error") {
      showRenderProgress("error");
      progressMsg.innerText = state.message || "Có lỗi xảy ra";
      progressStageName.innerText = "Đã dừng";
      btnProduce.disabled = false;
      btnProduce.style.opacity = "1";
      renderActiveVideoJobBoxes([]);
    }
  }

  function renderActiveVideoJobBoxes(activeJobs) {
    const listContainer = document.getElementById("multi-video-jobs-list");
    if (!listContainer) return;

    if (!Array.isArray(activeJobs) || activeJobs.length === 0) {
      listContainer.classList.add("hidden");
      listContainer.classList.remove("flex");
      listContainer.innerHTML = "";
      return;
    }

    listContainer.classList.remove("hidden");
    listContainer.classList.add("flex");

    const activeIdsSet = new Set(activeJobs.map((j) => String(j.project_name || "")));
    listContainer.querySelectorAll("[data-video-job-id]").forEach((rowEl) => {
      if (!activeIdsSet.has(rowEl.getAttribute("data-video-job-id") || "")) {
        rowEl.remove();
      }
    });

    activeJobs.forEach((job) => {
      const projId = String(job.project_name || "VIDEO");
      const stageLbl = String(job.stage_label || "Đang xử lý");
      const detailTxt = String(job.detail || "Đang xử lý...");
      const jobPct = Math.max(1, Math.min(100, Number(job.progress || 0)));
      const elap = Math.max(0, Number(job.elapsed_seconds || 0));
      const mm = String(Math.floor(elap / 60)).padStart(2, "0");
      const ss = String(elap % 60).padStart(2, "0");

      let rowEl = listContainer.querySelector(`[data-video-job-id="${projId}"]`);
      if (!rowEl) {
        rowEl = document.createElement("div");
        rowEl.setAttribute("data-video-job-id", projId);
        rowEl.className = "rx-job";
        rowEl.innerHTML = `
          <div class="ui-label-row"><strong>${escapeHtml(projId)}</strong><span class="vjob-pct-text"></span></div>
          <div class="ui-meter"><span class="vjob-bar-fill" style="width: 1%;"></span></div>
          <div class="ui-label-row ui-hint"><span class="vjob-stage-badge"></span><span class="vjob-time-text"></span></div>
          <div class="ui-hint vjob-detail-text"></div>
        `;
        listContainer.appendChild(rowEl);
      }

      const stageBadgeEl = rowEl.querySelector(".vjob-stage-badge");
      const detailEl = rowEl.querySelector(".vjob-detail-text");
      const timeEl = rowEl.querySelector(".vjob-time-text");
      const pctEl = rowEl.querySelector(".vjob-pct-text");
      const barEl = rowEl.querySelector(".vjob-bar-fill");

      if (stageBadgeEl && stageBadgeEl.innerText !== stageLbl) stageBadgeEl.innerText = stageLbl;
      if (detailEl && detailEl.innerText !== detailTxt) {
        detailEl.innerText = detailTxt;
        detailEl.title = detailTxt;
      }
      if (timeEl) timeEl.innerText = `${mm}:${ss}`;
      if (pctEl) pctEl.innerText = `${jobPct.toFixed(1)}%`;
      if (barEl) barEl.style.width = `${jobPct}%`;
    });
  }

  // 10. Hệ thống Khóa & Kích hoạt Bản Quyền (License Gate)
  function setupLicenseSystem() {
    if (btnOpenLicenseModal) {
      btnOpenLicenseModal.addEventListener("click", async () => {
        await checkLicenseStatus();
        if (licenseModal) licenseModal.style.display = "flex";
      });
    }

    if (btnCloseLicenseModal) {
      btnCloseLicenseModal.addEventListener("click", () => {
        if (isLicenseValid && licenseModal) {
          licenseModal.style.display = "none";
        }
      });
    }

    if (btnCopyHwid) {
      btnCopyHwid.addEventListener("click", () => {
        const hwid = licenseHwidText ? licenseHwidText.innerText.trim() : "";
        if (hwid) {
          navigator.clipboard.writeText(hwid);
          const orig = btnCopyHwid.innerText;
          btnCopyHwid.innerText = "✅ Đã Copy!";
          setTimeout(() => { btnCopyHwid.innerText = orig; }, 2000);
        }
      });
    }

    if (btnActivateLicense) {
      btnActivateLicense.addEventListener("click", async () => {
        const keyStr = licenseKeyInput ? licenseKeyInput.value.trim() : "";
        if (!keyStr) {
          if (licenseModalMsg) {
            licenseModalMsg.style.color = "var(--accent-red)";
            licenseModalMsg.innerText = "⚠️ Vui lòng dán mã Key bản quyền vào ô bên trên!";
          }
          return;
        }

        btnActivateLicense.disabled = true;
        btnActivateLicense.innerText = "⏳ ĐANG KIỂM TRA & KÍCH HOẠT...";
        if (licenseModalMsg) {
          licenseModalMsg.style.color = "var(--accent-cyan)";
          licenseModalMsg.innerText = "Đang xác thực chữ ký số và thời hạn Key...";
        }

        try {
          const res = await fetch("/api/license/activate", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ license_key: keyStr })
          });
          const data = await res.json();
          if (res.ok && data.valid) {
            if (licenseModalMsg) {
              licenseModalMsg.style.color = "var(--accent-green)";
              licenseModalMsg.innerText = data.message || "✅ Kích hoạt bản quyền thành công!";
            }
            await checkLicenseStatus();
            setTimeout(() => {
              if (licenseModal) licenseModal.style.display = "none";
            }, 1000);
          } else {
            if (licenseModalMsg) {
              licenseModalMsg.style.color = "var(--accent-red)";
              licenseModalMsg.innerText = data.detail || data.message || "❌ Mã Key không hợp lệ hoặc đã hết hạn!";
            }
          }
        } catch (e) {
          if (licenseModalMsg) {
            licenseModalMsg.style.color = "var(--accent-red)";
            licenseModalMsg.innerText = "❌ Lỗi kết nối khi kích hoạt: " + e.message;
          }
        } finally {
          btnActivateLicense.disabled = false;
          btnActivateLicense.innerText = "🔓 KÍCH HOẠT / GIA HẠN BẢN QUYỀN NGAY";
        }
      });
    }
  }

  async function checkLicenseStatus() {
    try {
      const res = await fetch("/api/license/status");
      const data = await res.json();
      isLicenseValid = !!data.valid;

      if (licenseHwidText && data.hwid) {
        licenseHwidText.innerText = data.hwid;
      }

      if (data.valid) {
        if (data.channel_key && typeof window.selectAdasChannelKey === "function") {
          window.selectAdasChannelKey(data.channel_key, false);
        }
        if (licenseBadgeText) {
          const ckTag = data.channel_key === "mafia"
            ? "🕴️ MAFIA"
            : (data.channel_key === "homeless" ? "🏚️ HOMELESS" : "🇲🇽 MEXICO");
          licenseBadgeText.innerText = `${ckTag} • Còn ${data.days_remaining} ngày (${data.expiry_formatted})`;
        }
        if (btnOpenLicenseModal) {
          btnOpenLicenseModal.style.borderColor = "rgba(0, 230, 118, 0.5)";
          btnOpenLicenseModal.style.background = "rgba(0, 230, 118, 0.12)";
          btnOpenLicenseModal.style.color = "var(--accent-green)";
        }
        if (licModalStatus) {
          licModalStatus.style.color = "var(--accent-green)";
          licModalStatus.innerText = `✅ Đang hoạt động (Còn ${data.days_remaining} ngày)`;
        }
        if (licModalPlan) licModalPlan.innerText = `${data.plan_label || ""} — ${data.mode_label || ""}`;
        if (licModalExpiry) licModalExpiry.innerText = data.expiry_formatted || "--/--/----";
        if (licenseKeyInput && data.license_key && !licenseKeyInput.value) {
          licenseKeyInput.value = data.license_key;
        }
        if (btnCloseLicenseModal) btnCloseLicenseModal.style.display = "block";
      } else {
        if (licenseBadgeText) {
          licenseBadgeText.innerText = data.status === "expired" ? "⛔ KEY ĐÃ HẾT HẠN" : "🔒 CHƯA KÍCH HOẠT KEY";
        }
        if (btnOpenLicenseModal) {
          btnOpenLicenseModal.style.borderColor = "rgba(255, 75, 75, 0.6)";
          btnOpenLicenseModal.style.background = "rgba(255, 75, 75, 0.15)";
          btnOpenLicenseModal.style.color = "#ff6b6b";
        }
        if (licModalStatus) {
          licModalStatus.style.color = "var(--accent-red)";
          licModalStatus.innerText = data.message || "Chưa kích hoạt hoặc đã hết hạn";
        }
        if (licModalPlan) licModalPlan.innerText = data.plan_label || "Chưa kích hoạt";
        if (licModalExpiry) licModalExpiry.innerText = data.expiry_formatted || "--/--/----";
        if (btnCloseLicenseModal) btnCloseLicenseModal.style.display = "none";
        if (licenseModal) licenseModal.style.display = "flex";
      }
    } catch (e) {
      console.warn("Không thể kiểm tra trạng thái bản quyền:", e);
    }
  }

  // ============================================================================
  // 11. HỆ THỐNG 3 TÀI KHOẢN CHATGPT WEB & DÂY CHUYỀN ADAS (STEP 2 -> STEP 6)
  // ============================================================================
  let currentProjectDetailData = null;

  async function openSystemFolder(targetPath) {
    if (!targetPath) return;
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api.open_folder) {
        const res = await window.pywebview.api.open_folder(targetPath);
        if (res && res.success) return;
      }
    } catch (e) {
      console.warn("pywebview open_folder fallback:", e);
    }
    await fetch("/api/open-folder", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: targetPath })
    });
  }

  async function openSystemVideo(targetPath) {
    if (!targetPath) return;
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api.open_video) {
        const res = await window.pywebview.api.open_video(targetPath);
        if (res && res.success) return;
      }
    } catch (e) {
      console.warn("pywebview open_video fallback:", e);
    }
    await fetch("/api/open-video", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: targetPath })
    });
  }

  let activeGpuServerMode = "voicevox_gpu";

  function getCurrentVoiceConfigFromUI() {
    const mainSel = document.getElementById("voice-preset-select");
    const adasSel = document.getElementById("adas-voice-select");
    const speedRange = document.getElementById("voice-speed-range");
    const pitchRange = document.getElementById("voice-pitch-range");
    const intoRange = document.getElementById("voice-intonation-range");
    const pauseRange = document.getElementById("voice-pause-range");

    const selectedId = (mainSel && mainSel.value) || (adasSel && adasSel.value) || "Drama";
    const presetObj = (voicePresetsCache || []).find((p) => p.id === selectedId) || null;
    const isOmni = activeGpuServerMode === "omnivoice_gpu" || (presetObj && presetObj.engine === "omnivoice");

    const activePerfMode = localStorage.getItem("studio_perf_mode") || "full_100";
    return {
      active_gpu_server: isOmni ? "omnivoice_gpu" : "voicevox_gpu",
      engine_mode: isOmni ? "omnivoice" : "voicevox",
      selected_preset_id: selectedId,
      speaker_id: presetObj ? presetObj.speaker_id : 13,
      speedScale: speedRange ? parseFloat(speedRange.value) : 0.97,
      pitchScale: presetObj ? (presetObj.pitchScale ?? 1.05) : 1.05,
      intonationScale: intoRange ? parseFloat(intoRange.value) : 0.95,
      pauseLengthScale: pauseRange ? parseFloat(pauseRange.value) : 1.12,
      volumeScale: pitchRange ? parseFloat(pitchRange.value) : (presetObj ? (presetObj.volumeScale ?? 1.05) : 1.05),
      ref_wav: presetObj ? (presetObj.ref_wav || "Drama.wav") : "Drama.wav",
      performance_mode: activePerfMode
    };
  }

  function getCurrentVideoSettings() {
    const rawBgm = bgmVolSlider ? parseFloat(bgmVolSlider.value) : 8;
    const bgmVol = isNaN(rawBgm) ? 0.08 : (rawBgm <= 1.0 ? rawBgm : rawBgm / 100.0);
    const activePerfMode = localStorage.getItem("studio_perf_mode") || "full_100";
    const isLocalStockMode = currentStockSourceMode === "local_available";
    const effectiveSel = (stockSelect && stockSelect.value && stockSelect.value !== "auto_unique")
      ? stockSelect.value
      : currentStockSourceMode;
    return {
      output_dir: outputDirInput ? outputDirInput.value.trim() : "",
      channel_name: (channelNameInput ? channelNameInput.value.trim() : "") || ".",
      resolution: selectedResolution,
      fps: selectedFps,
      stock_selection: effectiveSel,
      bgm_volume: bgmVol,
      delete_used_stocks: !isLocalStockMode && (autoDeleteStock ? autoDeleteStock.checked : true),
      auto_ensure_stock_hours: !isLocalStockMode && (autoEnsureStock ? autoEnsureStock.checked : true),
      target_stock_hours: targetStockHoursInput ? parseFloat(targetStockHoursInput.value) || 30.0 : 30.0,
      performance_mode: activePerfMode,
      voice_config: getCurrentVoiceConfigFromUI()
    };
  }

  function updateADASLiveUI(st) {
    if (!st) return;
    const stepEl = document.getElementById("adas-current-step-text");
    const pctEl = document.getElementById("adas-progress-pct");
    const barEl = document.getElementById("adas-progress-bar");
    const msgEl = document.getElementById("adas-status-msg");
    const stopBtn = document.getElementById("btn-adas-stop");
    const threadEl = document.getElementById("adas-thread-status");

    const pct = Math.max(0, Math.min(100, Math.round(st.progress || 0)));
    if (stepEl) {
      stepEl.innerText = `${st.current_step || "Sẵn sàng"}${st.current_ma_id ? " · " + st.current_ma_id : ""}`;
      const statusBox = document.getElementById("adas-live-status-box");
      if (statusBox) statusBox.dataset.state = st.status || "idle";
    }
    if (pctEl) {
      pctEl.innerText = `${pct}%`;
    }
    if (barEl) {
      barEl.style.width = `${pct}%`;
    }
    if (msgEl) {
      msgEl.innerText = st.message || "";
      msgEl.title = st.message || "";
      msgEl.style.color = st.status === "error" ? "var(--ui-danger)" : "";
    }
    if (stopBtn) {
      if (st.status === "running") {
        stopBtn.style.display = "inline-flex";
        stopBtn.classList.remove("hidden");
      } else {
        stopBtn.style.display = "none";
        stopBtn.classList.add("hidden");
      }
    }
    if (threadEl) {
      threadEl.innerText = st.status === "running" ? "Đang chạy" : "";
    }
  }

  let activeHeaderAiToolbar = (localStorage.getItem("studio_header_ai_toolbar") === "gemini") ? "gemini" : "chatgpt";
  let latestChatGPTStatusData = { savedCount: 0, openCount: 0, chrome_hidden: false };
  let latestGeminiStatusData = { savedCount: 0, openCount: 0, chrome_hidden: false };

  function syncHeaderQuickActionsState() {
    const isGem = activeHeaderAiToolbar === "gemini";
    const st = isGem ? latestGeminiStatusData : latestChatGPTStatusData;
    const providerTag = isGem ? "Chrome Gemini" : "Chrome ChatGPT";

    const closeAllBtn = document.getElementById("btn-chatgpt-close-all");
    if (closeAllBtn) {
      closeAllBtn.style.opacity = st.openCount > 0 ? "1" : "0.6";
      closeAllBtn.innerText = st.openCount > 0 ? `Tắt ${providerTag} (${st.openCount})` : `${providerTag} đã tắt`;
    }

    const visBtn = document.getElementById("btn-chatgpt-toggle-vis");
    if (visBtn) {
      const isHidden = !!st.chrome_hidden;
      visBtn.dataset.visible = isHidden ? "false" : "true";
      visBtn.innerText = `${isHidden ? "Hiện" : "Ẩn"} ${providerTag}`;
    }

    const cdpBadge = document.getElementById("adas-cdp-linked-badge");
    if (cdpBadge) {
      cdpBadge.innerHTML = `<span class="w-1.5 h-1.5 rounded-full bg-primary-container animate-ping"></span>Tài khoản: GPT ${latestChatGPTStatusData.savedCount}/5 • Gemini ${latestGeminiStatusData.savedCount}/5`;
    }
  }

  function switchHeaderAiToolbar(which = "chatgpt", persist = true) {
    const mode = which === "gemini" ? "gemini" : "chatgpt";
    activeHeaderAiToolbar = mode;
    if (persist) {
      try { localStorage.setItem("studio_header_ai_toolbar", mode); } catch (e) {}
    }
    const gptGrp = document.getElementById("chatgpt-accounts-group");
    const gemGrp = document.getElementById("gemini-accounts-group");
    const btnGpt = document.getElementById("btn-toolbar-switch-chatgpt");
    const btnGem = document.getElementById("btn-toolbar-switch-gemini");
    if (gptGrp) {
      gptGrp.classList.toggle("hidden", mode !== "chatgpt");
      gptGrp.classList.toggle("flex", mode === "chatgpt");
    }
    if (gemGrp) {
      gemGrp.classList.toggle("hidden", mode !== "gemini");
      gemGrp.classList.toggle("flex", mode === "gemini");
    }
    markActive([btnGpt, btnGem].filter(Boolean), (b) => b.dataset.aiToolbar === mode);
    syncHeaderQuickActionsState();
  }

  function syncProviderAccountSelectOptions(providerVal = "chatgpt_web") {
    const accSel = document.getElementById("adas-acc-select");
    if (!accSel) return;
    const prevVal = accSel.value || "";
    const norm = (providerVal === "gemini_web" || providerVal === "gemini_4_pro")
      ? "gemini_web"
      : (providerVal === "hybrid_gemini_chatgpt" ? "hybrid_gemini_chatgpt" : "chatgpt_web");
    let opts = [];
    if (norm === "gemini_web") {
      opts = [
        { v: "", t: "Tự xoay vòng" },
        { v: "gemini_1", t: "Gemini 1 (cổng 9242)" },
        { v: "gemini_2", t: "Gemini 2 (cổng 9243)" },
        { v: "gemini_3", t: "Gemini 3 (cổng 9244)" },
        { v: "gemini_4", t: "Gemini 4 (cổng 9245)" },
        { v: "gemini_5", t: "Gemini 5 (cổng 9246)" },
      ];
    } else if (norm === "hybrid_gemini_chatgpt") {
      opts = [
        { v: "", t: "Tự động cả hai" },
        { v: "gemini_1", t: "Gemini 1 (cổng 9242)" },
        { v: "gemini_2", t: "Gemini 2 (cổng 9243)" },
        { v: "gemini_3", t: "Gemini 3 (cổng 9244)" },
        { v: "gemini_4", t: "Gemini 4 (cổng 9245)" },
        { v: "gemini_5", t: "Gemini 5 (cổng 9246)" },
        { v: "acc_1", t: "ChatGPT 1 (cổng 9222)" },
        { v: "acc_2", t: "ChatGPT 2 (cổng 9223)" },
      ];
    } else {
      opts = [
        { v: "", t: "Tự xoay vòng" },
        { v: "acc_1", t: "ChatGPT 1 (cổng 9222)" },
        { v: "acc_2", t: "ChatGPT 2 (cổng 9223)" },
        { v: "acc_3", t: "ChatGPT 3 (cổng 9224)" },
        { v: "acc_4", t: "ChatGPT 4 (cổng 9228)" },
        { v: "acc_5", t: "ChatGPT 5 (cổng 9229)" },
      ];
    }
    accSel.innerHTML = opts.map((o) => `<option value="${o.v}">${o.t}</option>`).join("");
    if (opts.some((o) => o.v === prevVal)) {
      accSel.value = prevVal;
    } else {
      accSel.value = "";
    }
  }

  async function refreshChatGPTAccountsBar(force = false) {
    try {
      const res = await fetch(`/api/chatgpt/status?force=${force ? "true" : "false"}`);
      if (!res.ok) return;
      const data = await res.json();
      const accs = data.accounts || {};
      let savedCount = 0;
      let openCount = 0;

      ["acc_1", "acc_2", "acc_3", "acc_4", "acc_5"].forEach((aid, idx) => {
        const btn = document.getElementById(`btn-chatgpt-acc-${idx + 1}`);
        if (!btn) return;
        const info = accs[aid] || {};
        const isBrowserOpen = !!info.browser_open;
        const isSavedOrLogged = !!(info.logged_in || info.saved_logged_in);
        if (isBrowserOpen) openCount += 1;
        if (isSavedOrLogged) savedCount += 1;

        const SHARED_GPT_PORTS = [9222, 9223, 9224, 9228, 9229];
        const port = info.port || SHARED_GPT_PORTS[idx] || (9222 + idx);
        const activeJobs = (info.active_projects || []).length;
        const rawEmail = (info.user_email || info.email || "").trim();
        const shortEmail = (rawEmail && rawEmail.includes("@"))
          ? (rawEmail.split("@")[0].slice(0, 12) + (rawEmail.split("@")[0].length > 12 ? "…" : ""))
          : "";

        const accName = `ChatGPT ${idx + 1}`;
        let accState = "off";
        let accText = "Chưa đăng nhập";
        if (isBrowserOpen && isSavedOrLogged) {
          accState = "on";
          accText = activeJobs > 0 ? `Đang chạy ${activeJobs} dự án` : "Đang mở";
          btn.title = `Acc #${idx + 1} (Cổng ${port}) — Đang bật Chrome (${rawEmail || "Đã đăng nhập"}). Hệ thống sẽ tự động tắt khi viết xong!`;
        } else if (isSavedOrLogged) {
          accState = "saved";
          accText = "Đã đăng nhập";
          btn.title = `Acc #${idx + 1} (Cổng ${port}) — ĐÃ LƯU ĐĂNG NHẬP (${rawEmail}). Đang tắt Chrome tiết kiệm RAM, tự bật khi dùng hoặc bấm để mở!`;
        } else if (isBrowserOpen) {
          accState = "login";
          accText = "Chờ đăng nhập";
          btn.title = `Acc #${idx + 1} (Cổng ${port}) — Đang mở Chrome để bạn đăng nhập ChatGPT. Đăng nhập xong hệ thống sẽ tự lưu lại!`;
        } else {
          btn.title = `Acc #${idx + 1} (Cổng ${port}) — Chưa đăng nhập (Sẽ KHÔNG tự động mở). Bấm vào đây nếu muốn đăng nhập thêm tài khoản thứ #${idx + 1}!`;
        }
        btn.dataset.state = accState;
        btn.innerHTML = `<strong>${escapeHtml(accName)}</strong><small>${accText}</small><small>${escapeHtml(shortEmail || `Cổng ${port}`)}</small>`;
      });

      latestChatGPTStatusData = { savedCount, openCount, chrome_hidden: !!data.chrome_hidden };
      const swCnt = document.getElementById("toolbar-switch-chatgpt-count");
      if (swCnt) swCnt.innerText = `${savedCount}/5`;

      const summaryLbl = document.getElementById("chatgpt-bar-summary-label");
      if (summaryLbl) {
        summaryLbl.innerText = `Đã đăng nhập ${savedCount}/5${openCount > 0 ? `, đang mở ${openCount}` : ""}`;
      }

      const addBtn = document.getElementById("btn-chatgpt-add-acc");
      if (addBtn) {
        addBtn.innerText = savedCount >= 5 ? "Đã đủ 5 tài khoản" : "Thêm tài khoản";
      }

      syncHeaderQuickActionsState();
    } catch (e) {
      // Bỏ qua lỗi tạm thời
    }
  }

  async function refreshGeminiAccountsBar(force = false) {
    try {
      const res = await fetch(`/api/gemini/status?force=${force ? "true" : "false"}`);
      if (!res.ok) return;
      const data = await res.json();
      const accs = data.accounts || {};
      let savedCount = 0;
      let openCount = 0;

      ["gemini_1", "gemini_2", "gemini_3", "gemini_4", "gemini_5"].forEach((aid, idx) => {
        const btn = document.getElementById(`btn-gemini-acc-${idx + 1}`);
        if (!btn) return;
        const info = accs[aid] || {};
        const isBrowserOpen = !!info.browser_open;
        const isSavedOrLogged = !!(info.logged_in || info.saved_logged_in);
        if (isBrowserOpen) openCount += 1;
        if (isSavedOrLogged) savedCount += 1;

        const port = info.port || (9242 + idx);
        const activeJobs = (info.active_projects || []).length;
        const rawEmail = (info.user_email || info.email || "").trim();
        const shortEmail = (rawEmail && rawEmail.includes("@"))
          ? (rawEmail.split("@")[0].slice(0, 12) + (rawEmail.split("@")[0].length > 12 ? "…" : ""))
          : "";
        const planTag = (info.plan_type === "ultra" || info.plan_type === "pro")
          ? ` [${info.plan_type.toUpperCase()}]`
          : "";

        const accName = `Gemini ${idx + 1}${planTag}`;
        let accState = "off";
        let accText = "Chưa đăng nhập";
        if (isBrowserOpen && isSavedOrLogged) {
          accState = "on";
          accText = activeJobs > 0 ? `Đang chạy ${activeJobs} dự án` : "Đang mở";
          btn.title = `Gemini #${idx + 1} (Cổng ${port}) — Đang bật Chrome (${rawEmail || "Đã đăng nhập"}). Tự tắt sau 45s rảnh!`;
        } else if (isSavedOrLogged) {
          accState = "saved";
          accText = "Đã đăng nhập";
          btn.title = `Gemini #${idx + 1} (Cổng ${port}) — ĐÃ LƯU ĐĂNG NHẬP (${rawEmail}). Tự bật khi chạy Gemini Web hoặc bấm để mở!`;
        } else if (isBrowserOpen) {
          accState = "login";
          accText = "Chờ đăng nhập";
          btn.title = `Gemini #${idx + 1} (Cổng ${port}) — Đang mở Chrome để bạn đăng nhập tài khoản Google Gemini. Đăng nhập xong hệ thống sẽ tự lưu!`;
        } else {
          btn.title = `Gemini #${idx + 1} (Cổng ${port}) — Chưa đăng nhập. Bấm để mở Chrome đăng nhập tài khoản Google Gemini #${idx + 1}!`;
        }
        btn.dataset.state = accState;
        btn.innerHTML = `<strong>${escapeHtml(accName)}</strong><small>${accText}</small><small>${escapeHtml(shortEmail || `Cổng ${port}`)}</small>`;
      });

      latestGeminiStatusData = { savedCount, openCount, chrome_hidden: !!data.chrome_hidden };
      const swCnt = document.getElementById("toolbar-switch-gemini-count");
      if (swCnt) swCnt.innerText = `${savedCount}/5`;

      const summaryLbl = document.getElementById("gemini-bar-summary-label");
      if (summaryLbl) {
        summaryLbl.innerText = `Đã đăng nhập ${savedCount}/5${openCount > 0 ? `, đang mở ${openCount}` : ""}`;
      }

      const addBtn = document.getElementById("btn-gemini-add-acc");
      if (addBtn) {
        addBtn.innerText = savedCount >= 5 ? "Đã đủ 5 tài khoản" : "Thêm tài khoản";
      }

      syncHeaderQuickActionsState();
    } catch (e) {
      // Bỏ qua lỗi tạm thời
    }
  }

  async function loadSavedIdeas() {
    try {
      const res = await fetch("/api/adas/ideas");
      if (!res.ok) return;
      const data = await res.json();
      if (data.state) updateADASLiveUI(data.state);
      renderSavedIdeasList(data.ideas || []);
    } catch (e) {
      console.warn("Lỗi tải danh sách ý tưởng ADAS:", e);
    }
  }

  let currentAdasFilter = "all";
  let currentAdasTitleMode = (window.currentAdasTitleMode || localStorage.getItem("adas_title_mode")) === "original" ? "original" : "rewrite";
  window.currentAdasTitleMode = currentAdasTitleMode;

  function applyAdasTitleModeUI(mode, syncBackend = false) {
    currentAdasTitleMode = mode === "original" ? "original" : "rewrite";
    window.currentAdasTitleMode = currentAdasTitleMode;
    try {
      localStorage.setItem("adas_title_mode", currentAdasTitleMode);
    } catch (e) {}
    if (typeof window.selectAdasTitleMode === "function") {
      window.selectAdasTitleMode(currentAdasTitleMode, syncBackend);
    }
  }
  let adasVisibleLimit = 25;

  function isVideoTrulyCompleted(it) {
    return !!(it && it.has_video_mp4 && it.status === "COMPLETED_VIDEO");
  }

  function renderSavedIdeasList(ideas) {
    lastSavedIdeasCache = ideas || [];
    const countEl = document.getElementById("adas-ideas-count");
    const listEl = document.getElementById("adas-ideas-list");
    if (countEl) countEl.innerText = ideas.length;
    if (!listEl) return;

    const classifyDone = (it) => {
      const pureCount = it.pure_char_count || 0;
      const doneParts = typeof it.completed_parts_count === "number"
        ? it.completed_parts_count
        : (pureCount >= 35000 ? 3 : pureCount >= 24000 ? 2 : pureCount >= 9500 ? 1 : 0);
      return !!it.has_script && pureCount >= 35000 && doneParts >= 3;
    };

    const doneIdeas = ideas.filter((it) => classifyDone(it));
    const pendingIdeas = ideas.filter((it) => !classifyDone(it));
    const renderedIdeas = ideas.filter((it) => isVideoTrulyCompleted(it));
    const readyUnrendered = doneIdeas.filter((it) => !isVideoTrulyCompleted(it));
    const videoErrorCount = readyUnrendered.filter((it) => it.status === "ERROR_VIDEO").length;
    const mp4DoneCount = renderedIdeas.length;

    const renderSummaryEl = document.getElementById("render-adas-ready-summary");
    if (renderSummaryEl) {
      const errNote = videoErrorCount > 0 ? ` (${videoErrorCount} video lỗi cần chạy lại)` : "";
      renderSummaryEl.innerText = `${readyUnrendered.length} đang chờ${errNote} · ${mp4DoneCount} đã có video`;
    }
    const renderTargetSel = document.getElementById("render-adas-target-select");
    if (renderTargetSel) {
      const prevVal = renderTargetSel.value || "ALL_READY";
      const opts = [
        `<option value="ALL_READY">Tất cả dự án chưa có video (${readyUnrendered.length})</option>`,
        ...doneIdeas.map((it) => {
          const mid = it.ma_id || "IDEA";
          const t = String(it.locked_title || it.draft_title_ja || it.summary_vi || "").slice(0, 42);
          const mp4Tag = isVideoTrulyCompleted(it)
            ? "đã có video"
            : (it.status === "ERROR_VIDEO" ? "lỗi, cần render lại" : "chờ render");
          return `<option value="${escapeHtml(mid)}">${escapeHtml(mid)} · ${mp4Tag} · ${escapeHtml(t)}</option>`;
        })
      ];
      renderTargetSel.innerHTML = opts.join("");
      if ([...renderTargetSel.options].some((o) => o.value === prevVal)) {
        renderTargetSel.value = prevVal;
      }
    }

    const btnAll = document.getElementById("btn-adas-filter-all");
    const btnPending = document.getElementById("btn-adas-filter-pending");
    const btnDone = document.getElementById("btn-adas-filter-done");
    const btnUnrendered = document.getElementById("btn-adas-filter-unrendered");
    const btnRendered = document.getElementById("btn-adas-filter-rendered");
    if (btnAll) btnAll.innerHTML = `Tất cả <span>${ideas.length}</span>`;
    if (btnPending) btnPending.innerHTML = `Chưa xong <span>${pendingIdeas.length}</span>`;
    if (btnDone) btnDone.innerHTML = `Đã có kịch bản <span>${doneIdeas.length}</span>`;
    if (btnUnrendered) btnUnrendered.innerHTML = `Chưa render <span>${readyUnrendered.length}</span>`;
    if (btnRendered) btnRendered.innerHTML = `Đã render <span>${renderedIdeas.length}</span>`;

    document.querySelectorAll(".adas-filter-btn").forEach((b) => {
      const f = b.dataset.adasFilter || "all";
      b.classList.toggle("active", f === currentAdasFilter);
      if (!b.dataset.boundClick) {
        b.dataset.boundClick = "1";
        b.addEventListener("click", () => {
          currentAdasFilter = b.dataset.adasFilter || "all";
          adasVisibleLimit = 25;
          renderSavedIdeasList(lastSavedIdeasCache);
        });
      }
    });

    const filteredIdeas = currentAdasFilter === "rendered"
      ? renderedIdeas
      : (currentAdasFilter === "unrendered"
        ? readyUnrendered
        : (currentAdasFilter === "done"
          ? doneIdeas
          : (currentAdasFilter === "pending" ? pendingIdeas : ideas)));

    if (filteredIdeas.length === 0) {
      const emptyMsg = currentAdasFilter === "pending"
        ? "Mọi tiêu đề đều đã có kịch bản."
        : (currentAdasFilter === "done"
          ? "Chưa có kịch bản nào hoàn thành."
          : (currentAdasFilter === "unrendered"
            ? "Không có kịch bản nào đang chờ render."
            : (currentAdasFilter === "rendered"
              ? "Chưa có video nào được render."
              : "Chưa có dự án. Nhập tiêu đề ở bên trái rồi bấm Lưu vào kho.")));
      listEl.innerHTML = `<div class="sx-empty">${emptyMsg}</div>`;
      return;
    }

    const visibleItems = filteredIdeas.slice(0, adasVisibleLimit);
    const remainingCount = Math.max(0, filteredIdeas.length - visibleItems.length);

    const rowsHtml = visibleItems.map((it) => {
      const maId = it.ma_id || "IDEA";
      const lockedTitle = it.locked_title || "";
      const draftTitle = it.draft_title_ja || it.summary_vi || "(Chưa có tiêu đề)";
      const fullTitle = lockedTitle || draftTitle;
      const pureCount = it.pure_char_count || 0;
      const doneParts = typeof it.completed_parts_count === "number"
        ? it.completed_parts_count
        : (pureCount >= 35000 ? 3 : pureCount >= 24000 ? 2 : pureCount >= 9500 ? 1 : 0);
      const hasScript = !!it.has_script && pureCount >= 35000 && doneParts >= 3;
      const isPartialScript = !hasScript && (it.status === "PARTIAL_SCRIPT" || (pureCount >= 2500 && pureCount < 35000) || (doneParts > 0 && doneParts < 3));
      const hasMp4 = isVideoTrulyCompleted(it);
      const activeProjectsList = (latestVideoPipelineState && latestVideoPipelineState.current_project)
        ? String(latestVideoPipelineState.current_project).split(",").map((s) => s.trim()).filter(Boolean)
        : [];
      const isVideoRenderingNow =
        latestVideoPipelineState &&
        latestVideoPipelineState.status === "running" &&
        activeProjectsList.includes(maId);
      const isVideoError = it.status === "ERROR_VIDEO" && !hasMp4;
      const isError = (it.status === "ERROR" || it.status === "ERROR_VIDEO") && !hasScript && !isPartialScript;
      const isRunning = (it.status === "RUNNING" || (it.status === "VIDEO_RENDERING" && isVideoRenderingNow) || isVideoRenderingNow) && !hasMp4;
      const isVoiceQueued = (it.status === "VOICE_QUEUED") && !hasMp4;
      const hasVoice = !!it.has_voice || it.status === "VOICE_DONE";
      const hasThumb = !!it.has_thumbnail;
      const hasSeo = !!it.has_seo;

      const kChars = `${Number(pureCount).toLocaleString("vi-VN")} ký tự`;
      let status = { kind: "", text: "Chưa viết", hint: "" };
      if (hasMp4) status = { kind: "ok", text: "Đã có video", hint: "" };
      else if (isRunning) status = { kind: "run", text: "Đang chạy", hint: "" };
      else if (isVoiceQueued) status = { kind: "run", text: "Đang chờ tạo giọng", hint: "" };
      else if (isVideoError && hasScript) status = { kind: "bad", text: "Render lỗi", hint: "Video trước đó bị lỗi hoặc ngắt giữa chừng. Dự án nằm trong mục Chưa render để chạy lại." };
      else if (hasScript && hasVoice) status = { kind: "", text: "Chưa render", hint: "Đã có kịch bản và giọng đọc, chưa có video." };
      else if (hasScript) status = { kind: "", text: "Chưa có giọng", hint: "" };
      else if (isPartialScript) status = { kind: "warn", text: `Mới viết ${doneParts}/3 phần`, hint: "" };
      else if (isError) status = { kind: "bad", text: "Có lỗi", hint: "" };

      const esc = escapeHtml;
      const idAttr = `data-id="${esc(maId)}"`;
      const icon = (name) => `<span class="material-symbols-outlined">${name}</span>`;
      const menuItem = (cls, iconName, label, attrs = "", hint = "") =>
        `<button type="button" class="${cls}" ${idAttr} ${attrs} ${hint ? `title="${esc(hint)}"` : ""}>${icon(iconName)}<span>${label}</span></button>`;

      const rawCk = String(it.channel_key || "padre_mx").toLowerCase();
      const itemChannelKey = rawCk.includes("mafia") ? "mafia" : (rawCk.includes("homeless") ? "homeless" : "padre_mx");
      const itemThumbMode = (it.thumb_mode === "green_only") ? "green_only" : "both";
      const channelNames = { padre_mx: "Mexico", homeless: "Homeless", mafia: "Mafia" };
      const nextChannel = itemChannelKey === "padre_mx" ? "Homeless" : (itemChannelKey === "homeless" ? "Mafia" : "Mexico");

      const activeOutputMode = (document.getElementById("adas-output-mode-select") || {}).value || "full_video";
      const runCardLabel = activeOutputMode === "script_seo_thumb_voice_only"
        ? (isPartialScript ? "Tiếp + giọng" : "Viết + giọng")
        : (activeOutputMode === "script_seo_thumb_only"
          ? (isPartialScript ? "Viết tiếp" : "Viết")
          : (isPartialScript ? "Chạy tiếp" : "Chạy"));
      const runCardTitle = activeOutputMode === "script_seo_thumb_voice_only"
        ? "Viết kịch bản, SEO và ảnh, rồi tạo giọng (chưa render)"
        : (activeOutputMode === "script_seo_thumb_only"
          ? "Chỉ viết kịch bản, SEO và ảnh"
          : "Chạy theo chế độ đang chọn");

      const mainButton = (cls, iconName, label, hint) =>
        `<button type="button" class="${cls} ui-btn" ${idAttr} title="${esc(hint)}">${icon(iconName)}${label}</button>`;
      // Nút chính là bước tiếp theo. Các thao tác còn lại nằm trong menu.
      const mainAction = !hasScript
        ? "run"
        : (hasMp4 ? "folder" : (!hasVoice ? "voice" : "render"));
      const mainHtml = {
        run: () => mainButton("btn-idea-run", activeOutputMode === "script_seo_thumb_voice_only" ? "graphic_eq" : "play_arrow", runCardLabel, runCardTitle),
        voice: () => mainButton("btn-idea-voice-only", "graphic_eq", "Tạo giọng", "Chỉ tạo giọng cho kịch bản này, chưa render"),
        render: () => mainButton("btn-idea-render-mp4", "movie", "Render", "Dựng video MP4"),
        folder: () => mainButton("btn-idea-folder", "folder_open", "Mở thư mục", "Mở thư mục dự án"),
      }[mainAction]();

      const menuHtml = [
        (hasScript && !hasVoice && !hasMp4 && mainAction !== "voice") ? menuItem("btn-idea-voice-only", "graphic_eq", "Tạo giọng") : "",
        (hasScript && mainAction !== "render") ? menuItem("btn-idea-render-mp4", "movie", hasMp4 ? "Render lại" : "Render") : "",
        (hasScript && !hasThumb) ? menuItem("btn-idea-thumb", "add_photo_alternate", "Tạo ảnh thumbnail") : "",
        hasThumb ? menuItem("btn-idea-view-thumbs", "image", "Xem ảnh thumbnail") : "",
        mainAction !== "folder" ? menuItem("btn-idea-folder", "folder_open", "Mở thư mục") : "",
        hasScript ? menuItem("btn-idea-rewrite", "restart_alt", "Viết lại từ đầu…", 'data-has-script="1"') : "",
        "<hr>",
        menuItem("btn-idea-toggle-channel-key", "swap_horiz", `Chuyển sang kênh ${nextChannel}`, `data-ck="${itemChannelKey}"`, `Đang dùng kênh ${channelNames[itemChannelKey]}`),
        itemChannelKey === "padre_mx"
          ? menuItem("btn-idea-toggle-thumb-mode", "photo_size_select_large", itemThumbMode === "green_only" ? "Tạo đủ 2 ảnh" : "Chỉ tạo ảnh nền xanh", `data-tm="${itemThumbMode}"`,
            itemThumbMode === "green_only" ? "Đang chỉ tạo ảnh nền xanh" : "Đang tạo ảnh 16:9 và ảnh nền xanh")
          : "",
        menuItem("btn-idea-toggle-title-mode", "title", it.use_original_title ? "Để AI viết lại tiêu đề" : "Giữ nguyên tiêu đề gốc", `data-orig="${it.use_original_title ? "1" : "0"}"`,
          it.use_original_title ? "Đang dùng tiêu đề gốc" : "Đang để AI viết lại tiêu đề"),
        "<hr>",
        menuItem("btn-idea-del ui-menu-danger", "delete", "Xóa dự án…"),
      ].join("");

      const stepDone = [hasScript, hasVoice || hasMp4, hasMp4];
      const currentStep = stepDone.indexOf(false);
      const stepsHtml = ["Kịch bản", "Giọng", "Video"].map((name, i) => {
        let state = stepDone[i] ? "done" : "";
        if (!stepDone[i] && i === currentStep && (status.kind === "run" || status.kind === "warn" || status.kind === "bad")) state = status.kind;
        if (i === 2 && isVideoError) state = "bad";
        return `<span class="${state}">${name}</span>`;
      }).join("");

      const meta = [esc(maId), channelNames[itemChannelKey], pureCount > 0 ? kChars : "", it.use_original_title ? "tiêu đề gốc" : "", itemChannelKey === "padre_mx" && itemThumbMode === "green_only" ? "chỉ ảnh nền xanh" : ""]
        .filter(Boolean).map((x) => `<span>${x}</span>`).join("");
      const safeTooltip = esc(`${maId}: ${fullTitle} (${it.current_step || ""})`);

      return `
        <article class="adas-idea-card sx-item" title="${safeTooltip}">
          <div class="sx-item-text">
            <div class="sx-item-title">${esc(fullTitle)}</div>
            <div class="sx-item-meta"><span class="sx-state ${status.kind}" ${status.hint ? `title="${esc(status.hint)}"` : ""}>${status.text}</span>${meta}</div>
          </div>
          <div class="sx-steps">${stepsHtml}</div>
          <div class="sx-item-main">${mainHtml}</div>
          <div class="sx-item-tools">
            <button type="button" class="btn-idea-view ui-btn ui-ghost ui-icon" ${idAttr} aria-label="Xem chi tiết ${esc(maId)}" title="Xem kịch bản, SEO, ảnh, dàn ý và kiểm định">${icon("visibility")}</button>
            <div class="ui-menu-wrap">
              <button type="button" class="ui-btn ui-ghost ui-icon" data-ui-menu="row:${esc(maId)}" aria-haspopup="true" aria-expanded="false" aria-label="Thao tác khác với ${esc(maId)}" title="Thao tác khác">${icon("more_vert")}</button>
              <div class="ui-menu" hidden>${menuHtml}</div>
            </div>
          </div>
        </article>
      `;
    }).join("");

    const moreBtnHtml = remainingCount > 0
      ? `<button type="button" id="btn-adas-load-more" class="ui-btn sx-more">Xem thêm ${remainingCount} dự án</button>`
      : "";

    listEl.innerHTML = rowsHtml + moreBtnHtml;
    restoreUiMenu();

    const loadMoreBtn = document.getElementById("btn-adas-load-more");
    if (loadMoreBtn) {
      loadMoreBtn.addEventListener("click", () => {
        adasVisibleLimit += 50;
        renderSavedIdeasList(lastSavedIdeasCache);
      });
    }

    // Gắn sự kiện cho nút chuyển đổi nhanh Key Kênh trên từng mã (🇲🇽 MXC -> 🏚️ HOMELESS -> 🕴️ MAFIA -> 🇲🇽 MXC)
    listEl.querySelectorAll(".btn-idea-toggle-channel-key").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const mid = btn.dataset.id;
        if (!mid) return;
        const curCk = btn.dataset.ck || "padre_mx";
        const nextCk = curCk === "padre_mx" ? "homeless" : (curCk === "homeless" ? "mafia" : "padre_mx");
        try {
          const res = await fetch("/api/adas/ideas/channel-key", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ channel_key: nextCk, ma_ids: [mid] })
          });
          if (res.ok) {
            const data = await res.json();
            renderSavedIdeasList(data.ideas || []);
            appendInstantLogToUI(
              nextCk === "mafia"
                ? `🕴️ [#${mid}] Đã chuyển sang Key MAFIA US (5 Skills Mafia V2.0 • Voice Mafia • Không dùng Ảnh Green KB).`
                : nextCk === "homeless"
                ? `🏚️ [#${mid}] Đã chuyển sang Key HOMELESS US (5 Skills Homeless V3.0 • Voice Homeless • Không dùng Ảnh Green KB).`
                : `🇲🇽 [#${mid}] Đã chuyển sang Key MEXICO ÔNG GIÀ (5 Skills Mexico es-MX • Có Ảnh Green KB).`,
              "SCRIPT",
              "INFO",
              mid
            );
          }
        } catch (e) {}
      });
    });

    // Gắn sự kiện cho nút đổi nhanh Chế độ Thumbnail trên từng mã Mexico (🖼 2 Ảnh <-> 🟩 1 Nền Xanh)
    listEl.querySelectorAll(".btn-idea-toggle-thumb-mode").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const mid = btn.dataset.id;
        if (!mid) return;
        const nextTm = btn.dataset.tm === "green_only" ? "both" : "green_only";
        try {
          const res = await fetch("/api/adas/ideas/thumb-mode", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ thumb_mode: nextTm, ma_ids: [mid] })
          });
          if (res.ok) {
            const data = await res.json();
            renderSavedIdeasList(data.ideas || []);
            appendInstantLogToUI(
              nextTm === "green_only"
                ? `🟩 [#${mid}] Đã chuyển sang chế độ Thumbnail: CHỈ TẠO 1 ẢNH NỀN XANH 9:16 (Dùng gắn video).`
                : `🖼 [#${mid}] Đã chuyển sang chế độ Thumbnail: TẠO ĐỦ 2 ẢNH (Thumbnail 16:9 + Nền Xanh 9:16).`,
              "SCRIPT",
              "INFO",
              mid
            );
          }
        } catch (e) {}
      });
    });

    // Gắn sự kiện cho nút chuyển đổi nhanh Chế Độ Tiêu Đề trên từng mã (📌 Gốc <-> 🔄 Skill 1)
    listEl.querySelectorAll(".btn-idea-toggle-title-mode").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const mid = btn.dataset.id;
        if (!mid) return;
        const nextOrig = btn.dataset.orig !== "1";
        try {
          const res = await fetch("/api/adas/ideas/set-title-mode", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ use_original_title: nextOrig, ma_ids: [mid] })
          });
          if (res.ok) {
            const data = await res.json();
            renderSavedIdeasList(data.ideas || []);
            appendInstantLogToUI(
              nextOrig
                ? `📌 [#${mid}] Đã chuyển sang chế độ: DÙNG TIÊU ĐỀ GỐC (Bỏ qua Skill 01, tạo thẳng Giàn ý Skill 02).`
                : `🔄 [#${mid}] Đã chuyển sang chế độ: CHẠY NHƯ CŨ (Qua Skill 01 viết lại tiêu đề).`,
              "SCRIPT",
              "INFO",
              mid
            );
          }
        } catch (e) {}
      });
    });

    // Gắn sự kiện cho nút Chỉ Tạo Voice GPU (Chưa Render MP4) trên từng thẻ
    listEl.querySelectorAll(".btn-idea-voice-only").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mid = btn.dataset.id;
        await triggerRenderOnly([mid], false, false, true);
      });
    });

    // Gắn sự kiện cho nút Render MP4 trực tiếp (dành cho các mã đã viết xong kịch bản)
    listEl.querySelectorAll(".btn-idea-render-mp4").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mid = btn.dataset.id;
        await triggerRenderOnly([mid], false, false, false);
      });
    });

    // Gắn sự kiện cho nút Chỉ Viết KB + SEO + Thumbnail (Không Render Video)
    listEl.querySelectorAll(".btn-idea-script-only").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mid = btn.dataset.id;
        await triggerRunADAS([mid], false, false);
      });
    });

    // Gắn sự kiện cho các nút trên từng thẻ ý tưởng
    listEl.querySelectorAll(".btn-idea-run").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mid = btn.dataset.id;
        await triggerRunADAS([mid], null, false);
      });
    });

    // Gắn sự kiện cho nút Viết Lại Thủ Công (🔁 Viết Lại)
    listEl.querySelectorAll(".btn-idea-rewrite").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const mid = btn.dataset.id;
        if (!mid) return;
        const alreadyHasScript = btn.dataset.hasScript === "1";
        if (alreadyHasScript) {
          const ok = confirm(
            `🔁 Bạn có muốn VIẾT LẠI THỦ CÔNG kịch bản cho mã [${mid}] từ đầu không?\n\n` +
            `• Chọn OK: Xóa kịch bản cũ của ${mid} và mở AI viết lại mới hoàn toàn từ Step 2 (kèm tự động Retry tối đa 3 lần nếu lỗi).`
          );
          if (!ok) return;
        }
        appendInstantLogToUI(`🔁 Kích hoạt VIẾT LẠI THỦ CÔNG cho mã [${mid}] (Tự động Retry tối đa 3 lần nếu lỗi)...`, "SCRIPT", "INFO", mid);
        const modeVal = (document.getElementById("adas-output-mode-select") || {}).value || "full_video";
        const forceVideo = modeVal !== "script_seo_thumb_only";
        const forceVoiceOnly = modeVal === "script_seo_thumb_voice_only";
        await triggerRunADAS([mid], forceVideo, true, forceVoiceOnly);
      });
    });

    listEl.querySelectorAll(".btn-idea-thumb").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mid = btn.dataset.id;
        const origText = btn.innerHTML;
        btn.disabled = true;
        btn.innerText = "Đang tạo ảnh…";
        try {
          const aiProvSelBtn = document.getElementById("adas-ai-provider-select");
          const chosenProvBtn = aiProvSelBtn && aiProvSelBtn.value ? aiProvSelBtn.value : "chatgpt_web";
          const res = await fetch(`/api/adas/project/${encodeURIComponent(mid)}/generate-thumbnails?force=true&ai_provider=${encodeURIComponent(chosenProvBtn)}`, {
            method: "POST"
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            alert(data.detail || "Không thể khởi chạy tạo Thumbnail!");
          } else {
            await loadSavedIdeas();
          }
        } catch (e) {
          alert("Lỗi khởi chạy tạo Thumbnail: " + e.message);
        } finally {
          setTimeout(() => {
            btn.disabled = false;
            btn.innerHTML = origText;
          }, 1500);
        }
      });
    });

    listEl.querySelectorAll(".btn-idea-sync").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mid = btn.dataset.id;
        const origText = btn.innerHTML;
        btn.disabled = true;
        btn.innerText = "⏳ Đang check...";
        try {
          const res = await fetch(`/api/adas/project/${encodeURIComponent(mid)}/check-sync`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ auto_redo: false })
          });
          if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            alert(`❌ Không thể kiểm định ${mid}: ${err.detail || "Chưa có dữ liệu kịch bản/video"}`);
            return;
          }
          const data = await res.json();
          const rep = data.report || {};
          const sa = rep.sentence_audit || {};
          if (rep.passed) {
            alert(
              `✅ [${mid}] KIỂM ĐỊNH ĐẠT 100%!\n\n` +
              `• Trạng thái: ${rep.status_label}\n` +
              `• Số câu thoại khớp chuẩn: ${sa.passed_sentences}/${sa.total_sentences} câu\n` +
              `• Thời lượng Video MP4: ${rep.video_duration}s\n` +
              `• Thời lượng Voice WAV: ${rep.voice_duration}s\n` +
              `• Độ lệch MP4 vs Voice: ${rep.drift_video_vs_voice_sec}s`
            );
          } else {
            const issuesText = (rep.issues || []).map((x) => "  - " + x).join("\n");
            const confirmRedo = confirm(
              `⚠️ [${mid}] KIỂM ĐỊNH PHÁT HIỆN CHƯA KHỚP:\n\n` +
              `${issuesText}\n` +
              `• Câu đạt chuẩn: ${sa.passed_sentences || 0}/${sa.total_sentences || 0} (Cần làm lại: ${sa.failed_count || 0} câu)\n\n` +
              `👉 Bạn có muốn hệ thống TỰ ĐỘNG LÀM LẠI các câu bị lệch (chế độ 1 Câu = 1 File Voice độc lập) và Render lại Video MP4 ngay bây giờ không?`
            );
            if (confirmRedo) {
              const redoRes = await fetch(`/api/adas/project/${encodeURIComponent(mid)}/check-sync`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  auto_redo: true,
                  video_settings: getCurrentVideoSettings()
                })
              });
              if (redoRes.ok) {
                showRenderProgress();
                progressMsg.innerText = `[${mid}] 🔄 Đang tự động làm lại các câu lệch Sub-Voice và Render lại Video...`;
              }
            }
          }
        } catch (e) {
          alert("Lỗi kiểm định Sub-Voice: " + e.message);
        } finally {
          btn.disabled = false;
          btn.innerHTML = origText;
        }
      });
    });

    listEl.querySelectorAll(".btn-idea-view").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const mid = btn.dataset.id;
        await openProjectDetailModal(mid, "full_script");
      });
    });

    listEl.querySelectorAll(".btn-idea-view-thumbs").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const mid = btn.dataset.id;
        await openProjectDetailModal(mid, "thumbnails");
      });
    });

    listEl.querySelectorAll(".btn-idea-folder").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const mid = btn.dataset.id;
        if (!mid) return;
        try {
          const outRes = await fetch(`/api/adas/project/${encodeURIComponent(mid)}/outputs`);
          if (outRes.ok) {
            const outData = await outRes.json();
            if (outData && outData.project_dir) {
              await openSystemFolder(outData.project_dir);
              return;
            }
          }
        } catch (_) {}
        const adasProjInput = document.getElementById("adas-projects-dir-input");
        const baseProj = (adasProjInput && adasProjInput.value.trim())
          ? adasProjInput.value.trim().replace(/[\\/]+$/, "")
          : ((outputDirInput && outputDirInput.value.trim()) ? outputDirInput.value.trim().replace(/[\\/]+$/, "") : "projects");
        const directProjPath = `${baseProj}\\${mid}`;
        await openSystemFolder(directProjPath);
      });
    });

    listEl.querySelectorAll(".btn-idea-del").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const mid = btn.dataset.id;
        if (!mid) return;
        const delDiskChk = document.getElementById("chk-adas-delete-recycle");
        const deleteFromDisk = Boolean(delDiskChk && delDiskChk.checked);
        const confirmMsg = deleteFromDisk
          ? `Gỡ mã [${mid}] khỏi danh sách App VÀ đưa thư mục NỘI BỘ vào Thùng Rác Windows?\n\n🛡️ Lưu ý: Nếu là thư mục liên kết ngoài / LAN / Cloud Sync / Symlink, hệ thống sẽ TỰ ĐỘNG KHÓA BẢO VỆ và giữ nguyên 100% file gốc.`
          : `Gỡ mã [${mid}] khỏi danh sách trên App?\n\n✅ Thư mục & file trên ổ đĩa (cũng như máy/thư mục liên kết) sẽ được GIỮ NGUYÊN 100%.`;
        if (!confirm(confirmMsg)) {
          return;
        }
        btn.disabled = true;
        btn.innerText = "⏳";
        appendInstantLogToUI(
          deleteFromDisk
            ? `♻️ Đang gỡ [${mid}] khỏi App (chỉ đưa folder nội bộ vào Thùng Rác nếu không phải liên kết ngoài)...`
            : `📋 Đang gỡ mã dự án [${mid}] khỏi danh sách App (giữ nguyên 100% folder/file trên đĩa)...`,
          "SCRIPT",
          "INFO",
          mid
        );
        try {
          const res = await fetch("/api/adas/ideas/delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ma_id: mid, delete_from_disk: deleteFromDisk })
          });
          if (res.ok) {
            const data = await res.json();
            const ds = data.delete_summary || {};
            if (ds.protected_link_skipped_count > 0) {
              appendInstantLogToUI(
                `🛡️ Đã khóa bảo vệ [${mid}]: giữ nguyên 100% thư mục liên kết/ngoài trên đĩa!`,
                "SCRIPT",
                "WARN",
                mid
              );
            }
            renderSavedIdeasList(data.ideas || []);
          } else {
            await loadSavedIdeas();
          }
        } catch (e) {
          console.error("Lỗi xóa mã:", e);
          await loadSavedIdeas();
        }
      });
    });
  }
  window.__renderSavedIdeasGlobal = renderSavedIdeasList;

  function confirmRenderDespiteQa(blockedList) {
    const shown = (blockedList || []).slice(0, 8).join("\n- ");
    return confirm(
      "⚠️ Các kịch bản sau chưa đạt kiểm định:\n- " + shown +
      "\n\nBạn vẫn muốn render chúng? Quyết định này sẽ được ghi vào hồ sơ dự án."
    );
  }

  async function triggerRenderOnly(maIds = null, onlyUnrendered = false, overrideQa = false, voiceOnly = false) {
    try {
      const res = await fetch("/api/adas/render-only", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ma_ids: maIds,
          only_unrendered: onlyUnrendered,
          video_settings: getCurrentVideoSettings(),
          override_qa: overrideQa === true,
          voice_only: voiceOnly === true,
          thumb_mode: null
        })
      });
      const data = await res.json().catch(() => ({}));
      if (res.status === 409 && data.detail && data.detail.qa_blocked_ids) {
        await loadSavedIdeas();
        if (confirmRenderDespiteQa(data.detail.qa_blocked)) {
          await triggerRenderOnly(data.detail.qa_blocked_ids, onlyUnrendered, true, voiceOnly);
        }
        return;
      }
      if (!res.ok) {
        alert(data.detail || (voiceOnly ? "Không có kịch bản nào sẵn sàng tạo Voice GPU!" : "Không có kịch bản nào sẵn sàng Render MP4!"));
        return;
      }
      if (
        !overrideQa &&
        Array.isArray(data.skipped_qa_blocked_ids) &&
        data.skipped_qa_blocked_ids.length > 0 &&
        confirmRenderDespiteQa(data.skipped_qa_blocked)
      ) {
        await triggerRenderOnly(data.skipped_qa_blocked_ids, onlyUnrendered, true, voiceOnly);
      }
      if (!voiceOnly) {
        switchStudioTab("tab-render");
      } else {
        appendInstantLogToUI(
          data.message || "🎙️ Đang khởi tạo hàng đợi tạo Voice GPU (Chưa Render MP4)...",
          "VOICE",
          "INFO"
        );
      }
      if (progressSection) {
        showRenderProgress();
        progressMsg.innerText = data.message || (voiceOnly
          ? "🎙️ Đang khởi tạo hàng đợi tạo Voice GPU (Chưa Render MP4)..."
          : "🎬 Đang khởi tạo hàng đợi tạo Voice & Render MP4...");
      }
      await loadSavedIdeas();
      await fetchSystemLogs();
    } catch (e) {
      alert((voiceOnly ? "Lỗi khởi chạy Tạo Voice GPU: " : "Lỗi khởi chạy Render MP4: ") + e.message);
    }
  }

  async function triggerRunADAS(maIds, forceAutoVideo = null, forceRewriteScript = false, forceVoiceOnly = null) {
    if (!maIds || maIds.length === 0) return;
    const accSel = document.getElementById("adas-acc-select");
    const autoVid = document.getElementById("adas-auto-video");
    const outputModeSel = document.getElementById("adas-output-mode-select");
    const thumbModeSel = document.getElementById("adas-thumb-mode-select");
    const lenMode = document.getElementById("adas-length-mode");
    const aiProvSel = document.getElementById("adas-ai-provider-select");
    const chosenProvider = (aiProvSel && aiProvSel.value) ? aiProvSel.value : "chatgpt_web";
    const outputModeVal = outputModeSel ? outputModeSel.value : "full_video";

    // Nếu người dùng đang chọn chế độ 4 ("render_ready_only" — Chỉ Render các kịch bản đã xong) và không ép chế độ khác
    if (forceAutoVideo === null && forceVoiceOnly === null && !forceRewriteScript && outputModeVal === "render_ready_only") {
      await triggerRenderOnly(maIds, true, false, false);
      return;
    }

    let shouldProduceVideo = true;
    let voiceOnlyMode = false;
    if (forceVoiceOnly === true) {
      shouldProduceVideo = true;
      voiceOnlyMode = true;
    } else if (typeof forceAutoVideo === "boolean") {
      shouldProduceVideo = forceAutoVideo;
      voiceOnlyMode = (forceVoiceOnly === false) ? false : false;
    } else if (outputModeVal === "script_seo_thumb_only") {
      shouldProduceVideo = false;
    } else if (outputModeVal === "script_seo_thumb_voice_only") {
      shouldProduceVideo = true;
      voiceOnlyMode = true;
    } else if (outputModeVal === "full_video") {
      shouldProduceVideo = true;
      voiceOnlyMode = false;
    } else if (autoVid) {
      shouldProduceVideo = autoVid.checked;
    }

    const activeThumbMode = (thumbModeSel && !thumbModeSel.disabled) ? (thumbModeSel.value || "both") : null;

    if (!shouldProduceVideo) {
      appendInstantLogToUI(
        `📝 Khởi chạy chế độ CHỈ VIẾT KỊCH BẢN + SEO + THUMBNAIL (Không Render Video) cho ${maIds.length} mã: ${maIds.join(", ")} (Tự động Retry 3 lần nếu lỗi)`,
        "SCRIPT",
        "INFO"
      );
    } else if (voiceOnlyMode) {
      appendInstantLogToUI(
        `🎙️ Khởi chạy chế độ VIẾT KỊCH BẢN + SEO + THUMBNAIL -> TẠO VOICE GPU LUÔN (Chưa Render MP4) cho ${maIds.length} mã: ${maIds.join(", ")}`,
        "VOICE",
        "INFO"
      );
    }

    try {
      const res = await fetch("/api/adas/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ma_ids: maIds,
          preferred_acc_id: accSel && accSel.value ? accSel.value : null,
          auto_produce_video: shouldProduceVideo,
          target_part_min: lenMode ? parseInt(lenMode.value, 10) || 13334 : 13334,
          video_settings: getCurrentVideoSettings(),
          ai_provider: chosenProvider,
          force_rewrite_script: !!forceRewriteScript,
          max_retries: 3,
          use_original_title: (window.currentAdasTitleMode || currentAdasTitleMode) === "original",
          voice_only: voiceOnlyMode,
          thumb_mode: activeThumbMode
        })
      });
      const data = await res.json();
      if (!res.ok) {
        alert(data.detail || "Không thể khởi chạy Agent!");
        return;
      }
      await loadSavedIdeas();
      await fetchSystemLogs();
    } catch (e) {
      alert("Lỗi khởi chạy dây chuyền Agent: " + e.message);
    }
  }

  let currentZoomScale = 1.0;
  let currentZoomKind = "main";

  function openMexicoImageZoomLightbox(kind = "main") {
    if (!currentProjectDetailData) return;
    const cards = Array.isArray(currentProjectDetailData.thumbnail_cards)
      ? currentProjectDetailData.thumbnail_cards
      : [];
    const targetCard = cards.find((c) => c.kind === kind && c.exists && c.data_url)
      || cards.find((c) => c.exists && c.data_url);
    if (!targetCard || !targetCard.data_url) {
      alert("Chưa có file ảnh để phóng to!");
      return;
    }
    currentZoomKind = targetCard.kind || kind;
    currentZoomScale = 1.0;

    const zoomModal = document.getElementById("mexico-image-zoom-modal");
    const zoomImg = document.getElementById("mexico-zoom-img");
    const zoomTitle = document.getElementById("mexico-zoom-title");
    const zoomMeta = document.getElementById("mexico-zoom-meta");
    if (!zoomModal || !zoomImg) return;

    zoomImg.src = targetCard.data_url;
    zoomImg.style.transform = `scale(${currentZoomScale})`;
    if (zoomTitle) {
      zoomTitle.innerText = `${targetCard.title || targetCard.filename} · ${currentProjectDetailData.ma_id || ""}`;
    }
    if (zoomMeta) {
      zoomMeta.innerText = `${Math.round(currentZoomScale * 100)}% • ${targetCard.meta || "1920×1080"}`;
    }
    markActive(document.querySelectorAll(".zoom-kind"), (b) => b.dataset.zoomKindBtn === currentZoomKind);
    zoomModal.classList.remove("hidden");
    zoomModal.style.display = "flex";
  }

  function updateMexicoZoomScale(newScale) {
    currentZoomScale = Math.max(0.5, Math.min(3.5, Number(newScale.toFixed(2))));
    const zoomImg = document.getElementById("mexico-zoom-img");
    const zoomMeta = document.getElementById("mexico-zoom-meta");
    if (zoomImg) {
      zoomImg.style.transform = `scale(${currentZoomScale})`;
    }
    if (zoomMeta && currentProjectDetailData) {
      const cards = Array.isArray(currentProjectDetailData.thumbnail_cards) ? currentProjectDetailData.thumbnail_cards : [];
      const card = cards.find((c) => c.kind === currentZoomKind) || {};
      zoomMeta.innerText = `${Math.round(currentZoomScale * 100)}% • ${card.meta || "1920×1080"}`;
    }
  }

  function renderModalThumbnailsGrid(data) {
    const gridEl = document.getElementById("adas-thumbnails-grid");
    if (!gridEl) return;
    const cards = Array.isArray(data && data.thumbnail_cards) ? data.thumbnail_cards : [];
    if (cards.length === 0) {
      gridEl.innerHTML = `<div class="ui-hint">Dự án này chưa có ảnh. Bấm Tạo lại ảnh.</div>`;
      return;
    }

    gridEl.innerHTML = cards.map((card) => {
      const ready = card.exists && card.data_url;
      return `
        <div class="dd-card">
          <div class="ui-label-row"><span>${escapeHtml(card.title)}</span><span class="ui-hint">${escapeHtml(card.meta || (ready ? "1920×1080" : "Chưa có"))}</span></div>
          ${ready
            ? `<button class="dd-shot" data-zoom-kind="${escapeHtml(card.kind)}" title="Bấm để phóng to" type="button"><img src="${escapeHtml(card.data_url)}" alt="${escapeHtml(card.filename)}" /></button>`
            : `<div class="dd-shot empty">Chưa tạo ${escapeHtml(card.filename)}</div>`}
          ${ready ? `<div class="ui-label-row">
            <span class="ui-hint ui-path" title="${escapeHtml(card.path)}">${escapeHtml(card.filename)}</span>
            <span class="set-line">
              <button type="button" class="btn-thumb-card-zoom ui-btn" data-zoom-kind="${escapeHtml(card.kind)}"><span class="material-symbols-outlined">zoom_in</span>Phóng to</button>
              <button type="button" class="btn-thumb-card-folder ui-btn" data-folder-path="${escapeHtml(card.path)}"><span class="material-symbols-outlined">folder_open</span>Mở thư mục</button>
            </span>
          </div>` : ""}
        </div>
      `;
    }).join("");

    gridEl.querySelectorAll("[data-zoom-kind]").forEach((el) => {
      el.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const k = el.getAttribute("data-zoom-kind") || "main";
        openMexicoImageZoomLightbox(k);
      });
    });

    gridEl.querySelectorAll(".btn-thumb-card-folder").forEach((btn) => {
      btn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const p = btn.getAttribute("data-folder-path") || "";
        const dir = p ? p.replace(/[\\/][^\\/]+$/, "") : (currentProjectDetailData.raw_project_dir || currentProjectDetailData.project_dir);
        if (dir) await openSystemFolder(dir);
      });
    });
  }

  async function openProjectDetailModal(maId, initialTab = "full_script") {
    try {
      const res = await fetch(`/api/adas/project/${encodeURIComponent(maId)}`);
      if (!res.ok) return;
      currentProjectDetailData = await res.json();

      const modal = document.getElementById("adas-detail-modal");
      const titleEl = document.getElementById("adas-detail-title") || document.getElementById("adas-detail-modal-title");
      if (titleEl) {
        titleEl.innerText = `Chi tiết dự án ${maId}`;
      }

      const badgeId = document.getElementById("adas-detail-badge-id");
      const badgeTitle = document.getElementById("adas-detail-badge-title");
      const badgeChars = document.getElementById("adas-detail-badge-chars");
      const badgeThumbs = document.getElementById("adas-detail-badge-thumbs");
      const footerPath = document.getElementById("adas-detail-footer-path");

      if (badgeId) badgeId.innerText = maId;
      if (badgeTitle) {
        const lockedT = currentProjectDetailData.locked_title
          || (currentProjectDetailData.idea && (currentProjectDetailData.idea.locked_title || currentProjectDetailData.idea.draft_title_ja))
          || `Dự Án Mexico #${maId}`;
        badgeTitle.innerText = lockedT;
        badgeTitle.title = lockedT;
      }
      if (badgeChars) {
        const cCount = Number(currentProjectDetailData.pure_char_count || 0);
        const wCount = Number(currentProjectDetailData.word_count || 0);
        badgeChars.innerText = `${cCount.toLocaleString("vi-VN")} ký tự, ${wCount.toLocaleString("vi-VN")} từ`;
      }
      if (badgeThumbs) {
        const cards = Array.isArray(currentProjectDetailData.thumbnail_cards) ? currentProjectDetailData.thumbnail_cards : [];
        const readyCnt = cards.filter((c) => c.exists).length;
        const totalCards = Math.max(1, cards.length || 1);
        const labelThumbs = (currentProjectDetailData.channel_key === "padre_mx" && currentProjectDetailData.thumb_mode === "green_only" && totalCards === 1)
          ? `${readyCnt}/1 ảnh nền xanh`
          : (totalCards === 1 ? `${readyCnt}/1 ảnh` : `${readyCnt}/2 ảnh`);
        badgeThumbs.innerText = labelThumbs;
      }
      if (footerPath) {
        footerPath.innerText = currentProjectDetailData.raw_project_dir || currentProjectDetailData.project_dir || "";
      }

      renderModalThumbnailsGrid(currentProjectDetailData);
      switchDetailModalTab(initialTab);
      if (modal) {
        modal.classList.remove("hidden");
        modal.style.display = "flex";
      }
    } catch (e) {
      alert("Không thể đọc chi tiết dự án Mexico: " + e.message);
    }
  }

  function switchDetailModalTab(tabKey) {
    if (!currentProjectDetailData) return;
    const txtArea = document.getElementById("adas-detail-textarea");
    const thumbsView = document.getElementById("adas-detail-thumbnails-view");
    const stageBar = document.getElementById("adas-script-subfilter-bar");

    document.querySelectorAll(".adas-view-tab").forEach((b) => {
      const on = b.dataset.tab === tabKey;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });

    if (thumbsView) {
      if (tabKey === "thumbnails") {
        thumbsView.classList.remove("hidden");
        thumbsView.style.display = "flex";
      } else {
        thumbsView.classList.add("hidden");
        thumbsView.style.display = "none";
      }
    }

    if (stageBar) {
      stageBar.style.display = (tabKey === "full_script") ? "flex" : "none";
    }

    let content = "";
    if (tabKey === "full_script") {
      content = currentProjectDetailData.full_script
        || currentProjectDetailData.script_clean
        || [currentProjectDetailData.part_a, currentProjectDetailData.part_b, currentProjectDetailData.part_c].filter(Boolean).join("\n\n")
        || "(Chưa có kịch bản hoàn chỉnh cho dự án Mexico này)";
      const stageInfoEl = document.getElementById("adas-script-stage-char-info");
      if (stageInfoEl) {
        const lenA = (currentProjectDetailData.part_a || "").replace(/\s+/g, "").length;
        const lenB = (currentProjectDetailData.part_b || "").replace(/\s+/g, "").length;
        const lenC = (currentProjectDetailData.part_c || "").replace(/\s+/g, "").length;
        stageInfoEl.innerText = `Phần 1–2: ${lenA.toLocaleString("vi-VN")} · 3–5: ${lenB.toLocaleString("vi-VN")} · 6–7: ${lenC.toLocaleString("vi-VN")} ký tự`;
      }
      if (txtArea) txtArea.rows = 15;
    } else if (tabKey === "seo_pack") {
      content = currentProjectDetailData.seo_pack
        || currentProjectDetailData.step2_output
        || "(Chưa có gói SEO YouTube es-MX cho dự án này)";
      if (txtArea) txtArea.rows = 15;
    } else if (tabKey === "thumbnails") {
      const cards = Array.isArray(currentProjectDetailData.thumbnail_cards) ? currentProjectDetailData.thumbnail_cards : [];
      const lines = cards.map((c, idx) => `${idx + 1}. ${c.title}: ${c.path || "(Chưa tạo)"} (${c.meta || ""})`);
      content = "Đường dẫn file ảnh:\n" + lines.join("\n");
      if (txtArea) txtArea.rows = 3;
    } else if (tabKey === "outline") {
      content = currentProjectDetailData.outline
        || [currentProjectDetailData.step2_output, currentProjectDetailData.step3_output].filter(Boolean).join("\n\n")
        || "(Chưa có Giàn ý 7 Phần & Tiêu đề cho dự án này)";
      if (txtArea) txtArea.rows = 15;
    } else if (tabKey === "audit_report") {
      content = currentProjectDetailData.audit_report
        || currentProjectDetailData.step5_output
        || "(Chưa có Báo cáo kiểm định QA cho dự án này)";
      if (txtArea) txtArea.rows = 15;
    } else if (tabKey === "step2_prompt") {
      content = currentProjectDetailData.step2_prompt
        || "(Chưa có Lệnh khởi tạo cho dự án này)";
      if (txtArea) txtArea.rows = 15;
    } else {
      content = currentProjectDetailData[tabKey] || "";
    }

    if (txtArea) txtArea.value = content;
  }

  function setupChatGPTAndADASSystem() {
    // 0. Lưu & khôi phục lựa chọn Bộ Máy AI (ChatGPT Web / Gemini Web / Kết Hợp Hybrid)
    const aiProvSel = document.getElementById("adas-ai-provider-select");
    if (aiProvSel) {
      let savedProv = localStorage.getItem("adas_ai_provider");
      if (savedProv === "gemini_4_pro") savedProv = "gemini_web";
      if (savedProv && ["chatgpt_web", "gemini_web", "hybrid_gemini_chatgpt"].includes(savedProv)) {
        aiProvSel.value = savedProv;
      }
      syncProviderAccountSelectOptions(aiProvSel.value);
      aiProvSel.addEventListener("change", () => {
        const v = aiProvSel.value || "chatgpt_web";
        localStorage.setItem("adas_ai_provider", v);
        syncProviderAccountSelectOptions(v);
        if (v === "gemini_web" || v === "hybrid_gemini_chatgpt") {
          switchHeaderAiToolbar("gemini", true);
        } else {
          switchHeaderAiToolbar("chatgpt", true);
        }
        appendInstantLogToUI(
          `🧠 Đã chọn Bộ máy AI: ${aiProvSel.options[aiProvSel.selectedIndex].text}`,
          "SCRIPT",
          "INFO"
        );
      });
    }

    // 0a. Nút chuyển nhanh thanh Header ChatGPT ↔ Gemini
    const swGptBtn = document.getElementById("btn-toolbar-switch-chatgpt");
    const swGemBtn = document.getElementById("btn-toolbar-switch-gemini");
    if (swGptBtn) swGptBtn.addEventListener("click", () => switchHeaderAiToolbar("chatgpt", true));
    if (swGemBtn) swGemBtn.addEventListener("click", () => switchHeaderAiToolbar("gemini", true));
    switchHeaderAiToolbar(activeHeaderAiToolbar, false);

    // 0b. Lưu & đồng bộ Chế Độ Chạy (4 Chế Độ: Chỉ Viết KB+Thumb+SEO / Viết + Tạo Voice GPU [Chưa Render] / Viết + Render Song Song / Chỉ Tạo Voice & Render MP4)
    const outputModeSel = document.getElementById("adas-output-mode-select");
    const autoVidChk = document.getElementById("adas-auto-video");
    const syncOutputModeActionLabels = (modeVal) => {
      const m = modeVal || "full_video";
      const runMainTxt = document.getElementById("text-adas-save-and-run");
      const runMainIcon = document.getElementById("icon-adas-save-and-run");
      const runAllTxt = document.getElementById("text-adas-run-all");
      if (runMainTxt && runMainIcon) {
        if (m === "script_seo_thumb_voice_only") {
          runMainIcon.innerText = "graphic_eq";
          runMainTxt.innerText = "Lưu và chạy đến khi có giọng";
        } else if (m === "script_seo_thumb_only") {
          runMainIcon.innerText = "edit_note";
          runMainTxt.innerText = "Lưu và viết kịch bản, ảnh";
        } else if (m === "render_ready_only") {
          runMainIcon.innerText = "movie";
          runMainTxt.innerText = "Tạo giọng và render";
        } else {
          runMainIcon.innerText = "play_arrow";
          runMainTxt.innerText = "Lưu và chạy đến khi có video";
        }
      }
      if (runAllTxt) {
        if (m === "script_seo_thumb_voice_only") {
          runAllTxt.innerText = "5 tài khoản: kịch bản và giọng";
        } else if (m === "script_seo_thumb_only") {
          runAllTxt.innerText = "5 tài khoản: chỉ kịch bản";
        } else if (m === "render_ready_only") {
          runAllTxt.innerText = "5 tài khoản: giọng và video";
        } else {
          runAllTxt.innerText = "Chạy đa luồng 5 tài khoản";
        }
      }
    };
    if (outputModeSel) {
      const savedOutMode = localStorage.getItem("adas_output_mode");
      if (savedOutMode && ["full_video", "script_seo_thumb_only", "script_seo_thumb_voice_only", "render_ready_only"].includes(savedOutMode)) {
        outputModeSel.value = savedOutMode;
        if (autoVidChk) {
          autoVidChk.checked = (savedOutMode !== "script_seo_thumb_only");
        }
      }
      syncOutputModeActionLabels(outputModeSel.value);
      outputModeSel.addEventListener("change", () => {
        const modeVal = outputModeSel.value;
        localStorage.setItem("adas_output_mode", modeVal);
        if (autoVidChk) {
          autoVidChk.checked = (modeVal !== "script_seo_thumb_only");
        }
        syncOutputModeActionLabels(modeVal);
        if (Array.isArray(lastSavedIdeasCache) && lastSavedIdeasCache.length > 0) {
          renderSavedIdeasList(lastSavedIdeasCache);
        }
        const logMsg = modeVal === "script_seo_thumb_only"
          ? "📝 Đã chọn Chế độ 1: CHỈ VIẾT KỊCH BẢN + THUMBNAIL + SEO (Chưa Tạo Voice / Video)"
          : (modeVal === "script_seo_thumb_voice_only"
            ? "🎙️ Đã chọn Chế độ 2: VIẾT KỊCH BẢN + THUMBNAIL + SEO -> TẠO VOICE GPU LUÔN (Chưa Render MP4)"
            : (modeVal === "render_ready_only"
              ? "🎬 Đã chọn Chế độ 4: CHỈ TẠO VOICE & RENDER CÁC KỊCH BẢN ĐÃ XONG (Không mở AI viết lại)"
              : "🚀 Đã chọn Chế độ 3: VIẾT KỊCH BẢN + THUMBNAIL + SEO & RENDER VIDEO LUÔN (Song song)"));
        appendInstantLogToUI(logMsg, "SCRIPT", "INFO");
      });
    }
    if (autoVidChk && outputModeSel) {
      autoVidChk.addEventListener("change", () => {
        outputModeSel.value = autoVidChk.checked ? "full_video" : "script_seo_thumb_only";
        localStorage.setItem("adas_output_mode", outputModeSel.value);
        syncOutputModeActionLabels(outputModeSel.value);
      });
    }

    // 0c. Lưu & đồng bộ Chế Độ Tạo Ảnh Thumbnail (both: 2 ảnh | green_only: chỉ 1 ảnh nền xanh cho Mexico)
    const thumbModeSel = document.getElementById("adas-thumb-mode-select");
    if (thumbModeSel) {
      const savedThumbMode = localStorage.getItem("adas_thumb_mode");
      if (savedThumbMode && ["both", "green_only"].includes(savedThumbMode)) {
        thumbModeSel.value = savedThumbMode;
      }
      thumbModeSel.addEventListener("change", () => {
        const tmVal = thumbModeSel.value === "green_only" ? "green_only" : "both";
        localStorage.setItem("adas_thumb_mode", tmVal);
        appendInstantLogToUI(
          tmVal === "green_only"
            ? "🟩 Đã chọn Chế độ Thumbnail: CHỈ TẠO 1 ẢNH NỀN XANH 9:16 (Dùng gắn nhân vật vào video)"
            : "🖼 Đã chọn Chế độ Thumbnail: TẠO ĐỦ 2 ẢNH (Thumbnail Chính 16:9 + Nền Xanh 9:16)",
          "SCRIPT",
          "INFO"
        );
      });
    }

    // 1. Nút mở từng tài khoản Chrome ChatGPT (Acc #1 .. Acc #5)
    document.querySelectorAll(".chatgpt-acc-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const accId = btn.dataset.acc || "acc_1";
        const origHtml = btn.innerHTML;
        btn.innerText = "Đang mở…";
        try {
          const res = await fetch("/api/chatgpt/open_browser", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ acc_id: accId })
          });
          if (!(await checkBrowserOpened(res, "ChatGPT"))) btn.innerHTML = origHtml;
          setTimeout(() => refreshChatGPTAccountsBar(true), 1200);
        } catch (e) {
          btn.innerHTML = origHtml;
        }
      });
    });

    // 1a. Nút Thêm Acc (tự động mở slot tiếp theo chưa đăng nhập trong tối đa 5 Acc để user đăng nhập)
    const addAccBtn = document.getElementById("btn-chatgpt-add-acc");
    if (addAccBtn) {
      addAccBtn.addEventListener("click", async () => {
        const origHtml = addAccBtn.innerHTML;
        addAccBtn.innerText = "Đang kiểm tra…";
        try {
          const stRes = await fetch("/api/chatgpt/status?force=true");
          const stData = await stRes.json();
          const accs = (stData && stData.accounts) || {};
          const nextAcc = ["acc_1", "acc_2", "acc_3", "acc_4", "acc_5"].find(
            (aid) => !(accs[aid] && (accs[aid].saved_logged_in || accs[aid].logged_in))
          );
          if (!nextAcc) {
            alert("✅ Bạn đã đăng nhập và lưu đủ tối đa 5/5 tài khoản ChatGPT (Acc #1 -> Acc #5)!");
            await refreshChatGPTAccountsBar(true);
            return;
          }
          const idxNum = nextAcc.replace("acc_", "");
          addAccBtn.innerText = `Đang mở ChatGPT ${idxNum}…`;
          appendInstantLogToUI(
            `➕ Đang mở trình duyệt Chrome cho Acc #${idxNum} (Cổng ${9231 + parseInt(idxNum, 10)}) để bạn đăng nhập ChatGPT — Đăng nhập xong hệ thống sẽ tự động lưu lại!`,
            "CHROME",
            "INFO"
          );
          const res = await fetch("/api/chatgpt/open_browser", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ acc_id: nextAcc })
          });
          if (!(await checkBrowserOpened(res, "ChatGPT"))) addAccBtn.innerHTML = origHtml;
          setTimeout(() => refreshChatGPTAccountsBar(true), 1200);
        } catch (e) {
          addAccBtn.innerHTML = origHtml;
        }
      });
    }

    // 1a-2. Nút Tắt Chrome (Tắt theo thanh hãng đang chọn: ChatGPT hoặc Gemini, giữ nguyên trạng thái đã lưu)
    const closeAllChromeBtn = document.getElementById("btn-chatgpt-close-all");
    if (closeAllChromeBtn) {
      closeAllChromeBtn.addEventListener("click", async () => {
        const isGem = activeHeaderAiToolbar === "gemini";
        const origHtml = closeAllChromeBtn.innerHTML;
        closeAllChromeBtn.innerText = "Đang tắt…";
        try {
          const endpoint = isGem ? "/api/gemini/close_browsers" : "/api/chatgpt/close_browsers";
          const res = await fetch(endpoint, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ only_if_idle: false })
          });
          const data = await res.json().catch(() => ({}));
          appendInstantLogToUI(
            `🛑 Đã tắt ${data.closed_count || 0} cửa sổ trình duyệt Chrome ${isGem ? "Gemini" : "ChatGPT"} (Các tài khoản đã đăng nhập vẫn được lưu giữ 100%)!`,
            "CHROME",
            "INFO"
          );
          if (isGem) await refreshGeminiAccountsBar(true);
          else await refreshChatGPTAccountsBar(true);
        } catch (e) {
          closeAllChromeBtn.innerHTML = origHtml;
        }
      });
    }

    // 1b. Nút mở từng tài khoản Chrome Google Gemini Web độc lập (Gemini #1..#5: Port 9242..9246)
    document.querySelectorAll(".gemini-acc-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const accId = btn.dataset.acc || "gemini_1";
        const idx = parseInt(accId.replace("gemini_", ""), 10) || 1;
        const port = 9241 + idx;
        const origHtml = btn.innerHTML;
        btn.innerText = "Đang mở…";
        try {
          const res = await fetch("/api/gemini/open_browser", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ acc_id: accId })
          });
          if (await checkBrowserOpened(res, "Gemini")) {
            appendInstantLogToUI(
              `✨ Đã mở Google Gemini Web (https://gemini.google.com/app) trên Cổng riêng ${port} (GEMINI_PROFILE_${idx}) — Đăng nhập Google xong hệ thống sẽ tự lưu lại!`,
              "CHROME",
              "INFO"
            );
          } else {
            btn.innerHTML = origHtml;
          }
          setTimeout(() => refreshGeminiAccountsBar(true), 1200);
        } catch (e) {
          btn.innerHTML = origHtml;
        }
      });
    });

    // 1b-2. Nút Thêm Gem (mở nhanh slot Gemini tiếp theo chưa đăng nhập trong 5 nick)
    const addGemBtn = document.getElementById("btn-gemini-add-acc");
    if (addGemBtn) {
      addGemBtn.addEventListener("click", async () => {
        const origHtml = addGemBtn.innerHTML;
        addGemBtn.innerText = "Đang kiểm tra…";
        try {
          const stRes = await fetch("/api/gemini/status?force=true");
          const stData = await stRes.json();
          const accs = (stData && stData.accounts) || {};
          const nextGem = ["gemini_1", "gemini_2", "gemini_3", "gemini_4", "gemini_5"].find(
            (aid) => !(accs[aid] && (accs[aid].saved_logged_in || accs[aid].logged_in))
          );
          if (!nextGem) {
            alert("✅ Bạn đã đăng nhập và lưu đủ tối đa 5/5 tài khoản Gemini Web (Gemini #1 -> Gemini #5)!");
            await refreshGeminiAccountsBar(true);
            return;
          }
          const idxNum = nextGem.replace("gemini_", "");
          addGemBtn.innerText = `Đang mở Gemini ${idxNum}…`;
          appendInstantLogToUI(
            `➕ Đang mở trình duyệt Chrome cho Gemini #${idxNum} (Cổng ${9241 + parseInt(idxNum, 10)}) để bạn đăng nhập tài khoản Google Gemini!`,
            "CHROME",
            "INFO"
          );
          const res = await fetch("/api/gemini/open_browser", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ acc_id: nextGem })
          });
          if (!(await checkBrowserOpened(res, "Gemini"))) addGemBtn.innerHTML = origHtml;
          setTimeout(() => refreshGeminiAccountsBar(true), 1200);
        } catch (e) {
          addGemBtn.innerHTML = origHtml;
        }
      });
    }

    // 2. Nút Ẩn/Hiện cửa sổ Chrome (-3200, -3200) theo hãng đang chọn trên thanh Header
    const visBtn = document.getElementById("btn-chatgpt-toggle-vis");
    if (visBtn) {
      visBtn.addEventListener("click", async () => {
        const isGem = activeHeaderAiToolbar === "gemini";
        const currentlyVisible = visBtn.dataset.visible === "true";
        const targetVisible = !currentlyVisible;
        await fetch(isGem ? "/api/gemini/visibility" : "/api/chatgpt/visibility", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ visible: targetVisible, acc_id: null })
        });
        if (isGem) await refreshGeminiAccountsBar(true);
        else await refreshChatGPTAccountsBar(true);
      });
    }

    // 3. Nút Dọn Tab Đã Xong theo hãng đang chọn
    const sweepBtn = document.getElementById("btn-chatgpt-sweep-tabs");
    if (sweepBtn) {
      sweepBtn.addEventListener("click", async () => {
        const isGem = activeHeaderAiToolbar === "gemini";
        const orig = sweepBtn.innerHTML;
        sweepBtn.innerText = "Đang dọn…";
        try {
          const res = await fetch(isGem ? "/api/gemini/sweep_tabs" : "/api/chatgpt/sweep_tabs", { method: "POST" });
          const data = await res.json();
          sweepBtn.innerText = `Đã dọn ${data.closed_tabs || 0} tab`;
          setTimeout(() => { sweepBtn.innerHTML = orig; }, 2200);
          if (isGem) await refreshGeminiAccountsBar(true);
          else await refreshChatGPTAccountsBar(true);
        } catch (e) {
          sweepBtn.innerHTML = orig;
        }
      });
    }

    // 4. Nút Điền Mẫu Tiêu Đề (Mỗi tiêu đề 1 dòng — Tự động bỏ qua Mã và đánh STT 1, 2, 3...)
    const sampleTextMexico = [
      "Mi yerno me pidió ciento veinte mil euros sin saber que yo ya lo había visto todo",
      "Mi hijo y mi nuera me echaron de la casa que construí ladrillo por ladrillo; al día siguiente el notario leyó la cláusula de donación revocable",
      "Mis tres hijos cambiaron las cerraduras de mi rancho pensando que ya no valía nada, pero el juez abrió el fideicomiso"
    ].join("\n");
    const sampleTextHomeless = [
      "Everyone Laughed When an Old Homeless Man Bought the Abandoned Victorian House Until They Opened the Basement Safe",
      "My Son Threw Me Out on a Freezing Night Thinking I Was Broke, Until the County Clerk Read the Original Property Deed",
      "She Let a Shivering Homeless Veteran Sleep on Her Porch; The Next Morning Lawyers Arrived With a Sealed Estate Trust"
    ].join("\n");
    const sampleTextMafia = [
      "The Ruthless Mafia Boss Fired the Quiet Maid for Dropping a Teacup Until He Saw the Scar on Her Wrist",
      "Everyone Mocked the Deaf Hotel Cleaner Until the Don Knelt in the Lobby and Called Her His Wife",
      "A Feared Crime Lord Found His Newborn Left in the Rain With the Quiet Waitress Nobody Dared to Touch"
    ].join("\n");

    const rawInputEl = document.getElementById("adas-raw-input");
    const detectedBadgeEl = document.getElementById("adas-detected-count-badge");

    const fieldLinePrefixRe = /^(?:(?:\d{1,2}[\.\)\-:]|\-|•|\*)\s*)?(?:vi|vn|dịch\s*ý|tóm\s*tắt|premise|nội\s*dung|keyword|keywords|từ\s*khóa|evidence|proof|vật\s*chứng|bằng\s*chứng|reveal|reveals|ba\s*lớp\s*tiết\s*lộ|3\s*lớp\s*tiết\s*lộ|lớp\s*tiết\s*lộ|tiết\s*lộ|capacity|longform|đánh\s*giá|quan\s*hệ|nhân\s*vật|relation|relationship|trụ\s*cột|nhóm\s*chủ\s*đề|chủ\s*đề|không\s*gian|bối\s*cảnh|setting|xung\s*đột|conflict|câu\s*hỏi|payoff|hệ\s*quả|mức\s*ưu\s*tiên|ưu\s*tiên|priority|trạng\s*thái|status|mã\s*cơ\s*chế|cơ\s*chế|căn\s*cứ|lưu\s*ý|quy\s*tắc|góc\s*thumbnail|nguồn\s*gốc|research_source)\s*[:：]/i;
    const titleLabelStartRe = /^(?:(?:\d+[\.\)\-:]|\-|•|\*|#+\s*)\s*)?(?:tiêu\s*đề\s*nhật\s*nháp|tiêu\s*đề\s*nháp|tiêu\s*đề|04\.\s*tiêu\s*đề|title|current_final_title|locked_title)\s*[:：]/i;

    function cleanSingleTitleLine(rawLine) {
      let ln = (rawLine || "").trim();
      if (!ln || /^[-=*#]{3,}$/.test(ln)) return "";
      if (fieldLinePrefixRe.test(ln)) return "";
      if (titleLabelStartRe.test(ln)) {
        ln = ln.replace(titleLabelStartRe, "").trim();
      }
      if (ln.includes("\t")) {
        const parts = ln.split("\t").map(p => p.trim()).filter(Boolean);
        ln = parts.length >= 2 ? parts.slice(1).join(" ").trim() : (parts[0] || "");
      }
      ln = ln.replace(/^(?:(?:#|\*|\-|\•)\s*)?(?:[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+|(?:P|ID|IDEA_?|PMX_?|M|T|STT)\s*\d{1,5}|\d{1,5})\s*(?:[\.\)\-—–:：\|]+|\s{2,})\s*/i, "").trim();
      ln = ln.replace(/^["'“”‘’«»]+|["'“”‘’«»]+$/g, "").trim();
      return ln;
    }

    function sanitizePastedTitlesText(text) {
      const lines = (text || "").split(/\r?\n/);
      const cleanedLines = [];
      for (const line of lines) {
        const cleaned = cleanSingleTitleLine(line);
        if (cleaned) {
          cleanedLines.push(cleaned);
        }
      }
      return cleanedLines.join("\n");
    }

    function handleTitlePasteClean(e) {
      const clip = (e.clipboardData || window.clipboardData)?.getData("text") || "";
      if (!clip) return;
      e.preventDefault();
      const cleanedText = sanitizePastedTitlesText(clip);
      if (!rawInputEl) return;
      const start = rawInputEl.selectionStart || 0;
      const end = rawInputEl.selectionEnd || 0;
      const before = rawInputEl.value.slice(0, start);
      const after = rawInputEl.value.slice(end);
      const prefixNewline = (before && !before.endsWith("\n")) ? "\n" : "";
      const suffixNewline = (after && !after.startsWith("\n")) ? "\n" : "";
      rawInputEl.value = `${before}${prefixNewline}${cleanedText}${suffixNewline}${after}`.replace(/^\n+/, "");
      refreshDetectedCountBadge();
    }

    function countDetectedIdeasInText(text) {
      const t = (text || "").trim();
      if (!t) return 0;
      const lines = t.split(/\r?\n/).map(l => cleanSingleTitleLine(l)).filter(Boolean);
      return lines.length;
    }

    function refreshDetectedCountBadge() {
      if (!rawInputEl || !detectedBadgeEl) return;
      const c = countDetectedIdeasInText(rawInputEl.value);
      detectedBadgeEl.innerText = `${c} tiêu đề`;
    }

    if (rawInputEl) {
      rawInputEl.addEventListener("input", () => {
        refreshDetectedCountBadge();
      });
      rawInputEl.addEventListener("paste", handleTitlePasteClean);
      refreshDetectedCountBadge();
    }

    const fillSampleBtn = document.getElementById("btn-adas-fill-sample");
    if (fillSampleBtn && rawInputEl) {
      fillSampleBtn.addEventListener("click", () => {
        const curCk = (window.currentActiveChannelKey || "padre_mx");
        rawInputEl.value = curCk === "mafia" ? sampleTextMafia : (curCk === "homeless" ? sampleTextHomeless : sampleTextMexico);
        refreshDetectedCountBadge();
        appendInstantLogToUI(
          curCk === "mafia"
            ? "📋 Đã điền 3 tiêu đề mẫu Key MAFIA US (en-US)."
            : curCk === "homeless"
            ? "📋 Đã điền 3 tiêu đề mẫu Key HOMELESS US (en-US)."
            : "📋 Đã điền 3 tiêu đề mẫu Key MEXICO ÔNG GIÀ (es-MX).",
          "SCRIPT",
          "INFO"
        );
      });
    }

    // 4a. Khi đang ẩn Homeless/Mafia (Render Only cho Key Ông Già Mexico), khóa UI mặc định về `padre_mx`
    const _hmBtn = document.getElementById("btn-channel-key-homeless");
    const _onlyMexicoUi = Boolean(_hmBtn && (_hmBtn.classList.contains("hidden") || _hmBtn.style.display === "none"));
    window.currentActiveChannelKey = _onlyMexicoUi ? "padre_mx" : (localStorage.getItem("adas_active_channel_key") || "padre_mx");
    window.selectAdasChannelKey = async function(ck, userClicked = false) {
      const rawCk = String(ck || "").toLowerCase();
      const normCk = _onlyMexicoUi ? "padre_mx" : (rawCk.includes("mafia") ? "mafia" : (rawCk.includes("homeless") ? "homeless" : "padre_mx"));
      window.currentActiveChannelKey = normCk;
      try { localStorage.setItem("adas_active_channel_key", normCk); } catch (e) {}
      const statusLbl = document.getElementById("adas-active-key-status-label");
      if (statusLbl) {
        statusLbl.innerText = normCk === "padre_mx"
          ? "Tiếng Tây Ban Nha, có ảnh nhân vật nền xanh"
          : "Tiếng Anh, không dùng ảnh nhân vật";
      }
      document.querySelectorAll(".adas-channel-key-card").forEach((card) => {
        const isAct = card.getAttribute("data-channel-key") === normCk;
        card.classList.toggle("active", isAct);
        card.setAttribute("aria-pressed", isAct ? "true" : "false");
      });
      if (rawInputEl) {
        rawInputEl.placeholder = normCk === "mafia"
          ? "The Ruthless Mafia Boss Fired the Quiet Maid for Dropping a Teacup Until He Saw the Scar on Her Wrist\nEveryone Mocked the Deaf Hotel Cleaner Until the Don Knelt in the Lobby and Called Her His Wife"
          : normCk === "homeless"
          ? "Everyone Laughed When an Old Homeless Man Bought the Abandoned Victorian House Until They Opened the Basement Safe\nMy Son Threw Me Out on a Freezing Night Thinking I Was Broke, Until the County Clerk Read the Original Property Deed"
          : "Mi yerno me pidió ciento veinte mil euros sin saber que yo ya lo había visto todo\nMi hijo y mi nuera me echaron de la casa que construí ladrillo por ladrillo; al día siguiente el notario leyó la cláusula de donación revocable";
      }
      if (typeof window.refreshMachineCodePreview === "function") {
        window.refreshMachineCodePreview();
      }
      const tmSel = document.getElementById("adas-thumb-mode-select");
      const tmNote = document.getElementById("adas-thumb-mode-note");
      if (tmSel) {
        if (normCk === "padre_mx") {
          tmSel.disabled = false;
          tmSel.style.opacity = "1";
          const savedTm = localStorage.getItem("adas_thumb_mode");
          if (savedTm && ["both", "green_only"].includes(savedTm)) tmSel.value = savedTm;
          if (tmNote) tmNote.innerText = "Ảnh nền xanh dùng để ghép nhân vật vào video";
        } else {
          tmSel.value = "both";
          tmSel.disabled = true;
          tmSel.style.opacity = "0.6";
          if (tmNote) tmNote.innerText = "Kênh này chỉ tạo một ảnh 16:9";
        }
      }
      if (userClicked) {
        try {
          const res = await fetch("/api/license/switch-key", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ channel_key: normCk })
          });
          if (res.ok) {
            const data = await res.json();
            if (typeof window.switchPreviewChannelKey === "function") {
              window.switchPreviewChannelKey(normCk);
            }
            if (data.voice_status && Array.isArray(data.voice_status.presets)) {
              voicePresetsCache = data.voice_status.presets;
            }
            const nextVoiceId = data.voice_status?.config?.selected_preset_id || "";
            if (voicePresetsCache.length > 0) {
              populateVoicePresetSelects(voicePresetsCache, nextVoiceId);
            } else if (nextVoiceId) {
              setSelectValueSafe(document.getElementById("voice-preset-select"), nextVoiceId);
              setSelectValueSafe(document.getElementById("adas-voice-select"), nextVoiceId);
            }
            appendInstantLogToUI(
              normCk === "mafia"
                ? "🕴️ Đã chuyển sang Key MAFIA US (5 Skills Mafia V2.0 • Voice Clone `mafia` • Preview riêng không dùng Ảnh Green KB)."
                : normCk === "homeless"
                ? "🏚️ Đã chuyển sang Key HOMELESS US (5 Skills Homeless V3.0 • Voice Clone `homeless` • Preview riêng không dùng Ảnh Green KB)."
                : "🇲🇽 Đã chuyển sang Key MEXICO ÔNG GIÀ (5 Skills Padre MX • Voice Clone Mexico • Preview 80/20 có Ảnh Green KB).",
              "SYSTEM",
              "INFO"
            );
          }
        } catch (e) {}
      }
    };
    document.querySelectorAll(".adas-channel-key-card").forEach((card) => {
      card.addEventListener("click", () => {
        const ck = card.getAttribute("data-channel-key") || "padre_mx";
        window.selectAdasChannelKey(ck, true);
      });
    });
    window.selectAdasChannelKey(window.currentActiveChannelKey, false);

    const deleteAllBtn = document.getElementById("btn-adas-delete-all");
    if (deleteAllBtn) {
      deleteAllBtn.addEventListener("click", async () => {
        if (!lastSavedIdeasCache || lastSavedIdeasCache.length === 0) {
          alert("Kho dự án hiện đang trống!");
          return;
        }
        const delDiskChk = document.getElementById("chk-adas-delete-recycle");
        const deleteFromDisk = Boolean(delDiskChk && delDiskChk.checked);
        const msgAll = deleteFromDisk
          ? `Bạn có chắc chắn muốn XÓA TẤT CẢ (${lastSavedIdeasCache.length} mã) khỏi App VÀ đưa các folder NỘI BỘ vào Thùng Rác Windows không?\n\n🛡️ Mọi thư mục liên kết ngoài / LAN / Cloud Sync / Symlink sẽ TỰ ĐỘNG ĐƯỢC KHÓA BẢO VỆ (không bị xóa).`
          : `Bạn có chắc chắn muốn GỠ TẤT CẢ (${lastSavedIdeasCache.length} mã) khỏi danh sách hiển thị trên App không?\n\n✅ Toàn bộ thư mục & file dự án trên ổ đĩa (cũng như máy/thư mục liên kết) sẽ được GIỮ NGUYÊN 100%!`;
        if (!confirm(msgAll)) {
          return;
        }
        deleteAllBtn.disabled = true;
        appendInstantLogToUI(
          deleteFromDisk
            ? `♻️ Đang gỡ ${lastSavedIdeasCache.length} mã khỏi App & chuyển folder nội bộ vào Thùng Rác...`
            : `📋 Đang gỡ toàn bộ ${lastSavedIdeasCache.length} mã khỏi danh sách App (giữ nguyên 100% folder/file trên đĩa)...`,
          "SCRIPT",
          "WARN"
        );
        try {
          const res = await fetch("/api/adas/ideas/delete-all", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ delete_from_disk: deleteFromDisk })
          });
          if (res.ok) {
            const data = await res.json();
            const ds = data.delete_summary || {};
            if (ds.protected_link_skipped_count > 0) {
              alert(
                `🛡️ ĐÃ KHÓA BẢO VỆ THƯ MỤC LIÊN KẾT!\n\n` +
                `• Đã gỡ danh sách trên App nhưng GIỮ NGUYÊN 100% (${ds.protected_link_skipped_count}) thư mục liên kết ngoài / LAN / Cloud Sync / Symlink trên ổ đĩa.`
              );
            }
            renderSavedIdeasList(data.ideas || []);
          }
        } catch (e) {
          alert("Lỗi khi xóa tất cả: " + e.message);
        } finally {
          deleteAllBtn.disabled = false;
        }
      });
    }

    // 4b. Khởi tạo 2 nút chọn Chế Độ Xử Lý Tiêu Đề (1. Chạy Như Cũ Qua Skill 01 | 2. Dùng Tiêu Đề Gốc Vào Thẳng Skill 02)
    applyAdasTitleModeUI(window.currentAdasTitleMode || currentAdasTitleMode, false);
    document.querySelectorAll(".adas-title-mode-card").forEach((card) => {
      card.addEventListener("click", () => {
        const m = card.getAttribute("data-title-mode") || "rewrite";
        currentAdasTitleMode = m === "original" ? "original" : "rewrite";
        window.currentAdasTitleMode = currentAdasTitleMode;
        appendInstantLogToUI(
          m === "original"
            ? "📌 Đã chọn chế độ: DÙNG TIÊU ĐỀ GỐC (Bỏ qua Skill 01 • Giữ nguyên tiêu đề gốc tạo thẳng Giàn ý 7 Phần ở Skill 02)."
            : "🔄 Đã chọn chế độ: CHẠY NHƯ CŨ (Dùng Skill 01 viết lại 5 tiêu đề mới & chọn LOCKED_TITLE trước khi lập Giàn ý).",
          "SCRIPT",
          "INFO"
        );
      });
    });

    // 4c. Quản lý Mã Máy riêng cho từng máy (VD: MAY1_MXC_001, MAY1_HL_002, MAY1_MF_003)
    let machineCodeNextSeq = 1;
    const mcInputEl = document.getElementById("adas-machine-code-input");
    const mcSaveBtnEl = document.getElementById("btn-save-machine-code");
    const mcPreviewEl = document.getElementById("adas-machine-code-preview-label");

    function normalizeMachineCodeClient(rawVal) {
      let s = String(rawVal || "").trim().toUpperCase().replace(/[^A-Z0-9\-]/g, "");
      s = s.replace(/-{2,}/g, "-").replace(/^-+|-+$/g, "").slice(0, 20);
      return s || "MAY1";
    }

    function getKeyTagClient(ck) {
      const low = String(ck || "").toLowerCase();
      if (low.includes("mafia")) return "MF";
      if (low.includes("homeless")) return "HL";
      return "MXC";
    }

    window.refreshMachineCodePreview = () => {
      if (!mcPreviewEl) return;
      const mc = normalizeMachineCodeClient(mcInputEl ? mcInputEl.value : "MAY1");
      const tag = getKeyTagClient(window.currentActiveChannelKey || "padre_mx");
      const seqStr = String(Math.max(1, machineCodeNextSeq || 1)).padStart(3, "0");
      mcPreviewEl.innerText = `Mã tiếp theo: ${mc}_${tag}_${seqStr}`;
    };

    window.loadMachineCodeConfig = async () => {
      try {
        const res = await fetch("/api/adas/machine-code");
        if (res.ok) {
          const d = await res.json();
          if (d && d.machine_code && mcInputEl && document.activeElement !== mcInputEl) {
            mcInputEl.value = d.machine_code;
          }
          if (d && d.next_seq) {
            machineCodeNextSeq = parseInt(d.next_seq, 10) || 1;
          }
          window.refreshMachineCodePreview();
        }
      } catch (e) {}
    };

    if (mcInputEl) {
      mcInputEl.addEventListener("input", () => {
        window.refreshMachineCodePreview();
      });
      mcInputEl.addEventListener("blur", () => {
        mcInputEl.value = normalizeMachineCodeClient(mcInputEl.value);
        window.refreshMachineCodePreview();
      });
    }

    if (mcSaveBtnEl && mcInputEl) {
      mcSaveBtnEl.addEventListener("click", async () => {
        const normMc = normalizeMachineCodeClient(mcInputEl.value);
        mcInputEl.value = normMc;
        try {
          const res = await fetch("/api/adas/machine-code", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ machine_code: normMc })
          });
          const data = await res.json();
          if (res.ok && data.success) {
            mcInputEl.value = data.machine_code || normMc;
            machineCodeNextSeq = data.next_seq || machineCodeNextSeq;
            window.refreshMachineCodePreview();
            appendInstantLogToUI(`🏷️ Đã lưu Mã Máy riêng [${mcInputEl.value}] (Áp dụng cho mọi video tạo mới từ bây giờ).`, "SYSTEM", "INFO");
            const origTxt = mcSaveBtnEl.innerHTML;
            mcSaveBtnEl.innerText = "Đã lưu";
            setTimeout(() => { mcSaveBtnEl.innerHTML = origTxt; }, 1600);
          } else {
            alert(data.detail || "Không thể lưu Mã Máy!");
          }
        } catch (e) {
          alert("Lỗi kết nối khi lưu Mã Máy: " + e.message);
        }
      });
    }
    window.loadMachineCodeConfig();

    // 5. Nút Lưu Tiêu Đề & Thông Tin Vào Kho (Mỗi dòng 1 tiêu đề — Mã theo Máy + Key + STT)
    const saveIdeaBtn = document.getElementById("btn-adas-save-idea");
    if (saveIdeaBtn && rawInputEl) {
      saveIdeaBtn.addEventListener("click", async () => {
        const raw = rawInputEl.value.trim();
        if (!raw) {
          alert("Vui lòng dán 1 hoặc nhiều Tiêu đề (mỗi tiêu đề 1 dòng) trước khi lưu!");
          return;
        }
        const res = await fetch("/api/adas/ideas/save", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            raw_text: raw,
            custom_id: null,
            use_original_title: (window.currentAdasTitleMode || currentAdasTitleMode) === "original",
            channel_key: window.currentActiveChannelKey || "padre_mx",
            thumb_mode: (document.getElementById("adas-thumb-mode-select") && !document.getElementById("adas-thumb-mode-select").disabled) ? document.getElementById("adas-thumb-mode-select").value : null
          })
        });
        const data = await res.json();
        if (res.ok && data.success) {
          renderSavedIdeasList(data.ideas || []);
          rawInputEl.value = "";
          refreshDetectedCountBadge();
          window.loadMachineCodeConfig();
          const orig = saveIdeaBtn.innerHTML;
          const cnt = data.saved_count || 1;
          const savedIds = Array.isArray(data.saved_ids) && data.saved_ids.length > 0 ? data.saved_ids : [data.idea.ma_id];
          saveIdeaBtn.innerText = cnt > 1
            ? `Đã lưu ${cnt} mã`
            : `Đã lưu`;
          setTimeout(() => { saveIdeaBtn.innerHTML = orig; }, 2200);
        } else {
          alert(data.detail || "Lỗi lưu tiêu đề!");
        }
      });
    }

    // 6. Nút Xem Trước Lệnh Step 2 Sẽ Gửi
    const previewStep2Btn = document.getElementById("btn-adas-preview-step2");
    if (previewStep2Btn && rawInputEl) {
      previewStep2Btn.addEventListener("click", async () => {
        const raw = rawInputEl.value.trim();
        if (!raw) {
          alert("Vui lòng dán Tiêu đề để xem trước lệnh Step 2!");
          return;
        }
        const res = await fetch("/api/adas/ideas/preview-prompt", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            raw_text: raw,
            custom_id: "1",
            use_original_title: (window.currentAdasTitleMode || currentAdasTitleMode) === "original",
            channel_key: window.currentActiveChannelKey || "padre_mx"
          })
        });
        if (res.ok) {
          const data = await res.json();
          currentProjectDetailData = {
            ma_id: data.parsed.ma_id,
            step2_prompt: data.step2_prompt,
            seo_pack: "Chưa chạy Step 6",
            script_clean: "Chưa chạy Step 4",
            step2_output: "Chưa chạy Step 2",
            step3_output: "Chưa chạy Step 3",
            step5_output: "Chưa chạy Step 5"
          };
          const modal = document.getElementById("adas-detail-modal");
          const titleEl = document.getElementById("adas-detail-title") || document.getElementById("adas-detail-modal-title");
          if (titleEl) titleEl.innerText = `Xem trước lệnh khởi tạo — ${data.parsed.ma_id}`;
          const badgeId = document.getElementById("adas-detail-badge-id");
          const badgeTitle = document.getElementById("adas-detail-badge-title");
          const badgeChars = document.getElementById("adas-detail-badge-chars");
          const badgeThumbs = document.getElementById("adas-detail-badge-thumbs");
          const footerPath = document.getElementById("adas-detail-footer-path");
          if (badgeId) badgeId.innerText = data.parsed.ma_id;
          if (badgeTitle) {
            const draftT = data.parsed.locked_title || data.parsed.draft_title_ja || raw.split("\n")[0];
            badgeTitle.innerText = draftT;
            badgeTitle.title = draftT;
          }
          if (badgeChars) badgeChars.innerText = "Bản xem trước";
          if (badgeThumbs) badgeThumbs.innerText = "Chưa tạo ảnh";
          if (footerPath) footerPath.innerText = "Chưa lưu thành thư mục dự án";
          switchDetailModalTab("step2_prompt");
          if (modal) {
            modal.classList.remove("hidden");
            modal.style.display = "flex";
          }
        }
      });
    }

    const getEligibleIdeasForMode = (ideasArr, modeVal) => {
      const list = Array.isArray(ideasArr) ? ideasArr : [];
      return list
        .filter((it) => {
          const hasFullScript = !!it.has_script && (it.pure_char_count || 0) >= 35000;
          const hasMp4 = isVideoTrulyCompleted(it);
          const hasVoice = !!it.has_voice || it.status === "VOICE_DONE";
          if (modeVal === "script_seo_thumb_only") {
            return !(hasFullScript && !!it.has_thumbnail && !!it.has_seo);
          }
          if (modeVal === "script_seo_thumb_voice_only") {
            if (hasMp4) return false;
            return !(hasFullScript && !!it.has_thumbnail && !!it.has_seo && hasVoice);
          }
          if (modeVal === "render_ready_only") {
            return hasFullScript && !hasMp4;
          }
          return !hasMp4;
        })
        .map((it) => it.ma_id)
        .filter(Boolean);
    };

    const saveAndRunByMode = async (modeOverride = null, forceAutoVideoArg = null, forceVoiceOnlyArg = null) => {
      const targetMode = modeOverride || (outputModeSel ? outputModeSel.value : "full_video");
      if (modeOverride && outputModeSel && outputModeSel.value !== modeOverride) {
        outputModeSel.value = modeOverride;
        localStorage.setItem("adas_output_mode", modeOverride);
        if (autoVidChk) {
          autoVidChk.checked = (modeOverride !== "script_seo_thumb_only");
        }
        syncOutputModeActionLabels(modeOverride);
        if (Array.isArray(lastSavedIdeasCache) && lastSavedIdeasCache.length > 0) {
          renderSavedIdeasList(lastSavedIdeasCache);
        }
      }
      const raw = rawInputEl ? rawInputEl.value.trim() : "";
      if (raw) {
        const res = await fetch("/api/adas/ideas/save", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            raw_text: raw,
            custom_id: null,
            use_original_title: (window.currentAdasTitleMode || currentAdasTitleMode) === "original",
            channel_key: window.currentActiveChannelKey || "padre_mx",
            thumb_mode: (document.getElementById("adas-thumb-mode-select") && !document.getElementById("adas-thumb-mode-select").disabled) ? document.getElementById("adas-thumb-mode-select").value : null
          })
        });
        const data = await res.json();
        if (res.ok && data.success && data.idea) {
          renderSavedIdeasList(data.ideas || []);
          rawInputEl.value = "";
          refreshDetectedCountBadge();
          if (typeof window.loadMachineCodeConfig === "function") window.loadMachineCodeConfig();
          const idsToRun = (data.saved_ids && data.saved_ids.length > 0) ? data.saved_ids : [data.idea.ma_id];
          await triggerRunADAS(idsToRun, forceAutoVideoArg, false, forceVoiceOnlyArg);
        } else {
          alert(data.detail || "Không thể lưu tiêu đề!");
        }
        return;
      }

      const ideasRes = await fetch("/api/adas/ideas");
      if (!ideasRes.ok) {
        alert("Vui lòng dán 1 hoặc nhiều Tiêu đề (mỗi tiêu đề 1 dòng)!");
        return;
      }
      const ideasData = await ideasRes.json();
      const eligibleIds = getEligibleIdeasForMode(ideasData.ideas || [], targetMode);
      if (eligibleIds.length === 0) {
        const emptyHint = targetMode === "script_seo_thumb_voice_only"
          ? "Chưa có tiêu đề mới trong ô nhập và các dự án trong Kho Dự Án đều đã hoàn thành Voice GPU hoặc MP4!\n\n👉 Vui lòng dán Tiêu đề mới để chạy 'Viết KB + Thumb + Voice'."
          : "Vui lòng dán 1 hoặc nhiều Tiêu đề (mỗi tiêu đề 1 dòng) hoặc thêm dự án vào Kho Dự Án!";
        alert(emptyHint);
        return;
      }
      if (targetMode === "render_ready_only" && forceAutoVideoArg === null && forceVoiceOnlyArg === null) {
        await triggerRenderOnly(eligibleIds, true, false, false);
        return;
      }
      await triggerRunADAS(eligibleIds, forceAutoVideoArg, false, forceVoiceOnlyArg);
    };

    // 7. Nút Lưu & Chỉ Viết KB + SEO + Thumbnail (Không Render Video)
    const saveAndScriptOnlyBtn = document.getElementById("btn-adas-save-and-script-only");
    if (saveAndScriptOnlyBtn && rawInputEl) {
      saveAndScriptOnlyBtn.addEventListener("click", async () => {
        await saveAndRunByMode("script_seo_thumb_only", false, false);
      });
    }

    // 7a. Nút Lưu & Viết KB + Thumbnail + SEO -> Tạo Voice GPU Luôn (Chưa Render MP4)
    const saveAndVoiceOnlyBtn = document.getElementById("btn-adas-save-and-voice-only");
    if (saveAndVoiceOnlyBtn && rawInputEl) {
      saveAndVoiceOnlyBtn.addEventListener("click", async () => {
        await saveAndRunByMode("script_seo_thumb_voice_only", true, true);
      });
    }

    // 7b. Nút Lưu & Kích Hoạt Theo Chế Độ Đang Chọn (Hỗ trợ dán tiêu đề mới hoặc chạy các mã đang chờ trong Kho)
    const saveAndRunBtn = document.getElementById("btn-adas-save-and-run");
    if (saveAndRunBtn && rawInputEl) {
      saveAndRunBtn.addEventListener("click", async () => {
        await saveAndRunByMode(null, null, null);
      });
    }

    // 8. Nút Mở Folder Kịch Bản, Nhập Từ Máy Khác, Khôi Phục Kịch Bản Cũ, Render Tất Cả Kịch Bản Đã Xong & Nút Chạy Đa Luồng (Kịch Bản -> Voice)
    const openProjectsDirBtn = document.getElementById("btn-adas-open-projects-dir");
    if (openProjectsDirBtn) {
      openProjectsDirBtn.addEventListener("click", async () => {
        const projInputEl = document.getElementById("adas-projects-dir-input") || document.getElementById("render-projects-dir");
        const baseOut = (projInputEl && projInputEl.value.trim())
          ? projInputEl.value.trim().replace(/[\\/]+$/, "")
          : ((outputDirInput && outputDirInput.value.trim()) ? outputDirInput.value.trim().replace(/[\\/]+$/, "") : "projects");
        await openSystemFolder(baseOut);
      });
    }

    const importExternalBtn = document.getElementById("btn-adas-import-external");
    if (importExternalBtn) {
      importExternalBtn.addEventListener("click", async () => {
        const origTxt = importExternalBtn.innerHTML;
        importExternalBtn.disabled = true;
        importExternalBtn.innerText = "Đang chọn thư mục…";
        try {
          const browseRes = await fetch("/api/browse-directory", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ title: "Chọn Thư Mục Chứa Kịch Bản + Thumbnail + SEO Từ Máy Khác" })
          });
          const browseData = await browseRes.json().catch(() => ({}));
          if (!browseData.path) {
            return;
          }
          importExternalBtn.innerText = "Đang nhập dự án…";
          appendInstantLogToUI(`📥 Đang nhập Kịch bản + Thumbnail + SEO từ thư mục: ${browseData.path}...`, "SCRIPT", "INFO");
          const impRes = await fetch("/api/adas/ideas/import-external", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ folder_path: browseData.path })
          });
          const impData = await impRes.json().catch(() => ({}));
          if (impRes.ok && impData.success) {
            renderSavedIdeasList(impData.ideas || []);
            const idsStr = (impData.imported_ids || []).join(", ");
            alert(
              `✅ Đã nhập thành công ${impData.imported_count} dự án (Kịch bản + Thumbnail + SEO) từ máy khác!\n\n` +
              `• Các mã vừa nạp: ${idsStr || "(Đã đồng bộ)"}\n` +
              `• Tổng số dự án trong kho: ${impData.total_count} mã\n\n` +
              `👉 Bạn có thể bấm ngay "🎬 Render" trên từng dòng hoặc "🎬 Render Tất Cả Đã Xong"!`
            );
          } else {
            alert(impData.detail || "Không tìm thấy kịch bản hợp lệ trong thư mục đã chọn!");
          }
        } catch (err) {
          alert("Lỗi khi nhập dự án từ máy khác: " + err.message);
        } finally {
          importExternalBtn.disabled = false;
          importExternalBtn.innerHTML = origTxt;
        }
      });
    }

    async function handleRefreshProjectsFolder(btnEl) {
      if (!btnEl) return;
      const origHtml = btnEl.innerHTML;
      btnEl.disabled = true;
      btnEl.innerText = "⏳ Đang cập nhật...";
      try {
        const projInputEl = document.getElementById("adas-projects-dir-input") || document.getElementById("render-projects-dir");
        const customOut = (projInputEl && projInputEl.value)
          ? projInputEl.value.trim()
          : ((outputDirInput && outputDirInput.value) ? outputDirInput.value.trim() : "");
        const res = await fetch("/api/adas/ideas/sync-folder", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ folder_path: customOut || "" })
        });
        const data = await res.json();
        if (res.ok && data.success) {
          renderSavedIdeasList(data.ideas || []);
          appendInstantLogToUI(
            `🔄 Đã cập nhật lại thư mục projects/: Hiện có ${data.total_count} dự án (${data.script_done_count} kịch bản xong, ${data.video_done_count} video MP4, +${data.restored_count || 0} mới, -${data.removed_count || 0} đã xóa).`,
            "SCRIPT",
            "INFO"
          );
          alert(
            `✅ Đã cập nhật lại thư mục dự án thành công!\n\n` +
            `• Folder Project: ${data.projects_dir || "projects/"}\n` +
            `• Tổng số folder hiện có: ${data.total_count} mã\n` +
            `• Kịch bản đã viết xong (Sẵn sàng Render): ${data.script_done_count} kịch bản\n` +
            `• Video MP4 đã xuất: ${data.video_done_count} video\n` +
            `• Đã thêm mới: +${data.restored_count || 0} | Đã dọn folder bị xóa: -${data.removed_count || 0}`
          );
        }
      } catch (err) {
        alert("Lỗi khi cập nhật thư mục dự án: " + err.message);
      } finally {
        btnEl.disabled = false;
        btnEl.innerHTML = origHtml;
      }
    }

    ["btn-adas-refresh-folder", "btn-adas-restore-scripts", "btn-render-refresh-folder"].forEach((btnId) => {
      const b = document.getElementById(btnId);
      if (b) {
        b.addEventListener("click", () => handleRefreshProjectsFolder(b));
      }
    });

    async function handleCheckAndRepairAllProjects(btnEl) {
      if (!btnEl) return;
      if (!confirm(
        "🛡️ BẠN CÓ MUỐN QUÉT & DỌN SẠCH TOÀN BỘ KỊCH BẢN + VIDEO LỖI (PHƯƠNG ÁN 1 — 2 GIAI ĐOẠN SIÊU TỐC)?\n\n" +
        "Hệ thống sẽ thực hiện tự động:\n" +
        "1️⃣ GIAI ĐOẠN 1 (1–2 giây): Quét toàn bộ kịch bản (.txt) và phụ đề (.srt) trong kho để xóa sạch 100% các dòng [LOCKED_TITLE], PART A/B/C, STEP 3 bị rò rỉ.\n" +
        "2️⃣ GIAI ĐOẠN 2 (4–8 giây/video): Chỉ với các dự án ĐÃ TẠO VIDEO (.mp4) hoặc VOICE (.wav) bị đọc nhầm câu tiêu đề -> Tự động cắt bỏ chính xác giây đọc nhầm bằng FFmpeg Stream Copy & Python WAV Slicer (hiển thị trực tiếp từng video 1/N, 2/N đang cắt).\n" +
        "3️⃣ Xuất báo cáo chi tiết tại BAO_CAO_CHECK_VA_DON_TOAN_BO.txt.\n\n" +
        "Bấm OK để bắt đầu quét và dọn sạch ngay!"
      )) {
        return;
      }

      const allRepairBtns = ["btn-adas-check-repair-all", "btn-check-repair-all-nav"]
        .map((id) => document.getElementById(id))
        .filter(Boolean);
      const origHtmlMap = new Map();
      allRepairBtns.forEach((b) => {
        origHtmlMap.set(b, b.innerHTML);
        b.disabled = true;
        b.innerText = "⚡ Bước 1/2: Đang dọn Kịch bản...";
      });

      appendInstantLogToUI(
        "🛡️ [CHECK TOÀN BỘ - 2 GIAI ĐOẠN SIÊU TỐC] Bắt đầu Giai đoạn 1: Quét & dọn sạch toàn bộ Kịch bản (.txt/.srt)...",
        "SYSTEM",
        "INFO"
      );

      const customOut = (adasProjectsDirInput && adasProjectsDirInput.value) ? adasProjectsDirInput.value.trim() : "";

      const showCompletionSummary = (data) => {
        if (Array.isArray(data.ideas)) {
          renderSavedIdeasList(data.ideas);
        }
        const totalProj = data.total_projects || data.total_scanned || 0;
        const totalLines = data.total_leaked_lines_removed || data.total_lines_removed || 0;
        const repairedScriptStr = (data.repaired_script_ids && data.repaired_script_ids.length > 0)
          ? data.repaired_script_ids.join(", ")
          : "Không có (Đã sạch 100%)";
        const repairedVideoStr = (data.repaired_video_ids && data.repaired_video_ids.length > 0)
          ? data.repaired_video_ids.join(", ")
          : "Không có video nào bị dính";
        const repairedVoiceStr = (data.repaired_voice_ids && data.repaired_voice_ids.length > 0)
          ? data.repaired_voice_ids.join(", ")
          : "Không có file voice nào bị dính";

        appendInstantLogToUI(
          `✅ [CHECK TOÀN BỘ HOÀN TẤT] Đã quét ${totalProj} dự án (${data.elapsed_sec || 0}s) | ` +
          `Sửa kịch bản: ${data.scripts_repaired_count || 0} mã (${totalLines} dòng) | ` +
          `Dọn phụ đề SRT: ${data.srts_repaired_count || 0} mã | ` +
          `Cắt dọn Voice WAV: ${data.voices_repaired_count || 0} mã | ` +
          `Cắt dọn Video MP4: ${data.videos_repaired_count || 0} video.`,
          "SYSTEM",
          "INFO"
        );

        alert(
          `🎉 HOÀN TẤT CHECK & DỌN SẠCH TOÀN BỘ (PHƯƠNG ÁN 1)!\n\n` +
          `• Tổng số dự án đã kiểm tra: ${totalProj} dự án (Tổng thời gian: ${data.elapsed_sec || 0}s | Dọn KB: ${data.phase1_script_sec || 0}s)\n` +
          `• Số kịch bản (.txt) đã lọc sạch [LOCKED_TITLE]: ${data.scripts_repaired_count || 0} kịch bản (${totalLines} dòng lỗi)\n` +
          `• Số phụ đề (.srt) đã dọn & dịch khớp thời gian: ${data.srts_repaired_count || 0} file\n` +
          `• Số file Voice (.wav) đã cắt bỏ đoạn đọc nhầm: ${data.voices_repaired_count || 0} file\n` +
          `• Số Video (.mp4) đã cắt bỏ đoạn đọc nhầm: ${data.videos_repaired_count || 0} video\n\n` +
          `📌 Mã kịch bản đã sửa: ${repairedScriptStr}\n` +
          `📌 Mã Voice đã dọn: ${repairedVoiceStr}\n` +
          `📌 Mã Video MP4 đã dọn: ${repairedVideoStr}\n\n` +
          `📄 Báo cáo chi tiết đã lưu tại:\n${data.report_path || "BAO_CAO_CHECK_VA_DON_TOAN_BO.txt"}`
        );
      };

      try {
        const startRes = await fetch("/api/adas/check-and-repair-all", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "start", folder_path: customOut || "" })
        });
        const startData = await startRes.json().catch(() => ({}));
        if (!startRes.ok || !startData.success) {
          alert("❌ Lỗi khi khởi chạy Check & Dọn Toàn Bộ: " + (startData.detail || startData.error || "Không xác định"));
          return;
        }

        // Nếu server trả về kết quả đồng bộ ngay lập tức (fallback)
        if (!startData.async_started && (startData.total_scanned !== undefined || startData.total_projects !== undefined)) {
          showCompletionSummary(startData);
          return;
        }

        // Vòng lặp theo dõi tiến độ thời gian thực mỗi 0.7 giây (không bao giờ bị treo HTTP)
        let seenLogCount = 0;
        while (true) {
          await new Promise((r) => setTimeout(r, 700));
          const stRes = await fetch("/api/adas/check-and-repair-all", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ action: "status" })
          });
          if (!stRes.ok) continue;
          const stData = await stRes.json().catch(() => ({}));
          if (!stData || !stData.success) continue;

          const logsArr = Array.isArray(stData.logs) ? stData.logs : [];
          while (seenLogCount < logsArr.length) {
            appendInstantLogToUI(logsArr[seenLogCount], "SCRIPT", "INFO");
            seenLogCount++;
          }

          const pct = Math.round(Number(stData.progress || 0));
          const rawMsg = String(stData.status_text || "Đang xử lý...");
          let shortBtnTxt = `⏳ ${pct}% • Đang dọn lỗi...`;
          const mStep1 = rawMsg.match(/Đang quét\s+(\d+\/\d+)/i);
          const mStep2 = rawMsg.match(/Video\s+(\d+\/\d+\s*•\s*[A-Za-z0-9_]+)/i);
          if (mStep2) {
            shortBtnTxt = `✂️ ${pct}% • Video ${mStep2[1]}`;
          } else if (mStep1) {
            shortBtnTxt = `⚡ ${pct}% • Quét KB ${mStep1[1]}`;
          }
          allRepairBtns.forEach((b) => {
            b.innerText = shortBtnTxt;
          });

          if (stData.completed || !stData.running) {
            if (stData.error) {
              alert("❌ Lỗi khi Check & Dọn Toàn Bộ: " + stData.error);
            } else if (stData.result) {
              showCompletionSummary(stData.result);
            }
            break;
          }
        }
      } catch (err) {
        alert("❌ Lỗi kết nối khi Check & Dọn Toàn Bộ: " + err.message);
      } finally {
        allRepairBtns.forEach((b) => {
          b.disabled = false;
          if (origHtmlMap.has(b)) {
            b.innerHTML = origHtmlMap.get(b);
          }
        });
      }
    }

    ["btn-adas-check-repair-all", "btn-check-repair-all-nav"].forEach((btnId) => {
      const b = document.getElementById(btnId);
      if (b) {
        b.addEventListener("click", () => handleCheckAndRepairAllProjects(b));
      }
    });

    const retryErrorsBtn = document.getElementById("btn-adas-retry-errors");
    if (retryErrorsBtn) {
      retryErrorsBtn.addEventListener("click", async () => {
        const res = await fetch("/api/adas/ideas");
        if (!res.ok) return;
        const data = await res.json();
        const errOrIncompleteIds = (data.ideas || [])
          .filter((it) => {
            if (!it || !it.ma_id || isVideoTrulyCompleted(it)) return false;
            const hasFullScript = !!it.has_script && (it.pure_char_count || 0) >= 35000;
            const isErr = it.status === "ERROR" || it.status === "ERROR_VIDEO" || it.status === "PARTIAL_SCRIPT";
            const curStepLow = String(it.current_step || "").toLowerCase();
            const needsFixOrQa = Boolean(it.needs_script_fix) || it.qa_ready === false || curStepLow.includes("⛔") || curStepLow.includes("chưa đạt qa") || curStepLow.includes("chặn render") || curStepLow.includes("cần căn độ dài");
            const missingThumb = hasFullScript && !it.has_thumbnail;
            return isErr || !hasFullScript || needsFixOrQa || missingThumb;
          })
          .map((it) => it.ma_id);
        if (errOrIncompleteIds.length === 0) {
          alert("✅ Tuyệt vời! Không có kịch bản nào bị lỗi, lệch độ dài/QA hay thiếu Thumbnail trong kho.\n\n👉 Nếu bạn muốn viết lại từ đầu cho một mã cụ thể, hãy bấm nút '🔁 Viết Lại' ngay trên dòng của mã đó!");
          return;
        }
        const modeVal = outputModeSel ? outputModeSel.value : "full_video";
        const forceVoiceOnly = modeVal === "script_seo_thumb_voice_only";
        const forceVideo = modeVal !== "script_seo_thumb_only";
        const actionDesc = !forceVideo
          ? "Chế độ Chỉ Viết/Sửa KB + SEO + Thumbnail (Không Render)"
          : (forceVoiceOnly ? "Sửa/Viết lại -> Bù Ảnh -> Tạo Voice GPU" : "Sửa/Viết lại -> Bù Ảnh -> Tự động Render MP4 khi đạt chuẩn");
        if (!confirm(
          `🔁 CHẠY LẠI ${errOrIncompleteIds.length} MÃ LỖI / LỆCH ĐỘ DÀI / THIẾU ẢNH:\n\n` +
          `• Chế độ sau khi sửa xong: ${actionDesc}\n` +
          `• Các mã: ${errOrIncompleteIds.join(", ")}\n\nBắt đầu xử lý?`
        )) {
          return;
        }
        appendInstantLogToUI(
          `🔁 Kích hoạt sửa / chạy bù (${actionDesc}) cho ${errOrIncompleteIds.length} mã: ${errOrIncompleteIds.join(", ")} (Tự động Retry tối đa 3 lần)...`,
          "SCRIPT",
          "INFO"
        );
        await triggerRunADAS(errOrIncompleteIds, forceVideo, false, forceVoiceOnly);
      });
    }

    const voiceOnlyAllBtn = document.getElementById("btn-adas-voice-only-all");
    if (voiceOnlyAllBtn) {
      voiceOnlyAllBtn.addEventListener("click", async () => {
        const res = await fetch("/api/adas/ideas");
        if (!res.ok) return;
        const data = await res.json();
        const voiceReadyIds = (data.ideas || [])
          .filter((it) => {
            const hasFullScript = !!it.has_script && (it.pure_char_count || 0) >= 35000;
            const hasVoice = !!it.has_voice || it.status === "VOICE_DONE";
            const hasMp4 = isVideoTrulyCompleted(it);
            return hasFullScript && !hasVoice && !hasMp4;
          })
          .map((it) => it.ma_id);
        if (voiceReadyIds.length === 0) {
          alert("Hiện chưa có kịch bản nào viết xong (>= 35,000 chữ) đang chờ tạo Voice GPU!\n\n👉 Nếu bạn muốn chạy luôn từ bước Viết Kịch Bản + Thumbnail -> Tạo Voice GPU, hãy bấm nút '🎙️ Viết KB + Thumb + Voice' hoặc chọn Mode 2 rồi bấm '🎙️ 5 Nick: KB + Voice'.");
          return;
        }
        await triggerRenderOnly(voiceReadyIds, true, false, true);
      });
    }

    const renderReadyBtn = document.getElementById("btn-adas-render-ready");
    if (renderReadyBtn) {
      renderReadyBtn.addEventListener("click", async () => {
        const res = await fetch("/api/adas/ideas");
        if (!res.ok) return;
        const data = await res.json();
        const readyIds = (data.ideas || [])
          .filter((it) => (!!it.has_script && (it.pure_char_count || 0) >= 35000) && (!it.has_video_mp4 || it.status !== "COMPLETED_VIDEO"))
          .map((it) => it.ma_id);
        if (readyIds.length === 0) {
          alert("Hiện chưa có dự án nào đã viết xong đủ 3 Part kịch bản (>= 35,000 chữ) mà đang chờ xuất MP4!\n\n• Với các dự án đang thiếu Part B/C (màu cam), hãy bấm '▶️ Viết Tiếp' hoặc '▶️ Chạy Đa Luồng' để hoàn thành đủ 3 Part trước.");
          return;
        }
        await triggerRenderOnly(readyIds, true, false, false);
      });
    }

    const scriptOnlyAllBtn = document.getElementById("btn-adas-script-only-all");
    if (scriptOnlyAllBtn) {
      scriptOnlyAllBtn.addEventListener("click", async () => {
        const res = await fetch("/api/adas/ideas");
        if (!res.ok) return;
        const data = await res.json();
        const pendingScriptIds = (data.ideas || [])
          .filter((it) => {
            const hasFullScript = !!it.has_script && (it.pure_char_count || 0) >= 35000;
            const hasThumb = !!it.has_thumbnail;
            const hasSeo = !!it.has_seo;
            return !(hasFullScript && hasThumb && hasSeo);
          })
          .map((it) => it.ma_id);
        if (pendingScriptIds.length === 0) {
          alert("Tất cả các mã trong kho đã có đủ Kịch bản 3 Part (>= 35,000 chữ) + SEO + Thumbnail!\n\n👉 Bạn có thể bấm '🎙️ Tạo Voice Đã Xong' để tạo Voice GPU hoặc bấm '🎬 Render Sẵn Sàng' nếu muốn xuất MP4.");
          return;
        }
        await triggerRunADAS(pendingScriptIds, false);
      });
    }

    const runAllBtn = document.getElementById("btn-adas-run-all");
    if (runAllBtn) {
      runAllBtn.addEventListener("click", async () => {
        const res = await fetch("/api/adas/ideas");
        if (!res.ok) return;
        const data = await res.json();
        const activeMode = outputModeSel ? outputModeSel.value : "full_video";
        const pendingIds = getEligibleIdeasForMode(data.ideas || [], activeMode);
        if (pendingIds.length === 0) {
          const doneMsg = activeMode === "script_seo_thumb_voice_only"
            ? "Tất cả các mã trong kho đã tạo xong Voice GPU (hoặc đã có Video MP4)!"
            : (activeMode === "script_seo_thumb_only"
              ? "Tất cả các mã trong kho đã viết xong Kịch bản + SEO + Thumbnail!"
              : "Tất cả các mã trong kho đã hoàn tất xuất Video MP4! Bạn có thể bấm '🎬 Dựng' trên từng mã nếu muốn xuất lại.");
          alert(doneMsg);
          return;
        }
        await triggerRunADAS(pendingIds, null);
      });
    }

    // ▶️ CHẠY TIẾP A ➔ Z: luôn chạy trọn A➔Z cho mọi tiêu đề đã có trong kho mà chưa có MP4,
    // KHÔNG phụ thuộc ô Mode (trước đây nút A➔Z chạy theo Mode được nhớ từ lần bấm "Chỉ Viết KB" trước đó).
    const continueAtoZBtn = document.getElementById("btn-adas-continue-a-to-z");
    if (continueAtoZBtn) {
      continueAtoZBtn.addEventListener("click", async () => {
        const res = await fetch("/api/adas/ideas");
        if (!res.ok) {
          alert("Không đọc được Kho Dự Án. Vui lòng thử lại!");
          return;
        }
        const data = await res.json();
        const ideasAll = data.ideas || [];
        const pending = ideasAll.filter((it) => it && it.ma_id && !isVideoTrulyCompleted(it));
        if (pending.length === 0) {
          alert("✅ Tất cả tiêu đề trong Kho Dự Án đều đã có Video MP4!\n\n👉 Dán tiêu đề mới vào ô bên trái rồi bấm 'Chạy Tự Động A ➔ Z' để làm video mới.");
          return;
        }
        const needWrite = pending.filter((it) => !(it.has_script && (it.pure_char_count || 0) >= 35000)).length;
        const needThumb = pending.filter((it) => it.has_script && !it.has_thumbnail).length;
        const readyRender = pending.length - needWrite;
        const ok = confirm(
          `▶️ CHẠY TIẾP A ➔ Z cho ${pending.length} tiêu đề chưa có Video MP4:\n\n` +
          `• ${needWrite} mã chưa xong kịch bản -> Viết tiếp từng Part & tự kiểm tra độ dài ngay sau mỗi chặng\n` +
          `• ${readyRender} mã đã có kịch bản -> Cân độ dài về chuẩn, sửa QA 2 vòng (1 Logic + 1 Truyền cảm), rồi Voice + Render MP4` +
          (needThumb ? `\n• ${needThumb} mã còn thiếu Thumbnail/Nền Xanh -> Tự động vẽ bù trước khi Render` : "") +
          `\n\nMã: ${pending.map((it) => it.ma_id).join(", ")}\n\nBắt đầu chạy?`
        );
        if (!ok) return;
        appendInstantLogToUI(
          `▶️ [CHẠY TIẾP A ➔ Z] Bắt đầu ${pending.length} mã (Viết tiếp ➔ SEO + Thumbnail ➔ Voice ➔ Render MP4): ${pending.map((it) => it.ma_id).join(", ")}`,
          "SCRIPT",
          "INFO"
        );
        await triggerRunADAS(pending.map((it) => it.ma_id), true, false, false);
      });
    }

    const stopBtn = document.getElementById("btn-adas-stop");
    if (stopBtn) {
      stopBtn.addEventListener("click", async () => {
        await fetch("/api/adas/stop", { method: "POST" });
      });
    }

    // 9. Modal Xem Chi Tiết Kết Quả Dự Án Mexico & Phóng To Ảnh Thumbnail
    const closeDetailBtn = document.getElementById("btn-close-adas-detail-modal");
    const detailModal = document.getElementById("adas-detail-modal");
    if (closeDetailBtn && detailModal) {
      closeDetailBtn.addEventListener("click", () => {
        detailModal.style.display = "none";
        detailModal.classList.add("hidden");
      });
    }

    const detailOpenFolderBtn = document.getElementById("btn-adas-detail-open-folder");
    if (detailOpenFolderBtn) {
      detailOpenFolderBtn.addEventListener("click", async () => {
        if (!currentProjectDetailData) return;
        const dir = currentProjectDetailData.raw_project_dir || currentProjectDetailData.project_dir;
        if (dir) await openSystemFolder(dir);
      });
    }

    const regenThumbsBtn = document.getElementById("btn-adas-regenerate-thumbs");
    if (regenThumbsBtn) {
      regenThumbsBtn.addEventListener("click", async () => {
        if (!currentProjectDetailData || !currentProjectDetailData.ma_id) return;
        const mid = currentProjectDetailData.ma_id;
        const origTxt = regenThumbsBtn.innerHTML;
        regenThumbsBtn.disabled = true;
        regenThumbsBtn.innerText = "Đang tạo…";
        try {
          const aiProvSelBtn = document.getElementById("adas-ai-provider-select");
          const chosenProvBtn = aiProvSelBtn && aiProvSelBtn.value ? aiProvSelBtn.value : "chatgpt_web";
          const res = await fetch(`/api/adas/project/${encodeURIComponent(mid)}/generate-thumbnails?force=true&ai_provider=${encodeURIComponent(chosenProvBtn)}`, {
            method: "POST"
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            alert(data.detail || "Không thể khởi chạy vẽ lại Thumbnail!");
          } else {
            alert(`Đã bắt đầu tạo lại ảnh cho dự án ${mid}.`);
          }
        } catch (e) {
          alert("Lỗi khởi chạy vẽ lại Thumbnail: " + e.message);
        } finally {
          regenThumbsBtn.disabled = false;
          regenThumbsBtn.innerHTML = origTxt;
        }
      });
    }

    document.querySelectorAll(".adas-view-tab").forEach((b) => {
      b.addEventListener("click", () => switchDetailModalTab(b.dataset.tab));
    });

    document.querySelectorAll(".adas-script-stage-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!currentProjectDetailData) return;
        const stg = btn.dataset.stage || "full_script";
        markActive(document.querySelectorAll(".adas-script-stage-btn"), (b) => b.dataset.stage === stg);
        const txtArea = document.getElementById("adas-detail-textarea");
        if (!txtArea) return;
        if (stg === "part_a") {
          txtArea.value = currentProjectDetailData.part_a || "(Không có file riêng cho phần 1–2. Xem ở mục Toàn bộ.)";
        } else if (stg === "part_b") {
          txtArea.value = currentProjectDetailData.part_b || "(Không có file riêng cho phần 3–5. Xem ở mục Toàn bộ.)";
        } else if (stg === "part_c") {
          txtArea.value = currentProjectDetailData.part_c || "(Không có file riêng cho phần 6–7. Xem ở mục Toàn bộ.)";
        } else {
          txtArea.value = currentProjectDetailData.full_script || currentProjectDetailData.script_clean || "";
        }
      });
    });

    // Sự kiện cho Lightbox Phóng To Ảnh Thumbnail & Nền Xanh
    const zoomModal = document.getElementById("mexico-image-zoom-modal");
    const closeZoomBtn = document.getElementById("btn-close-mexico-zoom");
    const zoomInBtn = document.getElementById("btn-zoom-in");
    const zoomOutBtn = document.getElementById("btn-zoom-out");
    const zoomResetBtn = document.getElementById("btn-zoom-reset");
    const zoomSwitchMainBtn = document.getElementById("btn-zoom-switch-main");
    const zoomSwitchGreenBtn = document.getElementById("btn-zoom-switch-green");
    const zoomViewport = document.getElementById("mexico-zoom-viewport");

    if (closeZoomBtn && zoomModal) {
      closeZoomBtn.addEventListener("click", () => {
        zoomModal.style.display = "none";
        zoomModal.classList.add("hidden");
      });
    }
    if (zoomInBtn) zoomInBtn.addEventListener("click", () => updateMexicoZoomScale(currentZoomScale + 0.25));
    if (zoomOutBtn) zoomOutBtn.addEventListener("click", () => updateMexicoZoomScale(currentZoomScale - 0.25));
    if (zoomResetBtn) zoomResetBtn.addEventListener("click", () => updateMexicoZoomScale(1.0));
    if (zoomSwitchMainBtn) zoomSwitchMainBtn.addEventListener("click", () => openMexicoImageZoomLightbox("main"));
    if (zoomSwitchGreenBtn) zoomSwitchGreenBtn.addEventListener("click", () => openMexicoImageZoomLightbox("green"));
    if (zoomViewport) {
      zoomViewport.addEventListener("wheel", (ev) => {
        ev.preventDefault();
        const delta = ev.deltaY < 0 ? 0.2 : -0.2;
        updateMexicoZoomScale(currentZoomScale + delta);
      }, { passive: false });
      zoomViewport.addEventListener("click", (ev) => {
        if (ev.target === zoomViewport && zoomModal) {
          zoomModal.style.display = "none";
          zoomModal.classList.add("hidden");
        }
      });
    }
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        if (zoomModal && !zoomModal.classList.contains("hidden") && zoomModal.style.display !== "none") {
          zoomModal.style.display = "none";
          zoomModal.classList.add("hidden");
          return;
        }
        const closableModals = ["adas-detail-modal", "stock-modal", "step2-template-modal"];
        if (isLicenseValid) closableModals.push("license-modal");
        closableModals.forEach((mid) => {
          const mEl = document.getElementById(mid);
          if (mEl && (!mEl.classList.contains("hidden") || mEl.style.display === "flex")) {
            mEl.style.display = "none";
            mEl.classList.add("hidden");
          }
        });
      }
    });

    const copyDetailBtn = document.getElementById("btn-adas-copy-detail");
    if (copyDetailBtn) {
      copyDetailBtn.addEventListener("click", () => {
        const txtArea = document.getElementById("adas-detail-textarea");
        if (txtArea && txtArea.value) {
          navigator.clipboard.writeText(txtArea.value);
          const orig = copyDetailBtn.innerHTML;
          copyDetailBtn.innerText = "Đã chép";
          setTimeout(() => { copyDetailBtn.innerHTML = orig; }, 1800);
        }
      });
    }

    const pushToSingleBtn = document.getElementById("btn-adas-push-to-single");
    if (pushToSingleBtn) {
      pushToSingleBtn.addEventListener("click", async () => {
        if (!currentProjectDetailData || (!currentProjectDetailData.script_clean && !currentProjectDetailData.full_script)) {
          alert("Dự án này chưa có kịch bản hoàn chỉnh.");
          return;
        }
        if (detailModal) {
          detailModal.style.display = "none";
          detailModal.classList.add("hidden");
        }
        await triggerRenderOnly([currentProjectDetailData.ma_id], false);
      });
    }

    // 10. Modal Cấu Hình Mẫu Lệnh Step 2
    const openTplBtn = document.getElementById("btn-open-step2-tpl-modal");
    const closeTplBtn = document.getElementById("btn-close-step2-tpl-modal");
    const tplModal = document.getElementById("step2-template-modal");
    const tplTextarea = document.getElementById("step2-template-textarea");
    const saveTplBtn = document.getElementById("btn-save-step2-tpl");

    if (openTplBtn && tplModal && tplTextarea) {
      openTplBtn.addEventListener("click", async () => {
        const tplMsg = document.getElementById("step2-tpl-msg");
        if (tplMsg) {
          tplMsg.innerText = "";
          tplMsg.style.color = "";
        }
        try {
          const res = await fetch("/api/adas/template/step2");
          if (res.ok) {
            const data = await res.json();
            tplTextarea.value = data.template_text || "";
          } else if (tplMsg) {
            tplMsg.innerText = `Không tải được mẫu lệnh (HTTP ${res.status})`;
            tplMsg.style.color = "var(--ui-danger)";
          }
        } catch (e) {
          if (tplMsg) {
            tplMsg.innerText = `Không tải được mẫu lệnh: ${e.message}`;
            tplMsg.style.color = "var(--ui-danger)";
          }
        }
        tplModal.classList.remove("hidden");
        tplModal.style.display = "flex";
      });
    }
    if (closeTplBtn && tplModal) {
      closeTplBtn.addEventListener("click", () => {
        tplModal.style.display = "none";
        tplModal.classList.add("hidden");
      });
    }
    if (saveTplBtn && tplTextarea && tplModal) {
      saveTplBtn.addEventListener("click", async () => {
        const tplMsg = document.getElementById("step2-tpl-msg");
        try {
          const res = await fetch("/api/adas/template/step2", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ template_text: tplTextarea.value })
          });
          if (res.ok) {
            tplModal.style.display = "none";
            tplModal.classList.add("hidden");
            return;
          }
          const data = await res.json().catch(() => ({}));
          if (tplMsg) tplMsg.innerText = `Chưa lưu được: ${data.detail || `máy chủ trả về lỗi ${res.status}`}`;
        } catch (e) {
          if (tplMsg) tplMsg.innerText = `Chưa lưu được: ${e.message}`;
        }
        if (tplMsg) tplMsg.style.color = "var(--ui-danger)";
      });
    }

    // Khởi chạy tải dữ liệu ban đầu & lặp kiểm tra trạng thái 5 Acc ChatGPT + 5 Acc Gemini
    refreshChatGPTAccountsBar(false);
    refreshGeminiAccountsBar(false);
    loadSavedIdeas();
    setInterval(() => {
      refreshChatGPTAccountsBar(false);
      refreshGeminiAccountsBar(false);
    }, 6000);
  }

  // ============================================================================
  // 12. TRUNG TÂM NHẬT KÝ HỆ THỐNG, TELEMETRY RADIAL GAUGES & DIAGNOSTICS
  // ============================================================================
  let currentLogLevelFilter = "ALL";
  let currentLogCatFilter = "ALL";
  let latestLogEntriesCache = [];
  let latestLogPathsCache = null;
  let isTerminalAutoScroll = true;

  function setupTelemetryPolling() {
    async function pollTelemetryNow() {
      try {
        const res = await fetch("/api/telemetry");
        if (!res.ok) return;
        const t = await res.json();

        // 1. GPU Gauge & VRAM
        const gpuPct = Math.max(0, Math.min(100, Math.round(t.gpu_load_pct ?? t.gpu_percent ?? 0)));
        const gpuBarEl = document.getElementById("gauge-gpu-bar");
        const gpuPctEl = document.getElementById("gauge-gpu-pct");
        const gpuTempEl = document.getElementById("gauge-gpu-temp");
        const gpuNameEl = document.getElementById("gauge-gpu-name");
        const vramTextEl = document.getElementById("gauge-vram-text");
        const vramBarEl = document.getElementById("gauge-vram-bar");
        const renderVramBar = document.getElementById("render-vram-bar");
        const renderVramText = document.getElementById("render-vram-text");
        const gpuFanEl = document.getElementById("telemetry-gpu-fan");

        if (gpuPctEl) gpuPctEl.innerText = `${gpuPct}%`;
        if (gpuBarEl) gpuBarEl.style.width = `${gpuPct}%`;
        if (gpuTempEl && t.gpu_temp_c) gpuTempEl.innerText = `${t.gpu_temp_c}°C`;
        if (gpuNameEl && t.gpu_name) gpuNameEl.innerText = t.gpu_name;
        if (t.vram_total_gb) {
          const vramStr = `${Number(t.vram_used_gb || 0).toFixed(1)} / ${Number(t.vram_total_gb).toFixed(1)} GB`;
          const vramPct = Math.max(4, Math.min(100, Math.round(t.vram_pct ?? t.vram_percent ?? 0)));
          if (vramTextEl) vramTextEl.innerText = vramStr;
          if (vramBarEl) vramBarEl.style.width = `${vramPct}%`;
          if (renderVramBar) renderVramBar.style.width = `${vramPct}%`;
          if (renderVramText) renderVramText.innerText = `${Number(t.vram_used_gb || 0).toFixed(1)} / ${Number(t.vram_total_gb).toFixed(1)} GB`;
        }
        if (gpuFanEl && t.gpu_fan_pct !== undefined) {
          gpuFanEl.innerText = `${t.gpu_fan_pct}%`;
        }

        // 2. System Memory Gauge
        const ramPct = Math.max(0, Math.min(100, Math.round(t.ram_pct ?? t.ram_percent ?? 0)));
        const ramPctEl = document.getElementById("gauge-ram-pct");
        const ramTextEl = document.getElementById("gauge-ram-text");
        const ramBarEl = document.getElementById("gauge-ram-bar");

        if (ramPctEl) ramPctEl.innerText = `${ramPct}%`;
        if (ramTextEl && t.ram_total_gb) {
          ramTextEl.innerText = `${Number(t.ram_used_gb || 0).toFixed(1)} / ${Number(t.ram_total_gb).toFixed(1)} GB RAM`;
        }
        if (ramBarEl) ramBarEl.style.width = `${Math.max(4, ramPct)}%`;

        // 3. CPU Gauge
        const cpuPct = Math.max(0, Math.min(100, Math.round(t.cpu_pct ?? 0)));
        const cpuPctEl = document.getElementById("gauge-cpu-pct");
        const cpuThreadsEl = document.getElementById("gauge-cpu-threads");
        const cpuNameEl = document.getElementById("gauge-cpu-name");
        const cpuBarEl = document.getElementById("gauge-cpu-bar");
        const headerCpuThreads = document.getElementById("header-cpu-threads");

        if (cpuPctEl) cpuPctEl.innerText = `${cpuPct}%`;
        if (cpuThreadsEl && t.cpu_threads) cpuThreadsEl.innerText = `${t.cpu_threads} luồng`;
        if (headerCpuThreads && t.cpu_threads) headerCpuThreads.innerText = `${t.cpu_threads} CORES`;
        if (cpuNameEl && t.cpu_name) cpuNameEl.innerText = t.cpu_name;
        if (cpuBarEl) cpuBarEl.style.width = `${Math.max(4, cpuPct)}%`;

        // 4. CDP AI Chrome Gauge
        const cdpCountEl = document.getElementById("gauge-cdp-count");
        const cdpPortsBox = document.getElementById("gauge-cdp-ports-status");
        if (cdpCountEl && t.cdp_active_count !== undefined) {
          cdpCountEl.innerText = `${t.cdp_active_count}/5 đang mở`;
        }
        if (cdpPortsBox && Array.isArray(t.cdp_ports)) {
          cdpPortsBox.innerHTML = t.cdp_ports.map((p) => {
            const on = p.open || p.active;
            return `<span class="${on ? "on" : ""}">${p.port}: ${on ? "mở" : "tắt"}</span>`;
          }).join("");
        }

        // Update GPU balancer badge in Tab 3
        const balEl = document.getElementById("gpu-balancer-badge");
        if (balEl) {
          balEl.innerText = `TỰ CÂN ĐỐI 90%: GPU ${gpuPct}% • CPU ${cpuPct}%`;
        }
      } catch (e) {
        // Ignore transient errors
      }
    }

    pollTelemetryNow();
    setInterval(pollTelemetryNow, 4000);
  }

  function formatLogEntryHtml(e) {
    const lvl = e.level || "INFO";
    const tone = lvl === "ERROR" ? "bad" : lvl === "WARN" || lvl === "WARNING" ? "warn" : ["VIDEO", "VOICE", "RENDER"].includes(e.category) ? "ok" : "";
    const projBadge = e.project_id ? `<strong>${escapeHtml(e.project_id)}</strong> ` : "";
    return `<div><span class="dx-time">${escapeHtml(e.timestamp)}</span> <span class="dx-tag ${tone}">${escapeHtml(lvl)}/${escapeHtml(e.category || "SYS")}</span> ${projBadge}<span class="${lvl === "ERROR" ? "dx-bad" : ""}">${escapeHtml(e.message)}</span></div>`;
  }

  function entryMatchesFilter(e) {
    if (!e) return false;
    const lvl = (e.level || "INFO").toUpperCase();
    const cat = (e.category || "SYSTEM").toUpperCase();
    if (currentLogLevelFilter === "ERROR") {
      if (lvl !== "ERROR" && lvl !== "WARN" && lvl !== "WARNING" && !(e.message || "").includes("❌") && !(e.message || "").includes("⚠️")) {
        return false;
      }
    }
    if (currentLogCatFilter && currentLogCatFilter !== "ALL") {
      if (currentLogCatFilter === "VIDEO") {
        if (!["VIDEO", "VOICE", "RENDER", "STOCK"].includes(cat)) return false;
      } else if (cat !== currentLogCatFilter) {
        return false;
      }
    }
    return true;
  }

  function pushLogEntryToConsole(entry) {
    if (!entry) return;
    const last = latestLogEntriesCache[latestLogEntriesCache.length - 1];
    if (last && last.timestamp === entry.timestamp && last.message === entry.message) {
      return;
    }
    latestLogEntriesCache.push(entry);
    if (latestLogEntriesCache.length > 300) {
      latestLogEntriesCache = latestLogEntriesCache.slice(-300);
    }
    const lineCntEl = document.getElementById("log-line-count");
    if (lineCntEl) lineCntEl.innerText = `${latestLogEntriesCache.length} dòng`;
    if (!entryMatchesFilter(entry)) return;
    const consoleEl = document.getElementById("system-log-console");
    if (!consoleEl) return;
    if (consoleEl.innerText.includes("Chưa có bản ghi nhật ký") || consoleEl.innerText.includes("Đang tải nhật ký")) {
      consoleEl.innerHTML = "";
    }
    consoleEl.insertAdjacentHTML("beforeend", formatLogEntryHtml(entry));
    if (isTerminalAutoScroll) {
      consoleEl.scrollTop = consoleEl.scrollHeight;
    }
  }

  // Báo rõ lý do khi không mở được Chrome, thay vì chỉ đưa nút về như cũ.
  async function checkBrowserOpened(res, label) {
    const data = await res.json().catch(() => ({}));
    if (res.ok && data.success !== false) return true;
    const message = data.message || `Chrome của ${label} chưa phản hồi. Hãy thử mở lại hoặc khởi động lại Chrome.`;
    appendInstantLogToUI(`❌ ${message}`, "CHROME", "ERROR");
    alert(message);
    return false;
  }

  function appendInstantLogToUI(message, category = "SYSTEM", level = "INFO", projectId = "") {
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const ts = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
    pushLogEntryToConsole({
      timestamp: ts,
      level: level,
      category: category,
      project_id: projectId,
      message: message
    });
  }

  async function fetchSystemLogs() {
    const consoleEl = document.getElementById("system-log-console");
    if (!consoleEl) return;
    try {
      const qs = new URLSearchParams({
        limit: "200",
        level: currentLogLevelFilter,
        category: currentLogCatFilter
      });
      const res = await fetch(`/api/logs?${qs.toString()}`);
      if (!res.ok) return;
      const data = await res.json();
      latestLogEntriesCache = data.entries || [];
      latestLogPathsCache = data.log_paths || null;
      const lineCntEl = document.getElementById("log-line-count");
      if (lineCntEl) lineCntEl.innerText = `${latestLogEntriesCache.length} dòng`;

      if (latestLogEntriesCache.length === 0) {
        consoleEl.innerHTML = `<div class="dx-time">Chưa có bản ghi nhật ký nào khớp bộ lọc.</div>`;
        return;
      }

      const wasAtBottom = consoleEl.scrollHeight - consoleEl.scrollTop - consoleEl.clientHeight < 60;
      consoleEl.innerHTML = latestLogEntriesCache.map((e) => formatLogEntryHtml(e)).join("");

      if (isTerminalAutoScroll && wasAtBottom) {
        consoleEl.scrollTop = consoleEl.scrollHeight;
      }
    } catch (e) {
      // Bỏ qua nếu server đang bận
    }
  }

  async function triggerInstallMissingLibs() {
    const btn = document.getElementById("btn-install-missing-libs");
    const origHtml = btn ? btn.innerHTML : "";
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = `<span class="material-symbols-outlined animate-spin">progress_activity</span>Đang cài…`;
    }
    appendInstantLogToUI("⚡ Đang gửi yêu cầu kiểm tra và cài đặt các thư viện thiếu / PyTorch CUDA...", "SYSTEM", "INFO");
    try {
      const res = await fetch("/api/diagnostics/install-missing?install_cuda=true", { method: "POST" });
      const data = await res.json();
      alert(data.message || "Đã bắt đầu kiểm tra và cài đặt thư viện trong nền. Vui lòng theo dõi bảng Nhật Ký Hệ Thống!");
      await fetchSystemLogs();
    } catch (e) {
      alert("Lỗi khi gọi cài đặt thư viện: " + e.message);
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = origHtml;
      }
    }
  }

  async function runSystemDiagnosticsUI(silentOnStartup = false) {
    const btn = document.getElementById("btn-run-diagnostics");
    const detailsListEl = document.getElementById("diag-details-list");
    const passCounterEl = document.getElementById("diag-pass-counter");
    const origBtnHtml = btn ? btn.innerHTML : "";

    if (!silentOnStartup && btn) {
      btn.disabled = true;
      btn.innerHTML = `<span class="material-symbols-outlined animate-spin">progress_activity</span>Đang kiểm tra…`;
    }

    try {
      const res = await fetch("/api/diagnostics");
      const data = await res.json();
      const checks = data.checks || [];
      const missingReqs = data.missing_requirements || [];

      const okCount = checks.filter(c => c.status === "OK").length;
      if (passCounterEl && checks.length > 0) {
        passCounterEl.innerText = `Đạt ${okCount}/${checks.length}`;
      }

      if (detailsListEl && checks.length > 0) {
        const row = (cls, iconName, title, detail) =>
          `<div class="dx-check ${cls}"><span class="material-symbols-outlined">${iconName}</span><div>${escapeHtml(title)}<small>${escapeHtml(detail)}</small></div></div>`;
        const missingHtml = missingReqs.length > 0
          ? missingReqs.map((r) => row("missing", "download", r.title, r.reason)).join("")
          : "";
        detailsListEl.innerHTML = missingHtml + checks.map((c) => {
          if (c.status === "OK") return row("", "check_circle", c.name, c.detail);
          if (c.status === "WARN") return row("warn", "warning", c.name, c.detail);
          return row("bad", "error", c.name, c.detail);
        }).join("");      }

      await fetchSystemLogs();
    } catch (e) {
      // Giữ nguyên khung kết quả để lần kiểm tra sau vẫn hiện được.
      if (detailsListEl && !silentOnStartup) {
        detailsListEl.innerHTML = `<div class="dx-bad">Không kết nối được tới app để kiểm tra: ${escapeHtml(e.message)}</div>`;
      }
    } finally {
      if (btn && !silentOnStartup) {
        btn.disabled = false;
        btn.innerHTML = origBtnHtml;
      }
    }
  }

  function setupSystemLogsAndDiagnostics() {
    const diagBtn = document.getElementById("btn-run-diagnostics");
    if (diagBtn) {
      diagBtn.addEventListener("click", () => runSystemDiagnosticsUI(false));
    }

    const installLibsBtn = document.getElementById("btn-install-missing-libs");
    if (installLibsBtn) {
      installLibsBtn.addEventListener("click", triggerInstallMissingLibs);
    }

    const openLogsBtn = document.getElementById("btn-open-logs-folder");
    if (openLogsBtn) {
      openLogsBtn.addEventListener("click", async () => {
        const dirPath = (latestLogPathsCache && latestLogPathsCache.logs_dir) ? latestLogPathsCache.logs_dir : "logs";
        await openSystemFolder(dirPath);
      });
    }

    const copyLogsBtn = document.getElementById("btn-copy-logs");
    if (copyLogsBtn) {
      copyLogsBtn.addEventListener("click", () => {
        const text = latestLogEntriesCache
          .map((e) => `[${e.timestamp}] [${e.level}/${e.category}]${e.project_id ? " [" + e.project_id + "]" : ""} ${e.message}`)
          .join("\n");
        navigator.clipboard.writeText(text || "Không có log");
        const orig = copyLogsBtn.innerHTML;
        copyLogsBtn.innerHTML = `<span class="material-symbols-outlined">check</span>Đã chép`;
        setTimeout(() => { copyLogsBtn.innerHTML = orig; }, 1800);
      });
    }

    const clearLogsBtn = document.getElementById("btn-clear-logs");
    if (clearLogsBtn) {
      clearLogsBtn.addEventListener("click", async () => {
        if (!confirm("Xóa toàn bộ nhật ký, gồm cả file nhật ký trên đĩa?")) return;
        await fetch("/api/logs/clear", { method: "POST" });
        await fetchSystemLogs();
      });
    }

    // Auto-scroll toggle button in Terminal Header
    const autoScrollBtn = document.getElementById("btn-quick-autoscroll");
    const autoScrollLbl = document.getElementById("lbl-autoscroll-state");
    if (autoScrollBtn) {
      autoScrollBtn.addEventListener("click", () => {
        isTerminalAutoScroll = !isTerminalAutoScroll;
        if (autoScrollLbl) autoScrollLbl.innerText = `Tự cuộn: ${isTerminalAutoScroll ? "bật" : "tắt"}`;
        autoScrollBtn.setAttribute("aria-pressed", isTerminalAutoScroll ? "true" : "false");
      });
    }

    // Terminal Quick Command Injection Bar
    const termInput = document.getElementById("terminal-quick-input");
    const termExecBtn = document.getElementById("btn-terminal-exec");

    async function runTerminalQuickCommand() {
      if (!termInput) return;
      const cmd = termInput.value.trim() || "status";
      termInput.value = "";
      if (termExecBtn) termExecBtn.disabled = true;
      try {
        const res = await fetch("/api/diagnostics/exec-cmd", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ command: cmd })
        });
        const data = await res.json().catch(() => ({}));
        if (data && data.output) {
          await fetchSystemLogs();
        }
      } catch (e) {
        appendInstantLogToUI(`Lỗi thực thi lệnh '${cmd}': ${e.message}`, "SYSTEM", "ERROR");
      } finally {
        if (termExecBtn) termExecBtn.disabled = false;
      }
    }

    if (termExecBtn) {
      termExecBtn.addEventListener("click", runTerminalQuickCommand);
    }
    if (termInput) {
      termInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          runTerminalQuickCommand();
        }
      });
    }

    document.querySelectorAll(".log-filter-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        markActive(document.querySelectorAll(".log-filter-btn"), (b) => b === btn);
        const f = btn.dataset.filter !== undefined ? btn.dataset.filter : "";
        if (f === "ERROR") {
          currentLogLevelFilter = "ERROR";
          currentLogCatFilter = "ALL";
        } else if (f === "ADAS") {
          currentLogLevelFilter = "ALL";
          currentLogCatFilter = "SCRIPT";
        } else if (f === "RENDER") {
          currentLogLevelFilter = "ALL";
          currentLogCatFilter = "VIDEO";
        } else if (f === "VOICE") {
          currentLogLevelFilter = "ALL";
          currentLogCatFilter = "VOICE";
        } else {
          currentLogLevelFilter = btn.dataset.level || "ALL";
          currentLogCatFilter = btn.dataset.cat || "ALL";
        }
        fetchSystemLogs();
      });
    });

    fetchSystemLogs();
    setInterval(fetchSystemLogs, 2500);
    setTimeout(() => runSystemDiagnosticsUI(true), 1500);
  }

  let voicePresetsCache = [];

  async function setupVoiceSelectorAndTuning() {
    const mainSel = document.getElementById("voice-preset-select");
    const adasSel = document.getElementById("adas-voice-select");
    const descEl = document.getElementById("voice-preset-desc") || document.getElementById("voice-desc-hint");
    const slidersBox = document.getElementById("voice-tuning-sliders");

    const speedRange = document.getElementById("voice-speed-range");
    const pitchRange = document.getElementById("voice-pitch-range");
    const intoRange = document.getElementById("voice-intonation-range");
    const pauseRange = document.getElementById("voice-pause-range");

    const speedVal = document.getElementById("voice-speed-val") || document.getElementById("lbl-voice-speed");
    const pitchVal = document.getElementById("voice-pitch-val") || document.getElementById("lbl-voice-pitch");
    const intoVal = document.getElementById("voice-intonation-val") || document.getElementById("lbl-voice-intonation");
    const pauseVal = document.getElementById("voice-pause-val") || document.getElementById("lbl-voice-pause");

    const previewBtn = document.getElementById("btn-preview-voice");
    const resetDramaBtn = document.getElementById("btn-reset-drama-voice");
    const audioPlayer = document.getElementById("voice-preview-player");
    const srvBtn1 = document.getElementById("btn-gpu-server-1");
    const srvBtn2 = document.getElementById("btn-gpu-server-2");
    const balancerBadge = document.getElementById("gpu-balancer-badge");

    // Mini Preview Player Bar elements
    const btnMiniPlay = document.getElementById("btn-mini-voice-play");
    const miniPlayIcon = document.getElementById("mini-voice-play-icon");
    const miniProgressFill = document.getElementById("voice-mini-progress-fill");
    const miniTimeCur = document.getElementById("voice-mini-time-cur");
    const miniTimeDur = document.getElementById("voice-mini-time-dur");

    function formatShortAudioTime(sec) {
      const s = Math.max(0, Math.floor(sec || 0));
      const mm = String(Math.floor(s / 60)).padStart(2, "0");
      const ss = String(s % 60).padStart(2, "0");
      return `${mm}:${ss}`;
    }

    if (audioPlayer) {
      audioPlayer.addEventListener("loadedmetadata", () => {
        if (miniTimeDur && isFinite(audioPlayer.duration)) {
          miniTimeDur.innerText = formatShortAudioTime(audioPlayer.duration);
        }
      });
      audioPlayer.addEventListener("timeupdate", () => {
        const dur = audioPlayer.duration || 1;
        const cur = audioPlayer.currentTime || 0;
        const pct = Math.max(0, Math.min(100, (cur / dur) * 100));
        if (miniProgressFill) miniProgressFill.style.width = `${pct}%`;
        if (miniTimeCur) miniTimeCur.innerText = formatShortAudioTime(cur);
      });
      audioPlayer.addEventListener("play", () => {
        if (miniPlayIcon) miniPlayIcon.innerText = "pause";
      });
      audioPlayer.addEventListener("pause", () => {
        if (miniPlayIcon) miniPlayIcon.innerText = "play_arrow";
      });
      audioPlayer.addEventListener("ended", () => {
        if (miniPlayIcon) miniPlayIcon.innerText = "play_arrow";
        if (miniProgressFill) miniProgressFill.style.width = "100%";
      });
    }

    if (btnMiniPlay) {
      btnMiniPlay.addEventListener("click", () => {
        if (audioPlayer && audioPlayer.src) {
          if (audioPlayer.paused) {
            audioPlayer.play().catch(() => {});
          } else {
            audioPlayer.pause();
          }
        } else if (previewBtn) {
          previewBtn.click();
        }
      });
    }

    function applyServerButtonsUI(serverMode, statusData) {
      activeGpuServerMode = serverMode || "voicevox_gpu";
      const isOmni = activeGpuServerMode === "omnivoice_gpu";
      const hw = (statusData && statusData.hardware_load) ? statusData.hardware_load : null;

      if (srvBtn1) {
        if (!isOmni) {
          srvBtn1.className = "gpu-server-btn active group relative p-3.5 rounded-xl bg-primary-container/10 border-2 border-primary-container text-left transition-all shadow-[0_0_20px_rgba(0,230,118,0.12)]";
        } else {
          srvBtn1.className = "gpu-server-btn group relative p-3.5 rounded-xl bg-surface-container-low hover:bg-surface-container border border-outline-variant/30 hover:border-primary-container/50 text-left transition-all";
        }
      }
      if (srvBtn2) {
        if (isOmni) {
          srvBtn2.className = "gpu-server-btn active group relative p-3.5 rounded-xl bg-secondary-container/10 border-2 border-secondary-container text-left transition-all shadow-[0_0_20px_rgba(0,210,255,0.12)]";
        } else {
          srvBtn2.className = "gpu-server-btn group relative p-3.5 rounded-xl bg-surface-container-low hover:bg-surface-container border border-outline-variant/30 hover:border-secondary-container/50 text-left transition-all";
        }
      }
      if (balancerBadge && hw) {
        balancerBadge.innerText = `TỰ CÂN ĐỐI 90%: GPU ${Math.round(hw.gpu_percent || 0)}% • CPU ${Math.round(hw.cpu_percent || 0)}%`;
      }
    }

    function applyConfigToUI(cfg, presets, statusData = null) {
      if (!cfg) return;
      const presetId = cfg.selected_preset_id || "04_mx_ong_gia_padre_implacable";
      setSelectValueSafe(mainSel, presetId);
      setSelectValueSafe(adasSel, presetId);

      const effPresetId = (mainSel && mainSel.value) || (adasSel && adasSel.value) || presetId;
      const presetObj = (presets || voicePresetsCache).find((p) => p.id === effPresetId) || null;
      if (descEl && presetObj && presetObj.description) {
        descEl.innerText = presetObj.description;
      }

      applyServerButtonsUI("omnivoice_gpu", statusData);

      if (slidersBox) {
        slidersBox.style.opacity = "1";
        slidersBox.style.pointerEvents = "auto";
      }

      const sp = Number(cfg.speedScale ?? 1.00).toFixed(2);
      const vol = Number(cfg.volumeScale ?? 1.00).toFixed(2);
      const it = Number(cfg.intonationScale ?? 0.95).toFixed(2);
      const pa = Number(cfg.pauseLengthScale ?? 1.12).toFixed(2);

      if (speedRange) speedRange.value = sp;
      if (pitchRange) pitchRange.value = vol;
      if (intoRange) intoRange.value = it;
      if (pauseRange) pauseRange.value = pa;

      if (speedVal) speedVal.innerText = `${sp}x`;
      if (pitchVal) pitchVal.innerText = `${Math.round(Number(vol) * 100)}%`;
      if (intoVal) intoVal.innerText = it;
      if (pauseVal) pauseVal.innerText = `${pa}x`;
    }

    async function saveVoiceSettings(payload) {
      try {
        const res = await fetch("/api/voice-engine/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (data && data.config) {
          applyConfigToUI(data.config, voicePresetsCache, data.status || null);
        }
      } catch (e) {}
    }

    async function switchGpuVoiceServer(targetServerMode) {
      const targetBtn = targetServerMode === "omnivoice_gpu" ? srvBtn2 : srvBtn1;
      if (targetBtn) {
        targetBtn.disabled = true;
      }
      try {
        const res = await fetch("/api/voice-engine/switch-server", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ active_gpu_server: "omnivoice_gpu", activate_server_now: true })
        });
        const data = await res.json();
        if (data && data.config) {
          applyConfigToUI(data.config, voicePresetsCache, data.status || null);
          appendInstantLogToUI(
            "🟢 Đã kích hoạt VoiceStudio Clone (Kho_Voice)!",
            "VOICE",
            "INFO"
          );
        }
      } catch (e) {
        alert("Lỗi chuyển đổi VoiceStudio: " + e.message);
      } finally {
        if (targetBtn) targetBtn.disabled = false;
      }
    }

    if (srvBtn1) {
      srvBtn1.addEventListener("click", () => switchGpuVoiceServer("omnivoice_gpu"));
    }
    if (srvBtn2) {
      srvBtn2.addEventListener("click", () => switchGpuVoiceServer("omnivoice_gpu"));
    }

    try {
      const res = await fetch("/api/voice-engine/status");
      const data = await res.json();
      voicePresetsCache = data.presets || [];
      if (voicePresetsCache.length > 0) {
        populateVoicePresetSelects(voicePresetsCache, data.config?.selected_preset_id || "");
      }
      applyConfigToUI(data.config, voicePresetsCache, data);
    } catch (e) {}

    async function onPresetSelectChange(selectedId) {
      const preset = voicePresetsCache.find((p) => p.id === selectedId);
      if (!preset) return;
      await saveVoiceSettings({
        active_gpu_server: "omnivoice_gpu",
        selected_preset_id: preset.id,
        engine_mode: "voicestudio_clone",
        speaker_id: preset.speaker_id,
        speedScale: preset.speedScale,
        pitchScale: preset.pitchScale,
        intonationScale: preset.intonationScale,
        pauseLengthScale: preset.pauseLengthScale,
        volumeScale: preset.volumeScale ?? 1.0,
        ref_wav: preset.ref_wav,
        activate_server_now: true
      });
    }

    if (mainSel) {
      mainSel.addEventListener("change", () => onPresetSelectChange(mainSel.value));
    }
    if (adasSel) {
      adasSel.addEventListener("change", () => onPresetSelectChange(adasSel.value));
    }

    function bindSlider(rangeEl, valEl, formatFn, fieldKey) {
      if (!rangeEl) return;
      rangeEl.addEventListener("input", () => {
        if (valEl) valEl.innerText = formatFn(rangeEl.value);
      });
      rangeEl.addEventListener("change", async () => {
        const payload = {};
        payload[fieldKey] = parseFloat(rangeEl.value);
        await saveVoiceSettings(payload);
      });
    }

    bindSlider(speedRange, speedVal, (v) => `${Number(v).toFixed(2)}x`, "speedScale");
    bindSlider(pitchRange, pitchVal, (v) => `${Math.round(Number(v) * 100)}%`, "volumeScale");
    bindSlider(intoRange, intoVal, (v) => Number(v).toFixed(2), "intonationScale");
    bindSlider(pauseRange, pauseVal, (v) => `${Number(v).toFixed(2)}x`, "pauseLengthScale");

    if (resetDramaBtn) {
      resetDramaBtn.addEventListener("click", async () => {
        await onPresetSelectChange("Drama");
      });
    }

    if (previewBtn) {
      previewBtn.addEventListener("click", async () => {
        const origHtml = previewBtn.innerHTML;
        previewBtn.disabled = true;
        previewBtn.innerHTML = `<span class="material-symbols-outlined animate-spin">progress_activity</span>Đang tạo…`;
        try {
          const res = await fetch("/api/voice-engine/preview", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              selected_preset_id: mainSel ? mainSel.value : "04_mx_ong_gia_padre_implacable",
              speedScale: speedRange ? parseFloat(speedRange.value) : 0.94,
              volumeScale: pitchRange ? parseFloat(pitchRange.value) : 1.05,
              intonationScale: intoRange ? parseFloat(intoRange.value) : 0.95,
              pauseLengthScale: pauseRange ? parseFloat(pauseRange.value) : 1.12,
            }),
          });
          const data = await res.json();
          if (!res.ok) {
            alert(data.detail || "Không thể tạo âm thanh nghe thử!");
            return;
          }
          if (audioPlayer && data.audio_url) {
            audioPlayer.src = data.audio_url;
            audioPlayer.play().catch(() => {});
          }
        } catch (e) {
          alert("Lỗi nghe thử giọng: " + e.message);
        } finally {
          previewBtn.disabled = false;
          previewBtn.innerHTML = origHtml;
        }
      });
    }
  }

  function setupWindowCloseAutoShutdown() {
    // Báo ngay khi cửa sổ mở (hoặc F5 tải lại) để hủy lệnh tắt nếu người dùng chỉ bấm F5
    fetch("/api/app/heartbeat-alive", { method: "POST" }).catch(() => {});

    let closeSent = false;
    const sendCloseSignal = () => {
      if (closeSent || window.__isRestartingForUpdate) return;
      closeSent = true;
      try {
        if (navigator.sendBeacon) {
          navigator.sendBeacon("/api/app/window-closed", new Blob(["{}"], { type: "application/json" }));
        } else {
          fetch("/api/app/window-closed", { method: "POST", keepalive: true }).catch(() => {});
        }
      } catch (e) {}
    };

    window.addEventListener("pagehide", sendCloseSignal);
    window.addEventListener("beforeunload", sendCloseSignal);
  }

  function setupGithubOtaAutoUpdater() {
    const verBadge = document.getElementById("app-version-badge");
    const btnCheck = document.getElementById("btn-check-update-header");
    const iconCheck = document.getElementById("icon-check-update-header");
    const textCheck = document.getElementById("text-check-update-header");
    const btnApplyHeader = document.getElementById("btn-apply-update-header");
    const textApplyHeader = document.getElementById("btn-apply-update-header-text");

    const btnCheckNav = document.getElementById("btn-check-update-nav");
    const iconCheckNav = document.getElementById("icon-check-update-nav");
    const textCheckNav = document.getElementById("text-check-update-nav");
    const btnApplyNav = document.getElementById("btn-apply-update-nav");
    const textApplyNav = document.getElementById("btn-apply-update-nav-text");

    const bannerEl = document.getElementById("ota-update-banner");
    const bannerVerTag = document.getElementById("ota-banner-ver-tag");
    const bannerMsg = document.getElementById("ota-banner-msg");
    const btnBannerApply = document.getElementById("btn-ota-banner-apply");
    const textBannerApply = document.getElementById("btn-ota-banner-apply-text");
    const btnBannerDismiss = document.getElementById("btn-ota-banner-dismiss");

    let dismissedVersion = sessionStorage.getItem("dismissed_ota_version") || "";
    let latestUpdateInfo = null;
    let isApplyingUpdate = false;

    const renderUpdateUI = (info, isManualCheck = false) => {
      if (!info) return;
      latestUpdateInfo = info;
      const curVer = info.current_version || "V1.0.0";
      const newVer = info.latest_version || curVer;
      const hasUpdate = !!info.update_available;

      if (verBadge) verBadge.innerText = curVer;
      if (textCheck) {
        textCheck.innerText = hasUpdate ? `Có bản mới: ${newVer}` : `Cập nhật: ${curVer}`;
      }
      if (textCheckNav) {
        textCheckNav.innerText = hasUpdate ? `Có bản mới: ${newVer}` : `Kiểm tra cập nhật (đang dùng ${curVer})`;
      }

      if (hasUpdate) {
        if (btnApplyHeader) {
          btnApplyHeader.classList.remove("hidden");
          btnApplyHeader.classList.add("flex");
        }
        if (textApplyHeader) {
          textApplyHeader.innerText = `Cập nhật lên ${newVer}`;
        }
        if (btnApplyNav) {
          btnApplyNav.classList.remove("hidden");
          btnApplyNav.classList.add("flex");
        }
        if (textApplyNav) {
          textApplyNav.innerText = `Cài bản ${newVer}`;
        }
        if (bannerVerTag) {
          bannerVerTag.innerText = `Bản ${newVer}`;
        }
        if (bannerMsg) {
          const note = info.changelog ? ` — ${info.changelog}` : "";
          bannerMsg.innerText = `Đang dùng ${curVer}${note}`;
          bannerMsg.title = info.changelog || "";
        }
        if (bannerEl && (isManualCheck || dismissedVersion !== `${newVer}_${info.latest_build || ""}`)) {
          bannerEl.classList.remove("hidden");
          bannerEl.classList.add("flex");
        }
        if (isManualCheck) {
          executeApplyUpdate();
        }
      } else {
        if (btnApplyHeader) {
          btnApplyHeader.classList.add("hidden");
          btnApplyHeader.classList.remove("flex");
        }
        if (btnApplyNav) {
          btnApplyNav.classList.add("hidden");
          btnApplyNav.classList.remove("flex");
        }
        if (bannerEl) {
          bannerEl.classList.add("hidden");
          bannerEl.classList.remove("flex");
        }
        if (isManualCheck) {
          if (info.success === false && info.error) {
            alert(`⚠️ Không thể kiểm tra cập nhật lúc này:\n${info.error}`);
          } else if (confirm(`✅ Máy của bạn đang ở phiên bản ${curVer} (Build #${info.current_build || 104}).\n\nBạn có muốn tải và đồng bộ lại mã nguồn mới nhất của bản ${newVer} từ GitHub ngay bây giờ không?`)) {
            executeApplyUpdate();
          }
        }
      }
    };

    const checkUpdateNow = async (forceRefresh = false, isManual = false) => {
      if (isApplyingUpdate) return;
      if (isManual) {
        if (iconCheck) iconCheck.classList.add("animate-spin");
        if (iconCheckNav) iconCheckNav.classList.add("animate-spin");
      }
      try {
        const res = await fetch(`/api/update/check?force=${forceRefresh ? "true" : "false"}`);
        if (res.ok) {
          const data = await res.json();
          renderUpdateUI(data, isManual);
        } else {
          // Dự phòng trực tiếp tới GitHub nếu tiến trình server cũ chưa khởi động lại
          const ghRes = await fetch(`https://raw.githubusercontent.com/phamngocthu661-lang/studio-render-tong-hop/main/version.json?t=${Date.now()}`);
          if (ghRes.ok) {
            const ghData = await ghRes.json();
            const curVer = (verBadge && verBadge.innerText.trim()) || "V1.0.0";
            const latestVer = ghData.version || "V1.0.0";
            const latestBuild = Number(ghData.build_number || 100);
            renderUpdateUI({
              success: true,
              update_available: latestVer !== curVer,
              current_version: curVer,
              latest_version: latestVer,
              changelog: ghData.changelog || ""
            }, isManual);
          }
        }
      } catch (e) {
        if (isManual) {
          alert("Không thể kết nối kiểm tra cập nhật: " + e.message);
        }
      } finally {
        if (isManual) {
          if (iconCheck) iconCheck.classList.remove("animate-spin");
          if (iconCheckNav) iconCheckNav.classList.remove("animate-spin");
        }
      }
    };

    const showFullResetOverlay = (titleText, subText) => {
      let ov = document.getElementById("ota-full-reset-overlay");
      if (!ov) {
        ov = document.createElement("div");
        ov.id = "ota-full-reset-overlay";
        ov.className = "ui-wait";
        ov.setAttribute("role", "alert");
        ov.innerHTML = `<div><span class="material-symbols-outlined">progress_activity</span><strong id="ota-reset-title"></strong><p id="ota-reset-sub"></p></div>`;
        document.body.appendChild(ov);
      }
      const tEl = document.getElementById("ota-reset-title");
      const sEl = document.getElementById("ota-reset-sub");
      if (tEl) tEl.innerText = titleText;
      if (sEl) sEl.innerText = subText;
    };

    const removeFullResetOverlay = () => {
      const ov = document.getElementById("ota-full-reset-overlay");
      if (ov) ov.remove();
    };

    const executeApplyUpdate = async () => {
      if (isApplyingUpdate) return;
      const targetVer = (latestUpdateInfo && latestUpdateInfo.latest_version) || "mới nhất";
      const curVer = (latestUpdateInfo && latestUpdateInfo.current_version) || "V1.0.0";
      const note = (latestUpdateInfo && latestUpdateInfo.changelog)
        ? `\n\n📋 Nội dung nâng cấp:\n${latestUpdateInfo.changelog}`
        : "";

      if (!confirm(`🚀 Bạn có muốn tự động tải bản cập nhật [${targetVer}], đóng toàn bộ tác vụ đang chạy và RESET khởi động lại ứng dụng hoàn toàn không?${note}\n\n(Toàn bộ kịch bản, Checkpoint đang render dở, kho Stock và cấu hình của bạn được giữ nguyên 100%)`)) {
        return;
      }

      isApplyingUpdate = true;
      window.__isRestartingForUpdate = true;
      if (btnBannerApply) btnBannerApply.disabled = true;
      if (btnApplyHeader) btnApplyHeader.disabled = true;
      if (btnApplyNav) btnApplyNav.disabled = true;
      if (textBannerApply) textBannerApply.innerText = "Đang cập nhật…";
      if (textApplyHeader) textApplyHeader.innerText = "Đang cập nhật…";
      if (textApplyNav) textApplyNav.innerText = "Đang cập nhật…";

      showFullResetOverlay(
        `Đang đóng toàn bộ tác vụ & tải bản cập nhật ${targetVer}...`,
        "Hệ thống đang dừng sạch các tiến trình FFmpeg, Voice Engine (run.exe), AI và tải mã nguồn mới nhất từ GitHub. Vui lòng đợi trong giây lát..."
      );

      try {
        const res = await fetch("/api/update/apply?restart=true", { method: "POST" });
        let data = null;
        if (res.status === 404) {
          data = { success: true, restarting: false, old_version: curVer, new_version: targetVer };
        } else {
          data = await res.json();
        }
        if ((res.status !== 404 && !res.ok) || !data || !data.success) {
          window.__isRestartingForUpdate = false;
          removeFullResetOverlay();
          alert(`❌ Cập nhật thất bại: ${(data && data.error) || "Lỗi không xác định"}`);
          return;
        }
        const buildTag = data.build_number ? ` (Build #${data.build_number})` : "";
        if (textBannerApply) textBannerApply.innerText = `Đã lên ${data.new_version}`;
        if (textApplyHeader) textApplyHeader.innerText = `Đã lên ${data.new_version}`;
        if (textApplyNav) textApplyNav.innerText = `Đã lên ${data.new_version}`;

        showFullResetOverlay(
          `✅ Đã nâng cấp lên ${data.new_version}${buildTag}! Đang Reset khởi động lại ứng dụng...`,
          "Toàn bộ tác vụ cũ đã được đóng sạch. Ứng dụng đang tắt tiến trình cũ và tự động bật lại cửa sổ mới hoàn toàn trong vài giây..."
        );

        // Chờ tiến trình Server cũ tắt hẳn (2.2s), sau đó kiểm tra tới khi Server mới bật lên thì nạp lại trang
        setTimeout(() => {
          let attempts = 0;
          const pollTimer = setInterval(async () => {
            attempts += 1;
            try {
              const ping = await fetch("/api/update/status?_t=" + Date.now(), { cache: "no-store" });
              if (ping.ok) {
                clearInterval(pollTimer);
                window.location.replace("/?v=" + Date.now());
              }
            } catch (err) {
              // Server đang trong quá trình khởi động lại
            }
            if (attempts > 35) {
              clearInterval(pollTimer);
              window.location.replace("/?v=" + Date.now());
            }
          }, 800);
        }, 2200);
      } catch (e) {
        window.__isRestartingForUpdate = false;
        removeFullResetOverlay();
        alert("❌ Lỗi khi tải bản cập nhật: " + e.message);
      } finally {
        isApplyingUpdate = false;
        if (btnBannerApply) btnBannerApply.disabled = false;
        if (btnApplyHeader) btnApplyHeader.disabled = false;
        if (btnApplyNav) btnApplyNav.disabled = false;
      }
    };

    if (btnCheck) {
      btnCheck.addEventListener("click", () => {
        checkUpdateNow(true, true);
      });
    }
    if (btnCheckNav) {
      btnCheckNav.addEventListener("click", () => {
        checkUpdateNow(true, true);
      });
    }
    if (btnApplyHeader) {
      btnApplyHeader.addEventListener("click", executeApplyUpdate);
    }
    if (btnApplyNav) {
      btnApplyNav.addEventListener("click", executeApplyUpdate);
    }
    if (btnBannerApply) {
      btnBannerApply.addEventListener("click", executeApplyUpdate);
    }
    if (btnBannerDismiss) {
      btnBannerDismiss.addEventListener("click", () => {
        if (latestUpdateInfo && latestUpdateInfo.latest_version) {
          dismissedVersion = `${latestUpdateInfo.latest_version}_${latestUpdateInfo.latest_build || ""}`;
          sessionStorage.setItem("dismissed_ota_version", dismissedVersion);
        }
        if (bannerEl) {
          bannerEl.classList.add("hidden");
          bannerEl.classList.remove("flex");
        }
      });
    }

    // Kiểm tra ngay khi mở ứng dụng và tự động kiểm tra định kỳ mỗi 2 phút
    checkUpdateNow(false, false);
    setInterval(() => {
      checkUpdateNow(false, false);
    }, 120000);
  }

  function setupPerformanceModeSelector() {
    let currentPerfMode = localStorage.getItem("studio_perf_mode") || "full_100";

    const applyPerfModeUI = (mode) => {
      const is70 = mode === "work_70";
      currentPerfMode = is70 ? "work_70" : "full_100";
      localStorage.setItem("studio_perf_mode", currentPerfMode);

      document.querySelectorAll(".perf-mode-btn").forEach((btn) => {
        const active = btn.dataset.perfMode === currentPerfMode;
        if (active) {
          btn.className = "perf-mode-btn active whitespace-nowrap flex items-center gap-1 px-2.5 py-1 rounded bg-primary-container text-on-primary-fixed font-label-md text-[11px] font-bold shadow-[0_0_10px_rgba(0,255,135,0.35)] transition-all";
        } else {
          btn.className = "perf-mode-btn whitespace-nowrap flex items-center gap-1 px-2.5 py-1 rounded bg-transparent hover:bg-surface-container-high text-on-surface-variant hover:text-on-surface font-label-md text-[11px] font-semibold transition-all";
        }
      });

      markActive(document.querySelectorAll(".perf-mode-card"), (card) => card.dataset.perfMode === currentPerfMode);

      const balancerBadge = document.getElementById("gpu-balancer-badge");
      if (balancerBadge) {
        balancerBadge.innerText = is70
          ? "💼 Chế độ 70% (Vừa làm việc khác): Giới hạn ~70% GPU & CPU (3 Video • 5 AI)"
          : "⚡ Chế độ Full 100%: Mục tiêu ~90% GPU & CPU (5 Video • 15 AI)";
      }
    };

    const setPerfMode = async (targetMode, notifyUser = true) => {
      const norm = targetMode === "work_70" ? "work_70" : "full_100";
      applyPerfModeUI(norm);
      try {
        await fetch("/api/performance-mode", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mode: norm }),
        });
      } catch (e) {}
      if (notifyUser) {
        appendInstantLogToUI(
          norm === "work_70"
            ? "💼 Đã bật Chức năng 2: Chạy 70% Công Suất (Tối đa 5 luồng AI [1 tab/Acc] • 3 video • Giới hạn 70% CPU/GPU) — Vừa chạy vừa làm việc khác mượt mà!"
            : "🔥 Đã bật Chức năng 1: Chạy Full 100% Công Suất (Ngưỡng 90% CPU/GPU • Tối đa 5 video • 15 luồng AI [5 Acc × 3 tab])!",
          "SYSTEM",
          "INFO"
        );
      }
    };

    document.querySelectorAll(".perf-mode-btn, .perf-mode-card").forEach((el) => {
      el.addEventListener("click", () => {
        const m = el.dataset.perfMode || "full_100";
        setPerfMode(m, true);
      });
    });

    // Đồng bộ trạng thái ban đầu giữa Giao diện và Server
    const explicitLocalMode = localStorage.getItem("studio_perf_mode");
    applyPerfModeUI(currentPerfMode);
    if (explicitLocalMode === "work_70" || explicitLocalMode === "full_100") {
      setPerfMode(explicitLocalMode, false);
    } else {
      fetch("/api/performance-mode")
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {
          if (d && d.mode) {
            applyPerfModeUI(d.mode);
          }
        })
        .catch(() => {});
    }
  }

  function setupSkill04InteractivePreview() {
    const previewContainer = document.getElementById("preview-container");
    const greenStage = document.getElementById("preview-green-layers-stage");
    const scriptCharBox = document.getElementById("preview-script-char-box");
    const karaokeSubBox = document.getElementById("preview-karaoke-sub-box");
    const karaokeWordsEl = document.getElementById("preview-karaoke-words");
    const karaokePosTag = document.getElementById("preview-karaoke-pos-tag");

    const greenLibSelectTop = document.getElementById("green-lib-select-top");
    const addGreenBtnTop = document.getElementById("btn-add-green-layer-top");
    const pickGreenToPreviewBtn = document.getElementById("btn-pick-green-to-preview");
    const greenFileUploadInput = document.getElementById("green-file-upload-input");
    const openGreenFolderBtn = document.getElementById("btn-open-green-icons-folder");
    const stackListEl = document.getElementById("green-layers-stack-list");
    const countLabelEl = document.getElementById("green-layers-count-label");
    const saveLayoutBtnTop = document.getElementById("btn-save-video-layout-top");
    const saveMsgEl = document.getElementById("video-layout-save-msg");

    // Điều khiển cỡ chữ Phụ đề Karaoke (Font Size px)
    const karaokeFontsizeRange = document.getElementById("karaoke-fontsize-range");
    const karaokeFontsizeInput = document.getElementById("karaoke-fontsize-input");
    const btnSubFontDec = document.getElementById("btn-sub-font-dec");
    const btnSubFontInc = document.getElementById("btn-sub-font-inc");
    const karaokeMaxwordsInput = document.getElementById("karaoke-maxwords-input");

    const propX = document.getElementById("layer-prop-x");
    const propY = document.getElementById("layer-prop-y");
    const propW = document.getElementById("layer-prop-w");
    const propH = document.getElementById("layer-prop-h");
    const propOpacity = document.getElementById("layer-prop-opacity");
    const propOpacityVal = document.getElementById("layer-prop-opacity-val");
    const stockDarkenRange = document.getElementById("stock-darken-range");
    const stockDarkenVal = document.getElementById("stock-darken-val");
    const stockDarkenOverlay = document.getElementById("preview-stock-darken-overlay");
    const selectedTitleEl = document.getElementById("selected-layer-title");
    const selectedZBadgeEl = document.getElementById("selected-layer-z-badge");

    // Nút nạp giọng mẫu mới vào VoiceStudio (Kho_Voice) bằng hộp thoại trình duyệt trực tiếp
    const importVoiceBtn = document.getElementById("btn-import-voice-sample");
    const voiceSampleUploadInput = document.getElementById("voice-sample-upload-input");
    if (importVoiceBtn && voiceSampleUploadInput) {
      importVoiceBtn.addEventListener("click", () => {
        voiceSampleUploadInput.value = "";
        voiceSampleUploadInput.click();
      });
      voiceSampleUploadInput.addEventListener("change", async (ev) => {
        const file = ev.target.files && ev.target.files[0];
        if (!file) return;
        const origHtml = importVoiceBtn.innerHTML;
        importVoiceBtn.disabled = true;
        importVoiceBtn.innerText = "Đang thêm…";
        try {
          const res = await fetch("/api/voice-engine/upload-sample", {
            method: "POST",
            headers: {
              "Content-Type": "application/octet-stream",
              "X-File-Name": encodeURIComponent(file.name),
            },
            body: file,
          });
          const data = await res.json();
          if (res.ok && data.success) {
            appendInstantLogToUI(`🎙️ Đã nạp mẫu giọng Clone mới vào Kho_Voice: ${data.selected_preset_id}`, "VOICE", "INFO");
            if (data.status && Array.isArray(data.status.presets)) {
              voicePresetsCache = data.status.presets;
              populateVoicePresetSelects(voicePresetsCache, data.selected_preset_id || "");
            } else {
              setSelectValueSafe(document.getElementById("voice-preset-select"), data.selected_preset_id);
              setSelectValueSafe(document.getElementById("adas-voice-select"), data.selected_preset_id);
            }
          }
        } catch (err) {
          console.error(err);
        } finally {
          importVoiceBtn.disabled = false;
          importVoiceBtn.innerHTML = origHtml;
        }
      });
    }

    const openKhoVoiceBtn = document.getElementById("btn-open-kho-voice-dir");
    if (openKhoVoiceBtn) {
      openKhoVoiceBtn.addEventListener("click", () => openSystemFolder("Kho_Voice"));
    }

    if (openGreenFolderBtn) {
      openGreenFolderBtn.addEventListener("click", () => openSystemFolder("Kho_Green"));
    }

    // Trạng thái bố cục chuẩn 1920x1080 (đồng bộ 100% giữa Frontend và Backend, tách riêng theo từng Key)
    let currentPreviewChannelKey = window.currentActiveChannelKey || "padre_mx";
    let layoutState = {
      channel_key: currentPreviewChannelKey,
      canvas_width: 1920,
      canvas_height: 1080,
      stock_darken: { brightness: -0.12, contrast: 1.05, saturation: 0.92 },
      subtitle_karaoke: { enabled: true, x: 70, y: 910, width: 1340, height: 110, fontSize: 52, font_size: 52, maxWordsPerLine: 10, max_words_per_line: 10, maxCharsPerLine: 52 },
      script_character_green: { enabled: true, x: 1410, y: 300, width: 490, height: 780, opacity: 0.90, snapBottom: true, locked_bottom: true },
      green_video_layers: [
        { id: "layer_nen_den", name: "NÈN DEN.jpg", file: "NÈN DEN.jpg", enabled: true, x: 0, y: 830, width: 1920, height: 250, opacity: 0.78, zIndex: 10, chromaKey: false, keyColor: "#00FF00" },
        { id: "layer_song_am", name: "SONG6.mp4", file: "SONG6.mp4", enabled: true, x: 55, y: 205, width: 310, height: 125, opacity: 0.95, zIndex: 20, chromaKey: true, keyColor: "#00FF00" },
        { id: "layer_nut_sub", name: "SUB.mp4", file: "SUB.mp4", enabled: true, x: 45, y: 45, width: 330, height: 145, opacity: 1.0, zIndex: 30, chromaKey: true, keyColor: "#00FF00" },
      ],
    };

    function syncPreviewChannelTabUI() {
      markActive(document.querySelectorAll(".preview-key-tab-btn"), (btn) => btn.getAttribute("data-preview-key") === currentPreviewChannelKey);
      const lbl = document.getElementById("preview-active-channel-file-label");
      if (lbl) {
        lbl.textContent = currentPreviewChannelKey === "mafia"
          ? "video_layout_mafia.json (Không dùng ảnh Green KB)"
          : currentPreviewChannelKey === "homeless"
          ? "video_layout_homeless.json (Không dùng ảnh Green KB)"
          : "video_layout_padre_mx.json (Có ảnh Green KB)";
      }
    }

    window.switchPreviewChannelKey = function (channelKey) {
      const rawK = String(channelKey || "").toLowerCase();
      const norm = rawK.includes("mafia") ? "mafia" : (rawK.includes("homeless") ? "homeless" : "padre_mx");
      currentPreviewChannelKey = norm;
      syncPreviewChannelTabUI();
      fetch(`/api/video-layout?channel_key=${encodeURIComponent(norm)}`)
        .then((r) => (r.ok ? r.json() : null))
        .then((data) => {
          if (data && data.layout) {
            normalizeIncomingLayout(data.layout);
          }
          if (data && Array.isArray(data.green_library)) {
            greenLibraryItems = data.green_library;
            populateGreenLibraryDropdown();
          }
          if ((norm === "homeless" || norm === "mafia") && selectedTarget.type === "script_char") {
            selectedTarget = { type: "karaoke_sub" };
          }
          refreshAllPreviewUI();
          const keyName = { mafia: "Mafia", homeless: "Homeless" }[norm] || "Mexico";
          showLayoutMsg(`Đang chỉnh kênh ${keyName}${norm === "padre_mx" ? "" : ", không dùng ảnh nhân vật"}. Phần nằm ngoài khung sẽ được cắt khi dựng.`);
        })
        .catch(() => {
          refreshAllPreviewUI();
        });
    };

    document.querySelectorAll(".preview-key-tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const k = btn.getAttribute("data-preview-key");
        if (k) window.switchPreviewChannelKey(k);
      });
    });
    syncPreviewChannelTabUI();

    function showLayoutMsg(text, state = "") {
      if (!saveMsgEl) return;
      saveMsgEl.textContent = text;
      saveMsgEl.dataset.state = state;
    }

    function normalizeIncomingLayout(raw) {
      if (!raw || typeof raw !== "object") return;
      if (raw.channel_key) {
        const rk = String(raw.channel_key).toLowerCase();
        currentPreviewChannelKey = rk.includes("mafia") ? "mafia" : (rk.includes("homeless") ? "homeless" : "padre_mx");
        syncPreviewChannelTabUI();
      }
      layoutState.channel_key = currentPreviewChannelKey;
      const gLayers = Array.isArray(raw.green_video_layers)
        ? raw.green_video_layers
        : Array.isArray(raw.green_layers)
        ? raw.green_layers
        : layoutState.green_video_layers;
      const sChar = raw.script_character_green || raw.script_green_character || layoutState.script_character_green || {};
      const sSub = raw.subtitle_karaoke || raw.karaoke_subtitle || layoutState.subtitle_karaoke || {};
      const sBg = raw.stock_darken || raw.stock_background || layoutState.stock_darken || {};

      const fs = Math.max(20, Math.min(110, Math.round(Number(sSub.fontSize ?? sSub.font_size ?? 52))));
      const mw = Math.max(2, Math.min(20, Math.round(Number(sSub.maxWordsPerLine ?? sSub.max_words_per_line ?? 10))));
      const subW = Math.max(260, Math.min(1880, Math.round(Number(sSub.width ?? 1340))));
      const subH = Math.max(60, Math.min(380, Math.round(Number(sSub.height ?? 110))));
      const subX = Math.max(0, Math.min(1920 - subW, Math.round(Number(sSub.x ?? (sSub.centerX ? sSub.centerX - subW / 2 : 70)))));
      const subY = Math.max(0, Math.min(1080 - subH, Math.round(Number(sSub.y ?? (sSub.centerY ? sSub.centerY - subH / 2 : 910)))));

      const charW = Math.max(120, Math.min(1200, Math.round(Number(sChar.width ?? 490))));
      const charH = Math.max(180, Math.min(1060, Math.round(Number(sChar.height ?? 780))));
      const charX = Math.max(0, Math.min(1920 - charW, Math.round(Number(sChar.x ?? 1410))));
      const charOp = Math.max(0.1, Math.min(1.0, Number(sChar.opacity ?? 0.90)));

      layoutState.green_video_layers = gLayers.map((l, idx) => {
        const lw = Math.max(40, Math.min(3840, Math.round(Number(l.width ?? 330))));
        const lh = Math.max(40, Math.min(2160, Math.round(Number(l.height ?? 145))));
        const lx = Math.max(-lw + 40, Math.min(1920 - 40, Math.round(Number(l.x ?? 45))));
        const ly = Math.max(-lh + 40, Math.min(1080 - 40, Math.round(Number(l.y ?? 45))));
        return {
          ...l,
          id: l.id || `green_layer_${idx + 1}`,
          name: l.name || l.file || `Layer ${idx + 1}`,
          file: l.file || "SUB.mp4",
          enabled: l.enabled !== false,
          x: lx,
          y: ly,
          width: lw,
          height: lh,
          opacity: Math.max(0.1, Math.min(1.0, Number(l.opacity ?? 1.0))),
          zIndex: Number(l.zIndex ?? (idx + 1) * 10),
        };
      });
      layoutState.green_layers = layoutState.green_video_layers;

      const isNoScriptCharKey = (currentPreviewChannelKey === "homeless" || currentPreviewChannelKey === "mafia");
      const charEnabled = isNoScriptCharKey ? false : (sChar.enabled !== false);
      layoutState.script_character_green = {
        ...sChar,
        enabled: charEnabled,
        x: charX,
        y: 1080 - charH,
        width: charW,
        height: charH,
        opacity: charOp,
        snapBottom: true,
        locked_bottom: true,
      };
      layoutState.script_green_character = layoutState.script_character_green;

      layoutState.subtitle_karaoke = {
        ...sSub,
        enabled: sSub.enabled !== false,
        x: subX,
        y: subY,
        width: subW,
        height: subH,
        centerX: Math.round(subX + subW / 2),
        centerY: Math.round(subY + subH / 2),
        fontSize: fs,
        font_size: fs,
        maxWordsPerLine: mw,
        max_words_per_line: mw,
      };
      layoutState.karaoke_subtitle = layoutState.subtitle_karaoke;

      layoutState.stock_darken = {
        brightness: Number(sBg.brightness ?? -0.12),
        contrast: Number(sBg.contrast ?? 1.05),
        saturation: Number(sBg.saturation ?? 0.92),
        stock_speed: Number(sBg.stock_speed ?? 0.75),
      };
      layoutState.stock_background = layoutState.stock_darken;
    }

    let greenLibraryItems = [];
    // selectedTarget: { type: 'script_char' | 'karaoke_sub' | 'green_layer', id?: string }
    let selectedTarget = { type: "karaoke_sub" };
    const mediaElementsMap = new Map();

    // 1. Hiệu ứng chạy chữ Karaoke (CapCut Word-by-Word Box 1–2 dòng) ở Lớp #1 Cao Nhất — Đồng bộ 1:1 với .ASS Renderer
    const sampleKaraokeLines = [
      ["MI", "HIJO", "Y", "MI", "NUERA", "ME", "ECHARON", "DE", "LA", "CASA"],
      ["PERO", "EL", "NOTARIO", "LEYÓ", "LA", "CLÁUSULA", "DE", "DONACIÓN", "REVOCABLE"],
      ["CENA", "FAMILIAR", "SIN", "SABER", "NADA"],
    ];
    let kLineIdx = 0;
    let kWordIdx = 0;
    setInterval(() => {
      if (!karaokeWordsEl || !isPreviewVisible()) return;
      const maxW = Math.max(2, Math.min(20, Number(layoutState.subtitle_karaoke?.maxWordsPerLine || 10)));
      const fs = Math.max(20, Math.min(110, Math.round(Number(layoutState.subtitle_karaoke?.fontSize ?? 78))));
      const pWidth = (previewContainer && previewContainer.clientWidth > 100) ? previewContainer.clientWidth : 780;
      const previewScale = pWidth / 1920;
      const padX = Math.max(4, Math.round(fs * 0.145 * previewScale));
      const padY = Math.max(3, Math.round(fs * 0.125 * previewScale));
      const rad = Math.max(4, Math.round(fs * 0.18 * previewScale));
      const fullWords = sampleKaraokeLines[kLineIdx % sampleKaraokeLines.length];
      const words = fullWords.slice(0, maxW);
      const totalChars = words.join(" ").length;
      const maxSingleWords = Math.max(4, Math.min(6, Math.ceil(maxW / 2)));
      let linesArr = [words];
      if (words.length > maxSingleWords || totalChars > 26) {
        const splitAt = Math.ceil(words.length / 2);
        linesArr = [words.slice(0, splitAt), words.slice(splitAt)];
      }
      let gIdx = 0;
      const activeIdx = kWordIdx % words.length;
      karaokeWordsEl.innerHTML = linesArr
        .map((lineWords) => {
          const rowSpans = lineWords
            .map((w) => {
              const u = String(w).toUpperCase();
              const isAct = gIdx === activeIdx;
              gIdx++;
              if (isAct) {
                return `<span class="inline-flex items-center justify-center bg-[#7C00FF] text-[#FFFF00] shadow-[0_0_10px_rgba(124,0,255,0.65)] leading-none" id="preview-karaoke-active-box" style="padding: ${padY}px ${padX}px; border-radius: ${rad}px;">${u}</span>`;
              }
              return `<span class="inline-flex items-center justify-center leading-none" style="color: #FFFF00;">${u}</span>`;
            })
            .join("");
          return `<div class="flex items-center justify-center gap-x-2 leading-none">${rowSpans}</div>`;
        })
        .join("");
      kWordIdx++;
      if (kWordIdx >= words.length) {
        kWordIdx = 0;
        kLineIdx = (kLineIdx + 1) % sampleKaraokeLines.length;
      }
    }, 420);

    // 2. Hàm Chroma Key thời gian thực trên Canvas cho các lớp Video/Ảnh Green trong Kho_Green
    function drawChromaKeyFrame(sourceEl, canvas, ctx, useChromaKey = true) {
      if (!canvas || !ctx || !sourceEl) return;
      const cw = canvas.width || 320;
      const ch = canvas.height || 180;
      try {
        ctx.clearRect(0, 0, cw, ch);
        ctx.drawImage(sourceEl, 0, 0, cw, ch);
        if (!useChromaKey) return;
        const frame = ctx.getImageData(0, 0, cw, ch);
        const data = frame.data;
        for (let i = 0; i < data.length; i += 4) {
          const r = data[i];
          const g = data[i + 1];
          const b = data[i + 2];
          if (g > 95 && g > r * 1.28 && g > b * 1.28) {
            const excess = g - Math.max(r, b);
            if (excess > 50) {
              data[i + 3] = 0;
            } else {
              data[i + 3] = Math.max(0, Math.min(255, Math.round((1 - excess / 50) * 255)));
              data[i + 1] = Math.min(g, Math.round((r + b) * 0.6));
            }
          }
        }
        ctx.putImageData(frame, 0, 0);
      } catch (e) {}
    }

    function renderGreenStageDOM() {
      if (!greenStage) return;
      greenStage.innerHTML = "";
      const layersSorted = [...(layoutState.green_video_layers || [])].sort((a, b) => (a.zIndex || 10) - (b.zIndex || 10));

      layersSorted.forEach((layer, idx) => {
        if (layer.enabled === false) return;
        const wrap = document.createElement("div");
        const isSelected = selectedTarget.type === "green_layer" && selectedTarget.id === layer.id;
        wrap.className = `preview-green-item absolute cursor-move select-none ${
          isSelected ? "ring-2 ring-[#34c77b] shadow-[0_0_16px_rgba(0,255,135,0.45)]" : "hover:ring-1 hover:ring-secondary/70"
        }`;
        wrap.dataset.layerId = layer.id;
        wrap.style.zIndex = String(10 + idx);
        wrap.style.left = `${((layer.x || 0) / 1920) * 100}%`;
        wrap.style.top = `${((layer.y || 0) / 1080) * 100}%`;
        wrap.style.width = `${((layer.width || 360) / 1920) * 100}%`;
        wrap.style.height = `${((layer.height || 220) / 1080) * 100}%`;
        wrap.style.opacity = String(layer.opacity !== undefined ? layer.opacity : 1.0);

        const canvas = document.createElement("canvas");
        canvas.width = 320;
        canvas.height = 180;
        canvas.className = "w-full h-full object-fill pointer-events-none";
        wrap.appendChild(canvas);

        // Nhãn tên lớp Green + Z-order
        const badge = document.createElement("div");
        badge.className = "absolute top-1 left-1 px-1.5 py-0.2 rounded bg-black/80 text-[#34c77b] font-mono text-[8.5px] font-bold border border-[#34c77b]/40 pointer-events-none truncate max-w-[92%]";
        badge.textContent = `#3.${layersSorted.length - idx} • ${layer.file} (Op:${Number(layer.opacity ?? 1).toFixed(2)})`;
        wrap.appendChild(badge);

        // 4 góc kéo chỉnh kích thước (Resize Handles)
        ["nw", "ne", "sw", "se"].forEach((dir) => {
          const h = document.createElement("div");
          const posCls =
            dir === "nw" ? "-top-1.5 -left-1.5 cursor-nwse-resize" :
            dir === "ne" ? "-top-1.5 -right-1.5 cursor-nesw-resize" :
            dir === "sw" ? "-bottom-1.5 -left-1.5 cursor-nesw-resize" :
                           "-bottom-1.5 -right-1.5 cursor-nwse-resize";
          h.className = `green-resize-handle absolute ${posCls} w-3.5 h-3.5 bg-[#34c77b] border border-black rounded-sm z-30 ${isSelected ? "block" : "hidden"}`;
          h.dataset.resizeDir = dir;
          h.dataset.layerId = layer.id;
          wrap.appendChild(h);
        });

        wrap.addEventListener("mousedown", (ev) => {
          ev.stopPropagation();
          selectLayer({ type: "green_layer", id: layer.id });
          const rDir = ev.target?.dataset?.resizeDir;
          if (rDir) {
            startDragOrResize(ev, { mode: "resize", dir: rDir, target: { type: "green_layer", id: layer.id } });
          } else {
            startDragOrResize(ev, { mode: "move", target: { type: "green_layer", id: layer.id } });
          }
        });

        greenStage.appendChild(wrap);

        // Khởi tạo hoặc lấy media element để vẽ Chroma Key lên Canvas
        const ctx = canvas.getContext("2d", { willReadFrequently: true });
        const ext = (layer.file || "").split(".").pop().toLowerCase();
        const isImg = ["png", "jpg", "jpeg", "webp"].includes(ext);
        const mapKey = `${layer.id}::${layer.file}`;
        let mediaObj = mediaElementsMap.get(mapKey);
        if (!mediaObj) {
          if (isImg) {
            const img = new Image();
            img.crossOrigin = "anonymous";
            img.src = `/kho_green/${encodeURIComponent(layer.file)}`;
            mediaObj = { el: img, isVideo: false };
          } else {
            const vid = document.createElement("video");
            vid.crossOrigin = "anonymous";
            vid.src = `/kho_green/${encodeURIComponent(layer.file)}`;
            vid.loop = true;
            vid.muted = true;
            vid.playsInline = true;
            if (isPreviewVisible()) {
              vid.play().catch(() => {});
            }
            mediaObj = { el: vid, isVideo: true };
          }
          mediaElementsMap.set(mapKey, mediaObj);
        } else if (mediaObj.isVideo && isPreviewVisible()) {
          mediaObj.el.play().catch(() => {});
        }
        mediaObj.canvas = canvas;
        mediaObj.ctx = ctx;
        mediaObj.useChromaKey = layer.chromaKey !== undefined ? Boolean(layer.chromaKey) : !isImg;
      });
    }

    // Chỉ phát và vẽ khi đang thấy màn hình Preview, để dành GPU cho tạo giọng và render.
    const previewPane = document.getElementById("tab-render");
    function isPreviewVisible() {
      return !document.hidden && (!previewPane || getComputedStyle(previewPane).display !== "none");
    }

    function setPreviewVideoPlaying(media, shouldPlay) {
      const video = media.el;
      if (!shouldPlay) {
        if (!video.paused) video.pause();
      } else if (video.paused && !video.error && !media.starting) {
        media.starting = true;
        video.play().catch(() => {}).finally(() => { media.starting = false; });
      }
    }

    // Vòng lặp vẽ Chroma Key trực tiếp trên màn hình Preview (~18 FPS mượt nhẹ)
    setInterval(() => {
      const layers = layoutState.green_video_layers || [];
      const visible = isPreviewVisible();
      const activeKeys = new Set(layers.filter((l) => l.enabled !== false).map((l) => `${l.id}::${l.file}`));
      // Lớp đã tắt hoặc đã xóa vẫn còn trong mediaElementsMap nên cũng phải dừng.
      mediaElementsMap.forEach((media, key) => {
        if (media.isVideo) setPreviewVideoPlaying(media, visible && activeKeys.has(key));
      });
      if (!visible) return;
      layers.forEach((layer) => {
        if (layer.enabled === false) return;
        const mapKey = `${layer.id}::${layer.file}`;
        const m = mediaElementsMap.get(mapKey);
        if (!m || !m.canvas || !m.ctx) return;
        if (m.isVideo && m.el.readyState >= 2) {
          drawChromaKeyFrame(m.el, m.canvas, m.ctx, m.useChromaKey);
        } else if (!m.isVideo && m.el.complete) {
          drawChromaKeyFrame(m.el, m.canvas, m.ctx, m.useChromaKey);
        }
      });
    }, 55);

    // 3. Cập nhật vị trí, kích thước & CỠ CHỮ của Phụ đề Karaoke (Lớp #1) và Ảnh Nhân Vật Kịch Bản (Lớp #2 — Sát đáy)
    function applyScriptCharAndKaraokeDOM() {
      const sc = layoutState.script_character_green || {};
      sc.width = Math.max(120, Math.min(1200, Number(sc.width || 490)));
      sc.height = Math.max(180, Math.min(1060, Number(sc.height || 780)));
      sc.x = Math.max(0, Math.min(1920 - sc.width, Number(sc.x !== undefined ? sc.x : 1410)));
      // Bắt buộc luôn nằm sát đáy dưới cùng (y = 1080 - height)
      sc.y = 1080 - sc.height;
      sc.opacity = Math.max(0.1, Math.min(1.0, Number(sc.opacity !== undefined ? sc.opacity : 0.90)));
      const isNoScriptChar = (currentPreviewChannelKey === "homeless" || currentPreviewChannelKey === "mafia");
      sc.enabled = isNoScriptChar ? false : (sc.enabled !== false);
      layoutState.script_green_character = sc;

      if (scriptCharBox) {
        if (isNoScriptChar || sc.enabled === false) {
          scriptCharBox.style.display = "none";
        } else {
          scriptCharBox.style.display = "flex";
          scriptCharBox.style.left = `${(sc.x / 1920) * 100}%`;
          scriptCharBox.style.bottom = "0%";
          scriptCharBox.style.top = "auto";
          scriptCharBox.style.width = `${(sc.width / 1920) * 100}%`;
          scriptCharBox.style.height = `${(sc.height / 1080) * 100}%`;
          scriptCharBox.style.opacity = String(sc.opacity);
          const opTag = document.getElementById("preview-script-char-opacity-tag");
          if (opTag) opTag.textContent = `OPACITY ${sc.opacity.toFixed(2)}`;
          const inner = document.getElementById("preview-script-char-inner");
          if (inner) {
            if (selectedTarget.type === "script_char") {
              inner.classList.add("ring-2", "ring-[#34c77b]");
            } else {
              inner.classList.remove("ring-2", "ring-[#34c77b]");
            }
          }
        }
      }

      const ks = layoutState.subtitle_karaoke || {};
      ks.width = Math.max(260, Math.min(1880, Number(ks.width || 1360)));
      ks.height = Math.max(52, Math.min(240, Number(ks.height || 88)));
      ks.x = Math.max(0, Math.min(1920 - ks.width, Number(ks.x !== undefined ? ks.x : 30)));
      ks.y = Math.max(0, Math.min(1080 - ks.height, Number(ks.y !== undefined ? ks.y : 906)));
      const fs = Math.max(20, Math.min(110, Math.round(Number(ks.fontSize ?? ks.font_size ?? 64))));
      const mw = Math.max(2, Math.min(20, Math.round(Number(ks.maxWordsPerLine ?? ks.max_words_per_line ?? 10))));
      ks.fontSize = fs;
      ks.font_size = fs;
      ks.maxWordsPerLine = mw;
      ks.max_words_per_line = mw;
      ks.centerX = Math.round(ks.x + ks.width / 2);
      ks.centerY = Math.round(ks.y + ks.height / 2);
      layoutState.karaoke_subtitle = ks;

      // Tính tỷ lệ khung Preview thực tế theo chuẩn libass (EM = Fontsize * 2048/2288) để chữ & hộp Karaoke trên Preview khớp 1:1 với Video
      const pWidth = (previewContainer && previewContainer.clientWidth > 100) ? previewContainer.clientWidth : 780;
      const previewScale = pWidth / 1920;
      const scaledPx = Math.max(9, Math.round(fs * (2048 / 2288) * previewScale));

      if (karaokeWordsEl) {
        karaokeWordsEl.style.fontSize = `${scaledPx}px`;
      }
      const activeBoxEl = document.getElementById("preview-karaoke-active-box");
      if (activeBoxEl) {
        const padX = Math.max(4, Math.round(fs * 0.12 * previewScale));
        const padY = Math.max(3, Math.round(fs * 0.095 * previewScale));
        const rad = Math.max(4, Math.round(fs * 0.16 * previewScale));
        activeBoxEl.style.padding = `${padY}px ${padX}px`;
        activeBoxEl.style.borderRadius = `${rad}px`;
      }
      if (karaokePosTag) {
        karaokePosTag.textContent = `Cỡ chữ: ${fs}px • Tâm (${ks.centerX}, ${ks.centerY})`;
      }
      if (karaokeFontsizeRange) karaokeFontsizeRange.value = String(fs);
      if (karaokeFontsizeInput) karaokeFontsizeInput.value = String(fs);
      if (karaokeMaxwordsInput) karaokeMaxwordsInput.value = String(mw);

      if (karaokeSubBox) {
        karaokeSubBox.style.left = `${(ks.x / 1920) * 100}%`;
        karaokeSubBox.style.top = `${(ks.y / 1080) * 100}%`;
        karaokeSubBox.style.bottom = "auto";
        karaokeSubBox.style.width = `${(ks.width / 1920) * 100}%`;
        karaokeSubBox.style.height = `${(ks.height / 1080) * 100}%`;
        karaokeSubBox.style.minHeight = "0px";
        if (selectedTarget.type === "karaoke_sub") {
          karaokeSubBox.classList.add("ring-2", "ring-amber-400");
        } else {
          karaokeSubBox.classList.remove("ring-2", "ring-amber-400");
        }
      }

      const dark = Math.abs(Number(layoutState.stock_darken?.brightness ?? -0.12));
      if (stockDarkenOverlay) {
        stockDarkenOverlay.style.background = `rgba(0,0,0,${Math.min(0.45, dark).toFixed(2)})`;
      }
      if (stockDarkenRange) stockDarkenRange.value = String(dark.toFixed(2));
      if (stockDarkenVal) stockDarkenVal.textContent = `-${dark.toFixed(2)}`;
    }

    let _autoSaveTimer = null;
    function scheduleAutoSaveLayout() {
      if (_autoSaveTimer) clearTimeout(_autoSaveTimer);
      _autoSaveTimer = setTimeout(() => {
        layoutState.channel_key = currentPreviewChannelKey;
        layoutState.green_layers = layoutState.green_video_layers;
        layoutState.script_green_character = layoutState.script_character_green;
        layoutState.karaoke_subtitle = layoutState.subtitle_karaoke;
        layoutState.stock_background = layoutState.stock_darken;
        fetch(`/api/video-layout?channel_key=${encodeURIComponent(currentPreviewChannelKey)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(layoutState),
        }).catch(() => {});
      }, 350);
    }

    // Hàm cập nhật Cỡ chữ Phụ đề Karaoke từ bất kỳ thanh trượt / nút cộng trừ / kéo góc nào (Giữ cố định tâm centerY của khung)
    function setKaraokeFontSize(newSize) {
      const fs = Math.max(20, Math.min(110, Math.round(Number(newSize) || 78)));
      layoutState.subtitle_karaoke = layoutState.subtitle_karaoke || {};
      const oldY = Number(layoutState.subtitle_karaoke.y ?? 898);
      const oldH = Number(layoutState.subtitle_karaoke.height ?? 100);
      const curCenterY = Math.round(oldY + oldH / 2);
      const nextH = Math.max(52, Math.min(200, Math.round(fs * 1.30)));
      layoutState.subtitle_karaoke.fontSize = fs;
      layoutState.subtitle_karaoke.font_size = fs;
      layoutState.subtitle_karaoke.height = nextH;
      layoutState.subtitle_karaoke.y = Math.max(0, Math.min(1080 - nextH, Math.round(curCenterY - nextH / 2)));
      layoutState.karaoke_subtitle = layoutState.subtitle_karaoke;
      applyScriptCharAndKaraokeDOM();
      renderLayerStackList();
      if (selectedTarget.type === "karaoke_sub") {
        syncInspectorInputsFromSelection();
      }
      scheduleAutoSaveLayout();
    }

    if (karaokeFontsizeRange) {
      karaokeFontsizeRange.addEventListener("input", () => setKaraokeFontSize(karaokeFontsizeRange.value));
    }
    if (karaokeFontsizeInput) {
      karaokeFontsizeInput.addEventListener("input", () => setKaraokeFontSize(karaokeFontsizeInput.value));
    }
    if (btnSubFontDec) {
      btnSubFontDec.addEventListener("click", () => {
        const cur = Number(layoutState.subtitle_karaoke?.fontSize || 52);
        setKaraokeFontSize(cur - 2);
      });
    }
    if (btnSubFontInc) {
      btnSubFontInc.addEventListener("click", () => {
        const cur = Number(layoutState.subtitle_karaoke?.fontSize || 52);
        setKaraokeFontSize(cur + 2);
      });
    }
    if (karaokeMaxwordsInput) {
      karaokeMaxwordsInput.addEventListener("input", () => {
        const mw = Math.max(2, Math.min(20, parseInt(karaokeMaxwordsInput.value, 10) || 10));
        layoutState.subtitle_karaoke = layoutState.subtitle_karaoke || {};
        layoutState.subtitle_karaoke.maxWordsPerLine = mw;
        layoutState.subtitle_karaoke.max_words_per_line = mw;
        layoutState.karaoke_subtitle = layoutState.subtitle_karaoke;
        applyScriptCharAndKaraokeDOM();
        scheduleAutoSaveLayout();
      });
    }

    if (previewContainer && typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(() => {
        applyScriptCharAndKaraokeDOM();
      });
      ro.observe(previewContainer);
    }

    // 4. Hiển thị danh sách Tách Lớp (Layer Stack) rõ ràng cái nào trên cái nào dưới
    function renderLayerStackList() {
      if (!stackListEl) return;
      const greenLayersDesc = [...(layoutState.green_video_layers || [])].sort((a, b) => (b.zIndex || 10) - (a.zIndex || 10));
      if (countLabelEl) {
        countLabelEl.textContent = `Bật ${greenLayersDesc.filter(l => l.enabled !== false).length}/${greenLayersDesc.length} lớp nền xanh`;
      }

      const percent = (v) => `${Math.round(Number(v) * 100)}%`;
      const fixedRow = (name, note) =>
        `<div class="rx-layer" data-off="1"><div class="rx-layer-main"><span>${name}</span><span>${note}</span></div></div>`;
      const layerRow = (type, id, name, note, selected, off, tools = "") => `
        <div class="layer-stack-row rx-layer" data-select-type="${type}" ${id ? `data-layer-id="${escapeHtml(id)}"` : ""} ${selected ? 'data-selected="1"' : ""} ${off ? 'data-off="1"' : ""}>
          <button class="rx-layer-main" aria-pressed="${selected ? "true" : "false"}" title="${escapeHtml(name)}" type="button"><span>${escapeHtml(name)}</span><span>${note}</span></button>
          ${tools}
        </div>
      `;
      const tool = (cls, icon, id, label) =>
        `<button class="${cls} ui-btn ui-ghost ui-icon" data-layer-id="${escapeHtml(id)}" aria-label="${label}" title="${label}" type="button"><span class="material-symbols-outlined">${icon}</span></button>`;

      // Lớp ở trên che lớp ở dưới.
      const subFs = Number(layoutState.subtitle_karaoke?.fontSize ?? 52);
      let html = layerRow("karaoke_sub", "", "Phụ đề", `Trên cùng · cỡ chữ ${subFs}px`, selectedTarget.type === "karaoke_sub", false);

      // Kênh Homeless và Mafia không dùng ảnh nhân vật.
      if (currentPreviewChannelKey === "homeless" || currentPreviewChannelKey === "mafia") {
        html += fixedRow("Ảnh nhân vật", "Kênh này không dùng");
      } else {
        html += layerRow("script_char", "", "Ảnh nhân vật", `Góc dưới bên phải · độ rõ ${percent(layoutState.script_character_green?.opacity ?? 0.90)}`,
          selectedTarget.type === "script_char", false);
      }

      greenLayersDesc.forEach((layer) => {
        const off = layer.enabled === false;
        html += layerRow("green_layer", layer.id, layer.file, off ? "Đang ẩn" : `Độ rõ ${percent(layer.opacity ?? 1.0)}`,
          selectedTarget.type === "green_layer" && selectedTarget.id === layer.id, off,
          `<div class="rx-layer-tools">
            ${tool("btn-layer-up", "keyboard_arrow_up", layer.id, "Đưa lớp lên trên")}
            ${tool("btn-layer-down", "keyboard_arrow_down", layer.id, "Đưa lớp xuống dưới")}
            ${tool("btn-layer-toggle", off ? "visibility_off" : "visibility", layer.id, off ? "Hiện lớp" : "Ẩn lớp")}
            ${tool("btn-layer-del ui-danger", "delete", layer.id, "Xóa lớp khỏi bố cục")}
          </div>`);
      });

      html += fixedRow("Video nền", "Dưới cùng");

      stackListEl.innerHTML = html;

      stackListEl.querySelectorAll(".layer-stack-row").forEach((row) => {
        row.addEventListener("click", (ev) => {
          if (ev.target.closest(".rx-layer-tools")) return;
          const st = row.dataset.selectType;
          const lid = row.dataset.layerId;
          selectLayer({ type: st, id: lid });
        });
      });

      stackListEl.querySelectorAll(".btn-layer-up").forEach((btn) => {
        btn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          moveGreenLayerZ(btn.dataset.layerId, +1);
        });
      });
      stackListEl.querySelectorAll(".btn-layer-down").forEach((btn) => {
        btn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          moveGreenLayerZ(btn.dataset.layerId, -1);
        });
      });
      stackListEl.querySelectorAll(".btn-layer-toggle").forEach((btn) => {
        btn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          const l = (layoutState.green_video_layers || []).find((x) => x.id === btn.dataset.layerId);
          if (l) {
            l.enabled = l.enabled === false ? true : false;
            refreshAllPreviewUI();
          }
        });
      });
      stackListEl.querySelectorAll(".btn-layer-del").forEach((btn) => {
        btn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          layoutState.green_video_layers = (layoutState.green_video_layers || []).filter((x) => x.id !== btn.dataset.layerId);
          layoutState.green_layers = layoutState.green_video_layers;
          if (selectedTarget.id === btn.dataset.layerId) {
            const isNoChar = currentPreviewChannelKey === "homeless" || currentPreviewChannelKey === "mafia";
            selectedTarget = { type: isNoChar ? "karaoke_sub" : "script_char" };
          }
          refreshAllPreviewUI();
        });
      });
    }

    function moveGreenLayerZ(layerId, dir) {
      const sorted = [...(layoutState.green_video_layers || [])].sort((a, b) => (a.zIndex || 10) - (b.zIndex || 10));
      const idx = sorted.findIndex((x) => x.id === layerId);
      if (idx < 0) return;
      const swapIdx = idx + dir;
      if (swapIdx < 0 || swapIdx >= sorted.length) return;
      const tmp = sorted[idx];
      sorted[idx] = sorted[swapIdx];
      sorted[swapIdx] = tmp;
      sorted.forEach((item, i) => {
        item.zIndex = (i + 1) * 10;
      });
      layoutState.green_video_layers = sorted;
      layoutState.green_layers = sorted;
      refreshAllPreviewUI();
    }

    function selectLayer(target) {
      selectedTarget = target;
      syncInspectorInputsFromSelection();
      renderGreenStageDOM();
      applyScriptCharAndKaraokeDOM();
      renderLayerStackList();
    }

    function getActiveLayerObject() {
      if (selectedTarget.type === "script_char") return layoutState.script_character_green;
      if (selectedTarget.type === "karaoke_sub") return layoutState.subtitle_karaoke;
      return (layoutState.green_video_layers || []).find((x) => x.id === selectedTarget.id) || layoutState.script_character_green;
    }

    function syncInspectorInputsFromSelection() {
      const obj = getActiveLayerObject();
      if (!obj) return;
      if (selectedTarget.type === "script_char") {
        if (selectedTitleEl) selectedTitleEl.textContent = "Ảnh nhân vật";
        if (selectedZBadgeEl) selectedZBadgeEl.textContent = "Luôn sát đáy khung";
        if (propY) propY.disabled = true;
        if (propOpacity) propOpacity.disabled = false;
      } else if (selectedTarget.type === "karaoke_sub") {
        if (selectedTitleEl) selectedTitleEl.textContent = "Phụ đề";
        if (selectedZBadgeEl) selectedZBadgeEl.textContent = "Trên cùng";
        if (propY) propY.disabled = false;
        if (propOpacity) propOpacity.disabled = true;
      } else {
        if (selectedTitleEl) selectedTitleEl.textContent = obj.file || "Lớp nền xanh";
        if (selectedZBadgeEl) selectedZBadgeEl.textContent = "";
        if (propY) propY.disabled = false;
        if (propOpacity) propOpacity.disabled = false;
      }
      if (propX) propX.value = String(Math.round(obj.x || 0));
      if (propY) propY.value = String(Math.round(obj.y || 0));
      if (propW) propW.value = String(Math.round(obj.width || 360));
      if (propH) propH.value = String(Math.round(obj.height || 220));
      const op = Number(obj.opacity !== undefined ? obj.opacity : 1.0);
      if (propOpacity) propOpacity.value = String(op.toFixed(2));
      if (propOpacityVal) propOpacityVal.textContent = `${Math.round(op * 100)}%`;
    }

    [propX, propY, propW, propH, propOpacity].forEach((inp) => {
      if (!inp) return;
      inp.addEventListener("input", () => {
        const obj = getActiveLayerObject();
        if (!obj) return;
        if (selectedTarget.type === "green_layer") {
          if (propW) obj.width = Math.max(40, Math.min(3840, parseInt(propW.value, 10) || 360));
          if (propH) obj.height = Math.max(40, Math.min(2160, parseInt(propH.value, 10) || 220));
          if (propX) obj.x = Math.max(-obj.width + 40, Math.min(1920 - 40, parseInt(propX.value, 10) || 0));
          if (propY) obj.y = Math.max(-obj.height + 40, Math.min(1080 - 40, parseInt(propY.value, 10) || 0));
        } else {
          if (propX) obj.x = Math.max(0, Math.min(1900, parseInt(propX.value, 10) || 0));
          if (propW) obj.width = Math.max(40, Math.min(1920, parseInt(propW.value, 10) || 360));
          if (propH) {
            const newH = Math.max(40, Math.min(1080, parseInt(propH.value, 10) || 220));
            obj.height = newH;
            if (selectedTarget.type === "karaoke_sub") {
              const mappedFs = Math.max(20, Math.min(110, Math.round(newH / 2.1)));
              obj.fontSize = mappedFs;
              obj.font_size = mappedFs;
            }
          }
          if (selectedTarget.type === "script_char") {
            obj.y = 1080 - obj.height;
            if (propY) propY.value = String(obj.y);
          } else if (propY) {
            obj.y = Math.max(0, Math.min(1060, parseInt(propY.value, 10) || 0));
          }
        }
        if (propOpacity && selectedTarget.type !== "karaoke_sub") {
          obj.opacity = Math.max(0.1, Math.min(1.0, parseFloat(propOpacity.value) || 0.9));
          if (propOpacityVal) propOpacityVal.textContent = `${Math.round(obj.opacity * 100)}%`;
        }
        renderGreenStageDOM();
        applyScriptCharAndKaraokeDOM();
        renderLayerStackList();
        scheduleAutoSaveLayout();
      });
    });

    if (stockDarkenRange) {
      stockDarkenRange.addEventListener("input", () => {
        const val = parseFloat(stockDarkenRange.value) || 0.12;
        layoutState.stock_darken = layoutState.stock_darken || {};
        layoutState.stock_darken.brightness = -Math.abs(val);
        layoutState.stock_background = layoutState.stock_darken;
        applyScriptCharAndKaraokeDOM();
        scheduleAutoSaveLayout();
      });
    }

    // 5. Kéo thả (Drag) & Phóng to/Thu nhỏ (Resize) trực tiếp trên khung 16:9 Preview
    function startDragOrResize(startEv, action) {
      if (!previewContainer) return;
      startEv.preventDefault();
      const rect = previewContainer.getBoundingClientRect();
      const scaleX = 1920 / Math.max(1, rect.width);
      const scaleY = 1080 / Math.max(1, rect.height);
      const obj =
        action.target.type === "script_char" ? layoutState.script_character_green :
        action.target.type === "karaoke_sub" ? layoutState.subtitle_karaoke :
        (layoutState.green_video_layers || []).find((x) => x.id === action.target.id);
      if (!obj) return;

      const startX = startEv.clientX;
      const startY = startEv.clientY;
      const origX = Number(obj.x || 0);
      const origY = Number(obj.y || 0);
      const origW = Number(obj.width || 360);
      const origH = Number(obj.height || 220);
      const origFs = Number(obj.fontSize || obj.font_size || 52);

      function onMove(ev) {
        const dx = Math.round((ev.clientX - startX) * scaleX);
        const dy = Math.round((ev.clientY - startY) * scaleY);
        const isGreen = action.target.type === "green_layer";
        if (action.mode === "move") {
          if (isGreen) {
            obj.x = Math.max(-origW + 40, Math.min(1920 - 40, origX + dx));
            obj.y = Math.max(-origH + 40, Math.min(1080 - 40, origY + dy));
          } else {
            obj.x = Math.max(0, Math.min(1920 - origW, origX + dx));
            if (action.target.type === "script_char") {
              obj.y = 1080 - obj.height;
            } else {
              obj.y = Math.max(0, Math.min(1080 - origH, origY + dy));
            }
          }
        } else if (action.mode === "resize") {
          const dir = action.dir || "se";
          if (isGreen) {
            // Cho phép phóng to Video/Ảnh Green vượt khung (tối đa 3840x2160) và kéo lố ra ngoài mép (tự động cắt phần thừa khi Render)
            if (dir.includes("e")) obj.width = Math.max(40, Math.min(3840, origW + dx));
            if (dir.includes("s")) obj.height = Math.max(40, Math.min(2160, origH + dy));
            if (dir.includes("w")) {
              const newW = Math.max(40, Math.min(3840, origW - dx));
              obj.x = Math.max(-newW + 40, Math.min(1920 - 40, origX + (origW - newW)));
              obj.width = newW;
            }
            if (dir.includes("n")) {
              const newH = Math.max(40, Math.min(2160, origH - dy));
              obj.y = Math.max(-newH + 40, Math.min(1080 - 40, origY + (origH - newH)));
              obj.height = newH;
            }
          } else {
            if (dir.includes("e")) obj.width = Math.max(100, Math.min(1920 - origX, origW + dx));
            if (dir.includes("s")) obj.height = Math.max(60, Math.min(1080 - origY, origH + dy));
            if (dir.includes("w")) {
              const newW = Math.max(100, origW - dx);
              obj.x = Math.max(0, origX + (origW - newW));
              obj.width = newW;
            }
            if (dir.includes("n")) {
              const newH = Math.max(60, origH - dy);
              if (action.target.type === "script_char") {
                obj.height = Math.min(1060, newH);
                obj.y = 1080 - obj.height;
              } else {
                obj.y = Math.max(0, origY + (origH - newH));
                obj.height = newH;
              }
            }
            // Nếu đang kéo 4 góc của khung Phụ Đề Karaoke -> Phóng to / thu nhỏ cỡ chữ trực tiếp!
            if (action.target.type === "karaoke_sub") {
              const ratioW = obj.width / Math.max(200, origW);
              const ratioH = obj.height / Math.max(60, origH);
              const scaleFactor = Math.max(0.45, Math.min(2.2, (ratioW + ratioH) / 2));
              const nextFs = Math.max(20, Math.min(110, Math.round(origFs * scaleFactor)));
              obj.fontSize = nextFs;
              obj.font_size = nextFs;
            }
          }
        }
        syncInspectorInputsFromSelection();
        renderGreenStageDOM();
        applyScriptCharAndKaraokeDOM();
      }

      function onUp() {
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
        renderLayerStackList();
        scheduleAutoSaveLayout();
      }

      window.addEventListener("mousemove", onMove);
      window.addEventListener("mouseup", onUp);
    }

    if (scriptCharBox) {
      scriptCharBox.addEventListener("mousedown", (ev) => {
        ev.stopPropagation();
        selectLayer({ type: "script_char" });
        const rDir = ev.target?.dataset?.resizeDir;
        if (rDir) {
          startDragOrResize(ev, { mode: "resize", dir: rDir, target: { type: "script_char" } });
        } else {
          startDragOrResize(ev, { mode: "move", target: { type: "script_char" } });
        }
      });
    }

    if (karaokeSubBox) {
      karaokeSubBox.addEventListener("mousedown", (ev) => {
        ev.stopPropagation();
        selectLayer({ type: "karaoke_sub" });
        const rDir = ev.target?.dataset?.resizeDir;
        if (rDir) {
          startDragOrResize(ev, { mode: "resize", dir: rDir, target: { type: "karaoke_sub" } });
        } else {
          startDragOrResize(ev, { mode: "move", target: { type: "karaoke_sub" } });
        }
      });
    }

    function refreshAllPreviewUI() {
      renderGreenStageDOM();
      applyScriptCharAndKaraokeDOM();
      renderLayerStackList();
      syncInspectorInputsFromSelection();
    }

    // 6. Hàm thêm 1 file Video/Ảnh Green vào màn hình Preview ngay lập tức
    function addGreenLayerToPreview(chosenFile, customX = null, customY = null) {
      if (!chosenFile) return;
      const layers = layoutState.green_video_layers || [];
      const maxZ = layers.reduce((m, x) => Math.max(m, x.zIndex || 10), 0);
      const newId = `green_layer_${Date.now()}_${Math.floor(Math.random() * 1000)}`;
      const offset = (layers.length % 5) * 32;
      const ext = chosenFile.split(".").pop().toLowerCase();
      const isImg = ["png", "jpg", "jpeg", "webp"].includes(ext);
      const newLayer = {
        id: newId,
        name: chosenFile,
        file: chosenFile,
        type: isImg ? "image" : "video",
        enabled: true,
        x: customX !== null ? customX : 60 + offset,
        y: customY !== null ? customY : 60 + offset,
        width: 380,
        height: 210,
        opacity: 1.0,
        zIndex: maxZ + 10,
        chromaKey: !isImg,
        keyColor: "#00FF00",
        similarity: 0.28,
        blend: 0.08,
      };
      layers.push(newLayer);
      layoutState.green_video_layers = layers;
      layoutState.green_layers = layers;
      selectLayer({ type: "green_layer", id: newId });
      showLayoutMsg(`Đã thêm ${chosenFile}. Kéo để đổi vị trí rồi bấm Lưu bố cục.`, "ok");
    }

    if (addGreenBtnTop && greenLibSelectTop) {
      addGreenBtnTop.addEventListener("click", () => {
        addGreenLayerToPreview(greenLibSelectTop.value);
      });
    }

    // 7. Chọn file Video/Ảnh Green trực tiếp từ máy tính -> Nạp vào Kho_Green VÀ đưa thẳng lên màn hình Preview!
    async function uploadGreenFilesAndAddToPreview(fileList, dropX = null, dropY = null) {
      if (!fileList || fileList.length === 0) return;
      const files = Array.from(fileList);
      if (pickGreenToPreviewBtn) {
        pickGreenToPreviewBtn.disabled = true;
        pickGreenToPreviewBtn.innerText = "Đang thêm…";
      }
      try {
        for (let i = 0; i < files.length; i++) {
          const f = files[i];
          const res = await fetch("/api/green-library/upload", {
            method: "POST",
            headers: {
              "Content-Type": "application/octet-stream",
              "X-File-Name": encodeURIComponent(f.name),
            },
            body: f,
          });
          const data = await res.json();
          if (res.ok && data.success && data.added_file) {
            greenLibraryItems = data.items || greenLibraryItems;
            populateGreenLibraryDropdown();
            if (greenLibSelectTop) greenLibSelectTop.value = data.added_file;
            addGreenLayerToPreview(
              data.added_file,
              dropX !== null ? dropX + i * 25 : null,
              dropY !== null ? dropY + i * 25 : null
            );
            appendInstantLogToUI(`🎬 Đã nạp & đưa Video Green lên Preview: ${data.added_file}`, "RENDER", "INFO");
          }
        }
      } catch (err) {
        console.error(err);
      } finally {
        if (pickGreenToPreviewBtn) {
          pickGreenToPreviewBtn.disabled = false;
          pickGreenToPreviewBtn.innerHTML = `<span class="material-symbols-outlined">upload_file</span>Chọn từ máy`;
        }
      }
    }

    if (pickGreenToPreviewBtn && greenFileUploadInput) {
      pickGreenToPreviewBtn.addEventListener("click", () => {
        greenFileUploadInput.value = "";
        greenFileUploadInput.click();
      });
    }

    if (greenFileUploadInput) {
      greenFileUploadInput.addEventListener("change", (ev) => {
        if (ev.target.files && ev.target.files.length > 0) {
          uploadGreenFilesAndAddToPreview(ev.target.files);
        }
      });
    }

    // Hỗ trợ Kéo & Thả (Drag & Drop) file Video/Ảnh Green từ máy tính thẳng vào khung Preview 16:9
    if (previewContainer) {
      previewContainer.addEventListener("dragover", (ev) => {
        ev.preventDefault();
        previewContainer.classList.add("ring-2", "ring-[#34c77b]");
      });
      previewContainer.addEventListener("dragleave", () => {
        previewContainer.classList.remove("ring-2", "ring-[#34c77b]");
      });
      previewContainer.addEventListener("drop", (ev) => {
        ev.preventDefault();
        previewContainer.classList.remove("ring-2", "ring-[#34c77b]");
        if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files.length > 0) {
          const rect = previewContainer.getBoundingClientRect();
          const dropX = Math.max(0, Math.min(1500, Math.round(((ev.clientX - rect.left) / Math.max(1, rect.width)) * 1920 - 160)));
          const dropY = Math.max(0, Math.min(840, Math.round(((ev.clientY - rect.top) / Math.max(1, rect.height)) * 1080 - 90)));
          uploadGreenFilesAndAddToPreview(ev.dataTransfer.files, dropX, dropY);
        }
      });
    }

    // 8. Nút Lưu Bố Cục Preview & Tạo Cache Video Green (Theo từng Key riêng biệt)
    async function handleSaveVideoLayout(triggerBtn) {
      const origHtml = triggerBtn ? triggerBtn.innerHTML : "";
      if (triggerBtn) {
        triggerBtn.disabled = true;
        triggerBtn.innerText = "Đang lưu…";
      }
      try {
        layoutState.channel_key = currentPreviewChannelKey;
        layoutState.green_layers = layoutState.green_video_layers;
        layoutState.script_green_character = layoutState.script_character_green;
        layoutState.karaoke_subtitle = layoutState.subtitle_karaoke;
        layoutState.stock_background = layoutState.stock_darken;

        const res = await fetch(`/api/video-layout?channel_key=${encodeURIComponent(currentPreviewChannelKey)}`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(layoutState),
        });
        const data = await res.json();
        if (res.ok && data.success) {
          if (data.layout) normalizeIncomingLayout(data.layout);
          refreshAllPreviewUI();
          const keyLbl = currentPreviewChannelKey === "mafia" ? "Mafia US" : (currentPreviewChannelKey === "homeless" ? "Homeless US" : "Mexico Ông Già");
          showLayoutMsg(`Đã lưu bố cục kênh ${keyLbl}, cỡ chữ ${layoutState.subtitle_karaoke?.fontSize || 52}px.`, "ok");
          appendInstantLogToUI(`💾 Đã lưu bố cục Preview riêng cho Key [${keyLbl}] (Cắt chuẩn khung hình 1920x1080)!`, "RENDER", "INFO");
        } else {
          showLayoutMsg(`Không lưu được bố cục: ${data.detail || data.error || "máy chủ báo lỗi"}`, "error");
        }
      } catch (err) {
        showLayoutMsg("Không lưu được bố cục: " + err.message, "error");
      } finally {
        if (triggerBtn) {
          triggerBtn.disabled = false;
          triggerBtn.innerHTML = origHtml;
        }
      }
    }

    if (saveLayoutBtnTop) {
      saveLayoutBtnTop.addEventListener("click", () => handleSaveVideoLayout(saveLayoutBtnTop));
    }

    function populateGreenLibraryDropdown() {
      const shortName = (fn) => {
        const s = String(fn || "");
        return s.length > 32 ? s.slice(0, 22) + "..." + s.slice(-7) : s;
      };
      const html = (!greenLibraryItems || greenLibraryItems.length === 0)
        ? `<option value="SUB.mp4">SUB.mp4</option>`
        : greenLibraryItems
            .map((it) => `<option value="${escapeHtml(it.file)}" title="${escapeHtml(it.file)} (${it.size_kb} KB)">${escapeHtml(shortName(it.file))}</option>`)
            .join("");
      if (greenLibSelectTop) greenLibSelectTop.innerHTML = html;
    }

    // Tải dữ liệu ban đầu từ Backend (/api/video-layout) theo Key đang kích hoạt
    const initPreviewKey = window.currentActiveChannelKey || currentPreviewChannelKey || "padre_mx";
    window.switchPreviewChannelKey(initPreviewKey);
  }

  function setupCudaRepairBanner() {
    const bannerEl = document.getElementById("cuda-repair-banner");
    const msgEl = document.getElementById("cuda-repair-banner-msg");
    const btnApply = document.getElementById("btn-cuda-repair-apply");
    const btnDismiss = document.getElementById("btn-cuda-repair-dismiss");
    const gpuNameEl = document.getElementById("gpu-name");

    if (!bannerEl) return;
    let dismissed = sessionStorage.getItem("dismissed_cuda_repair_banner") === "1";

    const showCudaOverlay = (titleText, subText) => {
      let ov = document.getElementById("cuda-repair-overlay");
      if (!ov) {
        ov = document.createElement("div");
        ov.id = "cuda-repair-overlay";
        ov.className = "ui-wait";
        ov.setAttribute("role", "alert");
        ov.innerHTML = `<div><span class="material-symbols-outlined">progress_activity</span><strong id="cuda-ov-title"></strong><p id="cuda-ov-sub"></p></div>`;
        document.body.appendChild(ov);
      }
      const tEl = document.getElementById("cuda-ov-title");
      const sEl = document.getElementById("cuda-ov-sub");
      if (tEl) tEl.innerText = titleText;
      if (sEl) sEl.innerText = subText;
    };

    const removeCudaOverlay = () => {
      const ov = document.getElementById("cuda-repair-overlay");
      if (ov) ov.remove();
    };

    const refreshCudaStatus = async () => {
      try {
        const res = await fetch("/api/system/cuda-status");
        if (!res.ok) return;
        const info = await res.json();
        if (info && info.needs_cuda_repair) {
          if (msgEl) {
            msgEl.innerText = `Máy có card ${info.gpu_name || "NVIDIA"} nhưng PyTorch đang là bản CPU (${info.torch_version || "?"}) nên tạo giọng chậm.`;
          }
          if (gpuNameEl) {
            gpuNameEl.innerText = `${info.gpu_name || "NVIDIA"} (CPU Mode ⚠️)`;
            gpuNameEl.classList.remove("text-primary");
            gpuNameEl.classList.add("text-amber-400");
          }
          if (!dismissed) {
            bannerEl.classList.remove("hidden");
            bannerEl.classList.add("flex");
          }
        } else {
          bannerEl.classList.add("hidden");
          bannerEl.classList.remove("flex");
        }
      } catch (e) {}
    };

    if (btnDismiss) {
      btnDismiss.addEventListener("click", () => {
        dismissed = true;
        sessionStorage.setItem("dismissed_cuda_repair_banner", "1");
        bannerEl.classList.add("hidden");
        bannerEl.classList.remove("flex");
      });
    }

    if (btnApply) {
      btnApply.addEventListener("click", async () => {
        if (!confirm("⚡ Hệ thống sẽ tải PyTorch GPU CUDA (~2.4 GB, chỉ cần 1 lần), tự cài đè lên Python hiện tại và khởi động lại ứng dụng để chạy Voice hết công suất GPU.\n\nBạn có muốn bắt đầu ngay không?")) {
          return;
        }
        btnApply.disabled = true;
        showCudaOverlay(
          "Đang nâng cấp PyTorch CPU -> GPU CUDA...",
          "Đang kết nối tải bộ tăng tốc CUDA từ PyTorch (~2.4 GB). Vui lòng giữ nguyên cửa sổ cho tới khi hoàn tất và tự khởi động lại..."
        );
        try {
          await fetch("/api/system/repair-cuda", { method: "POST" });
          let waitRestartMode = false;
          let waitCount = 0;
          const timer = setInterval(async () => {
            waitCount += 1;
            try {
              const stRes = await fetch("/api/system/cuda-status?_t=" + Date.now(), { cache: "no-store" });
              if (!stRes.ok) {
                waitRestartMode = true;
                return;
              }
              const stData = await stRes.json();
              const r = (stData && stData.repair_state) || {};
              if (waitRestartMode && !r.running) {
                clearInterval(timer);
                window.location.replace("/?v=" + Date.now());
                return;
              }
              if (r.restarting) {
                waitRestartMode = true;
                window.__isRestartingForUpdate = true;
                showCudaOverlay(
                  "✅ Đã kích hoạt PyTorch GPU CUDA! Đang khởi động lại...",
                  r.message || "Ứng dụng đang mở lại để chạy bằng GPU CUDA."
                );
              } else if (r.status === "error") {
                clearInterval(timer);
                removeCudaOverlay();
                btnApply.disabled = false;
                alert(r.message || "Cài PyTorch CUDA thất bại.");
              } else if (r.running) {
                showCudaOverlay(
                  `⚡ Đang cài PyTorch GPU CUDA (${r.progress || 0}%)...`,
                  r.message || "Đang tải từ PyTorch CUDA repository..."
                );
              }
            } catch (e) {
              waitRestartMode = true;
            }
            if (waitCount > 900) {
              clearInterval(timer);
              removeCudaOverlay();
              btnApply.disabled = false;
            }
          }, 1500);
        } catch (err) {
          removeCudaOverlay();
          btnApply.disabled = false;
          alert("❌ Không gọi được API sửa GPU CUDA: " + err.message);
        }
      });
    }

    refreshCudaStatus();
  }

  function setupRenderOnlyIngestModule() {
    window.currentActiveChannelKey = "padre_mx";
    try { localStorage.setItem("adas_active_channel_key", "padre_mx"); } catch (e) {}

    const impScriptEl = document.getElementById("render-import-script");
    const impTitleEl = document.getElementById("render-import-title");
    const impIdEl = document.getElementById("render-import-id");
    const impSeoEl = document.getElementById("render-import-seo");
    const impBadgeEl = document.getElementById("render-import-char-badge");

    function refreshImportCharBadge() {
      if (!impScriptEl || !impBadgeEl) return;
      const raw = String(impScriptEl.value || "").replace(/\[PART\s+\d+[^\]]*\]/gi, "").trim();
      impBadgeEl.innerText = `${raw.length.toLocaleString("vi-VN")} chữ thuần`;
    }
    if (impScriptEl) {
      impScriptEl.addEventListener("input", refreshImportCharBadge);
      refreshImportCharBadge();
    }

    async function loadSiblingAppVietDirs() {
      const box = document.getElementById("render-sibling-dirs-box");
      if (!box) return;
      try {
        const res = await fetch("/api/render-scripts/app-viet-dirs");
        const data = res.ok ? await res.json() : {};
        const dirs = Array.isArray(data.dirs) ? data.dirs : [];
        if (!dirs.length) {
          box.innerHTML = `<button type="button" id="btn-render-pick-external-fallback" class="ui-btn">📂 Chọn Thư Mục App Viết KB / USB</button>`;
          const fb = document.getElementById("btn-render-pick-external-fallback");
          if (fb) fb.addEventListener("click", () => document.getElementById("btn-adas-import-external")?.click());
          return;
        }
        box.innerHTML = dirs.map((d) => {
          const safePath = String(d.path || "").replace(/"/g, "&quot;");
          return `<button type="button" class="ui-btn btn-import-sibling-dir" data-path="${safePath}" title="${safePath}">📥 Nạp ${d.label} (${d.detected_projects || 0})</button>`;
        }).join("");
        box.querySelectorAll(".btn-import-sibling-dir").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const p = btn.dataset.path;
            if (!p) return;
            const orig = btn.innerHTML;
            btn.disabled = true;
            btn.innerText = "⏳ Đang nạp...";
            try {
              const impRes = await fetch("/api/adas/ideas/import-external", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ folder_path: p })
              });
              const impData = await impRes.json().catch(() => ({}));
              if (impRes.ok && impData.success) {
                if (typeof window.__renderSavedIdeasGlobal === "function") window.__renderSavedIdeasGlobal(impData.ideas || []);
                alert(`✅ Đã nạp ${impData.imported_count} dự án (${(impData.imported_ids || []).join(", ") || "đồng bộ"}) vào Hàng đợi Render!`);
              } else {
                alert(impData.detail || "Không tìm thấy kịch bản hợp lệ trong thư mục này.");
              }
            } catch (err) {
              alert("Lỗi nạp từ APP_VIET_KICH_BAN_MEXICO: " + err.message);
            } finally {
              btn.disabled = false;
              btn.innerHTML = orig;
            }
          });
        });
      } catch (_) {}
    }

    function readAsDataUrl(file) {
      return new Promise((resolve, reject) => {
        const rd = new FileReader();
        rd.onload = () => resolve(String(rd.result || ""));
        rd.onerror = () => reject(rd.error || new Error("Read error"));
        rd.readAsDataURL(file);
      });
    }

    async function submitUploadedScriptFiles(fileList) {
      const filesArr = Array.from(fileList || []).filter((f) => /\.(txt|md|png|jpg|jpeg|webp)$/i.test(f.name));
      if (!filesArr.length) {
        alert("Vui lòng chọn file .txt kịch bản (kèm _SEO.txt và THUMBNAIL-NENXANH.png nếu có)!");
        return;
      }
      const dropEl = document.getElementById("render-dropzone");
      const origHtml = dropEl ? dropEl.innerHTML : "";
      try {
        if (dropEl) dropEl.innerHTML = `<div class="text-xs font-bold text-primary-container py-2">⏳ Đang đọc và nạp ${filesArr.length} file vào Kho Chờ Render...</div>`;
        const payloadFiles = await Promise.all(filesArr.map(async (f) => {
          if (/\.(png|jpg|jpeg|webp)$/i.test(f.name)) {
            return { filename: f.name, content: "", content_base64: await readAsDataUrl(f) };
          }
          return { filename: f.name, content: await f.text(), content_base64: "" };
        }));
        const res = await fetch("/api/render-scripts/import-files", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ files: payloadFiles })
        });
        const data = await res.json().catch(() => ({}));
        if (res.ok && data.success) {
          if (typeof window.__renderSavedIdeasGlobal === "function") window.__renderSavedIdeasGlobal(data.ideas || []);
          loadSiblingAppVietDirs();
          alert(`✅ Đã nạp ${data.imported_count} dự án (${(data.imported_ids || []).join(", ")}) vào Kho Chờ Render!`);
        } else {
          alert(data.detail || "Không tìm thấy kịch bản hợp lệ!");
        }
      } catch (e) {
        alert("Lỗi khi nạp file: " + e.message);
      } finally {
        if (dropEl && origHtml) dropEl.innerHTML = origHtml;
        const upEl = document.getElementById("render-file-upload-input");
        if (upEl) upEl.value = "";
      }
    }

    const dropzoneEl = document.getElementById("render-dropzone");
    if (dropzoneEl) {
      dropzoneEl.addEventListener("click", () => document.getElementById("render-file-upload-input")?.click());
      dropzoneEl.addEventListener("dragover", (ev) => { ev.preventDefault(); });
      dropzoneEl.addEventListener("drop", async (ev) => {
        ev.preventDefault();
        if (ev.dataTransfer && ev.dataTransfer.files) await submitUploadedScriptFiles(ev.dataTransfer.files);
      });
      dropzoneEl.addEventListener("change", async (ev) => {
        if (ev.target && ev.target.id === "render-file-upload-input" && ev.target.files?.length) {
          await submitUploadedScriptFiles(ev.target.files);
        }
      });
    }

    async function handlePasteImportScript(renderImmediately = false) {
      const scriptTxt = impScriptEl ? impScriptEl.value.trim() : "";
      if (!scriptTxt) return alert("Vui lòng dán nội dung kịch bản trước khi nạp!");
      const btn = document.getElementById(renderImmediately ? "btn-render-import-and-run" : "btn-render-import-save");
      const origHtml = btn ? btn.innerHTML : "";
      if (btn) { btn.disabled = true; btn.innerText = "⏳ Đang nạp..."; }
      try {
        const res = await fetch("/api/render-scripts/import-text", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ma_id: impIdEl ? (impIdEl.value.trim() || null) : null,
            title_ja: impTitleEl ? impTitleEl.value.trim() : "",
            script_text: scriptTxt,
            seo_text: impSeoEl ? impSeoEl.value.trim() : ""
          })
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.success) return alert(data.detail || "Không thể nạp kịch bản!");
        if (typeof window.__renderSavedIdeasGlobal === "function") window.__renderSavedIdeasGlobal(data.ideas || []);
        if (impScriptEl) impScriptEl.value = "";
        if (impTitleEl) impTitleEl.value = "";
        if (impIdEl) impIdEl.value = "";
        if (impSeoEl) impSeoEl.value = "";
        refreshImportCharBadge();
        if (renderImmediately && data.ma_id) {
          await fetch("/api/adas/render-only", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ma_ids: [data.ma_id], only_unrendered: false, thumb_mode: "green_only" })
          });
        } else {
          alert(`✅ Đã nạp kịch bản [${data.ma_id}] vào Hàng đợi Render!`);
        }
      } catch (e) {
        alert("Lỗi khi nạp kịch bản: " + e.message);
      } finally {
        if (btn) { btn.disabled = false; btn.innerHTML = origHtml; }
      }
    }

    document.getElementById("btn-render-import-save")?.addEventListener("click", () => handlePasteImportScript(false));
    document.getElementById("btn-render-import-and-run")?.addEventListener("click", () => handlePasteImportScript(true));
    loadSiblingAppVietDirs();
  }

  // Init App (sau khi toàn bộ biến trạng thái & hàm đã được khởi tạo đầy đủ, chống lỗi TDZ 100%)
  initApp();
  safeSetup(setupUiMenus, "UiMenus");
  safeSetup(setupDialogFocus, "DialogFocus");
  safeSetup(setupSystemLogsAndDiagnostics, "SystemLogsAndDiagnostics");
  safeSetup(setupVoiceSelectorAndTuning, "VoiceSelectorAndTuning");
  safeSetup(setupWindowCloseAutoShutdown, "WindowCloseAutoShutdown");
  safeSetup(setupGithubOtaAutoUpdater, "GithubOtaAutoUpdater");
  safeSetup(setupCudaRepairBanner, "CudaRepairBanner");
  safeSetup(setupPerformanceModeSelector, "PerformanceModeSelector");
  safeSetup(setupSkill04InteractivePreview, "Skill04InteractivePreview");
  safeSetup(setupRenderOnlyIngestModule, "RenderOnlyIngest");
});