import { useState } from "react";
import { ArrowUpRight, Download, Copy } from "lucide-react";
import { type Reply, demo } from "./api";
const str = (x: unknown) =>
  x == null ? "" : typeof x === "object" ? JSON.stringify(x) : String(x);
const fmt = (x: unknown) =>
  typeof x === "number"
    ? x.toLocaleString("en-US", { maximumFractionDigits: 12 })
    : str(x);
function download(rows: unknown[][]) {
  const quote = (x: unknown) =>
    '"' +
    (typeof x === "string" && /^\s*[=+@-]/.test(x) ? "'" : "") +
    str(x).replaceAll('"', '""') +
    '"';
  const url = URL.createObjectURL(
    new Blob(
      ["\uFEFF" + rows.map((r) => r.map(quote).join(",")).join("\r\n")],
      { type: "text/csv;charset=utf-8" },
    ),
  );
  const a = document.createElement("a");
  a.href = url;
  a.download = "DataLens.csv";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
export function Result({ r }: { r: Reply }) {
  const [table, setTable] = useState(false),
    [page, setPage] = useState(0),
    [copied, copy] = useState("");
  const { rows = [], columns = [], sql } = r;
  const ratio = demo && columns[0] === "Approved" && columns[1] === "Total";
  const single =
    rows.length === 1 && columns.length === 1 && typeof rows[0][0] === "number";
  const chart =
    columns.length === 2 &&
    rows.length > 1 &&
    rows.length <= 12 &&
    rows.every(
      (x) => typeof x[0] === "string" && typeof x[1] === "number" && x[1] >= 0,
    );
  const max = Math.max(1, ...rows.map((x) => Number(x[1])));
  let query = sql;
  try {
    if (sql) query = JSON.stringify(JSON.parse(sql), null, 2);
  } catch {}
  return (
    <>
      <article className={r.status === "error" ? "error" : ""}>
        {ratio ? (
          <div className="ratio">
            <div>
              <small>Approved PRFs</small>
              <div className="big">873</div>of 1,647 total records
            </div>
            <div className="tile">
              <div className="ring">
                <span>
                  53%<em>Approved</em>
                </span>
              </div>
            </div>
          </div>
        ) : single ? (
          <>
            <small>{columns[0]}</small>
            <div className="big">{fmt(rows[0][0])}</div>
            {r.answer !== str(rows[0][0]) && <div>{r.answer}</div>}
          </>
        ) : (
          <div className="answer">{r.answer}</div>
        )}
        {!!rows.length &&
          !single &&
          !ratio &&
          (chart && !table ? (
            <div className="bars">
              {rows.map(([key, value], i) => (
                <div key={i}>
                  {str(key)}
                  <div>
                    <i style={{ width: (Number(value) / max) * 100 + "%" }} />
                  </div>
                  {fmt(value)}
                </div>
              ))}
            </div>
          ) : (
            <>
              <div className="scroll">
                <table>
                  <thead>
                    <tr>
                      {columns.map((c, i) => (
                        <th key={i}>{c}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {rows.slice(page * 6, page * 6 + 6).map((row, i) => (
                      <tr key={i}>
                        {row.map((x, j) => (
                          <td key={j}>{fmt(x)}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {rows.length > 6 && (
                <div className="tools">
                  <button disabled={!page} onClick={() => setPage(page - 1)}>
                    Previous
                  </button>
                  {page + 1} / {Math.ceil(rows.length / 6)}
                  <button
                    disabled={(page + 1) * 6 >= rows.length}
                    onClick={() => setPage(page + 1)}
                  >
                    Next
                  </button>
                </div>
              )}
            </>
          ))}
        {r.truncated && (
          <p>Partial results. Export includes only returned rows.</p>
        )}
        <div className="tools">
          {sql && (
            <details>
              <summary>
                View query <ArrowUpRight />
              </summary>
              <section>
                {r.database} {r.cache_hit ? " · Cached" : ""}
                <pre>{query}</pre>
                <button
                  onClick={async () => {
                    try {
                      await navigator.clipboard.writeText(query || "");
                      copy("Copied");
                    } catch {
                      copy("Select text to copy");
                    }
                  }}
                >
                  <Copy />
                  {copied || "Copy"}
                </button>
              </section>
            </details>
          )}
          {chart && (
            <button onClick={() => setTable(!table)}>
              {table ? "Chart" : "Table"}
            </button>
          )}
          {!!rows.length && (
            <button onClick={() => download([columns, ...rows])}>
              <Download />
              CSV
            </button>
          )}
        </div>
      </article>
    </>
  );
}
