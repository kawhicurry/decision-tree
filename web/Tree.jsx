import React, { useEffect, useMemo, useRef, useState } from "react";

// Filter the complete project outline, retaining the path to every match.
function outline(tree, hits, closed) {
  const sizes = new Map(),
    last = new Map();
  for (let i = tree.length - 1; i >= 0; --i) {
    const { id, parent } = tree[i];
    const count = (sizes.get(id) || 0) + Number(hits.has(id));
    if (!count && tree[i].kind !== "project") continue;
    sizes.set(id, count);
    sizes.set(parent, (sizes.get(parent) || 0) + count);
    if (!last.has(parent)) last.set(parent, id);
  }
  const visible = [],
    prefixes = new Map([[null, ""]]);
  for (const row of tree) {
    const { id, parent } = row;
    if (!prefixes.has(parent) || !sizes.has(id)) continue;
    const tail = last.get(parent) === id;
    const prefix = prefixes.get(parent);
    const count = sizes.get(id) - Number(hits.has(id));
    visible.push({ ...row, count, indent: prefix, tail });
    if (!closed.has(id))
      prefixes.set(id, prefix + (parent ? (tail ? "    " : "│   ") : ""));
  }
  return visible;
}

export function Tree({
  tree,
  empty,
  all,
  items,
  selected,
  select,
  jump,
  origins,
  name,
}) {
  const [closed, setClosed] = useState(new Set());
  const pane = useRef();
  const index = useMemo(() => new Map(all.map((d) => [d.id, d])), [all]);
  const hits = useMemo(() => new Set(items.map((d) => d.id)), [items]);
  const rows = useMemo(() => outline(tree, hits, closed), [tree, hits, closed]);
  const parents = useMemo(
    () => new Map(tree.map((r) => [r.id, r.parent])),
    [tree],
  );
  useEffect(() => {
    if (!selected) return;
    setClosed((prev) => {
      const next = new Set(prev);
      for (let id = parents.get(selected); id; id = parents.get(id))
        next.delete(id);
      return next.size === prev.size ? prev : next;
    });
    const frame = requestAnimationFrame(() =>
      pane.current
        ?.querySelector('[aria-current="true"]')
        ?.scrollIntoView({ block: "nearest", inline: "nearest" }),
    );
    return () => cancelAnimationFrame(frame);
  }, [selected, parents]);
  function toggle(id) {
    if (empty) return;
    const next = new Set(closed);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setClosed(next);
  }
  function onKey(e) {
    const key = e.key;
    if (
      ![
        "ArrowLeft",
        "ArrowRight",
        "ArrowUp",
        "ArrowDown",
        "Home",
        "End",
      ].includes(key)
    )
      return;
    const current = e.target.closest("[data-node]");
    if (!current) return;
    e.preventDefault();
    const id = current.dataset.node;
    const siblings = Array.from(pane.current.querySelectorAll("[data-node]"));
    const i = siblings.indexOf(current);
    let next;
    if (
      (key === "ArrowRight" && closed.has(id)) ||
      (key === "ArrowLeft" && rows[i]?.count && !closed.has(id))
    )
      return toggle(id);
    if (key === "ArrowLeft")
      next = siblings.find((n) => n.dataset.node === parents.get(id));
    else if (key === "Home") next = siblings[0];
    else if (key === "End") next = siblings.at(-1);
    else if (key === "ArrowRight" && !rows[i]?.count) return;
    else next = siblings[i + (key === "ArrowUp" ? -1 : 1)];
    next?.querySelector(".node-main")?.focus();
  }
  return (
    <div className="decision-tree" onKeyDown={onKey}>
      <div className="tree-actions">
        <span>项目目录</span>
        <button disabled={!!empty} onClick={() => setClosed(new Set())}>
          全部展开
        </button>
        <button
          disabled={!!empty}
          onClick={() =>
            setClosed(
              new Set(
                tree.map((r) => r.parent).filter((id) => id && id !== "root"),
              ),
            )
          }
        >
          全部折叠
        </button>
      </div>
      <div ref={pane} className="outline scroll" aria-label="项目决策树">
        {rows.map(({ id, label, kind, count, indent, tail }) => {
          const d = index.get(id),
            folded = closed.has(id),
            context = d && !hits.has(id);
          const isRoot = kind === "project";
          const action = (folded ? "展开" : "折叠") + (label || id);
          const branch = tail ? "└──" : "├──";
          const color = d && origins[d.origin];
          return (
            <div
              key={id}
              data-node={id}
              className={
                "tree-line " +
                (selected === id ? "chosen " : "") +
                (context ? "muted " : "") +
                (isRoot ? "tree-root" : "")
              }
            >
              {!isRoot && (
                <span
                  className="twigs"
                  aria-hidden="true"
                  data-above={indent + "│"}
                  data-below={indent + (tail ? "" : "│")}
                >
                  {indent}
                  {branch}
                </span>
              )}
              {count > 0 ? (
                <button
                  className="tree-fold"
                  aria-expanded={!folded}
                  aria-label={action}
                  onClick={() => toggle(id)}
                >
                  <svg
                    width="14"
                    height="14"
                    viewBox="0 0 16 16"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.6"
                  >
                    <path d={folded ? "m6 3 5 5-5 5" : "m3 6 5 5 5-5"} />
                  </svg>
                </button>
              ) : (
                <span className="tree-space" />
              )}
              {d ? (
                <button
                  data-id={id}
                  title={d.title}
                  className={
                    "node-main " + (context ? "tree-context" : "tree-row")
                  }
                  aria-current={selected === id}
                  onClick={() => (context ? jump(id) : select(id))}
                >
                  <code>{id}</code>
                  <span className="tree-title">{d.title}</span>
                  {folded && count > 0 && <small>+{count}</small>}
                  {d.status !== "active" && (
                    <small className="tree-status">{name(d.status)}</small>
                  )}
                  {color && (
                    <span
                      className="tree-origin"
                      style={{ color: color[1] }}
                      title={color[0]}
                    >
                      <i style={{ background: color[1] }} />
                      {color[0]}
                    </span>
                  )}
                </button>
              ) : (
                <button
                  className="node-main tree-folder"
                  disabled={!count}
                  onClick={() => toggle(id)}
                  aria-expanded={!folded}
                >
                  <svg
                    width="17"
                    height="17"
                    viewBox="0 0 24 24"
                    stroke="currentColor"
                    fill="#e5f4ee"
                    strokeWidth="1.6"
                  >
                    <path strokeLinejoin="round" d="M3 5h7l2 3h9v12H3z" />
                  </svg>
                  <strong>{label}/</strong>
                  <small>{count}</small>
                </button>
              )}
            </div>
          );
        })}
        {empty}
      </div>
    </div>
  );
}
