// The import in progress — a .zip you dropped (sent in pieces, then unpacked on the rental) or your newest export coming
// back from Proton Drive on a fresh rental — with a real progress bar. Bottom left, out of the way of toasts.
import { useEffect, useState } from "react";
import { afterImport, importNote } from "../lib/characters";
import { useImport, watchRestore, type ImportRun } from "../lib/importer";
import { Icon, cx } from "./ui";

const mb = (b: number) => (b >= 1 << 30 ? `${(b / 2 ** 30).toFixed(2)} GB` : `${Math.round(b / 2 ** 20)} MB`);
const left = (s?: number) => (s == null || !isFinite(s) ? "" : s < 60 ? "under a minute left" : `about ${Math.ceil(s / 60)} min left`);

/** 0–100 over the whole import: sending/fetching counts for 70%, unpacking the pictures for 30% */
export function importPct(r: ImportRun): number | null {
  if (r.state === "done") return 100;
  if (r.state === "finding") return null;
  const up = r.size ? r.got / r.size : 0;
  if (r.state === "uploading" || r.state === "fetching") return Math.round(up * 70);
  if (r.state === "unpacking") return 70 + Math.round((r.total ? r.done / r.total : 0) * 30);
  return null;
}

/** files a minute and time left for the results copy, plus a hint when rclone's shared (slow) Google client is in use */
function resPace(r: ImportRun): string {
  const got = (r.res_have ?? 0) - (r.res_start ?? 0), secs = r.res_at ? Date.now() / 1000 - r.res_at : 0;
  const perMin = secs > 30 && got > 0 ? got / (secs / 60) : 0;
  const out = perMin ? [`${Math.round(perMin)} a minute`, left(((r.res_total ?? 0) - (r.res_have ?? 0)) / (perMin / 60))] : [];
  if (r.res_own === false) out.push("slow: using rclone's shared Google client (set GDRIVE_CLIENT_ID for your own)");
  return out.length ? " · " + out.join(" · ") : "";
}

function line(r: ImportRun): string {
  const cloud = r.cloud || "your drive";
  const from = r.source === "proton" ? `Getting it from ${cloud}` : "Sending";
  switch (r.state) {
    case "finding": return `Looking for your newest export in ${cloud}…`;
    case "uploading": case "fetching":
      return [`${from} · ${mb(r.got)} of ${mb(r.size)}`, r.mbps && `${r.mbps} MB/s`, left(r.leftS)].filter(Boolean).join(" · ");
    case "unpacking": return r.total ? `Unpacking pictures · ${r.done} of ${r.total}` : "Unpacking…";
    case "done": {
      const resNote = r.results === "copying"
        ? r.res_bundle === "indexing"
          ? ` · indexing your catalog from ${cloud}…`
          : r.res_bundle === "thumbs"
            ? ` · streaming preview thumbnails from ${cloud}${r.res_bundle_size ? ` · ${mb(r.res_bundle_got ?? 0)} of ${mb(r.res_bundle_size)}` : ""}`
            : r.res_bundle === "recent"
              ? ` · streaming recent pictures from ${cloud}${r.res_bundle_size ? ` · ${mb(r.res_bundle_got ?? 0)} of ${mb(r.res_bundle_size)}` : ""}`
              : r.res_bundle === "downloading"
                ? ` · streaming your results bundle from ${cloud}${r.res_bundle_size ? ` · ${mb(r.res_bundle_got ?? 0)} of ${mb(r.res_bundle_size)}` : ""}`
                : r.res_bundle === "unpacking"
                  ? ` · unpacking your results bundle${r.res_total ? ` · ${(r.res_have ?? 0).toLocaleString()} of ${r.res_total.toLocaleString()}` : "…"}`
                  : ` · your results are still coming from ${cloud}${r.res_total ? ` (pictures first, newest first) · ${(r.res_have ?? 0).toLocaleString()} of ${r.res_total.toLocaleString()}${resPace(r)}` : ""}`
        : r.results === "done" && r.res_mode === "lazy" && (r.res_total ?? 0) > 0
          ? ` · catalog ready (${(r.res_total ?? 0).toLocaleString()} files: ${(r.res_have ?? 0).toLocaleString()} local · ${(r.res_cloud ?? 0).toLocaleString()} on-demand${r.res_saved_bytes ? ` · ${mb(r.res_saved_bytes)} saved` : ""})`
          : r.results === "failed" ? ` · some results didn't come back from ${cloud}` : "";
      return (r.result ? importNote(r.result) : "Done") + resNote;
    }
    case "error": return r.error || "Couldn't import that file";
    default: return "";
  }
}

export function ImportCard() {
  const r = useImport((s) => s.run);
  const hidden = useImport((s) => s.hidden);
  const hide = useImport((s) => s.hide);
  const [mini, setMini] = useState(false);
  // a fresh rental may be restoring your work from Proton Drive by itself: show that here too
  useEffect(() => { watchRestore(afterImport); }, []);
  // while results copy in the background, shrink into a tiny corner pill after 8s so it doesn't block the Studio
  useEffect(() => {
    if (r?.state !== "done" || r.results !== "copying") { setMini(false); return; }
    const t = setTimeout(() => setMini(true), 8000);
    return () => clearTimeout(t);
  }, [r?.id, r?.state, r?.results]);
  // closing the tab mid-upload loses it: ask first
  useEffect(() => {
    if (r?.state !== "uploading") return;
    const h = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [r?.state]);
  // a finished one fades out by itself after a while (an error stays until closed)
  useEffect(() => {
    if (r?.state !== "done" || r.results === "copying") return;
    const t = setTimeout(hide, 12000);
    return () => clearTimeout(t);
  }, [r?.state, r?.results, hide]);
  if (!r || hidden || r.state === "none") return null;
  if (mini && r.state === "done" && r.results === "copying") {
    const label = r.res_bundle === "indexing" ? "Indexing catalog…"
      : r.res_bundle === "thumbs" ? `Thumbs ${mb(r.res_bundle_got ?? 0)} / ${mb(r.res_bundle_size ?? 0)}`
      : r.res_bundle === "recent" ? `Recent ${mb(r.res_bundle_got ?? 0)} / ${mb(r.res_bundle_size ?? 0)}`
      : r.res_bundle === "downloading" ? `Bundle ${mb(r.res_bundle_got ?? 0)} / ${mb(r.res_bundle_size ?? 0)}`
      : r.res_bundle === "unpacking" ? `Unpacking ${(r.res_have ?? 0).toLocaleString()} / ${(r.res_total ?? 0).toLocaleString()}`
      : r.res_total ? `Restoring ${(r.res_have ?? 0).toLocaleString()} / ${r.res_total.toLocaleString()}` : "Restoring…";
    return (
      <div className="fixed bottom-3 left-3 z-[85] flex items-center gap-2 border border-line bg-panel/90 px-2.5 py-1 text-[11.5px] text-muted shadow-lg backdrop-blur" role="status">
        <button onClick={() => setMini(false)} className="press flex items-center gap-1.5 hover:text-ink" title="Show restore details">
          <span className="pulse h-1.5 w-1.5 bg-good" />
          <span className="font-mono">{label}</span>
        </button>
        <button onClick={hide} className="press text-dim hover:text-ink" aria-label="Hide"><Icon name="x" size={11} /></button>
      </div>
    );
  }
  const pct = importPct(r);
  const busy = !["done", "error"].includes(r.state) || r.results === "copying";
  const title = r.state === "error" ? "Import stopped" : r.state === "done" ? (r.source === "proton" ? "Your work is back" : "Imported") : r.source === "proton" ? "Bringing back your work" : "Importing";
  return (
    <div className="fixed bottom-16 left-5 z-[85] w-[min(380px,calc(100vw-40px))] border border-line bg-panel p-3.5 shadow-2xl fade-in" role="status" aria-live="polite">
      <div className="flex items-start gap-2.5">
        <span className={cx("mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center", r.state === "error" ? "bg-hot/15 text-hot" : r.state === "done" ? "bg-good/15 text-good" : "bg-accent/15 text-accent")}>
          <Icon name={r.state === "error" ? "x" : r.state === "done" ? "check" : r.source === "proton" ? "down" : "up"} size={14} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline gap-2">
            <b className="text-[13.5px] text-ink">{title}</b>
            {pct != null && r.state !== "done" && r.state !== "error" && <span className="ml-auto font-mono text-[12px] text-muted">{pct}%</span>}
          </div>
          <div className="truncate text-[11.5px] text-dim" title={r.name}>{r.name}</div>
        </div>
        {(!busy || r.state === "done") && <button onClick={hide} className="press -mr-1 -mt-1 p-1 text-dim hover:text-ink" aria-label="Close"><Icon name="x" size={13} /></button>}
      </div>
      {r.state !== "error" && (
        <div className="mt-3 h-2 overflow-hidden border border-line2 bg-bg" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct ?? undefined}>
          <div className={cx("h-full transition-[width] duration-500", r.state === "done" ? "bg-good" : "bg-accent", pct == null && "w-1/3 animate-pulse")} style={pct != null ? { width: `${Math.max(2, pct)}%` } : undefined} />
        </div>
      )}
      <p className={cx("mt-2 text-[12px] leading-snug", r.state === "error" ? "text-hot" : "text-muted")}>{line(r)}</p>
      {r.state === "error" && r.source === "proton" && (
        <button className="press mt-2 border border-accent px-2.5 py-1 text-[12px] text-accent" onClick={async () => {
          const set = useImport.getState().set;
          try {
            const res = await fetch("/studio-api/import/restore", { method: "POST" });
            if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || "Couldn't start it");
            set({ state: "finding", error: undefined, got: 0, done: 0, total: 0 });
            setTimeout(() => watchRestore(afterImport), 800);
          } catch (e) { set({ error: (e as Error).message }); }
        }}>Try again</button>
      )}
      {r.state === "uploading" && <p className="mt-1 text-[11px] text-dim">Keep this tab open until it says Unpacking — then it carries on by itself.</p>}
    </div>
  );
}
