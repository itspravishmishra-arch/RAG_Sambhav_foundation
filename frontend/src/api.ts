export type DB = { name: string; kind: string; description: string };
export type Reply = {
  status: string;
  answer: string;
  database?: string;
  sql?: string;
  columns?: string[];
  rows?: unknown[][];
  choices?: string[];
  truncated?: boolean;
  cache_hit?: boolean;
  request_id?: string;
};
export const demo = import.meta.env.MODE === "demo";
export const examples = [
  "How many PRFs are approved?",
  "Show PRF counts by status",
  "How many activity plans are active?",
];
export async function api(
  path: string,
  token: string,
  signal: AbortSignal,
  body?: object,
) {
  const response = await fetch("/v1/" + path, {
    signal,
    cache: "no-store",
    method: body ? "POST" : "GET",
    headers: {
      ...(token ? { Authorization: "Bearer " + token } : {}),
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    if (response.status === 401)
      throw Error(
        "Authentication required. Enter your bearer token in Settings.",
      );
    if (response.status === 429)
      throw Error("Request limit reached. Please try again later.");
    throw Error(
      data?.error ||
        data?.answer ||
        "Cannot reach the API. Check the backend and retry.",
    );
  }
  return data;
}
export async function replay(question: string): Promise<Reply> {
  await new Promise((r) => setTimeout(r, 1750));
  const base = { status: "ok", database: "pyapp_projects" };
  if (question === examples[0])
    return {
      ...base,
      answer: "873 of 1,647 PRF records have approved status.",
      columns: ["Approved", "Total"],
      rows: [[873, 1647]],
      sql: '// Two benchmark counts\ndb.prfs.countDocuments({ status: "approved" })\ndb.prfs.countDocuments({})',
    };
  if (question === examples[1])
    return {
      ...base,
      answer: "PRF records by status",
      columns: ["Status", "Count"],
      rows: [
        ["Approved", 873],
        ["PO uploaded", 489],
        ["Sent to payments", 284],
        ["Rejected", 1],
      ],
      sql: '// Equivalent grouping for the recorded counts\ndb.prfs.aggregate([{ $group: { _id: "$status", count: { $sum: 1 } } }])',
    };
  if (question === examples[2])
    return {
      ...base,
      answer: "Active activity plans",
      columns: ["Count"],
      rows: [[182]],
      sql: "db.activity_plans.countDocuments({ is_active: true })",
    };
  return {
    ...base,
    answer:
      "This offline demo has three recorded examples. Choose one below or run the live app to ask your own questions.",
  };
}
