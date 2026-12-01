import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import "../brokers/broker-management.css";

type Status = { enabled: boolean; blocker: string | null };
type Order = { id: string; symbol: string; side: string; quantity: number; status: string };

export function LiveTradingStatus({ brokerManagementAvailable }: { brokerManagementAvailable: boolean }) {
  const [status, setStatus] = useState<Status>();
  const [orders, setOrders] = useState<Order[]>();
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    Promise.allSettled([api("/gnk/live/status"), api("/live/orders")]).then(([readiness, history]) => {
      if (!active) return;
      if (readiness.status === "fulfilled") setStatus(readiness.value);
      if (history.status === "fulfilled") setOrders(history.value);
      if (readiness.status === "rejected" || history.status === "rejected") {
        setError("Some live trading information could not be loaded. Refresh to try again.");
      }
    });
    return () => { active = false; };
  }, []);

  return <section className="broker-management" aria-label="Live Trading">
    <header className="broker-heading">
      <div><h1>Live Trading</h1><p>View real-money trading availability and orders recorded by GNK.</p></div>
      {brokerManagementAvailable && <nav aria-label="Live broker views" className="broker-actions">
        <Link to="/user/trading/live/orders">Orders</Link>
        <Link to="/user/trading/live/positions">Positions</Link>
        <Link to="/user/trading/live/risk-controls">Risk Controls</Link>
        <Link to="/user/brokers">Broker Management</Link>
      </nav>}
    </header>
    {error && <p role="alert">{error}</p>}
    {status && <article className="broker-empty">
      <h2>{status.enabled ? "Live execution available" : "Live execution unavailable"}</h2>
      {status.blocker && <p>{status.blocker}</p>}
    </article>}
    {!status && !error && <p role="status">Loading live execution status…</p>}
    <section aria-label="GNK execution history">
      <h2>GNK execution history</h2>
      {orders?.length === 0 && <p>No live orders recorded by GNK.</p>}
      {!!orders?.length && <div className="broker-cards">
        {orders.map(order => <article key={order.id}>
          <h3>{order.symbol}</h3>
          <p>{order.side} · {order.quantity} · {order.status.replaceAll("_", " ")}</p>
        </article>)}
      </div>}
    </section>
  </section>;
}
