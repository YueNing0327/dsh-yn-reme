import { buildSearchToolDescription } from './query-guide.mjs';

export const TOOL_STENO_SEARCH = 'steno_search';
export const TOOL_STENO_FIND = 'steno_find';
export const TOOL_STENO_LIST = 'steno_list';
export const TOOL_STENO_LOAD = 'steno_load';
export const TOOL_STENO_WRITE = 'steno_write';
export const TOOL_STENO_HOT = 'steno_hot';

function clampInt(value, min, max, fallback) {
  if (value === undefined || value === null || value === '') return fallback;
  const num = Math.round(Number(value));
  if (!Number.isFinite(num)) return fallback;
  return Math.max(min, Math.min(max, num));
}

function defaultDefineTool(definition) {
  return definition;
}

function isSubagentBlocked(config, exec) {
  return Boolean(config.rootAgentsOnly && exec?.agent?.session?.header?.origin === 'subagent');
}

export function registerStenoTools(ctx, { client, configSource, hotController, registry, alias, defineTool = defaultDefineTool }) {
  const getConfig = typeof configSource === 'function' ? configSource : () => configSource;
  const initialConfig = getConfig();
  const disposers = [];

  const registerOne = definition => {
    const execute = definition.execute;
    const write = definition.name === TOOL_STENO_WRITE;
    const hot = definition.name === TOOL_STENO_HOT;
    if (registry && !write && !hot) {
      definition.parameters.readSpace = {
        type: 'string', description: 'Optional explicit read of an authorized shared space ID. Omit to use this session’s own space.',
      };
    }
    definition.execute = async (args = {}, exec = {}) => {
      if (!registry) return execute(args, exec, { config: getConfig(), client, hotController });
      try {
        const session = exec.agent?.session;
        const owner = registry.route(session);
        const space = await registry.forTool(session, owner, args.readSpace, write || hot, exec.signal);
        if (hot && !space.enableHotTool) return 'Steno hot is disabled by configuration.';
        if (hot && space.hotEnabled) {
          await space.check(exec.signal);
          space.checkHot();
        }
        const result = await execute(args, exec, { config: space, client: space.client, hotController: space.hot });
        if (registry.get(space.id) !== space || registry.route(session) !== owner) {
          throw new Error('[' + space.id + '] Space binding changed');
        }
        return result;
      } catch (error) {
        return definition.name + ' failed: ' + error.message;
      }
    };
    const names = alias && definition.name === TOOL_STENO_SEARCH ? [definition.name, alias] : [definition.name];
    for (const name of names) {
      const dispose = ctx.tools.register(defineTool({ ...definition, name }));
      if (typeof dispose === 'function') disposers.push(dispose);
    }
  };

  // 1. steno_search (Memory recall: semantic retrieval + 4,500-token packing)
  registerOne({
    name: TOOL_STENO_SEARCH,
    description: buildSearchToolDescription({
      language: initialConfig.language,
      customQueryGuide: initialConfig.customQueryGuide,
    }),
    parameters: {
      query: {
        type: 'string',
        required: true,
        description: 'Primary focused memory search query (always preserved as q_0).',
      },
      queries: {
        type: 'array',
        items: { type: 'string' },
        description:
          'Optional supplementary sub-queries (1-2 neutral verification queries) for multi-angle independent recall. Deduplicated automatically with `query` kept first as q_0.',
      },
      limit: {
        type: 'integer',
        description: 'Maximum results, from 1 to 50.',
      },
      min_score: {
        type: 'number',
        description: 'Minimum score threshold; normally leave at 0.',
      },
    },
    async execute(args, exec, { config, client }) {
      if (isSubagentBlocked(config, exec)) {
        return 'Steno search skipped: rootAgentsOnly is enabled.';
      }

      const primary = typeof args.query === 'string' ? args.query.trim() : '';
      if (!primary) {
        return 'Error: query cannot be empty.';
      }
      if (args.queries !== undefined && !Array.isArray(args.queries)) {
        return 'Error: queries must be an array of strings when provided.';
      }

      const result = await client.search(primary, {
        queries: args.queries,
        limit: clampInt(args.limit, 1, 50, config.searchLimit),
        minScore: Math.max(0, Number(args.min_score) || 0),
        signal: exec?.signal,
      });

      if (!result.ok) {
        return `Steno search failed: ${result.error || 'unknown error'}`;
      }

      const answer =
        typeof result.answer === 'string'
          ? result.answer.trim()
          : JSON.stringify(result.answer, null, 2);

      return answer || 'No relevant memory found.';
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: value }],
    },
    presentCall: args => ({
      card: 'generic',
      kind: 'read',
      title:
        Array.isArray(args?.queries) && args.queries.length > 0
          ? `Steno search (${args.queries.length + 1} queries): ${args.query}`
          : `Steno search: ${args?.query ?? ''}`,
      rawInput: args,
    }),
  });

  // 2. steno_find (File content lookup: literal keyword search via /list + /load, never /search)
  registerOne({
    name: TOOL_STENO_FIND,
    description:
      '【查摘要/笔记正文内容】按字面关键词在工作区摘要/记忆文件中定位文件路径、行号与上下文片段（纯只读 /list + /load 逐文件匹配，绝不走语义召回或记忆装箱）。用于定位后配合 steno_load 读取具体文件，或配合 steno_write 新增关联摘要；若要语义回忆个人历史记忆请用 steno_search。',
    parameters: {
      keyword: {
        type: 'string',
        required: true,
        description: 'Literal keyword or substring to match inside summary/note files.',
      },
      path: {
        type: 'string',
        description: 'Optional workspace-relative subdirectory to restrict the scan (empty = whole memory workspace).',
      },
      case_sensitive: {
        type: 'boolean',
        description: 'Whether keyword matching is case-sensitive (default false).',
      },
      max_matches: {
        type: 'integer',
        description: 'Maximum total matching snippets to return, from 1 to 100.',
      },
    },
    async execute(args, exec, { config, client }) {
      if (isSubagentBlocked(config, exec)) {
        return 'Steno find skipped: rootAgentsOnly is enabled.';
      }
      try {
        const result = await client.findInFiles(args.keyword, {
          path: args.path ?? '',
          caseSensitive: Boolean(args.case_sensitive),
          maxMatches: clampInt(args.max_matches, 1, 100, config.findMaxMatches),
          signal: exec?.signal,
        });
        if (!result.ok) {
          return `Steno find failed: ${result.error || 'unknown error'}`;
        }
        if (result.matches.length === 0) {
          return `No literal matches for "${result.keyword}" (scanned ${result.scannedFiles} files).`;
        }
        const blocks = result.matches.map(
          item => `[${item.path}:L${item.line}]\n${item.snippet}`,
        );
        const footer = result.truncated
          ? `\n(truncated; scanned ${result.scannedFiles} files, showing ${result.matches.length} matches)`
          : '';
        return blocks.join('\n\n') + footer;
      } catch (error) {
        return `Error: ${error.message}`;
      }
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: value }],
    },
    presentCall: args => ({
      card: 'generic',
      kind: 'read',
      title: `Steno find: ${args?.keyword ?? ''}`,
      rawInput: args,
    }),
  });

  // 3. steno_list
  registerOne({
    name: TOOL_STENO_LIST,
    description:
      '【列摘要/笔记目录】List memory notes and summary file paths under a workspace-relative directory (read-only; use steno_find to search file contents by keyword, or steno_search for semantic memory recall).',
    parameters: {
      path: {
        type: 'string',
        description: 'Optional workspace-relative directory path (empty = memory workspace root).',
      },
      recursive: {
        type: 'boolean',
        description: 'Whether to recursively list subdirectories (default true).',
      },
      sort_by: {
        type: 'string',
        description: 'Optional ordering; use "mtime" to list most recently modified files first.',
      },
      limit: {
        type: 'integer',
        description: 'Maximum files to return, from 1 to 500.',
      },
    },
    async execute(args, exec, { config, client }) {
      if (isSubagentBlocked(config, exec)) {
        return 'Steno list skipped: rootAgentsOnly is enabled.';
      }
      try {
        const result = await client.listFiles(args.path ?? '', {
          recursive: args.recursive ?? true,
          sortBy: args.sort_by,
          limit: clampInt(args.limit, 1, 500, config.listLimit),
          signal: exec?.signal,
        });
        if (!result.ok) {
          return `Steno list failed: ${result.error || 'unknown error'}`;
        }
        if (result.files.length > 0) {
          const suffix = result.limited ? '\n(truncated at limit)' : '';
          return result.files.join('\n') + suffix;
        }
        const answer = typeof result.answer === 'string' ? result.answer.trim() : '';
        return answer || 'No memory files found.';
      } catch (error) {
        return `Error: ${error.message}`;
      }
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: value }],
    },
    presentCall: args => ({
      card: 'generic',
      kind: 'read',
      title: `Steno list: ${args?.path || '/'}`,
      rawInput: args,
    }),
  });

  // 4. steno_load
  registerOne({
    name: TOOL_STENO_LOAD,
    description:
      '【读摘要/笔记全文】Load the full text of a specific memory note or summary file by workspace-relative text path. Read-only evidence.',
    parameters: {
      path: {
        type: 'string',
        required: true,
        description: 'Workspace-relative text path (e.g. "digest/preferences.md" or "daily/2026-12-25.md").',
      },
    },
    async execute(args, exec, { config, client }) {
      if (isSubagentBlocked(config, exec)) {
        return 'Steno load skipped: rootAgentsOnly is enabled.';
      }
      try {
        const result = await client.loadFile(args.path, { signal: exec?.signal });
        if (!result.ok) {
          return `Steno load failed: ${result.error || 'unknown error'}`;
        }
        const text = result.content ?? '';
        if (text.length > config.loadMaxChars) {
          return `${text.slice(0, config.loadMaxChars)}\n...(truncated to ${config.loadMaxChars} chars)`;
        }
        return text || '(empty file)';
      } catch (error) {
        return `Error: ${error.message}`;
      }
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: value }],
    },
    presentCall: args => ({
      card: 'generic',
      kind: 'read',
      title: `Steno load: ${args?.path ?? ''}`,
      rawInput: args,
    }),
  });

  // 5. steno_write (controlled by enableWriteTools; create-only via /write_create_only)
  if (initialConfig.enableWriteTools) {
    registerOne({
      name: TOOL_STENO_WRITE,
      description: [
        '【仅新增摘要/笔记文件】Create a new structured markdown summary under a workspace-relative `.md` path via server-enforced create-only `/write_create_only`.',
        'For `steno_search`, write under `daily/` or `digest/`. Other directories are not indexed by default.',
        'Overwriting existing files in place is strictly forbidden and atomically rejected.',
        'To update, correct, or invalidate an earlier summary, create a new summary file at a new path and link the prior summary using existing `metadata` fields (`supersedes_ids`, `five4_op`, `five4_item`, `five4_target`, `event_type`, `date_clue_text`).',
      ].join(' '),
      parameters: {
        path: {
          type: 'string',
          required: true,
          description: 'Workspace-relative markdown path (`.md` only, e.g. "digest/project-notes-v2.md"). Must not already exist; path traversal is forbidden.',
        },
        name: {
          type: 'string',
          required: true,
          description: 'Required frontmatter name for the new markdown summary.',
        },
        description: {
          type: 'string',
          required: true,
          description: 'Required frontmatter description for the new markdown summary.',
        },
        content: {
          type: 'string',
          required: true,
          description: 'Markdown body content for the new summary.',
        },
        metadata: {
          type: 'object',
          additionalProperties: true,
          description: 'Optional frontmatter metadata fields to link or annotate the summary (e.g. `supersedes_ids`, `five4_op`, `five4_item`, `five4_target`, `event_type`, `date_clue_text`).',
        },
      },
      async execute(args, exec, { config, client }) {
        if (!config.enableWriteTools) {
          return 'Steno write is disabled by configuration.';
        }
        if (isSubagentBlocked(config, exec)) {
          return 'Steno write skipped: rootAgentsOnly is enabled.';
        }
        try {
          const result = await client.writeFile(args.path, args.content, {
            name: args.name,
            description: args.description,
            metadata: args.metadata,
            signal: exec?.signal,
          });
          if (!result.ok) {
            return `Steno write failed: ${result.error || 'unknown error'}`;
          }
          const answer = typeof result.answer === 'string' ? result.answer.trim() : '';
          const receipt = answer || `Created memory summary: ${args.path}`;
          if (result.metadata?.indexed === false) {
            const reason = result.metadata.index_skip_reason || 'unknown';
            return `${receipt} [indexed=false; index_skip_reason=${reason}. Default steno_search paths: daily/ and digest/]`;
          }
          if (result.metadata?.indexed === true) return `${receipt} [indexed=true]`;
          return receipt;
        } catch (error) {
          return `Error: ${error.message}`;
        }
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      presentCall: args => ({
        card: 'generic',
        kind: 'edit',
        title: `Steno write (create-only): ${args?.path ?? ''}`,
        rawInput: { path: args?.path, name: args?.name, description: args?.description },
      }),
    });
  }

  // 5. steno_hot (controlled by enableHotTool)
  if (initialConfig.enableHotTool) {
    registerOne({
      name: TOOL_STENO_HOT,
      description:
        'Read the current Steno hot-layer snapshot (rules and persona memory) on demand. Read-only evidence.',
      parameters: {
        refresh: {
          type: 'boolean',
          description: 'If true, reload the hot-layer snapshot from disk instead of reusing lastGood.',
        },
      },
      async execute(args, exec, { config, hotController }) {
        if (isSubagentBlocked(config, exec)) return 'Steno hot skipped: rootAgentsOnly is enabled.';
        if (!config.hotEnabled || !config.hotDir) {
          return 'Steno hot-layer is not configured (hotDir unset or disabled).';
        }
        const snap = args.refresh || registry
          ? hotController?.loadSnapshot()
          : hotController?.getLastGood() || hotController?.loadSnapshot();
        if (!snap || !snap.text) {
          return 'Steno hot-layer snapshot is currently empty or unavailable.';
        }
        return snap.text;
      },
      output: {
        schema: { type: 'string' },
        render: (_args, value) => [{ type: 'text', text: value }],
      },
      presentCall: args => ({
        card: 'generic',
        kind: 'read',
        title: 'Steno hot-layer',
        rawInput: args,
      }),
    });
  }

  return () => {
    for (const dispose of disposers) {
      try {
        dispose();
      } catch {
        // Ignore teardown errors during plugin unload.
      }
    }
  };
}
