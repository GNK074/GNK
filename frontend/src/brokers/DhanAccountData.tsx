import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import "../portfolio/native-portfolio.css";
import "./broker-management.css";

type Account = { id: string; name: string; client_id: string; nickname: string; broker: string; status: string; is_default: boolean };
type Row = Record<string, string | number>;
type Section = { data?: Row | Row[]; error?: string };
type Snapshot = { as_of: string; sections: Record<string, Section> };

const views = {
  orders: { label: "Orders", columns: { tradingSymbol: "Symbol", transactionType: "Side", quantity: "Quantity", price: "Price", orderStatus: "Status", productType: "Product", orderType: "Type", orderId: "Order ID" } },
  positions: { label: "Positions", columns: { tradingSymbol: "Symbol", productType: "Product", netQty: "Net quantity", buyAvg: "Buy average", sellAvg: "Sell average", realizedProfit: "Realized P&L", unrealizedProfit: "Unrealized P&L" } },
  trades: { label: "Fills", columns: { tradingSymbol: "Symbol", transactionType: "Side", tradedQuantity: "Filled quantity", tradedPrice: "Fill price", exchangeTime: "Exchange time", orderId: "Order ID" } },
  holdings: { label: "Holdings", columns: { tradingSymbol: "Symbol", exchange: "Exchange", totalQty: "Total quantity", availableQty: "Available quantity", avgCostPrice: "Average cost" } },
  funds: { label: "Funds", columns: { availableBalance: "Available balance", utilizedAmount: "Used funds", withdrawableBalance: "Withdrawable balance", collateralAmount: "Collateral" } },
} as const;
type View = keyof typeof views;
const ist = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "medium", timeZone: "Asia/Kolkata" });

export function DhanAccountData({ initialView }: { initialView: View }) {
  const [accounts, setAccounts] = useState<Account[]>();
  const [accountId, setAccountId] = useState("");
  const [view, setView] = useState<View>(initialView);
  const [snapshot, setSnapshot] = useState<Snapshot>();
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  useEffect(() => {
    let active = true;
    api("/brokers/accounts").then(response => {
      if (!active) return;
      const eligible = (response.items as Account[]).filter(account =>
        account.broker === "dhan" && ["CONNECTED", "SESSION_EXPIRING"].includes(account.status));
      setAccounts(eligible);
      setAccountId((eligible.find(account => account.is_default) ?? eligible[0])?.id ?? "");
    }).catch((error: Error) => { if (active) setMessage(error.message); });
    return () => { active = false; };
  }, []);

  useEffect(() => { setView(initialView); }, [initialView]);

  async function sync() {
    if (!accountId || busy) return;
    setBusy(true);
    setMessage("");
    try {
      const result: Snapshot = await api("/brokers/accounts/" + encodeURIComponent(accountId) + "/dhan-snapshot");
      setSnapshot(result);
    } catch (error) {
      setSnapshot(undefined);
      setMessage((error as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const section = snapshot?.sections[view];
  const columns = Object.entries(views[view].columns);
  return <section className="gnk-portfolio-panel" aria-label="DhanHQ account data" aria-busy={busy}>
    <h2>DhanHQ account data</h2>
    <p>Read-only broker data. Sync orders, positions, fills, holdings, and funds in one refresh.</p>
    {message && <p role="alert">{message}</p>}
    {!accounts && !message && <p role="status">Loading broker accounts…</p>}
    {accounts?.length === 0 && <p>Connect or renew your DhanHQ account in <Link to="/user/brokers">Broker Management</Link>.</p>}
    {!!accounts?.length && <div className="broker-actions">
      <label>DhanHQ account <select value={accountId} disabled={busy} onChange={event => {
        setAccountId(event.target.value);
        setSnapshot(undefined);
        setMessage("");
      }}>
        {accounts.map(account => <option key={account.id} value={account.id}>{account.nickname || account.name} · {account.client_id}</option>)}
      </select></label>
      <button type="button" className="button" disabled={busy} onClick={() => void sync()}>{busy ? "Syncing…" : "Sync all from DhanHQ"}</button>
    </div>}
    {snapshot && <>
      <p>Last sync attempt {ist.format(new Date(snapshot.as_of))} IST</p>
      <nav className="gnk-portfolio-sections" aria-label="Dhan data views">
        {(Object.keys(views) as View[]).map(key => <button type="button" key={key} aria-pressed={view === key} onClick={() => setView(key)}>
          {views[key].label}{snapshot.sections[key]?.error ? " · Unavailable" : ""}
        </button>)}
      </nav>
      {section?.error && <p role="alert">{section.error}</p>}
      {Array.isArray(section?.data) && (section.data.length ? <div className="gnk-portfolio-scroll"><table>
        <caption>{views[view].label}</caption>
        <thead><tr>{columns.map(([key, label]) => <th scope="col" key={key}>{label}</th>)}</tr></thead>
        <tbody>{section.data.map((row, index) => <tr key={index}>
          {columns.map(([key]) => <td key={key}>{row[key] ?? "—"}</td>)}
        </tr>)}</tbody>
      </table></div> : <p>No {views[view].label.toLowerCase()} returned by DhanHQ.</p>)}
      {view === "funds" && section?.data && !Array.isArray(section.data) &&
        <dl>{columns.map(([key, label]) => {
          const row = section.data as Row;
          return <div key={key}><dt>{label}</dt><dd>{row[key] ?? (key === "availableBalance" ? row.availabelBalance : undefined) ?? "—"}</dd></div>;
        })}</dl>}
    </>}
  </section>;
}
