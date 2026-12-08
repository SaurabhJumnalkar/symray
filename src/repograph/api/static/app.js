/* RepoGraph Interactive Web UI — Phase 4 (GitHub Ingestion, Caching, URL-Swap & PR Impact) */

(function () {
  "use strict";

  const THEME_STORAGE_KEY = "repograph_theme";
  const WARMUP_TICKS = 120;

  const state = {
    publicMode: false,
    meta: { repo_name: "", source_url: "", ref: "", commit_sha: "", subdir: "", indexed_at: "" },
    rawNodes: [],
    rawEdges: [],
    rawClusters: [],
    nodesById: new Map(),
    edgesById: new Map(),
    health: null,

    nodeFilters: new Set(["file", "class", "function"]),
    edgeFilters: new Set(["calls", "imports", "contains"]),
    hideTests: false,
    clusterMode: false,
    expandedFolders: new Set(),
    collapsedTreeFolders: new Set(),
    searchQuery: "",
    activeTab: "inspector",

    selectedNodeId: null,
    impactNodeIds: new Set(),
    impactEdgeIds: new Set(),
    prResult: null,
    prChangedNodeIds: new Set(),
    prBlastNodeIds: new Set(),
    pathNodeIds: new Set(),
    pathEdgeIds: new Set(),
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

    impactAbort: null,
    proofAbort: null,
    toastTimer: null,
  };

  const els = {
    root: document.documentElement,
    themeToggle: document.getElementById("theme-toggle"),
    leftSidebar: document.getElementById("left-sidebar"),
    toggleLeftSidebar: document.getElementById("toggle-left-sidebar"),
    rightDrawer: document.getElementById("right-drawer"),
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
    nodeCount: document.getElementById("status-node-count"),
    edgeCount: document.getElementById("status-edge-count"),

    exportMenuBtn: document.getElementById("export-menu-btn"),
    exportDropdown: document.getElementById("export-dropdown"),
    exportSvgBtn: document.getElementById("export-svg-btn"),
    exportMmdBtn: document.getElementById("export-mmd-btn"),
    copyShareBtn: document.getElementById("copy-share-btn"),
    purgeCacheWrap: document.getElementById("purge-cache-wrap"),
    purgeCacheBtn: document.getElementById("purge-cache-btn"),

    symbolSearch: document.getElementById("symbol-search"),
    nodeFilterBtns: Array.from(document.querySelectorAll("[data-filter-node]")),
    edgeFilterBtns: Array.from(document.querySelectorAll("[data-filter-edge]")),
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
    clearPrImpactBtn: document.getElementById("clear-pr-impact-btn"),
    prImpactSummary: document.getElementById("pr-impact-summary"),
    prChangedList: document.getElementById("pr-changed-list"),
    prBlastList: document.getElementById("pr-blast-list"),
    prTestsList: document.getElementById("pr-tests-list"),
    inspectorCard: document.getElementById("inspector-symbol-card"),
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
    ragForm: document.getElementById("rag-form"),
    ragInput: document.getElementById("rag-input"),
    ragMessages: document.getElementById("rag-messages"),
    infoTooltip: document.getElementById("info-tooltip"),
  };

  const FEATURE_INFO = {
    analyze: {
      title: "Repository Analyzer",
      what: "Indexes local Python directories or public GitHub URLs (repo, tree/branch/subdir, or pull requests) into a dependency graph.",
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
      what: "Maps changed Python files in a Pull Request to symbols and computes aggregated upstream callers and impacted tests.",
      how: "Paste a GitHub /pull/<id> URL above or open /owner/repo/pull/<id> to inspect PR risk.",
      example: "https://github.com/owner/repo/pull/42",
    },
    export: {
      title: "Export & Share",
      what: "Exports the active graph view as vector SVG, Mermaid text, or a deep-linked URL.",
      how: "Open Export and choose SVG, Mermaid (.mmd), or Copy share link.",
      example: "sample_repo-local.svg",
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
      what: "Answers architecture questions grounded in bounded k-hop subgraphs and citations.",
      how: "Type a question below or configure BYOK settings (activates in Phase 5).",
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

  function showToast(message, isError = false) {
    if (!els.statusToast) return;
    els.statusToast.textContent = message;
    els.statusToast.classList.toggle("is-error", Boolean(isError));
    els.statusToast.hidden = false;
    if (state.toastTimer) {
      clearTimeout(state.toastTimer);
    }
    state.toastTimer = window.setTimeout(() => {
      els.statusToast.hidden = true;
    }, isError ? 4500 : 2400);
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

  function getExportPrefix() {
    const rawName = (state.meta && state.meta.repo_name ? state.meta.repo_name : "repograph").trim();
    const safeName = rawName.replace(/[^a-zA-Z0-9._-]+/g, "-") || "repograph";
    const sha = (state.meta && state.meta.commit_sha ? state.meta.commit_sha : "").trim();
    const refTag = sha ? sha.slice(0, 7) : "local";
    return `${safeName}-${refTag}`;
  }

  function updateUrlState() {
    const params = new URLSearchParams();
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

  function setLeftSidebarOpen(isOpen) {
    if (!els.leftSidebar || !els.toggleLeftSidebar) return;
    els.leftSidebar.classList.toggle("is-collapsed", !isOpen);
    els.toggleLeftSidebar.setAttribute("aria-expanded", String(isOpen));
  }

  function setRightDrawerOpen(isOpen) {
    if (!els.rightDrawer || !els.toggleRightDrawer) return;
    els.rightDrawer.classList.toggle("is-collapsed", !isOpen);
    els.toggleRightDrawer.setAttribute("aria-expanded", String(isOpen));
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
    const res = await fetch("/api/status", { headers: { Accept: "application/json" } });
    if (!res.ok) return;
    const data = await res.json();

    state.publicMode = Boolean(data.public_mode);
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
  }

  async function loadGraph() {
    const params = new URLSearchParams();
    params.set("hide_tests", String(state.hideTests));
    params.set("cluster", String(state.clusterMode));

    const res = await fetch(`/api/graph?${params.toString()}`, {
      headers: { Accept: "application/json" },
    });
    if (!res.ok) {
      throw new Error(`Failed to load graph (${res.status})`);
    }
    const data = await res.json();

    state.meta = data.meta || state.meta;
    state.rawNodes = data.nodes || [];
    state.rawEdges = data.edges || [];
    state.rawClusters = data.clusters || [];
    state.nodesById = new Map(state.rawNodes.map((n) => [n.id, n]));
    state.edgesById = new Map(state.rawEdges.map((e) => [e.id, e]));

    populatePathSelects();
    if (els.symbolSearch && els.symbolSearch.hasAttribute("readonly")) {
      els.symbolSearch.value = "";
      state.searchQuery = "";
    }
    renderSymbolTree();
    rebuildAndRenderGraph(true);
  }

  async function loadHealth() {
    const threshold = Math.max(1, Number.parseInt(els.complexityThresholdInput?.value || "10", 10) || 10);
    const res = await fetch(`/api/health?complexity_threshold=${threshold}`, {
      headers: { Accept: "application/json" },
    });
    if (!res.ok) return;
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
        `<span class="pr-stat-chip">${changedFilesCount} .py files</span>` +
        `<span class="pr-stat-chip is-blast">${blastCount} impacted</span>` +
        `<span class="pr-stat-chip">${testsCount} tests</span>` +
        `<span class="pr-stat-chip">${cyclesCount} cycles</span>` +
        `</div>`;
    }

    if (els.prChangedList) {
      els.prChangedList.innerHTML = "";
      const changed = result.changed_symbols || [];
      if (changed.length === 0) {
        els.prChangedList.innerHTML = '<p class="muted-note">No changed Python symbols matched in graph.</p>';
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
        state.savedPositions.clear();
        state.expandedFolders.clear();
        replaceBrowserPath(swapPathFromMeta(payload.repo_meta, payload.pr_meta), preserveQuery);
        await Promise.all([loadStatus(), loadGraph(), loadHealth()]);
        renderPrImpact(payload);
        applyGraphHighlights();
        if (!preserveQuery) {
          setRightDrawerOpen(true);
          activateDrawerTab("inspector", false);
        }
        const cacheTag = payload.cached ? " (cached)" : "";
        showToast(
          `PR #${payload.pr_meta?.number}: ${payload.blast_radius?.length || 0} impacted symbols${cacheTag}.`
        );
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
      state.savedPositions.clear();
      state.expandedFolders.clear();
      replaceBrowserPath(swapPathFromMeta(payload.repo_meta, null), preserveQuery);
      await Promise.all([loadStatus(), loadGraph(), loadHealth()]);
      const cacheTag = payload.cached ? " (cached)" : "";
      showToast(
        `Indexed ${payload.repo_meta?.repo_name || "repository"} (${payload.node_count} nodes)${cacheTag}.`
      );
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
      if (!state.nodeFilters.has(n.kind)) return false;
      if (!q) return true;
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

        if (node.kind === "function" && node.complexity > 1) {
          const cc = document.createElement("span");
          cc.className = "tree-item-cc mono tabular";
          cc.textContent = `${node.complexity}`;
          cc.title = `Cyclomatic complexity: ${node.complexity}`;
          itemBtn.appendChild(cc);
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
    buildArrowMarker(defs, "arrow-dim", "var(--border)");

    const viewport = svg.append("g").attr("class", "graph-viewport");
    viewport.append("g").attr("class", "edges-layer");
    viewport.append("g").attr("class", "nodes-layer");

    const zoom = d3
      .zoom()
      .scaleExtent([0.15, 3.5])
      .on("zoom", (event) => {
        viewport.attr("transform", event.transform);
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
    const baseNodes = state.rawNodes.filter((n) => state.nodeFilters.has(n.kind));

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
      state.simulation.stop();
      state.simulation = null;
    }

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
        const angle = (2 * Math.PI * idx) / total;
        n.x = cx + seedRadius * Math.cos(angle);
        n.y = cy + seedRadius * Math.sin(angle);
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

    // Deterministic synchronous warm-up so nodes are never stacked on initial paint
    simulation.stop();
    for (let i = 0; i < WARMUP_TICKS; i += 1) {
      simulation.tick();
    }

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
      simulation.alpha(0.08).restart();
    }

    applyGraphHighlights();
    if (shouldFitView) {
      fitView(false);
    }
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
      state.svgSelection.transition().duration(240).call(state.zoomBehavior.transform, transform);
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

    state.svgSelection.transition().duration(260).call(state.zoomBehavior.transform, next);
  }

  /* ------------------------------------------------------------------------
     Visual Highlighting (Selection, Blast Radius, Path Trace, Cycles, Search)
     ------------------------------------------------------------------------ */

  function applyGraphHighlights() {
    if (!state.viewportGroup) return;

    const hasPath = state.pathNodeIds.size > 0;
    const hasCycle = state.cycleFileSet.size > 0;
    const hasSelection = Boolean(state.selectedNodeId);
    const q = state.searchQuery.trim().toLowerCase();
    const hasSearch = q.length > 0 && !hasPath && !hasCycle && !hasSelection;
    const hasPrFocus =
      !hasPath &&
      !hasCycle &&
      !hasSelection &&
      !hasSearch &&
      (state.prChangedNodeIds.size > 0 || state.prBlastNodeIds.size > 0);
    const hasActiveFocus = hasPath || hasCycle || hasSelection || hasSearch || hasPrFocus;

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
      const isSearchMatch =
        hasSearch &&
        (String(d.name || "").toLowerCase().includes(q) ||
          String(d.file_path || "").toLowerCase().includes(q) ||
          String(d.id || "").toLowerCase().includes(q));

      const highlighted =
        isSelected || isPrChanged || isBlast || isDirectNeighbor || isPath || isSearchMatch;
      el.classed("is-selected", isSelected)
        .classed("is-pr-changed", isPrChanged)
        .classed("is-blast", isBlast && !isSelected && !isPrChanged)
        .classed("is-path", isPath)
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

      const isDirectEdge =
        !d.isClusterEdge &&
        hasSelection &&
        (srcId === state.selectedNodeId || tgtId === state.selectedNodeId);

      const highlighted = isPathEdge || isCycleEdge || isBlastEdge || isDirectEdge;
      el.classed("is-path", isPathEdge)
        .classed("is-blast", (isCycleEdge || isBlastEdge) && !isPathEdge)
        .classed("is-connected", isDirectEdge && !isBlastEdge && !isPathEdge)
        .classed("is-dimmed", hasActiveFocus && !highlighted);

      if (isPathEdge) {
        el.attr("marker-end", "url(#arrow-path)");
      } else if (isCycleEdge || isBlastEdge) {
        el.attr("marker-end", "url(#arrow-blast)");
      } else if (hasActiveFocus && !highlighted) {
        el.attr("marker-end", "url(#arrow-dim)");
      } else {
        el.attr("marker-end", "url(#arrow-default)");
      }
    });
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
      const res = await fetch(`/api/edge/${edge.id}/proof`, {
        headers: { Accept: "application/json" },
        signal: state.proofAbort.signal,
      });
      if (!res.ok) {
        showToast(`Could not load proof for edge #${edge.id}`, true);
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

    state.selectedNodeId = symbolId;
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
    syncTreeSelectionHighlight();
    applyGraphHighlights();
    updateUrlState();

    if (panTo) {
      if (state.clusterMode) {
        const folder = folderOf(node.file_path);
        if (!state.expandedFolders.has(folder)) {
          state.expandedFolders.add(folder);
          rebuildAndRenderGraph(false);
        }
      }
      panToNode(symbolId);
    }

    if (state.impactAbort) state.impactAbort.abort();
    state.impactAbort = new AbortController();

    try {
      const encodedId = encodePathSegments(symbolId);
      const res = await fetch(`/api/impact/${encodedId}`, {
        headers: { Accept: "application/json" },
        signal: state.impactAbort.signal,
      });
      if (!res.ok) {
        state.impactNodeIds.clear();
        renderImpactLists([], [], {});
        applyGraphHighlights();
        showToast(`Could not load blast radius (${res.status}).`, true);
        return;
      }
      const impact = await res.json();
      state.impactNodeIds = new Set((impact.affected_nodes || []).map((n) => n.id));
      renderImpactLists(impact.affected_nodes || [], impact.affected_tests || [], impact.depth_map || {});
      applyGraphHighlights();
    } catch (err) {
      if (err.name !== "AbortError") {
        state.impactNodeIds.clear();
        applyGraphHighlights();
      }
    }
  }

  function renderSymbolCard(node) {
    if (!els.inspectorCard) return;
    els.inspectorCard.innerHTML = "";

    const head = document.createElement("div");
    head.className = "symbol-card-head";

    const badge = document.createElement("span");
    badge.className = "kind-badge";
    badge.dataset.kind = node.is_test ? "test" : node.kind;
    badge.textContent = node.is_test ? `test ${node.kind}` : node.kind;

    const ccPill = document.createElement("span");
    ccPill.className = "metric-pill mono tabular";
    ccPill.textContent = `CC ${node.complexity}`;

    head.appendChild(badge);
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

    if (node.docstring) {
      const doc = document.createElement("p");
      doc.className = "symbol-card-doc";
      doc.textContent = node.docstring;
      els.inspectorCard.appendChild(doc);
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
    const res = await fetch(`/api/path?${params.toString()}`, {
      headers: { Accept: "application/json" },
    });
    if (!res.ok) {
      showToast("Failed to trace dependency path.", true);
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
    if (state.clusterMode) {
      (trace.node_ids || []).forEach((id) => {
        const n = state.nodesById.get(id);
        if (n) state.expandedFolders.add(folderOf(n.file_path));
      });
      rebuildAndRenderGraph(false);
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
        step.addEventListener("click", () => panToNode(nid));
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
    applyGraphHighlights();
    updateUrlState();
  }

  function clearSelection(shouldFit = false) {
    if (state.impactAbort) state.impactAbort.abort();

    state.selectedNodeId = null;
    state.impactNodeIds.clear();
    state.pathNodeIds.clear();
    state.pathEdgeIds.clear();
    state.cycleFileSet.clear();
    state.pathFromId = "";
    state.pathToId = "";

    closeProofPopover();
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
    applyGraphHighlights();
    updateUrlState();
    if (shouldFit) fitView(true);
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
            if (state.clusterMode) {
              cycle.files.forEach((fp) => state.expandedFolders.add(folderOf(fp)));
              rebuildAndRenderGraph(false);
            }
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
          tr.innerHTML =
            `<td class="mono">${escapeHtml(fn.id)}</td>` +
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
          tr.innerHTML =
            `<td class="mono">${escapeHtml(sym.id)}</td>` +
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
     Exports: Crisp SVG, Mermaid (.mmd), Copy Share Link
     ------------------------------------------------------------------------ */

  function triggerDownload(filename, content, mimeType) {
    const blob = new Blob([content], { type: mimeType });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function exportSvg() {
    if (!els.graphSvg || !state.viewportGroup || state.visibleNodes.length === 0) {
      showToast("No visible graph to export.", true);
      return;
    }

    const bbox = state.viewportGroup.node().getBBox();
    if (!bbox || bbox.width <= 0 || bbox.height <= 0) {
      showToast("Graph layout has no bounds to export.", true);
      return;
    }

    const pad = 36;
    const vbX = Math.floor(bbox.x - pad);
    const vbY = Math.floor(bbox.y - pad);
    const vbW = Math.ceil(bbox.width + pad * 2);
    const vbH = Math.ceil(bbox.height + pad * 2);

    const canvasBg = cssVar("--canvas-bg", "#FFFFFF");
    const textPrimary = cssVar("--text-primary", "#18181B");
    const edgeResting = cssVar("--edge-resting", "#94A3B8");
    const borderMuted = cssVar("--border", "#E5E7EB");
    const surfaceBg = cssVar("--surface-bg", "#FFFFFF");
    const colorFile = cssVar("--node-file", "#4F46E5");
    const colorBlast = cssVar("--color-blast", "#E11D48");
    const colorPath = cssVar("--color-path", "#7C3AED");

    const markerColorMap = {
      "arrow-default": edgeResting,
      "arrow-blast": colorBlast,
      "arrow-path": colorPath,
      "arrow-dim": borderMuted,
    };

    const clone = els.graphSvg.cloneNode(true);
    clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    clone.setAttribute("viewBox", `${vbX} ${vbY} ${vbW} ${vbH}`);
    clone.setAttribute("width", String(vbW));
    clone.setAttribute("height", String(vbH));
    clone.removeAttribute("class");

    // Resolve marker arrow colors explicitly inside <defs>
    clone.querySelectorAll("marker").forEach((marker) => {
      const resolved = markerColorMap[marker.id] || edgeResting;
      marker.querySelectorAll("path").forEach((p) => {
        p.setAttribute("fill", resolved);
      });
    });

    // Strip hit-target paths and reset zoom transform so exported viewBox frames everything cleanly
    clone.querySelectorAll(".graph-edge-hit").forEach((el) => el.remove());
    const cloneViewport = clone.querySelector(".graph-viewport");
    if (cloneViewport) cloneViewport.removeAttribute("transform");

    // Inline computed strokes, fills, opacities, and fonts
    clone.querySelectorAll(".graph-edge").forEach((edgeEl) => {
      const isPath = edgeEl.classList.contains("is-path");
      const isBlast = edgeEl.classList.contains("is-blast");
      const isDim = edgeEl.classList.contains("is-dimmed");
      edgeEl.setAttribute("fill", "none");
      edgeEl.setAttribute("stroke", isPath ? colorPath : isBlast ? colorBlast : edgeResting);
      edgeEl.setAttribute("stroke-width", isPath ? "2.5" : isBlast ? "2" : "1.5");
      if (edgeEl.getAttribute("data-kind") === "imports" && !isPath && !isBlast) {
        edgeEl.setAttribute("stroke-dasharray", "4 3");
      }
      if (isDim) {
        edgeEl.setAttribute("opacity", "0.14");
      } else if (edgeEl.getAttribute("data-kind") === "contains") {
        edgeEl.setAttribute("opacity", "0.6");
      }
    });

    clone.querySelectorAll(".graph-node").forEach((nodeEl) => {
      if (nodeEl.classList.contains("is-dimmed")) {
        nodeEl.setAttribute("opacity", "0.14");
      }
      const isSelected = nodeEl.classList.contains("is-selected");
      const isBlast = nodeEl.classList.contains("is-blast");
      const isPath = nodeEl.classList.contains("is-path");

      nodeEl.querySelectorAll("circle").forEach((circle) => {
        const stroke = isPath ? colorPath : isBlast ? colorBlast : isSelected ? textPrimary : canvasBg;
        circle.setAttribute("stroke", stroke);
        circle.setAttribute("stroke-width", isSelected || isBlast || isPath ? "2.5" : "1.75");
      });
      nodeEl.querySelectorAll("rect").forEach((rect) => {
        rect.setAttribute("fill", surfaceBg);
        rect.setAttribute("stroke", colorFile);
        rect.setAttribute("stroke-width", "1.5");
        rect.setAttribute("stroke-dasharray", "4 2");
      });
      nodeEl.querySelectorAll("text").forEach((txt) => {
        txt.setAttribute("fill", textPrimary);
        txt.setAttribute("stroke", canvasBg);
        txt.setAttribute("stroke-width", "3");
        txt.setAttribute("paint-order", "stroke");
        txt.setAttribute("stroke-linejoin", "round");
        txt.setAttribute("font-family", "Inter, -apple-system, sans-serif");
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
    triggerDownload(`${getExportPrefix()}.svg`, svgText, "image/svg+xml;charset=utf-8");
    setExportMenuOpen(false);
    showToast("Downloaded SVG export.");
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
    const url = window.location.href;
    try {
      await navigator.clipboard.writeText(url);
      showToast("Share link copied to clipboard.");
    } catch (_err) {
      const tmp = document.createElement("input");
      tmp.value = url;
      document.body.appendChild(tmp);
      tmp.select();
      document.execCommand("copy");
      tmp.remove();
      showToast("Share link copied to clipboard.");
    }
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
        loadGraph().catch((err) => showToast(err.message, true));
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
    if (els.exportMmdBtn) els.exportMmdBtn.addEventListener("click", exportMermaid);
    if (els.copyShareBtn) els.copyShareBtn.addEventListener("click", copyShareLink);
    if (els.purgeCacheBtn) els.purgeCacheBtn.addEventListener("click", handlePurgeCache);
    if (els.clearPrImpactBtn) {
      els.clearPrImpactBtn.addEventListener("click", () => clearPrImpact(true));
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
        const q = (els.ragInput?.value || "").trim();
        if (!q || !els.ragMessages) return;

        const userMsg = document.createElement("div");
        userMsg.className = "rag-msg rag-msg-user";
        userMsg.textContent = q;
        els.ragMessages.appendChild(userMsg);

        const botMsg = document.createElement("div");
        botMsg.className = "rag-msg rag-msg-assistant";
        botMsg.textContent = "Ask GraphRAG Q&A with file:line citations will be enabled in Phase 5.";
        els.ragMessages.appendChild(botMsg);

        els.ragInput.value = "";
        els.ragMessages.scrollTop = els.ragMessages.scrollHeight;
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
      if (swap) {
        if (els.repoInput) els.repoInput.value = swap.url;
        await loadStatus();
        await runIndexOrPr(swap.url, { preserveQuery: true });
      } else {
        await Promise.all([loadStatus(), loadGraph(), loadHealth()]);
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
      showToast(err.message || "Failed to initialize RepoGraph.", true);
    }
  }

  document.addEventListener("DOMContentLoaded", bootstrap);
})();
