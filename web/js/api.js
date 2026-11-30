/**
 * Minimal JSON client for the public API.
 *
 * Every endpoint returns JSON, including errors, so the server message can be
 * surfaced directly in the UI.
 */

export async function api(path, method = 'GET', payload) {
  const response = await fetch(path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: payload === undefined ? undefined : JSON.stringify(payload),
  });
  let data = {};
  try {
    data = await response.json();
  } catch {
    // A non-JSON body still becomes a readable status error below.
  }
  if (!response.ok) throw new Error(data.error || `请求失败 (${response.status})`);
  return data;
}

/** Read a same-origin image URL as a Blob. */
export async function fetchBlob(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error('读取查询图片失败，请重新选择。');
  return response.blob();
}
