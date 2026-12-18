// fetch 封装：base '/api'，JSON 收发，非 2xx 抛 detail 字符串。
const BASE = "/api";

async function request(method, path, body) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const resp = await fetch(BASE + path, opts);
  let data = null;
  try {
    data = await resp.json();
  } catch {
    /* 非 JSON 响应体（如 502 网关页） */
  }
  if (!resp.ok) {
    const detail = data && data.detail ? String(data.detail) : `${resp.status} ${resp.statusText}`;
    throw new Error(detail);
  }
  return data;
}

export const api = {
  // 识别
  parse: (text) => request("POST", "/parse", { text }),
  // 测活（text 直达：服务端 detect + 暂存完整节点 + 建探测任务）
  probeText: (text, source) => request("POST", "/probe-text", { text, source }),
  // 把 probe-text 暂存的节点入库（only_alive 只收存活；dryRun 只预览）
  mergeText: (taskId, source, opts = {}) =>
    request("POST", "/merge-text", {
      task_id: taskId,
      source,
      only_alive: !!opts.onlyAlive,
      overwrite: !!opts.overwrite,
      dry_run: !!opts.dryRun,
    }),
  // 任务状态轮询
  getTask: (taskId) => request("GET", `/probe/${taskId}`),
  // 全库体检
  startCheckup: () => request("POST", "/checkup", {}),
  // 节点库
  getNodes: () => request("GET", "/nodes"),
  deleteNode: (fingerprint) => request("DELETE", `/nodes/${fingerprint}`),
  // 移除历史
  getRemovals: () => request("GET", "/removals"),
  // 导出（exportNodesAs 会弹系统“另存为”选择保存位置）
  exportNodes: (format) => request("POST", "/export", { format }),
  exportNodesAs: (format) =>
    request("POST", "/export", { format, choose_path: true }),
  // 首页概览
  getHome: () => request("GET", "/home"),
  // 健康
  getHealth: () => request("GET", "/health"),
};

// 轮询辅助：每 intervalMs 查一次任务，直到 done/failed 或超时。
// onTick(snapshot) 每次都收到最新状态；返回最终 snapshot。
export async function pollTask(taskId, { onTick, intervalMs = 1000, timeoutMs = 300000 } = {}) {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const snap = await api.getTask(taskId);
    if (onTick) onTick(snap);
    if (snap.status === "done" || snap.status === "failed") return snap;
    if (Date.now() > deadline) throw new Error("task polling timeout: " + taskId);
    await new Promise((r) => setTimeout(r, intervalMs));
  }
}

export default api;
