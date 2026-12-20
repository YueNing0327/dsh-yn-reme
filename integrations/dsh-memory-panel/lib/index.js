/**
 * Host-side entry for @local/dsh-memory-panel.
 *
 * The panel is a pure client plugin: the sidebar entry and the main panel are
 * registered in lib/client.js. The host entry only exists so the cordis loader
 * can instantiate the package and mount its client bundle.
 */
export const name = "dsh-memory-panel";
export const inject = [];

export function apply() {
  // The panel uses the ReMe plugin's remeStatus gateway over RPC.
}
