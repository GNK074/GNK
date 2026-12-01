import { useEffect, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { Landmark } from "lucide-react";
import { api } from "../services/api";
import "./broker-management.css";

type Setup = { portal: string; steps: string[]; fields: { name: string; label: string; secret: boolean }[] };
type Broker = { id: string; name: string; docs: string; available: boolean; oauth: boolean; callback_url: string | null; callback_registration_url: string | null; postback_supported: boolean; app_consent_callback_url?: string | null; setup: Setup | null };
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

type DhanApp = { id: string; client_id: string; nickname: string; account_id: string | null; status: string; expires_at: string | null };

function DhanSetup({ broker, directory, original, back, useAccessToken, close }: {
  broker: Broker; directory: Directory; original?: Account; back: () => void; useAccessToken: () => void; close: () => void;
}) {
  const [apps, setApps] = useState<DhanApp[]>([]);
  const [selection, setSelection] = useState("");
  const [clientId, setClientId] = useState("");
  const [postback, setPostback] = useState("");
  const [ipStatus, setIpStatus] = useState("");
  const [editing, setEditing] = useState(false);
  const [confirmRemoval, setConfirmRemoval] = useState(false);
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loading, setLoading] = useState(true);
  const app = apps.find(item => item.id === selection);
  const callbackUrl = broker.app_consent_callback_url ?? "";

  useEffect(() => {
    let current = true;
    api("/brokers/dhan/setups").then((result: { items: DhanApp[]; execution_ip: string }) => {
      if (!current) return;
      const choices = original ? result.items.filter(item => item.account_id === original.id) : result.items;
      setApps(choices);
      setSelection(choices.length === 1 ? choices[0].id : "");
      setIpStatus(result.execution_ip);
    }).catch(failure => {
      if (current) setError(failure.message);
    }).finally(() => {
      if (current) setLoading(false);
    });
    return () => { current = false; };
  }, [original]);

  function selectApp(id: string) {
    setSelection(id);
    setClientId("");
    setEditing(false);
    setConfirmRemoval(false);
    setConsent(false);
    setPostback("");
    setNotice("");
  }

  async function run(operation: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    try { await operation(); }
    catch (failure) { setError((failure as Error).message); }
    finally { setBusy(false); }
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void run(async () => {
      const saved: DhanApp = await api("/brokers/dhan/setup", "PUT", {
        client_id: clientId, app_id: form.get("app_id"), app_secret: form.get("app_secret"),
        nickname: form.get("nickname"), account_id: original?.id, setup_id: app?.id,
      });
      setApps(items => [...items.filter(item => item.id !== saved.id), saved]);
      setSelection(saved.id);
      setEditing(false);
      setNotice("Dhan app details saved.");
    });
  }

  function start() {
    if (!app || !consent) return;
    void run(async () => {
      const result = await api("/brokers/dhan/setup/" + app.id + "/authorize", "POST", {
        consent_accepted: consent, consent_version: directory.consent_version,
      });
      window.location.assign(result.authorization_url);
    });
  }

  function remove() {
    if (!app) return;
    void run(async () => {
      await api("/brokers/dhan/setup/" + app.id, "DELETE");
      setApps(items => items.filter(item => item.id !== app.id));
      selectApp("");
      setNotice("Saved Dhan app removed.");
    });
  }

  function generatePostback() {
    void run(async () => {
      const result = await api("/brokers/dhan/postback-url", "POST", { client_id: clientId });
      setPostback(result.url);
    });
  }

  function copy(value: string) {
    void run(async () => {
      await navigator.clipboard.writeText(value);
      setNotice("URL copied.");
    });
  }

  function changeClientId(value: string) {
    setClientId(value);
    setPostback("");
  }

  return <Dialog title={original ? "Reconnect DhanHQ" : "Set up DhanHQ"} close={() => { if (!busy) close(); }}>
    <div className="broker-setup">
      {error && <p role="alert">{error}</p>}
      {notice && <p role="status">{notice}</p>}
      {loading && <p role="status">Loading Dhan setup…</p>}
      <section className="broker-setup-section">
        <h3>Dhan app configuration</h3>
        <div className="broker-actions"><button type="button" disabled={busy} onClick={useAccessToken}>Use a Dhan access token</button></div>
        {ipStatus && <p><strong>GNK execution IP</strong> · {ipStatus === "not_configured" ? "No IP configured" : "Configured in GNK · broker registration unverified"}</p>}
        <p>Create a GNK Algo API app in Dhan Web and enter this exact callback before saving its credentials here.</p>
        <label>Callback URL<input readOnly value={callbackUrl} /></label>
        <div className="broker-actions">
          <button type="button" disabled={busy} onClick={() => copy(callbackUrl)}>Copy callback URL</button>
          <a href={broker.setup?.portal} target="_blank" rel="noreferrer">Open Dhan Web</a>
        </div>
        {broker.postback_supported && <details>
          <summary>Optional postback URL</summary>
          <p>Generating a new URL replaces the previous one for this Dhan client ID.</p>
          <label>Dhan client ID<input value={clientId} inputMode="numeric" maxLength={30} onChange={event => changeClientId(event.target.value)} /></label>
          <button type="button" disabled={busy || !/^[0-9]{1,30}$/.test(clientId)} onClick={generatePostback}>Generate postback URL</button>
          {postback && <>
            <label>Private postback URL<input readOnly value={postback} /></label>
            <button type="button" disabled={busy} onClick={() => copy(postback)}>Copy postback URL</button>
          </>}
        </details>}
      </section>
      {!loading && <section className="broker-setup-section">
        <h3>Save Dhan app credentials</h3>
        {!original && apps.length > 0 && <label>Saved Dhan app
          <select disabled={busy} value={selection} onChange={event => selectApp(event.target.value)}>
            <option value="">Enter a new app</option>
            {apps.map(item => <option key={item.id} value={item.id}>{item.nickname ? item.nickname + " · " : ""}{item.client_id}</option>)}
          </select>
        </label>}
        {!app || editing ? <form onSubmit={save}>
          <p>GNK stores the app credentials encrypted so you can sign in again when your token expires.</p>
          <label>Dhan client ID<input value={clientId} required inputMode="numeric" pattern="[0-9]{1,30}" maxLength={30}
            onChange={event => changeClientId(event.target.value)} /></label>
          <label>App ID / API key<input name="app_id" required autoComplete="off" maxLength={512} /></label>
          <label>App secret / API secret<input name="app_secret" type="password" required autoComplete="off" maxLength={512} /></label>
          <label>Account nickname<input name="nickname" defaultValue={app?.nickname ?? original?.nickname} maxLength={80} /></label>
          <div className="broker-actions">
            <button className="button" type="submit" disabled={busy}>Save app credentials</button>
            {app && <button type="button" disabled={busy} onClick={() => setEditing(false)}>Cancel edit</button>}
          </div>
        </form> : <>
          <p>Dhan app saved for {app.client_id}.</p>
          <div className="broker-actions">
            <button type="button" disabled={busy} onClick={() => { setConfirmRemoval(false); setEditing(true); }}>Change app credentials</button>
            <button type="button" disabled={busy} onClick={() => setConfirmRemoval(true)}>Remove saved app</button>
          </div>
          {confirmRemoval && <>
            <p>Remove the saved app credentials? An already verified broker session can be disconnected from its account card.</p>
            <div className="broker-actions">
              <button type="button" disabled={busy} onClick={remove}>Confirm removal</button>
              <button type="button" disabled={busy} onClick={() => setConfirmRemoval(false)}>Keep saved app</button>
            </div>
          </>}
        </>}
      </section>}
      {app && !editing && !confirmRemoval && <section className="broker-setup-section">
        <h3>Sign in to Dhan</h3>
        <p className="broker-status">Session {formatStatus(app.status)}{app.expires_at ? " · Expires " + date(app.expires_at) : ""}</p>
        <p>{directory.consent}</p>
        <label className="broker-check"><input type="checkbox" checked={consent} disabled={busy}
          onChange={event => setConsent(event.target.checked)} /> I agree to connect this account.</label>
        <button className="button" type="button" disabled={!consent || busy} onClick={start}>Sign in to Dhan and generate token</button>
      </section>}
      {!original && <div className="broker-actions"><button type="button" disabled={busy} onClick={back}>Back to brokers</button></div>}
    </div>
  </Dialog>;
}

function Wizard({ directory, original, close, saved }: { directory: Directory; original?: Account; close: () => void; saved: () => void }) {
  const [step, setStep] = useState(original ? 2 : 1);
  const [dhanAppConsent, setDhanAppConsent] = useState(false);
  const [selected, setSelected] = useState<Broker | undefined>(directory.items.find(broker => broker.id === original?.broker));
  const [query, setQuery] = useState("");
  const [nickname, setNickname] = useState(original?.nickname || "");
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [completed, setCompleted] = useState<Account>();
  const [error, setError] = useState("");
  const names = ["Select broker", "API configuration", "Consent", "Broker authentication", "Connection verification"];
  const setup = selected?.setup;
  const manualDhan = selected?.id === "dhan";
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

  if (selected?.app_consent_callback_url && dhanAppConsent) {
    return <DhanSetup broker={selected} directory={directory} original={original} close={close}
      back={() => { setDhanAppConsent(false); setSelected(undefined); setStep(1); }}
      useAccessToken={() => setDhanAppConsent(false)} />;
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
            <p>{broker.available ? (broker.app_consent_callback_url ? "Access token · Optional app consent" : broker.oauth ? "Hosted authorization" : "API token · Profile verification") : "Coming Soon"}</p>
            <a href={broker.docs} target="_blank" rel="noreferrer">API documentation</a>
            <button type="button" disabled={!broker.available} onClick={() => { setSelected(broker); setStep(2); }}>Connect</button>
          </article>)}
      </div>
      {!directory.items.some(broker => broker.name.toLowerCase().includes(query.trim().toLowerCase())) && <p>No brokers match your search.</p>}
    </>}
    {step === 2 && setup && <form onSubmit={event => { event.preventDefault(); setStep(3); }}>
      <h3>{manualDhan ? "Connect DhanHQ with an access token" : selected?.name}</h3>
      <ol>{(selected?.oauth ? [`Find your ${selected.name} user ID.`, `Continue to ${selected.name} and sign in to authorize the connection.`] : setup.steps).map(text => <li key={text}>{text}</li>)}</ol>
      {manualDhan && <p><a href={setup.portal} target="_blank" rel="noreferrer">Open Dhan Web</a></p>}
      <label>Account nickname <span>(optional)</span><input value={nickname} maxLength={80} onChange={event => setNickname(event.target.value)} /></label>
      <div className="broker-actions">
        {!original && <button type="button" onClick={() => { setConsent(false); setStep(1); }}>Back</button>}
        {selected?.app_consent_callback_url && <button type="button" onClick={() => {
          setConsent(false);
          setError("");
          setDhanAppConsent(true);
        }}>Use Dhan app consent</button>}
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
      <p>{selected?.oauth ? `Continue to ${selected.name} to authorize the connection.` : manualDhan ? "Enter the access token generated in Dhan Web and your Dhan client ID." : manualUpstox ? "Enter a current API access token from Upstox Developer Apps. GNK can get your user ID from the verified profile." : "Sign in on your broker’s website to obtain the token, then enter it here."}</p>
      {!selected?.oauth && <a href={setup.portal} target="_blank" rel="noreferrer">Open {selected?.name} portal</a>}
      {setup.fields.filter(field => !selected?.oauth || field.name === "client_id").map(field => <label key={field.name}>{field.label}{manualUpstox && field.name === "client_id" && " (optional UCC)"}
        <input name={field.name} required={!manualUpstox || field.name !== "client_id"} autoComplete={field.name === "totp_code" ? "one-time-code" : "off"} type={field.secret ? "password" : "text"}
          inputMode={field.name === "totp_code" ? "numeric" : undefined}
          pattern={field.name === "totp_code" ? "[0-9]{6}" : undefined}
          maxLength={field.name === "totp_code" ? 6 : field.name === "mobile_number" ? 16 : field.name === "client_id" ? 100 : 4096} />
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
  const callbackUrl = broker?.app_consent_callback_url ?? broker?.callback_registration_url;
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
    {broker && callbackUrl ? <div>
      <p>{broker.app_consent_callback_url ? "Register this HTTPS URL in your Dhan API app." : broker.callback_url ? "Hosted authorization is configured." : `Register this exact HTTPS URL in your ${broker.name} developer app. A GNK administrator must configure the approved app credentials to enable hosted authorization.`}</p>
      <label>{broker.name} callback URL<input readOnly value={callbackUrl} /></label>
      <button type="button" onClick={() => void copy(callbackUrl)}>Copy callback URL</button>
    </div> : <p>{broker?.available
      ? "This GNK connection uses the broker’s token flow. No GNK callback is required."
      : "Hosted broker callback unavailable in GNK."}</p>}
    <h3>Postback URL</h3>
    {broker?.postback_supported ? <>
      <p>{broker.id === "dhan" ? "Register the private URL in Dhan Web under API settings."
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
  const provider = callback.get("provider");
  const authorizationBroker = provider === "dhan" || provider === "zerodha" ? provider : "upstox";
  const authorizationName = { dhan: "DhanHQ", zerodha: "Zerodha Kite", upstox: "Upstox" }[authorizationBroker];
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
    {authorization === "failed" && <p role="alert">{authorizationName} authorization could not be completed. {authorizationBroker === "dhan"
      ? "Open your Dhan connection or Add Broker and connect with an access token from Dhan Web."
      : "Start a new connection and sign in again."}</p>}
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
            {account.broker !== "kotakneo" && <button type="button" disabled={!!busy || !["CONNECTED", "SESSION_EXPIRING", "CONNECTION_FAILED"].includes(account.status)}
              onClick={() => void run(account.id, async () => {
                try { await api("/brokers/accounts/" + account.id + "/validate", "POST"); }
                finally { await refresh(); }
              })}>Test connection</button>}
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
