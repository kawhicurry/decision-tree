import React, {
  useEffect,
  useState,
  useMemo,
  useRef,
  useCallback,
} from "react";
import { createRoot } from "react-dom/client";
import { useOrganizer } from "./Directory.jsx";
import { Tree } from "./Tree.jsx";
import "./style.css";

const snapshot = window.DT_SNAPSHOT;
const origins = {
  human: ["人类", "#007d68", "#e1f6ef", "user"],
  delegated: ["模型受托", "#345fcc", "#e7eeff", "hand"],
  inferred: ["模型推导", "#8054c2", "#f1e9ff", "branch"],
  autonomous: ["模型自主", "#b6640b", "#fff0d7", "spark"],
};
const nav = {
  graph: "决策树",
  time: "时间线",
  code: "代码溯源",
  review: "决策复核",
  stats: "决策统计",
};
const labels = {
  agent: "子代理",
  accept: "选定方案",
  implement: "实施",
  replace: "替代",
  bind: "绑定提交",
  human: "人类",
  user: "用户",
  assistant: "模型",
  model: "模型",
  tool: "工具",
  unknown: "未记录",
  active: "生效中",
  rejected: "已驳回",
  superseded: "已替代",
  confirmed: "已确认",
  corrected: "已纠正",
  unreviewed: "未复核",
  reviewed: "已复核",
  derived_from: "源自",
  depends_on: "依赖",
  supersedes: "替代",
  conflicts_with: "冲突",
  implements: "实现",
  explicit: "显式绑定",
  direct: "直接修改",
  candidate: "候选",
  weak: "弱关联候选",
  correct: "纠正归属",
  confirm: "确认",
  reject: "驳回",
  reason: "补充理由",
  supersede: "标记替代",
  create: "创建",
  architecture: "架构",
  requirement: "需求",
  implementation: "实现",
  constraint: "约束",
  security: "安全",
};
const name = (k) => (Object.hasOwn(labels, k) ? labels[k] : k || "未记录");
const isPending = (d) =>
  (!d.review || d.review === "unreviewed") &&
  ["delegated", "inferred", "autonomous"].includes(d.origin);
const stamp = (at) => {
  if (!at) return "时间未知";
  const date = new Date(at);
  return isNaN(date) ? at : date.toLocaleString("sv-SE", { hour12: false });
};
const shapes = {
  graph: "M9 3h6v5H9z M3 16h6v5H3z M15 16h6v5h-6z M12 8v4 M6 16v-4h12v4",
  time: "M21 12a9 9 0 1 1-9-9 9 9 0 0 1 9 9 M12 7v5l3 2",
  code: "M7 7l-5 5 5 5 M17 7l5 5-5 5 M14 4l-4 16",
  review: "M9 5H5v16h14V5h-4 M9 3h6v4H9z M8 13l3 3 5-5",
  stats: "M4 20v-7 M11 20V4 M18 20V9",
  user: "M16 8a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M5 21a7 7 0 0 1 14 0",
  hand: "M5 18H2v-6h3z M5 13l4-2 6 2c2 1 1 3-1 3l-4-1 M5 17l8 3 8-6q1-3-2-2l-4 2 M13 5h6m-3-3v6",
  branch:
    "M6 4v12 M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0 M21 6a3 3 0 1 1-6 0 3 3 0 0 1 6 0 M18 9q0 9-9 9",
  spark: "M10 3q1 9 9 10-8 1-9 9-1-8-8-9 7-1 8-10 M19 2v6m-3-3h6",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0 M15 15l6 6",
  file: "M5 2h9l5 5v15H5z M14 2v6h5 M9 12h6m-6 4h4",
  folder: "M2 5h8l2 2h10v13H2z",
  close: "M5 5l14 14M19 5 5 19",
  check: "M4 12l5 5 11-11",
  refresh: "M20 10a8 8 0 1 0-1 7 M20 4v6h-6",
  right: "M9 6l6 6-6 6",
  quote: "M3 5h18v13H9l-5 4V5 M8 10h8m-8 4h5",
};
const Icon = ({ k, s = 18 }) => (
  <svg
    aria-hidden="true"
    width={s}
    height={s}
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    strokeWidth={1.8}
    strokeLinecap="round"
    strokeLinejoin="round"
  >
    <path d={shapes[k]} />
  </svg>
);
function Badge({ origin }) {
  if (!Object.hasOwn(origins, origin)) return null;
  const [text, color, background, k] = origins[origin];
  return (
    <span className="badge" style={{ color, background }}>
      <Icon k={k} s={14} />
      {text}
    </span>
  );
}
async function getData(url, opts) {
  const res = await fetch(url, opts);
  const result = await res.json();
  if (!res.ok) {
    const message = Array.isArray(result.detail)
      ? result.detail.map((item) => item.msg).join(" · ")
      : result.detail;
    throw Object.assign(new Error(message || result.error || res.statusText), {
      status: res.status,
    });
  }
  return result;
}
function Review({ d, all, save }) {
  const [action, setAction] = useState("");
  const active = d.status === "active";
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function send(e) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await save({
        id: d.id,
        action,
        ...Object.fromEntries(new FormData(e.currentTarget)),
      });
      setAction("");
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <form onSubmit={send} className="actions">
      <div className="row">
        <select
          aria-label="复核操作"
          value={action}
          onChange={(e) => {
            setAction(e.target.value);
            setError("");
          }}
        >
          <option value="">复核决策…</option>
          {["confirm", "correct", "reject", "reason", "supersede", "bind"].map(
            (x) => (
              <option key={x} value={x} disabled={x === "confirm" && !active}>
                {name(x)}
              </option>
            ),
          )}
        </select>
        {action ? (
          <button key="save" className="primary" disabled={busy}>
            保存
          </button>
        ) : (
          <button
            key="open"
            disabled={!active}
            type="button"
            className="primary"
            onClick={() => setAction("confirm")}
          >
            <Icon k="check" s={15} />
            确认
          </button>
        )}
      </div>
      {action === "bind" && (
        <input
          name="target"
          placeholder="Commit SHA"
          pattern="[a-fA-F0-9]{4,64}"
          required
        />
      )}
      {action === "correct" && (
        <select name="origin" aria-label="纠正为" defaultValue={d.origin}>
          {Object.entries(origins).map(([id, [label]]) => (
            <option key={id} value={id}>
              {label}
            </option>
          ))}
        </select>
      )}
      {action === "supersede" && (
        <select name="target" aria-label="替代决策" required>
          <option value="">由以下决策替代…</option>
          {all
            .filter((x) => x.id !== d.id && x.status === "active")
            .map((x) => (
              <option key={x.id} value={x.id}>
                {x.id} {x.title}
              </option>
            ))}
        </select>
      )}
      {action && (
        <textarea
          name="reason"
          placeholder={
            action === "confirm" ? "复核理由（可选）" : "填写复核理由"
          }
          required={action !== "confirm" && action !== "bind"}
        />
      )}
      {error && <small role="alert">{error}</small>}
    </form>
  );
}
function Conversation({ id, at }) {
  const current = useRef();
  const [expanded, setExpanded] = useState(false);
  const [events, setEvents] = useState(null);
  useEffect(() => {
    if (events)
      current.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [events]);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!expanded || snapshot) return;
    const control = new AbortController();
    setError("");
    setEvents(null);
    getData(
      "/api/evidence?" + new URLSearchParams({ id, ...(at ? { at } : {}) }),
      {
        signal: control.signal,
      },
    )
      .then((result) => {
        if (!control.signal.aborted)
          setEvents(
            result.events.filter(
              (event) => !at || new Date(event.at) <= new Date(at),
            ),
          );
      })
      .catch((err) => {
        if (!control.signal.aborted) setError(err.message);
      });
    return () => control.abort();
  }, [id, at, expanded]);
  return (
    <div className="context">
      <button
        className="text"
        aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}
      >
        <Icon k="quote" s={14} />
        {expanded ? "收起上下文" : "查看前后对话"}
      </button>
      {expanded &&
        (error ? (
          <small role="alert">{error}</small>
        ) : !events ? (
          <small>正在读取上下文…</small>
        ) : !events.length ? (
          <small>暂无对话上下文</small>
        ) : (
          <div className="thread">
            {events.map((event) => (
              <div
                key={event.id}
                ref={id === event.id ? current : null}
                className={id === event.id ? "here" : ""}
                aria-current={id === event.id}
              >
                <div className="row">
                  <b>
                    {name(event.role)}
                    {id === event.id && " · 当前消息"}
                  </b>
                  <time>{stamp(event.at)}</time>
                </div>
                <p>{event.quote}</p>
                <code>
                  {event.id} · L{event.line}
                </code>
              </div>
            ))}
          </div>
        ))}
    </div>
  );
}
function Evidence({ e, session, highlight, at }) {
  const [open, setOpen] = useState(false);
  const card = useRef();
  useEffect(() => {
    if (highlight?.id !== e.id) return;
    if (!snapshot) setOpen(true);
    card.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [highlight, e.id]);
  return (
    <article
      ref={card}
      className={"quote " + (highlight?.id === e.id ? "highlight" : "")}
    >
      <div className="row">
        <b>{name(e.role)}</b>
        <time>{stamp(e.at)}</time>
      </div>
      <p className={open ? "" : "clip"}>{e.quote}</p>
      {snapshot ? (
        <code>{e.id}</code>
      ) : (
        <button className="text" onClick={() => setOpen(!open)}>
          {open ? "收起原文" : "查看原文与定位"}
          <Icon k="right" s={13} />
        </button>
      )}
      {open && !snapshot && <Conversation id={e.id} at={at} />}
      {open && (
        <div className="locator">
          {!snapshot && e.session_id && (
            <button className="text" onClick={() => session(e.session_id)}>
              在时间线查看此会话
              <Icon k="right" s={13} />
            </button>
          )}
          <code>
            {e.path}
            {e.line ? "#L" + e.line : ""}
          </code>
          {[
            "id",
            "session_id",
            "parent_session_id",
            "turn_id",
            "message_id",
            "branch",
          ].map(
            (key) =>
              e[key] && (
                <div key={key}>
                  {key} · {e[key]}
                </div>
              ),
          )}
        </div>
      )}
    </article>
  );
}
function Inspector({ d, all, jump, find, save, close, at, session }) {
  const [highlight, setHighlight] = useState(null);
  const upstream = d.relations.map((r) => [
    name(r.type),
    all.find((x) => x.id === r.target),
    r.target,
  ]);
  const downstream = all.flatMap((x) =>
    x.relations
      .filter((r) => r.target === d.id)
      .map((r) => [name(r.type), x, x.id]),
  );
  const adjacency = new Map();
  for (const x of all) {
    for (const r of x.relations) {
      if (!adjacency.has(r.target)) adjacency.set(r.target, []);
      adjacency.get(r.target).push(x);
    }
  }
  const seen = new Set([d.id, ...downstream.map(([, , id]) => id)]);
  const indirect = [];
  for (const id of seen) {
    for (const child of adjacency.get(id) || []) {
      if (seen.has(child.id)) continue;
      seen.add(child.id);
      indirect.push(["间接", child, child.id]);
    }
  }
  function links(title, list) {
    if (!list.length) return null;
    return (
      <section>
        <h3>
          {title} · {list.length}
        </h3>
        {list.map(([type, x, id], i) => (
          <button
            className="link"
            disabled={!x}
            key={i}
            onClick={() => jump(id)}
          >
            <small>
              {type} · {id}
            </small>
            {x?.title || "范围外"}
            <Icon k="right" s={14} />
          </button>
        ))}
      </section>
    );
  }
  return (
    <aside className="inspector">
      <div className="row cap">
        <b>决策详情</b>
        <button aria-label="关闭详情" onClick={close}>
          <Icon k="close" />
        </button>
      </div>
      <div className="scroll">
        <section>
          <div className="row">
            <Badge origin={d.origin} />
            <code>{d.id}</code>
          </div>
          <h2>{d.title}</h2>
          <div className="meta">
            {name(d.category)} · {name(d.status)} · {name(d.review)}
            {d.engine && " · " + (d.engine === "rules" ? "历史规则" : "Codex")}
          </div>
          <dl>
            {[
              ["提议者", name(d.proposed_by)],
              ["决策者", name(d.decided_by)],
              ["执行者", name(d.executed_by)],
              ["决策时间", stamp(d.decided_at)],
            ].map(
              ([k, v]) =>
                v && (
                  <React.Fragment key={k}>
                    <dt>{k}</dt>
                    <dd>{v}</dd>
                  </React.Fragment>
                ),
            )}
          </dl>
          {d.flags?.map((item) => (
            <div className="flag" key={item}>
              {item}
            </div>
          ))}
        </section>
        {(d.reason || d.alternatives?.length > 0) && (
          <section>
            <h3>决策理由</h3>
            <p>{d.reason || "未记录"}</p>
            {!!d.alternatives?.length && (
              <p>备选方案 · {d.alternatives.join("、")}</p>
            )}
          </section>
        )}
        <section>
          <h3>
            {snapshot ? "证据索引" : "原始对话"} · {d.evidence.length}
          </h3>
          {d.evidence.map((e) => (
            <Evidence
              e={e}
              key={e.id}
              session={session}
              highlight={highlight}

              at={at}
            />
          ))}
          {!d.evidence.length && <small>暂无证据</small>}
        </section>
        {links("上游关系", upstream)}
        {links("下游影响", downstream)}
        {!!indirect.length && (
          <details>
            <summary>间接影响 · {indirect.length}</summary>
            {links("相关决策", indirect)}
          </details>
        )}
        <section>
          <h3>关联代码</h3>
          {!d.files.length && !d.commits.length && <small>暂无关联</small>}
          {d.blame === null && (
            <div className="flag">未定位到提交，仅按文件匹配</div>
          )}
          {d.blame && (
            <p>
              该行对应提交 · <code>{d.blame}</code>
            </p>
          )}
          {d.files.map((f) => {
            const file = d.file_links?.find((x) => x.path === f);
            return (
              <div key={f}>
                <button className="link" onClick={() => find(f)}>
                  <Icon k="file" s={15} />
                  {f}
                  {file && <small>{name(file.strength)}</small>}
                </button>
                {!!file?.evidence?.length && (
                  <div className="chips">
                    {file.evidence.map((id) => (
                      <button
                        key={id}
                        className="text"
                        title={id}
                        onClick={() => setHighlight({ id })}
                      >
                        <Icon k="quote" s={13} />
                        证据 {id.slice(0, 9)}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
          {d.commits.map(({ sha, strength }, i) => (
            <button
              key={i}
              className="link"
              title={sha}
              onClick={() => find(sha)}
            >
              <Icon k="branch" s={15} />
              <code>{sha.slice(0, 10)}</code>
              {name(strength)}
            </button>
          ))}
        </section>
        <section>
          <h3>历史变更</h3>
          {d.history?.map((h, i) => (
            <article className="history" key={i}>
              <time>{stamp(h.at)}</time>
              <p>
                {name(h.actor)} · {name(h.action)}
              </p>
              {h.origin && (
                <div className="chips revision">
                  归属
                  {h.previous_origin && h.previous_origin !== h.origin && (
                    <>
                      <Badge origin={h.previous_origin} />→
                    </>
                  )}
                  <Badge origin={h.origin} />
                </div>
              )}
              {h.status && (
                <div className="chips revision">
                  状态
                  {h.previous_status && h.previous_status !== h.status && (
                    <>{name(h.previous_status)} → </>
                  )}
                  {name(h.status)}
                </div>
              )}
              {h.reason && <small>{h.reason}</small>}
            </article>
          ))}
        </section>
      </div>
      {!snapshot && !at && <Review d={d} all={all} save={save} />}
    </aside>
  );
}
function Rows({ items, page, selected, select, filters }) {
  let rows = items.flatMap((d) =>
    page === "time" && d.history?.length
      ? d.history.map((h) => ({ d, h }))
      : [{ d, h: { at: d.decided_at } }],
  );
  if (page === "time" && (filters.start || filters.end)) {
    rows = rows.filter(({ h }) => {
      const day = stamp(h.at).slice(0, 10);
      return (
        (!filters.start || filters.start <= day) &&
        (!filters.end || day <= filters.end)
      );
    });
    if (!rows.length) return <Empty title="此时段没有决策变更" />;
  }
  if (page === "time")
    rows.sort((a, b) => String(a.h.at).localeCompare(String(b.h.at)));
  if (page === "review")
    rows.sort((a, b) => b.d.flags.length - a.d.flags.length);
  return (
    <div className="scroll listing">
      {rows.map(({ d, h }, i) => (
        <React.Fragment key={i}>
          {page === "time" &&
            (!i ||
              stamp(h.at).slice(0, 10) !==
                stamp(rows[i - 1].h.at).slice(0, 10)) && (
              <h3>{stamp(h.at).slice(0, 10)}</h3>
            )}
          <button
            className={"entry " + (selected === d.id ? "active" : "")}
            onClick={() => select(d.id)}
          >
            <div className="chips">
              <Badge origin={h.origin ?? d.origin} />
              <code>{d.id}</code>
              {page === "time" && <small>{name(h.status ?? d.status)}</small>}
              <time>
                {stamp(h.at)} {h.actor && name(h.actor)}{" "}
                {h.action && name(h.action)}
              </time>
            </div>
            <strong>{d.title}</strong>
            {page === "time" && h.reason && <small>{h.reason}</small>}
            {page === "code" && (
              <>
                <code>
                  {d.files.join(" · ")}
                  {d.blame === null && " · 未定位到提交，仅按文件匹配"}
                </code>
                {d.commits.map((c, j) => (
                  <small key={j}>
                    {c.sha.slice(0, 10)} · {name(c.strength)}{" "}
                    {d.blame === c.sha && " · 对应代码行"}
                  </small>
                ))}
              </>
            )}
            {page === "review" && (
              <small>{d.flags?.join(" · ") || name(d.review)}</small>
            )}
          </button>
        </React.Fragment>
      ))}
    </div>
  );
}
const pct = (v) => (!Number.isFinite(v) ? "—" : Math.round(100 * v) + "%");
function Bar({ counts = {} }) {
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  return (
    <div className="bar">
      {Object.entries(origins).map(
        ([key, [label, color]]) =>
          counts[key] > 0 && (
            <div
              key={key}
              title={label + " " + counts[key]}
              style={{ background: color, width: pct(counts[key] / total) }}
            />
          ),
      )}
    </div>
  );
}
function Stats({ stats: s, jump, items }) {
  if (!s) return <Empty title="暂无统计" />;
  const counts = s.origins || {};
  const model =
    (counts.autonomous || 0) + (counts.delegated || 0) + (counts.inferred || 0);
  const total = model + (counts.human || 0);
  return (
    <div className="listing scroll stats">
      <div className="metrics">
        {[
          ["人类占比", total ? pct((counts.human || 0) / total) : "—"],
          ["模型补充占比", total ? pct(model / total) : "—"],
          [
            "自主决策复核率",
            counts.autonomous ? pct(s.autonomous_review_rate) : "—",
          ],
          ["证据覆盖率", s.total ? pct(s.coverage) : "—"],
        ].map(([k, v]) => (
          <div key={k}>
            <small>{k}</small>
            <b>{v}</b>
          </div>
        ))}
      </div>
      <small>统计范围为当前筛选条件下已记录的决策。</small>
      <section>
        <h3>来源分布 · {s.total}</h3>
        <Bar counts={counts} />
        <div className="chips">
          {Object.entries(origins).map(([k, [label, color]]) => (
            <span key={k} style={{ color }}>
              {label} {counts[k] || 0}
            </span>
          ))}
        </div>
      </section>
      {[
        [s.trend, "月度趋势"],
        [s.modules, "模块分布"],
      ].map(([data, title]) => (
        <section key={title}>
          <h3>{title}</h3>
          {Object.entries(data || {}).map(([key, map]) => (
            <div className="breakdown" key={key}>
              <div className="row">
                <span>{key}</span>
                <small>{Object.values(map).reduce((a, b) => a + b, 0)}</small>
              </div>
              <Bar counts={map} />
            </div>
          ))}
        </section>
      ))}
      <section>
        <h3>人工需求衍生的模型决策</h3>
        {Object.entries(s.derived || {}).map(([id, n]) => (
          <button className="link" key={id} onClick={() => jump(id)}>
            {id} · {items.find((x) => x.id === id)?.title}
            <b>{n}</b>
          </button>
        ))}
      </section>
      <section>
        <h3>被推翻的决策</h3>
        {(s.overturned || []).map((x) => (
          <button className="link" key={x.id} onClick={() => jump(x.id)}>
            {x.id} · {x.title}
            <small>{x.reason}</small>
          </button>
        ))}
      </section>
    </div>
  );
}
function Empty({ title, children }) {
  return (
    <div className="empty">
      <Icon k="graph" s={32} />
      <h2>{title}</h2>
      {children}
    </div>
  );
}
function App() {
  const [tree, setTree] = useState(snapshot?.tree || []);
  const [page, setPage] = useState("graph");
  const [filters, setFilters] = useState({});
  const [query, setQuery] = useState("");
  const [data, setData] = useState(snapshot || null);
  const [all, setAll] = useState(snapshot?.decisions || []);
  const [selected, setSelected] = useState("");
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const search = useRef();
  const cache = useRef({});
  const refresh = useCallback(() => setReload((n) => n + 1), []);
  const [loadedAt, setLoadedAt] = useState("");
  const organizer = useOrganizer(
    !snapshot && !filters.at && !loadedAt,
    getData,
    refresh,
  );
  async function changeTree(operation, version) {
    try {
      await getData("/api/tree", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version, operations: [operation] }),
      });
    } catch (err) {
      if (err.status === 409) refresh();
      throw err;
    }
    if (key) reset();
    refresh();
  }
  function reset() {
    setFilters({});
    setQuery("");
    setSelected("");
  }
  function patch(key, value) {
    setFilters((prev) => ({ ...prev, [key]: value }));
    setSelected("");
  }
  function navigate(p) {
    reset();
    setPage(p);
  }
  const [mobile, setMobile] = useState(
    () => window.matchMedia("(max-width: 900px)").matches,
  );
  useEffect(() => {
    const media = window.matchMedia("(max-width: 900px)");
    function resize() {
      setMobile(media.matches);
    }
    media.addEventListener("change", resize);
    return () => media.removeEventListener("change", resize);
  }, []);
  useEffect(() => {
    function shortcut(e) {
      if (document.querySelector("dialog[open]")) return;
      if ((e.metaKey || e.ctrlKey) && e.key === "k") {
        e.preventDefault();
        search.current?.focus();
      }
      if (e.key === "Escape") setSelected(null);
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, []);
  useEffect(() => {
    if (query === (filters.q || "")) return;
    const timer = setTimeout(() => patch("q", query), 270);
    return () => clearTimeout(timer);
  }, [query, filters.q]);
  const params = new URLSearchParams(
    Object.entries(filters).filter(([, v]) => !!v),
  );
  const key = params.toString();
  const at = filters.at;
  useEffect(() => {
    if (snapshot) return;
    const control = new AbortController();
    const url = "/api/data";
    const full = url + (at ? "?at=" + encodeURIComponent(at) : "");
    setError("");
    const get = (u) => getData(u, { signal: control.signal });
    const token = full + "@" + reload;
    const base =
      cache.current.token === token
        ? Promise.resolve(cache.current.value)
        : get(full);
    Promise.all([base, key ? get(url + "?" + key) : base])
      .then(async ([b, d]) => {
        // A Stop hook may have added new matches since loading the unfiltered tree.
        if (b !== d) {
          const index = new Map(b.decisions.map((item) => [item.id, item]));
          if (
            b.version !== d.version ||
            b.agent?.revision !== d.agent?.revision ||
            d.decisions.some(
              (item) =>
                !index.has(item.id) ||
                index.get(item.id).history.length !== item.history.length,
            )
          )
            b = await get(full);
        }
        if (control.signal.aborted) return;
        const fresh = b !== cache.current.value;
        cache.current = { token, value: b };
        setData({ ...d, version: b.version });
        setAll(b.decisions);
        setTree(b.tree);
        setLoadedAt(at || "");
        if (!at && fresh) organizer.sync(b.agent);
        document.title = b.project + " · Decision Tree";
      })
      .catch((e) => {
        if (!control.signal.aborted) setError(e.message);
      });
    return () => control.abort();
  }, [reload, key, at]);
  async function save(body) {
    await getData("/api/review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    setReload((n) => n + 1);
  }
  const items = useMemo(
    () =>
      (data?.decisions || []).filter((d) => {
        if (page === "review" && !d.flags?.length) return false;
        if (
          page === "code" &&
          !filters.q &&
          !d.files.length &&
          !d.commits.length
        )
          return false;
        if (snapshot && page !== "stats") {
          if (filters.origin && d.origin !== filters.origin) return false;
          if (filters.unconfirmed && !isPending(d)) return false;
          // Search visible decision fields only. Relations and history can mention
          // another decision's ID, which must not turn this row into a direct hit.
          if (
            query &&
            ![
              d.id,
              d.title,
              d.reason,
              ...d.alternatives,
              ...d.files,
              ...d.commits.map((c) => c.sha),
            ].some((text) => text?.toLowerCase().includes(query.toLowerCase()))
          )
            return false;
        }
        return true;
      }),
    [data, page, filters, query],
  );
  const current =
    items.find((d) => d.id === selected) ||
    (selected === "" && !mobile ? items[0] : null);
  function find(q) {
    navigate("code");
    setFilters({ q, at });
    setQuery(q);
  }
  function jump(id) {
    navigate("graph");
    setFilters({ at });
    setSelected(id);
  }
  function choices(k) {
    return [
      ...new Set(
        all.flatMap((d) => d.evidence.map((e) => e[k])).filter(Boolean),
      ),
    ];
  }
  const reviewCount = all.filter((d) => d.flags?.length).length;
  const stats = page === "stats",
    time = page === "time",
    code = page === "code";
  const empty = !items.length && !stats && (
    <Empty
      title={
        key
          ? "没有匹配的决策"
          : page === "review"
            ? "暂无需要复核的决策"
            : code
              ? "暂无关联代码"
              : "暂无决策"
      }
    >
      {key ? (
        <button className="text" onClick={reset}>
          清空筛选
        </button>
      ) : (
        !snapshot &&
        !all.length && (
          <p>
            在项目目录运行 <code>dt import .</code> 后刷新
          </p>
        )
      )}
    </Empty>
  );
  const treeKey = key;
  return (
    <>
      <header>
        <div className="brand">
          <span>
            <Icon k="graph" s={20} />
          </span>
          Decision Tree
        </div>
        {snapshot ? (
          <small>离线快照</small>
        ) : (
          <div className="project">
            <Icon k="folder" />
            <strong>{data?.project}</strong>
          </div>
        )}
        {!(snapshot && stats) && (
          <label className="search">
            <Icon k="search" />
            <input
              type="search"
              ref={search}
              value={query}
              placeholder={
                code && !snapshot
                  ? "输入文件路径、文件:行号 或 Commit"
                  : "搜索决策、文件或 Commit"
              }
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") patch("q", query);
              }}
            />
            <kbd>⌘ K</kbd>
          </label>
        )}
        {!snapshot && (
          <button
            aria-label="刷新"
            title="刷新"
            onClick={() => setReload((n) => n + 1)}
          >
            <Icon k="refresh" />
          </button>
        )}
      </header>
      <main>
        <aside className="nav">
          <nav>
            {Object.entries(nav).map(([id, label]) => (
              <button
                key={id}
                className={page === id ? "active" : ""}
                onClick={() => navigate(id)}
              >
                <Icon k={id} />
                {label}
                {id === "review" && !!reviewCount && (
                  <small>{reviewCount}</small>
                )}
              </button>
            ))}
          </nav>
          {!(stats && snapshot) && (
            <div className="source">
              <h4>决策来源</h4>
              {Object.entries(origins).map(([id, [label, color]]) => (
                <button
                  className={filters.origin === id ? "active" : ""}
                  key={id}
                  onClick={() =>
                    patch("origin", filters.origin === id ? "" : id)
                  }
                >
                  <i style={{ background: color }} />
                  {label}
                  <small>{all.filter((d) => d.origin === id).length}</small>
                </button>
              ))}
            </div>
          )}
          <div className="local">
            <i />
            {snapshot ? "只读快照" : "本地工作区"}
          </div>
        </aside>
        <div className="workspace">
          <div className="toolbar">
            <h1>
              {nav[page]} <small>{items.length}</small>
            </h1>
            {!(stats && snapshot) && (
              <>
                <select
                  aria-label="来源"
                  value={filters.origin || ""}
                  onChange={(e) => patch("origin", e.target.value)}
                >
                  <option value="">全部来源</option>
                  {Object.entries(origins).map(([id, [text]]) => (
                    <option key={id} value={id}>
                      {text}
                    </option>
                  ))}
                </select>
                <label className="only">
                  <input
                    type="checkbox"
                    checked={!!filters.unconfirmed}
                    onChange={(e) => patch("unconfirmed", e.target.checked)}
                  />
                  仅看未经复核的模型决策
                </label>
                {!!key && (
                  <button className="text" onClick={reset}>
                    重置
                  </button>
                )}
              </>
            )}
          </div>
          {time && !snapshot && (
            <div className="filters">
              {[
                ["session", "session_id", "会话"],
                ["branch", "branch", "分支"],
              ].map(([k, field, label]) => (
                <select
                  key={k}
                  aria-label={label}
                  value={filters[k] || ""}
                  onChange={(e) => patch(k, e.target.value)}
                >
                  <option value="">全部{label}</option>
                  {choices(field).map((x) => (
                    <option key={x}>{x}</option>
                  ))}
                </select>
              ))}
              {[
                ["start", "从"],
                ["end", "至"],
                ["at", "回看有效决策"],
              ].map(([k, label]) => (
                <label key={k}>
                  {label}
                  <input
                    type={k === "at" ? "datetime-local" : "date"}
                    value={filters[k] || ""}
                    onChange={(e) => patch(k, e.target.value)}
                  />
                </label>
              ))}
            </div>
          )}
          {at && !time && (
            <div className="hint">回看有效决策 · {stamp(at)}</div>
          )}
          {page === "review" && (
            <div className="hint">
              这里列出已记录且需要复核的决策。
              {snapshot
                ? "离线快照仅供查阅。"
                : "选择一项查看依据，确认、纠正或驳回决策。"}
            </div>
          )}
          {code && !snapshot && (
            <div className="hint">
              在顶部搜索框输入 <code>src/file.ts:42</code>{" "}
              反查代码行。弱关联仅作候选。
            </div>
          )}
          {error ? (
            <Empty title="无法读取数据">
              <p>{error}</p>
            </Empty>
          ) : !data ? (
            <Empty title="正在读取决策…" />
          ) : page === "graph" ? (
            <Tree
              tree={tree}
              filtered={!!key || !!query}
              version={data.version}
              organizer={organizer}
              apply={
                !at && !loadedAt && !snapshot && Number.isInteger(data.version)
                  ? changeTree
                  : null
              }
              empty={empty}
              all={all}
              jump={jump}
              origins={origins}
              name={name}
              key={treeKey}
              items={items}
              selected={current?.id}
              select={setSelected}
            />
          ) : empty ? (
            empty
          ) : stats ? (
            <Stats stats={data.stats} items={items} jump={jump} />
          ) : (
            <Rows
              filters={filters}
              page={page}
              items={items}
              selected={current?.id}
              select={setSelected}
            />
          )}
        </div>
        {!stats && current && !error && (
          <Inspector
            session={(id) => {
              navigate("time");
              setFilters({ session: id, at });
            }}
            key={current.id}
            d={current}
            all={all}
            jump={jump}
            find={find}
            save={save}
            at={at || loadedAt}
            close={() => setSelected(null)}
          />
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById("root")).render(<App />);
