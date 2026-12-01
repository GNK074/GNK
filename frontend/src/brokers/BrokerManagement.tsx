import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { Landmark } from "lucide-react";
import { api } from "../services/api";
import "./broker-management.css";

type Setup = { portal: string; steps: string[]; fields: { name: string; label: string; secret: boolean }[] };
type Broker = { id: string; name: string; docs: string; available: boolean; oauth: boolean; callback_url: string | null; callback_registration_url: string | null; postback_supported: boolean; setup: Setup | null };
type Account = { id: string; broker: string; name: string; client_id: string; nickname: string; status: string; is_default: boolean; expires_at: string | null; verified_at: string | null; created_at: string; profile: { segments?: string[]; products?: string[]; order_types?: string[] } };
type Event = { event: string; created_at: string; consent_version: string | null };
type Directory = { items: Broker[]; consent: string; consent_version: string };
type Action = { kind: "preferences" | "disconnect" | "remove"; account: Account } | { kind: "disconnect-all" };

const connected = (account: Account) => ["CONNECTED", "SESSION_EXPIRING"].includes(account.status);
const formatStatus = (status: string) => status.toLowerCase().replaceAll("_", " ");
const ist = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kolkata" });
const date = (value: string | null) => value ? ist.format(new Date(value)) + " IST" : "—";

function Dialog({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => { ref.current?.showModal(); }, []);
  return <dialog ref={ref} aria-label={title} className="broker-dialog" onCancel={event => { event.preventDefault(); close(); }}>
    <header><h2>{title}</h2><button type="button" onClick={close} aria-label="Close dialog">Close</button></header>
    {children}
  </dialog>;
}

function ProofFields() {
  return <>
    <label>GNK password<input required name="current_password" autoComplete="current-password" type="password" maxLength={256} /></label>
    <label>GNK authenticator code<input required name="code" autoComplete="one-time-code" inputMode="numeric" pattern="[0-9]{6}" maxLength={6} /></label>
  </>;
}

function proof(form: FormData) {
  return { current_password: form.get("current_password"), code: form.get("code") };
}

function Wizard({ directory, original, close, saved }: { directory: Directory; original?: Account; close: () => void; saved: () => void }) {
  const [step, setStep] = useState(original ? 2 : 1);
  const [selected, setSelected] = useState<Broker | undefined>(directory.items.find(broker => broker.id === original?.broker));
  const [query, setQuery] = useState("");
  const [nickname, setNickname] = useState(original?.nickname || "");
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [completed, setCompleted] = useState<Account>();
  const [error, setError] = useState("");
  const names = ["Select broker", "API configuration", "Consent", "Broker authentication", "Connection verification"];
  const setup = selected?.setup;
  const manualUpstox = selected?.id === "upstox" && !selected.oauth;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected || !setup || !consent || busy) return;
    const form = new FormData(event.currentTarget);
    const credentials = Object.fromEntries(setup.fields.filter(field => field.name !== "client_id")
      .map(field => [field.name, form.get(field.name)]));
    setError("");
    if (!selected.oauth) setStep(5);
    setBusy(true);
    try {
      if (selected.oauth) {
        const result = await api("/brokers/" + selected.id + "/authorize", "POST", {
          client_id: form.get("client_id"), nickname, account_id: original?.id,
          consent_version: directory.consent_version, consent_accepted: consent,
        });
        window.location.assign(result.authorization_url);
        return;
      }
      const path = original ? "/brokers/accounts/" + original.id + "/reconnect" : "/brokers/accounts";
      setCompleted(await api(path, "POST", {
        broker: selected.id, client_id: form.get("client_id"), nickname, credentials,
        consent_version: directory.consent_version, consent_accepted: consent,
      }));
      saved();
    } catch (failure) {
      setError((failure as Error).message);
      setStep(4);
    } finally {
      setBusy(false);
    }
  }

  return <Dialog title={original ? "Reconnect broker" : "Add Broker"} close={() => { if (!busy) close(); }}>
    <p className="broker-muted">Step {step} of 5 · {names[step - 1]}</p>
    {error && <p role="alert">{error}</p>}
    {step === 1 && <>
      <label>Search brokers<input type="search" value={query} onChange={event => setQuery(event.target.value)} /></label>
      <div className="broker-cards">
        {directory.items.filter(broker => broker.name.toLowerCase().includes(query.trim().toLowerCase())).map(broker =>
          <article key={broker.id}>
            <Landmark aria-hidden="true" size={18} /><h3>{broker.name}</h3>
            <p>{broker.available ? (broker.oauth ? "Hosted authorization" : "API token · Profile verification") : "Coming Soon"}</p>
            <a href={broker.docs} target="_blank" rel="noreferrer">API documentation</a>
            <button type="button" disabled={!broker.available} onClick={() => { setSelected(broker); setStep(2); }}>Connect</button>
          </article>)}
      </div>
      {!directory.items.some(broker => broker.name.toLowerCase().includes(query.trim().toLowerCase())) && <p>No brokers match your search.</p>}
    </>}
    {step === 2 && setup && <form onSubmit={event => { event.preventDefault(); setStep(3); }}>
      <h3>{selected?.name}</h3>
      <ol>{(selected?.oauth ? [`Find your ${selected.name} user ID.`, `Continue to ${selected.name} and sign in to authorize the connection.`] : setup.steps).map(text => <li key={text}>{text}</li>)}</ol>
      <label>Account nickname <span>(optional)</span><input value={nickname} maxLength={80} onChange={event => setNickname(event.target.value)} /></label>
      <div className="broker-actions">
        {!original && <button type="button" onClick={() => { setConsent(false); setStep(1); }}>Back</button>}
        <button className="button" type="submit">Continue</button>
      </div>
    </form>}
    {step === 3 && <>
      <p>{directory.consent}</p>
      <p><a href={selected?.docs} target="_blank" rel="noreferrer">Review broker API documentation</a></p>
      <label className="broker-check"><input type="checkbox" checked={consent} onChange={event => setConsent(event.target.checked)} /> I agree to connect this account.</label>
      <div className="broker-actions"><button type="button" onClick={() => setStep(2)}>Back</button>
        <button className="button" type="button" disabled={!consent} onClick={() => setStep(4)}>Continue</button></div>
    </>}
    {step === 4 && setup && <form onSubmit={submit}>
      <p>{selected?.oauth ? `Continue to ${selected.name} to authorize the connection.` : manualUpstox ? "Enter a current API access token from Upstox Developer Apps. GNK can get your user ID from the verified profile." : "Sign in on your broker’s website to obtain the token, then enter it here."}</p>
      {!selected?.oauth && <a href={setup.portal} target="_blank" rel="noreferrer">Open {selected?.name} portal</a>}
      {setup.fields.filter(field => !selected?.oauth || field.name === "client_id").map(field => <label key={field.name}>{field.label}{manualUpstox && field.name === "client_id" && " (optional UCC)"}
        <input name={field.name} required={!manualUpstox || field.name !== "client_id"} autoComplete="off" type={field.secret ? "password" : "text"} maxLength={field.name === "client_id" ? 100 : 4096} />
      </label>)}
      <div className="broker-actions"><button type="button" onClick={() => setStep(3)}>Back</button>
        <button className="button" type="submit" disabled={busy}>{selected?.oauth ? `Continue to ${selected.name}` : "Verify connection"}</button></div>
    </form>}
    {step === 5 && (completed ? <div role="status">
      <p>{completed.name} account {completed.client_id} was verified.</p>
      <button className="button" type="button" onClick={close}>Done</button>
    </div> : <p role="status">Checking your account with {selected?.name}…</p>)}
  </Dialog>;
}

function BrokerUrls({ directory, accounts, close }: { directory: Directory; accounts: Account[]; close: () => void }) {
  const [url, setUrl] = useState("");
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function generate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!broker?.postback_supported) return;
    const clientId = new FormData(event.currentTarget).get("client_id");
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const result = await api("/brokers/" + broker.id + "/postback-url", "POST", { client_id: clientId });
      setUrl(result.url);
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function copy(value: string) {
    setMessage("");
    setError("");
    try {
      await navigator.clipboard.writeText(value);
      setMessage("URL copied.");
    } catch {
      setError("Copy the URL directly from the field.");
    }
  }

  async function check(account: Account) {
    setError("");
    setMessage("");
    try {
      const result = await api("/brokers/accounts/" + encodeURIComponent(account.id) + "/postback-status");
      setMessage(result.last_received_at ? "Last broker delivery for " + account.client_id + " · " + date(result.last_received_at)
        : "No postback received for " + account.client_id + " yet.");
    } catch (failure) {
      setError((failure as Error).message);
    }
  }

  const [brokerId, setBrokerId] = useState(directory.items[0]?.id ?? "");
  const broker = directory.items.find(item => item.id === brokerId);
  const callbackUrl = broker?.callback_registration_url;
  return <Dialog title="Broker Callback & Postback URLs" close={() => { if (!busy) close(); }}>
    <label>Broker<select value={brokerId} disabled={busy} onChange={event => {
      setBrokerId(event.target.value);
      setUrl("");
      setMessage("");
      setError("");
    }}>
      {directory.items.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
    </select></label>
    {broker && <p><a href={broker.docs} target="_blank" rel="noreferrer">{broker.name} API documentation</a></p>}
    <h3>Callback URL</h3>
    {callbackUrl ? <div>
      <p>{broker.callback_url ? "Hosted authorization is configured." : `Register this exact HTTPS URL in your ${broker.name} developer app. A GNK administrator must configure the approved app credentials to enable hosted authorization.`}</p>
      <label>{broker.name} callback URL<input readOnly value={callbackUrl} /></label>
      <button type="button" onClick={() => void copy(callbackUrl)}>Copy callback URL</button>
    </div> : <p>{broker?.available
      ? "This GNK connection uses the broker’s token flow. No GNK callback is required."
      : "Hosted broker callback unavailable in GNK."}</p>}
    <h3>Postback URL</h3>
    {broker?.postback_supported ? <>
      <p>{broker.id === "dhan" ? "Register the private URL in Dhan Web when generating the access token."
        : `Register the private URL in the approved ${broker.name} developer app.`} The URL expires after 30 days. Generating another URL for the same ID replaces the old one.</p>
      <form onSubmit={generate}>
        <label>{broker.name} user ID<input name="client_id" type="text" inputMode={broker.id === "dhan" ? "numeric" : "text"} pattern={broker.id === "dhan" ? "[0-9]{1,30}" : "[A-Za-z0-9_\\-]{1,100}"} required /></label>
        <button type="submit" disabled={busy}>{busy ? "Generating…" : "Generate postback URL"}</button>
      </form>
      {url && <>
        <label>Private {broker.name} postback URL<input readOnly value={url} /></label>
        <button type="button" onClick={() => void copy(url)}>Copy postback URL</button>
      </>}
      {accounts.filter(account => account.broker === broker.id && connected(account)).map(account =>
        <button key={account.id} type="button" onClick={() => void check(account)}>Check last delivery · {account.client_id}</button>)}
    </> : <p>{broker?.id === "zerodha" && broker.available ? "Kite HTTPS postbacks require an approved platform app and its server-side signing secret." : "Postback receiver unavailable for this broker in GNK."}</p>}
    {message && <p role="status">{message}</p>}
    {error && <p role="alert">{error}</p>}
  </Dialog>;
}

export function BrokerManagement() {
  const [callback] = useState(() => new URLSearchParams(window.location.search));
  const authorization = callback.get("broker_auth");
  const authorizationBroker = callback.get("provider") === "zerodha" ? "zerodha" : "upstox";
  const authorizationName = authorizationBroker === "zerodha" ? "Zerodha Kite" : "Upstox";
  const [directory, setDirectory] = useState<Directory>();
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [urlsOpen, setUrlsOpen] = useState(false);
  const [wizard, setWizard] = useState<Account | true>();
  const [action, setAction] = useState<Action>();
  const [history, setHistory] = useState<{ account: Account; rows: Event[] }>();
  const [dialogError, setDialogError] = useState("");
  const [notice, setNotice] = useState("");

  async function refresh() {
    const data = await api("/brokers/accounts");
    setAccounts(data.items);
  }

  useEffect(() => {
    Promise.all([api("/brokers"), refresh()])
      .then(([catalog]) => setDirectory(catalog))
      .catch(failure => setError(failure.message))
      .finally(() => setLoaded(true));
  }, []);

  async function run(key: string, operation: () => Promise<unknown>) {
    if (busy) return;
    setBusy(key);
    setError("");
    try { await operation(); }
    catch (failure) { setError((failure as Error).message); }
    finally { setBusy(""); }
  }

  async function change(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!action || busy) return;
    const form = new FormData(event.currentTarget);
    const path = action.kind === "disconnect-all" ? "/brokers/accounts/disconnect-all" : "/brokers/accounts/" + action.account.id;
    setDialogError("");
    setNotice("");
    setBusy("change");
    try {
      if (action.kind === "preferences") {
        await api(path, "PATCH", { ...proof(form), nickname: form.get("nickname"), make_default: form.has("make_default") });
      } else if (action.kind === "disconnect-all") {
        const result = await api(path, "POST");
        const followUp = result.manual + result.failed;
        setNotice(`Disconnected ${result.disconnected} broker account(s). Revoked ${result.revoked} API session(s).`
          + (followUp ? ` Revoke ${followUp} remaining session(s) in the relevant broker portal.` : ""));
      } else {
        const removing = action.kind === "remove";
        const result = await api(removing ? path : path + "/disconnect", removing ? "DELETE" : "POST", removing ? proof(form) : undefined);
        setNotice(result.revocation === "revoked" ? "GNK disconnected the account and the broker revoked its API session."
          : result.revocation === "failed" ? "GNK disconnected the account. Automatic revocation failed. Use your broker portal to revoke the session."
          : result.revocation === "manual" ? "GNK disconnected the account. Use your broker portal to revoke the token."
          : "GNK disconnected the account.");
      }
      setAction(undefined);
      await refresh().catch(failure => setError(failure.message));
    } catch (failure) {
      setDialogError((failure as Error).message);
    } finally {
      setBusy("");
    }
  }

  return <section className="broker-management" aria-label="Broker Management">
    <header className="broker-heading">
      <div><h1>Broker Management</h1><p>Manage the broker accounts you’ve authorized GNK Algo to verify.</p></div>
      {directory && <div className="broker-actions">
        <button type="button" disabled={!!busy} onClick={() => void run("refresh", refresh)}>Refresh status</button>
        {accounts.some(account => account.status !== "DISCONNECTED") &&
          <button type="button" disabled={!!busy} onClick={() => { setDialogError(""); setAction({ kind: "disconnect-all" }); }}>Disconnect all</button>}
        <button type="button" onClick={() => setUrlsOpen(true)}>Callback &amp; Postback URLs</button>
        <button className="button" type="button" onClick={() => setWizard(true)}>Add Broker</button>
      </div>}
    </header>
    {error && <p role="alert">{error}</p>}
    {notice && <p role="status">{notice}</p>}
    {authorization === "connected" && accounts.some(account => account.id === callback.get("account") && account.broker === authorizationBroker && connected(account)) && <p role="status">{authorizationName} authorization completed. Your account was verified.</p>}
    {authorization === "cancelled" && <p role="status">{authorizationName} authorization was cancelled.</p>}
    {authorization === "failed" && <p role="alert">{authorizationName} authorization could not be completed. Start a new connection and sign in again.</p>}
    {!loaded && <p role="status">Loading broker connections…</p>}
    {directory && <>
      <dl className="broker-summary">
        {[
          ["Configured", accounts.length], ["Active", accounts.filter(connected).length],
          ["Disconnected", accounts.filter(account => account.status === "DISCONNECTED").length],
          ["Expired", accounts.filter(account => account.status === "SESSION_EXPIRED").length],
          ["Available integrations", directory.items.filter(broker => broker.available).length],
        ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      </dl>
      {accounts.length === 0 && <div className="broker-empty"><Landmark aria-hidden="true" /><h2>No broker accounts connected</h2><p>Open Add Broker to see available integrations and setup instructions.</p></div>}
      <div className="broker-cards broker-accounts">
        {accounts.map(account => <article key={account.id}>
          <h2>{account.nickname || account.name}</h2>
          <p>{account.name} · {account.client_id}{account.is_default && " · Default"}</p>
          <p className="broker-status">{formatStatus(account.status)}</p>
          <dl>
            <dt>Connected</dt><dd>{date(account.created_at)}</dd>
            <dt>Last verified</dt><dd>{date(account.verified_at)}</dd>
            <dt>Session expiry</dt><dd>{date(account.expires_at)}</dd>
            <dt>Market segments</dt><dd>{account.profile.segments?.join(", ") || "Unavailable"}</dd>
            <dt>Products</dt><dd>{account.profile.products?.join(", ") || "Unavailable"}</dd>
            <dt>Order types</dt><dd>{account.profile.order_types?.join(", ") || "Unavailable"}</dd>
          </dl>
          <div className="broker-actions">
            <button type="button" disabled={!!busy || !["CONNECTED", "SESSION_EXPIRING", "CONNECTION_FAILED"].includes(account.status)}
              onClick={() => void run(account.id, async () => {
                try { await api("/brokers/accounts/" + account.id + "/validate", "POST"); }
                finally { await refresh(); }
              })}>Test connection</button>
            <button type="button" disabled={!directory.items.some(broker => broker.id === account.broker && broker.available)} onClick={() => setWizard(account)}>Reconnect / update credentials</button>
            <button type="button" onClick={() => { setDialogError(""); setAction({ kind: "preferences", account }); }}>Account settings</button>
            <button type="button" disabled={!!busy} onClick={() => void run("history", async () => {
              const response = await api("/brokers/accounts/" + account.id + "/history");
              setHistory({ account, rows: response.items });
            })}>Connection history</button>
            {account.status !== "DISCONNECTED" && <button type="button" onClick={() => { setDialogError(""); setAction({ kind: "disconnect", account }); }}>Disconnect</button>}
            <button type="button" onClick={() => { setDialogError(""); setAction({ kind: "remove", account }); }}>Remove</button>
          </div>
        </article>)}
      </div>
    </>}
    {directory && urlsOpen && <BrokerUrls directory={directory} accounts={accounts} close={() => setUrlsOpen(false)} />}
    {directory && wizard && <Wizard directory={directory} original={wizard === true ? undefined : wizard}
      close={() => setWizard(undefined)} saved={() => void refresh().catch(failure => setError(failure.message))} />}
    {history && <Dialog title={"Connection history · " + history.account.name} close={() => setHistory(undefined)}>
      <ul>{history.rows.map((row, index) => <li key={index}>{date(row.created_at)} · {formatStatus(row.event)}{row.consent_version && " · Consent " + row.consent_version}</li>)}</ul>
    </Dialog>}
    {action && <Dialog title={action.kind === "preferences" ? "Account settings" : action.kind === "remove" ? "Remove broker" : action.kind === "disconnect-all" ? "Disconnect all brokers" : "Disconnect broker"}
      close={() => { if (!busy) setAction(undefined); }}>
      <form onSubmit={change}>
        {action.kind === "preferences" ? <>
          <label>Account nickname<input name="nickname" defaultValue={action.account.nickname} maxLength={80} /></label>
          <label className="broker-check"><input type="checkbox" name="make_default" disabled={!connected(action.account) || action.account.is_default} /> Set as default broker</label>
        </> : action.kind === "disconnect-all"
          ? <p>GNK will clear access to all your broker accounts and attempt to revoke Kite and Upstox API sessions. Manage DhanHQ tokens in Dhan Web.</p>
          : <p>GNK will clear access to {action.account.name}. {action.account.broker === "dhan"
            ? "Manage the token in Dhan Web." : "GNK will also try to revoke the broker API session."}</p>}
        {(action.kind === "preferences" || action.kind === "remove") && <ProofFields />}
        {dialogError && <p role="alert">{dialogError}</p>}
        <button className="button" type="submit" disabled={!!busy}>{busy ? "Saving…" : "Confirm"}</button>
      </form>
    </Dialog>}
  </section>;
}
