// The settings editor uses DSH's own revision-fenced settings transport, never
// the read-only memory panel RPC. Embed with scripts/embed-space-settings.mjs.
export function registerSpaceSettings(ctx, React) {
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
