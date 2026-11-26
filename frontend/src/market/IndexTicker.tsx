import { ArrowDownRight, ArrowUpRight, ChevronLeft, ChevronRight, Minus, Pause, Play } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "../services/api";
import "./index-ticker.css";

const instruments = [
  ["NIFTY_50", "Nifty 50"], ["NIFTY_NEXT_50", "Nifty Next 50"],
  ["NIFTY_BANK", "Nifty Bank"], ["INDIA_VIX", "India VIX"],
  ["FIN_NIFTY", "Fin Nifty"], ["SENSEX", "Sensex"], ["BANKEX", "Bankex"],
] as const;

type QuoteStatus = "live" | "delayed" | "stale" | "unavailable";
type Quote = {
  code: string; name: string; status: QuoteStatus;
  value?: string; change?: string; change_percent?: string; as_of?: string;
};
type Feed = { configured: boolean; refresh_seconds: number; indices: Quote[] };

const valueFormat = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const changeFormat = new Intl.NumberFormat("en-IN", {
  minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: "exceptZero",
});
const timestampFormat = new Intl.DateTimeFormat("en-IN", {
  dateStyle: "medium", timeStyle: "medium", timeZone: "Asia/Kolkata",
});

export function IndexTicker() {
  const [feed, setFeed] = useState<Feed | null>(null);
  const [unreachable, setUnreachable] = useState(false);
  const [scrolling, setScrolling] = useState(() => !window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const strip = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let active = true;
    let next: number | undefined;

    async function refresh() {
      let interval = 5;
      if (document.visibilityState === "visible") {
        try {
          const result: Feed = await api("/gnk/market/indices");
          if (!active) return;
          setFeed(result);
          setUnreachable(false);
          interval = result.configured ? Math.max(5, result.refresh_seconds) : 30;
        } catch {
          if (!active) return;
          setUnreachable(true);
        }
      }
      if (active) next = window.setTimeout(refresh, interval * 1000);
    }

    void refresh();
    return () => {
      active = false;
      window.clearTimeout(next);
    };
  }, []);

  useEffect(() => {
    if (!scrolling) return;
    const timer = window.setInterval(() => {
      const element = strip.current;
      if (!element || document.visibilityState !== "visible" || element.matches(":hover, :focus-within")) return;
      const end = element.scrollWidth - element.clientWidth;
      if (end <= 1) return;
      element.scrollLeft = element.scrollLeft >= end - 1 ? 0 : element.scrollLeft + 1;
    }, 40);
    return () => window.clearInterval(timer);
  }, [scrolling]);

  const stale = unreachable || feed?.indices.some(quote => quote.status === "stale");
  const delayed = feed?.indices.some(quote => quote.status === "delayed");
  const live = feed?.indices.some(quote => quote.status === "live");
  const missing = feed?.indices.some(quote => quote.status === "unavailable");
  const status = (unreachable && !feed) || feed?.configured === false ? "Feed unavailable"
    : stale ? "Stale quotes" : delayed ? "Delayed quotes" : live ? (missing ? "Partial quotes" : "Live")
    : feed ? "Feed unavailable" : "Loading";

  function move(direction: number) {
    strip.current?.scrollBy({ left: direction * 280, behavior: "auto" });
  }

  return (
    <section className="gnk-index-ticker" aria-label="Indian market indices">
      <div className="gnk-index-feed" data-live={status === "Live"}>
        <span aria-hidden="true" className="gnk-index-dot" />
        <span>{status}</span>
      </div>
      <div className="gnk-index-strip" ref={strip} tabIndex={0} aria-label="Scrollable index quotes">
        <ul>
          {instruments.map(([code, name]) => {
            const item = feed?.indices.find(quote => quote.code === code);
            const change = Number(item?.change ?? 0);
            const direction = change > 0 ? "up" : change < 0 ? "down" : "flat";
            const Icon = direction === "up" ? ArrowUpRight : direction === "down" ? ArrowDownRight : Minus;
            const quoteStatus = unreachable && item?.value ? "stale" : item?.status;
            const tip = item?.as_of ? `${quoteStatus} · ${timestampFormat.format(new Date(item.as_of))} IST` : "Quote unavailable";
            return (
              <li key={code} title={tip}>
                <span className="gnk-index-name">{name}</span>
                {item?.value ? <>
                  <strong>{valueFormat.format(Number(item.value))}</strong>
                  <span className="gnk-index-move" data-direction={direction}>
                    {changeFormat.format(change)} ({changeFormat.format(Number(item.change_percent))}%)
                    <Icon size={15} strokeWidth={2.8} aria-label={direction === "up" ? "Up" : direction === "down" ? "Down" : "Unchanged"} />
                  </span>
                </> : <span className="gnk-index-empty" aria-label="Quote unavailable">—</span>}
                {quoteStatus === "stale" && <span className="gnk-index-quality">Stale</span>}
                {quoteStatus === "delayed" && <span className="gnk-index-quality">Delayed</span>}
              </li>
            );
          })}
        </ul>
      </div>
      <div className="gnk-index-nav">
        <button type="button" onClick={() => setScrolling(value => !value)}
          aria-label={scrolling ? "Pause automatic scrolling" : "Resume automatic scrolling"}>
          {scrolling ? <Pause size={15} aria-hidden="true" /> : <Play size={15} aria-hidden="true" />}
        </button>
        <button type="button" onClick={() => move(-1)} aria-label="Previous indices"><ChevronLeft size={16} /></button>
        <button type="button" onClick={() => move(1)} aria-label="Next indices"><ChevronRight size={16} /></button>
      </div>
    </section>
  );
}
