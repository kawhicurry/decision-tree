import React, { useEffect, useMemo, useRef, useState } from "react";

import { DirectoryDialog, Organizer } from "./Directory.jsx";

// Filter the complete project outline, retaining the path to every match.
function outline(tree, hits, closed, filtered) {
  const sizes = new Map(),
    last = new Map();
  for (let i = tree.length - 1; i >= 0; --i) {
    const { id, parent } = tree[i];
    const count = (sizes.get(id) || 0) + Number(hits.has(id));
    if (!count && tree[i].kind !== "project" && filtered) continue;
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
    visible.push({
      ...row,
      count,
      hasChildren: last.has(id),
      indent: prefix,
      tail,
    });
    if (!closed.has(id))
      prefixes.set(id, prefix + (parent ? (tail ? "    " : "│   ") : ""));
  }
  return visible;
}

export function Tree({
  tree,
  filtered,
  version,
  apply,
  organizer,
  empty,
  all,
  items,
  selected,
  select,
  jump,
  origins,
  name,
}) {
  const [edit, setEdit] = useState(null);
  const editable = !!apply;
  const [closed, setClosed] = useState(new Set());
  const pane = useRef();
  const index = useMemo(() => new Map(all.map((d) => [d.id, d])), [all]);
  const hits = useMemo(() => new Set(items.map((d) => d.id)), [items]);
  const rows = useMemo(
    () => outline(tree, hits, closed, filtered),
    [tree, hits, closed, filtered],
  );
  const collapsible = rows.some((row) => row.hasChildren);
  function begin(initial, node) {
    setEdit({ node, initial, version });
  }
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
    if (!collapsible) return;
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
      (key === "ArrowLeft" && rows[i]?.hasChildren && !closed.has(id))
    )
      return toggle(id);
    if (key === "ArrowLeft")
      next = siblings.find((n) => n.dataset.node === parents.get(id));
    else if (key === "Home") next = siblings[0];
    else if (key === "End") next = siblings.at(-1);
    else if (key === "ArrowRight" && !rows[i]?.hasChildren) return;
    else next = siblings[i + (key === "ArrowUp" ? -1 : 1)];
    next?.querySelector(".node-main")?.focus();
  }
  return (
    <div
      className="decision-tree"
      data-tree-version={version}
      onKeyDown={onKey}
    >
      {editable && <Organizer {...organizer} />}
      <div className="tree-actions">
        <span>项目目录</span>
        {editable && (
          <>
            <button className="new-directory" onClick={() => begin("mkdir")}>
              新建目录
            </button>
            <button disabled={!version} onClick={() => begin("undo")}>
              撤销
            </button>
          </>
        )}
        <button disabled={!collapsible} onClick={() => setClosed(new Set())}>
          全部展开
        </button>
        <button
          disabled={!collapsible}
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
        {rows.map((row) => {
          const { id, label, kind, count, hasChildren, indent, tail, locked } =
            row;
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
              {hasChildren ? (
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
                  disabled={!hasChildren}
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
                  {!isRoot && <code>{id}</code>}
                  <strong>{label}/</strong>
                  <small>{count}</small>
                </button>
              )}
              {locked && (
                <span
                  className="node-lock"
                  title="已手动锁定"
                  aria-label="已手动锁定"
                >
                  <svg
                    width="14"
                    height="14"
                    viewBox="0 0 20 20"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.6"
                  >
                    <rect x="4" y="9" width="12" height="9" rx="2" />
                    <path d="M6.5 9V6a3.5 3.5 0 0 1 7 0v3M10 12v3" />
                  </svg>
                </span>
              )}
              {editable && !isRoot && (
                <button
                  className="node-menu"
                  title="调整目录"
                  aria-label={"调整目录 " + id}
                  onClick={() =>
                    begin(kind === "group" ? "rename" : "move", row)
                  }
                >
                  •••
                </button>
              )}
            </div>
          );
        })}
        {empty}
      </div>
      {editable && edit && (
        <DirectoryDialog
          edit={edit}
          version={version}
          tree={tree}
          index={index}
          apply={async (...args) => {
            await apply(...args);
            setClosed(new Set());
          }}
          close={() => setEdit(null)}
        />
      )}
    </div>
  );
}
