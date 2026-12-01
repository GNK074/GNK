import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../services/api";
import "../brokers/broker-management.css";

type Status = { enabled: boolean; blocker: string | null };

export function LiveTradingStatus({ brokerManagementAvailable }: { brokerManagementAvailable: boolean }) {
  const [status, setStatus] = useState<Status>();
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    api("/gnk/live/status").then(value => {
      if (active) setStatus(value);
    }).catch(() => {
      if (active) setError("Live execution status is unavailable. Refresh to try again.");
    });
    return () => { active = false; };
  }, []);

  return <section className="broker-management" aria-label="Live Trading">
    <header className="broker-heading">
      <div><h1>Live Trading</h1><p>View trading activity from your connected broker.</p></div>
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
  </section>;
}
