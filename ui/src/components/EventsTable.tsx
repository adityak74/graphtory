import {
  columnFilteringFeature,
  createColumnHelper,
  createFilteredRowModel,
  createSortedRowModel,
  filterFn_includesString,
  globalFilteringFeature,
  rowSortingFeature,
  sortFn_alphanumeric,
  tableFeatures,
  useTable,
} from "@tanstack/react-table";
import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import { useMemo, useState } from "react";
import type { RunEvent } from "../api";

const features = tableFeatures({
  rowSortingFeature,
  sortedRowModel: createSortedRowModel(),
  sortFns: { alphanumeric: sortFn_alphanumeric },
  columnFilteringFeature,
  globalFilteringFeature,
  filteredRowModel: createFilteredRowModel(),
  filterFns: { includesString: filterFn_includesString },
});

type Row = { seq: number; type: string; node: string; detail: string };
const helper = createColumnHelper<typeof features, Row>();
const columns = helper.columns([
  helper.accessor("seq", { header: "#", sortFn: "alphanumeric" }),
  helper.accessor("type", { header: "Event", sortFn: "alphanumeric" }),
  helper.accessor("node", { header: "Node", sortFn: "alphanumeric" }),
  helper.accessor("detail", { header: "Detail", enableSorting: false }),
]);

const detail = (e: RunEvent) =>
  ["status", "decision", "user", "reason"]
    .map((k) => e.data[k])
    .filter((v): v is string => typeof v === "string" && v !== "")
    .join(" · ");

export function EventsTable({ events }: { events: RunEvent[] }) {
  const [filter, setFilter] = useState("");
  const data = useMemo<Row[]>(() => events.map((e) => ({ seq: e.seq, type: e.type, node: e.node_id ?? "", detail: detail(e) })), [events]);
  const table = useTable({
    features,
    columns,
    data,
    initialState: { sorting: [{ id: "seq", desc: true }] },
    state: { globalFilter: filter },
    onGlobalFilterChange: setFilter,
    globalFilterFn: "includesString",
  });

  return (
    <section className="card">
      <div className="row">
        <h2>Events</h2>
        <input
          className="filter"
          type="search"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder="Filter"
          aria-label="Filter events"
        />
      </div>
      <div className="scroll" style={{ maxHeight: 420 }}>
        <table>
          <thead>
            {table.getHeaderGroups().map((g) => (
              <tr key={g.id}>
                {g.headers.map((h) => {
                  const sorted = h.column.getIsSorted();
                  return (
                    <th key={h.id} className={h.column.id === "seq" ? "n" : undefined} aria-sort={sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : undefined}>
                      {h.column.getCanSort() ? (
                        <button type="button" className="th" onClick={h.column.getToggleSortingHandler()}>
                          <table.FlexRender header={h} />
                          {sorted === "asc" ? <ArrowUp size={12} strokeWidth={1.5} /> : sorted === "desc" ? <ArrowDown size={12} strokeWidth={1.5} /> : <ArrowUpDown size={12} strokeWidth={1.5} className="faint" />}
                        </button>
                      ) : (
                        <table.FlexRender header={h} />
                      )}
                    </th>
                  );
                })}
              </tr>
            ))}
          </thead>
          <tbody>
            {table.getRowModel().rows.map((row) => (
              <tr key={row.id}>
                {row.getAllCells().map((cell) => (
                  <td key={cell.id} className={cell.column.id === "seq" ? "n" : cell.column.id === "type" ? "t" : undefined}>
                    <table.FlexRender cell={cell} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        {table.getRowModel().rows.length === 0 && <p className="dim" style={{ padding: 16 }}>No events match</p>}
      </div>
    </section>
  );
}
