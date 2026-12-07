// Standalone 6-Arm A/B Benchmark & Mass-Scale Metrics Panel inside H3 Studio.
// On-demand only (never auto-runs at boot), zero URL copy-paste (runs directly on this rental).
import { useEffect, useMemo, useRef, useState } from "react";
import { create } from "zustand";
import { useShallow } from "zustand/react/shallow";
import { viewUrl } from "../lib/api";
import { isAdult, useCharacters, type Character } from "../lib/characters";
import {
  abExportUrl,
  cancelAbBench,
  fetchAbBenchInfo,
  fetchModelGroupNow,
  pollAbBench,
  startAbBench,
  type AbArmDef,
  type AbArmResult,
  type AbBenchEnv,
  type AbBenchRun,
  type AbSummaryRow,
  type AbWaveBrief,
} from "../lib/abBench";
import { useBatch } from "../lib/batch";
import { useJobs } from "../lib/jobs";
import { useSettings } from "../lib/settings";
import { Btn, Check, DropSelect, Icon, Seg, cx } from "./ui";
import { openViewer } from "./Viewer";

type AbViewTab = "videos" | "matrix" | "scale" | "history";
type MatrixSort = "efficiency" | "speed" | "likeness" | "sharpness" | "default";

interface AbBenchStore {
  arms: AbArmDef[];
  projectedSummary: AbSummaryRow[];
  waves: AbWaveBrief[];
  env: AbBenchEnv | null;
  runs: AbBenchRun[];
  selectedRunId: string;
  loading: boolean;
  initialized: boolean;
  loadError: string | null;
  charId: string;
  swapCharId: string;
  selectedWaveIds: string[];
  selectedArmIds: string[];
  sourceVideoInp: string;
  sourceVideoLabel: string;
  autoDownload: boolean;
  visionEnhance: boolean;
  flashvsrDownsample720p: boolean;
  viggleRealism: boolean;
  spotRate: number;
  ondemandRate: number;
  launching: boolean;
  viewTab: AbViewTab;
  selectedResultWaveIdx: number;
  load: () => Promise<void>;
  setField: <K extends keyof AbBenchStore>(k: K, v: AbBenchStore[K]) => void;
  toggleWave: (wid: string) => void;
  toggleArm: (aid: string) => void;
  launch: () => Promise<void>;
  pollActive: () => Promise<void>;
  stopActive: () => Promise<void>;
}

const isNamedChar = (c: Character) =>
  Boolean(c.site?.name?.trim()) && ((c.site?.sets?.length ?? 0) > 0 || Boolean(c.site?.bio?.trim()));

export const useAbBench = create<AbBenchStore>((set, get) => ({
  arms: [],
  projectedSummary: [],
  waves: [],
  env: null,
  runs: [],
  selectedRunId: "",
  loading: false,
  initialized: false,
  loadError: null,
  charId: "",
  swapCharId: "",
  selectedWaveIds: [],
  selectedArmIds: [],
  sourceVideoInp: "",
  sourceVideoLabel: "",
  autoDownload: true,
  visionEnhance: true,
  flashvsrDownsample720p: true,
  viggleRealism: false,
  spotRate: 0.28,
  ondemandRate: 0.44,
  launching: false,
  viewTab: "videos",
  selectedResultWaveIdx: 0,

  load: async () => {
    if (get().loading) return;
    set({ loading: true, loadError: null });
    try {
      const res = await fetchAbBenchInfo();
      const s = get();
      const defaultWaves = s.selectedWaveIds.length
        ? s.selectedWaveIds
        : res.waves.filter((w) => ["Wave V10", "Wave V1", "Wave V3"].includes(w.badge)).map((w) => w.id);
      const defaultArms = s.selectedArmIds.length ? s.selectedArmIds : res.arms.map((a) => a.id);
      const selRun = s.selectedRunId && res.runs.some((r) => r.id === s.selectedRunId)
        ? s.selectedRunId
        : res.active_id || res.runs[0]?.id || "";
      set({
        arms: res.arms,
        projectedSummary: res.projected_summary,
        waves: res.waves,
        env: res.env,
        runs: res.runs,
        selectedRunId: selRun,
        selectedWaveIds: defaultWaves.length ? defaultWaves : res.waves.slice(0, 2).map((w) => w.id),
        selectedArmIds: defaultArms,
        loading: false,
        initialized: true,
      });
    } catch (e) {
      set({ loading: false, initialized: true, loadError: (e as Error).message });
    }
  },

  setField: (k, v) => set({ [k]: v } as Partial<AbBenchStore>),

  toggleWave: (wid) =>
    set((s) => ({
      selectedWaveIds: s.selectedWaveIds.includes(wid)
        ? s.selectedWaveIds.filter((x) => x !== wid)
        : [...s.selectedWaveIds, wid],
    })),

  toggleArm: (aid) =>
    set((s) => ({
      selectedArmIds: s.selectedArmIds.includes(aid)
        ? s.selectedArmIds.filter((x) => x !== aid)
        : [...s.selectedArmIds, aid],
    })),

  launch: async () => {
    const s = get();
    const toast = useJobs.getState().toast;
    if (!s.charId) {
      toast("Pick a primary character on the left before starting", "bad");
      return;
    }
    if (!s.selectedWaveIds.length) {
      toast("Tick at least one action wave (e.g. Wave V10 + Wave V1)", "bad");
      return;
    }
    if (!s.selectedArmIds.length) {
      toast("Tick at least one pipeline arm to benchmark", "bad");
      return;
    }
    set({ launching: true });
    try {
      const run = await startAbBench({
        char_id: s.charId,
        swap_char_id: s.swapCharId || s.charId,
        wave_ids: s.selectedWaveIds,
        arm_ids: s.selectedArmIds,
        source_video_inp: s.sourceVideoInp || undefined,
        auto_download: s.autoDownload,
        vision_enhance: s.visionEnhance,
        flashvsr_downsample_720p: s.flashvsrDownsample720p,
        viggle_realism_strength: s.viggleRealism ? 0.4 : 0.0,
        spot_rate: s.spotRate,
        ondemand_rate: s.ondemandRate,
      });
      set((st) => ({
        launching: false,
        runs: [run, ...st.runs.filter((r) => r.id !== run.id)],
        selectedRunId: run.id,
        selectedResultWaveIdx: 0,
        viewTab: "videos",
      }));
      toast(`Started A/B Benchmark (${run.total_arms} clips across ${run.waves.length} wave${run.waves.length === 1 ? "" : "s"}). Clips and metrics appear live as each arm finishes.`, "good");
    } catch (e) {
      set({ launching: false });
      toast((e as Error).message, "bad");
    }
  },

  pollActive: async () => {
    const s = get();
    const running = s.runs.find((r) => r.status === "running");
    if (!running) return;
    try {
      const fresh = await pollAbBench(running.id);
      set((st) => ({
        runs: st.runs.map((r) => (r.id === fresh.id ? fresh : r)),
      }));
    } catch {
      /* transient poll error */
    }
  },

  stopActive: async () => {
    const s = get();
    const running = s.runs.find((r) => r.status === "running");
    if (!running) return;
    try {
      const stopped = await cancelAbBench(running.id);
      set((st) => ({ runs: st.runs.map((r) => (r.id === stopped.id ? stopped : r)) }));
      useJobs.getState().toast("Stopped A/B Benchmark", "info");
    } catch (e) {
      useJobs.getState().toast((e as Error).message, "bad");
    }
  },
}));

/** Open the standalone A/B Benchmark panel from anywhere in Studio (More menu, Ctrl+K, etc.) */
export function openAbBench() {
  useBatch.getState().set({ target: "video" });
  try {
    localStorage.setItem("h3.batch.vway", "ab_bench");
  } catch {
    /* */
  }
  useSettings.getState().setTab("batch");
  window.dispatchEvent(new CustomEvent("h3:open-ab-bench"));
}

/** Top bar for Batch -> Videos -> A/B Benchmark (6 Arms) */
export function AbBenchTopBar() {
  const st = useAbBench();
  const active = st.runs.find((r) => r.status === "running");
  const curRun = st.runs.find((r) => r.id === st.selectedRunId) || st.runs[0] || null;
  const totalPlanned = st.selectedWaveIds.length * st.selectedArmIds.length;
  const estMin = Math.max(1, Math.round((totalPlanned * 56) / 60));
  const estCost = ((estMin / 60) * st.spotRate).toFixed(2);

  return (
    <div className="glow ticks card flex flex-wrap items-center gap-3 border border-line px-4 py-3">
      <div className="min-w-0">
        <div className="micro flex flex-wrap items-center gap-2 text-dim">
          <span>STANDALONE 6-ARM A/B BENCHMARK · ON-DEMAND ONLY</span>
          <span className="rounded-full border border-good/40 bg-good/10 px-2 py-[1px] text-[10px] text-good">
            ZERO URL COPY-PASTE · RUNS ON THIS RENTAL
          </span>
          {active && (
            <span className="rounded-full border border-accent/50 bg-accent/15 px-2 py-[1px] text-[10px] text-accent">
              LIVE: {active.done_arms}/{active.total_arms} ARMS
            </span>
          )}
        </div>
        <div className="text-[13px] text-muted">
          {active ? (
            <span className="text-ink">{active.stage_detail || "Running benchmark…"}</span>
          ) : (
            <>
              <b className="text-ink">{st.selectedWaveIds.length} wave{st.selectedWaveIds.length === 1 ? "" : "s"} × {st.selectedArmIds.length} arm{st.selectedArmIds.length === 1 ? "" : "s"} = {totalPlanned} clips</b> · est. ~{estMin} min (~${estCost} spot) · measures speed, face likeness, 2K skin sharpness &amp; flicker
            </>
          )}
        </div>
      </div>
      <div className="ml-auto flex items-center gap-2">
        {curRun && (
          <a
            href={abExportUrl(curRun.id)}
            download={`ab_benchmark_${curRun.id}.json`}
            className="press btn-raised flex h-9 items-center gap-1.5 rounded-lg border border-line px-3 text-[12.5px] text-muted hover:text-ink"
            title="Download measured JSON metrics report for this run"
          >
            <Icon name="down" size={14} /> Export JSON
          </a>
        )}
        {active ? (
          <Btn kind="danger" onClick={() => void st.stopActive()}>
            <Icon name="x" size={14} /> Stop Benchmark
          </Btn>
        ) : (
          <button
            type="button"
            onClick={() => void st.launch()}
            disabled={st.launching || !st.charId || !totalPlanned}
            className="press btn-primary chamfer flex h-11 items-center gap-2 px-6 text-[14px] uppercase tracking-wide disabled:text-dim"
          >
            <Icon name="play" size={15} />
            {st.launching ? "Starting…" : `Run A/B Benchmark (${totalPlanned})`}
          </button>
        )}
      </div>
    </div>
  );
}

/** Left sidebar controls for Batch -> Videos -> A/B Benchmark */
export function AbBenchDrawer() {
  const st = useAbBench();
  const chars = useCharacters(useShallow((s) => s.list.filter(isAdult)));
  const toast = useJobs((s) => s.toast);
  const fileRef = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);

  useEffect(() => {
    if (!st.initialized && !st.loading) void st.load();
  }, [st.initialized, st.loading]); // eslint-disable-line react-hooks/exhaustive-deps

  const named = useMemo(() => chars.filter(isNamedChar), [chars]);
  const pool = named.length ? named : chars;

  // Pick smart initial characters automatically once loaded (never forces user to hunt)
  useEffect(() => {
    if (!pool.length) return;
    if (!st.charId) {
      const tiva = pool.find((c) => /tiva|tifa/i.test(c.site?.name || c.name)) || pool[0];
      const rin = pool.find((c) => c.id !== tiva.id && /rin|raven|jane/i.test(c.site?.name || c.name)) || pool[1] || tiva;
      st.setField("charId", tiva.id);
      st.setField("swapCharId", rin.id);
    }
  }, [pool.length]); // eslint-disable-line react-hooks/exhaustive-deps

  const uploadCustomMaster = async (file: File | null) => {
    if (!file) return;
    setUploading(true);
    try {
      const fd = new FormData();
      fd.append("file", file);
      const r = await fetch("/studio-api/upload", { method: "POST", body: fd });
      const d = await r.json();
      if (!r.ok || !d?.name) throw new Error(d?.error || "Upload failed");
      st.setField("sourceVideoInp", d.subfolder ? `${d.subfolder}/${d.name}` : d.name);
      st.setField("sourceVideoLabel", file.name);
      toast(`Loaded custom master video: ${file.name}`, "good");
    } catch (e) {
      toast((e as Error).message, "bad");
    } finally {
      setUploading(false);
    }
  };

  const quickDl = (gid: string, label: string) => {
    void fetchModelGroupNow(gid)
      .then(() => toast(`Queued ${label} for immediate download.`, "good"))
      .catch((e) => toast((e as Error).message, "bad"));
  };

  return (
    <div className="flex flex-col gap-3">
      {/* 1. Characters */}
      <div className="flex flex-col gap-2 rounded-lg border border-line bg-raised/35 p-2.5">
        <div className="flex items-center justify-between">
          <span className="lbl">Test Characters</span>
          <button type="button" onClick={() => void st.load()} className="text-[11px] text-dim hover:text-ink" title="Refresh rental models & runs">
            <Icon name="refresh" size={12} />
          </button>
        </div>
        <label className="flex flex-col gap-1">
          <span className="text-[11px] text-dim">Primary Character (Arms 1–3 + Master Video)</span>
          <DropSelect value={st.charId} onChange={(e) => st.setField("charId", e.target.value)} className="inset h-8 border px-2 text-[12.5px]">
            <option value="">Select character…</option>
            {pool.map((c) => <option key={c.id} value={c.id}>{c.site?.name || c.name}</option>)}
          </DropSelect>
        </label>
        <label className="flex flex-col gap-1">
          <span className="text-[11px] text-dim">Swap Target Character (Viggle Arms 4–6)</span>
          <DropSelect value={st.swapCharId} onChange={(e) => st.setField("swapCharId", e.target.value)} className="inset h-8 border px-2 text-[12.5px]">
            <option value="">Same as primary</option>
            {pool.map((c) => <option key={c.id} value={c.id}>{c.site?.name || c.name}</option>)}
          </DropSelect>
        </label>
        <div className="flex flex-col gap-1 pt-0.5">
          <span className="text-[11px] text-dim">Master Motion Video (optional)</span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              disabled={uploading}
              onClick={() => fileRef.current?.click()}
              className="press inset flex h-8 flex-1 items-center justify-center gap-1.5 border border-line px-2 text-[11.5px] text-muted hover:border-accent hover:text-ink"
            >
              <Icon name="up" size={12} />
              <span className="truncate">{uploading ? "Uploading…" : st.sourceVideoLabel || "Auto (use Arm 3 clip)"}</span>
            </button>
            {st.sourceVideoInp && (
              <button
                type="button"
                onClick={() => { st.setField("sourceVideoInp", ""); st.setField("sourceVideoLabel", ""); }}
                className="press h-8 rounded border border-line px-2 text-[11px] text-dim hover:text-bad"
                title="Clear custom video"
              >
                ×
              </button>
            )}
          </div>
          <input ref={fileRef} type="file" accept="video/*" className="hidden" onChange={(e) => { void uploadCustomMaster(e.target.files?.[0] ?? null); e.target.value = ""; }} />
        </div>
      </div>

      {/* 2. Waves to Benchmark */}
      <div className="flex flex-col gap-1.5 rounded-lg border border-line bg-raised/35 p-2.5">
        <div className="flex items-center justify-between">
          <span className="lbl">Test Waves ({st.selectedWaveIds.length})</span>
          <div className="flex gap-1.5 text-[11px]">
            <button
              type="button"
              onClick={() => st.setField("selectedWaveIds", st.waves.filter((w) => ["Wave V10", "Wave V1", "Wave V3"].includes(w.badge)).map((w) => w.id))}
              className="text-accent hover:underline"
            >
              V10+V1+V3
            </button>
            <span className="text-dim">·</span>
            <button
              type="button"
              onClick={() => st.setField("selectedWaveIds", st.waves.filter((w) => w.badge === "Wave V10").map((w) => w.id))}
              className="text-muted hover:text-ink"
            >
              Quick V10
            </button>
          </div>
        </div>
        <div className="flex max-h-[160px] flex-col gap-1 overflow-y-auto pr-0.5">
          {st.waves.map((w) => {
            const on = st.selectedWaveIds.includes(w.id);
            return (
              <label key={w.id} className={cx("flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-[11.5px]", on ? "bg-accent/15 text-ink" : "text-muted hover:bg-black/20")}>
                <input type="checkbox" checked={on} onChange={() => st.toggleWave(w.id)} />
                <span className="font-mono text-[10.5px] text-accent">{w.badge}</span>
                <span className="min-w-0 flex-1 truncate">{w.name.replace(/^Wave V\d+\s*·\s*/i, "")}</span>
                <span className={cx("rounded px-1 text-[9.5px] font-mono", w.rating === "suggestive" ? "bg-good/15 text-good" : "bg-hot/15 text-hot")}>
                  {w.rating === "suggestive" ? "SFW" : "XXX"}
                </span>
              </label>
            );
          })}
        </div>
      </div>

      {/* 3. 6 Pipeline Arms */}
      <div className="flex flex-col gap-1.5 rounded-lg border border-line bg-raised/35 p-2.5">
        <div className="flex items-center justify-between">
          <span className="lbl">Pipeline Arms ({st.selectedArmIds.length}/6)</span>
          <button type="button" onClick={() => st.setField("selectedArmIds", st.arms.map((a) => a.id))} className="text-[11px] text-accent hover:underline">All 6</button>
        </div>
        <div className="flex flex-col gap-1">
          {st.arms.map((a) => {
            const on = st.selectedArmIds.includes(a.id);
            return (
              <label key={a.id} className={cx("flex cursor-pointer items-start gap-2 rounded border px-2 py-1.5 text-[11.5px]", on ? "border-accent/45 bg-accent/10 text-ink" : "border-line/60 bg-black/15 text-muted")}>
                <input type="checkbox" className="mt-0.5" checked={on} onChange={() => st.toggleArm(a.id)} />
                <span className="min-w-0 flex-1">
                  <span className="block font-semibold leading-tight">{a.short}</span>
                  <span className="block text-[10.5px] text-dim">{a.output_res} · ~{a.est_sec_5090}s</span>
                </span>
              </label>
            );
          })}
        </div>
      </div>

      {/* 4. Prompt & Quality Enhancers */}
      <div className="flex flex-col gap-2 rounded-lg border border-line bg-raised/35 p-2.5">
        <div className="flex items-center justify-between gap-1">
          <span className="lbl">Prompt &amp; Quality Enhancers</span>
          {st.env?.models.vision_writer_mode && (
            <span
              className={cx(
                "rounded-full border px-1.5 py-[1px] text-[9.5px] font-mono",
                st.env.models.vision_writer_ready ? "border-good/40 bg-good/10 text-good" : "border-line text-dim",
              )}
              title="Active Vision LLM backend for Prompt Enhancer"
            >
              {st.env.models.vision_writer_mode === "deepseek"
                ? "DeepSeek Vision · 0 VRAM"
                : st.env.models.vision_writer_mode === "openrouter"
                  ? "OpenRouter Vision"
                  : st.env.models.vision_writer_mode === "local"
                    ? "Local VLM (GPU)"
                    : "Scrubbed Fallback"}
            </span>
          )}
        </div>
        <Check
          checked={st.visionEnhance}
          onChange={(v) => st.setField("visionEnhance", v)}
          title="Vision Prompt Enhancer (H3 + Viggle)"
          sub="Reads <Picture 1>, <Picture 2>, and 3 video frames to write timed, scene-grounded prompts"
        />
        <Check
          checked={st.flashvsrDownsample720p}
          onChange={(v) => st.setField("flashvsrDownsample720p", v)}
          title="Supersample FlashVSR+ 2K -> 720p"
          sub="Lanczos downsample after 2× upscale removes raw upscaler fuzz & cuts MP4 size ~3×"
        />
        <Check
          checked={st.viggleRealism}
          onChange={(v) => st.setField("viggleRealism", v)}
          title="Light r34l1sm LoRA on Viggle (0.40)"
          sub="Tests H3 realism skin LoRA on top of Viggle Remake 20B Swap"
        />
      </div>

      {/* 5. Model Readiness & Auto-Download */}
      <div className="flex flex-col gap-2 rounded-lg border border-line bg-raised/35 p-2.5">
        <span className="lbl">Models on This Rental</span>
        <Check
          checked={st.autoDownload}
          onChange={(v) => st.setField("autoDownload", v)}
          title="Auto-download missing models on start"
          sub="Fetches Viggle 20B / FlashVSR+ 2× automatically only when you press Run"
        />
        {st.env && (
          <div className="flex flex-wrap gap-1 pt-0.5 text-[10.5px]">
            {[
              ["FL2VA", st.env.models.fl2va, ""],
              ["Viggle 20B", st.env.models.viggle_swap, "viggle"],
              ["FlashVSR+ 2×", st.env.models.flashvsr_turbo, "flashvsr"],
              ["MMAudio", st.env.models.mmaudio_nsfw, "mmaudio"],
              [`LoRAs ${st.env.models.h3_wave_loras_installed ?? 0}/${st.env.models.h3_wave_loras_total ?? 12}`, st.env.models.h3_wave_loras_ready, "h3_nsfw_loras"],
            ].map(([lbl, ok, gid]) => (
              <button
                key={String(lbl)}
                type="button"
                disabled={Boolean(ok) || !gid}
                onClick={() => gid && quickDl(String(gid), String(lbl))}
                className={cx(
                  "rounded-full border px-2 py-[1px] transition-colors",
                  ok ? "border-good/35 bg-good/10 text-good" : "border-accent/40 bg-accent/10 text-accent hover:bg-accent/20",
                )}
                title={ok ? `${lbl} is installed` : `Click to download ${lbl} now`}
              >
                {ok ? "✓ " : "+ "}
                {String(lbl)}
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

/** Main workspace canvas for Batch -> Videos -> A/B Benchmark (6 Arms) */
export function AbBenchWorkspace() {
  const st = useAbBench();
  const [sortBy, setSortBy] = useState<MatrixSort>("efficiency");
  // Interactive 100x Scale Calculator state
  const [calcChars, setCalcChars] = useState(50);
  const [calcClips, setCalcClips] = useState(20);
  const [calcGpus, setCalcGpus] = useState(8);
  const [calcPrice, setCalcPrice] = useState(0.28);
  const [calcRetry, setCalcRetry] = useState(30);
  const gridRef = useRef<HTMLDivElement>(null);

  const activeRun = st.runs.find((r) => r.status === "running");
  const curRun = st.runs.find((r) => r.id === st.selectedRunId) || st.runs[0] || null;

  // Poll every 2.5s while a benchmark run is active
  useEffect(() => {
    if (!activeRun) return;
    const t = window.setInterval(() => void st.pollActive(), 2500);
    return () => window.clearInterval(t);
  }, [activeRun?.id, activeRun?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  const syncPlayAll = (play: boolean) => {
    gridRef.current?.querySelectorAll("video").forEach((v) => {
      try { if (play) void v.play(); else v.pause(); } catch { /* */ }
    });
  };
  const syncSeekZero = () => {
    gridRef.current?.querySelectorAll("video").forEach((v) => {
      try { v.currentTime = 0; } catch { /* */ }
    });
  };

  const summaryRows: AbSummaryRow[] = useMemo(() => {
    const base = curRun?.summary?.length ? curRun.summary : st.projectedSummary;
    const arr = [...base];
    if (sortBy === "efficiency") arr.sort((a, b) => b.efficiency_index - a.efficiency_index);
    else if (sortBy === "speed") arr.sort((a, b) => a.sec_per_clip - b.sec_per_clip);
    else if (sortBy === "likeness") arr.sort((a, b) => b.likeness_score - a.likeness_score);
    else if (sortBy === "sharpness") arr.sort((a, b) => b.sharpness_score - a.sharpness_score);
    return arr;
  }, [curRun?.summary, st.projectedSummary, sortBy]);

  const isMeasured = Boolean(curRun?.summary?.length);
  const hdPool = summaryRows.filter((r) => r.quality_score >= 88);
  const bestProd = [...(hdPool.length ? hdPool : summaryRows)].sort((a, b) => b.efficiency_index - a.efficiency_index)[0];
  const fastest = [...summaryRows].sort((a, b) => a.sec_per_clip - b.sec_per_clip)[0];
  const sharpest = [...summaryRows].sort((a, b) => b.sharpness_score - a.sharpness_score)[0];
  const bestFace = [...summaryRows].sort((a, b) => b.likeness_score - a.likeness_score)[0];

  const curWave = curRun?.waves?.[st.selectedResultWaveIdx] || curRun?.waves?.[0] || null;
  const pctDone = activeRun ? Math.round((100 * activeRun.done_arms) / Math.max(1, activeRun.total_arms)) : 0;

  // Mass-scale calculator rows
  const scaleRows = useMemo(() => {
    const target = calcChars * calcClips;
    const retry = calcRetry / 100;
    const ultraCost = ((target * (1 + retry) * 185) / 3600) * calcPrice;
    const effMult = calcGpus === 1 ? 1.0 : 0.94;
    const base = curRun?.summary?.length ? curRun.summary : st.projectedSummary;
    return base.map((r) => {
      const isViggle = r.family === "viggle_swap";
      const effClips = isViggle ? Math.round(target * 1.05) : Math.round(target * (1 + retry));
      const masterSec = isViggle ? calcClips * 98 : 0;
      const gpuHrs = (effClips * r.sec_per_clip + masterSec) / 3600;
      const wallHrs = gpuHrs / (calcGpus * effMult);
      const totalCost = gpuHrs * calcPrice;
      const savePct = Math.max(0, (1 - totalCost / Math.max(0.01, ultraCost)) * 100);
      return { ...r, target, effClips, wallHrs, totalCost, clipsHr: target / Math.max(0.01, wallHrs), savePct };
    });
  }, [curRun?.summary, st.projectedSummary, calcChars, calcClips, calcGpus, calcPrice, calcRetry]);
  const cheapestScale = Math.min(...scaleRows.map((x) => x.totalCost), Infinity);

  return (
    <div className="flex flex-col gap-3">
      {st.loadError && (
        <div className="rounded-lg border border-bad/40 bg-bad/10 px-3 py-2 text-[12.5px] text-bad">{st.loadError}</div>
      )}

      {/* Live progress bar when running */}
      {activeRun && (
        <div className="card flex flex-col gap-2 border border-accent/45 bg-accent/[.05] px-4 py-3">
          <div className="flex items-center justify-between text-[12.5px]">
            <span className="font-semibold text-ink">{activeRun.stage_detail}</span>
            <span className="font-mono text-accent">{activeRun.done_arms}/{activeRun.total_arms} ({pctDone}%)</span>
          </div>
          <div className="h-2 overflow-hidden rounded-full bg-black/40">
            <div className="h-full rounded-full bg-accent transition-all duration-300" style={{ width: `${Math.max(4, pctDone)}%` }} />
          </div>
        </div>
      )}

      {/* Top 4 KPI summary cards */}
      {summaryRows.length > 0 && (
        <div className="grid grid-cols-2 gap-2.5 xl:grid-cols-4">
          {[
            ["Top 2K Production Winner", bestProd?.short, bestProd ? `Quality ${bestProd.quality_score}/100 · $${bestProd.cost_3000_spot.toFixed(2)} / 3k clips` : "", "text-good"],
            ["Fastest Pipeline", fastest?.short, fastest ? `${fastest.sec_per_clip}s/clip · ${fastest.speedup_vs_ultra}× vs Ultra` : "", "text-accent"],
            ["Sharpest 2K Skin", sharpest?.short, sharpest ? `${sharpest.sharpness_score}/100 sharpness · ${sharpest.output_res}` : "", "text-[#fbbf24]"],
            ["Best Face Lock", bestFace?.short, bestFace ? `${bestFace.likeness_score}/100 likeness · drift ${bestFace.end_drift}` : "", "text-[#818cf8]"],
          ].map(([lbl, val, sub, cls]) => (
            <div key={String(lbl)} className="card flex flex-col gap-0.5 border border-line px-3.5 py-2.5">
              <span className="micro text-dim">{lbl}</span>
              <span className={cx("truncate text-[14.5px] font-bold", cls)}>{val || "—"}</span>
              <span className="truncate text-[11.5px] text-muted">{sub}</span>
            </div>
          ))}
        </div>
      )}

      {/* Sub-navigation bar */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Seg<AbViewTab>
          value={st.viewTab}
          onChange={(v) => st.setField("viewTab", v)}
          options={[
            { value: "videos", label: "1. Side-by-Side Clips & 2× Skin Zoom" },
            { value: "matrix", label: "2. Winner Matrix" },
            { value: "scale", label: "3. 100× Cost Calculator" },
            { value: "history", label: `4. Saved Runs (${st.runs.length})` },
          ]}
        />
        <span className={cx("rounded-full border px-2.5 py-0.5 text-[11px] font-medium", isMeasured ? "border-good/45 bg-good/10 text-good" : "border-line text-dim")}>
          {isMeasured ? `Measured live · ${curRun?.char_name} → ${curRun?.swap_char_name}` : "Projected RTX 5090 defaults · Press Run to measure live"}
        </span>
      </div>

      {/* TAB 1: SIDE BY SIDE VIDEOS & 2X SKIN ZOOM */}
      {st.viewTab === "videos" && (
        <div className="card flex flex-col gap-3 border border-line p-3.5">
          <div className="flex flex-wrap items-center gap-2">
            {curRun?.waves?.length ? (
              <DropSelect
                value={String(st.selectedResultWaveIdx)}
                onChange={(e) => st.setField("selectedResultWaveIdx", Number(e.target.value))}
                className="inset h-8 border px-2 text-[12.5px]"
              >
                {curRun.waves.map((w, i) => (
                  <option key={w.wave_id} value={String(i)}>{w.wave_badge} — {w.shot_title || w.wave_name}</option>
                ))}
              </DropSelect>
            ) : (
              <span className="text-[12.5px] text-muted">No live benchmark run yet — pick characters &amp; waves on the left and press <b>Run A/B Benchmark</b> whenever you're ready.</span>
            )}
            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              <Btn onClick={() => syncPlayAll(true)}><Icon name="play" size={13} /> Sync Play All</Btn>
              <Btn onClick={() => syncPlayAll(false)}><Icon name="stop" size={13} /> Pause All</Btn>
              <Btn onClick={syncSeekZero}><Icon name="refresh" size={13} /> Restart 0.0s</Btn>
            </div>
          </div>

          {curWave && (curWave.enhanced_h3_prompt || curWave.enhanced_viggle_prompt) && (
            <details className="rounded-lg border border-line/80 bg-black/20 px-3 py-2 text-[11.5px] text-muted">
              <summary className="cursor-pointer font-medium text-ink">
                Inspect Vision-Enhanced Prompts ({curWave.enhanced_h3_provider || curWave.enhanced_viggle_provider || "vision"})
              </summary>
              <div className="mt-2 grid grid-cols-1 gap-2 lg:grid-cols-2">
                {curWave.enhanced_h3_prompt && (
                  <div className="rounded border border-line/60 bg-black/30 p-2">
                    <div className="mb-1 text-[10.5px] font-semibold text-accent">
                      Pure H3 I2V Prompt ({curWave.enhanced_h3_provider || "vision"})
                    </div>
                    <pre className="max-h-[160px] overflow-auto whitespace-pre-wrap font-mono text-[10.5px] leading-relaxed text-ink/90">
                      {curWave.enhanced_h3_prompt}
                    </pre>
                  </div>
                )}
                {curWave.enhanced_viggle_prompt && (
                  <div className="rounded border border-line/60 bg-black/30 p-2">
                    <div className="mb-1 text-[10.5px] font-semibold text-good">
                      Viggle Remake Swap Prompt ({curWave.enhanced_viggle_provider || "vision"})
                    </div>
                    <pre className="max-h-[160px] overflow-auto whitespace-pre-wrap font-mono text-[10.5px] leading-relaxed text-ink/90">
                      {curWave.enhanced_viggle_prompt}
                    </pre>
                  </div>
                )}
              </div>
            </details>
          )}

          <div ref={gridRef} className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
            {(curWave ? curWave.arms : st.arms.map((a): AbArmResult => ({
              id: a.id,
              short: a.short,
              family: a.family,
              badge: a.badge,
              tagline: a.tagline,
              output_res: a.output_res,
              nsfw_grade: a.nsfw_grade,
              status: "waiting",
              sec_per_clip: a.est_sec_5090,
              likeness_score: a.proj_likeness,
              sharpness_score: a.proj_sharpness,
              cost_3000_spot: Number((((a.est_sec_5090 / 3600) * st.spotRate) * 3000).toFixed(2)),
            }))).map((arm) => {
              const vUrl = arm.video ? viewUrl(arm.video) : "";
              const zUrl = arm.zoom_strip ? viewUrl(arm.zoom_strip) : "";
              const isWin = bestProd && arm.id === bestProd.id && arm.status === "done";
              return (
                <div key={arm.id} className={cx("flex flex-col overflow-hidden rounded-xl border bg-black/25", isWin ? "border-good/60" : "border-line")}>
                  <div className="flex items-start justify-between gap-2 border-b border-line px-3 py-2">
                    <div className="min-w-0">
                      <span className={cx("inline-block rounded-full border px-2 py-[1px] font-mono text-[9.5px]", isWin ? "border-good/50 bg-good/15 text-good" : "border-line text-dim")}>{arm.badge}</span>
                      <div className="mt-0.5 truncate text-[13.5px] font-semibold text-ink">{arm.short}</div>
                      <div className="truncate text-[11px] text-dim">{arm.tagline}</div>
                    </div>
                    <span className={cx(
                      "shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px] uppercase",
                      arm.status === "done" ? "bg-good/15 text-good"
                        : arm.status === "running" ? "bg-accent/20 text-accent"
                          : arm.status === "error" ? "bg-bad/15 text-bad"
                            : "bg-white/5 text-dim",
                    )}>
                      {arm.status}
                    </span>
                  </div>

                  <div className="relative flex aspect-[9/16] max-h-[360px] items-center justify-center bg-black/70">
                    {vUrl ? (
                      <video
                        src={vUrl}
                        controls
                        loop
                        muted
                        playsInline
                        className="h-full w-full object-contain"
                        onDoubleClick={() => openViewer([{ url: vUrl, kind: "video", label: arm.short }], 0)}
                      />
                    ) : (
                      <div className="px-4 text-center text-[12px] text-muted">
                        {arm.status === "running" ? (
                          <span className="text-accent">Rendering on GPU…</span>
                        ) : arm.error ? (
                          <span className="text-bad">{arm.error}</span>
                        ) : (
                          <span>Ready · {arm.output_res} · est. {arm.sec_per_clip ?? "—"}s</span>
                        )}
                      </div>
                    )}
                  </div>

                  {zUrl && (
                    <button
                      type="button"
                      onClick={() => openViewer([{ url: zUrl, kind: "image", label: `${arm.short} · 2× Face/Skin Zoom (0% → 100%)` }], 0)}
                      className="border-t border-line bg-black/50 p-1.5 text-left hover:bg-black/70"
                      title="Click to inspect 2× zoomed face & skin strip fullscreen"
                    >
                      <div className="micro mb-1 text-[9.5px] text-dim">2× FACE / SKIN ZOOM STRIP (0% → 100%)</div>
                      <img src={zUrl} alt="2x skin zoom" className="w-full rounded" />
                    </button>
                  )}

                  <div className="grid grid-cols-2 gap-1.5 border-t border-line p-2.5 text-[11.5px]">
                    <div className="rounded bg-black/25 px-2 py-1"><div className="text-[10px] text-dim">SPEED</div><div className="font-mono font-bold text-ink">{arm.sec_per_clip != null ? `${arm.sec_per_clip}s` : "—"}</div></div>
                    <div className="rounded bg-black/25 px-2 py-1"><div className="text-[10px] text-dim">FACE LIKENESS</div><div className="font-mono font-bold text-good">{arm.likeness_score != null ? `${arm.likeness_score}/100` : "—"}</div></div>
                    <div className="rounded bg-black/25 px-2 py-1"><div className="text-[10px] text-dim">2K SHARPNESS</div><div className="font-mono font-bold text-[#fbbf24]">{arm.sharpness_score != null ? `${arm.sharpness_score}/100` : "—"}</div></div>
                    <div className="rounded bg-black/25 px-2 py-1"><div className="text-[10px] text-dim">3,000 CLIPS</div><div className="font-mono font-bold text-ink">{arm.cost_3000_spot != null ? `$${arm.cost_3000_spot.toFixed(2)}` : "—"}</div></div>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* TAB 2: WINNER MATRIX */}
      {st.viewTab === "matrix" && (
        <div className="card flex flex-col gap-3 border border-line p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-[14.5px] font-semibold text-ink">6-Arm Objective Quality &amp; Speed Scorecard</h3>
            <div className="flex items-center gap-2 text-[12px]">
              <span className="text-dim">Sort by:</span>
              <DropSelect value={sortBy} onChange={(e) => setSortBy(e.target.value as MatrixSort)} className="inset h-8 border px-2 text-[12px]">
                <option value="efficiency">Best Efficiency (Quality / ¢)</option>
                <option value="speed">Fastest (s / clip)</option>
                <option value="likeness">Highest Face Likeness</option>
                <option value="sharpness">Sharpest 2K Skin</option>
                <option value="default">Arm 1 → Arm 6 Order</option>
              </DropSelect>
            </div>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-[12.5px]">
              <thead>
                <tr className="border-b border-line text-[10.5px] uppercase tracking-wider text-dim">
                  <th className="py-2 pr-3">Pipeline Arm</th>
                  <th className="py-2 pr-3">Res</th>
                  <th className="py-2 pr-3">Speed</th>
                  <th className="py-2 pr-3">3k Clips (Spot)</th>
                  <th className="py-2 pr-3">Face Lock</th>
                  <th className="py-2 pr-3">Drift</th>
                  <th className="py-2 pr-3">Sharpness</th>
                  <th className="py-2 pr-3">Anti-Flicker</th>
                  <th className="py-2">Q/¢</th>
                </tr>
              </thead>
              <tbody>
                {summaryRows.map((r) => {
                  const isWin = bestProd && r.id === bestProd.id;
                  return (
                    <tr key={r.id} className={cx("border-b border-line/60", isWin && "bg-good/[.07]")}>
                      <td className="py-2 pr-3">
                        <div className="font-semibold text-ink">{r.short}</div>
                        <div className="text-[11px] text-dim">{r.tagline}</div>
                      </td>
                      <td className="py-2 pr-3 font-mono text-[11.5px]">{r.output_res}</td>
                      <td className="py-2 pr-3">
                        <div className="font-mono font-bold text-ink">{r.sec_per_clip}s</div>
                        <div className="text-[10.5px] text-dim">{r.clips_per_hr_8gpu}/hr (8×5090)</div>
                      </td>
                      <td className="py-2 pr-3">
                        <div className="font-mono font-bold text-ink">${r.cost_3000_spot.toFixed(2)}</div>
                        <div className="text-[10.5px] text-dim">${r.cost_500_spot.toFixed(2)} / 500</div>
                      </td>
                      <td className="py-2 pr-3 font-mono font-bold text-good">{r.likeness_score}</td>
                      <td className={cx("py-2 pr-3 font-mono", r.end_drift > -2 ? "text-good" : "text-[#f59e0b]")}>{r.end_drift >= 0 ? `+${r.end_drift}` : r.end_drift}</td>
                      <td className="py-2 pr-3 font-mono font-bold text-[#fbbf24]">{r.sharpness_score}</td>
                      <td className="py-2 pr-3 font-mono">{r.stability_score}</td>
                      <td className="py-2"><span className={cx("rounded-full border px-2 py-0.5 font-mono text-[11px]", isWin ? "border-good/50 bg-good/15 text-good" : "border-line text-muted")}>{r.efficiency_index}</span></td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* TAB 3: 100X MASS-SCALE CALCULATOR */}
      {st.viewTab === "scale" && (
        <div className="card flex flex-col gap-3 border border-line p-3.5">
          <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-5">
            {[
              ["Characters", calcChars, 10, 200, 5, (v: number) => setCalcChars(v), String(calcChars)],
              ["Clips / Char", calcClips, 4, 60, 2, (v: number) => setCalcClips(v), String(calcClips)],
              ["RTX 5090 GPUs", calcGpus, 1, 8, 1, (v: number) => setCalcGpus(v), `${calcGpus}×`],
              ["Spot $/GPU-hr", calcPrice, 0.2, 0.55, 0.02, (v: number) => setCalcPrice(v), `$${calcPrice.toFixed(2)}`],
              ["I2V Retry Waste", calcRetry, 0, 60, 5, (v: number) => setCalcRetry(v), `${calcRetry}%`],
            ].map(([lbl, val, min, max, step, fn, disp]) => (
              <label key={String(lbl)} className="flex flex-col gap-1 rounded-lg border border-line bg-black/20 p-2.5 text-[11.5px]">
                <span className="flex justify-between text-muted"><span>{String(lbl)}</span><b className="font-mono text-ink">{String(disp)}</b></span>
                <input type="range" min={Number(min)} max={Number(max)} step={Number(step)} value={Number(val)} onChange={(e) => (fn as (n: number) => void)(Number(e.target.value))} />
              </label>
            ))}
          </div>
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left text-[12.5px]">
              <thead>
                <tr className="border-b border-line text-[10.5px] uppercase tracking-wider text-dim">
                  <th className="py-2 pr-3">Pipeline Arm</th>
                  <th className="py-2 pr-3">Effective Clips</th>
                  <th className="py-2 pr-3">Throughput</th>
                  <th className="py-2 pr-3">Wall-Clock</th>
                  <th className="py-2 pr-3">Total Cost</th>
                  <th className="py-2 pr-3">$/Clip</th>
                  <th className="py-2">Savings vs Ultra</th>
                </tr>
              </thead>
              <tbody>
                {scaleRows.map((r) => (
                  <tr key={r.id} className={cx("border-b border-line/60", r.totalCost === cheapestScale && "bg-good/[.07]")}>
                    <td className="py-2 pr-3 font-semibold text-ink">{r.short}</td>
                    <td className="py-2 pr-3 font-mono text-muted">{r.effClips.toLocaleString()} <span className="text-[10.5px] text-dim">(for {r.target.toLocaleString()})</span></td>
                    <td className="py-2 pr-3 font-mono">{Math.round(r.clipsHr).toLocaleString()} /hr</td>
                    <td className="py-2 pr-3 font-mono">{r.wallHrs < 1 ? `${Math.round(r.wallHrs * 60)} min` : `${r.wallHrs.toFixed(1)} hrs`}</td>
                    <td className={cx("py-2 pr-3 font-mono font-bold", r.totalCost === cheapestScale ? "text-good" : "text-ink")}>${r.totalCost.toFixed(2)}</td>
                    <td className="py-2 pr-3 font-mono text-muted">${(r.totalCost / Math.max(1, r.target)).toFixed(4)}</td>
                    <td className="py-2"><span className="rounded-full border border-good/40 bg-good/10 px-2 py-0.5 font-mono text-[11px] text-good">-{r.savePct.toFixed(0)}%</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* TAB 4: SAVED RUNS & LOG */}
      {st.viewTab === "history" && (
        <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
          <div className="card flex flex-col gap-2 border border-line p-3.5">
            <h3 className="text-[13.5px] font-semibold text-ink">Saved Benchmark Runs</h3>
            {!st.runs.length && <span className="text-[12px] text-dim">No saved runs yet. Press Run A/B Benchmark whenever you want to compare live clips.</span>}
            {st.runs.map((r) => (
              <button
                key={r.id}
                type="button"
                onClick={() => { st.setField("selectedRunId", r.id); st.setField("viewTab", "videos"); }}
                className={cx("press flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-left text-[12px]", r.id === curRun?.id ? "border-accent bg-accent/10 text-ink" : "border-line bg-black/20 text-muted hover:text-ink")}
              >
                <span className="min-w-0 flex-1">
                  <span className="block font-semibold">{r.char_name} → {r.swap_char_name} ({r.waves.map((w) => w.wave_badge).join(", ")})</span>
                  <span className="block text-[11px] text-dim">{new Date(r.started_at * 1000).toLocaleString()} · {r.done_arms}/{r.total_arms} arms</span>
                </span>
                <span className={cx("rounded px-1.5 py-0.5 font-mono text-[10px] uppercase", r.status === "done" ? "bg-good/15 text-good" : r.status === "running" ? "bg-accent/15 text-accent" : "bg-white/5 text-dim")}>{r.status}</span>
              </button>
            ))}
          </div>
          <div className="card flex flex-col gap-2 border border-line p-3.5">
            <h3 className="text-[13.5px] font-semibold text-ink">Live Run Log</h3>
            <pre className="inset max-h-[300px] overflow-auto rounded border border-line p-2.5 font-mono text-[11px] leading-relaxed text-muted">
              {(curRun?.log || []).slice(-40).join("\n") || "Waiting for run…"}
            </pre>
          </div>
        </div>
      )}
    </div>
  );
}
