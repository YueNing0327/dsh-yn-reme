/**
 * @yuening0327/dsh-steno-plugin - unified Steno v3 client bundle (read-only memory browser).
 *
 * Registers two slot contributions (unchanged contract):
 *   - sidebar.panellist / id "memory" / order 21
 *   - main / key "memory"
 *
 * Reads through the host's merged remePanel RPC gateway (@local/dsh-memory-panel):
 * spaces / list / load / search / diagnostics / hot, scoped to the workspace
 * space the user picks in the header. No auto-memory or dream jobs.
 *
 * Hand-written wrapper: no bundler. The host loads this file through
 * window.__ModuleLoader__.load({ id, factory }) and re-reads it on change.
 */
window.__ModuleLoader__.load({
  id: "@yuening0327/dsh-steno-plugin",
  factory: (require) => {
    "use strict";
    var module = { exports: {} };

    const React = require("react");
    const h = React.createElement;
    const NL = String.fromCharCode(10);
    const CR = String.fromCharCode(13);
    const BT = String.fromCharCode(96);
    const NS = "dsh-memory-panel";

    const T = {
      nav: "记忆",
      title: "记忆",
      subtitle: "ReMe 长期记忆：热层、笔记、关联与整理状态",
      tabOverview: "概览",
      tabHot: "热层",
      spaceLabel: "空间",
      spaceLoading: "读取空间…",
      spacePick: "选择记忆空间",
      spaceDisabled: "分区记忆未启用",
      gatewayMissing: "面板网关 remePanel 未加载：请确认宿主已启用记忆侧栏。",
      hotTitle: "热层",
      hotHint: "这里只读展示所选空间的人物画像、软规矩和公共记忆。各空间默认使用独立热层。",
      hotPublic: "公共记忆",
      hotPersona: "人物画像",
      hotRules: "软规矩",
      hotGraph: "热层关联图",
      hotSources: "整理依据",
      hotRelated: "关联",
      hotFocus: "关注",
      hotTaboo: "避免",
      hotScene: "场景",
      hotAnchor: "出处",
      hotPriority: "优先级",
      hotRelease: "已发布",
      hotLoading: "正在读取热层…",
      hotRefs: "热层引用",
      linksTab: "关联",
      linksOut: "它引用的",
      linksBoth: "互相引用",
      linksBack: "引用它的",
      linksSession: "来源会话",
      linksUnresolved: "未找到的链接",
      linksSameTag: "同标签笔记",
      linksNone: "这条笔记还没有和其他笔记建立链接。",
      linksPending: "索引还在建立，反链会在全部笔记读完后补全。",
      linksGraph: "关联图",
      hubTitle: "关联最多的笔记",
      diagTitle: "服务诊断",
      diagHealthy: "健康",
      diagUnhealthy: "异常",
      diagVersion: "版本",
      diagEndpoint: "服务地址",
      diagProcess: "进程内存",
      diagComponents: "组件",
      diagHint: "自动记忆和梦境按空间独立配置；面板只读，不触发写入或整理。",
      tabNotes: "笔记",
      tabSearch: "检索",
      tabIndex: "索引",
      tabStatus: "状态",
      refresh: "刷新",
      refreshAll: "重新读取",
      gatewayUnavailable: "ReMe 网关未连接。",
      badResponse: "ReMe 网关返回了无效响应。",
      loadingFiles: "正在读取记忆文件列表…",
      loadingIndex: "正在建立索引",
      noFiles: "还没有记忆文件。",
      limited: "（仅显示最近 5,000 个文件）",
      filterText: "按标题、路径、标签筛选…",
      bucketAll: "全部桶",
      tagAll: "全部标签",
      kindAll: "全部类型",
      sortRecent: "最近写入",
      sortTitle: "按标题",
      sortPath: "按路径",
      count: "条",
      selectNote: "从左侧选择一条笔记。",
      tabBody: "正文",
      tabSource: "原文",
      lines: "行",
      hitRange: "命中",
      copyPath: "复制路径",
      copied: "已复制",
      searchPlaceholder: "按内容检索记忆，回车检索…",
      search: "检索",
      searching: "检索中…",
      searchResults: "检索结果",
      noMatch: "没有匹配的内容。",
      emptyQuery: "输入关键词后回车开始检索。",
      searchSummary: "返回",
      fromVector: "向量",
      fromKeyword: "关键词",
      fromHybrid: "混合",
      fromUnknown: "来源未知",
      scoreFused: "融合",
      scoreKeyword: "BM25",
      scoreVector: "向量",
      expandSnippet: "展开片段",
      collapseSnippet: "收起",
      overviewFiles: "记忆文件",
      overviewBuckets: "桶",
      overviewTags: "标签",
      overviewLast: "最近写入",
      overviewBucketsTitle: "分组与桶",
      overviewRecentTitle: "最近写入的笔记",
      overviewTagsTitle: "标签",
      overviewTimelineTitle: "写入时间线",
      timelineEmpty: "本次会话还没有记录到写入事件。",
      timelineTurns: "轮",
      timelineMessages: "条消息",
      timelineFiles: "关联文件",
      timelineNoFiles: "未匹配到文件（读取时间与事件窗口不重叠）",
      notesLoading: "笔记索引建立中，标题与标签仍在补全…",
      indexTitle: "索引条目",
      indexStats: "统计",
      indexEntries: "条目",
      indexTotalLines: "总行数",
      indexTotalBytes: "总字节",
      indexProvenance: "最近一次检索的命中来源",
      indexProvenanceEmpty: "先到「检索」跑一次查询，这里会列出每条命中来自 BM25 还是向量、分数多少。",
      columnPath: "名称",
      columnBucket: "桶",
      columnTags: "标签",
      columnLines: "行数",
      columnMtime: "写入时间",
      columnSource: "来源",
      statusTitle: "整理与写入",
      statusRuntime: "运行状态",
      statusPhase: "服务相位",
      statusAutoMemory: "自动记忆写入",
      statusAutoDream: "自动整理（Auto Dream）",
      statusEnabled: "开启",
      statusDisabled: "关闭",
      statusInterval: "检查间隔",
      statusQueued: "队列",
      statusRunning: "运行中",
      statusActiveSessions: "活动会话",
      statusCron: "计划",
      statusNext: "下次",
      statusLastStart: "上次开始",
      statusLastFinish: "上次结束",
      statusLastResult: "上次结果",
      statusSwitchOn: "开启",
      statusSwitchOff: "关闭",
      statusSwitchHint: "开关写入 设置 › 记忆（reme-memory），与设置页同一个存储。",
      statusWriteOk: "已写入设置",
      statusWriteFail: "写入设置失败：",
      statusReadOnly: "设置当前只读，无法从面板切换。",
      statusTrigger: "立即整理",
      statusTriggering: "整理中…",
      statusTriggerDone: "整理完成",
      statusTriggerPending: "已发出整理请求，Auto Dream 正在宿主后台运行；完成后这里会显示结果。",
      statusTriggerFail: "整理失败：",
      statusNoRuntime: "运行时状态不可用。",
      retry: "重试",
      errorPrefix: "出错了：",
      notFound: "文件已不存在（可能已被整理移动）。",
      taskRunning: "运行中",
      taskCompleted: "已完成",
      taskFailed: "失败",
      taskCancelled: "已取消",
      taskQueued: "排队中",
      tagNone: "无标签",
      loadFailed: "读取失败",
      bucketUnknown: "根",
    };

    let hostCtx = null;
    const GATEWAY = "remePanel/";
    const SPACE_KEY = "dmp.space";

    function rememberSpace(id) {
      try { if (typeof localStorage !== "undefined") localStorage.setItem(SPACE_KEY, id); } catch { /* ignore */ }
    }

    function recallSpace() {
      try { return typeof localStorage !== "undefined" ? String(localStorage.getItem(SPACE_KEY) || "") : ""; } catch { return ""; }
    }

    function gatewayError(response) {
      const error = response && response.error;
      const text = error ? String(error.message || error.code || "") : "";
      if (/not.?found|unknown|no such|missing/i.test(text)) return T.gatewayMissing + "（" + text + "）";
      return text || T.gatewayUnavailable;
    }

    function rpcCall(method, args, signal) {
      const rpc = hostCtx && typeof hostCtx.get === "function" ? hostCtx.get("connection") ? hostCtx.get("connection").rpc : undefined : undefined;
      if (!rpc || typeof rpc.call !== "function") return Promise.reject(new Error(T.gatewayUnavailable));
      return rpc.call("/api", method, { args: args || {} }, signal);
    }

    function messageOf(cause) {
      if (!cause) return T.badResponse;
      const text = cause.message || String(cause);
      return text;
    }

    function isAbort(cause) {
      return Boolean(cause) && (cause.name === "AbortError" || cause.code === "ABORT_ERR" || /abort/i.test(String(cause.message || "")));
    }

    /* ---------------------------------------------------------------- text */

    function baseName(path) {
      const at = path.lastIndexOf("/");
      return at === -1 ? path : path.slice(at + 1);
    }

    function dirName(path) {
      const at = path.lastIndexOf("/");
      return at === -1 ? "" : path.slice(0, at);
    }

    function stemName(path) {
      const name = baseName(path);
      const at = name.lastIndexOf(".");
      return at <= 0 ? name : name.slice(0, at);
    }

    function firstSegment(path) {
      const at = path.indexOf("/");
      return at === -1 ? T.bucketUnknown : path.slice(0, at);
    }

    function extensionOf(path) {
      const name = baseName(path);
      const at = name.lastIndexOf(".");
      return at <= 0 ? "" : name.slice(at + 1).toLowerCase();
    }

    function isPlainText(path) {
      const ext = extensionOf(path);
      return ext === "yaml" || ext === "yml" || ext === "txt";
    }

    function stripCarriage(text) {
      return String(text == null ? "" : text).split(CR).join("");
    }

    function splitLines(text) {
      const normalized = stripCarriage(text);
      return normalized.length === 0 ? [] : normalized.split(NL);
    }

    function pad2(value) {
      return value < 10 ? "0" + String(value) : String(value);
    }

    function byteLength(text) {
      let bytes = 0;
      for (let i = 0; i < text.length; i += 1) {
        const code = text.charCodeAt(i);
        if (code < 128) bytes += 1;
        else if (code < 2048) bytes += 2;
        else if (code >= 55296 && code <= 56319) { bytes += 4; i += 1; }
        else bytes += 3;
      }
      return bytes;
    }

    function parseTime(value) {
      if (typeof value !== "string" || value.length === 0) return NaN;
      const normalized = value.trim().replace(" ", "T");
      const direct = Date.parse(normalized);
      if (!Number.isNaN(direct)) return direct;
      return Date.parse(normalized + "Z");
    }

    function formatTime(value) {
      const ms = typeof value === "number" ? value : parseTime(value);
      if (!Number.isFinite(ms)) return "—";
      const date = new Date(ms);
      return pad2(date.getMonth() + 1) + "-" + pad2(date.getDate()) + " " + pad2(date.getHours()) + ":" + pad2(date.getMinutes());
    }

    function formatClock(value) {
      const ms = typeof value === "number" ? value : parseTime(value);
      if (!Number.isFinite(ms)) return "—";
      const date = new Date(ms);
      return pad2(date.getHours()) + ":" + pad2(date.getMinutes()) + ":" + pad2(date.getSeconds());
    }

    function formatRelative(ms) {
      if (!Number.isFinite(ms)) return "—";
      const delta = Date.now() - ms;
      if (delta < 0) return "刚刚";
      const minutes = Math.floor(delta / 60000);
      if (minutes < 1) return "刚刚";
      if (minutes < 60) return String(minutes) + " 分钟前";
      const hours = Math.floor(minutes / 60);
      if (hours < 24) return String(hours) + " 小时前";
      const days = Math.floor(hours / 24);
      if (days < 30) return String(days) + " 天前";
      return formatTime(ms);
    }

    function formatBytes(value) {
      const size = Number(value || 0);
      if (size < 1024) return String(size) + " B";
      if (size < 1024 * 1024) return (size / 1024).toFixed(1) + " KB";
      return (size / (1024 * 1024)).toFixed(1) + " MB";
    }

    function formatScore(value, digits) {
      const number = Number(value);
      if (!Number.isFinite(number)) return "—";
      if (number === 0) return "0";
      if (number >= 100) return number.toFixed(0);
      return number.toFixed(typeof digits === "number" ? digits : 4);
    }

    function unquote(text) {
      let value = String(text).trim();
      if (value.length >= 2) {
        const first = value[0];
        const last = value[value.length - 1];
        if ((first === '"' && last === '"') || (first === "'" && last === "'")) value = value.slice(1, -1);
      }
      return value;
    }

    function parseInlineList(text) {
      const value = String(text).trim();
      if (value.length < 2 || value[0] !== "[") return null;
      const inner = value.slice(1, -1);
      const items = [];
      let buffer = "";
      let quote = "";
      for (const ch of inner) {
        if (quote) {
          if (ch === quote) quote = "";
          else buffer += ch;
          continue;
        }
        if (ch === '"' || ch === "'") { quote = ch; continue; }
        if (ch === ",") { items.push(unquote(buffer)); buffer = ""; continue; }
        buffer += ch;
      }
      if (buffer.trim().length) items.push(unquote(buffer));
      return items.filter((item) => item.length > 0);
    }

    function frontmatterOf(text) {
      const lines = splitLines(text);
      if (lines.length === 0 || lines[0].trim() !== "---") return { data: {}, bodyStart: 0, lines };
      let end = -1;
      for (let i = 1; i < lines.length; i += 1) {
        if (lines[i].trim() === "---") { end = i; break; }
      }
      if (end === -1) return { data: {}, bodyStart: 0, lines };
      const data = {};
      let key = "";
      for (let i = 1; i < end; i += 1) {
        const line = lines[i];
        if (line.trim().length === 0) continue;
        if ((line[0] === " " || line[0] === "-") && key) {
          if (line.trim()[0] === "-") {
            if (!Array.isArray(data[key])) data[key] = [];
            data[key].push(unquote(line.trim().slice(1)));
          } else if (typeof data[key] === "string") {
            data[key] = data[key] + " " + line.trim();
          }
          continue;
        }
        const at = line.indexOf(":");
        if (at <= 0) continue;
        key = line.slice(0, at).trim();
        const raw = line.slice(at + 1).trim();
        const list = parseInlineList(raw);
        data[key] = list === null ? unquote(raw) : list;
      }
      return { data, bodyStart: end + 1, lines };
    }

    function tagListOf(data) {
      const raw = data.memory_tags != null ? data.memory_tags : (data.tags != null ? data.tags : []);
      const out = [];
      const push = (value) => {
        const text = String(value == null ? "" : value).trim();
        if (text.length && out.indexOf(text) === -1) out.push(text);
      };
      if (Array.isArray(raw)) raw.forEach(push);
      else if (typeof raw === "string") {
        const list = parseInlineList(raw);
        if (list) list.forEach(push);
        else raw.split(",").forEach((item) => push(item));
      }
      return out;
    }

    function noteSummary(text, bodyStart) {
      const lines = splitLines(text);
      const collected = [];
      for (let i = bodyStart; i < lines.length; i += 1) {
        const line = lines[i].trim();
        if (line.length === 0) continue;
        if (line[0] === "#" || line.slice(0, 3) === BN3 || line === "---") continue;
        collected.push(line.split("**").join("").split(BT).join(""));
        if (collected.join(" ").length > 220) break;
      }
      const joined = collected.join(" ");
      return joined.length > 220 ? joined.slice(0, 220) + "…" : joined;
    }

    var BN3 = String.fromCharCode(45, 45, 45);

    /* A note's frontmatter `name` is usually an English slug or a codex-<hash>; the
       description is the human-readable line, so prefer its first clause as the name. */
    function readableName(slug, description) {
      const text = String(description || "").replace(/\s+/g, " ").replace(/^['"]+|['"]+$/g, "").trim();
      if (!text) return slug;
      if (/^\d{4}-\d{2}-\d{2}$/.test(slug)) return slug;
      const sluggy = /^codex-[0-9a-f]{12,}/i.test(slug) || (/^\p{ASCII}+$/u.test(slug) && /[-_]/.test(slug) && slug.indexOf(" ") === -1);
      if (!sluggy) return slug;
      let first = text.split(/——|。|；|; /)[0].trim();
      if (first.length < 6) first = text;
      // Drop a leading "原则/观察（……）：" style type label; the part after the colon is the actual point.
      const typed = first.match(/^[^（(：:「]{1,14}(?:[（(][^）)]*[）)])?\s*[：:]\s*(.+)$/);
      if (typed && typed[1].replace(/[「」"']/g, "").trim().length >= 4) first = typed[1].trim();
      return first.length > 60 ? first.slice(0, 59) + "…" : first;
    }

    function buildNote(path, result) {
      const text = typeof result.content === "string" ? result.content : "";
      const fm = frontmatterOf(text);
      const lines = fm.lines;
      let title = typeof fm.data.name === "string" && fm.data.name.trim().length ? fm.data.name.trim() : "";
      if (!title && typeof fm.data.title === "string" && fm.data.title.trim().length) title = fm.data.title.trim();
      if (!title) {
        for (let i = fm.bodyStart; i < lines.length; i += 1) {
          const line = lines[i].trim();
          if (line.slice(0, 1) === "#") { title = line.split("#").join("").trim(); break; }
          if (line.length && line !== "---") break;
        }
      }
      if (!title) title = stemName(path);
      const description = typeof fm.data.description === "string" ? fm.data.description.trim() : "";
      const kind = typeof fm.data.kind === "string" ? fm.data.kind.trim() : "";
      const mtimeMs = parseTime(result.mtime);
      const slug = title;
      const readable = readableName(slug, description);
      return {
        path,
        bucket: dirName(path) || T.bucketUnknown,
        group: firstSegment(path),
        title: readable,
        slug,
        description,
        kind,
        tags: tagListOf(fm.data),
        summary: readable !== slug ? (noteSummary(text, fm.bodyStart) || description) : (description || noteSummary(text, fm.bodyStart)),
        mtimeMs: Number.isFinite(mtimeMs) ? mtimeMs : 0,
        mtimeText: Number.isFinite(mtimeMs) ? formatTime(mtimeMs) : "—",
        size: byteLength(text),
        body: lines.slice(fm.bodyStart).join(NL),
        lineCount: lines.length,
        bodyStart: fm.bodyStart,
        text,
        plain: isPlainText(path),
      };
    }

    /* --------------------------------------------------------------- links */

    const WIKI_PATTERN = /\[\[([^\]\n]+?)\]\]/g;
    const linkCache = new WeakMap();

    function wikiTargetsOf(note) {
      if (linkCache.has(note)) return linkCache.get(note);
      const found = [];
      const lines = splitLines(note.text);
      for (let i = 0; i < lines.length; i += 1) {
        const line = lines[i];
        if (line.indexOf("[[") === -1) continue;
        WIKI_PATTERN.lastIndex = 0;
        let match = WIKI_PATTERN.exec(line);
        while (match) {
          const raw = match[1];
          const pieces = raw.split("|");
          const target = pieces[0].split("#")[0].trim();
          if (target) found.push({ target, line: i + 1, alias: pieces.length > 1 ? pieces.slice(1).join("|").trim() : "" });
          match = WIKI_PATTERN.exec(line);
        }
      }
      linkCache.set(note, found);
      return found;
    }

    function createResolver(paths) {
      const known = new Set(paths);
      const byName = new Map();
      for (const path of paths) {
        for (const key of [baseName(path), stemName(path)]) {
          if (!byName.has(key)) byName.set(key, []);
          byName.get(key).push(path);
        }
      }
      const memo = new Map();
      return (target) => {
        if (memo.has(target)) return memo.get(target);
        const cleaned = String(target || "").replace(/^[.][/]/, "").replace(/^[/]+/, "").trim();
        let hit = "";
        if (known.has(cleaned)) hit = cleaned;
        else if (known.has(cleaned + ".md")) hit = cleaned + ".md";
        else if (cleaned.indexOf("/") === -1) {
          const named = byName.get(cleaned) || byName.get(cleaned + ".md");
          if (named && named.length) hit = named[0];
        } else {
          for (const path of paths) {
            if (path.endsWith("/" + cleaned) || path.endsWith("/" + cleaned + ".md")) { hit = path; break; }
          }
        }
        memo.set(target, hit);
        return hit;
      };
    }

    function buildLinkGraph(paths, notes) {
      const resolve = createResolver(paths);
      const out = new Map();
      const back = new Map();
      let edges = 0;
      for (const note of notes) {
        const items = [];
        const seen = new Set();
        for (const link of wikiTargetsOf(note)) {
          const path = resolve(link.target);
          if (path === note.path) continue;
          const kind = path ? "note" : (/^session[/]/.test(link.target) ? "session" : "missing");
          const key = kind + "|" + (path || link.target);
          if (seen.has(key)) continue;
          seen.add(key);
          items.push({ target: link.target, path, line: link.line, kind, alias: link.alias });
          if (path) {
            edges += 1;
            if (!back.has(path)) back.set(path, []);
            back.get(path).push({ path: note.path, line: link.line });
          }
        }
        out.set(note.path, items);
      }
      const degree = (path) => {
        const outs = (out.get(path) || []).filter((item) => item.kind === "note").length;
        return outs + (back.get(path) || []).length;
      };
      return { out, back, edges, resolve, degree };
    }

    function shortLabel(text, limit) {
      const value = String(text || "");
      return value.length > limit ? value.slice(0, limit - 1) + "…" : value;
    }

    /* --------------------------------------------------------------- store */

    function createStore() {
      const state = {
        listStatus: "idle",
        listError: "",
        paths: [],
        limited: false,
        notes: new Map(),
        indexStatus: "idle",
        indexLoaded: 0,
        indexTotal: 0,
        indexError: "",
        search: { status: "idle", query: "", error: "", results: [], counts: null, empty: null, answer: "" },
        spaces: { status: "idle", error: "", list: [], enabled: true },
        space: "",
        selection: 0,
        hot: { status: "idle", error: "", data: null },
        diag: { status: "idle", error: "", data: null, space: "" },
        generation: 0,
        revision: 0,
      };
      let snapshot = null;
      const listeners = new Set();
      let listController = null;
      let discovery = 0;

      // A selection belongs to a panel instance. Ignore late replies even
      // after an A -> B -> A switch, or a same-ID configuration refresh.
      async function callEnvelope(method, input = {}, signal) {
        const { space, selection } = state;
        if (!space) throw new Error(T.spacePick);
        const response = await rpcCall(GATEWAY + method, { input: { ...input, space } }, signal);
        if (selection !== state.selection) throw new DOMException("Space changed", "AbortError");
        if (!response || !response.ok) throw new Error(gatewayError(response));
        const result = response.value;
        if (typeof result !== "object" || result === null) throw new Error(T.badResponse);
        if (result.ok !== true) throw new Error(result.error || ("HTTP " + String(result.status || 0)));
        return result;
      }

      function snapshotOf() {
        return {
          listStatus: state.listStatus,
          listError: state.listError,
          paths: state.paths,
          limited: state.limited,
          notes: new Map(state.notes),
          indexStatus: state.indexStatus,
          indexLoaded: state.indexLoaded,
          indexTotal: state.indexTotal,
          indexError: state.indexError,
          search: state.search,
          spaces: state.spaces,
          space: state.space,
          selection: state.selection,
          hot: state.hot,
          diag: state.diag,
          revision: state.revision,
        };
      }

      function publish() {
        state.revision += 1;
        snapshot = snapshotOf();
        for (const listener of listeners) listener();
      }

      function subscribe(listener) {
        listeners.add(listener);
        return () => { listeners.delete(listener); };
      }

      function getSnapshot() {
        if (snapshot === null) snapshot = snapshotOf();
        return snapshot;
      }

      async function loadIndex() {
        const generation = state.generation;
        const missing = [];
        for (const path of state.paths) if (!state.notes.has(path)) missing.push(path);
        state.indexTotal = state.paths.length;
        state.indexLoaded = state.notes.size;
        state.indexStatus = missing.length ? "loading" : "ready";
        state.indexError = "";
        publish();
        if (!missing.length) return;
        let cursor = 0;
        let failed = 0;
        let sincePublish = 0;
        const worker = async () => {
          for (;;) {
            const index = cursor;
            cursor += 1;
            if (index >= missing.length) return;
            if (generation !== state.generation) return;
            const path = missing[index];
            try {
              const result = await callEnvelope("load", { path });
              if (generation !== state.generation) return;
              state.notes.set(path, buildNote(path, result));
            } catch (cause) {
              if (generation !== state.generation) return;
              if (isAbort(cause)) return;
              failed += 1;
            }
            state.indexLoaded = state.notes.size;
            sincePublish += 1;
            if (sincePublish >= 6) { sincePublish = 0; publish(); }
          }
        };
        const workers = [];
        for (let i = 0; i < 5; i += 1) workers.push(worker());
        await Promise.all(workers);
        if (generation !== state.generation) return;
        state.indexStatus = "ready";
        state.indexError = failed ? String(failed) + " 个文件读取失败" : "";
        publish();
      }

      async function loadSpaces(onlyIfChanged = false) {
        const sequence = ++discovery;
        if (!onlyIfChanged) {
          state.spaces = { status: "loading", error: "", list: state.spaces.list, enabled: state.spaces.enabled };
          publish();
        }
        try {
          const response = await rpcCall(GATEWAY + "spaces", {});
          if (discovery !== sequence) return;
          if (!response || !response.ok) throw new Error(gatewayError(response));
          const value = response.value || {};
          if (!value.ok || !Array.isArray(value.spaces)) throw new Error(value.error || T.badResponse);
          const list = value.spaces.filter((item) => item && typeof item.id === "string" && item.id);
          const spaces = { status: "ready", error: "", list, enabled: value.enabled !== false };
          if (onlyIfChanged && JSON.stringify(state.spaces) === JSON.stringify(spaces)) return;
          state.spaces = spaces;
          const saved = state.space || recallSpace();
          const pick = saved ? list.find((item) => item.id === saved) : list.length === 1 ? list[0] : null;
          // Never replace a removed/unavailable choice with another space.
          await setSpace(spaces.enabled && pick ? pick.id : "");
        } catch (cause) {
          if (discovery !== sequence) return;
          resetSpace("");
          state.spaces = { status: "error", error: messageOf(cause), list: [], enabled: true };
          state.listStatus = "error";
          state.listError = messageOf(cause);
          publish();
        }
      }

      function resetSpace(id) {
        if (listController) listController.abort();
        state.space = id;
        state.selection += 1;
        state.generation += 1;
        state.listStatus = "idle";
        state.listError = "";
        state.paths = [];
        state.notes = new Map();
        state.limited = false;
        state.indexStatus = "idle";
        state.indexError = "";
        state.indexLoaded = 0;
        state.indexTotal = 0;
        state.search = { status: "idle", query: "", error: "", results: [], counts: null, empty: null, answer: "" };
        state.hot = { status: "idle", error: "", data: null };
        state.diag = { status: "idle", error: "", data: null, space: "" };
      }

      async function setSpace(id) {
        if (id && (!state.spaces.enabled || !state.spaces.list.some((item) => item.id === id))) throw new Error(T.spacePick);
        resetSpace(id);
        if (id) rememberSpace(id);
        publish();
        if (id) await Promise.all([loadList(), loadHot()]);
      }

      async function loadHot() {
        if (!state.space) return;
        const pending = { status: "loading", error: "", data: null };
        state.hot = pending;
        publish();
        try {
          const value = await callEnvelope("hot");
          if (state.hot !== pending) return;
          state.hot = { status: "ready", error: "", data: value };
        } catch (cause) {
          if (state.hot !== pending) return;
          state.hot = { status: "error", error: messageOf(cause), data: null };
        }
        publish();
      }

      async function loadDiagnostics() {
        const space = state.space;
        if (!space) return;
        const pending = { status: "loading", error: "", data: null, space };
        state.diag = pending;
        publish();
        try {
          const value = await callEnvelope("diagnostics");
          if (state.diag !== pending) return;
          state.diag = { status: "ready", error: "", data: value, space };
        } catch (cause) {
          if (state.diag !== pending) return;
          state.diag = { status: "error", error: messageOf(cause), data: null, space };
        }
        publish();
      }

      async function loadList() {
        if (!state.space) return;
        if (listController) listController.abort();
        listController = new AbortController();
        const controller = listController;
        state.listStatus = "loading";
        state.listError = "";
        publish();
        try {
          const result = await callEnvelope("list", {}, controller.signal);
          if (controller.signal.aborted) return;
          const files = Array.isArray(result.files) ? result.files.filter((item) => typeof item === "string") : [];
          state.paths = files;
          state.limited = Boolean(result.limited);
          state.listStatus = "ready";
          state.generation += 1;
          const keep = new Map();
          for (const path of files) if (state.notes.has(path)) keep.set(path, state.notes.get(path));
          state.notes = keep;
          publish();
          await loadIndex();
        } catch (cause) {
          if (controller.signal.aborted || isAbort(cause)) return;
          state.listStatus = "error";
          state.listError = messageOf(cause);
          publish();
        }
      }

      async function ensureNote(path) {
        const existing = state.notes.get(path);
        if (existing) return existing;
        const selection = state.selection;
        const result = await callEnvelope("load", { path });
        if (selection !== state.selection) throw new DOMException("Space changed", "AbortError");
        const note = buildNote(path, result);
        state.notes.set(path, note);
        publish();
        return note;
      }

      async function runSearch(query) {
        const text = String(query || "").trim();
        if (!text) {
          state.search = { status: "idle", query: "", error: "", results: [], counts: null, empty: null, answer: "" };
          publish();
          return;
        }
        const pending = { status: "loading", query: text, error: "", results: [], counts: null, empty: null, answer: "" };
        state.search = pending;
        publish();
        try {
          const result = await callEnvelope("search", { query: text, limit: 30 });
          if (state.search !== pending) return;
          const metadata = result.metadata || {};
          const results = Array.isArray(metadata.results) ? metadata.results : [];
          state.search = {
            status: "ready",
            query: text,
            error: "",
            results,
            counts: metadata.counts || null,
            empty: metadata.empty_result || null,
            answer: typeof result.answer === "string" ? result.answer : "",
          };
          publish();
        } catch (cause) {
          if (isAbort(cause)) return;
          if (state.search !== pending) return;
          state.search = { status: "error", query: text, error: messageOf(cause), results: [], counts: null, empty: null, answer: "" };
          publish();
        }
      }

      return { subscribe, getSnapshot, loadSpaces, setSpace, loadList, loadIndex, ensureNote, runSearch, loadHot, loadDiagnostics, peek: (path) => state.notes.get(path) };
    }

    /* ------------------------------------------------------------ markdown */

    const BLOCK_FENCE = BT + BT + BT;

    function inlineNodes(text, keyBase, onWiki) {
      const nodes = [];
      let index = 0;
      let key = 0;
      const pushText = (value) => {
        if (value.length) nodes.push(value);
      };
      while (index < text.length) {
        const ch = text[index];
        if (ch === BT) {
          const end = text.indexOf(BT, index + 1);
          if (end > index + 1) {
            nodes.push(h("code", { key: keyBase + "-c" + String(key) }, text.slice(index + 1, end)));
            key += 1;
            index = end + 1;
            continue;
          }
        }
        if (text.slice(index, index + 2) === "[[") {
          const end = text.indexOf("]]", index + 2);
          if (end > index + 2) {
            const inner = text.slice(index + 2, end);
            const pieces = inner.split("|");
            const target = pieces[0].trim();
            const label = (pieces[1] || pieces[0]).trim();
            nodes.push(h("button", {
              key: keyBase + "-w" + String(key),
              type: "button",
              className: "dmp-wikilink",
              title: target,
              onClick: () => onWiki && onWiki(target),
            }, label));
            key += 1;
            index = end + 2;
            continue;
          }
        }
        if (text.slice(index, index + 2) === "**") {
          const end = text.indexOf("**", index + 2);
          if (end > index + 2) {
            nodes.push(h("strong", { key: keyBase + "-b" + String(key) }, text.slice(index + 2, end)));
            key += 1;
            index = end + 2;
            continue;
          }
        }
        if (ch === "*" && text.slice(index, index + 2) !== "**") {
          const end = text.indexOf("*", index + 1);
          if (end > index + 1) {
            nodes.push(h("em", { key: keyBase + "-i" + String(key) }, text.slice(index + 1, end)));
            key += 1;
            index = end + 1;
            continue;
          }
        }
        if (ch === "[") {
          const close = text.indexOf("]", index + 1);
          if (close > index + 1 && text[close + 1] === "(") {
            const paren = text.indexOf(")", close + 2);
            if (paren > close + 1) {
              const label = text.slice(index + 1, close);
              const href = text.slice(close + 2, paren).trim();
              const external = /^https?:/.test(href);
              nodes.push(h("a", {
                key: keyBase + "-a" + String(key),
                className: "dmp-link",
                href: external ? href : undefined,
                target: external ? "_blank" : undefined,
                rel: external ? "noreferrer" : undefined,
                title: href,
                onClick: external ? undefined : (event) => {
                  event.preventDefault();
                  if (onWiki) onWiki(href);
                },
              }, label));
              key += 1;
              index = paren + 1;
              continue;
            }
          }
        }
        let next = text.length;
        const candidates = [text.indexOf(BT, index + 1), text.indexOf("**", index + 1), text.indexOf("[[", index + 1), text.indexOf("[", index + 1)];
        for (const at of candidates) if (at !== -1 && at > index && at < next) next = at;
        pushText(text.slice(index, next));
        index = next;
      }
      return nodes;
    }

    function isTableSeparator(line) {
      const trimmed = line.trim();
      if (trimmed.length < 3) return false;
      if (trimmed[0] !== "|") return false;
      for (const ch of trimmed) {
        if (ch !== "|" && ch !== "-" && ch !== ":" && ch !== " ") return false;
      }
      return true;
    }

    function splitRow(line) {
      const trimmed = line.trim().slice(1);
      const body = trimmed.endsWith("|") ? trimmed.slice(0, -1) : trimmed;
      return body.split("|").map((cell) => cell.trim());
    }

    function stripHtmlComments(text) {
      return String(text == null ? "" : text).replace(/<!--[\s\S]*?-->/g, (match) => match.split("").map((ch) => (ch === NL ? NL : "")).join(""));
    }

    function renderMarkdown(text, options) {
      const opts = options || {};
      const lines = splitLines(stripHtmlComments(text));
      const blocks = [];
      let index = 0;
      let key = 0;
      while (index < lines.length) {
        const line = lines[index];
        const lineNo = index + 1;
        if (line.trim().length === 0) { index += 1; continue; }
        if (line.slice(0, 3) === BLOCK_FENCE) {
          const info = line.slice(3).trim();
          const body = [];
          index += 1;
          while (index < lines.length && lines[index].slice(0, 3) !== BLOCK_FENCE) { body.push(lines[index]); index += 1; }
          index += 1;
          blocks.push(h("div", { key: "f" + String(key), className: "dmp-codeblock", "data-line": lineNo },
            info ? h("div", { className: "dmp-codeblock-info" }, info) : null,
            h("pre", { className: "dmp-pre" }, body.join(NL))));
          key += 1;
          continue;
        }
        if (line[0] === "#") {
          const match = /^(#+)[ ]+(.*)$/.exec(line);
          if (match) {
            const depth = Math.min(6, match[1].length);
            blocks.push(h("h" + String(depth + 1), { key: "h" + String(key), className: "dmp-h dmp-h" + String(depth), "data-line": lineNo },
              inlineNodes(match[2], "h" + String(key) + "-", opts.onWiki)));
            key += 1;
            index += 1;
            continue;
          }
        }
        if (line.trim() === BN3 || line.trim() === "***") {
          blocks.push(h("hr", { key: "r" + String(key), className: "dmp-hr" }));
          key += 1;
          index += 1;
          continue;
        }
        if (line.trim()[0] === "|" && index + 1 < lines.length && isTableSeparator(lines[index + 1])) {
          const head = splitRow(line);
          index += 2;
          const rows = [];
          while (index < lines.length && lines[index].trim()[0] === "|") { rows.push(splitRow(lines[index])); index += 1; }
          blocks.push(h("table", { key: "t" + String(key), className: "dmp-table", "data-line": lineNo },
            h("thead", null, h("tr", null, head.map((cell, i) => h("th", { key: "th" + String(i) }, inlineNodes(cell, "th" + String(i) + "-", opts.onWiki))))),
            h("tbody", null, rows.map((row, r) => h("tr", { key: "tr" + String(r) },
              row.map((cell, c) => h("td", { key: "td" + String(c) }, inlineNodes(cell, "td" + String(r) + "-" + String(c) + "-", opts.onWiki))))))));
          key += 1;
          continue;
        }
        if (line.trim()[0] === ">") {
          const body = [];
          while (index < lines.length && lines[index].trim()[0] === ">") {
            body.push(lines[index].trim().slice(1).trim());
            index += 1;
          }
          blocks.push(h("blockquote", { key: "q" + String(key), className: "dmp-quote", "data-line": lineNo },
            inlineNodes(body.join(" "), "q" + String(key) + "-", opts.onWiki)));
          key += 1;
          continue;
        }
        const bullet = /^[ ]*([-*+])[ ]+(.*)$/.exec(line);
        if (bullet) {
          const items = [];
          while (index < lines.length) {
            const item = /^[ ]*([-*+])[ ]+(.*)$/.exec(lines[index]);
            if (!item) break;
            items.push(item[2]);
            index += 1;
          }
          blocks.push(h("ul", { key: "u" + String(key), className: "dmp-ul", "data-line": lineNo },
            items.map((item, i) => h("li", { key: "li" + String(i) }, inlineNodes(item, "u" + String(key) + "-" + String(i) + "-", opts.onWiki)))));
          key += 1;
          continue;
        }
        const ordered = /^[ ]*([0-9]+)[.)][ ]+(.*)$/.exec(line);
        if (ordered) {
          const items = [];
          while (index < lines.length) {
            const item = /^[ ]*([0-9]+)[.)][ ]+(.*)$/.exec(lines[index]);
            if (!item) break;
            items.push(item[2]);
            index += 1;
          }
          blocks.push(h("ol", { key: "o" + String(key), className: "dmp-ol", "data-line": lineNo },
            items.map((item, i) => h("li", { key: "li" + String(i) }, inlineNodes(item, "o" + String(key) + "-" + String(i) + "-", opts.onWiki)))));
          key += 1;
          continue;
        }
        const paragraph = [];
        const startLine = lineNo;
        while (index < lines.length && lines[index].trim().length && !/^#{1,6}[ ]/.test(lines[index]) && lines[index].slice(0, 3) !== BLOCK_FENCE && lines[index].trim()[0] !== "|" && lines[index].trim()[0] !== ">" && !/^[ ]*[-*+][ ]+/.test(lines[index]) && !/^[ ]*[0-9]+[.)][ ]+/.test(lines[index])) {
          paragraph.push(lines[index].trim());
          index += 1;
        }
        if (paragraph.length === 0) { index += 1; continue; }
        blocks.push(h("p", { key: "p" + String(key), className: "dmp-p", "data-line": startLine },
          inlineNodes(paragraph.join(" "), "p" + String(key) + "-", opts.onWiki)));
        key += 1;
      }
      return blocks;
    }

    /* --------------------------------------------------------- highlighting */

    function termsOf(query) {
      const text = String(query || "").trim();
      if (!text) return [];
      const out = [];
      const push = (value) => {
        const trimmed = String(value || "").trim();
        if (trimmed.length < 2) return;
        if (out.indexOf(trimmed) === -1) out.push(trimmed);
      };
      push(text);
      for (const part of text.split(/[ ]+/)) {
        push(part);
        if (part.length > 3 && /[^ -~]/.test(part)) {
          for (let i = 0; i + 2 <= part.length; i += 1) push(part.slice(i, i + 2));
        }
      }
      out.sort((left, right) => right.length - left.length);
      return out.slice(0, 24);
    }

    function firstHit(text, terms) {
      const lower = String(text || "").toLowerCase();
      let best = -1;
      for (const term of terms) {
        const at = lower.indexOf(term.toLowerCase());
        if (at !== -1 && (best === -1 || at < best)) best = at;
      }
      return best;
    }

    function clipAround(text, terms, limit) {
      const source = String(text || "");
      const size = typeof limit === "number" ? limit : 600;
      if (source.length <= size) return { text: source, clipped: false, head: false, tail: false };
      const hit = firstHit(source, terms);
      if (hit === -1) return { text: source.slice(0, size), clipped: true, head: false, tail: true };
      const start = Math.max(0, hit - Math.floor(size / 3));
      const end = Math.min(source.length, start + size);
      return { text: source.slice(start, end), clipped: true, head: start > 0, tail: end < source.length };
    }

    function highlight(text, terms) {
      const source = String(text == null ? "" : text);
      const list = terms || [];
      if (!list.length) return [source];
      const lower = source.toLowerCase();
      const nodes = [];
      let index = 0;
      let key = 0;
      while (index < source.length) {
        let best = -1;
        let bestLength = 0;
        for (const term of list) {
          const at = lower.indexOf(term.toLowerCase(), index);
          if (at === -1) continue;
          if (best === -1 || at < best || (at === best && term.length > bestLength)) { best = at; bestLength = term.length; }
        }
        if (best === -1) { nodes.push(source.slice(index)); break; }
        if (best > index) nodes.push(source.slice(index, best));
        nodes.push(h("mark", { key: "m" + String(key), className: "dmp-mark" }, source.slice(best, best + bestLength)));
        key += 1;
        index = best + bestLength;
      }
      return nodes;
    }

    function scoreParts(scores) {
      const vector = Number(scores && scores.vector);
      const keyword = Number(scores && scores.keyword);
      const fused = Number(scores && scores.score);
      const hasVector = Number.isFinite(vector) && vector > 0;
      const hasKeyword = Number.isFinite(keyword) && keyword > 0;
      return {
        vector: Number.isFinite(vector) ? vector : 0,
        keyword: Number.isFinite(keyword) ? keyword : 0,
        fused: Number.isFinite(fused) ? fused : 0,
        hasVector,
        hasKeyword,
        source: hasVector && hasKeyword ? "hybrid" : hasVector ? "vector" : hasKeyword ? "keyword" : "unknown",
      };
    }

    const SOURCE_LABEL = { hybrid: T.fromHybrid, vector: T.fromVector, keyword: T.fromKeyword, unknown: T.fromUnknown };

    /** 三档暖色徽标：同一色相、按明度阶梯区分（混合最深 → 关键词最浅）。检索卡与索引「命中来源」表共用这一处。 */
    function sourceTone(source) {
      if (source === "hybrid") return "badge-hybrid";
      if (source === "vector") return "badge-vector";
      if (source === "keyword") return "badge-keyword";
      return "muted";
    }

    /* ----------------------------------------------------------- ui pieces */

    function Chip(props) {
      const tone = props.tone ? " dmp-chip-" + props.tone : "";
      return h("span", { className: "dmp-chip" + tone, title: props.title || undefined, onClick: props.onClick, role: props.onClick ? "button" : undefined, tabIndex: props.onClick ? 0 : undefined }, props.children);
    }

    function Notice(props) {
      return h("div", { className: "dmp-notice" + (props.tone ? " dmp-notice-" + props.tone : "") },
        h("span", { className: "dmp-notice-text" }, props.text),
        props.onRetry ? h("button", { type: "button", className: "dmp-btn dmp-btn-small", onClick: props.onRetry }, T.retry) : null);
    }

    function Spinner(props) {
      return h("span", { className: "dmp-spinner", "aria-hidden": "true" }, props.label || "");
    }

    function EmptyState(props) {
      return h("div", { className: "dmp-empty" }, h("div", { className: "dmp-empty-title" }, props.title), props.hint ? h("div", { className: "dmp-empty-hint" }, props.hint) : null);
    }

    function StatCard(props) {
      return h("button", { type: "button", className: "dmp-stat" + (props.onClick ? " dmp-stat-link" : ""), onClick: props.onClick },
        h("span", { className: "dmp-stat-value" }, props.value),
        h("span", { className: "dmp-stat-label" }, props.label));
    }

    function Tabs(props) {
      return h("div", { className: "dmp-tabs", role: "tablist" },
        props.tabs.map((tab) => h("button", {
          key: tab.id,
          type: "button",
          role: "tab",
          "aria-selected": props.active === tab.id,
          className: "dmp-tab" + (props.active === tab.id ? " active" : ""),
          onClick: () => props.onChange(tab.id),
        }, tab.label, tab.badge != null ? h("span", { className: "dmp-tab-badge" }, String(tab.badge)) : null)));
    }

    function SourceView(props) {
      const lines = splitLines(props.text);
      const from = props.from || 0;
      const to = props.to || 0;
      return h("div", { className: "dmp-source" },
        lines.length === 0 ? h("div", { className: "dmp-empty-hint" }, "（空文件）") : lines.map((line, index) => {
          const lineNo = index + 1;
          const hit = from > 0 && lineNo >= from && lineNo <= to;
          return h("div", {
            className: "dmp-source-line" + (hit ? " dmp-source-hit" : ""),
            key: "l" + String(lineNo),
            "data-line": lineNo,
          },
            h("span", { className: "dmp-gutter" }, String(lineNo)),
            h("span", { className: "dmp-source-text" }, line.length ? line : " "));
        }));
    }

    /* ------------------------------------------------------------- panel */

    function MemoryPanel(props) {
      const options = props || {};
      const storeRef = React.useRef(null);
      if (storeRef.current === null) storeRef.current = options.store || createStore();
      const store = storeRef.current;
      const snapshot = React.useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot);

      const [tab, setTab] = React.useState(options.initialTab || "overview");
      React.useEffect(() => {
        if (store.getSnapshot().spaces.status === "idle") void store.loadSpaces();
        const onFocus = () => void store.loadSpaces(true);
        if (typeof window !== "undefined") window.addEventListener?.("focus", onFocus);
        return () => { if (typeof window !== "undefined") window.removeEventListener?.("focus", onFocus); };
      }, [store]);

      // Reset view-local state (including a previously opened note and search
      // text) synchronously with the selected space, not one paint later.
      return h(SpacePanel, { key: snapshot.selection, options, store, snapshot, tab, setTab });
    }

    function SpacePanel({ options, store, snapshot, tab, setTab }) {
      const [filterText, setFilterText] = React.useState("");
      const [bucket, setBucket] = React.useState("");
      const [tag, setTag] = React.useState("");
      const [sort, setSort] = React.useState("recent");
      const [selected, setSelected] = React.useState(options.initialSelected || "");
      const [detailMode, setDetailMode] = React.useState(options.initialDetailMode || "body");
      const [focus, setFocus] = React.useState(null);
      const [query, setQuery] = React.useState("");
      const [savedQuery, setSavedQuery] = React.useState("");
      const [detailState, setDetailState] = React.useState(() => {
        const cached = options.initialSelected ? store.peek(options.initialSelected) : null;
        return cached ? { status: "ready", path: options.initialSelected, error: "", note: cached } : { status: "idle", path: "", error: "", note: null };
      });
      const [copied, setCopied] = React.useState(false);
      const [expanded, setExpanded] = React.useState({});
      const [hotFocus, setHotFocus] = React.useState("");
      const [graphCenter, setGraphCenter] = React.useState(options.initialGraphCenter || "");
      const [graphHistory, setGraphHistory] = React.useState([]);
      const seqRef = React.useRef(0);
      const sourceRef = React.useRef(null);

      const notes = React.useMemo(() => {
        const list = [];
        for (const path of snapshot.paths) {
          const note = snapshot.notes.get(path);
          if (note) list.push(note);
        }
        return list;
      }, [snapshot.paths, snapshot.notes]);

      const buckets = React.useMemo(() => {
        const map = new Map();
        for (const note of notes) {
          const entry = map.get(note.bucket) || { name: note.bucket, group: note.group, count: 0, last: 0 };
          entry.count += 1;
          if (note.mtimeMs > entry.last) entry.last = note.mtimeMs;
          map.set(note.bucket, entry);
        }
        return Array.from(map.values()).sort((left, right) => (left.group === right.group ? (left.name < right.name ? -1 : 1) : (left.group < right.group ? -1 : 1)));
      }, [notes]);

      const tagCounts = React.useMemo(() => {
        const map = new Map();
        for (const note of notes) for (const name of note.tags) map.set(name, (map.get(name) || 0) + 1);
        return Array.from(map.entries()).map((pair) => ({ name: pair[0], count: pair[1] })).sort((left, right) => right.count - left.count || (left.name < right.name ? -1 : 1));
      }, [notes]);

      const graph = React.useMemo(() => buildLinkGraph(snapshot.paths, notes), [snapshot.paths, notes]);

      const hotData = snapshot.hot.data;
      const hotRefs = React.useMemo(() => {
        const map = new Map();
        const list = hotData && Array.isArray(hotData.public) ? hotData.public : [];
        for (const fact of list) {
          for (const source of Array.isArray(fact.sources) ? fact.sources : []) {
            const path = graph.resolve(String(source));
            if (!path) continue;
            if (!map.has(path)) map.set(path, []);
            map.get(path).push(fact.id);
          }
        }
        return map;
      }, [hotData, graph]);

      const hubs = React.useMemo(() => notes
        .map((note) => ({ note, degree: graph.degree(note.path) }))
        .filter((entry) => entry.degree > 0)
        .sort((left, right) => right.degree - left.degree)
        .slice(0, 10), [notes, graph]);

      const visible = React.useMemo(() => {
        const needle = filterText.trim().toLowerCase();
        const list = notes.filter((note) => {
          if (bucket && note.bucket !== bucket) return false;
          if (tag && note.tags.indexOf(tag) === -1) return false;
          if (!needle) return true;
          if (note.path.toLowerCase().indexOf(needle) !== -1) return true;
          if (note.title.toLowerCase().indexOf(needle) !== -1) return true;
          if (note.slug && note.slug.toLowerCase().indexOf(needle) !== -1) return true;
          if (note.summary.toLowerCase().indexOf(needle) !== -1) return true;
          return note.tags.some((name) => name.toLowerCase().indexOf(needle) !== -1);
        });
        const sorted = list.slice();
        if (sort === "title") sorted.sort((left, right) => (left.title < right.title ? -1 : left.title > right.title ? 1 : 0));
        else if (sort === "path") sorted.sort((left, right) => (left.path < right.path ? -1 : 1));
        else sorted.sort((left, right) => right.mtimeMs - left.mtimeMs);
        return sorted;
      }, [notes, filterText, bucket, tag, sort]);

      React.useEffect(() => {
        const path = selected;
        if (!path) { setDetailState({ status: "idle", path: "", error: "", note: null }); return; }
        const seq = seqRef.current + 1;
        seqRef.current = seq;
        const cached = store.peek(path);
        if (cached) {
          setDetailState({ status: "ready", path, error: "", note: cached });
          return;
        }
        setDetailState({ status: "loading", path, error: "", note: null });
        store.ensureNote(path).then((note) => {
          if (seqRef.current !== seq) return;
          setDetailState({ status: "ready", path, error: "", note });
        }).catch((cause) => {
          if (seqRef.current !== seq) return;
          setDetailState({ status: "error", path, error: messageOf(cause), note: null });
        });
      }, [selected, store]);

      React.useEffect(() => {
        if (!focus) return;
        const root = sourceRef.current;
        if (!root) return;
        const marks = root.querySelectorAll("[data-line]");
        let best = null;
        let bestLine = Number.POSITIVE_INFINITY;
        for (const node of marks) {
          const line = Number(node.getAttribute("data-line"));
          if (!Number.isFinite(line)) continue;
          if (line >= focus.from && line < bestLine) { best = node; bestLine = line; }
        }
        if (best === null) best = marks.length ? marks[marks.length - 1] : null;
        if (best && typeof best.scrollIntoView === "function") best.scrollIntoView({ block: "center" });
      }, [focus, detailMode, detailState.path, detailState.status]);

      const openNote = React.useCallback((path, options) => {
        const opts = options || {};
        seqRef.current += 1;
        setSelected(path);
        setCopied(false);
        setFocus(opts.focus || null);
        setDetailMode(opts.mode || (opts.focus ? "source" : "body"));
      }, []);

      const resolveWiki = React.useCallback((target) => {
        const cleaned = String(target || "").split("#")[0].trim();
        if (!cleaned) return;
        const direct = snapshot.notes.has(cleaned) ? cleaned : "";
        if (direct) { openNote(direct); setTab("notes"); return; }
        const suffix = cleaned.replace(/^[.][/]/, "");
        let candidate = "";
        for (const path of snapshot.paths) {
          if (path === suffix || path.endsWith("/" + suffix) || path === suffix + ".md") { candidate = path; break; }
        }
        if (candidate) { openNote(candidate); setTab("notes"); return; }
        setQuery(cleaned);
        setTab("search");
        void store.runSearch(cleaned);
        setSavedQuery(cleaned);
      }, [snapshot.notes, snapshot.paths, openNote, setTab, store]);

      const submitSearch = React.useCallback((value) => {
        const text = String(value == null ? query : value).trim();
        if (!text) return;
        setQuery(text);
        setSavedQuery(text);
        setTab("search");
        void store.runSearch(text);
      }, [query, setTab, store]);

      const refreshAll = React.useCallback(() => {
        void store.loadSpaces();
      }, [store]);

      React.useEffect(() => {
        if (tab === "status" && snapshot.space && (snapshot.diag.status === "idle" || snapshot.diag.space !== snapshot.space)) void store.loadDiagnostics();
      }, [tab, snapshot.space, snapshot.diag.space, snapshot.diag.status, store]);

      const pickSpace = React.useCallback((id) => {
        void store.setSpace(id);
      }, [store]);

      const centerOn = React.useCallback((path) => {
        if (!path) return;
        openNote(path, { mode: "links" });
        setTab("notes");
      }, [openNote, setTab]);

      const graphBack = React.useCallback(() => {
        setGraphHistory((list) => {
          if (!list.length) return list;
          setGraphCenter(list[list.length - 1]);
          return list.slice(0, -1);
        });
      }, []);

      const openHot = React.useCallback((id) => {
        setHotFocus(id);
        setTab("hot");
      }, [setTab]);

      const copyPath = React.useCallback((path) => {
        const clipboard = typeof navigator !== "undefined" ? navigator.clipboard : undefined;
        if (!clipboard || typeof clipboard.writeText !== "function") return;
        clipboard.writeText(path).then(() => {
          setCopied(true);
          setTimeout(() => setCopied(false), 1200);
        }).catch(() => undefined);
      }, []);

      /* --------------------------------------------------------- header */

      const indexReady = snapshot.indexStatus === "ready";
      const progressText = snapshot.indexStatus === "loading"
        ? T.loadingIndex + " " + String(snapshot.indexLoaded) + "/" + String(snapshot.indexTotal)
        : null;

      const header = h("header", { className: "dmp-head" },
        h("div", { className: "dmp-head-main" },
          h("div", { className: "dmp-head-title" },
            h("h2", { className: "dmp-title" }, T.title),
            h("span", { className: "dmp-head-sub" }, T.subtitle)),
          h("div", { className: "dmp-head-tools" },
            progressText ? h("span", { className: "dmp-progress" }, h(Spinner, null), progressText) : null,
            h("label", { className: "dmp-space" },
              h("span", { className: "dmp-space-label" }, T.spaceLabel),
              h("select", {
                className: "dmp-select dmp-space-select",
                value: snapshot.space,
                disabled: snapshot.spaces.status !== "ready" || !snapshot.spaces.enabled || snapshot.spaces.list.length === 0,
                onChange: (event) => pickSpace(event.target.value),
                "aria-label": T.spaceLabel,
              },
                !snapshot.space ? h("option", { value: "" }, snapshot.spaces.status === "loading" ? T.spaceLoading : T.spacePick) : null,
                snapshot.spaces.list.map((item) => h("option", { key: item.id, value: item.id, title: item.root + " · " + item.endpoint }, item.label)))),
            h("button", { type: "button", className: "dmp-btn", onClick: refreshAll }, T.refreshAll))),
        snapshot.spaces.status === "ready" && !snapshot.spaces.enabled ? h(Notice, { tone: "error", text: T.spaceDisabled }) : null,
        snapshot.spaces.error ? h(Notice, { tone: "error", text: snapshot.spaces.error, onRetry: refreshAll }) : null,
        h(Tabs, {
          active: tab,
          onChange: (next) => setTab(next),
          tabs: [
            { id: "overview", label: T.tabOverview, badge: snapshot.paths.length || null },
            { id: "hot", label: T.tabHot, badge: hotData ? (hotData.persona.length + hotData.rules.length) : null },
            { id: "notes", label: T.tabNotes, badge: notes.length || null },
            { id: "search", label: T.tabSearch, badge: snapshot.search.status === "ready" ? snapshot.search.results.length : null },
            { id: "index", label: T.tabIndex, badge: null },
            { id: "status", label: T.tabStatus, badge: null },
          ],
        }));

      /* -------------------------------------------------------- overview */

      const lastWrite = notes.reduce((acc, note) => (note.mtimeMs > acc ? note.mtimeMs : acc), 0);
      const overviewView = h("div", { className: "dmp-scroll dmp-overview" },
        snapshot.listStatus === "error"
          ? h(Notice, { tone: "error", text: T.errorPrefix + snapshot.listError, onRetry: () => void store.loadList() })
          : null,
        snapshot.listStatus === "loading" && snapshot.paths.length === 0
          ? h("div", { className: "dmp-loading" }, h(Spinner, null), T.loadingFiles)
          : null,
        snapshot.listStatus === "ready" && snapshot.paths.length === 0
          ? h(EmptyState, { title: T.noFiles, hint: "ReMe 工作区目录下没有 md / markdown / txt / yaml 文件。" })
          : null,
        snapshot.paths.length
          ? h("div", { className: "dmp-statrow" },
              h(StatCard, { value: String(notes.length), label: T.overviewFiles }),
              h(StatCard, { value: String(buckets.length), label: T.overviewBuckets }),
              h(StatCard, { value: String(tagCounts.length), label: T.overviewTags }),
              h(StatCard, { value: lastWrite ? formatRelative(lastWrite) : "—", label: T.overviewLast }))
          : null,
        snapshot.paths.length
          ? h("div", { className: "dmp-grid" },
              h("div", { className: "dmp-col" },
                h(BucketCard, { buckets: buckets, bucket: bucket, onPick: (name) => { setBucket(name); setTab("notes"); } }),
                h(TagCloudCard, { tagCounts: tagCounts, tag: tag, onPick: (name) => { setTag(name); setTab("notes"); } })),
              h("div", { className: "dmp-col" },
                h(HotSummaryCard, { hot: snapshot.hot, onPick: openHot, onRetry: () => void store.loadHot() }),
                h(HubCard, { hubs: hubs, edges: graph.edges, pending: !indexReady, onOpen: (path) => centerOn(path) }),
                h(RecentCard, { notes: notes, onOpen: (path) => { openNote(path); setTab("notes"); } })))
          : null);

      /* ----------------------------------------------------------- notes */

      const listCard = h("div", { className: "dmp-listpane" },
        h("div", { className: "dmp-filters" },
          h("input", {
            className: "dmp-input",
            value: filterText,
            placeholder: T.filterText,
            onChange: (event) => setFilterText(event.target.value),
            "aria-label": T.filterText,
          }),
          h("div", { className: "dmp-filter-row" },
            h("select", { className: "dmp-select", value: bucket, onChange: (event) => setBucket(event.target.value), "aria-label": T.columnBucket },
              h("option", { value: "" }, T.bucketAll + " (" + String(notes.length) + ")"),
              buckets.map((entry) => h("option", { key: entry.name, value: entry.name }, entry.name + " (" + String(entry.count) + ")"))),
            h("select", { className: "dmp-select", value: tag, onChange: (event) => setTag(event.target.value), "aria-label": T.tagAll },
              h("option", { value: "" }, T.tagAll),
              tagCounts.map((entry) => h("option", { key: entry.name, value: entry.name }, entry.name + " (" + String(entry.count) + ")"))),
            h("select", { className: "dmp-select", value: sort, onChange: (event) => setSort(event.target.value), "aria-label": T.sortRecent },
              h("option", { value: "recent" }, T.sortRecent),
              h("option", { value: "title" }, T.sortTitle),
              h("option", { value: "path" }, T.sortPath)))),
        h("div", { className: "dmp-list-meta" },
          h("span", null, String(visible.length) + " / " + String(notes.length) + " " + T.count),
          snapshot.indexStatus === "loading" ? h("span", { className: "dmp-hint-inline" }, T.notesLoading) : null,
          bucket || tag || filterText.trim()
            ? h("button", { type: "button", className: "dmp-link-btn", onClick: () => { setFilterText(""); setBucket(""); setTag(""); } }, "清除筛选")
            : null),
        h("div", { className: "dmp-list" },
          snapshot.listStatus === "error"
            ? h(Notice, { tone: "error", text: T.errorPrefix + snapshot.listError, onRetry: () => void store.loadList() })
            : null,
          snapshot.listStatus === "loading" && notes.length === 0
            ? h("div", { className: "dmp-loading" }, h(Spinner, null), T.loadingFiles)
            : null,
          snapshot.listStatus === "ready" && notes.length === 0
            ? h(EmptyState, { title: T.noFiles, hint: "ReMe 工作区目录下没有可显示的笔记。" })
            : null,
          notes.length > 0 && visible.length === 0
            ? h(EmptyState, { title: "没有匹配的笔记", hint: "当前筛选条件下 0 条，清除筛选可看到全部 " + String(notes.length) + " 条。" })
            : null,
          visible.map((note) => h("div", {
            key: note.path,
            role: "button",
            tabIndex: 0,
            className: "dmp-note" + (selected === note.path ? " active" : ""),
            onClick: () => openNote(note.path),
            onKeyDown: (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); openNote(note.path); } },
            title: note.path,
          },
            h("span", { className: "dmp-note-title" }, note.title),
            note.summary ? h("span", { className: "dmp-note-summary" }, note.summary) : null,
            h("span", { className: "dmp-note-meta" },
              h("span", { className: "dmp-note-path" }, note.bucket),
              note.kind ? h("span", { className: "dmp-note-kind" }, note.kind) : null,
              graph.degree(note.path) ? h("span", { className: "dmp-note-links", title: T.linksOut + " + " + T.linksBack }, "↔ " + String(graph.degree(note.path))) : null,
              hotRefs.has(note.path) ? h("span", { className: "dmp-note-kind", title: T.hotRefs }, T.hotTitle + " " + hotRefs.get(note.path).join("/")) : null,
              h("span", null, formatRelative(note.mtimeMs))),
            note.tags.length
              ? h("span", { className: "dmp-note-tags" }, note.tags.slice(0, 4).map((name) => h(Chip, { key: name, onClick: (event) => { if (event) event.stopPropagation(); setTag(name); } }, name)))
              : null))));

      const detail = detailState.status === "ready" && detailState.note
        ? (() => {
            const note = detailState.note;
            const linksMode = detailMode === "links";
            const bodyMode = detailMode === "body" && !note.plain;
            const outs = graph.out.get(note.path) || wikiTargetsOf(note).map((link) => ({ target: link.target, path: graph.resolve(link.target), line: link.line, kind: graph.resolve(link.target) ? "note" : (/^session[/]/.test(link.target) ? "session" : "missing"), alias: link.alias }));
            const backs = graph.back.get(note.path) || [];
            const noteOuts = outs.filter((item) => item.kind === "note");
            const refs = hotRefs.get(note.path) || [];
            const linkCount = noteOuts.length + backs.length;
            return h("div", { className: "dmp-detail" },
              h("div", { className: "dmp-detail-head" },
                h("div", { className: "dmp-detail-titlerow" },
                  h("div", { className: "dmp-dtitle-wrap" },
                    h("h3", { className: "dmp-dtitle" }, note.title),
                    note.slug && note.slug !== note.title ? h("div", { className: "dmp-dslug" }, note.slug) : null),
                  h("div", { className: "dmp-detail-actions" },
                    h("button", { type: "button", className: "dmp-btn dmp-btn-small" + (bodyMode ? " active" : ""), onClick: () => setDetailMode("body"), disabled: note.plain }, T.tabBody),
                    h("button", { type: "button", className: "dmp-btn dmp-btn-small" + (!bodyMode && !linksMode ? " active" : ""), onClick: () => setDetailMode("source") }, T.tabSource),
                    h("button", { type: "button", className: "dmp-btn dmp-btn-small" + (linksMode ? " active" : ""), onClick: () => setDetailMode("links") }, T.linksTab + (linkCount ? " " + String(linkCount) : "")),
                    h("button", { type: "button", className: "dmp-btn dmp-btn-small", onClick: () => copyPath(note.path) }, copied ? T.copied : T.copyPath))),
                h("div", { className: "dmp-detail-meta" },
                  h("code", { className: "dmp-path" }, note.path),
                  note.kind ? h(Chip, { tone: "muted" }, note.kind) : null,
                  h(Chip, { tone: "muted" }, String(note.lineCount) + " " + T.lines),
                  h(Chip, { tone: "muted" }, formatTime(note.mtimeMs)),
                  h(Chip, { tone: "muted" }, formatBytes(note.size))),
                h("div", { className: "dmp-linkstrip" },
                  h("button", { type: "button", className: "dmp-linkstat", onClick: () => setDetailMode("links") }, T.linksOut + " " + String(noteOuts.length)),
                  h("button", { type: "button", className: "dmp-linkstat", onClick: () => setDetailMode("links") }, T.linksBack + " " + String(backs.length) + (indexReady ? "" : "+")),
                  refs.map((id) => h(Chip, { key: id, tone: "accent", title: T.hotRefs, onClick: () => openHot(id) }, T.hotTitle + " " + id))),
                note.tags.length ? h("div", { className: "dmp-detail-tags" }, note.tags.map((name) => h(Chip, { key: name, tone: tag === name ? "accent" : undefined, onClick: () => { setTag(name); setTab("notes"); } }, name))) : null,
                focus && !linksMode ? h("div", { className: "dmp-hitbar" },
                  h("span", null, T.hitRange + " " + String(focus.from) + "–" + String(focus.to) + " " + T.lines),
                  h("button", { type: "button", className: "dmp-link-btn", onClick: () => setFocus(null) }, "清除高亮")) : null),
              h("div", { className: "dmp-detail-body", ref: (node) => { sourceRef.current = node; } },
                linksMode
                  ? h(LinksView, {
                      note, outs, backs, notesMap: snapshot.notes, allNotes: notes, indexReady, refs, hot: hotData,
                      onOpen: (path, line) => openNote(path, line ? { focus: { from: line, to: line }, mode: "source" } : { mode: "links" }),
                      onHot: openHot,
                      onGraph: () => centerOn(note.path),
                      onLine: (line) => { setFocus({ from: line, to: line }); setDetailMode("source"); },
                    })
                  : bodyMode
                    ? renderMarkdown(stripHtmlComments(note.body || note.text), { onWiki: resolveWiki })
                    : h(SourceView, { text: note.text, from: focus ? focus.from : 0, to: focus ? focus.to : 0 })));
          })()
        : detailState.status === "loading"
          ? h("div", { className: "dmp-detail" }, h("div", { className: "dmp-loading" }, h(Spinner, null), "正在读取 " + detailState.path))
          : detailState.status === "error"
            ? h("div", { className: "dmp-detail" }, h(Notice, { tone: "error", text: T.errorPrefix + detailState.error, onRetry: () => { const path = detailState.path; setSelected(""); setTimeout(() => setSelected(path), 0); } }))
            : h("div", { className: "dmp-detail dmp-detail-empty" }, h(EmptyState, { title: T.selectNote, hint: "左侧是笔记列表，可先按桶或标签筛选。" }));

      const [graphCollapsed, setGraphCollapsed] = React.useState(false);
      const [graphBig, setGraphBig] = React.useState(false);
      const graphNote = detailState.status === "ready" ? detailState.note : null;
      const noteGraphProps = {
        note: graphNote, graph, notesMap: snapshot.notes, indexReady,
        onOpen: (path) => openNote(path, { mode: detailMode === "links" ? "links" : "body" }),
        onOpenCenter: () => setDetailMode("body"),
      };
      const notesView = h("div", { className: "dmp-scroll dmp-notesview" },
        h(NoteGraphCard, Object.assign({}, noteGraphProps, {
          collapsed: graphCollapsed,
          onToggle: () => setGraphCollapsed(!graphCollapsed),
          onExpand: () => setGraphBig(true),
        })),
        h("div", { className: "dmp-split dmp-split-tall" }, listCard, detail),
        graphBig && graphNote
          ? h(GraphOverlay, { title: graphNote.title + " · " + T.linksGraph, hint: "点节点切换到那条笔记", onClose: () => setGraphBig(false) },
              h(NoteGraphBig, Object.assign({}, noteGraphProps)))
          : null);

      /* ---------------------------------------------------------- search */

      const searchState = snapshot.search;
      const searchTerms = termsOf(searchState.query || savedQuery);
      const searchView = h("div", { className: "dmp-scroll dmp-searchview" },
        h("form", {
          className: "dmp-searchform",
          onSubmit: (event) => { event.preventDefault(); submitSearch(); },
        },
          h("input", {
            className: "dmp-input dmp-input-large",
            value: query,
            placeholder: T.searchPlaceholder,
            onChange: (event) => setQuery(event.target.value),
            "aria-label": T.search,
          }),
          h("button", { type: "submit", className: "dmp-btn dmp-btn-primary", disabled: searchState.status === "loading" }, searchState.status === "loading" ? T.searching : T.search)),
        searchState.status === "idle" ? h(EmptyState, { title: T.emptyQuery, hint: "结果会显示片段、路径、起止行，以及命中的来源（BM25 / 向量 / 混合）与分数。" }) : null,
        searchState.status === "loading" ? h("div", { className: "dmp-loading" }, h(Spinner, null), T.searching) : null,
        searchState.status === "error" ? h(Notice, { tone: "error", text: T.errorPrefix + searchState.error, onRetry: () => submitSearch(searchState.query || query) }) : null,
        searchState.status === "ready"
          ? h("div", { className: "dmp-searchresult" },
              h("div", { className: "dmp-searchhead" },
                h("span", { className: "dmp-query" }, "“" + searchState.query + "”"),
                h("span", { className: "dmp-hint-inline" },
                  T.searchSummary + " " + String(searchState.results.length) + " " + T.count
                  + (searchState.counts ? " · BM25 " + String(searchState.counts.keyword) + " · " + T.fromVector + " " + String(searchState.counts.vector) : "")
                  + (searchState.counts && searchState.counts.hybrid ? " · 混合排序" : ""))),
              searchState.results.length === 0
                ? h(EmptyState, {
                    title: T.noMatch,
                    hint: searchState.empty && searchState.empty.message
                      ? String(searchState.empty.message)
                      : "ReMe 没有返回任何片段；换一个关键词，或到「笔记」里按标签浏览。",
                  })
                : searchState.results.map((item, index) => {
                    const parts = scoreParts(item.scores);
                    const text = typeof item.text === "string" ? item.text : "";
                    const clip = clipAround(text, searchTerms, 700);
                    const key = (item.path || "") + "-" + String(item.start_line) + "-" + String(index);
                    const isOpen = Boolean(expanded[key]);
                    return h("article", { className: "dmp-hit", key },
                      h("div", { className: "dmp-hit-head" },
                        h("button", {
                          type: "button",
                          className: "dmp-hit-path",
                          title: "在笔记中定位到 " + String(item.start_line) + "–" + String(item.end_line) + " 行",
                          onClick: () => {
                            openNote(item.path, { focus: { from: item.start_line, to: item.end_line }, mode: "source" });
                            setTab("notes");
                          },
                        }, String(item.path) + ":" + String(item.start_line) + "-" + String(item.end_line)),
                        h(Chip, { tone: sourceTone(parts.source), title: "命中来源：" + SOURCE_LABEL[parts.source] }, SOURCE_LABEL[parts.source]),
                        parts.hasKeyword ? h(Chip, { tone: "muted", title: "BM25 关键词分数" }, T.scoreKeyword + " " + formatScore(parts.keyword, 2)) : null,
                        parts.hasVector ? h(Chip, { tone: "muted", title: "向量相似度" }, T.scoreVector + " " + formatScore(parts.vector, 4)) : null,
                        h(Chip, { tone: "muted", title: "融合分数（RRF）" }, T.scoreFused + " " + formatScore(parts.fused, 4))),
                      h("div", { className: "dmp-hit-body" + (isOpen ? " open" : "") },
                        h("pre", { className: "dmp-hit-text" }, highlight(clip.text, searchTerms), clip.clipped ? "…" : "")),
                      h("div", { className: "dmp-hit-foot" },
                        clip.clipped
                          ? h("button", { type: "button", className: "dmp-link-btn", onClick: () => setExpanded({ ...expanded, [key]: !isOpen }) }, isOpen ? T.collapseSnippet : T.expandSnippet)
                          : null,
                        h("button", {
                          type: "button",
                          className: "dmp-link-btn",
                          onClick: () => { openNote(item.path, { focus: { from: item.start_line, to: item.end_line }, mode: "source" }); setTab("notes"); },
                        }, "定位到第 " + String(item.start_line) + " 行")));
                  }))
          : null);

      /* ----------------------------------------------------------- index */

      const totalLines = notes.reduce((acc, note) => acc + note.lineCount, 0);
      const totalBytes = notes.reduce((acc, note) => acc + note.size, 0);
      const indexView = h("div", { className: "dmp-scroll dmp-indexview" },
        h("div", { className: "dmp-statrow" },
          h(StatCard, { value: String(notes.length), label: T.indexEntries }),
          h(StatCard, { value: String(buckets.length), label: T.overviewBuckets }),
          h(StatCard, { value: String(tagCounts.length), label: T.overviewTags }),
          h(StatCard, { value: String(totalLines), label: T.indexTotalLines }),
          h(StatCard, { value: formatBytes(totalBytes), label: T.indexTotalBytes })),
        h(ProvenanceCard, { search: searchState, onOpen: (item) => { openNote(item.path, { focus: { from: item.start_line, to: item.end_line }, mode: "source" }); setTab("notes"); } }),
        h(IndexTableCard, {
          notes: visible,
          total: notes.length,
          selected: selected,
          buckets: buckets,
          tagCounts: tagCounts,
          bucket: bucket,
          tag: tag,
          filterText: filterText,
          onBucket: setBucket,
          onTag: setTag,
          onFilter: setFilterText,
          onOpen: (path) => { openNote(path); setTab("notes"); },
        }));

      /* ---------------------------------------------------------- status */

      const diag = snapshot.diag;
      const diagData = diag.data || null;
      const health = diagData && diagData.health ? diagData.health : null;
      const healthInfo = health && health.metadata && health.metadata.health ? health.metadata.health : null;
      const memoryInfo = diagData && diagData.status && diagData.status.metadata && diagData.status.metadata.status ? diagData.status.metadata.status.memory || diagData.status.metadata.status : null;
      const spaceInfo = snapshot.spaces.list.find((item) => item.id === snapshot.space) || null;
      const componentRows = [];
      if (healthInfo && healthInfo.components && typeof healthInfo.components === "object") {
        for (const group of Object.keys(healthInfo.components)) {
          const instances = healthInfo.components[group] || {};
          for (const name of Object.keys(instances)) {
            const item = instances[name] || {};
            const facts = [];
            if (item.model_name) facts.push(String(item.model_name));
            if (item.dimensions) facts.push(String(item.dimensions) + " \u7ef4");
            if (item.n_chunks != null) facts.push(String(item.n_chunks) + " \u5757");
            if (item.n_chunks_with_embedding != null) facts.push(String(item.n_chunks_with_embedding) + " \u5df2\u5411\u91cf\u5316");
            if (item.n_nodes != null) facts.push(String(item.n_nodes) + " \u8282\u70b9");
            if (item.n_edges != null) facts.push(String(item.n_edges) + " \u8fb9");
            if (item.n_docs != null) facts.push(String(item.n_docs) + " \u6587\u6863");
            if (item.vocab_size != null) facts.push(String(item.vocab_size) + " \u8bcd");
            if (item.memory) facts.push(String(item.memory));
            componentRows.push(h("div", { className: "dmp-comp", key: group + "/" + name },
              h("span", { className: "dmp-comp-dot" + (item.is_healthy === false ? " bad" : item.is_started === false ? " idle" : " ok") }),
              h("span", { className: "dmp-comp-name" }, group + " \u00b7 " + name),
              h("span", { className: "dmp-comp-facts" }, facts.join(" \u00b7 ") || (item.is_started ? T.started || "\u5df2\u542f\u52a8" : "\u2014"))));
          }
        }
      }

      const statusView = h("div", { className: "dmp-scroll dmp-statusview" },
        h("div", { className: "dmp-hint-inline" }, T.diagHint),
        diag.status === "error" ? h(Notice, { tone: "error", text: T.errorPrefix + diag.error, onRetry: () => void store.loadDiagnostics() }) : null,
        diag.status === "loading" && !diagData ? h("div", { className: "dmp-loading" }, h(Spinner, null), T.diagTitle) : null,
        diagData
          ? h("div", { className: "dmp-grid dmp-grid-status" },
              h("div", { className: "dmp-col" },
                h("div", { className: "dmp-card" },
                  h("div", { className: "dmp-card-title" }, T.diagTitle + " \u00b7 " + (spaceInfo ? spaceInfo.label : snapshot.space),
                    h("button", { type: "button", className: "dmp-btn dmp-btn-small", onClick: () => void store.loadDiagnostics() }, T.refresh)),
                  h("div", { className: "dmp-kv" },
                    h("span", null, T.diagEndpoint), h("b", null, spaceInfo ? spaceInfo.endpoint : "\u2014"),
                    h("span", null, "\u76ee\u5f55"), h("b", null, spaceInfo ? spaceInfo.root : "\u2014"),
                    h("span", null, "健康状态"), h("b", { className: health && health.ok && healthInfo && healthInfo.healthy !== false ? "dmp-ok" : "dmp-bad" }, health && health.ok ? (healthInfo && healthInfo.healthy === false ? T.diagUnhealthy : T.diagHealthy) : (health ? health.error || T.diagUnhealthy : "\u2014")),
                    h("span", null, T.diagVersion), h("b", null, healthInfo && healthInfo.version ? String(healthInfo.version) : "\u2014"),
                    h("span", null, T.diagProcess), h("b", null, memoryInfo && memoryInfo.process_rss ? String(memoryInfo.process_rss) : "\u2014"),
                    h("span", null, "\u7ec4\u4ef6\u5185\u5b58"), h("b", null, memoryInfo && memoryInfo.components_total ? String(memoryInfo.components_total) : "\u2014"),
                    h("span", null, T.overviewFiles), h("b", null, String(snapshot.paths.length) + (snapshot.limited ? " " + T.limited : "")),
                    h("span", null, T.linksTab), h("b", null, String(graph.edges) + " \u6761\u7b14\u8bb0\u95f4\u94fe\u63a5")))),
              h("div", { className: "dmp-col" },
                h("div", { className: "dmp-card" },
                  h("div", { className: "dmp-card-title" }, T.diagComponents, h("span", { className: "dmp-card-title-hint" }, String(componentRows.length))),
                  componentRows.length ? h("div", { className: "dmp-comps" }, componentRows) : h("div", { className: "dmp-empty-hint" }, "\u670d\u52a1\u6ca1\u6709\u8fd4\u56de\u7ec4\u4ef6\u660e\u7ec6\u3002"))))
          : null);

      /* ------------------------------------------------------------- hot */

      const hotView = h(HotView, {
        hot: snapshot.hot,
        focus: hotFocus,
        onFocus: setHotFocus,
        onRetry: () => void store.loadHot(),
        resolve: graph.resolve,
        onOpen: (path) => { openNote(path); setTab("notes"); },
      });

      const graphView = h(GraphPage, {
        notes, notesMap: snapshot.notes, graph, hubs, hotRefs, indexReady,
        center: graphCenter || (selected && snapshot.notes.has(selected) ? selected : (hubs[0] ? hubs[0].note.path : "")),
        history: graphHistory,
        onBack: graphBack,
        onCenter: centerOn,
        onOpen: (path) => { openNote(path); setTab("notes"); },
        onHot: openHot,
      });

      const body = !snapshot.space ? h("div", { className: "dmp-empty-hint" }, snapshot.spaces.status === "loading" ? T.spaceLoading : T.spacePick)
        : tab === "overview" ? overviewView
        : tab === "hot" ? hotView
          : tab === "graph" ? graphView
          : tab === "notes" ? notesView
            : tab === "search" ? searchView
              : tab === "index" ? indexView
                : statusView;

      return h("section", { className: "dmp-root", "data-dsh-panel": NS }, header, h("div", { className: "dmp-content" }, body));
    }

/* ------------------------------------------------------- link views */

    function useSize(ref, fallbackWidth, fallbackHeight) {
      const [size, setSize] = React.useState({ width: fallbackWidth, height: fallbackHeight || 0 });
      React.useLayoutEffect(() => {
        const node = ref.current;
        if (!node) return undefined;
        const update = () => {
          const width = Math.floor(node.clientWidth);
          const height = Math.floor(node.clientHeight);
          if (width > 0) setSize((prev) => (prev.width === width && prev.height === height ? prev : { width, height }));
        };
        update();
        if (typeof ResizeObserver === "undefined") return undefined;
        const observer = new ResizeObserver(update);
        observer.observe(node);
        return () => observer.disconnect();
      }, [ref]);
      return size;
    }

    function textWidth(text) {
      let width = 0;
      for (const ch of String(text || "")) width += ch.charCodeAt(0) > 255 ? 12.5 : 7;
      return width;
    }

    function fitLabel(text, pixels) {
      const value = String(text || "");
      if (textWidth(value) <= pixels) return value;
      let out = "";
      let width = textWidth("\u2026");
      for (const ch of value) {
        const next = ch.charCodeAt(0) > 255 ? 12.5 : 7;
        if (width + next > pixels) break;
        out += ch;
        width += next;
      }
      return out + "\u2026";
    }

    function GraphOverlay(props) {
      const { onClose } = props;
      React.useEffect(() => {
        const onKey = (event) => { if (event.key === "Escape") onClose(); };
        if (typeof window !== "undefined" && window.addEventListener) window.addEventListener("keydown", onKey);
        return () => { if (typeof window !== "undefined" && window.removeEventListener) window.removeEventListener("keydown", onKey); };
      }, [onClose]);
      return h("div", { className: "dmp-overlay", role: "dialog", "aria-label": props.title },
        h("div", { className: "dmp-overlay-head" },
          h("b", null, props.title),
          props.hint ? h("span", { className: "dmp-hint-inline" }, props.hint) : null,
          h("button", { type: "button", className: "dmp-btn dmp-btn-small", onClick: props.onClose }, "\u5173\u95ed\uff08Esc\uff09")),
        h("div", { className: "dmp-overlay-body" }, props.children));
    }

    const GRAPH_COLORS = { out: "var(--dmp-accent)", back: "var(--dmp-ok)", both: "var(--dmp-warn)" };

    function LinkGraph(props) {
      const boxRef = React.useRef(null);
      const size = useSize(boxRef, 560, 520);
      const big = Boolean(props.big);
      const square = Boolean(props.square);
      const width = Math.max(300, size.width);
      const limit = big ? 72 : square ? (width < 600 ? 24 : 36) : (width < 460 ? 14 : width < 700 ? 22 : 30);
      const neighbors = props.neighbors.slice(0, limit);
      const count = neighbors.length;
      const labelRoom = big ? Math.min(260, width * 0.22) : square ? Math.min(210, Math.max(90, width * 0.23)) : Math.min(170, Math.max(70, width * 0.2));
      const height = big
        ? Math.max(460, size.height - 8)
        : square ? Math.round(Math.max(340, Math.min(640, width * 0.8)))
        : Math.round(Math.max(300, Math.min(560, count * 20 + 110)));
      const cx = width / 2;
      const cy = height / 2;
      const rx = Math.max(70, width / 2 - labelRoom - 18);
      const ry = Math.max(80, height / 2 - 34);
      const step = (Math.PI * 2) / Math.max(1, count);
      const placed = neighbors.map((item, index) => {
        const angle = -Math.PI / 2 + step / 2 + index * step;
        return Object.assign({}, item, { x: cx + Math.cos(angle) * rx, y: cy + Math.sin(angle) * ry, angle });
      });
      const hidden = props.neighbors.length - count;
      return h("div", { className: "dmp-graphbox" + (big ? " big" : ""), ref: boxRef },
        h("svg", { className: "dmp-graph", width, height, viewBox: "0 0 " + String(width) + " " + String(height), role: "img", "aria-label": T.linksGraph },
          placed.map((item) => h("line", {
            key: "l" + item.path,
            x1: cx, y1: cy, x2: item.x, y2: item.y,
            stroke: GRAPH_COLORS[item.relation], strokeWidth: item.relation === "both" ? 2.2 : 1.4, strokeOpacity: 0.6,
            strokeDasharray: item.relation === "back" ? "5 4" : undefined,
          })),
          placed.map((item) => {
            const cos = Math.cos(item.angle);
            const side = cos >= 0 ? "start" : "end";
            const dx = side === "start" ? 10 : side === "end" ? -10 : 0;
            const dy = side === "middle" ? (Math.sin(item.angle) < 0 ? -11 : 19) : 4;
            const room = side === "middle" ? Math.min(labelRoom * 1.6, width / Math.max(4, count / 4)) : labelRoom;
            return h("g", { key: "n" + item.path, className: "dmp-graph-node", onClick: () => props.onOpen(item.path) },
              h("title", null, item.title + "\n" + item.path),
              h("circle", { cx: item.x, cy: item.y, r: big ? 6.5 : 6, fill: GRAPH_COLORS[item.relation] }),
              h("text", { x: item.x + dx, y: item.y + dy, textAnchor: side }, fitLabel(item.title, room)));
          }),
          h("g", { className: "dmp-graph-center" },
            h("circle", { cx, cy, r: 10 }),
            h("text", { x: cx, y: cy + 27, textAnchor: "middle" }, fitLabel(props.center.title, Math.min(320, rx * 1.4))))),
        hidden > 0
          ? h("div", { className: "dmp-graph-more" }, "\u53e6\u6709 " + String(hidden) + " \u6761\u672a\u753b\u51fa" + (props.onExpand ? "\uff0c" : ""),
              props.onExpand ? h("button", { type: "button", className: "dmp-link-btn", onClick: props.onExpand }, big ? "" : "放大看全部") : null)
          : null);
    }

    /* ----------------------------------------------------- graph page */

    function ColumnGraph(props) {
      const boxRef = React.useRef(null);
      const size = useSize(boxRef, 900, 600);
      const width = Math.max(560, size.width);
      const left = props.left;
      const right = props.right;
      const rowH = 32;
      const rows = Math.max(left.length, right.length, 1);
      const height = rows * rowH + 56;
      const cx = Math.round(width / 2);
      const cy = Math.round(Math.max(60, height / 2));
      const lx = Math.round(width * 0.4);
      const rx = Math.round(width * 0.6);
      const room = lx - 24;
      const place = (list, x) => {
        const offset = (rows - list.length) * rowH / 2;
        return list.map((item, index) => Object.assign({}, item, { x, y: 40 + offset + index * rowH + rowH / 2 }));
      };
      const lp = place(left, lx);
      const rp = place(right, rx);
      const curve = (x1, y1, x2, y2) => {
        const mid = (x1 + x2) / 2;
        return "M" + x1 + "," + y1 + " C" + mid + "," + y1 + " " + mid + "," + y2 + " " + x2 + "," + y2;
      };
      const node = (item, side) => h("g", {
        key: side + item.path, className: "dmp-colnode" + (props.hover === item.path ? " on" : ""),
        onClick: () => props.onPick(item.path),
        onMouseEnter: () => props.onHover(item.path), onMouseLeave: () => props.onHover(""),
      },
        h("title", null, item.title + "\n" + item.path + (item.summary ? "\n\n" + item.summary : "")),
        h("circle", { cx: item.x, cy: item.y, r: 6.5, fill: GRAPH_COLORS[item.relation] }),
        h("text", { x: item.x + (side === "l" ? -12 : 12), y: item.y + 4.5, textAnchor: side === "l" ? "end" : "start" }, fitLabel(item.title, room)));
      return h("div", { className: "dmp-graphbox", ref: boxRef },
        h("svg", { className: "dmp-graph dmp-colgraph", width, height, viewBox: "0 0 " + String(width) + " " + String(height), role: "img", "aria-label": T.linksGraph },
          h("text", { x: lx, y: 18, textAnchor: "end", className: "dmp-hotcol" }, "\u5f15\u7528\u4e86\u5b83\u7684\u7b14\u8bb0\uff08" + T.linksBack + " " + String(left.length) + "\uff09"),
          h("text", { x: rx, y: 18, textAnchor: "start", className: "dmp-hotcol" }, "\u5b83\u5f15\u7528\u7684\u7b14\u8bb0\uff08" + T.linksOut + " " + String(right.length) + "\uff09"),
          lp.map((item) => h("path", { key: "le" + item.path, d: curve(item.x, item.y, cx, cy), className: "dmp-coledge" + (props.hover === item.path ? " on" : ""), stroke: GRAPH_COLORS[item.relation] })),
          rp.map((item) => h("path", { key: "re" + item.path, d: curve(cx, cy, item.x, item.y), className: "dmp-coledge" + (props.hover === item.path ? " on" : ""), stroke: GRAPH_COLORS[item.relation] })),
          lp.map((item) => node(item, "l")),
          rp.map((item) => node(item, "r")),
          h("g", { className: "dmp-graph-center", onClick: props.onOpenCenter },
            h("title", null, "\u6253\u5f00\u8fd9\u6761\u7b14\u8bb0"),
            h("circle", { cx, cy, r: 11 }))));
    }

    function GraphPage(props) {
      const [query, setQuery] = React.useState("");
      const [hover, setHover] = React.useState("");
      const notesMap = props.notesMap;
      const center = props.center ? notesMap.get(props.center) : null;
      const matches = React.useMemo(() => {
        const needle = query.trim().toLowerCase();
        if (!needle) return [];
        return props.notes.filter((note) => note.title.toLowerCase().indexOf(needle) !== -1 || note.path.toLowerCase().indexOf(needle) !== -1 || (note.slug || "").toLowerCase().indexOf(needle) !== -1)
          .slice(0, 12);
      }, [query, props.notes]);
      const picker = h("div", { className: "dmp-graphpick" },
        h("input", { className: "dmp-input", value: query, placeholder: "\u641c\u7d22\u7b14\u8bb0\u540d\u79f0\u6216\u8def\u5f84\uff0c\u628a\u5b83\u653e\u5230\u4e2d\u5fc3\u2026", onChange: (event) => setQuery(event.target.value), "aria-label": "\u9009\u62e9\u4e2d\u5fc3\u7b14\u8bb0" }),
        matches.length ? h("div", { className: "dmp-graphpick-list" }, matches.map((note) => h("button", {
          key: note.path, type: "button", className: "dmp-linkrow", onClick: () => { setQuery(""); props.onCenter(note.path); },
        }, h("span", { className: "dmp-linkrow-title" }, note.title), h("span", { className: "dmp-linkrow-path" }, note.path + " \u00b7 \u2194 " + String(props.graph.degree(note.path)))))) : null);
      if (!center) {
        return h("div", { className: "dmp-scroll dmp-graphpage" }, picker,
          h(EmptyState, { title: "\u9009\u4e00\u6761\u7b14\u8bb0\u4f5c\u4e3a\u4e2d\u5fc3", hint: props.indexReady ? "\u5728\u4e0a\u9762\u641c\u7d22\uff0c\u6216\u4ece\u300c\u5173\u8054\u6700\u591a\u7684\u7b14\u8bb0\u300d\u91cc\u70b9\u4e00\u6761\u3002" : T.linksPending }),
          h(HubCard, { hubs: props.hubs, edges: props.graph.edges, pending: !props.indexReady, onOpen: props.onCenter }));
      }
      const outs = (props.graph.out.get(center.path) || []).filter((item) => item.kind === "note");
      const backs = props.graph.back.get(center.path) || [];
      const outSet = new Set(outs.map((item) => item.path));
      const backSet = new Set(backs.map((item) => item.path));
      const describe = (path, relation) => {
        const note = notesMap.get(path);
        return { path, relation, title: note ? note.title : stemName(path), summary: note ? note.summary : "", mtime: note ? note.mtimeMs : 0 };
      };
      const order = (list) => list.sort((a, b) => (a.relation === b.relation ? b.mtime - a.mtime : (a.relation === "both" ? -1 : 1)));
      const left = order(Array.from(backSet).map((path) => describe(path, outSet.has(path) ? "both" : "back")));
      const right = order(Array.from(outSet).map((path) => describe(path, backSet.has(path) ? "both" : "out")));
      const sessions = (props.graph.out.get(center.path) || []).filter((item) => item.kind === "session");
      const refs = props.hotRefs.get(center.path) || [];
      return h("div", { className: "dmp-scroll dmp-graphpage" },
        picker,
        h("div", { className: "dmp-card dmp-graphcenter" },
          h("div", { className: "dmp-graphcenter-head" },
            h("div", { className: "dmp-graphcenter-main" },
              h("div", { className: "dmp-graphcenter-title" }, center.title),
              h("div", { className: "dmp-graphcenter-sub" }, center.path + " \u00b7 " + formatTime(center.mtimeMs) + (center.kind ? " \u00b7 " + center.kind : ""))),
            h("div", { className: "dmp-detail-actions" },
              props.history.length ? h("button", { type: "button", className: "dmp-btn dmp-btn-small", onClick: props.onBack }, "\u2190 \u4e0a\u4e00\u6761") : null,
              h("button", { type: "button", className: "dmp-btn dmp-btn-small dmp-btn-primary", onClick: () => props.onOpen(center.path) }, "\u6253\u5f00\u7b14\u8bb0"))),
          center.summary ? h("div", { className: "dmp-graphcenter-summary" }, center.summary) : null,
          h("div", { className: "dmp-linkstrip" },
            h(Chip, { tone: "muted" }, T.linksBack + " " + String(backs.length)),
            h(Chip, { tone: "muted" }, T.linksOut + " " + String(outs.length)),
            sessions.length ? h(Chip, { tone: "muted" }, T.linksSession + " " + String(sessions.length)) : null,
            refs.map((id) => h(Chip, { key: id, tone: "accent", onClick: () => props.onHot(id) }, T.hotTitle + " " + id)),
            center.tags.map((name) => h(Chip, { key: "t" + name }, name)))),
        left.length || right.length
          ? h("div", { className: "dmp-card" },
              h("div", { className: "dmp-graph-legend" },
                h("span", null, h("i", { style: { background: GRAPH_COLORS.back } }), T.linksBack),
                h("span", null, h("i", { style: { background: GRAPH_COLORS.out } }), T.linksOut),
                h("span", null, h("i", { style: { background: GRAPH_COLORS.both } }), T.linksBoth),
                h("span", { className: "dmp-hint-inline" }, "\u70b9\u4e00\u6761\u7b14\u8bb0\u628a\u5b83\u6362\u5230\u4e2d\u5fc3\uff1b\u70b9\u4e2d\u95f4\u7684\u9ed1\u70b9\u6216\u300c\u6253\u5f00\u7b14\u8bb0\u300d\u770b\u6b63\u6587")),
              h(ColumnGraph, { left, right, hover, onHover: setHover, onPick: props.onCenter, onOpenCenter: () => props.onOpen(center.path) }))
          : h(EmptyState, { title: T.linksNone, hint: props.indexReady ? "" : T.linksPending }));
    }

    /* Left-to-right flow: notes that cite this one -> this note -> notes it cites.
       Mutual citations sit in the middle column under the note itself. */
    function FlowGraph(props) {
      const boxRef = React.useRef(null);
      const size = useSize(boxRef, 760, 600);
      const big = Boolean(props.big);
      const width = Math.max(520, size.width);
      const perColumn = big ? 400 : (props.limit || 12);
      const all = props.neighbors;
      const pick = (relation) => all.filter((item) => item.relation === relation);
      const backAll = pick("back");
      const outAll = pick("out");
      const bothAll = pick("both");
      const back = backAll.slice(0, perColumn);
      const out = outAll.slice(0, perColumn);
      const both = bothAll.slice(0, big ? 400 : Math.max(3, Math.floor(perColumn / 2)));
      const rowH = 30;
      const top = 44;
      const centerH = 40;
      const colW = width / 3;
      const lx = Math.round(colW - 10);
      const rx = Math.round(colW * 2 + 10);
      const mx = Math.round(width / 2);
      const sideRoom = colW - 26;
      const midRoom = colW - 28;
      const centerY = top + centerH / 2;
      const midRows = both.length;
      const rows = Math.max(back.length, out.length, midRows + 2, 3);
      const height = top + rows * rowH + 24;
      const sideY = (list, index) => {
        const offset = Math.max(0, (rows - list.length) * rowH / 2);
        return top + offset + index * rowH + rowH / 2;
      };
      const curve = (x1, y1, x2, y2) => {
        const mid = (x1 + x2) / 2;
        return "M" + x1 + "," + y1 + " C" + mid + "," + y1 + " " + mid + "," + y2 + " " + x2 + "," + y2;
      };
      const centerLeft = mx - midRoom / 2;
      const centerRight = mx + midRoom / 2;
      const hover = props.hover;
      const sideNode = (item, index, side) => {
        const x = side === "l" ? lx : rx;
        const y = sideY(side === "l" ? back : out, index);
        return h("g", {
          key: side + item.path, className: "dmp-flownode" + (hover === item.path ? " on" : ""),
          onClick: () => props.onOpen(item.path), onMouseEnter: () => props.onHover(item.path), onMouseLeave: () => props.onHover(""),
        },
          h("title", null, item.title + "\n" + item.path),
          h("circle", { cx: x, cy: y, r: 6, fill: GRAPH_COLORS[item.relation] }),
          h("text", { x: x + (side === "l" ? -11 : 11), y: y + 4.5, textAnchor: side === "l" ? "end" : "start" }, fitLabel(item.title, sideRoom)));
      };
      const edges = [];
      back.forEach((item, index) => {
        const y = sideY(back, index);
        edges.push(h("path", { key: "eb" + item.path, d: curve(lx + 6, y, centerLeft, centerY), className: "dmp-flowedge" + (hover === item.path ? " on" : ""), stroke: GRAPH_COLORS.back, markerEnd: "url(#dmp-arrow-back)" }));
      });
      out.forEach((item, index) => {
        const y = sideY(out, index);
        edges.push(h("path", { key: "eo" + item.path, d: curve(centerRight, centerY, rx - 7, y), className: "dmp-flowedge" + (hover === item.path ? " on" : ""), stroke: GRAPH_COLORS.out, markerEnd: "url(#dmp-arrow-out)" }));
      });
      const midNodes = both.map((item, index) => {
        const y = top + centerH + 14 + index * rowH + rowH / 2;
        const label = fitLabel(item.title, midRoom - 34);
        const w = Math.min(midRoom, textWidth(label) + 34);
        return h("g", {
          key: "m" + item.path, className: "dmp-flownode dmp-flowmid" + (hover === item.path ? " on" : ""),
          onClick: () => props.onOpen(item.path), onMouseEnter: () => props.onHover(item.path), onMouseLeave: () => props.onHover(""),
        },
          h("title", null, item.title + "\n" + item.path),
          h("rect", { x: mx - w / 2, y: y - 11, width: w, height: 22, rx: 11 }),
          h("text", { x: mx, y: y + 4.5, textAnchor: "middle" }, "\u21c4 " + label));
      });
      const spineEnd = both.length ? top + centerH + 14 + (both.length - 1) * rowH + rowH / 2 - 11 : 0;
      const more = (count, shown, label) => (count > shown ? label + " \u8fd8\u6709 " + String(count - shown) + " \u6761" : "");
      const hidden = [more(backAll.length, back.length, T.linksBack), more(bothAll.length, both.length, T.linksBoth), more(outAll.length, out.length, T.linksOut)].filter(Boolean);
      return h("div", { className: "dmp-graphbox" + (big ? " big" : ""), ref: boxRef },
        h("svg", { className: "dmp-graph dmp-flowgraph", width, height, viewBox: "0 0 " + String(width) + " " + String(height), role: "img", "aria-label": T.linksGraph },
          h("defs", null,
            h("marker", { id: "dmp-arrow-back", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse" }, h("path", { d: "M0,0 L10,5 L0,10 z", fill: GRAPH_COLORS.back })),
            h("marker", { id: "dmp-arrow-out", viewBox: "0 0 10 10", refX: 9, refY: 5, markerWidth: 7, markerHeight: 7, orient: "auto-start-reverse" }, h("path", { d: "M0,0 L10,5 L0,10 z", fill: GRAPH_COLORS.out }))),
          h("text", { x: lx, y: 18, textAnchor: "end", className: "dmp-hotcol" }, T.linksBack + " " + String(backAll.length) + "  \u2192"),
          h("text", { x: mx, y: 18, textAnchor: "middle", className: "dmp-hotcol" }, "\u8fd9\u6761\u7b14\u8bb0" + (bothAll.length ? "  \u00b7  " + T.linksBoth + " " + String(bothAll.length) : "")),
          h("text", { x: rx, y: 18, textAnchor: "start", className: "dmp-hotcol" }, "\u2192  " + T.linksOut + " " + String(outAll.length)),
          edges,
          both.length ? h("line", { x1: mx, y1: top + centerH, x2: mx, y2: spineEnd, className: "dmp-flowspine" }) : null,
          h("g", { className: "dmp-flowcenter", onClick: props.onOpenCenter },
            h("title", null, props.center.title + "\n" + props.center.path),
            h("rect", { x: centerLeft, y: top, width: midRoom, height: centerH, rx: 10 }),
            h("text", { x: mx, y: top + centerH / 2 + 5, textAnchor: "middle" }, fitLabel(props.center.title, midRoom - 20))),
          back.map((item, index) => sideNode(item, index, "l")),
          out.map((item, index) => sideNode(item, index, "r")),
          midNodes),
        hidden.length
          ? h("div", { className: "dmp-graph-more" }, hidden.join("\uff0c"), props.onExpand ? h("button", { type: "button", className: "dmp-link-btn", onClick: props.onExpand }, "\u653e\u5927\u770b\u5168\u90e8") : null)
          : null);
    }

    function noteNeighbors(note, graph, notesMap) {
      const relation = new Map();
      if (note) {
        for (const item of graph.out.get(note.path) || []) if (item.kind === "note") relation.set(item.path, "out");
        for (const item of graph.back.get(note.path) || []) relation.set(item.path, relation.get(item.path) === "out" ? "both" : "back");
      }
      const rank = { both: 0, out: 1, back: 2 };
      return Array.from(relation.entries())
        .map((pair) => {
          const target = notesMap.get(pair[0]);
          return { path: pair[0], relation: pair[1], title: target ? target.title : stemName(pair[0]), degree: graph.degree(pair[0]) };
        })
        .sort((a, b) => rank[a.relation] - rank[b.relation] || b.degree - a.degree);
    }

    function NoteGraphBig(props) {
      const neighbors = noteNeighbors(props.note, props.graph, props.notesMap);
      const [hover, setHover] = React.useState("");
      return h(FlowGraph, { big: true, center: props.note, neighbors, hover, onHover: setHover, onOpen: props.onOpen, onOpenCenter: props.onOpenCenter });
    }

    function NoteGraphCard(props) {
      const [hover, setHover] = React.useState("");
      const note = props.note;
      const neighbors = noteNeighbors(note, props.graph, props.notesMap);
      return h("div", { className: "dmp-card dmp-notegraph" },
        h("div", { className: "dmp-card-title" },
          note ? T.linksGraph + " · " + note.title : T.linksGraph,
          h("span", { className: "dmp-card-title-hint" }, note ? String(neighbors.length) + " 条关联" + (props.indexReady ? "" : "（统计中）") : "")),
        props.collapsed ? null
          : !note
            ? h("div", { className: "dmp-empty-hint" }, "在下面选一条笔记，这里会画出它和其他笔记的关联。")
            : neighbors.length
              ? h(FlowGraph, { center: note, neighbors, hover, onHover: setHover, onOpen: props.onOpen, onOpenCenter: props.onOpenCenter, onExpand: props.onExpand })
              : h("div", { className: "dmp-empty-hint" }, props.indexReady ? T.linksNone : T.linksPending),
        h("div", { className: "dmp-graph-legend" },
          h("span", null, h("i", { style: { background: GRAPH_COLORS.out } }), T.linksOut),
          h("span", null, h("i", { style: { background: GRAPH_COLORS.back } }), T.linksBack),
          h("span", null, h("i", { style: { background: GRAPH_COLORS.both } }), T.linksBoth),
          h("span", { className: "dmp-hint-inline" }, "点节点切换到那条笔记"),
          h("button", { type: "button", className: "dmp-btn dmp-btn-small dmp-expand", onClick: props.onToggle }, props.collapsed ? "展开关联图" : "收起")));
    }

    function LinkRow(props) {
      const note = props.note;
      return h("button", { type: "button", className: "dmp-linkrow", title: props.path, onClick: props.onClick },
        h("span", { className: "dmp-linkrow-title" }, note ? note.title : props.label || props.path),
        h("span", { className: "dmp-linkrow-path" }, props.path + (props.line ? " \u00b7 \u7b2c " + String(props.line) + " \u884c" : "")));
    }

    function LinksView(props) {
      const note = props.note;
      const notesMap = props.notesMap;
      const noteOuts = props.outs.filter((item) => item.kind === "note");
      const sessions = props.outs.filter((item) => item.kind === "session");
      const missing = props.outs.filter((item) => item.kind === "missing");
      const relation = new Map();
      for (const item of noteOuts) relation.set(item.path, "out");
      for (const item of props.backs) relation.set(item.path, relation.get(item.path) === "out" ? "both" : "back");
      const neighbors = Array.from(relation.entries()).map((pair) => {
        const target = notesMap.get(pair[0]);
        return { path: pair[0], relation: pair[1], title: target ? target.title : stemName(pair[0]) };
      });
      const linked = new Set(relation.keys());
      const sameTag = note.tags.length
        ? props.allNotes
            .filter((other) => other.path !== note.path && !linked.has(other.path))
            .map((other) => ({ other, shared: other.tags.filter((name) => note.tags.indexOf(name) !== -1).length }))
            .filter((entry) => entry.shared > 0)
            .sort((left, right) => right.shared - left.shared || right.other.mtimeMs - left.other.mtimeMs)
            .slice(0, 8)
        : [];
      const facts = props.hot && Array.isArray(props.hot.public) ? props.hot.public.filter((fact) => props.refs.indexOf(fact.id) !== -1) : [];
      const section = (title, count, children, hint) => h("div", { className: "dmp-linksec" },
        h("div", { className: "dmp-linksec-title" }, title, h("span", { className: "dmp-card-title-hint" }, String(count)), hint ? h("span", { className: "dmp-hint-inline" }, hint) : null),
        children);
      return h("div", { className: "dmp-linksview" },
        neighbors.length
          ? null
          : h(EmptyState, { title: T.linksNone, hint: props.indexReady ? "\u6b63\u6587\u91cc\u7528 [[digest/...]] \u6216 [[daily/...]] \u5f15\u7528\u5176\u4ed6\u7b14\u8bb0\u540e\uff0c\u8fd9\u91cc\u4f1a\u753b\u51fa\u5173\u8054\u3002" : T.linksPending }),
        facts.length ? section(T.hotRefs, facts.length, h("div", { className: "dmp-linklist" }, facts.map((fact) => h("button", {
          key: fact.id, type: "button", className: "dmp-linkrow", onClick: () => props.onHot(fact.id),
        }, h("span", { className: "dmp-linkrow-title" }, fact.id + " \u00b7 " + fact.title), h("span", { className: "dmp-linkrow-path" }, shortLabel(fact.fact, 80)))))) : null,
        section(T.linksOut, noteOuts.length, noteOuts.length
          ? h("div", { className: "dmp-linklist" }, noteOuts.map((item) => h(LinkRow, {
              key: "o" + item.path, path: item.path, note: notesMap.get(item.path), line: 0,
              onClick: () => props.onOpen(item.path),
            })))
          : h("div", { className: "dmp-empty-hint" }, "\u65e0")),
        section(T.linksBack, props.backs.length, props.backs.length
          ? h("div", { className: "dmp-linklist" }, props.backs.map((item) => h(LinkRow, {
              key: "b" + item.path + ":" + String(item.line), path: item.path, note: notesMap.get(item.path), line: item.line,
              onClick: () => props.onOpen(item.path, item.line),
            })))
          : h("div", { className: "dmp-empty-hint" }, props.indexReady ? "\u65e0" : T.linksPending), props.indexReady ? "" : T.linksPending),
        sameTag.length ? section(T.linksSameTag, sameTag.length, h("div", { className: "dmp-linklist" }, sameTag.map((entry) => h(LinkRow, {
          key: "t" + entry.other.path, path: entry.other.path, note: entry.other, label: entry.other.title,
          onClick: () => props.onOpen(entry.other.path),
        })))) : null,
        sessions.length ? section(T.linksSession, sessions.length, h("div", { className: "dmp-linklist" }, sessions.map((item) => h("button", {
          key: "s" + item.target, type: "button", className: "dmp-linkrow", title: "\u5b9a\u4f4d\u5230\u5f15\u7528\u5904", onClick: () => props.onLine(item.line),
        }, h("span", { className: "dmp-linkrow-title" }, baseName(item.target)), h("span", { className: "dmp-linkrow-path" }, item.target + " \u00b7 \u7b2c " + String(item.line) + " \u884c"))))) : null,
        missing.length ? section(T.linksUnresolved, missing.length, h("div", { className: "dmp-linklist" }, missing.map((item) => h("button", {
          key: "m" + item.target, type: "button", className: "dmp-linkrow dmp-linkrow-missing", title: "\u5b9a\u4f4d\u5230\u5f15\u7528\u5904", onClick: () => props.onLine(item.line),
        }, h("span", { className: "dmp-linkrow-title" }, item.target), h("span", { className: "dmp-linkrow-path" }, "\u7b2c " + String(item.line) + " \u884c"))))) : null);
    }

    function HubCard(props) {
      const hubs = props.hubs || [];
      return h("div", { className: "dmp-card" },
        h("div", { className: "dmp-card-title" }, T.hubTitle,
          h("span", { className: "dmp-card-title-hint" }, String(props.edges) + " \u6761\u94fe\u63a5" + (props.pending ? "\uff08\u7edf\u8ba1\u4e2d\uff09" : ""))),
        hubs.length === 0
          ? h("div", { className: "dmp-empty-hint" }, props.pending ? T.linksPending : "\u8fd8\u6ca1\u6709\u7b14\u8bb0\u4e4b\u95f4\u7684\u94fe\u63a5\u3002")
          : h("div", { className: "dmp-recent" }, hubs.map((entry) => h("button", {
              key: entry.note.path, type: "button", className: "dmp-recent-row", title: entry.note.path,
              onClick: () => props.onOpen(entry.note.path),
            },
              h("span", { className: "dmp-recent-title" }, entry.note.title),
              h("span", { className: "dmp-recent-meta" }, "\u2194 " + String(entry.degree))))));
    }

    /* --------------------------------------------------------- hot views */

    // Older published pools duplicate public facts in rules.json. A new
    // per-space public.json can hold those facts without that duplication.
    function publicFacts(data) {
      const facts = new Map();
      for (const item of data.public || []) {
        facts.set(item.id, {
          id: item.id,
          scene: item.title || item.scene || item.id,
          constraint: item.text || item.constraint || item.content || "",
          related: item.related || [].concat(item.people || [], item.rules || []),
        });
      }
      for (const rule of data.rules || []) if (rule.related) facts.set(rule.id, rule);
      return Array.from(facts.values());
    }

    function hotIndex(data) {
      const map = new Map();
      if (!data) return map;
      for (const item of data.persona || []) map.set(item.id, { kind: "persona", item });
      for (const item of data.rules || []) if (!item.related) map.set(item.id, { kind: "rule", item });
      for (const item of publicFacts(data)) map.set(item.id, { kind: "public", item });
      return map;
    }

    function hotTitleOf(entry) {
      if (!entry) return "";
      if (entry.kind === "persona") return entry.item.who;
      if (entry.kind === "public") return String(entry.item.scene || "").replace(/^\u516c\u5171\u8bb0\u5fc6 \u00b7 /, "");
      return entry.item.scene;
    }

    function HotSummaryCard(props) {
      const hot = props.hot || {};
      const data = hot.data;
      return h("div", { className: "dmp-card" },
        h("div", { className: "dmp-card-title" }, T.hotTitle,
          h("span", { className: "dmp-card-title-hint" }, data ? String(data.persona.length) + " \u753b\u50cf \u00b7 " + String(data.rules.filter((r) => !r.related).length) + " \u89c4\u77e9 \u00b7 " + String(data.public.length) + " \u516c\u5171" : "")),
        hot.status === "error" ? h(Notice, { tone: "error", text: T.errorPrefix + hot.error, onRetry: props.onRetry }) : null,
        !data && hot.status !== "error" ? h("div", { className: "dmp-loading" }, h(Spinner, null), T.hotLoading) : null,
        data ? h("div", { className: "dmp-recent" }, data.public.map((fact) => h("button", {
          key: fact.id, type: "button", className: "dmp-recent-row", onClick: () => props.onPick(fact.id),
        }, h("span", { className: "dmp-recent-title" }, fact.id + " \u00b7 " + fact.title), h("span", { className: "dmp-recent-meta" }, String((fact.people || []).length + (fact.rules || []).length) + " \u5173\u8054")))) : null,
        data ? h("div", { className: "dmp-tagcloud" }, data.persona.map((p) => h(Chip, { key: p.id, onClick: () => props.onPick(p.id), title: p.role }, p.id + " " + shortLabel(p.who, 10)))) : null);
    }

    function HotGraph(props) {
      const boxRef = React.useRef(null);
      const size = useSize(boxRef, 720, 520);
      const big = Boolean(props.big);
      const data = props.data;
      const persona = data.persona || [];
      const facts = publicFacts(data);
      const rules = (data.rules || []).filter((r) => !r.related);
      const width = Math.max(520, size.width);
      const rows = Math.max(persona.length, facts.length, rules.length, 1);
      const rowH = big ? Math.max(40, Math.min(64, (size.height - 70) / rows)) : 36;
      const height = Math.round(rows * rowH + 44);
      const col = { persona: Math.round(width * 0.3), public: Math.round(width * 0.5), rule: Math.round(width * 0.7) };
      const sideRoom = col.persona - 22;
      const midRoom = (col.rule - col.persona) * 0.9;
      const pos = new Map();
      const place = (list, x, kind) => {
        const offset = (rows - list.length) * rowH / 2;
        list.forEach((item, index) => pos.set(item.id, { x, y: 34 + offset + index * rowH + rowH / 2, kind, item }));
      };
      place(persona, col.persona, "persona");
      place(facts, col.public, "public");
      place(rules, col.rule, "rule");
      const active = props.focus;
      const activeSet = new Set();
      if (active) {
        activeSet.add(active);
        for (const fact of facts) {
          if (fact.id === active || (fact.related || []).indexOf(active) !== -1) {
            activeSet.add(fact.id);
            for (const id of fact.related || []) activeSet.add(id);
          }
        }
      }
      const edges = [];
      for (const fact of facts) {
        const from = pos.get(fact.id);
        for (const id of fact.related || []) {
          const to = pos.get(id);
          if (!from || !to) continue;
          const lit = !active || (activeSet.has(fact.id) && activeSet.has(id));
          const mid = (from.x + to.x) / 2;
          edges.push(h("path", {
            key: fact.id + "-" + id,
            d: "M" + from.x + "," + from.y + " C" + mid + "," + from.y + " " + mid + "," + to.y + " " + to.x + "," + to.y,
            className: "dmp-hotedge" + (lit ? " lit" : "") + (active && lit ? " strong" : ""),
          }));
        }
      }
      const nodes = Array.from(pos.values()).map((entry) => {
        const id = entry.item.id;
        const label = entry.kind === "persona" ? entry.item.who : entry.kind === "public" ? String(entry.item.scene || "").replace(/^\u516c\u5171\u8bb0\u5fc6 \u00b7 /, "") : entry.item.scene;
        const anchor = entry.kind === "persona" ? "end" : entry.kind === "rule" ? "start" : "middle";
        const dx = entry.kind === "persona" ? -12 : entry.kind === "rule" ? 12 : 0;
        const dy = entry.kind === "public" ? -13 : 5;
        const room = entry.kind === "public" ? midRoom : sideRoom;
        const dim = active && !activeSet.has(id);
        return h("g", { key: id, className: "dmp-hotnode dmp-hotnode-" + entry.kind + (dim ? " dim" : "") + (active === id ? " on" : ""), onClick: () => props.onFocus(active === id ? "" : id) },
          h("title", null, id + " " + label),
          entry.kind === "public"
            ? h("rect", { x: entry.x - 9, y: entry.y - 9, width: 18, height: 18, rx: 5 })
            : h("circle", { cx: entry.x, cy: entry.y, r: 7 }),
          h("text", { x: entry.x + dx, y: entry.y + dy, textAnchor: anchor },
            h("tspan", { className: "dmp-hotid" }, id + " "),
            fitLabel(label, room - textWidth(id + " "))));
      });
      return h("div", { className: "dmp-graphbox" + (big ? " big" : ""), ref: boxRef },
        h("svg", { className: "dmp-graph dmp-hotgraph", width, height, viewBox: "0 0 " + String(width) + " " + String(height), role: "img", "aria-label": T.hotGraph },
          h("text", { x: col.persona, y: 18, textAnchor: "end", className: "dmp-hotcol" }, T.hotPersona + " " + String(persona.length)),
          h("text", { x: col.public, y: 18, textAnchor: "middle", className: "dmp-hotcol" }, T.hotPublic + " " + String(facts.length)),
          h("text", { x: col.rule, y: 18, textAnchor: "start", className: "dmp-hotcol" }, T.hotRules + " " + String(rules.length)),
          edges, nodes));
    }

    function HotView(props) {
      const [big, setBig] = React.useState(false);
      const hot = props.hot || {};
      const data = hot.data;
      const index = React.useMemo(() => hotIndex(data), [data]);
      const rootRef = React.useRef(null);
      React.useEffect(() => {
        if (!props.focus || !rootRef.current) return;
        const node = rootRef.current.querySelector("[data-hot-id=\"" + props.focus + "\"]");
        if (node && typeof node.scrollIntoView === "function") node.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }, [props.focus, data]);
      if (!data) {
        return h("div", { className: "dmp-scroll" },
          hot.status === "error" ? h(Notice, { tone: "error", text: T.errorPrefix + hot.error, onRetry: props.onRetry }) : h("div", { className: "dmp-loading" }, h(Spinner, null), T.hotLoading));
      }
      const facts = publicFacts(data);
      const rules = data.rules.filter((r) => !r.related);
      const catalog = new Map((data.public || []).map((p) => [p.id, p]));
      const relatedOf = (id) => {
        const out = new Set();
        for (const fact of facts) {
          if (fact.id === id) for (const other of fact.related || []) out.add(other);
          else if ((fact.related || []).indexOf(id) !== -1) out.add(fact.id);
        }
        return Array.from(out);
      };
      const idChip = (id) => {
        const entry = index.get(id);
        return h(Chip, { key: id, tone: props.focus === id ? "accent" : undefined, title: hotTitleOf(entry), onClick: () => props.onFocus(id) }, id + (entry ? " " + shortLabel(hotTitleOf(entry), 10) : ""));
      };
      const cardClass = (id) => "dmp-hotcard" + (props.focus === id ? " on" : (props.focus && relatedOf(props.focus).indexOf(id) !== -1 ? " near" : ""));
      const release = data.release || null;
      return h("div", { className: "dmp-scroll dmp-hotview", ref: rootRef },
        h("div", { className: "dmp-card" },
          h("div", { className: "dmp-card-title" }, T.hotGraph,
            h("span", { className: "dmp-card-title-hint" }, release ? T.hotRelease + " " + String(release.count || "") + " \u6761 \u00b7 " + String(release.tokens || "") + " token \u00b7 " + formatTime(data.modified && data.modified.rules) : formatTime(data.modified && data.modified.rules))),
          h("div", { className: "dmp-hint-inline" }, T.hotHint + " \u70b9\u8282\u70b9\u53ef\u9ad8\u4eae\u5173\u8054\u3002"),
          h(HotGraph, { data, focus: props.focus, onFocus: props.onFocus }),
          h("div", { className: "dmp-graph-legend" },
            h("span", null, h("i", { style: { background: "var(--dmp-ok)" } }), T.hotPersona),
            h("span", null, h("i", { style: { background: "var(--dmp-accent)", borderRadius: "2px" } }), T.hotPublic),
            h("span", null, h("i", { style: { background: "var(--dmp-warn)" } }), T.hotRules),
            props.focus ? h("button", { type: "button", className: "dmp-link-btn", onClick: () => props.onFocus("") }, "清除高亮") : null,
            h("button", { type: "button", className: "dmp-btn dmp-btn-small dmp-expand", onClick: () => setBig(true) }, "放大查看"))),
        big
          ? h(GraphOverlay, { title: T.hotGraph, hint: "点节点高亮关联，再点一次取消", onClose: () => setBig(false) },
              h(HotGraph, { big: true, data, focus: props.focus, onFocus: props.onFocus }))
          : null,
        h("div", { className: "dmp-hotsec-title" }, T.hotPublic, h("span", { className: "dmp-card-title-hint" }, String(facts.length))),
        h("div", { className: "dmp-hotgrid" }, facts.map((fact) => {
          const meta = catalog.get(fact.id) || {};
          const sources = Array.isArray(meta.sources) ? meta.sources : [];
          return h("div", { key: fact.id, className: cardClass(fact.id), "data-hot-id": fact.id },
            h("div", { className: "dmp-hotcard-head" }, h("b", null, fact.id), h("span", null, meta.title || hotTitleOf({ kind: "public", item: fact }))),
            h("div", { className: "dmp-hotcard-text" }, fact.constraint),
            h("div", { className: "dmp-hotcard-row" }, h("span", { className: "dmp-hotlabel" }, T.hotRelated), (fact.related || []).map(idChip)),
            sources.length ? h("div", { className: "dmp-hotcard-row" }, h("span", { className: "dmp-hotlabel" }, T.hotSources), sources.map((source) => {
              const path = props.resolve(String(source));
              return path
                ? h(Chip, { key: source, tone: "green", title: "\u5728\u5f53\u524d\u4e13\u533a\u6253\u5f00 " + path, onClick: () => props.onOpen(path) }, shortLabel(stemName(path), 28))
                : h(Chip, { key: source, tone: "muted", title: String(source).indexOf("/") !== -1 ? "\u5f53\u524d\u4e13\u533a\u6ca1\u6709\u8fd9\u6761\u7b14\u8bb0\uff08\u6765\u81ea\u65e7\u5171\u7528\u5e93\uff09" : "\u6574\u7406\u7a3f\u4e2d\u7684\u7ea6\u5b9a\u951a\u70b9" }, shortLabel(String(source).split("/").pop().replace(/\.md$/, ""), 28));
            })) : null);
        })),
        h("div", { className: "dmp-hotsec-title" }, T.hotPersona, h("span", { className: "dmp-card-title-hint" }, String(data.persona.length))),
        h("div", { className: "dmp-hotgrid" }, data.persona.map((p) => {
          const related = relatedOf(p.id);
          return h("div", { key: p.id, className: cardClass(p.id), "data-hot-id": p.id },
            h("div", { className: "dmp-hotcard-head" }, h("b", null, p.id), h("span", null, p.who), h(Chip, { tone: "muted" }, T.hotPriority + " " + String(p.priority))),
            h("div", { className: "dmp-hotcard-text" }, p.role),
            p.focus ? h("div", { className: "dmp-hotcard-row" }, h("span", { className: "dmp-hotlabel" }, T.hotFocus), h("span", null, p.focus)) : null,
            p.taboo ? h("div", { className: "dmp-hotcard-row" }, h("span", { className: "dmp-hotlabel dmp-bad" }, T.hotTaboo), h("span", null, p.taboo)) : null,
            related.length ? h("div", { className: "dmp-hotcard-row" }, h("span", { className: "dmp-hotlabel" }, T.hotRelated), related.map(idChip)) : null);
        })),
        h("div", { className: "dmp-hotsec-title" }, T.hotRules, h("span", { className: "dmp-card-title-hint" }, String(rules.length))),
        h("div", { className: "dmp-hotgrid" }, rules.map((r) => {
          const related = relatedOf(r.id);
          return h("div", { key: r.id, className: cardClass(r.id), "data-hot-id": r.id },
            h("div", { className: "dmp-hotcard-head" }, h("b", null, r.id), h("span", null, r.scene), h(Chip, { tone: "muted" }, T.hotPriority + " " + String(r.priority))),
            h("div", { className: "dmp-hotcard-text" }, r.constraint),
            r.anchor ? h("div", { className: "dmp-hotcard-row" }, h("span", { className: "dmp-hotlabel" }, T.hotAnchor), h("span", null, r.anchor)) : null,
            related.length ? h("div", { className: "dmp-hotcard-row" }, h("span", { className: "dmp-hotlabel" }, T.hotRelated), related.map(idChip)) : null);
        })),
        h("div", { className: "dmp-hint-inline dmp-hotfiles" }, "\u6570\u636e\u6587\u4ef6\uff1a" + [data.files && data.files.persona, data.files && data.files.rules, data.files && data.files.public].filter(Boolean).join(" \u00b7 ")));
    }

    function ProvenanceCard(props) {
      const search = props.search || { status: "idle", query: "", results: [] };
      const counts = search.counts || null;
      const results = Array.isArray(search.results) ? search.results.slice(0, 30) : [];
      const summary = search.status === "ready"
        ? "“" + search.query + "” · 返回 " + String(search.results.length)
          + (counts ? " · BM25 候选 " + String(counts.keyword) + " · 向量候选 " + String(counts.vector) + (counts.hybrid ? " · 混合 RRF" : "") : "")
        : T.indexProvenanceEmpty;
      return h("div", { className: "dmp-card" },
        h("div", { className: "dmp-card-title" }, T.indexProvenance,
          h("span", { className: "dmp-card-title-hint" }, T.columnSource)),
        h("div", { className: "dmp-hint-inline" }, summary),
        results.length === 0
          ? null
          : h("div", { className: "dmp-provtable" }, results.map((item, index) => {
              const parts = scoreParts(item.scores);
              return h("button", {
                key: "pv" + String(index),
                type: "button",
                className: "dmp-provrow",
                title: "在笔记中定位",
                onClick: () => props.onOpen(item),
              },
                h("span", { className: "dmp-provpath" }, String(item.path) + ":" + String(item.start_line) + "-" + String(item.end_line)),
                h(Chip, { tone: sourceTone(parts.source), title: "命中来源：" + SOURCE_LABEL[parts.source] }, SOURCE_LABEL[parts.source]),
                h("span", { className: "dmp-provscore" }, T.scoreKeyword + " " + formatScore(parts.keyword, 2)),
                h("span", { className: "dmp-provscore" }, T.scoreVector + " " + formatScore(parts.vector, 4)),
                h("span", { className: "dmp-provscore" }, T.scoreFused + " " + formatScore(parts.fused, 4)));
            })));
    }

    function IndexTableCard(props) {
      const notes = props.notes || [];
      const buckets = props.buckets || [];
      const tagCounts = props.tagCounts || [];
      const head = h("tr", null,
        h("th", null, T.columnPath),
        h("th", null, T.columnBucket),
        h("th", null, T.columnTags),
        h("th", { className: "num" }, T.columnLines),
        h("th", null, T.columnMtime));
      const rows = notes.map((note) => h("tr", {
        key: note.path,
        className: props.selected === note.path ? "active" : "",
        onClick: () => props.onOpen(note.path),
      },
        h("td", null,
          h("span", { className: "dmp-indextitle" }, note.title),
          h("span", { className: "dmp-indexpath" }, note.path)),
        h("td", null, note.bucket),
        h("td", null, note.tags.length ? note.tags.join(", ") : "—"),
        h("td", { className: "num" }, String(note.lineCount)),
        h("td", null, note.mtimeText)));
      return h("div", { className: "dmp-card" },
        h("div", { className: "dmp-card-title" }, T.indexTitle,
          h("span", { className: "dmp-card-title-hint" }, String(notes.length) + " / " + String(props.total) + " " + T.count)),
        h("div", { className: "dmp-filter-row" },
          h("input", {
            className: "dmp-input",
            value: props.filterText,
            placeholder: T.filterText,
            onChange: (event) => props.onFilter(event.target.value),
            "aria-label": T.filterText,
          }),
          h("select", {
            className: "dmp-select",
            value: props.bucket,
            onChange: (event) => props.onBucket(event.target.value),
            "aria-label": T.columnBucket,
          },
            h("option", { value: "" }, T.bucketAll),
            buckets.map((entry) => h("option", { key: entry.name, value: entry.name }, entry.name))),
          h("select", {
            className: "dmp-select",
            value: props.tag,
            onChange: (event) => props.onTag(event.target.value),
            "aria-label": T.tagAll,
          },
            h("option", { value: "" }, T.tagAll),
            tagCounts.map((entry) => h("option", { key: entry.name, value: entry.name }, entry.name)))),
        notes.length === 0
          ? h(EmptyState, { title: "没有匹配的索引条目", hint: "清除筛选条件后重试。" })
          : h("div", { className: "dmp-tablewrap" },
              h("table", { className: "dmp-table dmp-indextable" },
                h("thead", null, head),
                h("tbody", null, rows))));
    }

    function BucketCard(props) {
      const buckets = props.buckets || [];
      return h("div", { className: "dmp-card" },
        h("div", { className: "dmp-card-title" }, T.overviewBucketsTitle,
          h("span", { className: "dmp-card-title-hint" }, String(buckets.length) + " 个")),
        buckets.length === 0
          ? h("div", { className: "dmp-empty-hint" }, "索引还在建立。" + T.notesLoading)
          : h("div", { className: "dmp-bucket-list" }, buckets.map((entry) => h("button", {
              key: entry.name,
              type: "button",
              className: "dmp-bucket" + (props.bucket === entry.name ? " active" : ""),
              title: entry.name,
              onClick: () => props.onPick(entry.name),
            },
              h("span", { className: "dmp-bucket-name" }, entry.name),
              h("span", { className: "dmp-bucket-count" }, String(entry.count))))));
    }

    function TagCloudCard(props) {
      const tagCounts = props.tagCounts || [];
      return h("div", { className: "dmp-card" },
        h("div", { className: "dmp-card-title" }, T.overviewTagsTitle,
          h("span", { className: "dmp-card-title-hint" }, String(tagCounts.length) + " 个")),
        tagCounts.length === 0
          ? h("div", { className: "dmp-empty-hint" }, "尚未在 frontmatter 中发现 memory_tags。")
          : h("div", { className: "dmp-tagcloud" }, tagCounts.slice(0, 24).map((entry) => h(Chip, {
              key: entry.name,
              tone: props.tag === entry.name ? "accent" : undefined,
              title: String(entry.count) + " 条",
              onClick: () => props.onPick(entry.name),
            }, entry.name + " " + String(entry.count)))));
    }

    function RecentCard(props) {
      const notes = (props.notes || []).slice().sort((left, right) => right.mtimeMs - left.mtimeMs).slice(0, 8);
      return h("div", { className: "dmp-card" },
        h("div", { className: "dmp-card-title" }, T.overviewRecentTitle),
        notes.length === 0
          ? h("div", { className: "dmp-empty-hint" }, T.notesLoading)
          : h("div", { className: "dmp-recent" }, notes.map((note) => h("button", {
              key: note.path,
              type: "button",
              className: "dmp-recent-row",
              title: note.path,
              onClick: () => props.onOpen(note.path),
            },
              h("span", { className: "dmp-recent-title" }, note.title),
              h("span", { className: "dmp-recent-meta" }, formatRelative(note.mtimeMs))))));
    }

    function TimelineCard(props) {
      const runtime = props.runtime || {};
      const data = runtime.data || {};
      const autoMemory = data.autoMemory || null;
      const tasks = autoMemory && Array.isArray(autoMemory.recentTasks) ? autoMemory.recentTasks : [];
      const notes = props.notes || [];
      const filesFor = (task) => {
        const start = parseTime(task.startedAt || task.queuedAt);
        const finish = parseTime(task.finishedAt || task.startedAt);
        if (!Number.isFinite(start)) return [];
        const upper = Number.isFinite(finish) ? finish + 180000 : start + 600000;
        return notes.filter((note) => note.mtimeMs >= start - 60000 && note.mtimeMs <= upper).sort((left, right) => right.mtimeMs - left.mtimeMs).slice(0, 5);
      };
      const phaseLabel = { completed: T.taskCompleted, failed: T.taskFailed, running: T.taskRunning, cancelled: T.taskCancelled, queued: T.taskQueued };
      return h("div", { className: "dmp-card" },
        h("div", { className: "dmp-card-title" }, T.overviewTimelineTitle,
          h("span", { className: "dmp-card-title-hint" }, "倒序 · 最近 " + String(tasks.length) + " 次")),
        runtime.status === "error" ? h(Notice, { tone: "error", text: T.errorPrefix + runtime.error, onRetry: props.onRetry }) : null,
        tasks.length === 0
          ? h("div", { className: "dmp-empty-hint" }, T.timelineEmpty)
          : h("div", { className: "dmp-timeline" }, tasks.map((task, index) => {
              const files = filesFor(task);
              const tone = task.phase === "failed" ? "bad" : task.phase === "completed" ? "ok" : "run";
              return h("div", { className: "dmp-tl " + "dmp-tl-" + tone, key: String(task.id || index) },
                h("span", { className: "dmp-tl-dot" }),
                h("div", { className: "dmp-tl-body" },
                  h("div", { className: "dmp-tl-head" },
                    h("span", { className: "dmp-tl-time" }, formatTime(task.startedAt || task.queuedAt)),
                    h(Chip, { tone: task.phase === "failed" ? "bad" : task.phase === "completed" ? "green" : "muted" }, phaseLabel[task.phase] || String(task.phase || "—")),
                    h("span", { className: "dmp-hint-inline" }, String(task.turns || 0) + " " + T.timelineTurns + " · " + String(task.messages || 0) + " " + T.timelineMessages),
                    task.finishedAt ? h("span", { className: "dmp-hint-inline" }, formatClock(task.finishedAt)) : null),
                  task.error ? h("div", { className: "dmp-bad dmp-tl-error" }, String(task.error)) : null,
                  files.length
                    ? h("div", { className: "dmp-tl-files" }, files.map((note) => h("button", {
                        key: note.path,
                        type: "button",
                        className: "dmp-tl-file",
                        title: note.path,
                        onClick: () => props.onOpen(note.path),
                      }, note.title)))
                    : h("div", { className: "dmp-empty-hint dmp-tl-nofiles" }, T.timelineFiles + "：" + T.timelineNoFiles)));
            })));
    }

    /* ------------------------------------------------------------ styles */

    const STYLE_ID = "dmp-styles";

    function installStyles() {
      if (typeof document === "undefined") return;
      const existing = document.getElementById(STYLE_ID);
      if (existing) existing.remove();
      const style = document.createElement("style");
      style.id = STYLE_ID;
      style.textContent = [
        ".dmp-root{--dmp-bg:transparent;--dmp-border:#e6dfd8;--dmp-border-soft:rgba(95,75,60,.18);--dmp-surface:#f5f0e8;--dmp-surface-2:rgba(20,20,19,.05);--dmp-surface-3:rgba(20,20,19,.08);--dmp-accent:#a44a26;--dmp-accent-soft:rgba(217,119,87,.16);--dmp-on-accent:#fff;--dmp-ok:#2c7a50;--dmp-ok-soft:rgba(44,122,80,.14);--dmp-ok-line:rgba(44,122,80,.45);--dmp-warn:#8a6118;--dmp-warn-soft:rgba(138,97,24,.14);--dmp-warn-line:rgba(138,97,24,.45);--dmp-bad:#a63a2e;--dmp-bad-soft:rgba(166,58,46,.12);--dmp-bad-line:rgba(166,58,46,.45);--dmp-mark:rgba(224,167,102,.45);--dmp-badge-hybrid-bg:#9c4220;--dmp-badge-hybrid-fg:#fff6ef;--dmp-badge-hybrid-line:#7c3216;--dmp-badge-vector-bg:#c9764a;--dmp-badge-vector-fg:#231208;--dmp-badge-vector-line:#a85e36;--dmp-badge-keyword-bg:#f2e0cb;--dmp-badge-keyword-fg:#402613;--dmp-badge-keyword-line:#dfc7a8;--dmp-code-bg:#f1eae0;--dmp-text:#141413;--dmp-muted:rgba(20,20,19,.62);display:flex;flex-direction:column;height:100%;min-height:0;padding:14px 18px 12px;gap:10px;box-sizing:border-box;font-size:13px;color:var(--dmp-text);background:var(--dmp-bg)}",
        "body[data-ds-dark-theme] .dmp-root{--dmp-border:rgba(250,249,245,.17);--dmp-border-soft:rgba(250,249,245,.10);--dmp-surface:#1f1e1b;--dmp-surface-2:rgba(250,249,245,.07);--dmp-surface-3:rgba(250,249,245,.10);--dmp-accent:#e08963;--dmp-accent-soft:rgba(224,137,99,.18);--dmp-on-accent:#1a1917;--dmp-ok:#7bc49a;--dmp-ok-soft:rgba(123,196,154,.16);--dmp-ok-line:rgba(123,196,154,.42);--dmp-warn:#e0a766;--dmp-warn-soft:rgba(224,167,102,.16);--dmp-warn-line:rgba(224,167,102,.42);--dmp-bad:#e58e82;--dmp-bad-soft:rgba(229,142,130,.16);--dmp-bad-line:rgba(229,142,130,.42);--dmp-mark:rgba(224,167,102,.32);--dmp-badge-hybrid-bg:#a8411a;--dmp-badge-hybrid-fg:#fff3ea;--dmp-badge-hybrid-line:#c25a2c;--dmp-badge-vector-bg:#e09a70;--dmp-badge-vector-fg:#1e1006;--dmp-badge-vector-line:#c78559;--dmp-badge-keyword-bg:#f2dcc2;--dmp-badge-keyword-fg:#3a2210;--dmp-badge-keyword-line:#d8be9e;--dmp-code-bg:#26241f;--dmp-text:#faf9f5;--dmp-muted:rgba(250,249,245,.62)}",
        ".dmp-head{display:flex;flex-direction:column;gap:8px;flex:0 0 auto}",
        ".dmp-head-main{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}",
        ".dmp-head-title{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}",
        ".dmp-title{margin:0;font-size:17px;font-weight:650;letter-spacing:.01em}",
        ".dmp-head-sub{font-size:12px;opacity:.6}",
        ".dmp-head-tools{display:flex;align-items:center;gap:8px}",
        ".dmp-progress{display:inline-flex;align-items:center;gap:6px;font-size:12px;opacity:.66}",
        ".dmp-tabs{display:flex;gap:4px;border-bottom:1px solid var(--dmp-border-soft);padding-bottom:0}",
        ".dmp-tab{appearance:none;border:0;background:transparent;color:inherit;font:inherit;font-size:13px;padding:6px 12px 7px;border-radius:8px 8px 0 0;cursor:pointer;opacity:.66;display:inline-flex;align-items:center;gap:6px;border-bottom:2px solid transparent}",
        ".dmp-tab:hover{opacity:.9;background:var(--dmp-surface)}",
        ".dmp-tab.active{opacity:1;font-weight:600;border-bottom-color:var(--dmp-accent);background:var(--dmp-surface)}",
        ".dmp-tab-badge{font-size:11px;opacity:.7;background:var(--dmp-surface-2);border-radius:9px;padding:0 6px;line-height:16px}",
        ".dmp-content{flex:1;min-height:0;display:flex;flex-direction:column}",
        ".dmp-scroll{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:10px;padding-right:2px}",
        ".dmp-btn{appearance:none;font:inherit;font-size:12px;padding:5px 12px;border-radius:8px;border:1px solid var(--dmp-border);background:var(--dmp-surface);color:inherit;cursor:pointer;white-space:nowrap}",
        ".dmp-btn:hover{background:var(--dmp-surface-2)}",
        ".dmp-btn:disabled{opacity:.45;cursor:default}",
        ".dmp-btn-small{padding:3px 9px;font-size:11.5px}",
        ".dmp-btn.active{border-color:var(--dmp-accent);background:var(--dmp-accent-soft);font-weight:600}",
        ".dmp-btn-primary{border-color:var(--dmp-accent);background:var(--dmp-accent);color:var(--dmp-on-accent)}",
        ".dmp-link-btn{appearance:none;border:0;background:transparent;color:var(--dmp-accent);font:inherit;font-size:11.5px;cursor:pointer;padding:0}",
        ".dmp-link-btn:hover{text-decoration:underline}",
        ".dmp-input,.dmp-select{font:inherit;font-size:12.5px;padding:6px 9px;border-radius:8px;border:1px solid var(--dmp-border);background:var(--dmp-surface);color:inherit;min-width:0}",
        ".dmp-input{flex:1}",
        ".dmp-input-large{padding:8px 12px;font-size:13.5px}",
        ".dmp-input:focus,.dmp-select:focus{outline:2px solid var(--dmp-accent-soft);outline-offset:1px;border-color:var(--dmp-accent)}",
        ".dmp-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:10px;align-items:start}",
        ".dmp-grid-status{grid-template-columns:minmax(0,1.05fr) minmax(0,1fr)}",
        ".dmp-col{display:flex;flex-direction:column;gap:10px;min-width:0}",
        ".dmp-card{border:1px solid var(--dmp-border-soft);border-radius:12px;padding:10px 12px;background:var(--dmp-surface);display:flex;flex-direction:column;gap:8px;min-width:0}",
        ".dmp-card-title{font-size:12.5px;font-weight:650;display:flex;align-items:center;justify-content:space-between;gap:8px}",
        ".dmp-card-title-hint{font-weight:400;opacity:.6;font-size:11.5px}",
        ".dmp-statrow{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:8px}",
        ".dmp-stat{appearance:none;font:inherit;color:inherit;border:1px solid var(--dmp-border-soft);background:var(--dmp-surface);border-radius:12px;padding:9px 12px;display:flex;flex-direction:column;gap:2px;text-align:left;cursor:default}",
        ".dmp-stat-link{cursor:pointer}",
        ".dmp-stat-link:hover{background:var(--dmp-surface-2)}",
        ".dmp-stat-value{font-size:18px;font-weight:650;line-height:1.15}",
        ".dmp-stat-label{font-size:11.5px;opacity:.62}",
        ".dmp-bucket-list{display:flex;flex-direction:column;gap:2px;max-height:260px;overflow:auto}",
        ".dmp-bucket{appearance:none;font:inherit;font-size:12px;color:inherit;background:transparent;border:0;border-radius:7px;padding:4px 7px;display:flex;justify-content:space-between;gap:8px;cursor:pointer;text-align:left}",
        ".dmp-bucket:hover{background:var(--dmp-surface-2)}",
        ".dmp-bucket.active{background:var(--dmp-accent-soft);font-weight:600}",
        ".dmp-bucket-name{font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:11.5px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
        ".dmp-bucket-count{opacity:.6;font-size:11px}",
        ".dmp-tagcloud{display:flex;flex-wrap:wrap;gap:5px}",
        ".dmp-chip{display:inline-flex;align-items:center;gap:4px;font-size:11px;line-height:16px;padding:1px 7px;border-radius:20px;border:1px solid var(--dmp-border-soft);background:var(--dmp-surface-2);white-space:nowrap}",
        ".dmp-chip[role=button]{cursor:pointer}",
        ".dmp-chip-accent{border-color:var(--dmp-accent);background:var(--dmp-accent-soft);color:var(--dmp-accent);font-weight:600}",
        ".dmp-chip-green{border-color:var(--dmp-ok-line);background:var(--dmp-ok-soft);color:var(--dmp-ok)}",
        ".dmp-chip-violet{border-color:var(--dmp-warn-line);background:var(--dmp-warn-soft);color:var(--dmp-warn)}",
        ".dmp-chip-badge-hybrid{border-color:var(--dmp-badge-hybrid-line);background:var(--dmp-badge-hybrid-bg);color:var(--dmp-badge-hybrid-fg);font-weight:650}",
        ".dmp-chip-badge-vector{border-color:var(--dmp-badge-vector-line);background:var(--dmp-badge-vector-bg);color:var(--dmp-badge-vector-fg)}",
        ".dmp-chip-badge-keyword{border-color:var(--dmp-badge-keyword-line);background:var(--dmp-badge-keyword-bg);color:var(--dmp-badge-keyword-fg)}",
        ".dmp-chip-bad{border-color:var(--dmp-bad-line);background:var(--dmp-bad-soft);color:var(--dmp-bad)}",
        ".dmp-chip-muted{opacity:.78}",
        ".dmp-recent{display:flex;flex-direction:column;gap:1px}",
        ".dmp-recent-row{appearance:none;font:inherit;color:inherit;background:transparent;border:0;border-radius:7px;padding:4px 7px;display:flex;justify-content:space-between;gap:10px;cursor:pointer;text-align:left}",
        ".dmp-recent-row:hover{background:var(--dmp-surface-2)}",
        ".dmp-recent-title{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12.5px}",
        ".dmp-recent-meta{opacity:.64;font-size:11px;white-space:nowrap}",
        ".dmp-split{flex:1;min-height:0;display:grid;grid-template-columns:minmax(240px,320px) minmax(0,1fr);gap:10px}",
        ".dmp-listpane{display:flex;flex-direction:column;gap:7px;min-height:0;border:1px solid var(--dmp-border-soft);border-radius:12px;padding:9px;background:var(--dmp-surface)}",
        ".dmp-filters{display:flex;flex-direction:column;gap:6px}",
        ".dmp-filter-row{display:flex;gap:6px;flex-wrap:wrap}",
        ".dmp-select{flex:1;min-width:88px;font-size:11.5px;padding:4px 6px}",
        ".dmp-list-meta{display:flex;align-items:center;gap:8px;font-size:11px;opacity:.66;flex-wrap:wrap}",
        ".dmp-hint-inline{font-size:11px;opacity:.62}",
        ".dmp-list{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;gap:4px}",
        ".dmp-note{appearance:none;font:inherit;color:inherit;text-align:left;background:transparent;border:1px solid transparent;border-radius:9px;padding:6px 8px;display:flex;flex-direction:column;gap:3px;cursor:pointer}",
        ".dmp-note:hover{background:var(--dmp-surface-2)}",
        ".dmp-note.active{background:var(--dmp-accent-soft);border-color:var(--dmp-accent)}",
        ".dmp-note-title{font-size:12.5px;font-weight:600;line-height:1.3;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
        ".dmp-note-summary{font-size:11.5px;opacity:.66;line-height:1.35;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}",
        ".dmp-note-meta{display:flex;gap:7px;align-items:center;font-size:10.5px;opacity:.64;flex-wrap:wrap}",
        ".dmp-note-path{font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:60%}",
        ".dmp-note-kind{border:1px solid var(--dmp-border-soft);border-radius:6px;padding:0 4px}",
        ".dmp-note-tags{display:flex;gap:4px;flex-wrap:wrap}",
        ".dmp-detail{flex:1;min-width:0;min-height:0;display:flex;flex-direction:column;border:1px solid var(--dmp-border-soft);border-radius:12px;background:var(--dmp-surface);overflow:hidden}",
        ".dmp-detail-empty{align-items:center;justify-content:center}",
        ".dmp-detail-head{flex:0 0 auto;display:flex;flex-direction:column;gap:6px;padding:10px 14px;border-bottom:1px solid var(--dmp-border-soft);background:var(--dmp-surface-2)}",
        ".dmp-detail-titlerow{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}",
        ".dmp-dtitle{margin:0;font-size:15px;font-weight:650;line-height:1.35}",
        ".dmp-detail-actions{display:flex;gap:5px;flex:0 0 auto}",
        ".dmp-detail-meta{display:flex;gap:6px;align-items:center;flex-wrap:wrap;font-size:11px;opacity:.8}",
        ".dmp-path{font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:11px;background:var(--dmp-surface);border:1px solid var(--dmp-border-soft);border-radius:6px;padding:1px 6px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
        ".dmp-detail-tags{display:flex;gap:4px;flex-wrap:wrap}",
        ".dmp-hitbar{display:flex;align-items:center;gap:10px;font-size:11.5px;color:var(--dmp-accent);background:var(--dmp-accent-soft);border-radius:7px;padding:3px 8px}",
        ".dmp-detail-body{flex:1;min-height:0;overflow:auto;padding:12px 16px 24px;line-height:1.68}",
        ".dmp-h{margin:14px 0 6px;font-weight:650;line-height:1.4}",
        ".dmp-h1{font-size:16px}.dmp-h2{font-size:15px}.dmp-h3{font-size:14px}.dmp-h4,.dmp-h5,.dmp-h6{font-size:13px}",
        ".dmp-p{margin:0 0 8px}",
        ".dmp-ul,.dmp-ol{margin:0 0 8px;padding-left:20px;display:flex;flex-direction:column;gap:2px}",
        ".dmp-quote{margin:0 0 8px;padding:6px 10px;border-left:3px solid var(--dmp-border);background:var(--dmp-surface-2);border-radius:0 8px 8px 0;opacity:.9}",
        ".dmp-hr{border:0;border-top:1px solid var(--dmp-border-soft);margin:12px 0}",
        ".dmp-codeblock{margin:0 0 10px;border:1px solid var(--dmp-border-soft);border-radius:9px;overflow:hidden;background:var(--dmp-code-bg)}",
        ".dmp-codeblock-info{font-size:10.5px;opacity:.6;padding:3px 9px;border-bottom:1px solid var(--dmp-border-soft)}",
        ".dmp-pre{margin:0;padding:9px 11px;font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:11.5px;line-height:1.55;overflow:auto;white-space:pre-wrap;word-break:break-word}",
        ".dmp-table{border-collapse:collapse;width:100%;font-size:12px;margin:0 0 10px}",
        ".dmp-table th,.dmp-table td{border:1px solid var(--dmp-border-soft);padding:4px 8px;text-align:left;vertical-align:top}",
        ".dmp-table th{background:var(--dmp-surface-2);font-weight:600}",
        ".dmp-link{color:var(--dmp-accent);text-decoration:none}",
        ".dmp-link:hover{text-decoration:underline}",
        ".dmp-wikilink{appearance:none;border:0;background:var(--dmp-accent-soft);color:var(--dmp-accent);font:inherit;font-size:12px;border-radius:6px;padding:0 5px;cursor:pointer}",
        ".dmp-source{padding:6px 0;font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:11.5px;line-height:1.6}",
        ".dmp-source-line{display:flex;gap:10px;padding:0 6px;border-left:2px solid transparent}",
        ".dmp-source-line:hover{background:var(--dmp-surface-2)}",
        ".dmp-source-hit{background:var(--dmp-accent-soft);border-left-color:var(--dmp-accent)}",
        ".dmp-gutter{flex:0 0 42px;text-align:right;opacity:.6;user-select:none;font-size:10.5px;padding-top:1px}",
        ".dmp-source-text{white-space:pre-wrap;word-break:break-word;flex:1;min-width:0}",
        ".dmp-searchform{display:flex;gap:8px}",
        ".dmp-searchresult{display:flex;flex-direction:column;gap:8px}",
        ".dmp-searchhead{display:flex;align-items:center;gap:10px;flex-wrap:wrap;font-size:12px}",
        ".dmp-query{font-weight:650}",
        ".dmp-hit{border:1px solid var(--dmp-border-soft);border-radius:11px;background:var(--dmp-surface);display:flex;flex-direction:column;overflow:hidden}",
        ".dmp-hit-head{display:flex;align-items:center;gap:6px;flex-wrap:wrap;padding:7px 11px;border-bottom:1px solid var(--dmp-border-soft);background:var(--dmp-surface-2)}",
        ".dmp-hit-path{appearance:none;border:0;background:transparent;color:inherit;font:inherit;font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:11.5px;cursor:pointer;padding:0;text-align:left}",
        ".dmp-hit-path:hover{color:var(--dmp-accent);text-decoration:underline}",
        ".dmp-hit-body{max-height:132px;overflow:hidden;position:relative}",
        ".dmp-hit-body.open{max-height:none}",
        ".dmp-hit-text{margin:0;padding:8px 11px;font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:11.5px;line-height:1.55;white-space:pre-wrap;word-break:break-word}",
        ".dmp-hit-foot{display:flex;gap:12px;align-items:center;padding:4px 11px;border-top:1px solid var(--dmp-border-soft)}",
        ".dmp-mark{background:var(--dmp-mark);color:inherit;border-radius:3px;padding:0 1px}",
        ".dmp-tablewrap{overflow:auto;max-height:52vh;border:1px solid var(--dmp-border-soft);border-radius:9px}",
        ".dmp-indextable{width:100%;border-collapse:collapse;font-size:11.5px}",
        ".dmp-indextable th{position:sticky;top:0;background:var(--dmp-surface-2);backdrop-filter:blur(4px);text-align:left;padding:5px 8px;border-bottom:1px solid var(--dmp-border);font-weight:650;white-space:nowrap}",
        ".dmp-indextable td{padding:4px 8px;border-bottom:1px solid var(--dmp-border-soft);vertical-align:top}",
        ".dmp-indextable .num{text-align:right;white-space:nowrap}",
        ".dmp-indextable tbody tr{cursor:pointer}",
        ".dmp-indextable tbody tr:hover{background:var(--dmp-surface-2)}",
        ".dmp-indextable tbody tr.active{background:var(--dmp-accent-soft)}",
        ".dmp-indextitle{display:block;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:34ch}",
        ".dmp-indexpath{display:block;font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:10.5px;opacity:.64;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:34ch}",
        ".dmp-provtable{display:flex;flex-direction:column;gap:2px;max-height:240px;overflow:auto}",
        ".dmp-provrow{appearance:none;font:inherit;color:inherit;background:transparent;border:0;border-radius:7px;padding:3px 6px;display:grid;grid-template-columns:minmax(0,1fr) auto auto auto auto;gap:8px;align-items:center;cursor:pointer;text-align:left;font-size:11px}",
        ".dmp-provrow:hover{background:var(--dmp-surface-2)}",
        ".dmp-provpath{font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
        ".dmp-provscore{opacity:.66;white-space:nowrap;font-size:10.5px}",
        ".dmp-switchrow{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:5px 0;border-bottom:1px dashed var(--dmp-border-soft)}",
        ".dmp-switchlabel{display:flex;flex-direction:column;gap:1px;min-width:0}",
        ".dmp-switch-title{font-size:12.5px;font-weight:600}",
        ".dmp-switch{appearance:none;font:inherit;border:1px solid var(--dmp-border);background:var(--dmp-surface-2);color:inherit;border-radius:20px;padding:2px 9px 2px 3px;display:inline-flex;align-items:center;gap:6px;cursor:pointer;flex:0 0 auto}",
        ".dmp-switch.on{border-color:var(--dmp-ok);background:var(--dmp-ok-soft)}",
        ".dmp-switch:disabled{opacity:.5;cursor:default}",
        ".dmp-switch-knob{width:14px;height:14px;border-radius:50%;background:var(--dmp-border);display:inline-block;transition:transform .15s ease, background .15s ease}",
        ".dmp-switch.on .dmp-switch-knob{background:var(--dmp-ok);transform:translateX(1px)}",
        ".dmp-switch-text{font-size:11.5px}",
        ".dmp-switchfoot{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding-top:4px}",
        ".dmp-kv{display:grid;grid-template-columns:auto 1fr;gap:4px 12px;font-size:11.5px}",
        ".dmp-kv span{opacity:.6}",
        ".dmp-kv b{font-weight:600}",
        ".dmp-timeline{display:flex;flex-direction:column;gap:2px;max-height:46vh;overflow:auto;padding-left:2px}",
        ".dmp-tl{display:flex;gap:9px;padding:5px 0}",
        ".dmp-tl-dot{flex:0 0 8px;width:8px;height:8px;border-radius:50%;margin-top:5px;background:var(--dmp-border)}",
        ".dmp-tl-ok .dmp-tl-dot{background:var(--dmp-ok)}",
        ".dmp-tl-bad .dmp-tl-dot{background:var(--dmp-bad)}",
        ".dmp-tl-run .dmp-tl-dot{background:var(--dmp-warn)}",
        ".dmp-tl-body{display:flex;flex-direction:column;gap:3px;min-width:0;flex:1}",
        ".dmp-tl-head{display:flex;align-items:center;gap:7px;flex-wrap:wrap;font-size:11.5px}",
        ".dmp-tl-time{font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:11px}",
        ".dmp-tl-error{font-size:11px;word-break:break-word}",
        ".dmp-tl-files{display:flex;gap:4px;flex-wrap:wrap}",
        ".dmp-tl-file{appearance:none;font:inherit;font-size:10.5px;color:inherit;background:var(--dmp-surface-2);border:1px solid var(--dmp-border-soft);border-radius:6px;padding:1px 6px;cursor:pointer;max-width:28ch;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
        ".dmp-tl-file:hover{border-color:var(--dmp-accent);color:var(--dmp-accent)}",
        ".dmp-tl-nofiles{font-size:10.5px}",
        ".dmp-empty{display:flex;flex-direction:column;gap:4px;align-items:center;justify-content:center;padding:26px 16px;text-align:center;border:1px dashed var(--dmp-border);border-radius:12px;background:var(--dmp-surface)}",
        ".dmp-empty-title{font-size:12.5px;font-weight:600}",
        ".dmp-empty-hint{font-size:11.5px;opacity:.62;max-width:52ch;line-height:1.5}",
        ".dmp-loading{display:flex;align-items:center;gap:8px;font-size:12px;opacity:.7;padding:10px 4px}",
        ".dmp-spinner{width:11px;height:11px;border-radius:50%;border:2px solid var(--dmp-border);border-top-color:var(--dmp-accent);display:inline-block;animation:dmp-spin .8s linear infinite}",
        "@keyframes dmp-spin{to{transform:rotate(360deg)}}",
        ".dmp-notice{display:flex;align-items:center;gap:10px;font-size:12px;border-radius:9px;padding:6px 10px;border:1px solid var(--dmp-border-soft);background:var(--dmp-surface-2)}",
        ".dmp-notice-error{border-color:var(--dmp-bad-line);background:var(--dmp-bad-soft);color:var(--dmp-bad)}",
        ".dmp-notice-text{flex:1;min-width:0;word-break:break-word}",
        ".dmp-ok{color:var(--dmp-ok);font-size:11.5px}",
        ".dmp-bad{color:var(--dmp-bad);font-size:11.5px}",
        ".dmp-space{display:inline-flex;align-items:center;gap:6px;font-size:12px}",
        ".dmp-space-label{opacity:.62}",
        ".dmp-space-select{flex:0 0 auto;min-width:118px;font-size:12px;padding:4px 8px}",
        ".dmp-linkstrip{display:flex;gap:6px;align-items:center;flex-wrap:wrap}",
        ".dmp-linkstat{appearance:none;font:inherit;font-size:11px;color:inherit;background:var(--dmp-surface);border:1px solid var(--dmp-border-soft);border-radius:20px;padding:1px 8px;cursor:pointer}",
        ".dmp-linkstat:hover{border-color:var(--dmp-accent);color:var(--dmp-accent)}",
        ".dmp-linksview{display:flex;flex-direction:column;gap:12px;line-height:1.5}",
        ".dmp-graphwrap{border:1px solid var(--dmp-border-soft);border-radius:12px;background:var(--dmp-surface-2);padding:6px 8px}",
        ".dmp-graph{display:block;font-size:12.5px;overflow:visible}",
        ".dmp-graph text{fill:var(--dmp-text);fill-opacity:.82}",
        ".dmp-graph-node{cursor:pointer}",
        ".dmp-graph-node:hover text{fill:var(--dmp-accent);fill-opacity:1;font-weight:600}",
        ".dmp-graph-node:hover circle{stroke:var(--dmp-text);stroke-width:1.5}",
        ".dmp-graph-center circle{fill:var(--dmp-text)}",
        ".dmp-graph-center text{font-weight:650;fill-opacity:1;font-size:12px}",
        ".dmp-graph-legend{display:flex;gap:14px;font-size:11px;opacity:.72;padding:2px 4px}",
        ".dmp-graph-legend i{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px;vertical-align:middle}",
        ".dmp-linksec{display:flex;flex-direction:column;gap:4px}",
        ".dmp-linksec-title{font-size:12.5px;font-weight:650;display:flex;align-items:center;gap:8px}",
        ".dmp-linklist{display:flex;flex-direction:column;gap:2px}",
        ".dmp-linkrow{appearance:none;font:inherit;color:inherit;background:transparent;border:1px solid transparent;border-radius:8px;padding:4px 8px;display:flex;flex-direction:column;gap:1px;text-align:left;cursor:pointer}",
        ".dmp-linkrow:hover{background:var(--dmp-surface-2);border-color:var(--dmp-border-soft)}",
        ".dmp-linkrow-title{font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
        ".dmp-linkrow-path{font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:10.5px;opacity:.6;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
        ".dmp-linkrow-missing .dmp-linkrow-title{opacity:.6;font-weight:400;text-decoration:line-through dotted}",
        ".dmp-hotview{gap:10px}",
        ".dmp-hotgraph{font-size:12.5px}",
        ".dmp-graphbox{width:100%;overflow-x:auto;overflow-y:hidden}",
        ".dmp-graphbox.big{height:100%;overflow:auto}",
        ".dmp-graphbox.big .dmp-graph{font-size:14px}",
        ".dmp-root{position:relative}",
        ".dmp-overlay{position:absolute;inset:0;z-index:30;display:flex;flex-direction:column;gap:8px;padding:14px 18px;background:#faf9f5;box-shadow:0 0 0 1px var(--dmp-border-soft)}",
        "body[data-ds-dark-theme] .dmp-overlay{background:#1a1917}",
        ".dmp-overlay-head{display:flex;align-items:center;gap:12px;flex:0 0 auto}",
        ".dmp-overlay-head b{font-size:15px}",
        ".dmp-overlay-head .dmp-btn{margin-left:auto}",
        ".dmp-overlay-body{flex:1;min-height:0;border:1px solid var(--dmp-border-soft);border-radius:12px;background:var(--dmp-surface);padding:6px}",
        ".dmp-expand{margin-left:auto}",
        ".dmp-graph-legend{align-items:center}",
        ".dmp-hotedge{fill:none}",
        ".dmp-hotedge.strong{stroke-width:2.2}",
        ".dmp-hotnode-public rect{fill:var(--dmp-accent);stroke:var(--dmp-surface);stroke-width:1.5}",
        ".dmp-hotid{font-weight:700;fill-opacity:1}",
        ".dmp-graph-more{font-size:11.5px;opacity:.7;padding:2px 6px;display:flex;gap:4px;align-items:center}",
        ".dmp-notesview{gap:10px}",
        ".dmp-flowgraph{font-size:13px}",
        ".dmp-flowedge{fill:none;stroke-width:1.5;stroke-opacity:.5}",
        ".dmp-flowedge.on{stroke-width:2.8;stroke-opacity:1}",
        ".dmp-flownode{cursor:pointer}",
        ".dmp-flownode:hover text,.dmp-flownode.on text{fill:var(--dmp-accent);fill-opacity:1;font-weight:600}",
        ".dmp-flownode:hover circle,.dmp-flownode.on circle{stroke:var(--dmp-text);stroke-width:1.5}",
        ".dmp-flowmid rect{fill:var(--dmp-warn-soft);stroke:var(--dmp-warn);stroke-width:1.2}",
        ".dmp-flowmid.on rect,.dmp-flowmid:hover rect{stroke-width:2.2}",
        ".dmp-flowspine{stroke:var(--dmp-warn);stroke-width:1.5;stroke-dasharray:3 3}",
        ".dmp-flowcenter{cursor:pointer}",
        ".dmp-flowcenter rect{fill:var(--dmp-text)}",
        ".dmp-flowcenter text{fill:var(--dmp-surface) !important;fill-opacity:1 !important;font-weight:650;font-size:13.5px}",
        ".dmp-notegraph{flex:0 0 auto}",
        ".dmp-split-tall{flex:0 0 auto;height:78vh;min-height:420px}",
        ".dmp-graphpage{gap:10px}",
        ".dmp-graphpick{position:relative;display:flex;flex-direction:column;gap:4px}",
        ".dmp-graphpick-list{display:flex;flex-direction:column;gap:1px;border:1px solid var(--dmp-border-soft);border-radius:10px;background:var(--dmp-surface);padding:4px;max-height:320px;overflow:auto}",
        ".dmp-graphcenter{gap:6px}",
        ".dmp-graphcenter-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}",
        ".dmp-graphcenter-main{display:flex;flex-direction:column;gap:2px;min-width:0}",
        ".dmp-graphcenter-title{font-size:16px;font-weight:650;line-height:1.4}",
        ".dmp-graphcenter-sub{font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:11px;opacity:.6;word-break:break-all}",
        ".dmp-graphcenter-summary{font-size:12.5px;line-height:1.6;opacity:.85}",
        ".dmp-colgraph{font-size:13px}",
        ".dmp-coledge{fill:none;stroke-width:1.4;stroke-opacity:.45}",
        ".dmp-coledge.on{stroke-width:2.6;stroke-opacity:.95}",
        ".dmp-colnode{cursor:pointer}",
        ".dmp-colnode:hover text,.dmp-colnode.on text{fill:var(--dmp-accent);fill-opacity:1;font-weight:600}",
        ".dmp-colnode:hover circle,.dmp-colnode.on circle{stroke:var(--dmp-text);stroke-width:1.5}",
        ".dmp-graph-center{cursor:pointer}",
        ".dmp-dtitle-wrap{display:flex;flex-direction:column;gap:2px;min-width:0}",
        ".dmp-dslug{font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:10.5px;opacity:.55;word-break:break-all}",
        ".dmp-indextable .dmp-indextitle{white-space:normal;max-width:52ch;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}",
        ".dmp-split{grid-template-columns:minmax(200px,36%) minmax(0,1fr)}",
        ".dmp-detail-titlerow{flex-wrap:wrap}",
        ".dmp-hotcol{font-weight:650;fill-opacity:.55 !important;font-size:11px}",
        ".dmp-hotedge{stroke:var(--dmp-border);stroke-width:1.1}",
        ".dmp-hotedge.lit{stroke:var(--dmp-accent);stroke-opacity:.55}",
        ".dmp-hotnode{cursor:pointer}",
        ".dmp-hotnode circle{stroke:var(--dmp-surface);stroke-width:1.5}",
        ".dmp-hotnode-persona circle{fill:var(--dmp-ok)}",
        ".dmp-hotnode-public circle{fill:var(--dmp-accent)}",
        ".dmp-hotnode-rule circle{fill:var(--dmp-warn)}",
        ".dmp-hotnode.dim{opacity:.28}",
        ".dmp-hotnode.on text{font-weight:700;fill:var(--dmp-accent);fill-opacity:1}",
        ".dmp-hotnode:hover text{fill:var(--dmp-accent);fill-opacity:1}",
        ".dmp-hotsec-title{font-size:13px;font-weight:650;display:flex;align-items:center;gap:8px;margin-top:4px}",
        ".dmp-hotgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:8px}",
        ".dmp-hotcard{border:1px solid var(--dmp-border-soft);border-radius:12px;background:var(--dmp-surface);padding:9px 11px;display:flex;flex-direction:column;gap:6px;transition:border-color .15s ease, box-shadow .15s ease}",
        ".dmp-hotcard.on{border-color:var(--dmp-accent);box-shadow:0 0 0 2px var(--dmp-accent-soft)}",
        ".dmp-hotcard.near{border-color:var(--dmp-accent-soft)}",
        ".dmp-hotcard-head{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}",
        ".dmp-hotcard-head b{font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);font-size:12px;color:var(--dmp-accent)}",
        ".dmp-hotcard-head span{font-weight:600;font-size:12.5px}",
        ".dmp-hotcard-text{font-size:12.5px;line-height:1.55}",
        ".dmp-hotcard-row{display:flex;gap:5px;align-items:baseline;flex-wrap:wrap;font-size:11.5px;line-height:1.5}",
        ".dmp-hotlabel{opacity:.6;flex:0 0 auto;font-size:11px}",
        ".dmp-hotfiles{word-break:break-all}",
        ".dmp-comps{display:flex;flex-direction:column;gap:3px;max-height:52vh;overflow:auto}",
        ".dmp-comp{display:grid;grid-template-columns:10px minmax(0,auto) minmax(0,1fr);gap:8px;align-items:center;font-size:11.5px;padding:2px 0}",
        ".dmp-comp-dot{width:8px;height:8px;border-radius:50%;background:var(--dmp-border)}",
        ".dmp-comp-dot.ok{background:var(--dmp-ok)}",
        ".dmp-comp-dot.bad{background:var(--dmp-bad)}",
        ".dmp-comp-name{font-family:var(--dsh-font-family-code-default,ui-monospace,Menlo,monospace);white-space:nowrap}",
        ".dmp-comp-facts{opacity:.66;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}",
        ".dmp-note-links{opacity:.8}",
      ].join(NL);
      document.head.appendChild(style);
    }

    function MemoryIcon({ size }) {
      const s = size || 18;
      return h(
        "svg",
        {
          width: s,
          height: s,
          viewBox: "0 0 24 24",
          fill: "none",
          stroke: "currentColor",
          strokeWidth: 1.6,
          strokeLinecap: "round",
          strokeLinejoin: "round",
          "aria-hidden": "true",
        },
        h("path", { d: "M12 3.2a3.2 3.2 0 0 1 3.2 3.2v.9a3 3 0 0 1 2.6 3v.7a3 3 0 0 1 0 5.9v.6a3 3 0 0 1-2.9 3h-.3a3.2 3.2 0 0 1-5.2 0h-.4a3 3 0 0 1-2.8-3v-.6a3 3 0 0 1 0-5.9v-.7a3 3 0 0 1 2.6-3v-.9A3.2 3.2 0 0 1 12 3.2z" }),
        h("path", { d: "M9.2 9.4h5.6M9.2 12h5.6M9.2 14.6h3.4" })
      );
    }

    // BEGIN generated space settings: node scripts/embed-space-settings.mjs --write
    function registerSpaceSettings(ctx, React) {
      const namespace = "steno-memory";
      const forms = ctx.configForms;
      if (!forms?.whileServed) return;
      const scope = forms.get(namespace);
      const h = React.createElement;
      const grid = { display: "grid", gap: 12, minWidth: 0 };
      const columns = { ...grid, gridTemplateColumns: "repeat(auto-fit, minmax(min(220px, 100%), 1fr))" };
      const control = {
        background: "transparent", color: "inherit", font: "inherit", minWidth: 0,
        border: "1px solid color-mix(in srgb, currentColor 24%, transparent)",
        padding: "7px 10px", borderRadius: 8,
      };
      const button = (title, onClick, disabled) => h("button", {
        type: "button", onClick, disabled, style: {
          ...control, cursor: disabled ? "default" : "pointer", opacity: disabled ? 0.55 : 1,
        },
      }, title);

      function configuredRows(snapshot) {
        // Prefer the saved entries, not fields synthesized by the schema. In
        // particular, renaming a legacy space must not change how it is hosted.
        const effective = snapshot.value?.spaces ?? [];
        const raw = snapshot.user?.spaces;
        const entries = Array.isArray(raw) && raw.length === effective.length &&
          raw.every((item, index) => item.id === effective[index].id) ? raw : effective;
        if (entries.some(row => row.id === "default") ||
            (entries.length && entries.every(row => row.managed === false))) return entries;
        return [{ id: "default", name: "默认空间" }, ...entries];
      }

      function newRow() {
        // Don't recycle IDs from the number of currently displayed spaces.
        const bytes = globalThis.crypto.getRandomValues(new Uint8Array(8));
        const id = "space-" + Array.from(bytes, n => n.toString(16).padStart(2, "0")).join("");
        return { id, name: "", workspaceDirs: [], autoMemoryEnabled: true };
      }

      function normalize(row) {
        const out = { ...row, name: (row.name ?? (row.id === "default" ? "默认空间" : row.id)).trim() };
        if (row.workspaceDirs) out.workspaceDirs = row.workspaceDirs.map(s => s.trim()).filter(Boolean);
        if (row.autoMemoryInterval != null) out.autoMemoryInterval = Number(row.autoMemoryInterval);
        if (row.autoMemoryRetryMs != null) out.autoMemoryRetryMs = Number(row.autoMemoryRetryMs);
        for (const field of ["dataDir", "hotDir", "tokenFile", "endpoint", "dreamCron"]) {
          if (typeof row[field] === "string") out[field] = row[field].trim();
        }
        return out;
      }

      function validate(rows) {
        const ids = new Set(), names = new Set(), dirs = new Set(), ports = new Set();
        for (const row of rows) {
          const id = row.id.toLowerCase();
          if (!/^[a-z][a-z0-9_-]{0,63}$/.test(id)) return "ID 须以英文字母开头，限 64 个英文字母、数字、连字符或下划线。";
          if (/^(con|prn|aux|nul|com\d|lpt\d)$/.test(id)) return "不可使用保留的空间 ID：" + row.id;
          if (ids.has(id)) return "空间 ID 重复：" + row.id;
          ids.add(id);
          if (!row.name) return "请填写显示名称：" + row.id;
          if (names.has(row.name.toLowerCase())) return "显示名称重复：" + row.name;
          names.add(row.name.toLowerCase());
          if (row.autoMemoryInterval != null &&
              (!Number.isInteger(row.autoMemoryInterval) || row.autoMemoryInterval < 1 || row.autoMemoryInterval > 1000)) {
            return row.name + "：自动记忆间隔须为 1–1000 的整数。";
          }
          if (row.autoMemoryRetryMs != null &&
              (!Number.isInteger(row.autoMemoryRetryMs) || row.autoMemoryRetryMs < 1000 || row.autoMemoryRetryMs > 60000)) {
            return row.name + "：重试间隔须为 1000–60000 毫秒的整数。";
          }
          if (row.dreamCron != null && !/^[0-9*,/-]+(?:\s+[0-9*,/-]+){4}$/.test(row.dreamCron)) {
            return row.name + "：请填写五段式梦境计划。";
          }
          for (const parent of row.workspaceDirs ?? []) {
            const win = /^(?:[A-Za-z]:[\\/]|\\\\)/.test(parent);
            if (!win && !parent.startsWith("/") && !/^~([\\/]|$)/.test(parent)) return row.name + "：请填写工作目录的绝对路径。";
            const key = (win ? parent.replaceAll("\\", "/").toLowerCase() : parent).replace(/\/+$/, "");
            if (dirs.has(key)) return "工作目录重复：" + parent;
            dirs.add(key);
          }
          if (row.managed === false && (!row.endpoint || !row.tokenFile)) {
            return row.name + "：外接空间须填写端点和令牌文件路径。";
          }
          for (const key of ["dataDir", "hotDir", "tokenFile"]) {
            if (row[key] && !/^(?:[a-zA-Z]:[\\/]|\\\\|\/|~(?:[\\/]|$))/.test(row[key])) {
              return row.name + "：" + key + " 请填写绝对路径。";
            }
          }
          if (row.endpoint) {
            const port = Number(/^http:\/\/127\.0\.0\.1:(\d+)\/?$/.exec(row.endpoint)?.[1]);
            if (!port || port > 65535) return row.name + "：请填写有效的本机回环端点。";
            if (ports.has(port)) return "端口重复：" + port;
            ports.add(port);
          }
        }
        return "";
      }

      function SpaceSettings({ view }) {
        const snapshot = React.useSyncExternalStore(
          React.useCallback(listener => scope.subscribe(listener), []),
          () => scope.getSnapshot(),
        );
        const [draft, setDraft] = React.useState(null);
        const [selected, select] = React.useState(0);
        const [saving, setSaving] = React.useState(false);
        const [notice, announce] = React.useState("");
        if (snapshot.status === "unavailable") return null;
        if (snapshot.status !== "ready") return "正在读取记忆空间…";
        const saved = configuredRows(snapshot);
        if (view === "summary") return saved.length + " 个独立记忆空间 · 管理目录绑定、自动记忆与梦境";
        const rows = draft?.rows ?? saved;
        const index = Math.min(selected, rows.length - 1);
        const row = rows[index];
        const isNew = index >= (draft?.savedCount ?? saved.length);
        const legacy = row.id === "default" ? snapshot.value : {};
        const inherited = !row.dataDir && !row.endpoint && Boolean(legacy.endpoint || legacy.autoStartBackend != null);
        const managed = row.managed ?? (inherited ? legacy.autoStartBackend ?? !legacy.endpoint : true);
        const pending = rows.map(normalize);
        const addsDefault = !pending.some(r => r.id === "default") && pending.some(r => r.managed !== false);
        const conflict = draft && snapshot.revision !== draft.revision;
        const error = !snapshot.writable ? "设置文件只读。"
          : conflict ? "配置已在其他窗口更改。请放弃草稿后重新编辑。"
          : draft ? validate(addsDefault ? [{ id: "default", name: "默认空间" }, ...pending] : pending) : "";
        const disabled = saving || !snapshot.writable || Boolean(conflict);
        const blocked = disabled || !draft || Boolean(error) || snapshot.revision == null;
        function stage(next) {
          announce("");
          setDraft({ rows: next, revision: draft?.revision ?? snapshot.revision, savedCount: draft?.savedCount ?? saved.length });
        }
        function edit(key, value) {
          stage(rows.map((item, i) => {
            if (i === index) return { ...item, [key]: value };
            // Never transfer a read grant to a different ID when editing an
            // unsaved entry, including transient duplicate IDs while typing.
            if (key === "id" && item.sharedReadSpaces?.includes(row.id) &&
                !rows.some((other, j) => j !== index && other.id === row.id)) {
              return { ...item, sharedReadSpaces: item.sharedReadSpaces.filter(id => id !== row.id) };
            }
            return item;
          }));
        }
        async function save() {
          if (blocked) return;
          setSaving(true);
          announce("");
          try {
            const accepted = await scope.mutate([{ op: "set", path: ["spaces"], value: pending }], draft.revision);
            if (accepted) {
              setDraft(null);
              announce("设置已保存。后端状态请在记忆面板查看。");
            } else announce("宿主未接受本次修改，草稿已保留。");
          } catch {
            announce("未能确认保存结果，请检查宿主连接。");
          } finally {
            setSaving(false);
          }
        }
        function field(key, label, fallback = "", options = {}) {
          const dirs = key === "workspaceDirs";
          return h("label", { style: { ...grid, gap: 5 } }, label, h(dirs ? "textarea" : "input", {
            style: control, name: key, disabled, spellCheck: false,
            value: dirs ? (row.workspaceDirs ?? []).join("\n") : row[key] ?? fallback,
            onChange: event => edit(key, dirs ? event.target.value.split(/\r?\n/) : event.target.value),
            ...options,
          }));
        }
        function check(key, title, checked, onChange = value => edit(key, value)) {
          return h("label", { key }, h("input", {
            name: key, type: "checkbox", checked, disabled, onChange: event => onChange(event.target.checked),
          }), " ", title);
        }
        const shared = row.sharedReadSpaces ?? [];
        return h("section", { style: grid, "aria-label": "独立记忆空间" },
          h("div", { style: { display: "flex", gap: 10, flexWrap: "wrap" } },
            h("select", {
              "aria-label": "编辑空间", value: index, style: { ...control, flex: 1 },
              onChange: event => select(Number(event.target.value)),
            }, rows.map((entry, i) => h("option", { key: i, value: i }, entry.name || entry.id))),
            button("新增空间", () => { stage([...rows, newRow()]); select(rows.length); }, disabled),
          ),
          addsDefault && h("small", null, "添加托管空间将同时创建默认空间。只接入已有服务时，请在高级设置关闭托管。"),
          field("name", "显示名称", row.id === "default" ? "默认空间" : row.id, { placeholder: "为空间起个名字" }),
          field("workspaceDirs", "绑定工作目录（每行一个绝对路径）", "", { rows: 3 }),
          h("div", { style: columns },
            check("autoMemoryEnabled", "自动记忆", row.autoMemoryEnabled ?? legacy.autoMemoryEnabled ?? (!inherited || managed)),
            field("autoMemoryInterval", "每隔多少轮写入", legacy.autoMemoryInterval ?? 5, { type: "number", min: 1, max: 1000 }),
          ),
          managed ? h("div", { style: columns },
            check("autoDreamEnabled", "自动梦境", row.autoDreamEnabled ?? legacy.autoDreamEnabled ?? false),
            field("dreamCron", "梦境计划（分 时 日 月 周）", legacy.dreamCron ?? "0 23 * * *"),
          ) : h("small", null, "外接后端的梦境由原服务管理。"),
          rows.length > 1 && h("details", null,
            h("summary", null, "允许本空间只读访问其他空间（" + shared.length + "）"),
            h("div", { style: grid }, rows.map((other, i) => i !== index &&
              rows.findIndex(candidate => candidate.id === other.id) === i && other.id !== row.id &&
              check("read:" + other.id, other.name || other.id, shared.includes(other.id), enabled => {
                edit("sharedReadSpaces", enabled ? [...shared, other.id] : shared.filter(id => id !== other.id));
              }))),
          ),
          h("details", null,
            h("summary", null, "高级设置 · " + row.id),
            h("div", { style: grid },
              field("id", "空间 ID（保存后固定）", "", { readOnly: !isNew }),
              field("autoMemoryRetryMs", "自动记忆重试间隔（毫秒）", legacy.autoMemoryRetryMs ?? 1000, { type: "number", min: 1000, max: 60000 }),
              check("managed", "由插件托管本机后端", managed),
              field("dataDir", "数据目录（绝对路径）", "", { placeholder: "自动分配" }),
              field("endpoint", "回环端点", "", { placeholder: legacy.endpoint || "自动分配" }),
              field("tokenFile", "令牌文件路径（不要填令牌本身）", "", { placeholder: legacy.tokenFile || "自动分配" }),
              field("hotDir", "热层目录", "", { placeholder: legacy.hotDir || "空间独立目录" }),
              check("sharedHotDir", "允许显式共用同一热层目录", row.sharedHotDir ?? false),
            ),
          ),
          h("div", { style: { display: "flex", gap: 8, flexWrap: "wrap" } },
            button(saving ? "正在保存…" : "保存空间设置", save, blocked),
            button("放弃修改", () => { setDraft(null); announce(""); select(0); }, !draft || saving),
          ),
          h("div", { role: error ? "alert" : "status" }, error || notice || (draft ? "有未保存的修改。" : "")),
        );
      }

      ctx.effect(() => forms.whileServed([namespace], () =>
        ctx.slots.inject("plugins.row.config", () => ctx.slots.register({
          name: "plugins.row.config",
          key: "@yuening0327/dsh-steno-plugin#steno-memory",
          label: () => "Steno 记忆空间",
        }, SpaceSettings)),
      ), "stenoMemory.spaceSettings()");
    }
    // END generated space settings

    function apply(ctx) {
      registerSpaceSettings(ctx, React);
      hostCtx = ctx;
      installStyles();
      ctx.slots.inject("sidebar.panellist", () =>
        ctx.slots.register(
          {
            name: "sidebar.panellist",
            id: "memory",
            order: 21,
            label: () => T.nav,
          },
          MemoryIcon
        )
      );
      ctx.slots.inject("main", () =>
        ctx.slots.register(
          {
            name: "main",
            key: "memory",
          },
          MemoryPanel
        )
      );
    }

    module.exports = { inject: ["slots", "connection", "configForms"], apply, NS, __test: { createStore, buildLinkGraph, wikiTargetsOf, MemoryPanel, HotGraph, GraphOverlay, LinkGraph, TimelineCard, setHost: (ctx) => { hostCtx = ctx; } } };
    return module.exports;
  },
});
