import React, { useEffect, useRef, useState } from "react";

const states = {
  idle: "空闲",
  running: "正在整理",
  pending: "等待整理",
  off: "已关闭",
  error: "整理失败",
};
const busy = (state) => ["pending", "running"].includes(state);
const actions = {
  mkdir: "新建目录",
  rename: "重命名",
  move: "移动",
  rmdir: "删除空目录",
  unlock: "解除手动锁",
  undo: "撤销上次调整",
};

// Watch jobs independently from the visible tab. A quick job can already be
// idle on the first poll, so entering the running state locally is important.
export function useOrganizer(enabled, request, refresh) {
  const [agent, setAgent] = useState(null);
  const [starting, setStarting] = useState(false);
  const generation = useRef(0);
  const loaded = useRef(null);
  const stamp = ({ version, revision }) => JSON.stringify([version, revision]);
  const state = agent?.status;
  function sync(next) {
    if (!next) return;
    loaded.current = stamp(next);
    setAgent(next);
  }
  async function start() {
    if (!enabled || starting || busy(state) || state === "off") return;
    generation.current++;
    setStarting(true);
    try {
      await request("/api/organize", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      setAgent({ status: "running" });
    } catch (err) {
      setAgent({ status: "error", error: err.message });
    } finally {
      setStarting(false);
    }
  }
  useEffect(() => {
    if (!enabled || !state || starting) return;
    const turn = generation.current;
    const controller = new AbortController();
    let timer;
    function later() {
      timer = setTimeout(poll, busy(state) ? 850 : 5000);
    }
    async function poll() {
      try {
        const result = await request("/api/agent", {
          signal: controller.signal,
        });
        if (controller.signal.aborted || turn !== generation.current) return;
        const changed = loaded.current !== stamp(result);
        setAgent(result);
        if (changed || (busy(state) && !busy(result.status))) refresh();
      } catch (err) {
        if (controller.signal.aborted || turn !== generation.current) return;
        setAgent({ status: "error", error: err.message });
      }
      later();
    }
    later();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [state, enabled, starting, refresh, request]);
  return { agent, starting, start, sync };
}

export function Organizer({ agent, starting, start }) {
  const status = agent?.status;
  if (!status) return null;
  const running = starting || busy(status);
  return (
    <div className="organizer">
      <div className="agent-label" data-state={status} role="status">
        <i />
        后台整理 · {starting ? "正在启动" : states[status]}
      </div>
      {status === "off" ? (
        <small>
          运行 <code>dt model on</code> 后启用
        </small>
      ) : (
        <button type="button" disabled={running} onClick={start}>
          {running ? "整理中…" : "立即整理"}
        </button>
      )}
      {agent.error && <small role="alert">{agent.error}</small>}
    </div>
  );
}

function destinations(tree, node, op) {
  // The server sends a single pre-order traversal. Exclude an entire subtree,
  // even when the current search hides some of the descendants.
  const blocked = new Set(op === "move" ? [node.id] : []);
  const result = [];
  for (const row of tree) {
    if (blocked.has(row.parent)) blocked.add(row.id);
    if (!blocked.has(row.id) && !(op === "move" && node.parent === row.id))
      result.push(row);
  }
  return result;
}

export function DirectoryDialog({ edit, tree, index, apply, close, version }) {
  const { node, initial } = edit;
  const [op, setOp] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const dialog = useRef();
  useEffect(() => {
    const el = dialog.current;
    el.showModal();
    return () => el.close();
  }, []);
  const folder = node?.kind === "group";
  const currentParent = node && tree.find((row) => row.id === node.parent);
  const nonempty = folder && tree.some((row) => row.parent === node.id);
  const choices = node
    ? [
        ...(folder ? ["rename"] : []),
        "move",
        "mkdir",
        ...(node.locked ? ["unlock"] : []),
        ...(folder ? ["rmdir"] : []),
      ]
    : [];
  const canSetParent = op === "move" || op === "mkdir";
  const options = canSetParent ? destinations(tree, node, op) : [];
  const stale = version !== edit.version;
  const blocked =
    stale || (op === "rmdir" && nonempty) || (canSetParent && !options.length);
  function label(row) {
    return row.kind === "project"
      ? "项目根目录"
      : row.id + " · " + (row.label || index.get(row.id)?.title);
  }
  async function save(e) {
    e.preventDefault();
    if (blocked || busy) return;
    const form = new FormData(e.currentTarget);
    const operation = { op };
    if (op !== "mkdir" && op !== "undo") operation.id = node.id;
    if (op === "mkdir" || op === "rename") {
      operation.label = form.get("label").trim();
      if (!operation.label) return setError("请填写目录名");
    }
    if (canSetParent) {
      operation.parent = form.get("parent");
      if (!options.some((row) => row.id === operation.parent))
        return setError("请选择有效的上级节点");
    }
    setError("");
    setBusy(true);
    try {
      await apply(operation, edit.version);
      close();
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  }
  return (
    <dialog
      ref={dialog}
      className="directory-dialog"
      aria-labelledby="directory-caption"
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) close();
      }}
    >
      <form onSubmit={save}>
        <div className="row">
          <h2 id="directory-caption">{node ? "调整目录" : actions[op]}</h2>
          <button
            type="button"
            aria-label="关闭目录操作"
            disabled={busy}
            onClick={close}
          >
            ✕
          </button>
        </div>
        {node && (
          <p>
            {label(node)}
            {currentParent && <small>当前上级 · {label(currentParent)}</small>}
          </p>
        )}
        {!!choices.length && (
          <div className="directory-choices">
            {choices.map((value) => (
              <button
                key={value}
                type="button"
                disabled={busy}
                aria-pressed={op === value}
                className={op === value ? "active" : ""}
                onClick={() => {
                  setOp(value);
                  setError("");
                }}
              >
                {actions[value]}
              </button>
            ))}
          </div>
        )}
        <div className="directory-fields" key={op}>
          {(op === "mkdir" || op === "rename") && (
            <label>
              目录名称
              <input
                name="label"
                required
                defaultValue={op === "rename" ? node?.label : ""}
                placeholder="例如：数据存储"
                autoComplete="off"
              />
            </label>
          )}
          {canSetParent && (
            <label>
              上级节点
              <select
                required
                name="parent"
                defaultValue={op === "mkdir" ? node?.id || "root" : ""}
              >
                {op === "move" && (
                  <option value="">选择项目、目录或决策</option>
                )}
                {options.map((row) => (
                  <option value={row.id} key={row.id}>
                    {label(row)}
                  </option>
                ))}
              </select>
            </label>
          )}
          <small>
            {op === "undo"
              ? "撤销最近一次目录调整，决策内容和证据保持不变。"
              : op === "unlock"
                ? "解除锁定后，后台整理可以再次调整此节点。"
                : op === "rmdir"
                  ? nonempty
                    ? "此目录还有子节点，请先将它们移出。"
                    : "删除此空目录，保留所有决策。"
                  : op === "move"
                    ? blocked
                      ? "没有其他可用的上级节点。"
                      : "移动后锁定位置，保留原决策与上下游关系。"
                    : "目录仅用于组织项目中的决策。"}
          </small>
        </div>
        {stale ? (
          <small role="alert">目录已更新，请关闭后重新选择操作。</small>
        ) : (
          error && <small role="alert">{error}</small>
        )}
        <footer>
          <button type="button" onClick={close} disabled={busy}>
            取消
          </button>
          <button className="primary" type="submit" disabled={busy || blocked}>
            {busy ? "提交中…" : actions[op]}
          </button>
        </footer>
      </form>
    </dialog>
  );
}
