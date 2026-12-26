import { getToolDefinitions, validateArguments } from './definitions.mjs';
import { lookupHot } from './hot.mjs';
import { containsCredential, writeNote } from './write.mjs';
import { safeError } from './client.mjs';

const sets = [false, true].map(legacy => getToolDefinitions({ legacy }));

export function failureResult(error) {
  // A failed space may carry a *stringified* fs error, not the original
  // exception. Preserve its scope and reason without disclosing host paths,
  // credentials, or arbitrary diagnostic payloads in model context.
  const detail = safeError(error).split(/[\r\n]/, 1)[0];
  const message = containsCredential(detail) ? 'Steno request rejected' : detail
    .replace(/(?:[a-z]:[\\/]|\\\\|(?:^|[\s'"(])\/).*/i, ' [local path]')
    .replace(/\s+/g, ' ').trim().slice(0, 220);
  return { isError: true, text: 'Error: ' + message, value: { error: message } };
}

function success(value, text = JSON.stringify(value)) {
  return { isError: false, value, text };
}

function requireSuccess(result) {
  if (!result.ok) throw new Error(result.error || 'Steno request failed');
  return result;
}

// Arguments arriving here are never allowed to change destination. Hosts
// resolve (and, if explicitly authorized, narrow) the capability first.
export async function executeTool(name, args = {}, { config, client, signal, legacy = false }) {
  try {
    const tool = sets[Number(legacy)].find(row => row.name === name);
    validateArguments(tool, args);
    signal?.throwIfAborted();
    config.assertAvailable?.();
    switch (name.slice(name.indexOf('_') + 1)) {
      case 'search': {
        if ([args.query, ...(args.queries ?? [])].some(q => q.trim().length > config.maxQueryLength)) {
          throw new Error('Query exceeds configured length; shorten without changing the primary question');
        }
        const result = requireSuccess(await client.search(args.query.trim(), {
          queries: args.queries, limit: args.limit ?? config.searchLimit, minScore: args.min_score ?? 0, signal,
        }));
        const answer = typeof result.answer === 'string' ? result.answer : JSON.stringify(result.answer);
        return success({ answer }, answer || 'No relevant memory found.');
      }
      case 'list': {
        const result = requireSuccess(await client.listFiles(args.path ?? '', {
          recursive: args.recursive ?? true, sortBy: args.sort_by, limit: args.limit ?? config.listLimit, signal,
        }));
        const { files, limited } = result;
        const text = files.length ? files.join('\n') + (limited ? '\n(truncated at limit)' : '')
          : result.answer || 'No memory files found.';
        return success({ files, limited }, text);
      }
      case 'find': {
        const { matches, scannedFiles, truncated } = requireSuccess(await client.findInFiles(args.keyword, {
          path: args.path ?? '', caseSensitive: args.case_sensitive ?? false,
          maxMatches: args.max_matches ?? config.findMaxMatches, signal,
        }));
        const lines = matches.map(row => '[' + row.path + ':L' + row.line + ']\n' + row.snippet);
        const note = truncated ? '\n(truncated; scanned ' + scannedFiles + ' files)' : '';
        return success({ matches, scannedFiles, truncated },
          (lines.join('\n\n') || 'No literal matches (scanned ' + scannedFiles + ' files).') + note);
      }
      case 'load': {
        const { content, path } = requireSuccess(await client.loadFile(args.path, { signal }));
        const size = config.loadMaxChars ?? 65536;
        const truncated = content.length > size;
        const text = truncated ? content.slice(0, size) + '\n...(truncated to ' + size + ' chars)' : content;
        return success({ path, content: text, truncated }, text || '(empty file)');
      }
      case 'write':
        return success(await writeNote(args, { config, client, signal }));
      case 'hot':
        if (config.enableHotTool === false || !config.hotEnabled || !config.hotDir) {
          throw new Error('Steno hot-layer is not configured or disabled');
        }
        await config.check?.(signal);
        config.checkHot?.();
        return success(lookupHot(config.hotDir, args.query));
      default: throw new Error('Unknown tool');
    }
  } catch (error) {
    return failureResult(error);
  }
}
