/* SymRay Interactive Web UI — Phase 4 (GitHub Ingestion, Caching, URL-Swap & PR Impact) */

(function () {
  "use strict";

  const THEME_STORAGE_KEY = "symray_theme";
  const BYOK_STORAGE_KEY = "symray_byok";
  const BYOK_KEY_STORAGE_KEY = "symray_byok_key";
  const LEFT_WIDTH_STORAGE_KEY = "symray_left_width";
  const RIGHT_WIDTH_STORAGE_KEY = "symray_right_width";
  const DEFAULT_LEFT_WIDTH = 260;
  const DEFAULT_RIGHT_WIDTH = 380;
  const LEFT_WIDTH_MIN = 200;
  const LEFT_WIDTH_MAX = 480;
  const RIGHT_WIDTH_MIN = 280;
  const RIGHT_WIDTH_MAX = 640;
  const WARMUP_TICKS = 120;
  const LARGE_WARMUP_TICKS = 35;
  const LARGE_GRAPH_HIDE_TESTS_THRESHOLD = 250;
  const LARGE_GRAPH_ARCH_VIEW_THRESHOLD = 350;
  const LARGE_SIM_THRESHOLD = 180;
  const LARGE_LABEL_THRESHOLD = 150;
  const LABEL_ZOOM_THRESHOLD = 1.15;
  const SELECTIVE_REVEAL_NEIGHBOR_CAP = 25;
  const SELECTIVE_REVEAL_RAG_CAP = 30;

  const state = {
    publicMode: false,
    snapshotId: "",
    showcaseRepos: [],
    showcaseBusy: false,
    lastAutoGuardNotice: "",
    meta: { repo_name: "", source_url: "", ref: "", commit_sha: "", subdir: "", indexed_at: "" },
    rawNodes: [],
    rawEdges: [],
    rawClusters: [],
    nodesById: new Map(),
    edgesById: new Map(),
    health: null,

    nodeFilters: new Set(["file", "class", "function"]),
    edgeFilters: new Set(["calls", "imports", "contains"]),
    availableLanguages: [],
    langFilters: new Set(),
    hideTests: false,
    clusterMode: false,
    expandedFolders: new Set(),
    collapsedTreeFolders: new Set(),
    searchQuery: "",
    activeTab: "inspector",

    selectedNodeId: null,
    pinnedNodeIds: new Set(),
    impactData: null,
    impactNodeIds: new Set(),
    impactEdgeIds: new Set(),
    prResult: null,
    prChangedNodeIds: new Set(),
    prBlastNodeIds: new Set(),
    pathNodeIds: new Set(),
    pathEdgeIds: new Set(),
    ragNodeIds: new Set(),
    ragEdgeIds: new Set(),
    activeRagSubgraphBtn: null,
    ragStatus: null,
    ragBusy: false,
    ragFocusEnabled: true,
    ragHistory: [],
    cycleFileSet: new Set(),
    pathFromId: "",
    pathToId: "",

    width: 800,
    height: 600,
    isPaused: false,
    simulation: null,
    zoomBehavior: null,
    svgSelection: null,
    viewportGroup: null,
    visibleNodes: [],
    visibleEdges: [],
    savedPositions: new Map(),
    hoveredNodeId: null,
    currentZoomK: 1,
    zoomLabelsExpanded: true,

    impactAbort: null,
    proofAbort: null,
    toastTimer: null,
  };

  const els = {
    root: document.documentElement,
    themeToggle: document.getElementById("theme-toggle"),
    leftSidebar: document.getElementById("left-sidebar"),
    leftResizer: document.getElementById("left-resizer"),
    toggleLeftSidebar: document.getElementById("toggle-left-sidebar"),
    rightDrawer: document.getElementById("right-drawer"),
    rightResizer: document.getElementById("right-resizer"),
    toggleRightDrawer: document.getElementById("toggle-right-drawer"),
    tabButtons: Array.from(document.querySelectorAll(".drawer-tab[data-tab]")),
    tabPanels: {
      inspector: document.getElementById("panel-inspector"),
      health: document.getElementById("panel-health"),
      rag: document.getElementById("panel-rag"),
    },

    indexForm: document.getElementById("index-form"),
    repoInput: document.getElementById("repo-input"),
    analyzeBtn: document.getElementById("analyze-btn"),
    headerProgress: document.getElementById("header-progress"),
    repoBadge: document.getElementById("repo-badge"),
    showcaseBar: document.getElementById("showcase-bar"),
    showcaseChips: document.getElementById("showcase-chips"),
    nodeCount: document.getElementById("status-node-count"),
    edgeCount: document.getElementById("status-edge-count"),

    exportMenuBtn: document.getElementById("export-menu-btn"),
    exportDropdown: document.getElementById("export-dropdown"),
    exportSvgBtn: document.getElementById("export-svg-btn"),
    exportPngBtn: document.getElementById("export-png-btn"),
    exportMmdBtn: document.getElementById("export-mmd-btn"),
    copyShareBtn: document.getElementById("copy-share-btn"),
    purgeCacheWrap: document.getElementById("purge-cache-wrap"),
    purgeCacheBtn: document.getElementById("purge-cache-btn"),

    symbolSearch: document.getElementById("symbol-search"),
    nodeFilterBtns: Array.from(document.querySelectorAll("[data-filter-node]")),
    edgeFilterBtns: Array.from(document.querySelectorAll("[data-filter-edge]")),
    langFilterGroup: document.getElementById("lang-filter-group"),
    hideTestsToggle: document.getElementById("toggle-hide-tests"),
    clusterToggle: document.getElementById("toggle-cluster-folder"),
    symbolTree: document.getElementById("symbol-tree"),

    canvasPane: document.getElementById("canvas-pane"),
    graphSvg: document.getElementById("graph-svg"),
    canvasEmpty: document.getElementById("canvas-empty"),
    proofPopover: document.getElementById("edge-proof-popover"),
    proofEdgeKind: document.getElementById("proof-edge-kind"),
    proofFileLine: document.getElementById("proof-file-line"),
    proofEndpoints: document.getElementById("proof-endpoints"),
    proofCodeBlock: document.getElementById("proof-code-block"),
    closeProofPopover: document.getElementById("close-proof-popover"),
    legendToggleBtn: document.getElementById("toggle-legend-btn"),
    legendItems: document.getElementById("legend-items"),
    dockResetBtn: document.getElementById("dock-reset-btn"),
    dockZoomInBtn: document.getElementById("dock-zoom-in-btn"),
    dockZoomOutBtn: document.getElementById("dock-zoom-out-btn"),
    dockFitBtn: document.getElementById("dock-fit-btn"),
    dockPauseBtn: document.getElementById("dock-pause-btn"),
    statusToast: document.getElementById("status-toast"),

    prImpactSection: document.getElementById("pr-impact-section"),
    copyPrMdBtn: document.getElementById("copy-pr-md-btn"),
    clearPrImpactBtn: document.getElementById("clear-pr-impact-btn"),
    prImpactSummary: document.getElementById("pr-impact-summary"),
    prChangedList: document.getElementById("pr-changed-list"),
    prBlastList: document.getElementById("pr-blast-list"),
    prTestsList: document.getElementById("pr-tests-list"),
    inspectorCard: document.getElementById("inspector-symbol-card"),
    copyImpactMdBtn: document.getElementById("copy-impact-md-btn"),
    impactCountBadge: document.getElementById("impact-count-badge"),
    impactList: document.getElementById("inspector-impact-list"),
    testsCountBadge: document.getElementById("tests-count-badge"),
    testsList: document.getElementById("inspector-tests-list"),
    pathFromSelect: document.getElementById("path-from-select"),
    pathToSelect: document.getElementById("path-to-select"),
    tracePathBtn: document.getElementById("trace-path-btn"),
    clearPathBtn: document.getElementById("clear-path-btn"),
    pathResult: document.getElementById("path-result"),

    kpiCycles: document.getElementById("kpi-cycles"),
    kpiHubs: document.getElementById("kpi-hubs"),
    kpiComplexity: document.getElementById("kpi-complexity"),
    kpiDead: document.getElementById("kpi-dead"),
    complexityThresholdInput: document.getElementById("health-complexity-threshold"),
    healthCyclesBody: document.getElementById("health-cycles-body"),
    healthHubsBody: document.getElementById("health-hubs-body"),
    healthComplexityBody: document.getElementById("health-complexity-body"),
    healthDeadBody: document.getElementById("health-dead-body"),

    ragLocalCommands: document.getElementById("rag-local-commands"),
    cmdServeSnippet: document.getElementById("cmd-serve-snippet"),
    cmdMcpSnippet: document.getElementById("cmd-mcp-snippet"),
    ragStatusDot: document.getElementById("rag-status-dot"),
    ragStatusText: document.getElementById("rag-status-text"),
    ragSetupHint: document.getElementById("rag-setup-hint"),
    ragClearChatBtn: document.getElementById("rag-clear-chat-btn"),
    ragByokDetails: document.getElementById("rag-byok-details"),
    byokSavedBadge: document.getElementById("byok-saved-badge"),
    byokBaseUrl: document.getElementById("byok-base-url"),
    byokApiKey: document.getElementById("byok-api-key"),
    byokModel: document.getElementById("byok-model"),
    byokSaveBtn: document.getElementById("byok-save-btn"),
    byokClearBtn: document.getElementById("byok-clear-btn"),
    byokCloseBtn: document.getElementById("byok-close-btn"),
    ragStarterChips: Array.from(document.querySelectorAll(".rag-starter-chip[data-rag-prompt]")),
    ragFocusPill: document.getElementById("rag-focus-pill"),
    ragFocusToggle: document.getElementById("rag-focus-toggle"),
    ragFocusId: document.getElementById("rag-focus-id"),
    ragFocusClear: document.getElementById("rag-focus-clear"),
    ragForm: document.getElementById("rag-form"),
    ragInput: document.getElementById("rag-input"),
    ragSendBtn: document.getElementById("rag-send-btn"),
    ragMessages: document.getElementById("rag-messages"),
    infoTooltip: document.getElementById("info-tooltip"),
  };

  const FEATURE_INFO = {
    analyze: {
      title: "Repository Analyzer",
      what: "Indexes local repositories (Python, JS/TS, Java, Go, Rust) or public GitHub URLs (repo, tree/branch/subdir, or pull requests) into a dependency graph.",
      how: "Paste a local path, GitHub URL, or owner/repo shorthand above, or swap github.com for this host in your browser URL.",
      example: "https://github.com/psf/requests",
    },
    "purge-cache": {
      title: "Purge Snapshot Cache",
      what: "Removes cached commit-SHA SQLite snapshots for the active GitHub repository.",
      how: "Click Purge cache to evict stored snapshots so the next Analyze fetches fresh code from GitHub.",
      example: "DELETE /api/cache/owner/repo",
    },
    "pr-impact": {
      title: "PR Blast Radius",
      what: "Maps changed source files in a Pull Request to symbols and computes aggregated upstream callers and impacted tests.",
      how: "Paste a GitHub /pull/<id> URL above or open /owner/repo/pull/<id> to inspect PR risk.",
      example: "https://github.com/owner/repo/pull/42",
    },
    export: {
      title: "Export & Share",
      what: "Exports the active graph view as vector SVG, Mermaid text, or a deep-linked URL.",
      how: "Open Export and choose SVG, Mermaid (.mmd), or Copy share link.",
      example: "symray-sample_repo-local.svg",
    },
    filters: {
      title: "Node & Edge Filters",
      what: "Toggles symbol kinds (Files, Classes, Functions) and relationship edges live.",
      how: "Click any pill to isolate specific layers without re-indexing.",
      example: "Files + Imports -> module architecture",
    },
    "hide-tests": {
      title: "Hide Tests",
      what: "Excludes test files and test functions along with their connected edges.",
      how: "Check Hide tests to focus strictly on production code paths.",
      example: "Hides tests/test_sample.py nodes",
    },
    "cluster-folders": {
      title: "Cluster by Folder",
      what: "Collapses directories into folder super-nodes with aggregated link counts.",
      how: "Enable Cluster folders, then click any cluster box to expand it in place.",
      example: "pkg/sub/ (2 files, 3 symbols)",
    },
    "symbol-tree": {
      title: "Symbol Tree",
      what: "Lists indexed files, classes, and functions grouped by folder with complexity pills.",
      how: "Press / to filter by name or click any symbol to pan and inspect it.",
      example: "hub.py::HubService.process",
    },
    "canvas-proof": {
      title: "Interactive Graph & Edge Proof",
      what: "Visualizes symbols and edge highlights (coral = upstream blast radius, slate = direct links, violet = traced path).",
      how: "Click a node to isolate connections, click an edge for file:line proof, or press Esc to reset.",
      example: "hub.py:14 -> normalize_token(token)",
    },
    "blast-radius": {
      title: "Upstream Blast Radius",
      what: "Computes every caller and importer transitively affected if this symbol changes.",
      how: "Select a symbol to inspect callers ranked by hop depth (d1, d2, ...).",
      example: "hub.py::normalize_token -> d2 routes.py",
    },
    "affected-tests": {
      title: "Affected Tests",
      what: "Finds test functions inside the selected symbol's upstream blast radius.",
      how: "Click any green test pill to jump directly to the impacted test node.",
      example: "test_hub_normalize, test_worker_pipeline",
    },
    "trace-path": {
      title: "Trace Path (A to B)",
      what: "Finds the shortest directed call or import chain between two symbols.",
      how: "Choose From and To symbols and click Trace path to highlight in violet.",
      example: "dispatch -> record_metric -> normalize_token",
    },
    "circular-imports": {
      title: "Circular Imports",
      what: "Detects file-level import cycles that cause tight coupling or import-order bugs.",
      how: "Click a cycle row to highlight all participating files and edges in coral.",
      example: "cycle_a.py -> cycle_b.py -> cycle_a.py",
    },
    "hub-files": {
      title: "Hub Files",
      what: "Ranks modules by external fan-in to surface high-leverage shared dependencies.",
      how: "Click any hub row to pan to the module and inspect its dependents.",
      example: "hub.py (fan-in 4, 4 symbols)",
    },
    "high-complexity": {
      title: "High Complexity",
      what: "Flags functions whose cyclomatic complexity meets or exceeds the threshold.",
      how: "Adjust the >= threshold or click a row to inspect and trace the function.",
      example: "complex_ops.py::evaluate_rules (CC 12)",
    },
    "dead-code": {
      title: "Dead Code Candidates",
      what: "Lists non-entrypoint symbols with zero incoming calls or imports.",
      how: "Click a candidate row to verify its context before removing unused code.",
      example: "unused.py::orphan_function (L14)",
    },
    "ask-graphrag": {
      title: "Ask GraphRAG",
      what: "Answers architecture questions grounded in bounded k-hop subgraphs and verified citations.",
      how: "Click a starter chip or ask a question below, click verified citations to pan to symbols, or configure optional BYOK (key held in sessionStorage).",
      example: "\"What breaks if normalize_token changes?\"",
    },
  };

  /* ------------------------------------------------------------------------
     Utilities & Theme
     ------------------------------------------------------------------------ */

  function encodePathSegments(symbolId) {
    return String(symbolId)
      .split("/")
      .map((seg) => encodeURIComponent(seg))
      .join("/");
  }

  function cssVar(name, fallback) {
    const val = getComputedStyle(els.root).getPropertyValue(name).trim();
    return val || fallback;
  }

  function getTheme() {
    return els.root.getAttribute("data-theme") === "dark" ? "dark" : "light";
  }

  function applyTheme(theme) {
    const resolved = theme === "dark" ? "dark" : "light";
    els.root.setAttribute("data-theme", resolved);
    if (els.themeToggle) {
      els.themeToggle.setAttribute("aria-pressed", String(resolved === "dark"));
      els.themeToggle.title = resolved === "dark" ? "Switch to light theme" : "Switch to dark theme";
    }
    try {
      localStorage.setItem(THEME_STORAGE_KEY, resolved);
    } catch (_err) {
      // Ignore storage errors
    }
    updateThemeColorsInSvg();
  }

  function showToast(message, isError = false, durationMs = null) {
    if (!els.statusToast) return;
    els.statusToast.textContent = message;
    els.statusToast.classList.toggle("is-error", Boolean(isError));
    els.statusToast.hidden = false;
    if (state.toastTimer) {
      clearTimeout(state.toastTimer);
    }
    const timeout = durationMs != null ? durationMs : isError ? 4500 : 2400;
    state.toastTimer = window.setTimeout(() => {
      els.statusToast.hidden = true;
    }, timeout);
  }

  function folderOf(filePath) {
    const idx = String(filePath || "").lastIndexOf("/");
    return idx === -1 ? "." : filePath.slice(0, idx);
  }

  function shortLabel(node) {
    if (node.isCluster) {
      return node.folder === "." ? "./" : `${node.folder}/`;
    }
    if (node.kind === "file") {
      const parts = String(node.file_path || node.name).split("/");
      return parts[parts.length - 1];
    }
    return node.name;
  }

  function nodeRadius(node) {
    if (node.isCluster) return 18;
    if (node.kind === "file") return 13;
    if (node.kind === "class") return 10;
    return 8;
  }

  function nodeColorVar(node) {
    if (node.isCluster) return cssVar("--node-file", "#4F46E5");
    if (node.is_test) return cssVar("--node-test", "#10B981");
    if (node.kind === "file") return cssVar("--node-file", "#4F46E5");
    if (node.kind === "class") return cssVar("--node-class", "#0D9488");
    return cssVar("--node-function", "#D97706");
  }

  const LANG_META = {
    python: { badge: "PY", label: "Python" },
    typescript: { badge: "TS", label: "TypeScript" },
    javascript: { badge: "JS", label: "JavaScript" },
    java: { badge: "JAVA", label: "Java" },
    go: { badge: "GO", label: "Go" },
    rust: { badge: "RS", label: "Rust" },
  };

  function normalizeLang(lang) {
    return String(lang || "python").trim().toLowerCase() || "python";
  }

  function formatLangBadge(lang) {
    const key = normalizeLang(lang);
    return LANG_META[key]?.badge || key.toUpperCase();
  }

  function formatLangLabel(lang) {
    const key = normalizeLang(lang);
    return LANG_META[key]?.label || key;
  }

  function isPolyglotGraph() {
    return state.availableLanguages.length >= 2;
  }

  function nodePassesLanguageFilter(node) {
    if (!isPolyglotGraph()) return true;
    return state.langFilters.has(normalizeLang(node.language));
  }

  function syncAvailableLanguages(resetFilters = false) {
    const order = ["python", "typescript", "javascript", "java", "go", "rust"];
    const found = new Set(state.rawNodes.map((n) => normalizeLang(n.language)));
    state.availableLanguages = Array.from(found).sort((a, b) => {
      const ia = order.indexOf(a);
      const ib = order.indexOf(b);
      if (ia !== -1 && ib !== -1) return ia - ib;
      if (ia !== -1) return -1;
      if (ib !== -1) return 1;
      return a.localeCompare(b);
    });
    const hasOverlap = state.availableLanguages.some((l) => state.langFilters.has(l));
    if (resetFilters || !hasOverlap) {
      state.langFilters = new Set(state.availableLanguages);
    } else {
      state.langFilters = new Set(
        state.availableLanguages.filter((l) => state.langFilters.has(l))
      );
    }
    renderLanguageFilters();
  }

  function renderLanguageFilters() {
    if (!els.langFilterGroup) return;
    els.langFilterGroup.innerHTML = "";
    if (!isPolyglotGraph()) {
      els.langFilterGroup.hidden = true;
      return;
    }
    els.langFilterGroup.hidden = false;
    state.availableLanguages.forEach((lang) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const active = state.langFilters.has(lang);
      btn.className = active ? "filter-pill is-active" : "filter-pill";
      btn.dataset.filterLang = lang;
      btn.setAttribute("aria-pressed", String(active));
      btn.textContent = formatLangLabel(lang);
      btn.addEventListener("click", () => {
        if (state.langFilters.has(lang)) {
          state.langFilters.delete(lang);
          btn.classList.remove("is-active");
          btn.setAttribute("aria-pressed", "false");
        } else {
          state.langFilters.add(lang);
          btn.classList.add("is-active");
          btn.setAttribute("aria-pressed", "true");
        }
        renderSymbolTree();
        rebuildAndRenderGraph(false);
      });
      els.langFilterGroup.appendChild(btn);
    });
  }

  function getExportPrefix() {
    const rawName = (state.meta && state.meta.repo_name ? state.meta.repo_name : "").trim();
    const safeName = rawName.replace(/[^a-zA-Z0-9._-]+/g, "-");
    const sha = (state.meta && state.meta.commit_sha ? state.meta.commit_sha : "").trim();
    const refTag = sha ? sha.slice(0, 7) : "local";
    return safeName ? `symray-${safeName}-${refTag}` : `symray-${refTag}`;
  }

  function appendSnapshotQuery(path, extraParams = null) {
    const params = extraParams instanceof URLSearchParams
      ? new URLSearchParams(extraParams)
      : new URLSearchParams(extraParams || {});
    if (state.snapshotId) {
      params.set("snapshot_id", state.snapshotId);
    }
    const qs = params.toString();
    return qs ? `${path}?${qs}` : path;
  }

  function handleExpiredSnapshot(res, detailMessage = "") {
    if (res && res.status === 404 && state.snapshotId && state.snapshotId.startsWith("gh_")) {
      state.snapshotId = "";
      showToast(
        detailMessage || "Snapshot expired or was evicted. Click Analyze to re-index.",
        true
      );
      return true;
    }
    return false;
  }

  function updateUrlState() {
    const params = new URLSearchParams();
    const ghOwnerRepo = parseOwnerRepoFromMeta();
    if (window.location.pathname === "/" && ghOwnerRepo) {
      params.set("repo", `${ghOwnerRepo.owner}/${ghOwnerRepo.repo}`);
    }
    if (state.selectedNodeId) params.set("node", state.selectedNodeId);
    if (state.pathToId) params.set("target", state.pathToId);
    if (state.activeTab && state.activeTab !== "inspector") params.set("tab", state.activeTab);
    if (state.hideTests) params.set("hide_tests", "1");
    if (state.clusterMode) params.set("cluster", "1");

    const qs = params.toString();
    const nextUrl = qs ? `${window.location.pathname}?${qs}` : window.location.pathname;
    window.history.replaceState(null, "", nextUrl);
  }

  function readInitialUrlState() {
    const params = new URLSearchParams(window.location.search);
    return {
      repo: (params.get("repo") || "").trim(),
      node: params.get("node") || "",
      target: params.get("target") || "",
      tab: params.get("tab") || "inspector",
      hideTests: params.get("hide_tests") === "1" || params.get("hide_tests") === "true",
      cluster: params.get("cluster") === "1" || params.get("cluster") === "true",
    };
  }

  /* ------------------------------------------------------------------------
     Shell Controls (Sidebars, Tabs, Popovers)
     ------------------------------------------------------------------------ */

  function syncCanvasSize() {
    if (!els.canvasPane || !state.svgSelection) return;
    const rect = els.canvasPane.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      state.width = rect.width;
      state.height = rect.height;
      state.svgSelection.attr("width", rect.width).attr("height", rect.height);
    }
  }

  function clampPanelWidth(side, rawWidth) {
    const minW = side === "left" ? LEFT_WIDTH_MIN : RIGHT_WIDTH_MIN;
    const maxW = side === "left" ? LEFT_WIDTH_MAX : RIGHT_WIDTH_MAX;
    const otherEl = side === "left" ? els.rightDrawer : els.leftSidebar;
    const otherWidth =
      otherEl && !otherEl.classList.contains("is-collapsed")
        ? otherEl.getBoundingClientRect().width
        : 0;
    const viewportCap = Math.max(minW, window.innerWidth - otherWidth - 260);
    return Math.round(Math.max(minW, Math.min(maxW, viewportCap, rawWidth)));
  }

  function applyPanelWidth(side, width, persist = false) {
    const cssVarName = side === "left" ? "--left-panel-width" : "--right-panel-width";
    const storageKey = side === "left" ? LEFT_WIDTH_STORAGE_KEY : RIGHT_WIDTH_STORAGE_KEY;
    if (width == null) {
      els.root.style.removeProperty(cssVarName);
      if (persist) {
        try {
          localStorage.removeItem(storageKey);
        } catch (_err) {
          // Ignore storage errors
        }
      }
    } else {
      const clamped = clampPanelWidth(side, width);
      els.root.style.setProperty(cssVarName, `${clamped}px`);
      if (persist) {
        try {
          localStorage.setItem(storageKey, String(clamped));
        } catch (_err) {
          // Ignore storage errors
        }
      }
    }
    window.requestAnimationFrame(syncCanvasSize);
  }

  function hydratePanelWidths() {
    try {
      const leftRaw = localStorage.getItem(LEFT_WIDTH_STORAGE_KEY);
      if (leftRaw !== null) {
        const parsed = Number.parseInt(leftRaw, 10);
        if (Number.isFinite(parsed)) applyPanelWidth("left", parsed, false);
      }
      const rightRaw = localStorage.getItem(RIGHT_WIDTH_STORAGE_KEY);
      if (rightRaw !== null) {
        const parsed = Number.parseInt(rightRaw, 10);
        if (Number.isFinite(parsed)) applyPanelWidth("right", parsed, false);
      }
    } catch (_err) {
      // Ignore storage errors
    }
  }

  function bindPanelResizer(handleEl, side) {
    if (!handleEl) return;
    const panelEl = side === "left" ? els.leftSidebar : els.rightDrawer;
    if (!panelEl) return;

    handleEl.addEventListener("dblclick", (event) => {
      event.preventDefault();
      const defaultW = side === "left" ? DEFAULT_LEFT_WIDTH : DEFAULT_RIGHT_WIDTH;
      applyPanelWidth(side, null, true);
      showToast(`Reset ${side} panel width (${defaultW}px).`);
    });

    handleEl.addEventListener("pointerdown", (event) => {
      if (event.button !== 0 || panelEl.classList.contains("is-collapsed")) return;
      event.preventDefault();

      const startX = event.clientX;
      const startWidth = panelEl.getBoundingClientRect().width;
      const pointerId = event.pointerId;
      let latestWidth = startWidth;

      document.body.classList.add("is-resizing");
      handleEl.classList.add("is-dragging");
      if (handleEl.setPointerCapture) {
        try {
          handleEl.setPointerCapture(pointerId);
        } catch (_err) {
          // Ignore pointer capture errors
        }
      }

      const onMove = (moveEvt) => {
        const delta = moveEvt.clientX - startX;
        const candidate = side === "left" ? startWidth + delta : startWidth - delta;
        latestWidth = clampPanelWidth(side, candidate);
        applyPanelWidth(side, latestWidth, false);
      };

      const finish = () => {
        document.body.classList.remove("is-resizing");
        handleEl.classList.remove("is-dragging");
        handleEl.removeEventListener("pointermove", onMove);
        handleEl.removeEventListener("pointerup", finish);
        handleEl.removeEventListener("pointercancel", finish);
        applyPanelWidth(side, latestWidth, true);
      };

      handleEl.addEventListener("pointermove", onMove);
      handleEl.addEventListener("pointerup", finish);
      handleEl.addEventListener("pointercancel", finish);
    });
  }

  function setLeftSidebarOpen(isOpen) {
    if (!els.leftSidebar || !els.toggleLeftSidebar) return;
    els.leftSidebar.classList.toggle("is-collapsed", !isOpen);
    els.toggleLeftSidebar.setAttribute("aria-expanded", String(isOpen));
    if (els.leftResizer) els.leftResizer.classList.toggle("is-hidden", !isOpen);
    window.setTimeout(syncCanvasSize, 160);
  }

  function setRightDrawerOpen(isOpen) {
    if (!els.rightDrawer || !els.toggleRightDrawer) return;
    els.rightDrawer.classList.toggle("is-collapsed", !isOpen);
    els.toggleRightDrawer.setAttribute("aria-expanded", String(isOpen));
    if (els.rightResizer) els.rightResizer.classList.toggle("is-hidden", !isOpen);
    window.setTimeout(syncCanvasSize, 160);
  }

  function activateDrawerTab(tabName, syncUrl = true) {
    const resolved = els.tabPanels[tabName] ? tabName : "inspector";
    state.activeTab = resolved;

    els.tabButtons.forEach((btn) => {
      const active = btn.dataset.tab === resolved;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", String(active));
    });

    Object.entries(els.tabPanels).forEach(([key, panel]) => {
      if (!panel) return;
      const active = key === resolved;
      panel.classList.toggle("is-active", active);
      panel.hidden = !active;
    });

    if (resolved === "rag") {
      loadRagStatus();
    }
    if (syncUrl) updateUrlState();
  }

  function setExportMenuOpen(isOpen) {
    if (!els.exportMenuBtn || !els.exportDropdown) return;
    els.exportDropdown.hidden = !isOpen;
    els.exportMenuBtn.setAttribute("aria-expanded", String(isOpen));
  }

  function closeProofPopover() {
    if (els.proofPopover) {
      els.proofPopover.hidden = true;
    }
  }

  function hideInfoTooltip() {
    if (!els.infoTooltip) return;
    els.infoTooltip.classList.remove("is-visible");
    els.infoTooltip.hidden = true;
  }

  function showInfoTooltip(anchorEl) {
    if (!els.infoTooltip || !anchorEl) return;
    const key = anchorEl.dataset.infoKey;
    const info = key ? FEATURE_INFO[key] : null;
    if (!info) return;

    els.infoTooltip.innerHTML = "";

    const titleEl = document.createElement("p");
    titleEl.className = "info-tip-title";
    titleEl.textContent = info.title;

    const whatEl = document.createElement("p");
    whatEl.className = "info-tip-row";
    const whatStrong = document.createElement("strong");
    whatStrong.textContent = "What: ";
    whatEl.appendChild(whatStrong);
    whatEl.appendChild(document.createTextNode(info.what));

    const howEl = document.createElement("p");
    howEl.className = "info-tip-row";
    const howStrong = document.createElement("strong");
    howStrong.textContent = "How: ";
    howEl.appendChild(howStrong);
    howEl.appendChild(document.createTextNode(info.how));

    const exEl = document.createElement("div");
    exEl.className = "info-tip-example";
    exEl.textContent = `e.g. ${info.example}`;

    els.infoTooltip.appendChild(titleEl);
    els.infoTooltip.appendChild(whatEl);
    els.infoTooltip.appendChild(howEl);
    els.infoTooltip.appendChild(exEl);

    els.infoTooltip.hidden = false;
    const tipRect = els.infoTooltip.getBoundingClientRect();
    const anchorRect = anchorEl.getBoundingClientRect();
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const margin = 8;
    const gap = 8;

    let top = anchorRect.bottom + gap;
    if (top + tipRect.height > vh - margin) {
      top = anchorRect.top - tipRect.height - gap;
    }
    top = Math.max(margin, Math.min(top, vh - tipRect.height - margin));

    let left = anchorRect.left + anchorRect.width / 2 - tipRect.width / 2;
    left = Math.max(margin, Math.min(left, vw - tipRect.width - margin));

    els.infoTooltip.style.top = `${Math.round(top)}px`;
    els.infoTooltip.style.left = `${Math.round(left)}px`;
    els.infoTooltip.classList.add("is-visible");
  }

  function bindInfoBadges() {
    document.querySelectorAll(".info-badge[data-info-key]").forEach((badge) => {
      badge.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
      });
      badge.addEventListener("mouseenter", () => showInfoTooltip(badge));
      badge.addEventListener("focusin", () => showInfoTooltip(badge));
      badge.addEventListener("mouseleave", hideInfoTooltip);
      badge.addEventListener("focusout", hideInfoTooltip);
    });
    document.addEventListener("scroll", hideInfoTooltip, true);
  }

  /* ------------------------------------------------------------------------
     GitHub URL-Swap & Meta Helpers
     ------------------------------------------------------------------------ */

  const RESERVED_SWAP_PREFIXES = new Set(["api", "static", "docs", "redoc", "openapi.json", "favicon.ico"]);

  function parseOwnerRepoFromMeta() {
    const src = String(state.meta?.source_url || "").trim();
    if (src.toLowerCase().startsWith("https://github.com/")) {
      const parts = src.slice("https://github.com/".length).split("/").filter(Boolean);
      if (parts.length >= 2) {
        return { owner: parts[0], repo: parts[1] };
      }
    }
    const name = String(state.meta?.repo_name || "").trim();
    if (name.includes("/") && !name.includes("\\")) {
      const parts = name.split("/").filter(Boolean);
      if (parts.length === 2) {
        return { owner: parts[0], repo: parts[1] };
      }
    }
    return null;
  }

  function swapPathFromMeta(meta, prMeta = null) {
    if (prMeta && prMeta.owner && prMeta.repo && prMeta.number) {
      return `/${encodeURIComponent(prMeta.owner)}/${encodeURIComponent(prMeta.repo)}/pull/${prMeta.number}`;
    }
    const src = String(meta?.source_url || "").trim();
    if (!src.toLowerCase().startsWith("https://github.com/")) {
      return "/";
    }
    try {
      const u = new URL(src);
      return u.pathname || "/";
    } catch (_err) {
      return "/";
    }
  }

  function replaceBrowserPath(nextPath, keepQuery = false) {
    const cleanPath = nextPath && nextPath.startsWith("/") ? nextPath : "/";
    const search = keepQuery ? window.location.search : "";
    window.history.replaceState(null, "", `${cleanPath}${search}`);
  }

  function parseUrlSwapLocation() {
    const parts = window.location.pathname.split("/").filter(Boolean);
    if (parts.length < 2) return null;
    if (RESERVED_SWAP_PREFIXES.has(parts[0].toLowerCase())) return null;

    const owner = decodeURIComponent(parts[0]);
    const repo = decodeURIComponent(parts[1]);
    if (parts.length === 2) {
      return {
        type: "repo",
        owner,
        repo,
        url: `https://github.com/${owner}/${repo}`,
      };
    }
    if (parts[2] === "pull" && parts.length >= 4 && /^\d+$/.test(parts[3])) {
      return {
        type: "pull",
        owner,
        repo,
        prNumber: Number.parseInt(parts[3], 10),
        url: `https://github.com/${owner}/${repo}/pull/${parts[3]}`,
      };
    }
    if (parts[2] === "tree" && parts.length >= 4) {
      const tail = parts.slice(3).map((seg) => decodeURIComponent(seg)).join("/");
      return {
        type: "tree",
        owner,
        repo,
        url: `https://github.com/${owner}/${repo}/tree/${tail}`,
      };
    }
    return null;
  }

  function isPullRequestInput(raw) {
    return /\/pull\/\d+(?:\/(?:files|commits|checks))?\/?$/i.test(String(raw || "").trim());
  }

  function isGitHubInput(raw) {
    const text = String(raw || "").trim();
    if (!text) return false;
    if (/^(?:https?:\/\/)?(?:www\.)?github\.com\//i.test(text)) return true;
    if (text.includes("\\") || text.startsWith("/") || text.startsWith("./") || text.startsWith("../") || /^[A-Za-z]:/.test(text)) {
      return false;
    }
    const parts = text.split("/").filter(Boolean);
    if (parts.length === 2) return true;
    if (parts.length >= 4 && (parts[2] === "tree" || parts[2] === "pull")) return true;
    return false;
  }

  /* ------------------------------------------------------------------------
     Data Loading (/api/status, /api/graph, /api/health, POST /api/index)
     ------------------------------------------------------------------------ */

  async function loadStatus() {
    const res = await fetch(appendSnapshotQuery("/api/status"), {
      headers: { Accept: "application/json" },
    });
    if (!res.ok) {
      const errPayload = await res.json().catch(() => ({}));
      handleExpiredSnapshot(res, errPayload.detail);
      return;
    }
    const data = await res.json();

    state.publicMode = Boolean(data.public_mode);
    if (data.snapshot_id) {
      state.snapshotId = data.snapshot_id;
    }
    state.meta = data.repo_meta || state.meta;

    if (els.nodeCount) els.nodeCount.textContent = String(data.node_count ?? 0);
    if (els.edgeCount) els.edgeCount.textContent = String(data.edge_count ?? 0);
    if (els.repoBadge) {
      const name = (state.meta.repo_name || "").trim();
      els.repoBadge.textContent = name || "Unindexed";
      els.repoBadge.title = state.meta.source_url || name || "No repository indexed";
    }
    const ghOwnerRepo = parseOwnerRepoFromMeta();
    const showPurge = Boolean(ghOwnerRepo) || state.publicMode;
    if (els.purgeCacheWrap) els.purgeCacheWrap.hidden = !showPurge;
    if (els.purgeCacheBtn) els.purgeCacheBtn.disabled = !ghOwnerRepo;
    if (els.ragLocalCommands) els.ragLocalCommands.hidden = !state.publicMode;
    if (els.cmdServeSnippet) {
      els.cmdServeSnippet.textContent = ghOwnerRepo
        ? `uvx symray serve --github ${ghOwnerRepo.owner}/${ghOwnerRepo.repo}`
        : "uvx symray serve";
    }
    renderShowcaseBar();
  }

  function renderShowcaseBar() {
    if (!els.showcaseBar || !els.showcaseChips) return;
    if (!state.publicMode || !Array.isArray(state.showcaseRepos) || state.showcaseRepos.length === 0) {
      els.showcaseBar.hidden = true;
      els.showcaseChips.innerHTML = "";
      return;
    }

    els.showcaseBar.hidden = false;
    els.showcaseChips.innerHTML = "";
    const activeOwnerRepo = parseOwnerRepoFromMeta();
    const activeSlug = activeOwnerRepo
      ? `${activeOwnerRepo.owner}/${activeOwnerRepo.repo}`.toLowerCase()
      : "";

    state.showcaseRepos.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const isWarm = Boolean(item.warm && item.snapshot_id);
      const isActive = activeSlug === String(item.full_name || "").toLowerCase();
      btn.className = "showcase-chip";
      if (isWarm) btn.classList.add("is-warm");
      if (isActive) btn.classList.add("is-active");
      btn.disabled = state.showcaseBusy;
      btn.title = isWarm
        ? `${item.full_name} · Warm snapshot (${item.node_count} nodes)`
        : `Click to index ${item.full_name}`;

      const dot = document.createElement("span");
      dot.className = "showcase-warm-dot";
      dot.setAttribute("aria-hidden", "true");

      const labelSpan = document.createElement("span");
      labelSpan.textContent = item.label || item.repo;

      btn.appendChild(dot);
      btn.appendChild(labelSpan);

      if (item.language) {
        const langPill = document.createElement("span");
        langPill.className = "showcase-lang-pill mono";
        langPill.textContent = formatLangBadge(item.language);
        btn.appendChild(langPill);
      }

      btn.addEventListener("click", () => {
        loadShowcaseRepo(item, { preserveQuery: false });
      });
      els.showcaseChips.appendChild(btn);
    });
  }

  async function loadShowcaseList() {
    if (!state.publicMode) {
      state.showcaseRepos = [];
      renderShowcaseBar();
      return [];
    }
    try {
      const res = await fetch("/api/showcase", { headers: { Accept: "application/json" } });
      if (!res.ok) return [];
      const payload = await res.json();
      state.showcaseRepos = Array.isArray(payload.repos) ? payload.repos : [];
      renderShowcaseBar();
      return state.showcaseRepos;
    } catch (_err) {
      return [];
    }
  }

  function syncFilterControlsUI() {
    if (els.hideTestsToggle) {
      els.hideTestsToggle.checked = Boolean(state.hideTests);
    }
    els.nodeFilterBtns.forEach((btn) => {
      const kind = btn.dataset.filterNode;
      if (!kind) return;
      const active = state.nodeFilters.has(kind);
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
  }

  function applyLargeGraphAutoGuard(nodes, respectInitialHideTests = false) {
    const totalNodes = Array.isArray(nodes) ? nodes.length : 0;
    let notice = "";

    if (totalNodes > LARGE_GRAPH_HIDE_TESTS_THRESHOLD) {
      state.hideTests = true;
      const visibleAfterHideTests = nodes.filter((n) => !n.is_test).length;
      if (visibleAfterHideTests > LARGE_GRAPH_ARCH_VIEW_THRESHOLD) {
        state.nodeFilters = new Set(["file", "class"]);
        notice =
          "Large graph mode: hid tests & functions for smooth performance — toggle them back in Filters anytime.";
      } else {
        state.nodeFilters = new Set(["file", "class", "function"]);
        notice =
          "Large graph mode: hid tests for smooth performance — toggle them back in Filters anytime.";
      }
    } else {
      state.hideTests = Boolean(respectInitialHideTests);
      state.nodeFilters = new Set(["file", "class", "function"]);
    }

    state.lastAutoGuardNotice = notice;
    syncFilterControlsUI();
    updateUrlState();
    return notice;
  }

  function isNodeVisibleByGlobalFilters(node) {
    if (!node) return false;
    return (
      !(state.hideTests && node.is_test) &&
      state.nodeFilters.has(node.kind) &&
      nodePassesLanguageFilter(node)
    );
  }

  function setsEqual(a, b) {
    if (a.size !== b.size) return false;
    for (const item of a) {
      if (!b.has(item)) return false;
    }
    return true;
  }

  function buildSelectiveFocusPins(targetId) {
    const next = new Set([targetId]);
    const targetNode = state.nodesById.get(targetId);

    // Anchor to parent class and parent file via `contains` edges (and file_path fallback)
    const directParents = [];
    state.rawEdges.forEach((e) => {
      if (e.kind === "contains" && e.target_id === targetId && state.nodesById.has(e.source_id)) {
        next.add(e.source_id);
        directParents.push(e.source_id);
      }
    });
    if (directParents.length > 0) {
      const parentSet = new Set(directParents);
      state.rawEdges.forEach((e) => {
        if (
          e.kind === "contains" &&
          parentSet.has(e.target_id) &&
          state.nodesById.has(e.source_id)
        ) {
          next.add(e.source_id);
        }
      });
    }
    if (targetNode && targetNode.file_path && state.nodesById.has(targetNode.file_path)) {
      next.add(targetNode.file_path);
    }

    // Add up to 25 direct 1-hop callers/callees/importers so high-fan-in hubs don't explode
    let neighborCount = 0;
    for (let i = 0; i < state.rawEdges.length; i += 1) {
      if (neighborCount >= SELECTIVE_REVEAL_NEIGHBOR_CAP) break;
      const e = state.rawEdges[i];
      if (e.kind === "contains") continue;
      let neighborId = null;
      if (e.source_id === targetId) neighborId = e.target_id;
      else if (e.target_id === targetId) neighborId = e.source_id;
      if (!neighborId || neighborId === targetId || next.has(neighborId)) continue;
      if (!state.nodesById.has(neighborId)) continue;
      next.add(neighborId);
      neighborCount += 1;
    }

    return next;
  }

  function pinFocusSubgraph(targetId) {
    const node = state.nodesById.get(targetId);
    if (!node) return false;

    const isHidden = !isNodeVisibleByGlobalFilters(node);
    let nextPins = new Set();
    if (isHidden) {
      nextPins = buildSelectiveFocusPins(targetId);
    }

    const pinsChanged = !setsEqual(state.pinnedNodeIds, nextPins);
    state.pinnedNodeIds = nextPins;

    let clusterExpanded = false;
    if (state.clusterMode) {
      const idsToExpand = isHidden ? Array.from(nextPins) : [targetId];
      idsToExpand.forEach((id) => {
        const member = state.nodesById.get(id);
        if (member) {
          const folder = folderOf(member.file_path);
          if (!state.expandedFolders.has(folder)) {
            state.expandedFolders.add(folder);
            clusterExpanded = true;
          }
        }
      });
    }

    if (pinsChanged || clusterExpanded) {
      rebuildAndRenderGraph(false);
    }

    if (isHidden) {
      if (!state.nodeFilters.has("function") && node.kind === "function") {
        showToast("Showing selected function + direct links (global Functions filter still off)");
      } else if (state.hideTests && node.is_test) {
        showToast("Showing selected test + direct links (Hide tests still on)");
      } else {
        showToast("Showing selected symbol + direct links");
      }
      return true;
    }
    return false;
  }

  function pinHiddenNodes(nodeIds, cap = Infinity) {
    const ids = Array.isArray(nodeIds) ? nodeIds : [nodeIds];
    let addedHidden = false;
    let clusterExpanded = false;
    let addedCount = 0;

    for (let i = 0; i < ids.length; i += 1) {
      const id = ids[i];
      const node = state.nodesById.get(id);
      if (!node) continue;
      if (state.clusterMode) {
        const folder = folderOf(node.file_path);
        if (!state.expandedFolders.has(folder)) {
          state.expandedFolders.add(folder);
          clusterExpanded = true;
        }
      }
      if (!isNodeVisibleByGlobalFilters(node) && !state.pinnedNodeIds.has(id)) {
        if (addedCount >= cap) continue;
        state.pinnedNodeIds.add(id);
        addedHidden = true;
        addedCount += 1;
      }
    }

    if (addedHidden || clusterExpanded) {
      rebuildAndRenderGraph(false);
    }
    return addedHidden;
  }

  async function loadShowcaseRepo(item, options = {}) {
    if (!item || !item.full_name || state.showcaseBusy) return false;
    const { preserveQuery = false } = options;
    if (els.repoInput) els.repoInput.value = item.full_name;

    if (item.warm && item.snapshot_id) {
      state.showcaseBusy = true;
      renderShowcaseBar();
      if (els.headerProgress) els.headerProgress.hidden = false;
      try {
        const res = await fetch(
          `/api/status?snapshot_id=${encodeURIComponent(item.snapshot_id)}`,
          { headers: { Accept: "application/json" } }
        );
        if (res.ok) {
          state.snapshotId = item.snapshot_id;
          clearPrImpact(false);
          clearSelection(false);
          state.langFilters.clear();
          state.savedPositions.clear();
          state.expandedFolders.clear();
          await Promise.all([
            loadStatus(),
            loadGraph({ applyAutoGuard: true }),
            loadHealth(),
          ]);
          replaceBrowserPath(swapPathFromMeta(state.meta, null), preserveQuery);
          if (state.lastAutoGuardNotice) {
            showToast(state.lastAutoGuardNotice, false, 5200);
          } else {
            showToast(`Loaded ${item.full_name} (${state.rawNodes.length} nodes, warm cache).`);
          }
          return true;
        }
        // Snapshot expired between /api/showcase and click; clear warm flag and index once
        item.warm = false;
        item.snapshot_id = null;
      } finally {
        state.showcaseBusy = false;
        if (els.headerProgress) els.headerProgress.hidden = true;
        renderShowcaseBar();
      }
    }

    return runIndexOrPr(item.full_name, { preserveQuery });
  }

  async function loadGraph(options = {}) {
    const { applyAutoGuard = false, respectInitialHideTests = false } = options;
    const params = new URLSearchParams();
    params.set("hide_tests", "false");
    params.set("cluster", String(state.clusterMode));

    const res = await fetch(appendSnapshotQuery("/api/graph", params), {
      headers: { Accept: "application/json" },
    });
    if (!res.ok) {
      const errPayload = await res.json().catch(() => ({}));
      if (handleExpiredSnapshot(res, errPayload.detail)) {
        return;
      }
      throw new Error(errPayload.detail || `Failed to load graph (${res.status})`);
    }
    const data = await res.json();

    if (data.snapshot_id) {
      state.snapshotId = data.snapshot_id;
    }
    state.meta = data.meta || state.meta;
    state.rawNodes = data.nodes || [];
    state.rawEdges = data.edges || [];
    state.rawClusters = data.clusters || [];
    state.nodesById = new Map(state.rawNodes.map((n) => [n.id, n]));
    state.edgesById = new Map(state.rawEdges.map((e) => [e.id, e]));

    if (applyAutoGuard) {
      state.pinnedNodeIds.clear();
      applyLargeGraphAutoGuard(state.rawNodes, respectInitialHideTests);
    }
    syncAvailableLanguages(false);
    populatePathSelects();
    if (els.symbolSearch && els.symbolSearch.hasAttribute("readonly")) {
      els.symbolSearch.value = "";
      state.searchQuery = "";
    }
    renderSymbolTree();
    rebuildAndRenderGraph(true);
    renderShowcaseBar();
  }

  async function loadHealth() {
    const threshold = Math.max(1, Number.parseInt(els.complexityThresholdInput?.value || "10", 10) || 10);
    const params = new URLSearchParams({ complexity_threshold: String(threshold) });
    const res = await fetch(appendSnapshotQuery("/api/health", params), {
      headers: { Accept: "application/json" },
    });
    if (!res.ok) {
      const errPayload = await res.json().catch(() => ({}));
      handleExpiredSnapshot(res, errPayload.detail);
      return;
    }
    state.health = await res.json();
    renderHealthReport();
  }

  function clearPrImpact(updateHighlights = true) {
    state.prResult = null;
    state.prChangedNodeIds.clear();
    state.prBlastNodeIds.clear();
    if (els.prImpactSection) els.prImpactSection.hidden = true;
    if (updateHighlights) applyGraphHighlights();
  }

  function renderPrImpact(result) {
    state.prResult = result;
    state.prChangedNodeIds = new Set((result.changed_symbols || []).map((n) => n.id));
    state.prBlastNodeIds = new Set((result.blast_radius || []).map((n) => n.id));

    if (!els.prImpactSection) return;
    els.prImpactSection.hidden = false;

    const pr = result.pr_meta || {};
    if (els.prImpactSummary) {
      const changedFilesCount = (result.changed_files || []).length;
      const blastCount = (result.blast_radius || []).length;
      const testsCount = (result.affected_tests || []).length;
      const cyclesCount = (result.new_cycles || []).length;
      els.prImpactSummary.innerHTML =
        `<div class="pr-meta-row mono tabular">` +
        `<span>PR #${pr.number || "?"} (${escapeHtml(pr.state || "open")})</span>` +
        `<span>${escapeHtml(pr.head_ref || "")} -&gt; ${escapeHtml(pr.base_ref || "")}</span>` +
        `</div>` +
        `<p class="pr-title">${escapeHtml(pr.title || "Pull Request")}</p>` +
        `<div class="pr-stats-row mono tabular">` +
        `<span class="pr-stat-chip">${changedFilesCount} files</span>` +
        `<span class="pr-stat-chip is-blast">${blastCount} impacted</span>` +
        `<span class="pr-stat-chip">${testsCount} tests</span>` +
        `<span class="pr-stat-chip">${cyclesCount} cycles</span>` +
        `</div>`;
    }

    if (els.prChangedList) {
      els.prChangedList.innerHTML = "";
      const changed = result.changed_symbols || [];
      if (changed.length === 0) {
        els.prChangedList.innerHTML = '<p class="muted-note">No changed symbols matched in graph.</p>';
      } else {
        changed.slice(0, 40).forEach((sym) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "impact-row";
          btn.title = sym.id;
          btn.innerHTML = `<span class="impact-id mono">${escapeHtml(sym.id)}</span>` +
            `<span class="kind-badge" data-kind="${sym.is_test ? "test" : sym.kind}">${escapeHtml(sym.kind)}</span>`;
          btn.addEventListener("click", () => {
            selectNode(sym.id, { panTo: true, switchToInspector: true });
          });
          els.prChangedList.appendChild(btn);
        });
      }
    }

    if (els.prBlastList) {
      els.prBlastList.innerHTML = "";
      const blast = result.blast_radius || [];
      const depthMap = result.depth_map || {};
      if (blast.length === 0) {
        els.prBlastList.innerHTML = '<p class="muted-note">No upstream dependents affected.</p>';
      } else {
        blast.slice(0, 50).forEach((node) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "impact-row";
          btn.title = node.id;
          const idSpan = document.createElement("span");
          idSpan.className = "impact-id mono";
          idSpan.textContent = node.id;
          const depthSpan = document.createElement("span");
          depthSpan.className = "impact-depth mono tabular";
          depthSpan.textContent = `d${depthMap[node.id] ?? 1}`;
          btn.appendChild(idSpan);
          btn.appendChild(depthSpan);
          btn.addEventListener("click", () => {
            selectNode(node.id, { panTo: true, switchToInspector: true });
          });
          els.prBlastList.appendChild(btn);
        });
      }
    }

    if (els.prTestsList) {
      els.prTestsList.innerHTML = "";
      const tests = result.affected_tests || [];
      if (tests.length === 0) {
        els.prTestsList.innerHTML = '<p class="muted-note">No affected tests mapped.</p>';
      } else {
        tests.forEach((t) => {
          const pill = document.createElement("button");
          pill.type = "button";
          pill.className = "test-pill mono";
          pill.textContent = t.name;
          pill.title = t.id;
          pill.addEventListener("click", () => {
            selectNode(t.id, { panTo: true, switchToInspector: true });
          });
          els.prTestsList.appendChild(pill);
        });
      }
    }
  }

  async function runIndexOrPr(rawTarget, options = {}) {
    const { preserveQuery = false } = options;
    const trimmed = String(rawTarget || "").trim();
    if (!trimmed) {
      showToast("Enter a local repository path or GitHub URL to analyze.", true);
      return false;
    }

    if (els.headerProgress) els.headerProgress.hidden = false;
    if (els.analyzeBtn) els.analyzeBtn.disabled = true;

    try {
      if (isPullRequestInput(trimmed)) {
        const res = await fetch("/api/pr-impact", {
          method: "POST",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ url: trimmed }),
        });
        const payload = await res.json().catch(() => ({}));
        if (!res.ok) {
          showToast(payload.detail || `PR analysis failed (${res.status})`, true);
          return false;
        }

        clearSelection(false);
        state.snapshotId = payload.snapshot_id || "local";
        state.savedPositions.clear();
        state.expandedFolders.clear();
        replaceBrowserPath(swapPathFromMeta(payload.repo_meta, payload.pr_meta), preserveQuery);
        await Promise.all([
          loadStatus(),
          loadGraph({ applyAutoGuard: true }),
          loadHealth(),
        ]);
        renderPrImpact(payload);
        applyGraphHighlights();
        if (!preserveQuery) {
          setRightDrawerOpen(true);
          activateDrawerTab("inspector", false);
        }
        const cacheTag = payload.cached ? " (cached)" : "";
        if (state.lastAutoGuardNotice) {
          showToast(state.lastAutoGuardNotice, false, 5200);
        } else {
          showToast(
            `PR #${payload.pr_meta?.number}: ${payload.blast_radius?.length || 0} impacted symbols${cacheTag}.`
          );
        }
        return true;
      }

      const body = isGitHubInput(trimmed) ? { url: trimmed } : { path: trimmed };
      const res = await fetch("/api/index", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(body),
      });
      const payload = await res.json().catch(() => ({}));
      if (!res.ok) {
        showToast(payload.detail || `Indexing failed (${res.status})`, true);
        return false;
      }

      clearPrImpact(false);
      clearSelection(false);
      state.snapshotId = payload.snapshot_id || "local";
      state.langFilters.clear();
      state.savedPositions.clear();
      state.expandedFolders.clear();
      replaceBrowserPath(swapPathFromMeta(payload.repo_meta, null), preserveQuery);
      await Promise.all([
        loadStatus(),
        loadGraph({ applyAutoGuard: true }),
        loadHealth(),
      ]);
      await loadShowcaseList();
      const cacheTag = payload.cached ? " (cached)" : "";
      if (state.lastAutoGuardNotice) {
        showToast(state.lastAutoGuardNotice, false, 5200);
      } else {
        showToast(
          `Indexed ${payload.repo_meta?.repo_name || "repository"} (${payload.node_count} nodes)${cacheTag}.`
        );
      }
      return true;
    } catch (err) {
      showToast(err.message || "Failed to index repository.", true);
      return false;
    } finally {
      if (els.headerProgress) els.headerProgress.hidden = true;
      if (els.analyzeBtn) els.analyzeBtn.disabled = false;
    }
  }

  async function handleIndexSubmit(event) {
    event.preventDefault();
    const rawPath = (els.repoInput?.value || "").trim();
    await runIndexOrPr(rawPath, { preserveQuery: false });
  }

  async function handlePurgeCache() {
    const ownerRepo = parseOwnerRepoFromMeta();
    if (!ownerRepo) {
      showToast("No cached GitHub repository is currently loaded.", true);
      return;
    }
    if (els.purgeCacheBtn) els.purgeCacheBtn.disabled = true;
    try {
      const res = await fetch(
        `/api/cache/${encodeURIComponent(ownerRepo.owner)}/${encodeURIComponent(ownerRepo.repo)}`,
        { method: "DELETE", headers: { Accept: "application/json" } }
      );
      const payload = await res.json().catch(() => ({}));
      if (!res.ok) {
        showToast(payload.detail || `Failed to purge cache (${res.status})`, true);
        return;
      }
      const removed = payload.entries_removed ?? 0;
      if (removed > 0) {
        await loadShowcaseList();
      }
      showToast(
        removed > 0
          ? `Purged ${removed} cached snapshot(s) for ${ownerRepo.owner}/${ownerRepo.repo}.`
          : `No cached snapshots found for ${ownerRepo.owner}/${ownerRepo.repo}.`
      );
    } catch (err) {
      showToast(err.message || "Failed to purge cache.", true);
    } finally {
      if (els.purgeCacheBtn) els.purgeCacheBtn.disabled = !parseOwnerRepoFromMeta();
    }
  }

  /* ------------------------------------------------------------------------
     Left Sidebar: Folder-Grouped Symbol Tree & Filters
     ------------------------------------------------------------------------ */

  function getFilteredRawNodes() {
    const q = state.searchQuery.trim().toLowerCase();
    return state.rawNodes.filter((n) => {
      if (!nodePassesLanguageFilter(n)) return false;
      if (!q) {
        if (state.hideTests && n.is_test) return false;
        if (!state.nodeFilters.has(n.kind)) return false;
        return true;
      }
      return (
        n.name.toLowerCase().includes(q) ||
        n.file_path.toLowerCase().includes(q) ||
        n.id.toLowerCase().includes(q)
      );
    });
  }

  function renderSymbolTree() {
    if (!els.symbolTree) return;
    els.symbolTree.innerHTML = "";

    if (state.rawNodes.length === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-block";
      empty.innerHTML =
        '<p class="empty-title">No symbols indexed yet</p>' +
        '<p class="empty-hint">Enter a repository path above and click Analyze to build the dependency tree.</p>';
      els.symbolTree.appendChild(empty);
      return;
    }

    const filtered = getFilteredRawNodes();
    if (filtered.length === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-block";
      empty.innerHTML =
        '<p class="empty-title">No matching symbols</p>' +
        '<p class="empty-hint">Clear the filter or enable additional node kinds.</p>';
      els.symbolTree.appendChild(empty);
      return;
    }

    const byFolder = new Map();
    filtered.forEach((node) => {
      const folder = folderOf(node.file_path);
      if (!byFolder.has(folder)) byFolder.set(folder, []);
      byFolder.get(folder).push(node);
    });

    const sortedFolders = Array.from(byFolder.keys()).sort();
    sortedFolders.forEach((folder) => {
      const items = byFolder.get(folder);
      const folderEl = document.createElement("div");
      folderEl.className = "tree-folder";
      if (state.collapsedTreeFolders.has(folder) && !state.searchQuery.trim()) {
        folderEl.classList.add("is-collapsed");
      }

      const headerBtn = document.createElement("div");
      headerBtn.className = "tree-folder-header";
      headerBtn.title = folder === "." ? "Repository root" : folder;

      const labelSpan = document.createElement("span");
      labelSpan.className = "tree-folder-label mono";
      labelSpan.innerHTML =
        '<svg class="tree-folder-chevron" width="11" height="11" viewBox="0 0 16 16" fill="none">' +
        '<path d="M4 6L8 10L12 6" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
      const folderName = document.createElement("span");
      folderName.textContent = folder === "." ? "./" : `${folder}/`;
      labelSpan.appendChild(folderName);

      const countSpan = document.createElement("span");
      countSpan.className = "tree-folder-count mono tabular";
      countSpan.textContent = String(items.length);

      headerBtn.appendChild(labelSpan);
      headerBtn.appendChild(countSpan);
      headerBtn.addEventListener("click", () => {
        if (state.collapsedTreeFolders.has(folder)) {
          state.collapsedTreeFolders.delete(folder);
        } else {
          state.collapsedTreeFolders.add(folder);
        }
        folderEl.classList.toggle("is-collapsed");
      });

      const itemsWrap = document.createElement("div");
      itemsWrap.className = "tree-folder-items";

      items.forEach((node) => {
        const itemBtn = document.createElement("button");
        itemBtn.type = "button";
        itemBtn.className = "tree-item";
        if (state.selectedNodeId === node.id) {
          itemBtn.classList.add("is-selected");
        }
        itemBtn.dataset.nodeId = node.id;
        itemBtn.title = node.id;

        const mainSpan = document.createElement("span");
        mainSpan.className = "tree-item-main";

        const dot = document.createElement("span");
        dot.className = `dot dot-${node.is_test ? "test" : node.kind}`;
        mainSpan.appendChild(dot);

        const nameSpan = document.createElement("span");
        nameSpan.className = "tree-item-name mono";
        nameSpan.textContent = node.kind === "file" ? shortLabel(node) : node.name;
        mainSpan.appendChild(nameSpan);

        itemBtn.appendChild(mainSpan);

        const hasCC = node.kind === "function" && node.complexity > 1;
        const showLang = isPolyglotGraph() && node.kind === "file";
        if (hasCC || showLang) {
          const metaWrap = document.createElement("span");
          metaWrap.className = "tree-item-meta";
          if (showLang) {
            const langTag = document.createElement("span");
            langTag.className = "tree-item-lang mono";
            langTag.textContent = formatLangBadge(node.language);
            langTag.title = formatLangLabel(node.language);
            metaWrap.appendChild(langTag);
          }
          if (hasCC) {
            const cc = document.createElement("span");
            cc.className = "tree-item-cc mono tabular";
            cc.textContent = `${node.complexity}`;
            cc.title = `Cyclomatic complexity: ${node.complexity}`;
            metaWrap.appendChild(cc);
          }
          itemBtn.appendChild(metaWrap);
        }

        itemBtn.addEventListener("click", () => {
          if (state.clusterMode) {
            state.expandedFolders.add(folderOf(node.file_path));
            rebuildAndRenderGraph(false);
          }
          selectNode(node.id, { panTo: true, switchToInspector: true });
        });

        itemsWrap.appendChild(itemBtn);
      });

      folderEl.appendChild(headerBtn);
      folderEl.appendChild(itemsWrap);
      els.symbolTree.appendChild(folderEl);
    });
  }

  function syncTreeSelectionHighlight() {
    if (!els.symbolTree) return;
    els.symbolTree.querySelectorAll(".tree-item").forEach((btn) => {
      btn.classList.toggle("is-selected", btn.dataset.nodeId === state.selectedNodeId);
    });
  }

  /* ------------------------------------------------------------------------
     D3 v7 Force Graph & Folder Clustering
     ------------------------------------------------------------------------ */

  function initSvgCanvas() {
    if (!els.graphSvg || typeof d3 === "undefined") return;
    const rect = els.canvasPane ? els.canvasPane.getBoundingClientRect() : null;
    state.width = rect && rect.width > 0 ? rect.width : 800;
    state.height = rect && rect.height > 0 ? rect.height : 600;

    const svg = d3.select(els.graphSvg);
    svg.attr("width", state.width).attr("height", state.height);
    svg.selectAll("*").remove();

    const defs = svg.append("defs");
    buildArrowMarker(defs, "arrow-default", "var(--edge-resting)");
    buildArrowMarker(defs, "arrow-blast", "var(--color-blast)");
    buildArrowMarker(defs, "arrow-path", "var(--color-path)");
    buildArrowMarker(defs, "arrow-rag", "var(--accent)");
    buildArrowMarker(defs, "arrow-dim", "var(--border)");

    const viewport = svg.append("g").attr("class", "graph-viewport");
    viewport.append("g").attr("class", "edges-layer");
    viewport.append("g").attr("class", "nodes-layer");

    const zoom = d3
      .zoom()
      .scaleExtent([0.15, 3.5])
      .on("zoom", (event) => {
        viewport.attr("transform", event.transform);
        const nextK = event.transform.k || 1;
        state.currentZoomK = nextK;
        const nextExpanded = nextK >= LABEL_ZOOM_THRESHOLD;
        if (nextExpanded !== state.zoomLabelsExpanded) {
          state.zoomLabelsExpanded = nextExpanded;
          updateNodeLabelVisibility();
        }
      });

    svg.call(zoom).on("dblclick.zoom", null);

    let pointerDownPos = null;
    svg.on("pointerdown", (event) => {
      if (event.target === els.graphSvg) {
        pointerDownPos = { x: event.clientX, y: event.clientY };
      } else {
        pointerDownPos = null;
      }
    });

    svg.on("click", (event) => {
      if (event.target !== els.graphSvg) return;
      if (pointerDownPos) {
        const dist = Math.hypot(event.clientX - pointerDownPos.x, event.clientY - pointerDownPos.y);
        pointerDownPos = null;
        if (dist > 4) return;
      }
      clearSelection(false);
    });

    state.svgSelection = svg;
    state.viewportGroup = viewport;
    state.zoomBehavior = zoom;

    if (typeof ResizeObserver !== "undefined" && els.canvasPane) {
      const ro = new ResizeObserver((entries) => {
        for (const entry of entries) {
          const w = entry.contentRect.width;
          const h = entry.contentRect.height;
          if (w > 0 && h > 0) {
            state.width = w;
            state.height = h;
            svg.attr("width", w).attr("height", h);
          }
        }
      });
      ro.observe(els.canvasPane);
    }
  }

  function buildArrowMarker(defs, id, color) {
    defs
      .append("marker")
      .attr("id", id)
      .attr("viewBox", "0 -4 8 8")
      .attr("refX", 7)
      .attr("refY", 0)
      .attr("markerWidth", 6)
      .attr("markerHeight", 6)
      .attr("orient", "auto")
      .append("path")
      .attr("d", "M0,-3.5L7.5,0L0,3.5Z")
      .attr("fill", color);
  }

  function updateThemeColorsInSvg() {
    if (!state.viewportGroup) return;
    state.viewportGroup.selectAll(".graph-node circle").attr("fill", (d) => nodeColorVar(d));
  }

  function buildVisibleGraphData() {
    const baseNodes = state.rawNodes.filter(
      (n) => isNodeVisibleByGlobalFilters(n) || state.pinnedNodeIds.has(n.id)
    );

    if (!state.clusterMode) {
      const visibleSet = new Set(baseNodes.map((n) => n.id));
      const nodes = baseNodes.map((n) => ({ ...n, isCluster: false }));
      const edges = state.rawEdges
        .filter(
          (e) =>
            state.edgeFilters.has(e.kind) &&
            visibleSet.has(e.source_id) &&
            visibleSet.has(e.target_id)
        )
        .map((e) => ({
          ...e,
          source: e.source_id,
          target: e.target_id,
          isClusterEdge: false,
        }));
      return { nodes, edges };
    }

    // Cluster by folder: collapse folders not in expandedFolders
    const nodes = [];
    const nodeToRenderId = new Map();
    const folderMembers = new Map();

    baseNodes.forEach((n) => {
      const folder = folderOf(n.file_path);
      if (state.expandedFolders.has(folder)) {
        nodes.push({ ...n, isCluster: false });
        nodeToRenderId.set(n.id, n.id);
      } else {
        if (!folderMembers.has(folder)) folderMembers.set(folder, []);
        folderMembers.get(folder).push(n);
        nodeToRenderId.set(n.id, `cluster:${folder}`);
      }
    });

    Array.from(folderMembers.keys())
      .sort()
      .forEach((folder) => {
        const members = folderMembers.get(folder);
        const fileCount = members.filter((m) => m.kind === "file").length;
        const symbolCount = members.length - fileCount;
        nodes.push({
          id: `cluster:${folder}`,
          kind: "cluster",
          name: folder === "." ? "./" : folder,
          folder,
          file_path: folder,
          file_count: fileCount,
          symbol_count: symbolCount,
          memberIds: members.map((m) => m.id),
          isCluster: true,
          is_test: members.every((m) => m.is_test),
        });
      });

    const renderIdSet = new Set(nodes.map((n) => n.id));
    const aggMap = new Map();
    const edges = [];

    state.rawEdges.forEach((e) => {
      if (!state.edgeFilters.has(e.kind)) return;
      const src = nodeToRenderId.get(e.source_id);
      const tgt = nodeToRenderId.get(e.target_id);
      if (!src || !tgt || !renderIdSet.has(src) || !renderIdSet.has(tgt)) return;
      if (src === tgt && src.startsWith("cluster:")) return;

      if (!src.startsWith("cluster:") && !tgt.startsWith("cluster:")) {
        edges.push({
          ...e,
          source: src,
          target: tgt,
          isClusterEdge: false,
        });
      } else {
        const key = `${src}->${tgt}`;
        if (!aggMap.has(key)) {
          aggMap.set(key, {
            id: null,
            source: src,
            target: tgt,
            source_id: src,
            target_id: tgt,
            kind: "imports",
            count: 0,
            kinds: new Set(),
            isClusterEdge: true,
          });
        }
        const agg = aggMap.get(key);
        agg.count += 1;
        agg.kinds.add(e.kind);
      }
    });

    aggMap.forEach((agg) => {
      edges.push({ ...agg, kinds: Array.from(agg.kinds).sort() });
    });

    return { nodes, edges };
  }

  function rebuildAndRenderGraph(shouldFitView = true) {
    const hasNodes = state.rawNodes.length > 0;
    if (els.canvasEmpty) {
      els.canvasEmpty.hidden = hasNodes;
    }

    if (typeof d3 === "undefined" || !state.viewportGroup) return;

    if (state.simulation) {
      state.simulation.on("tick", null);
      state.simulation.on("end", null);
      state.simulation.stop();
      state.simulation = null;
    }
    state.hoveredNodeId = null;

    const { nodes, edges } = buildVisibleGraphData();
    state.visibleNodes = nodes;
    state.visibleEdges = edges;

    const cx = state.width / 2;
    const cy = state.height / 2;
    const seedRadius = Math.max(80, Math.min(state.width, state.height) * 0.34);
    const total = Math.max(nodes.length, 1);

    nodes.forEach((n, idx) => {
      const saved = state.savedPositions.get(n.id);
      if (saved && Number.isFinite(saved.x) && Number.isFinite(saved.y)) {
        n.x = saved.x;
        n.y = saved.y;
      } else {
        const parentSaved =
          n.file_path && n.file_path !== n.id ? state.savedPositions.get(n.file_path) : null;
        if (parentSaved && Number.isFinite(parentSaved.x) && Number.isFinite(parentSaved.y)) {
          const jitterAngle = (2 * Math.PI * idx) / total;
          n.x = parentSaved.x + 28 * Math.cos(jitterAngle);
          n.y = parentSaved.y + 28 * Math.sin(jitterAngle);
        } else {
          const angle = (2 * Math.PI * idx) / total;
          n.x = cx + seedRadius * Math.cos(angle);
          n.y = cy + seedRadius * Math.sin(angle);
        }
      }
    });

    // Track bidirectional edge pairs for symmetric Bezier curve offsets
    const pairCounts = new Map();
    edges.forEach((e) => {
      const s = typeof e.source === "object" ? e.source.id : e.source;
      const t = typeof e.target === "object" ? e.target.id : e.target;
      const key = s < t ? `${s}|${t}` : `${t}|${s}`;
      pairCounts.set(key, (pairCounts.get(key) || 0) + 1);
    });
    edges.forEach((e) => {
      const s = typeof e.source === "object" ? e.source.id : e.source;
      const t = typeof e.target === "object" ? e.target.id : e.target;
      const key = s < t ? `${s}|${t}` : `${t}|${s}`;
      e._curveOffset = s === t ? 0 : (pairCounts.get(key) || 1) > 1 ? 26 : 14;
    });

    const edgesLayer = state.viewportGroup.select(".edges-layer");
    const nodesLayer = state.viewportGroup.select(".nodes-layer");
    edgesLayer.selectAll("*").remove();
    nodesLayer.selectAll("*").remove();

    if (nodes.length === 0) return;

    const isLargeSim = nodes.length > LARGE_SIM_THRESHOLD;
    const warmupTicks = isLargeSim ? LARGE_WARMUP_TICKS : WARMUP_TICKS;

    const simulation = d3
      .forceSimulation(nodes)
      .force(
        "link",
        d3
          .forceLink(edges)
          .id((d) => d.id)
          .distance((d) => (d.kind === "contains" ? 95 : 145))
          .strength(0.55)
      )
      .force("charge", d3.forceManyBody().strength(-280).distanceMax(420))
      .force("collide", d3.forceCollide().radius((d) => nodeRadius(d) + 18))
      .force("x", d3.forceX(cx).strength(0.06))
      .force("y", d3.forceY(cy).strength(0.06));

    if (isLargeSim) {
      simulation.velocityDecay(0.58).alphaDecay(0.04).alphaMin(0.0025);
    }

    // Deterministic synchronous warm-up so nodes are never stacked on initial paint
    simulation.stop();
    simulation.tick(warmupTicks);

    const edgeGroup = edgesLayer
      .selectAll("g.edge-group")
      .data(edges, (d) => (d.isClusterEdge ? `cluster:${d.source.id}->${d.target.id}` : String(d.id)))
      .join("g")
      .attr("class", "edge-group");

    edgeGroup
      .append("title")
      .text((d) => (d.isClusterEdge ? "Click to view folder link summary" : "Click edge for source proof"));

    const edgeLines = edgeGroup
      .append("path")
      .attr("class", "graph-edge")
      .attr("data-kind", (d) => d.kind)
      .attr("marker-end", "url(#arrow-default)");

    const edgeHits = edgeGroup
      .append("path")
      .attr("class", "graph-edge-hit")
      .on("click", (event, d) => {
        event.stopPropagation();
        handleEdgeClick(d);
      });

    const nodeGroup = nodesLayer
      .selectAll("g.graph-node")
      .data(nodes, (d) => d.id)
      .join("g")
      .attr("class", (d) => (d.isCluster ? "graph-node graph-cluster" : "graph-node"))
      .call(
        d3
          .drag()
          .on("start", (event, d) => {
            if (event.sourceEvent) event.sourceEvent.stopPropagation();
            if (!event.active && !state.isPaused) simulation.alphaTarget(0.2).restart();
            d.fx = d.x;
            d.fy = d.y;
          })
          .on("drag", (event, d) => {
            d.fx = event.x;
            d.fy = event.y;
            if (state.isPaused) {
              d.x = event.x;
              d.y = event.y;
              renderPositions();
            }
          })
          .on("end", (event, d) => {
            if (!event.active && !state.isPaused) simulation.alphaTarget(0);
            d.fx = null;
            d.fy = null;
          })
      )
      .on("click", (event, d) => {
        event.stopPropagation();
        if (d.isCluster) {
          state.expandedFolders.add(d.folder);
          rebuildAndRenderGraph(false);
          return;
        }
        selectNode(d.id, { panTo: false, switchToInspector: true });
      })
      .on("dblclick", (event, d) => {
        event.stopPropagation();
        if (state.clusterMode && !d.isCluster) {
          state.expandedFolders.delete(folderOf(d.file_path));
          rebuildAndRenderGraph(false);
        }
      })
      .on("mouseenter", (_event, d) => {
        if (!d.isCluster && state.hoveredNodeId !== d.id) {
          state.hoveredNodeId = d.id;
          updateNodeLabelVisibility();
        }
      })
      .on("mouseleave", (_event, d) => {
        if (!d.isCluster && state.hoveredNodeId === d.id) {
          state.hoveredNodeId = null;
          updateNodeLabelVisibility();
        }
      });

    nodeGroup
      .filter((d) => !d.isCluster)
      .append("circle")
      .attr("r", (d) => nodeRadius(d))
      .attr("fill", (d) => nodeColorVar(d))
      .attr("stroke", "var(--canvas-bg)")
      .attr("stroke-width", 1.75);

    const clusterNodes = nodeGroup.filter((d) => d.isCluster);
    clusterNodes
      .append("rect")
      .attr("x", -22)
      .attr("y", -14)
      .attr("width", 44)
      .attr("height", 28)
      .attr("rx", 7);

    clusterNodes
      .append("text")
      .attr("text-anchor", "middle")
      .attr("dy", 4)
      .attr("class", "mono tabular")
      .style("font-size", "10.5px")
      .style("font-weight", "600")
      .text((d) => `${d.file_count}f·${d.symbol_count}s`);

    nodeGroup
      .append("text")
      .attr("class", "node-label")
      .attr("text-anchor", "middle")
      .attr("dy", (d) => nodeRadius(d) + 14)
      .text((d) => shortLabel(d));

    nodeGroup.append("title").text((d) =>
      d.isCluster
        ? `Folder ${d.name} (${d.file_count} files, ${d.symbol_count} symbols) — click to expand`
        : d.id
    );

    function renderPositions() {
      edgeLines.attr("d", computeEdgePath);
      edgeHits.attr("d", computeEdgePath);
      nodeGroup.attr("transform", (d) => {
        state.savedPositions.set(d.id, { x: d.x, y: d.y });
        return `translate(${d.x},${d.y})`;
      });
    }

    simulation.on("tick", renderPositions);
    state.simulation = simulation;
    renderPositions();

    if (!state.isPaused) {
      simulation.alpha(isLargeSim ? 0.14 : 0.08).restart();
    }

    applyGraphHighlights();
    if (shouldFitView) {
      fitView(false);
    }
    updateNodeLabelVisibility();
  }

  function computeEdgePath(edge) {
    const src = edge.source;
    const tgt = edge.target;
    if (!src || !tgt) return "";

    const sx = src.x;
    const sy = src.y;
    const tx = tgt.x;
    const ty = tgt.y;

    if (src.id === tgt.id) {
      const r = nodeRadius(src);
      return `M${sx + r},${sy} C${sx + r + 26},${sy - 28} ${sx - 10},${sy - r - 28} ${sx},${sy - r - 5}`;
    }

    const dx = tx - sx;
    const dy = ty - sy;
    const dist = Math.hypot(dx, dy) || 1;
    const offset = edge._curveOffset || 14;

    const mx = (sx + tx) / 2 - (dy / dist) * offset;
    const my = (sy + ty) / 2 + (dx / dist) * offset;

    // Trim arrowhead back from target center by radius + arrow clearance
    const vx = tx - mx;
    const vy = ty - my;
    const vLen = Math.hypot(vx, vy) || 1;
    const trim = nodeRadius(tgt) + 6;
    const endX = tx - (vx / vLen) * trim;
    const endY = ty - (vy / vLen) * trim;

    return `M${sx},${sy} Q${mx},${my} ${endX},${endY}`;
  }

  function fitView(animate = true) {
    if (!state.svgSelection || !state.viewportGroup || !state.zoomBehavior) return;
    if (state.visibleNodes.length === 0 || state.width <= 0 || state.height <= 0) return;

    const bbox = state.viewportGroup.node().getBBox();
    if (!bbox || !Number.isFinite(bbox.width) || !Number.isFinite(bbox.height)) return;
    if (bbox.width <= 0 && bbox.height <= 0) return;

    const padding = 48;
    const safeW = Math.max(bbox.width, 40);
    const safeH = Math.max(bbox.height, 40);
    const scale = Math.max(
      0.2,
      Math.min(2.2, Math.min((state.width - padding * 2) / safeW, (state.height - padding * 2) / safeH))
    );
    const tx = state.width / 2 - scale * (bbox.x + bbox.width / 2);
    const ty = state.height / 2 - scale * (bbox.y + bbox.height / 2);

    if (!Number.isFinite(scale) || !Number.isFinite(tx) || !Number.isFinite(ty)) return;

    const transform = d3.zoomIdentity.translate(tx, ty).scale(scale);
    if (animate) {
      state.svgSelection
        .transition()
        .duration(350)
        .ease(d3.easeCubicOut)
        .call(state.zoomBehavior.transform, transform);
    } else {
      state.svgSelection.call(state.zoomBehavior.transform, transform);
    }
  }

  function panToNode(nodeId) {
    if (!state.svgSelection || !state.zoomBehavior) return;
    const target = state.visibleNodes.find((n) => n.id === nodeId);
    if (!target || !Number.isFinite(target.x) || !Number.isFinite(target.y)) return;

    const current = d3.zoomTransform(state.svgSelection.node());
    const scale = Math.max(0.85, Math.min(1.6, current.k || 1));
    const tx = state.width / 2 - scale * target.x;
    const ty = state.height / 2 - scale * target.y;
    const next = d3.zoomIdentity.translate(tx, ty).scale(scale);

    state.svgSelection
      .transition()
      .duration(350)
      .ease(d3.easeCubicOut)
      .call(state.zoomBehavior.transform, next);
  }

  /* ------------------------------------------------------------------------
     Visual Highlighting (Selection, Blast Radius, Path Trace, Cycles, Search)
     ------------------------------------------------------------------------ */

  function updateNodeLabelVisibility() {
    if (!state.viewportGroup) return;
    const throttleActive =
      state.visibleNodes.length > LARGE_LABEL_THRESHOLD && !state.zoomLabelsExpanded;
    state.viewportGroup.selectAll(".graph-node .node-label").classed("is-label-hidden", (d) => {
      if (!throttleActive || !d || d.isCluster || d.kind === "file") return false;
      if (d.id === state.hoveredNodeId || d.id === state.selectedNodeId) return false;
      if (state.impactNodeIds.has(d.id)) return false;
      if (state.prChangedNodeIds.has(d.id) || state.prBlastNodeIds.has(d.id)) return false;
      if (state.cycleFileSet.has(d.file_path)) return false;
      if (state.pathNodeIds.has(d.id) || state.ragNodeIds.has(d.id)) return false;
      return true;
    });
  }

  function applyGraphHighlights() {
    if (!state.viewportGroup) return;

    const hasPath = state.pathNodeIds.size > 0;
    const hasCycle = state.cycleFileSet.size > 0;
    const hasSelection = Boolean(state.selectedNodeId);
    const hasRag = state.ragNodeIds.size > 0;
    const q = state.searchQuery.trim().toLowerCase();
    const hasSearch = q.length > 0 && !hasPath && !hasCycle && !hasSelection;
    const hasPrFocus =
      !hasPath &&
      !hasCycle &&
      !hasSelection &&
      !hasSearch &&
      (state.prChangedNodeIds.size > 0 || state.prBlastNodeIds.size > 0);
    const hasActiveFocus = hasPath || hasCycle || hasSelection || hasSearch || hasPrFocus || hasRag;

    const directNeighborIds = new Set();
    if (hasSelection) {
      state.visibleEdges.forEach((d) => {
        if (d.isClusterEdge) return;
        const srcId = typeof d.source === "object" ? d.source.id : d.source;
        const tgtId = typeof d.target === "object" ? d.target.id : d.target;
        if (srcId === state.selectedNodeId) directNeighborIds.add(tgtId);
        if (tgtId === state.selectedNodeId) directNeighborIds.add(srcId);
      });
    }

    state.viewportGroup.selectAll(".graph-node").each(function (d) {
      const el = d3.select(this);
      const isSelected = !d.isCluster && d.id === state.selectedNodeId;
      const isPrChanged = hasPrFocus && !d.isCluster && state.prChangedNodeIds.has(d.id);
      const isBlast =
        (!d.isCluster && state.impactNodeIds.has(d.id)) ||
        (hasPrFocus && !d.isCluster && state.prBlastNodeIds.has(d.id)) ||
        (hasCycle && !d.isCluster && state.cycleFileSet.has(d.file_path));
      const isDirectNeighbor = !d.isCluster && hasSelection && directNeighborIds.has(d.id);
      const isPath = !d.isCluster && state.pathNodeIds.has(d.id);
      const isRag = !d.isCluster && state.ragNodeIds.has(d.id);
      const isSearchMatch =
        hasSearch &&
        (String(d.name || "").toLowerCase().includes(q) ||
          String(d.file_path || "").toLowerCase().includes(q) ||
          String(d.id || "").toLowerCase().includes(q));

      const highlighted =
        isSelected || isPrChanged || isBlast || isDirectNeighbor || isPath || isSearchMatch || isRag;
      el.classed("is-selected", isSelected)
        .classed("is-pr-changed", isPrChanged)
        .classed("is-blast", isBlast && !isSelected && !isPrChanged)
        .classed("is-path", isPath)
        .classed("is-rag", isRag && !isSelected && !isPath && !isBlast && !isPrChanged)
        .classed("is-dimmed", hasActiveFocus && !highlighted);
    });

    state.viewportGroup.selectAll(".graph-edge").each(function (d) {
      const el = d3.select(this);
      const srcId = typeof d.source === "object" ? d.source.id : d.source;
      const tgtId = typeof d.target === "object" ? d.target.id : d.target;
      const srcNode = state.nodesById.get(srcId);
      const tgtNode = state.nodesById.get(tgtId);

      const isPathEdge = !d.isClusterEdge && state.pathEdgeIds.has(d.id);
      const isCycleEdge =
        hasCycle &&
        !d.isClusterEdge &&
        d.kind === "imports" &&
        srcNode &&
        tgtNode &&
        state.cycleFileSet.has(srcNode.file_path) &&
        state.cycleFileSet.has(tgtNode.file_path);

      const isBlastEdge =
        !d.isClusterEdge &&
        ((hasSelection &&
          ((srcId === state.selectedNodeId || state.impactNodeIds.has(srcId)) &&
            (tgtId === state.selectedNodeId || state.impactNodeIds.has(tgtId)))) ||
          (hasPrFocus &&
            ((state.prChangedNodeIds.has(srcId) || state.prBlastNodeIds.has(srcId)) &&
              (state.prChangedNodeIds.has(tgtId) || state.prBlastNodeIds.has(tgtId)))));

      const isRagEdge = !d.isClusterEdge && state.ragEdgeIds.has(d.id);
      const isDirectEdge =
        !d.isClusterEdge &&
        hasSelection &&
        (srcId === state.selectedNodeId || tgtId === state.selectedNodeId);

      const highlighted = isPathEdge || isCycleEdge || isBlastEdge || isDirectEdge || isRagEdge;
      el.classed("is-path", isPathEdge)
        .classed("is-blast", (isCycleEdge || isBlastEdge) && !isPathEdge)
        .classed("is-rag", isRagEdge && !isPathEdge && !isCycleEdge && !isBlastEdge)
        .classed("is-connected", isDirectEdge && !isBlastEdge && !isPathEdge && !isRagEdge)
        .classed("is-dimmed", hasActiveFocus && !highlighted);

      if (isPathEdge) {
        el.attr("marker-end", "url(#arrow-path)");
      } else if (isCycleEdge || isBlastEdge) {
        el.attr("marker-end", "url(#arrow-blast)");
      } else if (isRagEdge) {
        el.attr("marker-end", "url(#arrow-rag)");
      } else if (hasActiveFocus && !highlighted) {
        el.attr("marker-end", "url(#arrow-dim)");
      } else {
        el.attr("marker-end", "url(#arrow-default)");
      }
    });

    updateNodeLabelVisibility();
  }

  /* ------------------------------------------------------------------------
     Edge Proof Popover
     ------------------------------------------------------------------------ */

  async function handleEdgeClick(edge) {
    if (!els.proofPopover) return;

    if (edge.isClusterEdge || edge.id == null) {
      const srcLabel = typeof edge.source === "object" ? edge.source.name : edge.source_id;
      const tgtLabel = typeof edge.target === "object" ? edge.target.name : edge.target_id;
      els.proofEdgeKind.textContent = "cluster";
      els.proofEdgeKind.dataset.kind = "file";
      els.proofFileLine.textContent = `${edge.count || 0} aggregated edges`;
      els.proofEndpoints.textContent = `${srcLabel} -> ${tgtLabel}`;
      els.proofCodeBlock.innerHTML = "";
      const row = document.createElement("div");
      row.className = "proof-line";
      row.textContent = `Includes ${(edge.kinds || []).join(", ")} links across folders. Click a folder node to expand and inspect exact file:line proofs.`;
      els.proofCodeBlock.appendChild(row);
      els.proofPopover.hidden = false;
      return;
    }

    if (state.proofAbort) state.proofAbort.abort();
    state.proofAbort = new AbortController();

    try {
      const res = await fetch(appendSnapshotQuery(`/api/edge/${edge.id}/proof`), {
        headers: { Accept: "application/json" },
        signal: state.proofAbort.signal,
      });
      if (!res.ok) {
        const errPayload = await res.json().catch(() => ({}));
        if (!handleExpiredSnapshot(res, errPayload.detail)) {
          showToast(errPayload.detail || `Could not load proof for edge #${edge.id}`, true);
        }
        return;
      }
      const proof = await res.json();

      els.proofEdgeKind.textContent = proof.kind;
      els.proofEdgeKind.dataset.kind = proof.kind;
      els.proofFileLine.textContent = `${proof.file_path}:${proof.source_line}`;
      els.proofEndpoints.textContent = `${proof.source_id} -> ${proof.target_id}`;
      els.proofCodeBlock.innerHTML = "";

      const lines = proof.context_lines && proof.context_lines.length > 0
        ? proof.context_lines
        : [{ line: proof.source_line, text: proof.snippet || "", is_target: true }];

      lines.forEach((entry) => {
        const lineDiv = document.createElement("div");
        lineDiv.className = entry.is_target ? "proof-line is-target" : "proof-line";

        const numSpan = document.createElement("span");
        numSpan.className = "proof-line-num";
        numSpan.textContent = String(entry.line);

        const textSpan = document.createElement("span");
        textSpan.textContent = entry.text;

        lineDiv.appendChild(numSpan);
        lineDiv.appendChild(textSpan);
        els.proofCodeBlock.appendChild(lineDiv);
      });

      els.proofPopover.hidden = false;
    } catch (err) {
      if (err.name !== "AbortError") {
        showToast("Failed to load edge proof.", true);
      }
    }
  }

  /* ------------------------------------------------------------------------
     Inspector Tab: Symbol Card, Blast Radius, Affected Tests & Path Tracer
     ------------------------------------------------------------------------ */

  async function selectNode(symbolId, options = {}) {
    const node = state.nodesById.get(symbolId);
    if (!node) return;

    const { panTo = false, switchToInspector = true, keepPath = false } = options;

    pinFocusSubgraph(symbolId);

    state.selectedNodeId = symbolId;
    state.ragFocusEnabled = true;
    state.cycleFileSet.clear();
    if (!keepPath) {
      state.pathNodeIds.clear();
      state.pathEdgeIds.clear();
      state.pathToId = "";
      if (els.pathResult) els.pathResult.hidden = true;
    }

    if (els.pathFromSelect && !els.pathFromSelect.value) {
      els.pathFromSelect.value = symbolId;
      state.pathFromId = symbolId;
    }

    if (switchToInspector) {
      setRightDrawerOpen(true);
      activateDrawerTab("inspector", false);
    }

    renderSymbolCard(node);
    syncRagFocusPill();
    syncTreeSelectionHighlight();
    applyGraphHighlights();
    updateUrlState();

    if (panTo) {
      panToNode(symbolId);
    }

    if (state.impactAbort) state.impactAbort.abort();
    state.impactAbort = new AbortController();

    try {
      const encodedId = encodePathSegments(symbolId);
      const res = await fetch(appendSnapshotQuery(`/api/impact/${encodedId}`), {
        headers: { Accept: "application/json" },
        signal: state.impactAbort.signal,
      });
      if (!res.ok) {
        const errPayload = await res.json().catch(() => ({}));
        state.impactData = null;
        state.impactNodeIds.clear();
        if (els.copyImpactMdBtn) els.copyImpactMdBtn.disabled = true;
        renderImpactLists([], [], {});
        applyGraphHighlights();
        if (!handleExpiredSnapshot(res, errPayload.detail)) {
          showToast(errPayload.detail || `Could not load blast radius (${res.status}).`, true);
        }
        return;
      }
      const impact = await res.json();
      state.impactData = impact;
      state.impactNodeIds = new Set((impact.affected_nodes || []).map((n) => n.id));
      if (els.copyImpactMdBtn) els.copyImpactMdBtn.disabled = false;
      renderImpactLists(impact.affected_nodes || [], impact.affected_tests || [], impact.depth_map || {});
      applyGraphHighlights();
    } catch (err) {
      if (err.name !== "AbortError") {
        state.impactData = null;
        state.impactNodeIds.clear();
        if (els.copyImpactMdBtn) els.copyImpactMdBtn.disabled = true;
        applyGraphHighlights();
      }
    }
  }

  function cleanDocLinkBody(body) {
    const text = String(body || "").trim().replace(/\s+/g, " ");
    if (!text) return "";
    let idx = 0;
    let parenDepth = 0;
    while (idx < text.length) {
      const ch = text[idx];
      if (ch === "(") parenDepth += 1;
      else if (ch === ")" && parenDepth > 0) parenDepth -= 1;
      else if (/\s/.test(ch) && parenDepth === 0) break;
      idx += 1;
    }
    const target = text.slice(0, idx).trim();
    const label = text.slice(idx).trim();
    return label || target.replace(/^#+/, "");
  }

  function unwrapInlineDocTags(text) {
    const prefixRe = /\{@(code|literal|linkplain|link)(?=[\s}])/g;
    let out = "";
    let pos = 0;
    while (pos < text.length) {
      prefixRe.lastIndex = pos;
      const match = prefixRe.exec(text);
      if (!match) {
        out += text.slice(pos);
        break;
      }
      out += text.slice(pos, match.index);
      const tag = match[1];
      let scan = match.index + match[0].length;
      let depth = 1;
      while (scan < text.length && depth > 0) {
        const ch = text[scan];
        if (ch === "{") depth += 1;
        else if (ch === "}") depth -= 1;
        scan += 1;
      }
      if (depth !== 0) {
        out += text.slice(match.index);
        break;
      }
      const body = text.slice(match.index + match[0].length, scan - 1);
      if (tag === "code" || tag === "literal") {
        out += body.includes("\n") ? body.replace(/^\n+|\n+$/g, "") : body.trim();
      } else {
        out += cleanDocLinkBody(body);
      }
      pos = scan;
    }
    return out;
  }

  function formatDocstring(raw) {
    if (!raw) return "";
    const unwrapped = unwrapInlineDocTags(String(raw));

    // Protect single-letter Java/TS generics (e.g. Foo<A>, Pair<B, P>)
    const protectedTokens = [];
    let step = unwrapped.replace(/([A-Za-z0-9_$])<([ABIPabip])>/g, (_m, prefix, letter) => {
      const idx = protectedTokens.length;
      protectedTokens.push(`${prefix}<${letter}>`);
      return `\u0000GEN${idx}\u0000`;
    });

    step = step.replace(
      /<\/?(?:p|br|h[1-6]|pre|li|div|blockquote|table|thead|tbody|tr|dt|dd|hr|ul|ol|dl)(?:\s+[^>]*)?\s*\/?>/gi,
      "\n"
    );
    step = step.replace(/<\/?(?:code|i|b|em|strong|a|span|tt|td|th)(?:\s+[^>]*)?\s*\/?>/gi, "");

    for (let i = 0; i < protectedTokens.length; i += 1) {
      step = step.replaceAll(`\u0000GEN${i}\u0000`, protectedTokens[i]);
    }

    const entities = {
      "&lt;": "<",
      "&gt;": ">",
      "&amp;": "&",
      "&quot;": '"',
      "&#39;": "'",
      "&nbsp;": " ",
    };
    step = step.replace(/&(?:lt|gt|amp|quot|#39|nbsp);/g, (m) => entities[m] || m);

    const trimmedLines = step.split(/\r?\n/).map((line) => line.trim());
    return trimmedLines.join("\n").replace(/\n{3,}/g, "\n\n").trim();
  }

  function renderSymbolCard(node) {
    if (!els.inspectorCard) return;
    els.inspectorCard.innerHTML = "";

    const head = document.createElement("div");
    head.className = "symbol-card-head";

    const badgesWrap = document.createElement("span");
    badgesWrap.className = "symbol-card-badges";

    const badge = document.createElement("span");
    badge.className = "kind-badge";
    badge.dataset.kind = node.is_test ? "test" : node.kind;
    badge.textContent = node.is_test ? `test ${node.kind}` : node.kind;

    const lang = normalizeLang(node.language);
    const langBadge = document.createElement("span");
    langBadge.className = "lang-badge mono";
    langBadge.dataset.lang = lang;
    langBadge.textContent = formatLangBadge(lang);
    langBadge.title = formatLangLabel(lang);

    badgesWrap.appendChild(badge);
    badgesWrap.appendChild(langBadge);

    const ccPill = document.createElement("span");
    ccPill.className = "metric-pill mono tabular";
    ccPill.textContent = `CC ${node.complexity}`;

    head.appendChild(badgesWrap);
    head.appendChild(ccPill);

    const title = document.createElement("h3");
    title.className = "symbol-card-name mono";
    title.textContent = node.name;

    const loc = document.createElement("div");
    loc.className = "symbol-card-loc mono tabular";
    loc.textContent = `${node.file_path}:${node.start_line}-${node.end_line}`;
    loc.title = node.id;

    els.inspectorCard.appendChild(head);
    els.inspectorCard.appendChild(title);
    els.inspectorCard.appendChild(loc);

    if (node.is_entrypoint || node.is_test) {
      const tags = document.createElement("div");
      tags.className = "symbol-tags";
      if (node.is_entrypoint) {
        const ep = document.createElement("span");
        ep.className = "tag-chip";
        ep.textContent = "Entrypoint";
        tags.appendChild(ep);
      }
      if (node.is_test) {
        const t = document.createElement("span");
        t.className = "tag-chip";
        t.textContent = "Test suite";
        tags.appendChild(t);
      }
      els.inspectorCard.appendChild(tags);
    }

    const formattedDoc = formatDocstring(node.docstring);
    if (formattedDoc) {
      const docWrap = document.createElement("div");
      docWrap.className = "symbol-card-doc-wrap";

      const doc = document.createElement("p");
      doc.className = "symbol-card-doc";
      doc.textContent = formattedDoc;

      const lineCount = formattedDoc.split("\n").length;
      if (formattedDoc.length > 220 || lineCount > 4) {
        doc.classList.add("is-clamped");
        const toggleBtn = document.createElement("button");
        toggleBtn.type = "button";
        toggleBtn.className = "doc-toggle-btn";
        toggleBtn.setAttribute("aria-expanded", "false");
        toggleBtn.textContent = "Show more";
        toggleBtn.addEventListener("click", () => {
          const expanded = doc.classList.toggle("is-expanded");
          doc.classList.toggle("is-clamped", !expanded);
          toggleBtn.setAttribute("aria-expanded", String(expanded));
          toggleBtn.textContent = expanded ? "Show less" : "Show more";
        });
        docWrap.appendChild(doc);
        docWrap.appendChild(toggleBtn);
      } else {
        docWrap.appendChild(doc);
      }

      els.inspectorCard.appendChild(docWrap);
    }
  }

  function renderImpactLists(affectedNodes, affectedTests, depthMap) {
    if (els.impactCountBadge) els.impactCountBadge.textContent = String(affectedNodes.length);
    if (els.testsCountBadge) els.testsCountBadge.textContent = String(affectedTests.length);

    if (els.impactList) {
      els.impactList.innerHTML = "";
      if (affectedNodes.length === 0) {
        els.impactList.innerHTML = '<p class="muted-note">No upstream dependents found.</p>';
      } else {
        affectedNodes.forEach((n) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "impact-row";
          btn.title = n.id;

          const idSpan = document.createElement("span");
          idSpan.className = "impact-id mono";
          idSpan.textContent = n.id;

          const depthSpan = document.createElement("span");
          depthSpan.className = "impact-depth mono tabular";
          depthSpan.textContent = `d${depthMap[n.id] ?? 1}`;

          btn.appendChild(idSpan);
          btn.appendChild(depthSpan);
          btn.addEventListener("click", () => {
            selectNode(n.id, { panTo: true, switchToInspector: true });
          });
          els.impactList.appendChild(btn);
        });
      }
    }

    if (els.testsList) {
      els.testsList.innerHTML = "";
      if (affectedTests.length === 0) {
        els.testsList.innerHTML = '<p class="muted-note">No impacted tests mapped.</p>';
      } else {
        affectedTests.forEach((t) => {
          const pill = document.createElement("button");
          pill.type = "button";
          pill.className = "test-pill mono";
          pill.textContent = t.name;
          pill.title = t.id;
          pill.addEventListener("click", () => {
            selectNode(t.id, { panTo: true, switchToInspector: true });
          });
          els.testsList.appendChild(pill);
        });
      }
    }
  }

  function populatePathSelects() {
    if (!els.pathFromSelect || !els.pathToSelect) return;
    const prevFrom = els.pathFromSelect.value;
    const prevTo = els.pathToSelect.value;

    const sorted = [...state.rawNodes].sort((a, b) => a.id.localeCompare(b.id));
    const buildOptions = (selectEl, placeholder, prevVal) => {
      selectEl.innerHTML = "";
      const def = document.createElement("option");
      def.value = "";
      def.textContent = placeholder;
      selectEl.appendChild(def);
      sorted.forEach((n) => {
        const opt = document.createElement("option");
        opt.value = n.id;
        opt.textContent = n.id;
        selectEl.appendChild(opt);
      });
      if (prevVal && state.nodesById.has(prevVal)) {
        selectEl.value = prevVal;
      }
    };

    buildOptions(els.pathFromSelect, "From symbol...", prevFrom);
    buildOptions(els.pathToSelect, "To symbol...", prevTo);
  }

  async function runPathTrace(fromId, toId) {
    if (!fromId || !toId) {
      showToast("Select both source and target symbols.", true);
      return;
    }

    state.pathFromId = fromId;
    state.pathToId = toId;
    if (els.pathFromSelect) els.pathFromSelect.value = fromId;
    if (els.pathToSelect) els.pathToSelect.value = toId;

    const params = new URLSearchParams({ from: fromId, to: toId });
    const res = await fetch(appendSnapshotQuery("/api/path", params), {
      headers: { Accept: "application/json" },
    });
    if (!res.ok) {
      const errPayload = await res.json().catch(() => ({}));
      if (!handleExpiredSnapshot(res, errPayload.detail)) {
        showToast(errPayload.detail || "Failed to trace dependency path.", true);
      }
      return;
    }
    const trace = await res.json();

    state.cycleFileSet.clear();
    if (!trace.found) {
      state.pathNodeIds.clear();
      state.pathEdgeIds.clear();
      if (els.pathResult) {
        els.pathResult.hidden = false;
        els.pathResult.textContent = "No directed dependency path found.";
      }
      applyGraphHighlights();
      updateUrlState();
      return;
    }

    state.pathNodeIds = new Set(trace.node_ids || []);
    state.pathEdgeIds = new Set(trace.edge_ids || []);
    if (pinHiddenNodes(trace.node_ids || [])) {
      showToast("Showing traced path nodes (global filters unchanged)");
    }

    if (els.pathResult) {
      els.pathResult.hidden = false;
      els.pathResult.innerHTML = "";
      const summary = document.createElement("div");
      summary.className = "mono tabular";
      summary.textContent = `${trace.hops} ${trace.hops === 1 ? "hop" : "hops"} found`;
      els.pathResult.appendChild(summary);

      const chain = document.createElement("div");
      chain.className = "path-chain";
      (trace.node_ids || []).forEach((nid) => {
        const step = document.createElement("button");
        step.type = "button";
        step.className = "path-step mono";
        step.textContent = nid;
        step.addEventListener("click", () => {
          pinHiddenNodes([nid]);
          panToNode(nid);
        });
        chain.appendChild(step);
      });
      els.pathResult.appendChild(chain);
    }

    applyGraphHighlights();
    panToNode(fromId);
    updateUrlState();
  }

  function clearPathTrace() {
    state.pathNodeIds.clear();
    state.pathEdgeIds.clear();
    state.pathFromId = "";
    state.pathToId = "";
    if (els.pathToSelect) els.pathToSelect.value = "";
    if (els.pathResult) els.pathResult.hidden = true;
    if (state.pinnedNodeIds.size > 0 && !state.selectedNodeId && state.ragNodeIds.size === 0) {
      state.pinnedNodeIds.clear();
      rebuildAndRenderGraph(false);
    } else {
      applyGraphHighlights();
    }
    updateUrlState();
  }

  function clearRagHighlights(updateHighlights = true) {
    state.ragNodeIds.clear();
    state.ragEdgeIds.clear();
    if (state.activeRagSubgraphBtn) {
      const count = state.activeRagSubgraphBtn.dataset.nodeCount || "0";
      state.activeRagSubgraphBtn.classList.remove("is-active");
      state.activeRagSubgraphBtn.setAttribute("aria-pressed", "false");
      state.activeRagSubgraphBtn.textContent = `Highlight subgraph (${count} nodes)`;
      state.activeRagSubgraphBtn = null;
    }
    if (updateHighlights) {
      if (state.pinnedNodeIds.size > 0 && !state.selectedNodeId && state.pathNodeIds.size === 0) {
        state.pinnedNodeIds.clear();
        rebuildAndRenderGraph(false);
      } else {
        applyGraphHighlights();
      }
    }
  }

  function clearSelection(shouldFit = false) {
    if (state.impactAbort) state.impactAbort.abort();

    const hadPinned = state.pinnedNodeIds.size > 0;
    state.selectedNodeId = null;
    state.pinnedNodeIds.clear();
    state.ragFocusEnabled = true;
    state.impactData = null;
    state.impactNodeIds.clear();
    if (els.copyImpactMdBtn) els.copyImpactMdBtn.disabled = true;
    state.pathNodeIds.clear();
    state.pathEdgeIds.clear();
    state.cycleFileSet.clear();
    state.pathFromId = "";
    state.pathToId = "";
    clearRagHighlights(false);

    closeProofPopover();
    syncRagFocusPill();
    if (els.pathFromSelect) els.pathFromSelect.value = "";
    if (els.pathToSelect) els.pathToSelect.value = "";
    if (els.pathResult) els.pathResult.hidden = true;

    if (els.inspectorCard) {
      els.inspectorCard.innerHTML =
        '<div class="empty-block compact">' +
        '<p class="empty-title">No symbol selected</p>' +
        '<p class="empty-hint">Select a node on the canvas or symbol tree to inspect callers, tests, and complexity.</p>' +
        "</div>";
    }
    renderImpactLists([], [], {});
    syncTreeSelectionHighlight();
    if (shouldFit && isPolyglotGraph() && state.langFilters.size < state.availableLanguages.length) {
      state.langFilters = new Set(state.availableLanguages);
      renderLanguageFilters();
      renderSymbolTree();
      rebuildAndRenderGraph(false);
    } else if (hadPinned) {
      rebuildAndRenderGraph(false);
    } else {
      applyGraphHighlights();
    }
    updateUrlState();
    if (shouldFit) fitView(true);
  }

  /* ------------------------------------------------------------------------
     Ask GraphRAG Tab (Status, BYOK sessionStorage, Citations & Subgraph Focus)
     ------------------------------------------------------------------------ */

  function readSavedByok() {
    let baseUrl = "";
    let model = "";
    let apiKey = "";
    let migratedLegacyKey = "";

    try {
      const raw = localStorage.getItem(BYOK_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object") {
          baseUrl = String(parsed.base_url || "").trim();
          model = String(parsed.model || "").trim();
          if (typeof parsed.api_key === "string" && parsed.api_key.trim()) {
            migratedLegacyKey = parsed.api_key.trim();
          }
          if ("api_key" in parsed) {
            localStorage.setItem(
              BYOK_STORAGE_KEY,
              JSON.stringify({ base_url: baseUrl, model })
            );
          }
        }
      }
    } catch (_err) {
      // Ignore storage errors
    }

    try {
      const sessionKey = sessionStorage.getItem(BYOK_KEY_STORAGE_KEY);
      if (sessionKey && sessionKey.trim()) {
        apiKey = sessionKey.trim();
      } else if (migratedLegacyKey) {
        apiKey = migratedLegacyKey;
        sessionStorage.setItem(BYOK_KEY_STORAGE_KEY, migratedLegacyKey);
      }
    } catch (_err) {
      if (migratedLegacyKey) {
        apiKey = migratedLegacyKey;
      }
    }

    if (!baseUrl && !model && !apiKey) return null;
    return { base_url: baseUrl, api_key: apiKey, model };
  }

  function hydrateByokInputs() {
    const saved = readSavedByok();
    if (els.byokBaseUrl) els.byokBaseUrl.value = saved?.base_url || "";
    if (els.byokApiKey) els.byokApiKey.value = saved?.api_key || "";
    if (els.byokModel) els.byokModel.value = saved?.model || "";
    syncByokBadge();
  }

  function getActiveByokPayload() {
    const baseUrl = (els.byokBaseUrl?.value || "").trim();
    const apiKey = (els.byokApiKey?.value || "").trim();
    const model = (els.byokModel?.value || "").trim();
    if (!baseUrl || !apiKey) return null;
    return { base_url: baseUrl, api_key: apiKey, model };
  }

  function syncByokBadge() {
    const active = Boolean(getActiveByokPayload());
    if (els.byokSavedBadge) els.byokSavedBadge.hidden = !active;
  }

  function saveByokSettings() {
    const baseUrl = (els.byokBaseUrl?.value || "").trim();
    const apiKey = (els.byokApiKey?.value || "").trim();
    const model = (els.byokModel?.value || "").trim();
    if (!baseUrl || !apiKey) {
      showToast("Enter both Base URL and API key to save BYOK settings.", true);
      return;
    }
    try {
      localStorage.setItem(
        BYOK_STORAGE_KEY,
        JSON.stringify({ base_url: baseUrl, model })
      );
      sessionStorage.setItem(BYOK_KEY_STORAGE_KEY, apiKey);
      syncByokBadge();
      renderRagStatus();
      if (els.ragByokDetails) els.ragByokDetails.open = false;
      showToast("Saved endpoint in localStorage and API key in sessionStorage (clears on tab close).");
    } catch (_err) {
      showToast("Could not write BYOK settings to browser storage.", true);
    }
  }

  function clearByokSettings() {
    try {
      localStorage.removeItem(BYOK_STORAGE_KEY);
    } catch (_err) {
      // Ignore storage errors
    }
    try {
      sessionStorage.removeItem(BYOK_KEY_STORAGE_KEY);
    } catch (_err) {
      // Ignore storage errors
    }
    if (els.byokBaseUrl) els.byokBaseUrl.value = "";
    if (els.byokApiKey) els.byokApiKey.value = "";
    if (els.byokModel) els.byokModel.value = "";
    syncByokBadge();
    renderRagStatus();
    showToast("Cleared saved BYOK settings.");
  }

  function syncRagFocusPill() {
    if (!els.ragFocusPill || !els.ragFocusId || !els.ragFocusToggle) return;
    if (!state.selectedNodeId) {
      els.ragFocusPill.hidden = true;
      return;
    }
    els.ragFocusPill.hidden = false;
    els.ragFocusId.textContent = state.selectedNodeId;
    els.ragFocusId.title = state.selectedNodeId;
    els.ragFocusPill.classList.toggle("is-excluded", !state.ragFocusEnabled);
    els.ragFocusToggle.setAttribute("aria-pressed", String(state.ragFocusEnabled));
    if (els.ragFocusClear) {
      els.ragFocusClear.title = state.ragFocusEnabled
        ? "Exclude focus symbol from question"
        : "Include focus symbol in question";
    }
  }

  function renderRagStatus() {
    if (!els.ragStatusDot || !els.ragStatusText || !els.ragSetupHint) return;
    const status = state.ragStatus;
    if (!status) {
      els.ragStatusDot.className = "rag-status-dot is-offline";
      els.ragStatusText.textContent = "LLM status unavailable";
      els.ragSetupHint.textContent = "Could not reach /api/rag/status.";
      els.ragSetupHint.hidden = false;
      return;
    }

    const byok = getActiveByokPayload();
    const hasByok = Boolean(byok);
    const detail = String(status.detail || "");
    const lowerDetail = detail.toLowerCase();
    const isOffline =
      lowerDetail.includes("not reachable") ||
      lowerDetail.includes("timed out") ||
      lowerDetail.includes("returned http");

    let dotClass = "is-warn";
    let ready = Boolean(status.ready);
    if (hasByok) {
      dotClass = "is-ready";
      ready = true;
    } else if (status.ready) {
      dotClass = "is-ready";
    } else if (isOffline || (!status.public_mode && !status.configured)) {
      dotClass = "is-offline";
    }

    const providerLabel = hasByok ? "byok" : status.provider || "llm";
    const modelLabel = (hasByok && byok.model) || status.model || "default";
    els.ragStatusDot.className = `rag-status-dot ${dotClass}`;
    els.ragStatusText.textContent = `${providerLabel} · ${modelLabel}`;

    if (ready || !detail) {
      els.ragSetupHint.hidden = true;
      els.ragSetupHint.textContent = "";
    } else {
      els.ragSetupHint.textContent = detail;
      els.ragSetupHint.hidden = false;
    }
  }

  async function loadRagStatus() {
    try {
      const res = await fetch("/api/rag/status", { headers: { Accept: "application/json" } });
      if (!res.ok) {
        state.ragStatus = null;
        renderRagStatus();
        return;
      }
      state.ragStatus = await res.json();
      renderRagStatus();
    } catch (_err) {
      state.ragStatus = null;
      renderRagStatus();
    }
  }

  function syncRagClearButton() {
    if (!els.ragClearChatBtn || !els.ragMessages) return;
    const hasMessages = Boolean(els.ragMessages.querySelector(".rag-msg"));
    els.ragClearChatBtn.disabled = state.ragBusy || !hasMessages;
  }

  function clearRagChat() {
    if (state.ragBusy) return;
    if (els.ragMessages) {
      els.ragMessages.querySelectorAll(".rag-msg").forEach((node) => node.remove());
      els.ragMessages.scrollTop = 0;
    }
    state.ragHistory = [];
    clearRagHighlights(true);
    syncRagClearButton();
  }

  function setRagBusy(busy) {
    state.ragBusy = Boolean(busy);
    if (els.ragInput) els.ragInput.disabled = state.ragBusy;
    if (els.ragSendBtn) {
      els.ragSendBtn.disabled = state.ragBusy;
      els.ragSendBtn.textContent = state.ragBusy ? "Thinking..." : "Ask";
    }
    els.ragStarterChips.forEach((chip) => {
      chip.disabled = state.ragBusy;
    });
    syncRagClearButton();
  }

  function appendRagError(message) {
    if (!els.ragMessages) return;
    const errCard = document.createElement("div");
    errCard.className = "rag-msg rag-msg-error";
    errCard.setAttribute("role", "alert");
    errCard.textContent = message;
    els.ragMessages.appendChild(errCard);
    els.ragMessages.scrollTop = els.ragMessages.scrollHeight;
    syncRagClearButton();
  }

  function toggleRagSubgraphHighlight(btn, nodeIds, edgeIds) {
    const wasSame = state.activeRagSubgraphBtn === btn;
    clearRagHighlights(false);
    if (wasSame) {
      if (state.pinnedNodeIds.size > 0 && !state.selectedNodeId && state.pathNodeIds.size === 0) {
        state.pinnedNodeIds.clear();
        rebuildAndRenderGraph(false);
      } else {
        applyGraphHighlights();
      }
      return;
    }

    const cappedIds = (nodeIds || []).slice(0, SELECTIVE_REVEAL_RAG_CAP);
    state.ragNodeIds = new Set(cappedIds);
    state.ragEdgeIds = new Set(edgeIds || []);
    state.activeRagSubgraphBtn = btn;
    btn.classList.add("is-active");
    btn.setAttribute("aria-pressed", "true");
    btn.textContent = "Clear subgraph highlight";

    const revealed = pinHiddenNodes(cappedIds, SELECTIVE_REVEAL_RAG_CAP);
    if (!revealed && !state.clusterMode) {
      applyGraphHighlights();
    }
    if (revealed) {
      showToast("Showing highlighted subgraph nodes (global filters unchanged)");
    }

    const firstNodeId = cappedIds.find((id) => state.nodesById.has(id));
    if (firstNodeId) panToNode(firstNodeId);
  }

  function appendRagAnswerCard(payload) {
    if (!els.ragMessages) return;
    const card = document.createElement("div");
    card.className = "rag-msg rag-msg-assistant";

    const body = document.createElement("div");
    body.className = "rag-answer-body";
    body.textContent = payload.answer || "";
    card.appendChild(body);

    const citations = Array.isArray(payload.citations) ? payload.citations : [];
    if (citations.length > 0) {
      const citWrap = document.createElement("div");
      citWrap.className = "rag-citations";

      citations.forEach((c) => {
        if (c && c.verified === true && c.node_id) {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "rag-citation-chip is-verified mono tabular";
          btn.textContent =
            c.file_path && c.line_no ? `${c.file_path}:${c.line_no}` : String(c.raw || c.node_id);
          btn.title = `Pan to ${c.node_id}`;
          btn.addEventListener("click", () => {
            if (!state.nodesById.has(c.node_id)) {
              showToast(`Symbol not visible in current filter: ${c.node_id}`, true);
              return;
            }
            selectNode(c.node_id, { panTo: true, switchToInspector: false });
          });
          citWrap.appendChild(btn);
        } else if (c) {
          const badge = document.createElement("span");
          badge.className = "rag-citation-chip is-unverified mono";
          badge.textContent = `${String(c.raw || "citation")} · unverified`;
          badge.title = "Citation could not be verified against the indexed graph";
          citWrap.appendChild(badge);
        }
      });

      card.appendChild(citWrap);
    }

    const footer = document.createElement("div");
    footer.className = "rag-msg-footer";

    const metaSpan = document.createElement("span");
    metaSpan.className = "rag-msg-meta mono tabular";
    metaSpan.textContent = `${payload.provider || "llm"} · ${payload.model || ""} · ${payload.latency_ms ?? 0}ms`;
    footer.appendChild(metaSpan);

    const sub = payload.subgraph || {};
    const nodeIds = Array.isArray(sub.node_ids) ? sub.node_ids : [];
    const edgeIds = Array.isArray(sub.edge_ids) ? sub.edge_ids : [];
    if (nodeIds.length > 0) {
      const subBtn = document.createElement("button");
      subBtn.type = "button";
      subBtn.className = "rag-subgraph-btn tabular";
      subBtn.dataset.nodeCount = String(nodeIds.length);
      subBtn.setAttribute("aria-pressed", "false");
      subBtn.textContent = `Highlight subgraph (${nodeIds.length} nodes)`;
      subBtn.addEventListener("click", () => {
        toggleRagSubgraphHighlight(subBtn, nodeIds, edgeIds);
      });
      footer.appendChild(subBtn);
    }

    card.appendChild(footer);
    els.ragMessages.appendChild(card);
    els.ragMessages.scrollTop = els.ragMessages.scrollHeight;
    syncRagClearButton();
  }

  async function submitRagQuestion(rawQuestion) {
    const question = String(rawQuestion || "").trim();
    if (!question || state.ragBusy || !els.ragMessages) return;

    const userMsg = document.createElement("div");
    userMsg.className = "rag-msg rag-msg-user";
    userMsg.textContent = question;
    els.ragMessages.appendChild(userMsg);

    const loadingMsg = document.createElement("div");
    loadingMsg.className = "rag-msg rag-msg-assistant rag-msg-loading";
    const spinner = document.createElement("span");
    spinner.className = "spinner";
    spinner.setAttribute("aria-hidden", "true");
    const loadingText = document.createElement("span");
    loadingText.textContent = "Retrieving subgraph context and querying model...";
    loadingMsg.appendChild(spinner);
    loadingMsg.appendChild(loadingText);
    els.ragMessages.appendChild(loadingMsg);
    els.ragMessages.scrollTop = els.ragMessages.scrollHeight;

    if (els.ragInput) els.ragInput.value = "";
    setRagBusy(true);

    const reqBody = {
      question,
      max_hops: 2,
      max_nodes: 30,
    };
    if (state.snapshotId) {
      reqBody.snapshot_id = state.snapshotId;
    }
    if (state.selectedNodeId && state.ragFocusEnabled) {
      reqBody.focus_node_id = state.selectedNodeId;
    }
    const byok = getActiveByokPayload();
    if (byok) {
      reqBody.byok = byok;
    }

    try {
      const res = await fetch("/api/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(reqBody),
      });
      const payload = await res.json().catch(() => ({}));
      loadingMsg.remove();

      if (!res.ok) {
        handleExpiredSnapshot(res, payload.detail);
        appendRagError(payload.detail || `Ask GraphRAG failed (${res.status}).`);
        return;
      }

      state.ragHistory.push({ question, answer: payload.answer || "" });
      appendRagAnswerCard(payload);
    } catch (err) {
      loadingMsg.remove();
      appendRagError(err.message || "Network error contacting /api/ask.");
    } finally {
      setRagBusy(false);
      if (els.ragInput) els.ragInput.focus();
    }
  }

  /* ------------------------------------------------------------------------
     Health X-Ray Tab
     ------------------------------------------------------------------------ */

  function renderHealthReport() {
    const report = state.health;
    if (!report) return;
    const s = report.summary || {};

    if (els.kpiCycles) els.kpiCycles.textContent = String(s.circular_imports ?? 0);
    if (els.kpiHubs) els.kpiHubs.textContent = String(s.hub_files ?? 0);
    if (els.kpiComplexity) els.kpiComplexity.textContent = String(s.high_complexity ?? 0);
    if (els.kpiDead) els.kpiDead.textContent = String(s.dead_code ?? 0);

    // Circular Imports
    if (els.healthCyclesBody) {
      els.healthCyclesBody.innerHTML = "";
      const cycles = report.cycles || [];
      if (cycles.length === 0) {
        els.healthCyclesBody.innerHTML =
          '<tr><td colspan="2" class="table-empty">No circular imports detected.</td></tr>';
      } else {
        cycles.forEach((cycle) => {
          const tr = document.createElement("tr");
          tr.className = "is-clickable";
          const chain = [...cycle.files, cycle.files[0]].join(" -> ");
          tr.title = chain;

          const tdChain = document.createElement("td");
          tdChain.className = "mono";
          tdChain.textContent = chain;

          const tdLen = document.createElement("td");
          tdLen.className = "num-col";
          tdLen.textContent = String(cycle.length);

          tr.appendChild(tdChain);
          tr.appendChild(tdLen);
          tr.addEventListener("click", () => {
            state.selectedNodeId = null;
            state.impactNodeIds.clear();
            state.pathNodeIds.clear();
            state.pathEdgeIds.clear();
            state.cycleFileSet = new Set(cycle.files);
            pinHiddenNodes(cycle.files);
            applyGraphHighlights();
            if (cycle.files[0]) panToNode(cycle.files[0]);
          });
          els.healthCyclesBody.appendChild(tr);
        });
      }
    }

    // Hub Files
    if (els.healthHubsBody) {
      els.healthHubsBody.innerHTML = "";
      const hubs = report.hub_files || [];
      if (hubs.length === 0) {
        els.healthHubsBody.innerHTML =
          '<tr><td colspan="3" class="table-empty">No high fan-in hub files detected.</td></tr>';
      } else {
        hubs.forEach((hub) => {
          const tr = document.createElement("tr");
          tr.className = "is-clickable";
          tr.title = hub.file_path;
          tr.innerHTML =
            `<td class="mono">${escapeHtml(hub.file_path)}</td>` +
            `<td class="num-col">${hub.fan_in}</td>` +
            `<td class="num-col">${hub.symbol_count}</td>`;
          tr.addEventListener("click", () => {
            selectNode(hub.file_path, { panTo: true, switchToInspector: false });
          });
          els.healthHubsBody.appendChild(tr);
        });
      }
    }

    // High Complexity
    if (els.healthComplexityBody) {
      els.healthComplexityBody.innerHTML = "";
      const items = report.high_complexity || [];
      if (items.length === 0) {
        els.healthComplexityBody.innerHTML =
          '<tr><td colspan="2" class="table-empty">No functions exceed threshold.</td></tr>';
      } else {
        items.forEach((fn) => {
          const tr = document.createElement("tr");
          tr.className = "is-clickable";
          tr.title = fn.id;
          const langTag = isPolyglotGraph()
            ? `<span class="table-lang-tag mono">${escapeHtml(formatLangBadge(fn.language))}</span>`
            : "";
          tr.innerHTML =
            `<td><div class="table-sym-cell"><span class="table-sym-id mono">${escapeHtml(fn.id)}</span>${langTag}</div></td>` +
            `<td class="num-col">${fn.complexity}</td>`;
          tr.addEventListener("click", () => {
            selectNode(fn.id, { panTo: true, switchToInspector: false });
          });
          els.healthComplexityBody.appendChild(tr);
        });
      }
    }

    // Dead Code
    if (els.healthDeadBody) {
      els.healthDeadBody.innerHTML = "";
      const items = report.dead_code || [];
      if (items.length === 0) {
        els.healthDeadBody.innerHTML =
          '<tr><td colspan="2" class="table-empty">No dead code candidates found.</td></tr>';
      } else {
        items.forEach((sym) => {
          const tr = document.createElement("tr");
          tr.className = "is-clickable";
          tr.title = sym.id;
          const langTag = isPolyglotGraph()
            ? `<span class="table-lang-tag mono">${escapeHtml(formatLangBadge(sym.language))}</span>`
            : "";
          tr.innerHTML =
            `<td><div class="table-sym-cell"><span class="table-sym-id mono">${escapeHtml(sym.id)}</span>${langTag}</div></td>` +
            `<td class="num-col">${sym.start_line}</td>`;
          tr.addEventListener("click", () => {
            selectNode(sym.id, { panTo: true, switchToInspector: false });
          });
          els.healthDeadBody.appendChild(tr);
        });
      }
    }
  }

  function escapeHtml(text) {
    return String(text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  /* ------------------------------------------------------------------------
     Exports: Crisp SVG, High-DPI PNG, Mermaid (.mmd), Share Link & Markdown
     ------------------------------------------------------------------------ */

  async function copyTextToClipboard(text, successMessage, failMessage = "Could not copy to clipboard.") {
    try {
      await navigator.clipboard.writeText(text);
      showToast(successMessage);
      return true;
    } catch (_err) {
      try {
        const tmp = document.createElement("textarea");
        tmp.value = text;
        tmp.setAttribute("readonly", "readonly");
        tmp.style.position = "fixed";
        tmp.style.left = "-9999px";
        document.body.appendChild(tmp);
        tmp.select();
        const ok = document.execCommand("copy");
        tmp.remove();
        if (ok) {
          showToast(successMessage);
          return true;
        }
      } catch (_fallbackErr) {
        // handled below
      }
      showToast(failMessage, true);
      return false;
    }
  }

  function formatCappedMarkdownList(items, formatter, cap = 15, emptyText = "- None") {
    if (!items || items.length === 0) return emptyText;
    const lines = items.slice(0, cap).map(formatter);
    if (items.length > cap) {
      lines.push(`- ...and ${items.length - cap} more`);
    }
    return lines.join("\n");
  }

  async function copyPrMarkdown() {
    const result = state.prResult;
    if (!result) {
      showToast("Analyze a pull request first.", true);
      return;
    }

    const pr = result.pr_meta || {};
    const changedFiles = result.changed_files || [];
    const blast = result.blast_radius || [];
    const tests = result.affected_tests || [];
    const cycles = result.new_cycles || [];
    const depthMap = result.depth_map || {};

    const riskLevel =
      blast.length >= 15 || cycles.length > 0 ? "High" : blast.length >= 5 ? "Medium" : "Low";

    const repoSlug =
      pr.owner && pr.repo
        ? `${pr.owner}/${pr.repo}`
        : (result.repo_meta && result.repo_meta.repo_name) || "Repository";
    const prRef = pr.html_url
      ? `[#${pr.number || "?"} — ${pr.title || "Pull Request"}](${pr.html_url})`
      : pr.number
        ? `#${pr.number} — ${pr.title || "Pull Request"}`
        : pr.title || "Pull Request";

    const testFiles = Array.from(new Set(tests.map((t) => t.file_path).filter(Boolean)));

    const md = [
      "### SymRay PR Impact Report",
      "",
      `**Repository:** \`${repoSlug}\` · **PR:** ${prRef}`,
      "",
      "| Metric | Value |",
      "| --- | ---: |",
      `| Changed Files | ${changedFiles.length} |`,
      `| Impacted Symbols | ${blast.length} |`,
      `| Affected Tests | ${tests.length} |`,
      `| Risk Level | ${riskLevel} |`,
      "",
      "**Top Impacted Callers**",
      formatCappedMarkdownList(
        blast,
        (node) => `- \`${node.id}\` (d${depthMap[node.id] ?? 1})`
      ),
      "",
      "**Affected Test Files**",
      formatCappedMarkdownList(testFiles, (filePath) => `- \`${filePath}\``),
      "",
      "*Generated deterministically by [SymRay](https://symray.up.railway.app)*",
    ].join("\n");

    await copyTextToClipboard(md, "Copied PR impact Markdown to clipboard.");
  }

  function computeLocalDownstreamCallees(targetId, maxDepth = 3) {
    const outgoing = new Map();
    state.rawEdges.forEach((edge) => {
      if (edge.kind !== "calls" && edge.kind !== "imports") return;
      if (edge.source_id === edge.target_id) return;
      if (!outgoing.has(edge.source_id)) outgoing.set(edge.source_id, []);
      outgoing.get(edge.source_id).push(edge.target_id);
    });

    const visited = new Map();
    const queue = [{ id: targetId, depth: 0 }];
    while (queue.length > 0) {
      const { id, depth } = queue.shift();
      if (depth >= maxDepth) continue;
      const neighbors = outgoing.get(id) || [];
      for (let i = 0; i < neighbors.length; i += 1) {
        const nxt = neighbors[i];
        if (nxt === targetId || visited.has(nxt)) continue;
        visited.set(nxt, depth + 1);
        queue.push({ id: nxt, depth: depth + 1 });
      }
    }

    return Array.from(visited.entries())
      .map(([id, depth]) => ({ id, depth, node: state.nodesById.get(id) || null }))
      .sort((a, b) => a.depth - b.depth || a.id.localeCompare(b.id));
  }

  async function copyImpactMarkdown() {
    if (!state.selectedNodeId || !state.impactData) {
      showToast("Select a symbol first to copy its impact report.", true);
      return;
    }

    const impact = state.impactData;
    const target = impact.target || state.nodesById.get(state.selectedNodeId);
    const targetId = (target && target.id) || state.selectedNodeId;
    const targetLoc = target ? `${target.file_path}:${target.start_line}-${target.end_line}` : "";
    const upstream = impact.affected_nodes || [];
    const tests = impact.affected_tests || [];
    const depthMap = impact.depth_map || {};
    const observedDepth = Object.values(depthMap).reduce(
      (maxD, val) => Math.max(maxD, Number(val) || 0),
      0
    );
    const downstream = computeLocalDownstreamCallees(targetId, Math.max(2, observedDepth || 2));

    const md = [
      "### SymRay Blast Radius Report",
      "",
      `**Target:** \`${targetId}\`${targetLoc ? ` (\`${targetLoc}\`)` : ""} · **Depth:** ${observedDepth || 1}`,
      "",
      "| Metric | Count |",
      "| --- | ---: |",
      `| Upstream Callers | ${upstream.length} |`,
      `| Downstream Callees | ${downstream.length} |`,
      `| Affected Tests | ${tests.length} |`,
      "",
      "**Upstream Callers**",
      formatCappedMarkdownList(
        upstream,
        (node) => `- \`${node.id}\` (d${depthMap[node.id] ?? 1})`
      ),
      "",
      "**Downstream Callees**",
      formatCappedMarkdownList(downstream, (item) => `- \`${item.id}\` (d${item.depth})`),
      "",
      "**Affected Tests**",
      formatCappedMarkdownList(tests, (t) => `- \`${t.id}\``),
      "",
      "*Generated deterministically by [SymRay](https://symray.up.railway.app)*",
    ].join("\n");

    await copyTextToClipboard(md, "Copied blast radius Markdown to clipboard.");
  }

  function triggerDownload(filename, content, mimeType) {
    const blob = content instanceof Blob ? content : new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function buildExportSvgDocument(extraBottomPad = 0) {
    if (!els.graphSvg || !state.viewportGroup || state.visibleNodes.length === 0) {
      showToast("No visible graph to export.", true);
      return null;
    }

    const bbox = state.viewportGroup.node().getBBox();
    if (!bbox || bbox.width <= 0 || bbox.height <= 0) {
      showToast("Graph layout has no bounds to export.", true);
      return null;
    }

    const pad = 36;
    const vbX = Math.floor(bbox.x - pad);
    const vbY = Math.floor(bbox.y - pad);
    const vbW = Math.ceil(bbox.width + pad * 2);
    const vbH = Math.ceil(bbox.height + pad * 2 + extraBottomPad);

    const canvasBg = cssVar("--canvas-bg", "#FFFFFF");
    const textPrimary = cssVar("--text-primary", "#18181B");
    const textMuted = cssVar("--text-muted", "#6B7280");
    const edgeResting = cssVar("--edge-resting", "#94A3B8");
    const borderMuted = cssVar("--border", "#E5E7EB");
    const surfaceBg = cssVar("--surface-bg", "#FFFFFF");
    const colorFile = cssVar("--node-file", "#4F46E5");
    const colorBlast = cssVar("--color-blast", "#E11D48");
    const colorPath = cssVar("--color-path", "#7C3AED");
    const colorAccent = cssVar("--accent", "#4F46E5");

    const markerColorMap = {
      "arrow-default": edgeResting,
      "arrow-blast": colorBlast,
      "arrow-path": colorPath,
      "arrow-rag": colorAccent,
      "arrow-dim": borderMuted,
    };

    const origCircles = Array.from(els.graphSvg.querySelectorAll(".graph-node circle"));
    const liveCircleColors = origCircles.map((el) => {
      const computed = window.getComputedStyle(el);
      return {
        fill: computed.fill || el.getAttribute("fill") || colorFile,
        stroke: computed.stroke || canvasBg,
      };
    });

    const clone = els.graphSvg.cloneNode(true);
    clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    clone.setAttribute("viewBox", `${vbX} ${vbY} ${vbW} ${vbH}`);
    clone.setAttribute("width", String(vbW));
    clone.setAttribute("height", String(vbH));
    clone.removeAttribute("class");

    clone.querySelectorAll("marker").forEach((marker) => {
      const resolved = markerColorMap[marker.id] || edgeResting;
      marker.querySelectorAll("path").forEach((p) => {
        p.setAttribute("fill", resolved);
      });
    });

    clone.querySelectorAll(".graph-edge-hit").forEach((el) => el.remove());
    const cloneViewport = clone.querySelector(".graph-viewport");
    if (cloneViewport) cloneViewport.removeAttribute("transform");

    clone.querySelectorAll(".graph-edge").forEach((edgeEl) => {
      const isPath = edgeEl.classList.contains("is-path");
      const isBlast = edgeEl.classList.contains("is-blast");
      const isRag = edgeEl.classList.contains("is-rag");
      const isDim = edgeEl.classList.contains("is-dimmed");
      edgeEl.setAttribute("fill", "none");
      edgeEl.setAttribute(
        "stroke",
        isPath ? colorPath : isBlast ? colorBlast : isRag ? colorAccent : edgeResting
      );
      edgeEl.setAttribute("stroke-width", isPath ? "2.5" : isBlast || isRag ? "2" : "1.5");
      if (edgeEl.getAttribute("data-kind") === "imports" && !isPath && !isBlast && !isRag) {
        edgeEl.setAttribute("stroke-dasharray", "4 3");
      }
      if (isDim) {
        edgeEl.setAttribute("opacity", "0.14");
      } else if (edgeEl.getAttribute("data-kind") === "contains") {
        edgeEl.setAttribute("opacity", "0.6");
      }
    });

    let circleIdx = 0;
    clone.querySelectorAll(".graph-node").forEach((nodeEl) => {
      if (nodeEl.classList.contains("is-dimmed")) {
        nodeEl.setAttribute("opacity", "0.14");
      }
      const isSelected = nodeEl.classList.contains("is-selected");
      const isBlast = nodeEl.classList.contains("is-blast");
      const isPath = nodeEl.classList.contains("is-path");
      const isRag = nodeEl.classList.contains("is-rag");

      nodeEl.querySelectorAll("circle").forEach((circle) => {
        const live = liveCircleColors[circleIdx] || {};
        circleIdx += 1;
        const fill = circle.getAttribute("fill") || "";
        if (!fill || fill.startsWith("var(")) {
          circle.setAttribute("fill", live.fill || colorFile);
        }
        const stroke = isPath
          ? colorPath
          : isBlast
            ? colorBlast
            : isRag
              ? colorAccent
              : isSelected
                ? textPrimary
                : canvasBg;
        circle.setAttribute("stroke", stroke);
        circle.setAttribute(
          "stroke-width",
          isSelected || isBlast || isPath || isRag ? "2.5" : "1.75"
        );
      });
      nodeEl.querySelectorAll("rect").forEach((rect) => {
        rect.setAttribute("fill", surfaceBg);
        rect.setAttribute("stroke", colorFile);
        rect.setAttribute("stroke-width", "1.5");
        rect.setAttribute("stroke-dasharray", "4 2");
      });
      nodeEl.querySelectorAll("text").forEach((txt) => {
        if (txt.classList.contains("is-label-hidden")) {
          txt.remove();
          return;
        }
        txt.setAttribute("fill", textPrimary);
        txt.setAttribute("stroke", canvasBg);
        txt.setAttribute("stroke-width", "3");
        txt.setAttribute("paint-order", "stroke");
        txt.setAttribute("stroke-linejoin", "round");
        txt.setAttribute("font-family", "Inter, -apple-system, BlinkMacSystemFont, sans-serif");
        if (!txt.getAttribute("font-size") && !txt.style.fontSize) {
          txt.setAttribute("font-size", "11px");
        }
      });
    });

    const bgRect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    bgRect.setAttribute("x", String(vbX));
    bgRect.setAttribute("y", String(vbY));
    bgRect.setAttribute("width", String(vbW));
    bgRect.setAttribute("height", String(vbH));
    bgRect.setAttribute("fill", canvasBg);
    clone.insertBefore(bgRect, clone.firstChild);

    const serializer = new XMLSerializer();
    const svgText = '<?xml version="1.0" encoding="UTF-8"?>\n' + serializer.serializeToString(clone);
    return { svgText, vbW, vbH, canvasBg, textMuted };
  }

  function exportSvg() {
    const doc = buildExportSvgDocument(0);
    if (!doc) return;
    triggerDownload(`${getExportPrefix()}.svg`, doc.svgText, "image/svg+xml;charset=utf-8");
    setExportMenuOpen(false);
    showToast("Downloaded SVG export.");
  }

  function exportPng() {
    const doc = buildExportSvgDocument(24);
    if (!doc) return;

    const scale = 2;
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(doc.vbW * scale));
    canvas.height = Math.max(1, Math.round(doc.vbH * scale));
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      showToast("Canvas PNG export is unsupported in this browser.", true);
      return;
    }

    const svgBlob = new Blob([doc.svgText], { type: "image/svg+xml;charset=utf-8" });
    const svgUrl = URL.createObjectURL(svgBlob);
    const img = new Image();

    img.onload = () => {
      try {
        ctx.save();
        ctx.scale(scale, scale);
        ctx.fillStyle = doc.canvasBg;
        ctx.fillRect(0, 0, doc.vbW, doc.vbH);
        ctx.drawImage(img, 0, 0, doc.vbW, doc.vbH);

        // Subtle SymRay bottom-right watermark
        ctx.font = '600 11px "Inter", -apple-system, BlinkMacSystemFont, sans-serif';
        ctx.textAlign = "right";
        ctx.textBaseline = "bottom";
        ctx.fillStyle = doc.textMuted;
        ctx.globalAlpha = 0.72;
        ctx.fillText("SymRay", doc.vbW - 14, doc.vbH - 10);
        ctx.restore();

        canvas.toBlob((pngBlob) => {
          URL.revokeObjectURL(svgUrl);
          if (!pngBlob) {
            showToast("Failed to encode PNG export.", true);
            return;
          }
          triggerDownload("symray-graph.png", pngBlob, "image/png");
          setExportMenuOpen(false);
          showToast("Downloaded PNG export.");
        }, "image/png");
      } catch (_err) {
        URL.revokeObjectURL(svgUrl);
        showToast("Failed to render PNG export.", true);
      }
    };

    img.onerror = () => {
      URL.revokeObjectURL(svgUrl);
      showToast("Failed to rasterize graph SVG.", true);
    };

    img.src = svgUrl;
  }

  function exportMermaid() {
    if (state.visibleNodes.length === 0) {
      showToast("No visible graph to export.", true);
      return;
    }

    const idMap = new Map();
    const lines = ["flowchart LR"];

    state.visibleNodes.forEach((node, idx) => {
      const mmdId = `n${idx}`;
      idMap.set(node.id, mmdId);
      const label = (node.isCluster ? `${node.name}/ (${node.file_count}f)` : node.id).replace(/"/g, "'");
      lines.push(`  ${mmdId}["${label}"]`);
    });

    state.visibleEdges.forEach((edge) => {
      const srcId = typeof edge.source === "object" ? edge.source.id : edge.source;
      const tgtId = typeof edge.target === "object" ? edge.target.id : edge.target;
      const s = idMap.get(srcId);
      const t = idMap.get(tgtId);
      if (!s || !t) return;
      const label = edge.isClusterEdge ? `${edge.count} links` : edge.kind;
      lines.push(`  ${s} -->|${label}| ${t}`);
    });

    triggerDownload(`${getExportPrefix()}.mmd`, lines.join("\n") + "\n", "text/plain;charset=utf-8");
    setExportMenuOpen(false);
    showToast("Downloaded Mermaid (.mmd) export.");
  }

  async function copyShareLink() {
    await copyTextToClipboard(
      window.location.href,
      "Share link copied to clipboard.",
      "Could not copy share link."
    );
    setExportMenuOpen(false);
  }

  /* ------------------------------------------------------------------------
     Event Binding & Initialization
     ------------------------------------------------------------------------ */

  function bindEvents() {
    applyTheme(getTheme());

    if (els.themeToggle) {
      els.themeToggle.addEventListener("click", () => {
        applyTheme(getTheme() === "dark" ? "light" : "dark");
      });
    }

    if (els.toggleLeftSidebar) {
      els.toggleLeftSidebar.addEventListener("click", () => {
        const isOpen = els.toggleLeftSidebar.getAttribute("aria-expanded") === "true";
        setLeftSidebarOpen(!isOpen);
      });
    }

    if (els.toggleRightDrawer) {
      els.toggleRightDrawer.addEventListener("click", () => {
        const isOpen = els.toggleRightDrawer.getAttribute("aria-expanded") === "true";
        setRightDrawerOpen(!isOpen);
      });
    }

    els.tabButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.dataset.tab) activateDrawerTab(btn.dataset.tab);
      });
    });

    if (els.indexForm) {
      els.indexForm.addEventListener("submit", handleIndexSubmit);
    }

    if (els.symbolSearch) {
      const unlockSearchInput = () => {
        els.symbolSearch.removeAttribute("readonly");
      };

      els.symbolSearch.addEventListener("pointerdown", unlockSearchInput);
      els.symbolSearch.addEventListener("focus", unlockSearchInput);
      els.symbolSearch.addEventListener("blur", () => {
        if (!els.symbolSearch.value.trim()) {
          els.symbolSearch.value = "";
          state.searchQuery = "";
          els.symbolSearch.setAttribute("readonly", "readonly");
        }
      });

      els.symbolSearch.addEventListener("input", () => {
        if (els.symbolSearch.hasAttribute("readonly")) {
          els.symbolSearch.value = "";
          state.searchQuery = "";
          return;
        }
        state.searchQuery = els.symbolSearch.value;
        renderSymbolTree();
        applyGraphHighlights();
      });

      els.symbolSearch.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          const firstMatch = getFilteredRawNodes()[0];
          if (firstMatch) {
            selectNode(firstMatch.id, { panTo: true, switchToInspector: true });
          }
        }
      });
    }

    els.nodeFilterBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        const kind = btn.dataset.filterNode;
        if (!kind) return;
        if (state.nodeFilters.has(kind)) {
          state.nodeFilters.delete(kind);
          btn.classList.remove("is-active");
          btn.setAttribute("aria-pressed", "false");
        } else {
          state.nodeFilters.add(kind);
          btn.classList.add("is-active");
          btn.setAttribute("aria-pressed", "true");
          if (kind === "function") {
            state.pinnedNodeIds.clear();
          }
        }
        renderSymbolTree();
        rebuildAndRenderGraph(false);
      });
    });

    els.edgeFilterBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        const kind = btn.dataset.filterEdge;
        if (!kind) return;
        if (state.edgeFilters.has(kind)) {
          state.edgeFilters.delete(kind);
          btn.classList.remove("is-active");
          btn.setAttribute("aria-pressed", "false");
        } else {
          state.edgeFilters.add(kind);
          btn.classList.add("is-active");
          btn.setAttribute("aria-pressed", "true");
        }
        rebuildAndRenderGraph(false);
      });
    });

    if (els.hideTestsToggle) {
      els.hideTestsToggle.addEventListener("change", () => {
        state.hideTests = Boolean(els.hideTestsToggle.checked);
        updateUrlState();
        renderSymbolTree();
        rebuildAndRenderGraph(false);
      });
    }

    if (els.clusterToggle) {
      els.clusterToggle.addEventListener("change", () => {
        state.clusterMode = Boolean(els.clusterToggle.checked);
        state.savedPositions.clear();
        updateUrlState();
        loadGraph().catch((err) => showToast(err.message, true));
      });
    }

    if (els.closeProofPopover) {
      els.closeProofPopover.addEventListener("click", closeProofPopover);
    }

    if (els.legendToggleBtn && els.legendItems) {
      els.legendToggleBtn.addEventListener("click", () => {
        const expanded = els.legendToggleBtn.getAttribute("aria-expanded") === "true";
        els.legendToggleBtn.setAttribute("aria-expanded", String(!expanded));
        els.legendItems.hidden = expanded;
      });
    }

    if (els.dockResetBtn) {
      els.dockResetBtn.addEventListener("click", () => clearSelection(true));
    }

    if (els.dockZoomInBtn) {
      els.dockZoomInBtn.addEventListener("click", () => {
        if (state.svgSelection && state.zoomBehavior) {
          state.svgSelection.transition().duration(180).call(state.zoomBehavior.scaleBy, 1.3);
        }
      });
    }

    if (els.dockZoomOutBtn) {
      els.dockZoomOutBtn.addEventListener("click", () => {
        if (state.svgSelection && state.zoomBehavior) {
          state.svgSelection.transition().duration(180).call(state.zoomBehavior.scaleBy, 0.77);
        }
      });
    }

    if (els.dockFitBtn) {
      els.dockFitBtn.addEventListener("click", () => fitView(true));
    }

    if (els.dockPauseBtn) {
      els.dockPauseBtn.addEventListener("click", () => {
        state.isPaused = !state.isPaused;
        els.dockPauseBtn.setAttribute("aria-pressed", String(state.isPaused));
        els.dockPauseBtn.textContent = state.isPaused ? "Resume" : "Pause";
        if (state.simulation) {
          if (state.isPaused) {
            state.simulation.stop();
          } else {
            state.simulation.alpha(0.25).restart();
          }
        }
      });
    }

    if (els.tracePathBtn) {
      els.tracePathBtn.addEventListener("click", () => {
        runPathTrace(els.pathFromSelect?.value || "", els.pathToSelect?.value || "");
      });
    }

    if (els.clearPathBtn) {
      els.clearPathBtn.addEventListener("click", clearPathTrace);
    }

    if (els.complexityThresholdInput) {
      els.complexityThresholdInput.addEventListener("change", () => {
        loadHealth();
      });
    }

    if (els.exportMenuBtn) {
      els.exportMenuBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        const isOpen = els.exportMenuBtn.getAttribute("aria-expanded") === "true";
        setExportMenuOpen(!isOpen);
      });
    }

    if (els.exportSvgBtn) els.exportSvgBtn.addEventListener("click", exportSvg);
    if (els.exportPngBtn) els.exportPngBtn.addEventListener("click", exportPng);
    if (els.exportMmdBtn) els.exportMmdBtn.addEventListener("click", exportMermaid);
    if (els.copyShareBtn) els.copyShareBtn.addEventListener("click", copyShareLink);
    if (els.copyPrMdBtn) els.copyPrMdBtn.addEventListener("click", copyPrMarkdown);
    if (els.copyImpactMdBtn) els.copyImpactMdBtn.addEventListener("click", copyImpactMarkdown);
    if (els.purgeCacheBtn) els.purgeCacheBtn.addEventListener("click", handlePurgeCache);
    if (els.clearPrImpactBtn) {
      els.clearPrImpactBtn.addEventListener("click", () => clearPrImpact(true));
    }

    hydratePanelWidths();
    bindPanelResizer(els.leftResizer, "left");
    bindPanelResizer(els.rightResizer, "right");

    hydrateByokInputs();
    syncRagClearButton();

    if (els.ragClearChatBtn) {
      els.ragClearChatBtn.addEventListener("click", clearRagChat);
    }

    if (els.byokSaveBtn) {
      els.byokSaveBtn.addEventListener("click", saveByokSettings);
    }
    if (els.byokClearBtn) {
      els.byokClearBtn.addEventListener("click", clearByokSettings);
    }
    if (els.byokCloseBtn) {
      els.byokCloseBtn.addEventListener("click", () => {
        if (els.ragByokDetails) els.ragByokDetails.open = false;
      });
    }

    document.querySelectorAll("[data-copy-target]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const targetId = btn.dataset.copyTarget;
        const targetEl = targetId ? document.getElementById(targetId) : null;
        const text = (targetEl?.textContent || "").trim();
        if (!text) return;
        try {
          await navigator.clipboard.writeText(text);
          showToast("Copied command to clipboard.");
        } catch (_err) {
          showToast("Could not copy command.", true);
        }
      });
    });

    els.ragStarterChips.forEach((chip) => {
      chip.addEventListener("click", () => {
        const promptText = chip.dataset.ragPrompt || chip.textContent || "";
        if (els.ragInput) els.ragInput.value = promptText.trim();
        submitRagQuestion(promptText);
      });
    });

    if (els.ragFocusToggle) {
      els.ragFocusToggle.addEventListener("click", () => {
        if (!state.selectedNodeId) return;
        state.ragFocusEnabled = !state.ragFocusEnabled;
        syncRagFocusPill();
      });
    }

    if (els.ragFocusClear) {
      els.ragFocusClear.addEventListener("click", () => {
        if (!state.selectedNodeId) return;
        state.ragFocusEnabled = !state.ragFocusEnabled;
        syncRagFocusPill();
      });
    }

    if (els.ragInput && els.ragForm) {
      els.ragInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          els.ragForm.requestSubmit();
        }
      });
    }

    if (els.ragForm) {
      els.ragForm.addEventListener("submit", (event) => {
        event.preventDefault();
        submitRagQuestion(els.ragInput?.value || "");
      });
    }

    document.addEventListener("click", (event) => {
      if (
        els.exportDropdown &&
        !els.exportDropdown.hidden &&
        !els.exportDropdown.contains(event.target) &&
        event.target !== els.exportMenuBtn
      ) {
        setExportMenuOpen(false);
      }
    });

    document.addEventListener("keydown", (event) => {
      const target = event.target;
      const isEditable =
        target instanceof HTMLInputElement ||
        target instanceof HTMLTextAreaElement ||
        target instanceof HTMLSelectElement ||
        (target instanceof HTMLElement && target.isContentEditable);

      if (event.key === "/" && !isEditable) {
        event.preventDefault();
        setLeftSidebarOpen(true);
        if (els.symbolSearch) {
          els.symbolSearch.removeAttribute("readonly");
          els.symbolSearch.focus();
        }
      } else if (event.key === "Escape") {
        setExportMenuOpen(false);
        hideInfoTooltip();
        if (els.symbolSearch && document.activeElement === els.symbolSearch) {
          els.symbolSearch.value = "";
          state.searchQuery = "";
          els.symbolSearch.setAttribute("readonly", "readonly");
          renderSymbolTree();
          applyGraphHighlights();
          els.symbolSearch.blur();
        } else if (!isEditable) {
          clearSelection(false);
        } else {
          closeProofPopover();
        }
      }
    });
  }

  async function bootstrap() {
    initSvgCanvas();
    bindEvents();
    bindInfoBadges();

    const initial = readInitialUrlState();
    state.hideTests = initial.hideTests;
    state.clusterMode = initial.cluster;
    if (els.symbolSearch) {
      els.symbolSearch.value = "";
      els.symbolSearch.setAttribute("readonly", "readonly");
    }
    state.searchQuery = "";
    if (els.hideTestsToggle) els.hideTestsToggle.checked = state.hideTests;
    if (els.clusterToggle) els.clusterToggle.checked = state.clusterMode;
    activateDrawerTab(initial.tab, false);

    try {
      const swap = parseUrlSwapLocation();
      await Promise.all([loadStatus(), loadRagStatus()]);
      const showcaseItems = state.publicMode ? await loadShowcaseList() : [];

      if (swap) {
        if (els.repoInput) els.repoInput.value = swap.url;
        await runIndexOrPr(swap.url, { preserveQuery: true });
      } else if (initial.repo) {
        if (els.repoInput) els.repoInput.value = initial.repo;
        await runIndexOrPr(initial.repo, { preserveQuery: true });
      } else {
        await Promise.all([
          loadGraph({ applyAutoGuard: true, respectInitialHideTests: initial.hideTests }),
          loadHealth(),
        ]);
        if (state.publicMode && state.rawNodes.length === 0 && showcaseItems.length > 0) {
          const firstWarm = showcaseItems.find((item) => item.warm && item.snapshot_id);
          if (firstWarm) {
            await loadShowcaseRepo(firstWarm, { preserveQuery: true });
          }
        } else if (state.lastAutoGuardNotice) {
          showToast(state.lastAutoGuardNotice, false, 5200);
        }
      }

      if (initial.node && state.nodesById.has(initial.node)) {
        await selectNode(initial.node, {
          panTo: true,
          switchToInspector: initial.tab === "inspector",
          keepPath: Boolean(initial.target),
        });
      }
      if (initial.node && initial.target && state.nodesById.has(initial.target)) {
        await runPathTrace(initial.node, initial.target);
      }
    } catch (err) {
      showToast(err.message || "Failed to initialize SymRay.", true);
    }
  }

  document.addEventListener("DOMContentLoaded", bootstrap);
})();
