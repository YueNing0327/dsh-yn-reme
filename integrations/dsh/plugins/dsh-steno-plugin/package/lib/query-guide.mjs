import core from './core.mjs';
import { DEFAULT_QUERY_GUIDE_ORDER } from './config.mjs';

export const { buildQueryGuidePrompt, buildSearchToolDescription } = core;
export const QUERY_GUIDE_SECTION_NAME = 'steno-query-guide';
export const QUERY_GUIDE_VERSION = '1.0.0';

export function attachQueryGuide(ctx, configSource, legacy = false) {
  const getConfig = typeof configSource === 'function' ? configSource : () => configSource;
  const config = getConfig();

  if (!config.enableQueryGuide) {
    return { attached: false };
  }
  if (!ctx.systemPrompt || typeof ctx.systemPrompt.section !== 'function') {
    return { attached: false };
  }

  ctx.systemPrompt.section({
    name: QUERY_GUIDE_SECTION_NAME,
    order: config.queryGuideOrder ?? DEFAULT_QUERY_GUIDE_ORDER,
    interpolate: false,
    text(context) {
      const live = getConfig();
      if (!live.enableQueryGuide) return '';
      const agentCtx = context?.agent?.ctx;
      if (
        live.skipChatPreset &&
        agentCtx &&
        ctx.get?.('agentPresets')?.composedPreset?.(agentCtx) === 'chat'
      ) {
        return '';
      }
      return buildQueryGuidePrompt({
        legacy,
        customQueryGuide: live.customQueryGuide,
      });
    },
  });

  return { attached: true };
}
