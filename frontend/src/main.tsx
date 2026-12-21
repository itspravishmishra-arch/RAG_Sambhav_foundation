import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowUp,
  ArrowUpRight,
  Bookmark,
  ChevronDown,
  Clock3,
  Database,
  Menu,
  Plus,
  Search,
  Settings,
  Square,
  X,
  Trash2,
} from "lucide-react";
import { api, demo, examples, replay, type DB, type Reply } from "./api";
import { Result } from "./Result";
import "@fontsource/dm-sans/latin-400.css";
import "@fontsource/dm-sans/latin-500.css";
import "@fontsource/bodoni-moda/latin-400.css";
import "./style.css";
type Turn = { q: string; r?: Reply };
type Chat = { id: string; db: string; items: Turn[] };
const blank = (db = ""): Chat => ({ id: crypto.randomUUID(), db, items: [] });
function Flower() {
  return (
    <svg viewBox="0 0 40 40" className="flower" aria-hidden="true">
      {[0, 90, 180, 270].map((d, i) => (
        <ellipse
          key={d}
          cx="20"
          cy="11"
          rx="5.3"
          ry="8.8"
          transform={"rotate(" + (d + 22) + " 20 20)"}
          fill={["#754359", "#9b7286", "#653449", "#906475"][i]}
        />
      ))}
    </svg>
  );
}
function Thinking() {
  const [i, set] = useState(0);
  useEffect(() => {
    const t = setInterval(() => set((i) => Math.min(2, i + 1)), 1500);
    return () => clearInterval(t);
  }, []);
  return (
    <div role="status" className="thinking">
      <Flower />
      {["Thinking", "Sifting through the data", "Still working"][i]}
      <span>•••</span>
    </div>
  );
}
function App() {
  const [chat, change] = useState(() => blank()),
    [history, hist] = useState<Chat[]>([]),
    [saved, save] = useState<string[]>([]),
    [panel, show] = useState(""),
    [menu, toggle] = useState(false),
    [draft, write] = useState(""),
    [token, auth] = useState(""),
    [dbs, list] = useState<DB[]>([]),
    [error, fail] = useState(""),
    [refresh, reload] = useState(0),
    [search, find] = useState("");
  const controller = useRef<AbortController | null>(null),
    input = useRef<HTMLTextAreaElement>(null),
    last = useRef<HTMLDivElement>(null),
    modal = useRef<HTMLDialogElement>(null);
  const busy = !!chat.items.length && !chat.items.at(-1)?.r;
  useEffect(() => {
    if (demo) {
      list([
        {
          name: "pyapp_projects",
          kind: "mongodb",
          description: "Recorded Projects benchmark",
        },
      ]);
      return;
    }
    const c = new AbortController();
    fail("");
    list([]);
    api("databases", token, c.signal)
      .then((d) => list(d.databases))
      .catch((e) => {
        if (!c.signal.aborted) fail(e.message);
      });
    return () => c.abort();
  }, [token, refresh]);
  useEffect(() => {
    last.current?.scrollIntoView({ block: "start" });
    if (!busy) input.current?.focus();
  }, [chat, busy]);
  useEffect(() => {
    find("");
    if (panel) modal.current?.showModal();
    else modal.current?.close();
  }, [panel]);
  function navigate(c: Chat) {
    controller.current?.abort();
    change(c);
    write("");
    show("");
    toggle(false);
  }
  function clear() {
    navigate(blank());
    hist([]);
    save([]);
  }
  async function ask(q = draft, db = chat.db) {
    q = q.trim();
    if (!q || busy) return;
    const c = new AbortController();
    controller.current = c;
    const next = { ...chat, db, items: [...chat.items, { q }] };
    change(next);
    write("");
    let r: Reply;
    try {
      r = demo
        ? await replay(q)
        : await api("chat", token, c.signal, {
            question: q,
            session: chat.id,
            database: db || undefined,
          });
    } catch (e) {
      r = {
        status: "error",
        answer: e instanceof Error ? e.message : "Request failed.",
      };
    }
    if (c.signal.aborted) return;
    const completed = { ...next, items: [...chat.items, { q, r }] };
    change(completed);
    hist((prev) =>
      [completed, ...prev.filter((x) => x.id !== chat.id)].slice(0, 40),
    );
  }
  const links = [
    ["History", Clock3],
    ["Data explorer", Database],
    ["Saved", Bookmark],
    ["Settings", Settings],
  ] as const;
  const actions = (
    <div className="suggest">
      {examples
        .filter((q) => q !== chat.items.at(-1)?.q)
        .map((q) => (
          <button key={q} onClick={() => ask(q)}>
            {q}
            <ArrowUpRight />
          </button>
        ))}
    </div>
  );
  const composer = (
    <form
      className="composer"
      onSubmit={(e) => {
        e.preventDefault();
        ask();
      }}
    >
      <textarea
        rows={1}
        maxLength={4000}
        ref={input}
        aria-label="Question"
        value={draft}
        onChange={(e) => write(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            ask();
          }
        }}
        placeholder={
          chat.items.length
            ? "Ask a follow-up question…"
            : "Ask a question about your data…"
        }
      />
      {busy ? (
        <button
          type="button"
          aria-label="Stop waiting"
          onClick={() => {
            controller.current?.abort();
            const t = chat.items.at(-1)!;
            change({ ...chat, items: chat.items.slice(0, -1) });
            write(t.q);
          }}
        >
          <Square />
        </button>
      ) : (
        <button disabled={!draft.trim()} aria-label="Send">
          <ArrowUp />
        </button>
      )}
    </form>
  );
  return (
    <div className="shell">
      {menu && (
        <button
          className="shade"
          aria-label="Close navigation"
          onClick={() => toggle(false)}
        />
      )}
      <aside className={menu ? "open" : ""}>
        <div className="brand">
          <Flower />
          DataLens
        </div>
        <div className="identity">
          <span>PM</span>Pravish
          <br />
          Mishra
        </div>
        <button className="new" onClick={() => navigate(blank(chat.db))}>
          <Plus />
          New chat
        </button>
        {links.map(([label, Icon]) => (
          <button
            key={label}
            onClick={() => {
              show(label);
              toggle(false);
            }}
          >
            <Icon />
            {label}
          </button>
        ))}
      </aside>
      <main>
        <header>
          <button
            className="mobile"
            aria-label="Menu"
            onClick={() => toggle(true)}
          >
            <Menu />
          </button>
          <label className="choose">
            <select
              aria-label="Database"
              value={chat.db}
              disabled={busy}
              onChange={(e) => navigate(blank(e.target.value))}
            >
              <option value="">
                {demo ? "Projects" : "Auto-select database"}
              </option>
              {!demo && dbs.map((d) => <option key={d.name}>{d.name}</option>)}
            </select>
            <ChevronDown />
          </label>
          {demo && <small>Offline demo</small>}
          <button aria-label="Search history" onClick={() => show("History")}>
            <Search />
          </button>
        </header>
        {error && (
          <div className="alert">
            {error}
            <button onClick={() => show("Settings")}>Settings</button>
            <button onClick={() => reload(refresh + 1)}>Retry</button>
          </div>
        )}
        {!chat.items.length ? (
          <div className="welcome wrap">
            <Flower />
            <h1>Hello, Pravish</h1>
            <p>What would you like to explore today?</p>
            {composer}
            {actions}
          </div>
        ) : (
          <>
            <div className="thread">
              <div className="wrap">
                {chat.items.map(({ q, r }, i) => (
                  <div
                    className="turn"
                    key={chat.id + i}
                    ref={i === chat.items.length - 1 ? last : null}
                  >
                    <div className="question">
                      <button
                        aria-label={
                          saved.includes(q) ? "Unsave" : "Save question"
                        }
                        onClick={() =>
                          save(
                            saved.includes(q)
                              ? saved.filter((x) => x !== q)
                              : [q, ...saved],
                          )
                        }
                      >
                        <Bookmark
                          fill={saved.includes(q) ? "currentColor" : "none"}
                        />
                      </button>
                      <div>{q}</div>
                    </div>
                    {!r ? (
                      <Thinking />
                    ) : (
                      <>
                        <Result r={r} />
                        {i === chat.items.length - 1 &&
                          (r.choices?.length ? (
                            <div className="suggest">
                              {r.choices.map((d) => (
                                <button key={d} onClick={() => ask(q, d)}>
                                  {d}
                                </button>
                              ))}
                            </div>
                          ) : r.status === "error" ? (
                            <button onClick={() => ask(q)}>Try again</button>
                          ) : demo ? (
                            actions
                          ) : null)}
                      </>
                    )}
                  </div>
                ))}
              </div>
            </div>
            <footer className="wrap">{composer}</footer>
          </>
        )}
      </main>
      <dialog
        ref={modal}
        onCancel={() => show("")}
        onClick={(e) => {
          if (e.target === modal.current) show("");
        }}
      >
        <div className="panel">
          <div className="row">
            <h2>{panel}</h2>
            <button aria-label="Close" onClick={() => show("")}>
              <X />
            </button>
          </div>
          {panel === "Settings" ? (
            <>
              {!demo && (
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    const field = e.currentTarget.elements.namedItem(
                      "jwt",
                    ) as HTMLInputElement;
                    clear();
                    auth(field.value.trim().replace(/^Bearer +/i, ""));
                    field.value = "";
                    reload(refresh + 1);
                  }}
                >
                  <label>
                    API bearer token
                    <input
                      name="jwt"
                      type="password"
                      autoComplete="off"
                      placeholder="Paste token for this tab"
                    />
                  </label>
                  <p>
                    Connecting clears the current workspace. Leave blank to
                    remove your token.
                  </p>
                  <button className="new">Connect</button>
                </form>
              )}
              <p>
                History and saved questions stay in memory until you reload or
                clear this tab.
              </p>
              <button onClick={clear}>
                <Trash2 />
                Clear workspace
              </button>
            </>
          ) : panel === "Data explorer" ? (
            <>
              <p>Choose an available database to start a new chat.</p>
              {dbs.map((d) => (
                <button
                  className="item"
                  key={d.name}
                  onClick={() => navigate(blank(demo ? "" : d.name))}
                >
                  {d.name} · {d.kind}
                  <br />
                  {d.description}
                </button>
              ))}
              {!dbs.length && "No databases available."}
            </>
          ) : (
            <>
              <input
                type="search"
                placeholder="Search questions"
                value={search}
                onChange={(e) => find(e.target.value)}
              />
              {panel === "History"
                ? history
                    .filter((c) =>
                      c.items.some((t) =>
                        t.q.toLowerCase().includes(search.toLowerCase()),
                      ),
                    )
                    .map((c) => (
                      <button
                        className="item"
                        key={c.id}
                        onClick={() => navigate(c)}
                      >
                        {c.items[0].q}
                      </button>
                    ))
                : saved
                    .filter((q) =>
                      q.toLowerCase().includes(search.toLowerCase()),
                    )
                    .map((q) => (
                      <button
                        className="item"
                        key={q}
                        onClick={() => {
                          navigate(blank(chat.db));
                          write(q);
                        }}
                      >
                        {q}
                      </button>
                    ))}
              <p>
                {panel === "History"
                  ? history.length + " chats in this tab"
                  : saved.length + " saved questions"}
              </p>
            </>
          )}
        </div>
      </dialog>
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
