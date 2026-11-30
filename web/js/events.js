/**
 * Tiny pub/sub used to refresh pages after a write.
 *
 * The records, importer, and search modules would otherwise import each other
 * just to trigger a status refresh, so they emit `data-changed` instead.
 */

const handlers = new Map();

export function on(event, handler) {
  if (!handlers.has(event)) handlers.set(event, new Set());
  handlers.get(event).add(handler);
}

/** Run every listener and wait for the asynchronous ones. */
export async function emit(event, detail) {
  const listeners = [...(handlers.get(event) || [])];
  await Promise.all(listeners.map((handler) => handler(detail)));
}
