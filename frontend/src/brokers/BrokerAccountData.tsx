import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import "../portfolio/native-portfolio.css";
import "./broker-management.css";

type Account = { id: string; name: string; client_id: string; nickname: string; broker: string; status: string; is_default: boolean };
type Row = Record<string, string | number>;
type Section = { data?: Row | Row[]; error?: string };
type Risk = {
  position_rows: number | null;
  order_rows: number | null;
  realized_pnl: string | null;
  unrealized_pnl: string | null;
  limits: Record<string, string>;
  user_stop: boolean;
  platform_stop: boolean;
};
type Snapshot = { as_of: string; sections: Record<string, Section>; risk: Risk };
type Sync = { accounts: Account[]; account_id: string | null; snapshot: Snapshot | null };

const riskLabels = {
  max_quantity: "Maximum quantity",
  max_order_value: "Maximum order value",
  max_daily_orders: "Maximum daily orders",
  max_daily_loss: "Maximum daily loss limit",
  max_positions: "Maximum positions",
};

const views = {
  orders: { label: "Orders", columns: { tradingSymbol: "Symbol", transactionType: "Side", quantity: "Quantity", price: "Price", orderStatus: "Status", productType: "Product", orderType: "Type", orderId: "Order ID" } },
  positions: { label: "Positions", columns: { tradingSymbol: "Symbol", productType: "Product", netQty: "Net quantity", buyAvg: "Buy average", sellAvg: "Sell average", realizedProfit: "Realized P&L", unrealizedProfit: "Unrealized P&L" } },
  trades: { label: "Fills", columns: { tradingSymbol: "Symbol", transactionType: "Side", tradedQuantity: "Filled quantity", tradedPrice: "Fill price", exchangeTime: "Exchange time", orderId: "Order ID" } },
  holdings: { label: "Holdings", columns: { tradingSymbol: "Symbol", exchange: "Exchange", totalQty: "Total quantity", availableQty: "Available quantity", avgCostPrice: "Average cost" } },
  risk: { label: "Risk Controls", columns: {} },
  funds: { label: "Funds", columns: { availableBalance: "Available balance", utilizedAmount: "Used funds", withdrawableBalance: "Withdrawable balance", collateralAmount: "Collateral" } },
} as const;
type View = keyof typeof views;
const ist = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "medium", timeZone: "Asia/Kolkata" });

export function BrokerAccountData({ initialView }: { initialView: View }) {
  const [selection, setSelection] = useState("");
  const [view, setView] = useState<View>(initialView);
  const [result, setResult] = useState<Sync>();
  const [revision, setRevision] = useState(0);
  const [busy, setBusy] = useState(true);
  const [message, setMessage] = useState("");

  useEffect(() => {
    let active = true;
    let timer: number;
    async function sync() {
      setBusy(true);
      setMessage("");
      const path = "/brokers/account-sync";
      try {
        const response: Sync = await api(selection ? path + "?account_id=" + encodeURIComponent(selection) : path);
        if (active) setResult(response);
      } catch (error) {
        if (!active) return;
        setResult(previous => previous ? { ...previous, snapshot: null } : undefined);
        setMessage((error as Error).message);
      } finally {
        if (active) {
          setBusy(false);
          // Stay within the per-user request budget and never overlap polling requests.
          timer = window.setTimeout(sync, 90_000);
        }
      }
    }
    void sync();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [selection, revision]);

  useEffect(() => { setView(initialView); }, [initialView]);

  const accounts = result?.accounts;
  const snapshot = result?.snapshot;
  const broker = accounts?.find(account => account.id === result?.account_id)?.broker;
  const section = snapshot?.sections[view];
  const risk = snapshot?.risk;
  const funds = snapshot?.sections.funds.data as Row | undefined;
  const columns = Object.entries(views[view].columns);
  return <section className="gnk-portfolio-panel" aria-label="Connected broker data" aria-busy={busy}>
    <h2>Connected broker data</h2>
    <p>Orders, positions, fills, holdings, funds, and risk data refresh automatically.</p>
    {message && <p role="alert">{message}</p>}
    {!accounts && busy && !message && <p role="status">Loading broker accounts…</p>}
    {accounts?.length === 0 && <p>Connect or renew a supported broker account in <Link to="/user/brokers">Broker Management</Link>.</p>}
    {!!accounts?.length && <div className="broker-actions">
      <label>Broker account <select value={selection || result?.account_id || ""} disabled={busy} onChange={event => {
        setResult(previous => previous ? { ...previous, snapshot: null } : undefined);
        setSelection(event.target.value);
      }}>
        {accounts.map(account => <option key={account.id} value={account.id}>{account.name} · {account.nickname ? account.nickname + " · " : ""}{account.client_id}</option>)}
      </select></label>
    </div>}
    {(!!accounts?.length || message) && <button type="button" className="button" disabled={busy} onClick={() => setRevision(value => value + 1)}>{busy ? "Syncing…" : "Refresh broker data"}</button>}
    {snapshot && <>
      <p>Last sync attempt {ist.format(new Date(snapshot.as_of))} IST</p>
      <nav className="gnk-portfolio-sections" aria-label="Broker data views">
        {(Object.keys(views) as View[]).map(key => <button type="button" key={key} aria-pressed={view === key} onClick={() => setView(key)}>
          {views[key].label}{snapshot.sections[key]?.error ? " · Unavailable" : ""}
        </button>)}
      </nav>
      {view === "risk" && risk && <>
        <h3>Broker activity, funds, and P&L</h3>
        {(snapshot.sections.orders.error || snapshot.sections.positions.error || snapshot.sections.funds.error) &&
          <p role="status">Some broker risk inputs are unavailable. Check Orders, Positions, or Funds for details.</p>}
        <dl>
          <div><dt>Position records</dt><dd>{risk.position_rows ?? "Unavailable"}</dd></div>
          <div><dt>Order records</dt><dd>{risk.order_rows ?? "Unavailable"}</dd></div>
          <div><dt>Broker-reported realized P&L</dt><dd>{risk.realized_pnl ?? "Unavailable"}</dd></div>
          <div><dt>Broker-reported unrealized P&L</dt><dd>{risk.unrealized_pnl ?? "Unavailable"}</dd></div>
          <div><dt>Available balance</dt><dd>{funds?.availableBalance ??
            funds?.availabelBalance ?? "Unavailable"}</dd></div>
          <div><dt>Used funds</dt><dd>{funds?.utilizedAmount ?? "Unavailable"}</dd></div>
        </dl>
        <h3>GNK risk limits and emergency stops</h3>
        <dl>
          {Object.entries(riskLabels).map(([key, label]) =>
            <div key={key}><dt>{label}</dt><dd>{risk.limits[key]}</dd></div>)}
          <div><dt>Account emergency stop</dt><dd>{risk.user_stop ? "Active" : "Inactive"}</dd></div>
          <div><dt>Platform emergency stop</dt><dd>{risk.platform_stop ? "Active" : "Inactive"}</dd></div>
        </dl>
      </>}
      {(view === "funds" || view === "risk") && broker && broker !== "dhan" &&
        <p>Funds and margin shown are for the broker’s equity segment.</p>}
      {section?.error && <p role="alert">{section.error}</p>}
      {Array.isArray(section?.data) && (section.data.length ? <div className="gnk-portfolio-scroll"><table>
        <caption>{views[view].label}</caption>
        <thead><tr>{columns.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
        <tbody>{section.data.map((row, index) => <tr key={index}>
          {columns.map(([key]) => <td key={key}>{row[key] ?? "—"}</td>)}
        </tr>)}</tbody>
      </table></div> : <p>No {views[view].label.toLowerCase()} returned by the broker.</p>)}
      {view === "funds" && section?.data && !Array.isArray(section.data) &&
        <dl>{columns.map(([key, label]) => {
          const row = section.data as Row;
          return <div key={key}><dt>{label}</dt><dd>{row[key] ?? (key === "availableBalance" ? row.availabelBalance : undefined) ?? "—"}</dd></div>;
        })}</dl>}
    </>}
  </section>;
}
