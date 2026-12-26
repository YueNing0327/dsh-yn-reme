// Workspace-centred settings card (Stage 2B). Talks only to the five
// stenoWorkspaces/* RPCs; configForms decides visibility and writability.
// The embedder copies this function into client.js, where the panel's
// internalValue pattern also protects labels and paths in the settings slot.
/* global internalValue */
export function registerSpaceSettings(ctx, React) {
  const namespace = "steno-memory";
  const forms = ctx.configForms;
  if (!forms?.whileServed) return;
  const scope = forms.get(namespace);
  const h = React.createElement;
  const DEFAULT_ID = "default";
  const STYLE_ID = "steno-ws-styles";
  const NONE = () => {};

  const AUTO_STATE = {
    running: { label: "运行中", tone: "ok" },
    model_unconfigured: { label: "模型未配置", tone: "warn" },
    delivery_failed: { label: "投递失败", tone: "bad" },
    paused_by_switch: { label: "因关闭独立库暂停", tone: "muted" },
    disabled: { label: "已关闭", tone: "muted" },
  };
  const SPACE_STATUS = {
    ready: { label: "可用", tone: "ok" },
    starting: { label: "正在启动", tone: "warn" },
    offline: { label: "服务离线", tone: "bad" },
    invalid_config: { label: "配置无效", tone: "bad" },
    paused: { label: "独立库已关闭", tone: "muted" },
  };
  const ERROR_TEXT = {
    INVALID_REQUEST: "请求内容不完整，请刷新后再试。",
    INVALID_WORKSPACE: "工作区目录无效或已不存在，已拦截本次切换。",
    OFFLINE: "记忆服务离线，已拦截切换。原绑定和待处理轮次会保留，请恢复服务后刷新。",
    UNKNOWN_WORKSPACE: "宿主没有登记这个工作区。请先在宿主中打开它，再回来开启。",
    DUPLICATE_WORKSPACE: "这个工作区与已有的独立记忆绑定冲突，已拦截本次切换。",
    INVALID_SPACE: "这个记忆库的配置已损坏，已单独隔离，其他库不受影响。",
    DUPLICATE_PORT: "这个记忆库的本机服务与其他库冲突，已单独隔离。",
    DUPLICATE_CREDENTIALS: "这个记忆库与其他库复用了凭据，已单独隔离。",
    CONFLICTING_PATHS: "这个记忆库的存储位置与其他库冲突，已单独隔离。",
    CONFLICTING_SPACE: "这个记忆库与其他工作区的身份冲突，已单独隔离。",
    UNKNOWN_SPACE: "记忆库已发生变化，已重新读取最新状态。",
    QUEUE_UNAVAILABLE: "这个记忆库的写入队列暂时无法安全打开，不会改写到其他库。",
    NO_DEFAULT: "当前是旧版全外接布局，没有默认记忆库，这个工作区暂不能单独切换。",
    SHARED_BINDING: "旧配置中多个目录共用同一个记忆库，这个工作区暂不能单独切换。",
    STALE_REVISION: "设置刚在其他窗口被修改，已为你载入最新状态。请确认后再操作。",
    SESSION_UNAVAILABLE: "会话归属暂不可用。",
    FORBIDDEN: "当前没有修改这项设置的权限。",
    UNAVAILABLE: "记忆服务暂不可用，原状态已保留，请稍后刷新确认。",
    SAVE_FAILED: "保存没有完成，原状态已保留，请刷新确认。",
    RPC_UNAVAILABLE: "暂时连不上宿主的记忆服务，请稍后刷新确认。",
  };

  function errorText(code) {
    const key = String(code || "");
    if (Object.hasOwn(ERROR_TEXT, key)) return ERROR_TEXT[key];
    if (key.includes("/")) return ERROR_TEXT.RPC_UNAVAILABLE;
    return "操作没有完成，请刷新后确认当前状态。";
  }

  function service(name) {
    try { return typeof ctx.get === "function" ? ctx.get(name) : undefined; } catch { return undefined; }
  }

  function failure(code) {
    const error = new Error(String(code || "UNAVAILABLE"));
    error.code = String(code || "UNAVAILABLE");
    return error;
  }

  function codeOf(cause) {
    return cause && typeof cause.code === "string" && cause.code ? cause.code : "RPC_UNAVAILABLE";
  }

  function isAbort(cause) {
    return Boolean(cause) && (cause.name === "AbortError" || cause.code === "ABORT_ERR");
  }

  // Every settings RPC is unwrapped by parameter name: {args:{input:{...}}}.
  async function call(endpoint, input, signal) {
    const rpc = service("connection")?.rpc;
    if (!rpc || typeof rpc.call !== "function") throw failure("RPC_UNAVAILABLE");
    const result = await rpc.call("/api", endpoint, { args: { input } }, signal);
    if (!result || result.ok !== true) throw failure(result?.error?.code || "RPC_UNAVAILABLE");
    const value = result.value;
    if (!value || typeof value !== "object") throw failure("RPC_UNAVAILABLE");
    if (value.ok !== true) throw failure(value.error?.code || "UNAVAILABLE");
    return value;
  }

  // Legacy names may default to raw ids. A malformed row can even contain
  // service configuration pasted into the display name or workspace path.
  function displayText(value) {
    const text = typeof value === "string" ? value.trim() : "";
    return internalValue.test(text) ? "" : text;
  }

  function spaceLabel(space) {
    if (!space) return "未知记忆库";
    if (space.id === DEFAULT_ID) return "默认记忆库";
    const name = displayText(space.name);
    return name && name !== space.id ? name : "未命名记忆库";
  }

  function workspaceLabel(row) {
    const name = displayText(row?.name);
    if (name && name !== row.independentSpaceId && name !== row.workspaceId) return name;
    const dir = displayText(row?.directory).replace(/[\\/]+$/, "");
    return dir.split(/[\\/]/).pop() || "未命名工作区";
  }

  function hasRevision(value) {
    return (typeof value === "string" && value !== "") || typeof value === "number";
  }

  function clock(ms) {
    const at = new Date(ms);
    return String(at.getHours()).padStart(2, "0") + ":" + String(at.getMinutes()).padStart(2, "0");
  }

  function normalizeView(value) {
    const list = items => (Array.isArray(items) ? items.filter(item => item && typeof item === "object") : []);
    return {
      revision: value.revision,
      currentWorkspaceKey: value.currentWorkspaceKey ?? null,
      workspaces: list(value.workspaces),
      spaces: list(value.spaces).filter(space => typeof space.id === "string" && space.id),
      activeSessionSpace: value.activeSessionSpace && typeof value.activeSessionSpace === "object" ? value.activeSessionSpace : null,
      sessionError: value.sessionError || null,
    };
  }

  function issueCount(view) {
    let count = 0;
    for (const row of view.workspaces) if (row.validationError || row.switchError) count += 1;
    for (const space of view.spaces) {
      if (space.validationError || space.spaceStatus === "offline" || space.spaceStatus === "invalid_config" ||
          space.autoMemoryState === "delivery_failed" || space.autoMemoryState === "model_unconfigured") count += 1;
    }
    return count;
  }

  /* ----------------------------------------------------------- host state */

  function mainSessionOf(snapshot) {
    const byId = snapshot && typeof snapshot.byId === "object" && snapshot.byId ? snapshot.byId : {};
    const row = Object.values(byId).find(item => (item?.retainedBy?.mainView ?? 0) > 0);
    return typeof row?.id === "string" ? row.id : "";
  }

  function workspaceSignature(snapshot) {
    const items = snapshot?.items;
    if (!items || typeof items !== "object") return "";
    const list = Array.isArray(items) ? items : Object.values(items);
    return list.length + "#" + list.map(item => (item && typeof item === "object"
      ? [item.workspaceId, item.id, item.title, item.name, item.directory, item.path].map(part => (part == null ? "" : String(part))).join("\u0001")
      : String(item))).join("\u0002");
  }

  // Derive a primitive inside getSnapshot so React never sees a fresh object.
  function useExternal(list, read) {
    const subscribe = React.useCallback(listener => {
      if (!list || typeof list.subscribe !== "function") return NONE;
      const off = list.subscribe(listener);
      return typeof off === "function" ? off : NONE;
    }, [list]);
    const get = React.useCallback(
      () => read(list && typeof list.getSnapshot === "function" ? list.getSnapshot() : null),
      [list, read],
    );
    return React.useSyncExternalStore(subscribe, get, get);
  }

  // Keep the receiver: scope.subscribe / scope.getSnapshot are methods.
  const configSubscribe = listener => {
    if (!scope || typeof scope.subscribe !== "function") return NONE;
    const off = scope.subscribe(listener);
    return typeof off === "function" ? off : NONE;
  };
  const configSnapshot = () => (scope && typeof scope.getSnapshot === "function" ? scope.getSnapshot() : null);

  // Desktop can mount both slot views together. Share their snapshot and
  // request lifetime per renderer, never across windows or plugin reloads.
  const listeners = new Set();
  const empty = { status: "loading", view: null, error: "", refreshing: true, probing: false, probedAt: 0 };
  let overview = empty;
  let sequence = 0;
  let controller = null;
  const snapshot = () => overview;
  const onFocus = () => { void loadOverview(false); };

  function subscribeOverview(listener) {
    listeners.add(listener);
    if (listeners.size === 1 && typeof window !== "undefined") window.addEventListener?.("focus", onFocus);
    return () => {
      listeners.delete(listener);
      if (listeners.size) return;
      if (typeof window !== "undefined") window.removeEventListener?.("focus", onFocus);
      sequence++;
      controller?.abort();
      controller = null;
      overview = empty;
    };
  }

  function publish(next) {
    overview = next;
    for (const listener of listeners) listener();
  }

  async function loadOverview(probe) {
    if (!listeners.size) return;
    // A write may finish after navigation. Refresh the host selection now,
    // not the session from the original click.
    const sessionId = mainSessionOf(service("sessions")?.list?.getSnapshot?.());
    const signature = workspaceSignature(service("workspaces")?.list?.getSnapshot?.());
    const seq = ++sequence;
    controller?.abort();
    controller = typeof AbortController === "function" ? new AbortController() : null;
    const previous = overview.sessionId === sessionId && overview.signature === signature ? overview : empty;
    publish({ ...previous, sessionId, signature, refreshing: true, probing: Boolean(probe) });
    const input = sessionId ? { sessionId } : {};
    if (probe) input.probe = true;
    try {
      const value = await call("stenoWorkspaces/overview", input, controller?.signal);
      if (seq !== sequence) return;
      publish({
        sessionId, signature, status: "ready", view: normalizeView(value), error: "", refreshing: false, probing: false,
        probedAt: probe ? Date.now() : previous.probedAt,
      });
    } catch (cause) {
      if (seq !== sequence) return;
      publish({ ...overview, status: previous.view ? "ready" : "error", error: codeOf(cause), refreshing: false, probing: false });
    }
  }

  function useOverview(sessionId, signature) {
    const state = React.useSyncExternalStore(subscribeOverview, snapshot, snapshot);
    React.useEffect(() => {
      if (overview.sessionId !== sessionId || overview.signature !== signature) void loadOverview(false);
    }, [sessionId, signature]);
    return state.sessionId === sessionId && state.signature === signature ? state : empty;
  }

  /* ---------------------------------------------------------------- icons */

  function svg(className, ...children) {
    return h("svg", {
      className, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 1.6,
      strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": "true", focusable: "false",
    }, ...children);
  }
  const folderIcon = () => svg("steno-ws-icon",
    h("path", { d: "M2.5 7.5v-2A1.5 1.5 0 0 1 4 4h5l2.6 2.7H20A1.5 1.5 0 0 1 21.5 8v10a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 18Z" }),
    h("path", { d: "M2.5 10h19" }));
  const storeIcon = () => svg("steno-ws-icon",
    h("ellipse", { cx: 12, cy: 5.8, rx: 7.5, ry: 2.8 }),
    h("path", { d: "M4.5 5.8v12.4c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8V5.8" }),
    h("path", { d: "M4.5 12c0 1.5 3.4 2.8 7.5 2.8s7.5-1.3 7.5-2.8" }));
  const chevron = () => svg("steno-ws-chev", h("path", { d: "M9 6l6 6-6 6" }));
  const checkIcon = () => svg("steno-ws-mark", h("path", { d: "M5 12.5l4.2 4.2L19 7" }));
  const infoIcon = () => svg("steno-ws-mark", h("circle", { cx: 12, cy: 12, r: 9 }), h("path", { d: "M12 11v5M12 7.6v.2" }));

  /* --------------------------------------------------------------- styles */

  const CSS = [
    ".steno-ws,.steno-ws-summary{--steno-base:var(--dsw-alias-bg-base,#ffffff);--steno-layer:var(--dsw-alias-bg-layer-1,#faf9f6);--steno-layer-2:var(--dsw-alias-bg-layer-2,#f1efe9);--steno-line:var(--dsw-alias-border-l2,rgba(60,52,44,.16));--steno-fg:var(--dsw-alias-label-primary,#24231f);--steno-fg-2:var(--dsw-alias-label-secondary,rgba(36,35,31,.62));--steno-accent:var(--dsw-alias-brand-primary,var(--dmp-accent,#a44a26));--steno-ok:var(--dsw-alias-state-success-primary,var(--dmp-ok,#2c7a50));--steno-warn:var(--dsw-alias-state-warn-primary,var(--dmp-warn,#8a6118));--steno-bad:var(--dsw-alias-state-error-primary,var(--dmp-bad,#a63a2e));--steno-soft:color-mix(in srgb,var(--steno-fg) 5%,transparent);--steno-mono:var(--dsh-font-family-code-default,ui-monospace,Menlo,Consolas,monospace)}",
    "body[data-ds-dark-theme] .steno-ws,body[data-ds-dark-theme] .steno-ws-summary{--steno-base:var(--dsw-alias-bg-base,#1a1917);--steno-layer:var(--dsw-alias-bg-layer-1,#1f1e1b);--steno-layer-2:var(--dsw-alias-bg-layer-2,#28261f);--steno-line:var(--dsw-alias-border-l2,rgba(250,249,245,.12));--steno-fg:var(--dsw-alias-label-primary,#f4f3ee);--steno-fg-2:var(--dsw-alias-label-secondary,rgba(244,243,238,.62));--steno-accent:var(--dsw-alias-brand-primary,var(--dmp-accent,#e08963));--steno-ok:var(--dsw-alias-state-success-primary,var(--dmp-ok,#7bc49a));--steno-warn:var(--dsw-alias-state-warn-primary,var(--dmp-warn,#e0a766));--steno-bad:var(--dsw-alias-state-error-primary,var(--dmp-bad,#e58e82))}",
    ".steno-ws{container-type:inline-size;display:grid;gap:14px;min-width:0;max-width:760px;color:var(--steno-fg);font-size:13px;line-height:1.55;box-sizing:border-box}",
    ".steno-ws *,.steno-ws *::before,.steno-ws *::after{box-sizing:border-box}",
    ".steno-ws-head{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;min-width:0}",
    ".steno-ws-heading{display:grid;gap:4px;min-width:0}",
    ".steno-ws-title{margin:0;font-size:17px;font-weight:620;letter-spacing:-.01em;line-height:1.35;color:var(--steno-fg)}",
    ".steno-ws-lede{margin:0;font-size:12.5px;color:var(--steno-fg-2);max-width:62ch}",
    ".steno-ws-tools{display:flex;align-items:center;gap:10px;flex:none}",
    ".steno-ws-stamp{font-size:11.5px;color:var(--steno-fg-2);white-space:nowrap}",
    ".steno-ws-btn{appearance:none;font:inherit;font-size:12px;line-height:1.2;padding:6px 12px;border-radius:8px;border:1px solid var(--steno-line);background:var(--steno-layer);color:var(--steno-fg);cursor:pointer;display:inline-flex;align-items:center;gap:6px;white-space:nowrap;transition:background .15s ease,border-color .15s ease}",
    ".steno-ws-btn:hover:not(:disabled){background:var(--steno-layer-2);border-color:color-mix(in srgb,var(--steno-fg) 22%,transparent)}",
    ".steno-ws-btn:disabled{opacity:.55;cursor:default}",
    ".steno-ws-panel{background:var(--steno-layer);border:1px solid var(--steno-line);border-radius:14px;overflow:hidden;min-width:0}",
    ".steno-ws-current{background:linear-gradient(180deg,color-mix(in srgb,var(--steno-accent) 5%,transparent),transparent 70%)}",
    ".steno-ws-item{min-width:0}",
    ".steno-ws-item+.steno-ws-item{border-top:1px solid var(--steno-line)}",
    ".steno-ws-row{display:flex;align-items:center;gap:12px;padding:14px 16px;min-width:0}",
    ".steno-ws-current .steno-ws-row{padding:18px 16px 14px}",
    ".steno-ws-icon{flex:none;width:20px;height:20px;color:var(--steno-fg-2);opacity:.85}",
    ".steno-ws-main{flex:1;display:grid;gap:2px;min-width:0}",
    ".steno-ws-name{display:flex;align-items:center;gap:8px;min-width:0;font-weight:600;font-size:13.5px;color:var(--steno-fg)}",
    ".steno-ws-name-text{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}",
    ".steno-ws-badge{flex:none;font-size:11px;font-weight:500;line-height:18px;padding:0 7px;border-radius:999px;color:var(--steno-accent);background:color-mix(in srgb,var(--steno-accent) 13%,transparent)}",
    ".steno-ws-path{font-family:var(--steno-mono);font-size:11.5px;color:var(--steno-fg-2);overflow-wrap:anywhere;min-width:0}",
    ".steno-ws-sub{font-size:12.5px;color:var(--steno-fg-2)}",
    ".steno-ws-sub.steno-ws-tone-ok{color:color-mix(in srgb,var(--steno-ok) 55%,var(--steno-fg))}",
    ".steno-ws-sub.steno-ws-tone-warn{color:color-mix(in srgb,var(--steno-warn) 55%,var(--steno-fg))}",
    ".steno-ws-sub.steno-ws-tone-bad{color:color-mix(in srgb,var(--steno-bad) 55%,var(--steno-fg))}",
    ".steno-ws-users{font-size:12px;color:var(--steno-fg-2);overflow-wrap:anywhere}",
    ".steno-ws-session{margin:0 16px 14px 48px;padding:8px 11px;border-radius:9px;background:var(--steno-soft);font-size:12px;color:var(--steno-fg-2);line-height:1.55}",
    ".steno-ws-session b{color:var(--steno-fg);font-weight:600}",
    ".steno-ws-switch{appearance:none;-webkit-appearance:none;margin:0;flex:none;position:relative;width:38px;height:22px;border-radius:22px;border:0;background:color-mix(in srgb,var(--steno-fg) 24%,transparent);cursor:pointer;transition:background .16s ease,opacity .16s ease}",
    ".steno-ws-switch::after{content:\"\";position:absolute;left:3px;top:3px;width:16px;height:16px;border-radius:50%;background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.28);transition:transform .16s ease}",
    ".steno-ws-switch:checked{background:var(--steno-accent)}",
    ".steno-ws-switch:checked::after{transform:translateX(16px)}",
    ".steno-ws-switch:disabled{opacity:.42;cursor:not-allowed}",
    ".steno-ws-switch[aria-busy=true]{opacity:.65;cursor:progress}",
    ".steno-ws-switch:focus-visible{outline:2px solid var(--steno-accent);outline-offset:3px}",
    ".steno-ws-btn:focus-visible{outline:2px solid var(--steno-accent);outline-offset:2px}",
    ".steno-ws-fold-head:focus-visible{outline:2px solid var(--steno-accent);outline-offset:-3px;border-radius:10px}",
    ".steno-ws-chip{display:inline-flex;align-items:center;gap:5px;font-size:11.5px;line-height:19px;padding:0 8px;border-radius:999px;white-space:nowrap;background:var(--steno-soft);color:var(--steno-fg-2)}",
    ".steno-ws-chip.has-dot::before{content:\"\";width:6px;height:6px;border-radius:50%;background:currentColor;flex:none}",
    ".steno-ws-chip.steno-ws-tone-ok{color:color-mix(in srgb,var(--steno-ok) 55%,var(--steno-fg));background:color-mix(in srgb,var(--steno-ok) 12%,transparent)}",
    ".steno-ws-chip.steno-ws-tone-warn{color:color-mix(in srgb,var(--steno-warn) 55%,var(--steno-fg));background:color-mix(in srgb,var(--steno-warn) 13%,transparent)}",
    ".steno-ws-chip.steno-ws-tone-bad{color:color-mix(in srgb,var(--steno-bad) 55%,var(--steno-fg));background:color-mix(in srgb,var(--steno-bad) 12%,transparent)}",
    ".steno-ws-meta{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 2px}",
    ".steno-ws-alert{margin:0 16px 14px 48px;padding:8px 11px;border-radius:9px;font-size:12px;line-height:1.55;border:1px solid color-mix(in srgb,var(--steno-bad) 32%,transparent);background:color-mix(in srgb,var(--steno-bad) 8%,transparent);color:color-mix(in srgb,var(--steno-bad) 55%,var(--steno-fg))}",
    ".steno-ws-alert.steno-ws-tone-warn{border-color:color-mix(in srgb,var(--steno-warn) 34%,transparent);background:color-mix(in srgb,var(--steno-warn) 9%,transparent);color:color-mix(in srgb,var(--steno-warn) 55%,var(--steno-fg))}",
    ".steno-ws-fold{border-top:1px solid var(--steno-line)}",
    ".steno-ws-fold-head{appearance:none;width:100%;display:flex;align-items:center;gap:8px;padding:13px 16px;border:0;background:transparent;color:var(--steno-fg-2);font:inherit;font-size:13px;text-align:left;cursor:pointer;min-width:0;transition:background .15s ease}",
    ".steno-ws-fold-head:hover{background:var(--steno-soft)}",
    ".steno-ws-chev{width:14px;height:14px;flex:none;transition:transform .16s ease}",
    ".steno-ws-fold.is-open>.steno-ws-fold-head .steno-ws-chev{transform:rotate(90deg)}",
    ".steno-ws-fold-title{font-weight:560;color:var(--steno-fg);white-space:nowrap}",
    ".steno-ws-count{font-size:11px;line-height:17px;padding:0 6px;border-radius:999px;background:var(--steno-soft);color:var(--steno-fg-2)}",
    ".steno-ws-count.steno-ws-tone-warn{color:color-mix(in srgb,var(--steno-warn) 55%,var(--steno-fg));background:color-mix(in srgb,var(--steno-warn) 13%,transparent)}",
    ".steno-ws-fold-hint{margin-left:auto;font-size:11.5px;color:var(--steno-fg-2);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}",
    ".steno-ws-fold-body{border-top:1px solid var(--steno-line);background:color-mix(in srgb,var(--steno-fg) 2%,transparent)}",
    ".steno-ws-fold-body[hidden]{display:none}",
    ".steno-ws-intro{margin:0;padding:12px 16px 2px;font-size:12px;color:var(--steno-fg-2);line-height:1.65}",
    ".steno-ws-intro+.steno-ws-intro{padding-top:6px}",
    ".steno-ws-intro:last-child{padding-bottom:14px}",
    ".steno-ws-empty{padding:14px 16px;font-size:12.5px;color:var(--steno-fg-2)}",
    ".steno-ws-nocurrent{display:grid;gap:3px;padding:16px}",
    ".steno-ws-nocurrent b{font-size:13.5px;font-weight:600;color:var(--steno-fg)}",
    ".steno-ws-nocurrent span{font-size:12.5px;color:var(--steno-fg-2)}",
    ".steno-ws-live:empty{display:none}",
    ".steno-ws-receipt{display:flex;gap:9px;align-items:flex-start;padding:10px 13px;border-radius:11px;font-size:12.5px;line-height:1.6;border:1px solid color-mix(in srgb,var(--steno-ok) 28%,transparent);background:color-mix(in srgb,var(--steno-ok) 7%,transparent);color:var(--steno-fg)}",
    ".steno-ws-receipt.steno-ws-tone-muted{border-color:var(--steno-line);background:var(--steno-soft)}",
    ".steno-ws-mark{flex:none;width:16px;height:16px;margin-top:2px;color:color-mix(in srgb,var(--steno-ok) 55%,var(--steno-fg))}",
    ".steno-ws-tone-muted>.steno-ws-mark{color:var(--steno-fg-2)}",
    ".steno-ws-autonote{margin:6px 16px 0;padding:8px 11px;border-radius:9px;font-size:12px;background:var(--steno-soft);color:var(--steno-fg)}",
    ".steno-ws-autonote:empty{display:none}",
    ".steno-ws-notice{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:9px 12px;border-radius:10px;font-size:12.5px;background:var(--steno-soft);color:var(--steno-fg-2)}",
    ".steno-ws-notice.steno-ws-tone-warn{color:color-mix(in srgb,var(--steno-warn) 55%,var(--steno-fg));background:color-mix(in srgb,var(--steno-warn) 9%,transparent)}",
    ".steno-ws-notice.steno-ws-tone-bad{color:color-mix(in srgb,var(--steno-bad) 55%,var(--steno-fg));background:color-mix(in srgb,var(--steno-bad) 8%,transparent)}",
    ".steno-ws-notice .steno-ws-btn{margin-left:auto}",
    ".steno-ws-loading{display:flex;align-items:center;gap:9px;padding:20px 16px;font-size:12.5px;color:var(--steno-fg-2)}",
    ".steno-ws-spin{width:11px;height:11px;border-radius:50%;border:2px solid color-mix(in srgb,var(--steno-fg) 18%,transparent);border-top-color:var(--steno-accent);display:inline-block;flex:none;animation:steno-ws-spin .8s linear infinite}",
    "@keyframes steno-ws-spin{to{transform:rotate(360deg)}}",
    ".steno-ws-summary{display:inline-flex;align-items:center;gap:7px;flex-wrap:wrap;min-width:0;font-size:12.5px;line-height:1.5;color:var(--steno-fg-2)}",
    ".steno-ws-summary b{color:var(--steno-fg);font-weight:600}",
    ".steno-ws-dot{width:7px;height:7px;border-radius:50%;flex:none;background:color-mix(in srgb,var(--steno-fg) 35%,transparent)}",
    ".steno-ws-dot.steno-ws-tone-ok{background:var(--steno-accent)}",
    ".steno-ws-dot.steno-ws-tone-warn{background:var(--steno-warn)}",
    "@container (max-width:520px){.steno-ws-head{flex-direction:column}.steno-ws-row,.steno-ws-current .steno-ws-row{padding:12px}.steno-ws-icon{display:none}.steno-ws-alert,.steno-ws-session{margin-left:12px;margin-right:12px}.steno-ws-fold-hint{display:none}.steno-ws-fold-head{padding:12px}}",
    "@media (prefers-reduced-motion:reduce){.steno-ws *,.steno-ws-summary *{transition:none!important;animation:none!important}}",
  ].join("\n");

  function ensureStyles() {
    if (typeof document === "undefined" || !document || !document.head || typeof document.createElement !== "function") return;
    let style = document.getElementById(STYLE_ID);
    if (!style) {
      style = document.createElement("style");
      style.id = STYLE_ID;
      document.head.appendChild(style);
    }
    if (style.textContent !== CSS) style.textContent = CSS;
  }

  /* ---------------------------------------------------------- derivations */

  function rowStatus(row, target) {
    if (row.validationError) return { text: "这个工作区的配置有误，已暂停切换", tone: "bad" };
    if (row.switchError) {
      const using = target && target.id !== DEFAULT_ID ? "目前使用「" + spaceLabel(target) + "」 · " : "";
      return { text: using + "旧版配置，暂不能单独切换", tone: "warn" };
    }
    if (row.independentEnabled === true) {
      if (!target) return { text: "独立记忆库状态未知，请刷新确认", tone: "warn" };
      const status = target.validationError ? "invalid_config" : target.spaceStatus;
      if (status === "starting") return { text: "新会话使用独立记忆库 · 正在启动", tone: "warn" };
      if (status === "offline") return { text: "新会话使用独立记忆库 · 服务离线，不会改用其他库", tone: "bad" };
      if (status === "invalid_config") return { text: "新会话使用独立记忆库 · 配置无效", tone: "bad" };
      return { text: "新会话使用独立记忆库", tone: "ok" };
    }
    if (row.spaceId === DEFAULT_ID) {
      if (!target || target.validationError || target.spaceStatus === "invalid_config") return { text: "默认记忆库暂不可用", tone: "bad" };
      if (target.spaceStatus === "offline") return { text: "默认记忆库离线，不会改用其他库", tone: "bad" };
      return { text: "新会话使用默认记忆库" + (row.independentSpaceId ? " · 原独立库已保留，可随时恢复" : ""), tone: "muted" };
    }
    if (row.spaceId == null) return { text: "暂无可用的默认记忆库", tone: "warn" };
    return { text: "新会话使用「" + spaceLabel(target) + "」", tone: "muted" };
  }

  function autoExplain(space) {
    const status = space.validationError ? "invalid_config" : space.spaceStatus;
    if (status === "invalid_config") return "这个记忆库的配置无效，已单独隔离；处理好之前不会写入。";
    switch (space.autoMemoryState) {
      case "running":
        if (status === "starting") return "记忆库正在启动，期间完成的对话轮次会安全排队。";
        if (status === "offline") return "记忆库离线，待处理轮次保留在本库，不会改投其他库。";
        return "已开启：完成的对话轮次会凑满一批后整理成记忆。";
      case "model_unconfigured": return "模型未配置或当前会话模型不可用，对话轮次会先保留在本库。";
      case "delivery_failed": return "最近一次投递没有成功，待处理轮次保留在本库，不会改投其他库。";
      case "paused_by_switch": return "对应工作区的独立记忆已关闭，投递暂停；旧会话的新轮次仍保留在本库，重新开启后继续。";
      case "disabled": return "自动记忆已关闭，不再采集新的对话轮次；已排队的内容会保留。";
      default: return "状态暂不可知，请刷新确认。";
    }
  }

  function receiptText(name, result, next) {
    const enabled = typeof result?.enabled === "boolean" ? result.enabled : next;
    if (result?.changed === false) {
      return "「" + name + "」" + (enabled ? "已经在使用独立记忆库" : "已经在使用默认记忆库") + "，无需更改。";
    }
    if (enabled && result?.restored === true) {
      return "已恢复「" + name + "」原有的独立记忆库，历史笔记与待处理队列都已保留。新会话起生效，当前对话保持不变。";
    }
    if (enabled) {
      return "已为「" + name + "」创建全新的独立记忆库，不会复制默认库的历史。新会话起生效，当前对话保持不变。";
    }
    return "「" + name + "」的新会话将改用默认记忆库。当前对话不变，原独立记忆库已完整保留，不会删除或合并。";
  }

  /* ------------------------------------------------------------- summary */

  function Summary({ state }) {
    const view = state.view;
    if (!view) {
      const failed = state.status === "error";
      return h("span", { className: "steno-ws-summary" },
        h("span", { className: "steno-ws-dot" + (failed ? " steno-ws-tone-warn" : ""), "aria-hidden": "true" }),
        failed ? "暂时无法读取工作区记忆状态" : "正在读取工作区记忆…");
    }
    const current = view.currentWorkspaceKey != null ? view.workspaces.find(row => row.key === view.currentWorkspaceKey) : null;
    const enabled = view.workspaces.filter(row => row.independentEnabled === true && !row.validationError).length;
    const shared = view.spaces.some(space => space.id === DEFAULT_ID && space.spaceStatus === "ready" && !space.validationError) &&
      view.workspaces.every(row => !row.validationError && !row.switchError && row.spaceId === DEFAULT_ID);
    const issues = issueCount(view);
    const parts = [];
    if (current) {
      const target = view.spaces.find(space => space.id === current.spaceId);
      const faulty = current.validationError || current.switchError || !target || target.validationError ||
        target.spaceStatus === "offline" || target.spaceStatus === "invalid_config";
      parts.push(h("span", { key: "c" }, "当前工作区「", h("b", null, workspaceLabel(current)), "」",
        faulty ? " · 需要处理" : current.independentEnabled ? " · 使用独立记忆库" : current.spaceId === DEFAULT_ID ? " · 使用默认记忆库" : ""));
    } else {
      parts.push(h("span", { key: "c" }, "未识别当前工作区"));
    }
    if (enabled || shared) parts.push(h("span", { key: "n" }, enabled ? "· " + enabled + " 个工作区已开启独立记忆" : "· 所有工作区共用默认记忆库"));
    if (issues) parts.push(h("span", { key: "i", className: "steno-ws-chip steno-ws-tone-warn" }, issues + " 项需要留意"));
    return h("span", { className: "steno-ws-summary" },
      h("span", { className: "steno-ws-dot steno-ws-tone-" + (issues ? "warn" : enabled ? "ok" : "muted"), "aria-hidden": "true" }),
      ...parts);
  }

  /* ---------------------------------------------------------------- page */

  function Page({ state, load, sessionId, readOnly }) {
    const [busy, setBusy] = React.useState({});
    const [rowErrors, setRowErrors] = React.useState({});
    const [autoErrors, setAutoErrors] = React.useState({});
    const [receipt, setReceipt] = React.useState(null);
    const [autoNote, setAutoNote] = React.useState("");
    const [open, setOpen] = React.useState({});
    const baseId = React.useId();
    const busyRef = React.useRef(new Set());
    const aliveRef = React.useRef(true);
    React.useEffect(() => {
      aliveRef.current = true;
      return () => { aliveRef.current = false; };
    }, []);

    function mark(id, on) {
      setBusy(prev => {
        const next = { ...prev };
        if (on) next[id] = true; else delete next[id];
        return next;
      });
    }
    function keep(setter, key, value) {
      setter(prev => {
        const next = { ...prev };
        if (value) next[key] = value; else delete next[key];
        return next;
      });
    }
    // The action and its expected revision must come from the same render.
    // Never graft a newer revision onto an old row while preflight is pending.
    const revision = state.view?.revision;
    const locked = readOnly || !hasRevision(revision) || Boolean(state.error);

    async function toggleWorkspace(row) {
      const id = "ws:" + row.key;
      if (locked || busyRef.current.has(id) || switchFault(row)) return;
      if (typeof row.directory !== "string" || !row.directory) return;
      const next = row.independentEnabled !== true;
      const name = workspaceLabel(row);
      busyRef.current.add(id);
      mark(id, true);
      keep(setRowErrors, row.key, null);
      setReceipt(null);
      try {
        // Preflight first. Only an existing independent binding is asserted;
        // the reserved default library is never passed as one.
        const check = { directory: row.directory };
        const own = row.independentSpaceId;
        if (typeof own === "string" && own && own !== DEFAULT_ID) check.spaceId = own;
        try {
          await call("stenoWorkspaces/validateWorkspace", check);
        } catch (cause) {
          if (!aliveRef.current || isAbort(cause)) return;
          keep(setRowErrors, row.key, { code: codeOf(cause), tone: codeOf(cause) === "STALE_REVISION" ? "warn" : "bad" });
          return;
        }
        if (!aliveRef.current) return;
        const result = await call("stenoWorkspaces/setIndependent", { directory: row.directory, enabled: next, revision });
        if (!aliveRef.current) return;
        setReceipt({ tone: result.changed === false ? "muted" : "ok", text: receiptText(name, result, next) });
        void load(false);
      } catch (cause) {
        if (!aliveRef.current || isAbort(cause)) return;
        const code = codeOf(cause);
        keep(setRowErrors, row.key, { code, tone: code === "STALE_REVISION" ? "warn" : "bad" });
        // Never retry blindly: re-read so the row shows what was really saved.
        void load(false);
      } finally {
        busyRef.current.delete(id);
        if (aliveRef.current) mark(id, false);
      }
    }

    async function toggleAuto(space) {
      const id = "auto:" + space.id;
      if (locked || busyRef.current.has(id) || space.validationError) return;
      const next = space.autoMemoryEnabled !== true;
      const name = spaceLabel(space);
      busyRef.current.add(id);
      mark(id, true);
      keep(setAutoErrors, space.id, null);
      setAutoNote("");
      try {
        await call("stenoWorkspaces/setAutoMemory", { spaceId: space.id, enabled: next, revision });
        if (!aliveRef.current) return;
        const paused = space.spaceStatus === "paused" || space.autoMemoryState === "paused_by_switch";
        setAutoNote(next
          ? "已开启「" + name + "」的自动记忆。" + (paused
            ? "这个独立库目前仍处于关闭状态，重新开启对应工作区的独立记忆后才会继续投递。"
            : "之后完成的对话轮次会保留在本库，凑满一批后整理成记忆。")
          : "已关闭「" + name + "」的自动记忆：不再采集新的对话轮次，已排队的内容会保留。");
        void load(false);
      } catch (cause) {
        if (!aliveRef.current || isAbort(cause)) return;
        const code = codeOf(cause);
        keep(setAutoErrors, space.id, { code, tone: code === "STALE_REVISION" ? "warn" : "bad" });
        void load(false);
      } finally {
        busyRef.current.delete(id);
        if (aliveRef.current) mark(id, false);
      }
    }

    function fold(key, testId, title, count, hint, body, defaultOpen, countTone) {
      const isOpen = open[key] == null ? Boolean(defaultOpen) : open[key];
      const bodyId = baseId + "-" + key;
      return h("div", { className: "steno-ws-fold" + (isOpen ? " is-open" : ""), "data-testid": testId || undefined },
        h("button", {
          type: "button", className: "steno-ws-fold-head", "aria-expanded": isOpen, "aria-controls": bodyId,
          onClick: () => setOpen(prev => ({ ...prev, [key]: !isOpen })),
        },
          chevron(),
          h("span", { className: "steno-ws-fold-title" }, title),
          count != null ? h("span", { className: "steno-ws-count" + (countTone ? " steno-ws-tone-" + countTone : "") }, String(count)) : null,
          hint ? h("span", { className: "steno-ws-fold-hint" }, hint) : null),
        h("div", { id: bodyId, className: "steno-ws-fold-body", hidden: !isOpen }, body));
    }

    const view = state.view;
    const rows = view ? view.workspaces : [];
    const spaces = view ? view.spaces : [];
    const spaceById = new Map(spaces.map(space => [space.id, space]));
    const current = view && view.currentWorkspaceKey != null ? rows.find(row => row.key === view.currentWorkspaceKey) || null : null;
    const others = current ? rows.filter(row => row !== current) : rows;

    function sessionLine(row) {
      if (!view) return null;
      if (view.sessionError) return h("div", { className: "steno-ws-session" }, "本会话的记忆归属暂不可用，下面的开关仍可正常设置。");
      if (!sessionId) return null;
      const active = view.activeSessionSpace;
      if (!active) return null;
      if (active.validationError || active.spaceStatus === "invalid_config" || active.spaceStatus === "offline") {
        return h("div", { className: "steno-ws-session" },
          "本会话绑定的 ", h("b", null, spaceLabel(active)), " 暂不可用，不会改用其他库。");
      }
      const target = row && row.spaceId != null ? spaceById.get(row.spaceId) || null : null;
      const differs = row && row.spaceId != null && active.id !== row.spaceId && !row.validationError && !row.switchError;
      return h("div", { className: "steno-ws-session" },
        "本会话正在使用 ", h("b", null, spaceLabel(active)),
        differs ? "；之后的新会话将使用「" + spaceLabel(target) + "」，当前对话不会迁移。" : "。");
    }

    function switchFault(row) {
      const independent = spaceById.get(row.independentSpaceId);
      const destination = spaceById.get(row.independentEnabled ? DEFAULT_ID : row.independentSpaceId);
      return row.validationError || row.switchError || independent?.validationError || destination?.validationError ||
        (independent?.spaceStatus === "offline" || destination?.spaceStatus === "offline" ? { code: "OFFLINE" } : null);
    }

    function renderRow(row, isCurrent, index) {
      const key = row.key != null ? String(row.key) : "row-" + index;
      const id = "ws:" + row.key;
      const working = Boolean(busy[id]);
      const fault = switchFault(row);
      const actionError = rowErrors[row.key] || null;
      const label = workspaceLabel(row);
      const path = displayText(row.directory);
      const target = row.spaceId != null ? spaceById.get(row.spaceId) || null : null;
      const status = rowStatus(row, target);
      const checked = row.independentEnabled === true;
      const disabled = locked || working || Boolean(fault) || typeof row.directory !== "string" || !row.directory;
      const alert = fault
        ? { text: errorText(fault.code), tone: row.switchError && !row.validationError ? "warn" : "bad" }
        : actionError ? { text: errorText(actionError.code), tone: actionError.tone } : null;
      return h("div", { key, className: "steno-ws-item" + (fault ? " is-fault" : "") },
        h("div", { className: "steno-ws-row" },
          folderIcon(),
          h("div", { className: "steno-ws-main" },
            h("div", { className: "steno-ws-name" },
              h("span", { className: "steno-ws-name-text" }, label),
              isCurrent ? h("span", { className: "steno-ws-badge" }, "当前工作区") : null),
            path ? h("div", { className: "steno-ws-path", title: path }, path) : null,
            h("div", { className: "steno-ws-sub steno-ws-tone-" + (working ? "muted" : status.tone) },
              working ? (checked ? "正在关闭…" : "正在检查并开启…") : status.text)),
          h("input", {
            type: "checkbox", role: "switch", className: "steno-ws-switch", "data-testid": "steno-workspace-switch",
            checked, "aria-checked": checked, "aria-label": label + " 独立记忆", "aria-description": path || undefined,
            "aria-busy": working ? "true" : undefined, disabled,
            onChange: () => { void toggleWorkspace(row); },
          })),
        isCurrent ? sessionLine(row) : null,
        alert ? h("div", {
          className: "steno-ws-alert steno-ws-tone-" + alert.tone, role: "alert", "data-testid": "steno-workspace-error",
        }, alert.text) : null);
    }

    function renderAutoRow(space) {
      const id = "auto:" + space.id;
      const working = Boolean(busy[id]);
      const name = spaceLabel(space);
      const auto = AUTO_STATE[space.autoMemoryState] || { label: "状态未知", tone: "muted" };
      const status = SPACE_STATUS[space.validationError ? "invalid_config" : space.spaceStatus] || null;
      const users = rows.filter(row => row.independentSpaceId === space.id || (row.independentEnabled === true && row.spaceId === space.id));
      const usersText = space.id === DEFAULT_ID
        ? "供未开启独立记忆的工作区使用"
        : users.length ? "对应工作区：" + users.map(row => rows.some(other => other !== row && workspaceLabel(other) === workspaceLabel(row))
          ? displayText(row.directory) || workspaceLabel(row) : workspaceLabel(row)).join("、") : "没有对应的工作区";
      const pending = Number.isFinite(space.pendingCount) && space.pendingCount > 0 ? Math.floor(space.pendingCount) : 0;
      const actionError = autoErrors[space.id] || null;
      const alert = space.validationError
        ? { text: errorText(space.validationError.code), tone: "bad" }
        : actionError ? { text: errorText(actionError.code), tone: actionError.tone } : null;
      const checked = space.autoMemoryEnabled === true;
      return h("div", { key: space.id, className: "steno-ws-item" },
        h("div", { className: "steno-ws-row" },
          storeIcon(),
          h("div", { className: "steno-ws-main" },
            h("div", { className: "steno-ws-name" }, h("span", { className: "steno-ws-name-text" }, name)),
            h("div", { className: "steno-ws-users" }, usersText),
            h("div", { className: "steno-ws-meta" },
              h("span", {
                className: "steno-ws-chip has-dot steno-ws-tone-" + auto.tone, "data-testid": "steno-auto-state",
                "data-state": typeof space.autoMemoryState === "string" ? space.autoMemoryState : undefined,
              }, auto.label),
              h("span", { className: "steno-ws-chip" + (pending ? " steno-ws-tone-warn" : ""), "data-testid": "steno-pending-count" },
                "待处理 " + pending + " 轮"),
              status && status.tone !== "ok" && space.autoMemoryState !== "paused_by_switch"
                ? h("span", { className: "steno-ws-chip steno-ws-tone-" + status.tone }, status.label) : null,
              h("span", { className: "steno-ws-chip" }, space.dreamEnabled === true ? "梦境整理：已开启" : "梦境整理：未开启")),
            h("div", { className: "steno-ws-sub" }, working ? "正在保存…" : autoExplain(space))),
          h("input", {
            type: "checkbox", role: "switch", className: "steno-ws-switch", "data-testid": "steno-auto-switch",
            checked, "aria-checked": checked, "aria-label": name + " 自动记忆", "aria-description": usersText,
            "aria-busy": working ? "true" : undefined,
            disabled: locked || working || Boolean(space.validationError),
            onChange: () => { void toggleAuto(space); },
          })),
        alert ? h("div", { className: "steno-ws-alert steno-ws-tone-" + alert.tone, role: "alert" }, alert.text) : null);
    }

    /* ------------------------------------------------------- page body */

    const head = h("header", { className: "steno-ws-head" },
      h("div", { className: "steno-ws-heading" },
        h("h3", { className: "steno-ws-title" }, "工作区独立记忆"),
        h("p", { className: "steno-ws-lede" },
          view && !spaceById.has(DEFAULT_ID) ? "当前配置没有默认记忆库。已绑定的工作区仍使用原库，未绑定的工作区不会自动改用其他库。" :
            "所有工作区默认共用同一份默认记忆库。需要隔离的项目，可以为它单独开启独立记忆：只影响之后新建的会话，已有对话和历史笔记都不会被搬动。")),
      h("div", { className: "steno-ws-tools" },
        state.refreshing ? h("span", { className: "steno-ws-spin", "aria-hidden": "true" }) : null,
        h("button", {
          type: "button", className: "steno-ws-btn", disabled: state.probing,
          onClick: () => { setReceipt(null); void load(true); },
        }, state.probing ? "正在检查…" : "刷新状态")));

    const notices = [];
    if (readOnly) notices.push(h("div", { key: "ro", className: "steno-ws-notice", role: "note" }, "设置当前为只读，开关暂不可修改。"));
    if (!view && state.status === "error") {
      notices.push(h("div", { key: "err", className: "steno-ws-notice steno-ws-tone-bad", role: "alert" },
        "暂时无法读取工作区记忆状态。" + errorText(state.error),
        h("button", { type: "button", className: "steno-ws-btn", onClick: () => { void load(false); } }, "重试")));
    } else if (view && state.error) {
      notices.push(h("div", { key: "stale", className: "steno-ws-notice steno-ws-tone-warn", role: "status" },
        "刷新没有完成，下面显示的是上次读取到的状态。"));
    }

    if (!view) {
      return h("section", { className: "steno-ws", "data-testid": "steno-workspaces", "aria-label": "工作区独立记忆", "aria-busy": state.status === "loading" ? "true" : undefined },
        head, ...notices,
        state.status !== "error"
          ? h("div", { className: "steno-ws-panel" }, h("div", { className: "steno-ws-loading" }, h("span", { className: "steno-ws-spin", "aria-hidden": "true" }), "正在读取工作区…"))
          : null);
    }

    const currentBlock = current
      ? h("div", { className: "steno-ws-current", "data-testid": "steno-current-workspace" }, renderRow(current, true, 0))
      : h("div", { className: "steno-ws-nocurrent" },
          h("b", null, rows.length ? "没有识别到当前工作区" : "还没有已知的工作区"),
          h("span", null, !rows.length
            ? "在宿主中打开一个工作区并开始会话后，它会出现在这里。"
            : !sessionId
              ? "当前窗口没有打开的主会话，无法确定所属工作区。下面列出全部已知工作区，可以分别设置。"
              : "当前会话不属于任何已登记的工作区，或暂时无法核实。下面列出全部已知工作区，可以分别设置。"),
          view.sessionError ? h("span", null, "本会话的记忆归属暂不可用。") : null);

    const enabledOthers = others.filter(row => row.independentEnabled && !row.validationError).length;
    const otherBlock = rows.length
      ? fold("others", "steno-other-workspaces", current ? "其他工作区" : "已知工作区", others.length,
          enabledOthers ? enabledOthers + " 个已开启独立记忆" : "",
          others.length ? others.map((row, index) => renderRow(row, false, index + 1)) : h("div", { className: "steno-ws-empty" }, "没有其他工作区。"),
          !current)
      : null;

    // Libraries that no workspace row maps to, or that failed validation.
    const referenced = new Set();
    for (const row of rows) {
      if (row.spaceId != null) referenced.add(row.spaceId);
      if (row.independentSpaceId != null) referenced.add(row.independentSpaceId);
    }
    const faults = spaces.filter(space => space.validationError || (space.id !== DEFAULT_ID && !referenced.has(space.id)));
    const faultBlock = faults.length
      ? fold("faults", null, "未关联或异常的记忆库", faults.length, "",
          faults.map(space => {
            const status = SPACE_STATUS[space.validationError ? "invalid_config" : space.spaceStatus] || null;
            const lonely = space.id !== DEFAULT_ID && !referenced.has(space.id);
            return h("div", { key: space.id, className: "steno-ws-item" + (space.validationError ? " is-fault" : "") },
              h("div", { className: "steno-ws-row" },
                storeIcon(),
                h("div", { className: "steno-ws-main" },
                  h("div", { className: "steno-ws-name" }, h("span", { className: "steno-ws-name-text" }, spaceLabel(space)),
                    status ? h("span", { className: "steno-ws-chip has-dot steno-ws-tone-" + status.tone }, status.label) : null),
                  h("div", { className: "steno-ws-sub" }, lonely
                    ? "没有对应的工作区。库已完整保留，供旧会话继续使用，也可在记忆面板中只读查看。"
                    : "对应的工作区照常显示，这个库的问题已单独隔离。"))),
              space.validationError ? h("div", { className: "steno-ws-alert steno-ws-tone-bad", role: "alert" }, errorText(space.validationError.code)) : null);
          }),
          faults.some(space => space.validationError), faults.some(space => space.validationError) ? "warn" : "")
      : null;

    // One entry per library: default once, plus each independent library that
    // is in use, still active, or holds a backlog after being switched off.
    const activeIndependent = new Set(rows.filter(row => row.independentEnabled === true && row.spaceId != null).map(row => row.spaceId));
    const autoSpaces = [];
    const seen = new Set();
    const defaultSpace = spaceById.get(DEFAULT_ID);
    if (defaultSpace) { autoSpaces.push(defaultSpace); seen.add(DEFAULT_ID); }
    for (const space of spaces) {
      if (seen.has(space.id)) continue;
      const backlog = Number.isFinite(space.pendingCount) && space.pendingCount > 0;
      if (activeIndependent.has(space.id) || backlog || (space.spaceStatus !== "paused" && !(space.validationError && !referenced.has(space.id)))) {
        autoSpaces.push(space);
        seen.add(space.id);
      }
    }
    const autoOn = autoSpaces.filter(space => space.autoMemoryEnabled === true).length;
    const autoBlock = fold("auto", "steno-auto-settings", "自动记忆与梦境", autoSpaces.length,
      autoSpaces.length ? autoOn + " 个库已开启自动记忆" : "",
      [
        h("p", { key: "intro", className: "steno-ws-intro" },
          "每个记忆库可以单独开关自动记忆，和工作区的独立记忆开关互不影响。开启后，用户与助手之间可见的完整对话轮次会保留在该库，用于后台整理成记忆；整理时会把所需内容交给已配置的模型处理，可能产生费用。"),
        h("p", { key: "intro2", className: "steno-ws-intro" }, "关闭后停止采集与后续投递，已排队的轮次会保留。梦境整理在这里只显示状态。"),
        h("div", { key: "note", className: "steno-ws-autonote", role: "status", "aria-live": "polite" }, autoNote),
        autoSpaces.length
          ? h("div", { key: "list", className: "steno-ws-autolist" }, autoSpaces.map(renderAutoRow))
          : h("div", { key: "empty", className: "steno-ws-empty" }, "暂时没有可设置的记忆库。"),
      ], false);

    const advancedBlock = fold("advanced", null, "高级", null, "",
      [
        h("p", { key: "a", className: "steno-ws-intro" },
          "记忆库的存储位置、本机服务与整理计划都由插件自动管理，这里不提供手动编辑，也不会显示连接凭据。"),
        h("p", { key: "b", className: "steno-ws-intro" },
          "排查问题时，点击上方「刷新状态」会对每个可用的记忆库做一次只读连通性检查，不写入笔记，也不会触发整理。所选库的更多诊断可以在侧栏「Steno」面板的「状态」页查看。" +
          (state.probedAt ? "上次检查：" + clock(state.probedAt) + "。" : "")),
      ], false);

    const receiptNode = h("div", {
      className: "steno-ws-live", role: "status", "aria-live": "polite",
      "data-testid": receipt ? "steno-switch-receipt" : undefined,
    }, receipt ? h("div", { className: "steno-ws-receipt steno-ws-tone-" + receipt.tone }, receipt.tone === "ok" ? checkIcon() : infoIcon(), h("span", null, receipt.text)) : null);

    return h("section", { className: "steno-ws", "data-testid": "steno-workspaces", "aria-label": "工作区独立记忆" },
      head,
      ...notices,
      h("div", { className: "steno-ws-panel" }, currentBlock, otherBlock, faultBlock, autoBlock),
      receiptNode,
      h("div", { className: "steno-ws-panel" }, advancedBlock));
  }

  /* ---------------------------------------------------------------- card */

  function SpaceSettings(props) {
    const mode = props && props.view === "summary" ? "summary" : "page";
    const config = React.useSyncExternalStore(configSubscribe, configSnapshot, configSnapshot);
    const sessions = service("sessions");
    const workspaces = service("workspaces");
    const sessionId = useExternal(sessions ? sessions.list : undefined, mainSessionOf);
    const signature = useExternal(workspaces ? workspaces.list : undefined, workspaceSignature);
    const state = useOverview(sessionId, signature);
    if (config && config.status === "unavailable") return null;
    if (mode === "summary") return h(Summary, { state });
    return h(Page, { state, load: loadOverview, sessionId, readOnly: Boolean(config) && config.writable === false });
  }

  ensureStyles();
  ctx.effect(() => forms.whileServed([namespace], () =>
    ctx.slots.inject("plugins.row.config", () => ctx.slots.register({
      name: "plugins.row.config",
      key: "@yuening0327/dsh-steno-plugin#steno-memory",
      label: () => "Steno 记忆空间",
    }, SpaceSettings)),
  ), "stenoMemory.spaceSettings()");
}
