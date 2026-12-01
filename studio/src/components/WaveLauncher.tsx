// Manual Wave Launcher & Bulk Prompt Editor for H3 Studio (Batch → Pictures → Waves).
// Left sidebar (WaveLauncherDrawer): Wave A / B / C / Custom buttons, saved custom presets, character picker, pipeline toggles.
// Top bar (WaveTopBar): live counts + chamfered Launch / Pause / Resume / Stop actions.
// Main canvas (WaveWorkspace): Global bulk modifiers + 3-tab Bulk Prompt Editor (Bulk Text / Shot Cards / Preview) + Live Server Monitor.
import { useEffect, useMemo, useRef, useState } from "react";
import { create } from "zustand";
import { useShallow } from "zustand/react/shallow";
import { uploadFile, viewUrl } from "../lib/api";
import { isAdult, reloadCharacters, useCharacters, type Character } from "../lib/characters";
import { useJobs } from "../lib/jobs";
import { isCosplayChar, isRealisticNonCosplay, masterPackRef } from "../lib/masterPack";
import {
  ANIME_BENCHMARK_NAMES,
  BUILTIN_WAVES,
  COSPLAY_BENCHMARK_NAMES,
  DEFAULT_BULK_SET,
  DEFAULT_WAVE_OPTIONS,
  WAVE_BODY_TIERS,
  WAVE_MODES,
  WAVE_PLACEHOLDERS,
  WAVE_RECIPES,
  addQaQueueItems,
  allBuiltinWaveShots,
  approveQaQueueItem,
  cancelWave,
  clearDoneQaQueue,
  deleteQaQueueItem,
  fetchQaQueue,
  fetchWaveRun,
  fetchWaves,
  fixBullWordsInText,
  lintWaveShots,
  loadSavedWavePresets,
  parseBulkText,
  patchQaQueue,
  pauseWave,
  quickUploadAsChar,
  resolveShotPreview,
  resumeWave,
  runQaQueueNow,
  saveWavePresets,
  shotsToBulkText,
  startWave,
  syncKreaRefPoses,
  syncQaQueueFromUrGF,
  waveSetCoverage,
  type AnimeCheckpointPref,
  type AnimeSpeedTier,
  type BulkDefaultSet,
  type QaFixItem,
  type QaFixQueueState,
  type QuickWaveUpload,
  type WaveBodyTier,
  type WaveEngine,
  type WaveEnvInfo,
  type WaveMode,
  type WaveOptions,
  type WavePreset,
  type WaveRating,
  type WaveRecipe,
  type WaveRefMode,
  type WaveRunStatus,
  type WaveShotSpec,
  type WaveTier,
} from "../lib/waves";
import { askText } from "./Dialogs";
import { Btn, DropSelect, Icon, Seg, cx } from "./ui";
import { openViewer } from "./Viewer";

interface WaveStore {
  waveId: string;
  waveName: string;
  globalPrefix: string;
  globalSuffix: string;
  bulkDefault: BulkDefaultSet;
  shots: WaveShotSpec[];
  bulkText: string;
  selectedIds: string[];
  quickUploads: QuickWaveUpload[];
  options: WaveOptions;
  editorTab: "bulk" | "cards" | "preview" | "qa_queue";
  savedPresets: WavePreset[];
  env: WaveEnvInfo | null;
  qaQueue: QaFixQueueState | null;
  activeRun: WaveRunStatus | null;
  launching: boolean;
  initialized: boolean;
  selectPreset: (preset: WavePreset, chars?: Character[]) => void;
  setBulkText: (text: string) => void;
  setShots: (shots: WaveShotSpec[]) => void;
  setBulkDefault: (patch: Partial<BulkDefaultSet>) => void;
  setGlobalPrefix: (v: string) => void;
  setGlobalSuffix: (v: string) => void;
  setWaveName: (v: string) => void;
  setSelectedIds: (ids: string[]) => void;
  toggleChar: (id: string) => void;
  addQuickUpload: (q: QuickWaveUpload) => void;
  updateQuickUpload: (id: string, patch: Partial<QuickWaveUpload>) => void;
  removeQuickUpload: (id: string) => void;
  clearQuickUploads: () => void;
  setOptions: (patch: Partial<WaveOptions>) => void;
  setEditorTab: (t: "bulk" | "cards" | "preview" | "qa_queue") => void;
  refreshEnv: () => Promise<void>;
  refreshQaQueue: () => Promise<void>;
  setActiveRun: (run: WaveRunStatus | null) => void;
  pollRun: (id: string) => Promise<void>;
  launch: (override?: { charIds?: string[]; quickUploads?: QuickWaveUpload[] }) => Promise<void>;
  saveAsPreset: (name: string) => Promise<void>;
  deleteSavedPreset: (id: string) => Promise<void>;
  clearMonitor: () => void;
}

const initialPreset = BUILTIN_WAVES.find((w) => w.id === "wave_c") ?? BUILTIN_WAVES[0];
const cloneShots = (shots: WaveShotSpec[]) => shots.map((s, i) => ({ ...s, id: `ws_${Date.now().toString(36)}_${i}_${s.ftag}`, tags: [...s.tags] }));
/** Named site character (skips unnamed/empty draft cards like "Wavy Red Hair · Black Leather" from 1-click wave pools) */
const isNamedRosterChar = (c: Character) =>
  Boolean(c.site?.name?.trim()) && ((c.site?.sets?.length ?? 0) > 0 || Boolean(c.site?.bio?.trim()));

export const useWaveLauncher = create<WaveStore>((set, get) => ({
  waveId: initialPreset.id,
  waveName: initialPreset.name,
  globalPrefix: initialPreset.globalPrefix,
  globalSuffix: initialPreset.globalSuffix,
  bulkDefault: { ...DEFAULT_BULK_SET },
  shots: cloneShots(initialPreset.shots),
  bulkText: shotsToBulkText(initialPreset.shots),
  selectedIds: [],
  quickUploads: [],
  options: { ...DEFAULT_WAVE_OPTIONS },
  editorTab: "bulk",
  savedPresets: [],
  env: null,
  qaQueue: null,
  activeRun: null,
  launching: false,
  initialized: false,

  selectPreset: (preset, chars) => {
    const shots = cloneShots(preset.shots);
    const bulkText = shotsToBulkText(shots);
    const first = shots[0];
    const bulkDefault: BulkDefaultSet = first
      ? { setKey: first.setKey, setTitle: first.setTitle, tier: first.tier, rating: first.setRating, mode: first.mode, recipe: first.recipe }
      : { ...DEFAULT_BULK_SET };
    let selectedIds = get().selectedIds;
    const isAnimePreset = preset.defaultTarget === "anime" || preset.id.startsWith("anime_");
    if (chars?.length && get().quickUploads.length === 0) {
      const roster = chars.filter(isNamedRosterChar);
      const animeAll = chars.filter((c) => c.style === "anime");
      const pool = preset.defaultTarget === "anime"
        ? animeAll
        : preset.defaultTarget === "cosplay"
          ? roster.filter(isCosplayChar)
          : preset.defaultTarget === "realistic"
            ? roster.filter(isRealisticNonCosplay)
            : roster;
      const missing = pool.filter((c) => {
        const cov = waveSetCoverage(c, shots);
        return cov.total > 0 && cov.have < cov.total;
      });
      // When switching between Anime and Krea presets, auto-retarget the matching character pool cleanly
      const prevWasAnime = get().waveId.startsWith("anime_");
      if (selectedIds.length === 0 || prevWasAnime !== isAnimePreset) {
        selectedIds = (missing.length ? missing : pool).map((c) => c.id);
      }
    }
    const nextEngine: WaveEngine = preset.defaultEngine ?? (isAnimePreset ? "anima" : "auto");
    set((s) => ({
      waveId: preset.id,
      waveName: preset.name,
      globalPrefix: preset.globalPrefix || "",
      globalSuffix: preset.globalSuffix || "",
      shots,
      bulkText,
      bulkDefault,
      selectedIds,
      options: { ...s.options, engine: nextEngine },
    }));
  },

  setBulkText: (bulkText) => {
    const shots = parseBulkText(bulkText, get().bulkDefault);
    set({ bulkText, shots });
  },

  setShots: (shots) => {
    set({ shots, bulkText: shotsToBulkText(shots) });
  },

  setBulkDefault: (patch) => {
    const bulkDefault = { ...get().bulkDefault, ...patch };
    const shots = parseBulkText(get().bulkText, bulkDefault);
    set({ bulkDefault, shots });
  },

  setGlobalPrefix: (globalPrefix) => set({ globalPrefix }),
  setGlobalSuffix: (globalSuffix) => set({ globalSuffix }),
  setWaveName: (waveName) => set({ waveName }),
  setSelectedIds: (selectedIds) => set({ selectedIds }),
  toggleChar: (id) =>
    set((s) => ({
      selectedIds: s.selectedIds.includes(id) ? s.selectedIds.filter((x) => x !== id) : [...s.selectedIds, id],
    })),
  addQuickUpload: (q) => set((s) => ({ quickUploads: [...s.quickUploads, q] })),
  updateQuickUpload: (id, patch) =>
    set((s) => ({ quickUploads: s.quickUploads.map((q) => (q.id === id ? { ...q, ...patch } : q)) })),
  removeQuickUpload: (id) => set((s) => ({ quickUploads: s.quickUploads.filter((q) => q.id !== id) })),
  clearQuickUploads: () => set({ quickUploads: [] }),
  setOptions: (patch) => set((s) => ({ options: { ...s.options, ...patch } })),
  setEditorTab: (editorTab) => set({ editorTab }),

  refreshEnv: async () => {
    try {
      const [env, savedPresets, qaQueue] = await Promise.all([
        fetchWaves().catch(() => null),
        get().initialized ? Promise.resolve(get().savedPresets) : loadSavedWavePresets(),
        fetchQaQueue().catch(() => null),
      ]);
      const patch: Partial<WaveStore> = { initialized: true, savedPresets };
      if (qaQueue) patch.qaQueue = qaQueue;
      if (env) {
        patch.env = env;
        const cur = get().activeRun;
        if (!cur && env.active_id) {
          const full = await fetchWaveRun(env.active_id).catch(() => null);
          if (full) patch.activeRun = full;
        }
      }
      set(patch);
    } catch { /* ignore when offline */ }
  },

  refreshQaQueue: async () => {
    try {
      const qaQueue = await fetchQaQueue();
      set({ qaQueue });
    } catch { /* ignore when offline */ }
  },

  setActiveRun: (activeRun) => set({ activeRun }),

  pollRun: async (id) => {
    try {
      const prevDone = get().activeRun?.done_chars ?? 0;
      const run = await fetchWaveRun(id);
      set({ activeRun: run });
      if (run.done_chars > prevDone || run.status === "done") {
        void reloadCharacters();
        fetchQaQueue().then((qaQueue) => set({ qaQueue })).catch(() => {});
      }
      if (run.status !== "running" && run.status !== "paused") {
        fetchWaves().then(async (env) => {
          set({ env });
          if (env.active_id && env.active_id !== run.id) {
            const nextRun = await fetchWaveRun(env.active_id).catch(() => null);
            if (nextRun) set({ activeRun: nextRun });
          }
        }).catch(() => {});
      }
    } catch { /* ignore transient poll errors */ }
  },

  launch: async (override) => {
    const st = get();
    const toast = useJobs.getState().toast;
    const enabledShots = st.shots.filter((s) => s.enabled && s.prompt.trim());
    const charIds = override ? (override.charIds ?? []) : st.selectedIds;
    const uploads = override ? (override.quickUploads ?? []) : st.quickUploads;
    if (!charIds.length && !uploads.length) {
      toast("Upload a photo or pick at least one character on the left first.", "bad", "batch");
      return;
    }
    if (!enabledShots.length) {
      toast("Add at least one shot prompt in the editor first.", "bad", "batch");
      return;
    }
    const issues = lintWaveShots(enabledShots, st.globalPrefix, st.globalSuffix);
    const blocking = issues.find((i) => i.severity === "error");
    if (blocking) {
      toast(blocking.message, "bad", "batch");
      return;
    }
    set({ launching: true });
    try {
      const run = await startWave({
        wave_id: st.waveId,
        wave_name: st.waveName || "Custom Wave",
        char_ids: charIds,
        quick_uploads: uploads.map((q) => ({
          id: q.id,
          name: q.name,
          image: q.image,
          vibe: q.vibe,
          body_tier: q.body_tier,
          is_dom: q.is_dom,
        })),
        shots: enabledShots,
        global_prefix: st.globalPrefix,
        global_suffix: st.globalSuffix,
        options: st.options,
      });
      set({ activeRun: run });
      toast(
        `Launched ${run.wave_name}: ${run.total_chars} target${run.total_chars === 1 ? "" : "s"} × ${enabledShots.length} shots (${run.total_shots} pictures) on ${run.gpus} GPU${run.gpus === 1 ? "" : "s"} — runs on the rental even if you close this tab!`,
        "good",
        "batch",
      );
      fetchWaves().then((env) => set({ env })).catch(() => {});
    } catch (e) {
      toast((e as Error).message, "bad", "batch");
    } finally {
      set({ launching: false });
    }
  },

  saveAsPreset: async (name) => {
    const st = get();
    const clean = name.trim();
    if (!clean) return;
    const id = `user_${Date.now().toString(36)}`;
    const uniqueSets = new Set(st.shots.filter((s) => s.enabled).map((s) => s.setKey)).size;
    const enabledN = st.shots.filter((s) => s.enabled).length;
    const preset: WavePreset = {
      id,
      name: clean,
      badge: "Saved",
      summary: `${uniqueSets} set${uniqueSets === 1 ? "" : "s"} · ${enabledN} shot${enabledN === 1 ? "" : "s"}/char`,
      defaultTarget: "all",
      globalPrefix: st.globalPrefix,
      globalSuffix: st.globalSuffix,
      shots: cloneShots(st.shots),
    };
    const next = [preset, ...st.savedPresets];
    set({ savedPresets: next, waveId: id, waveName: clean });
    await saveWavePresets(next);
    useJobs.getState().toast(`Saved custom wave "${clean}" (backed up with your settings).`, "good", "batch");
  },

  deleteSavedPreset: async (id) => {
    const next = get().savedPresets.filter((p) => p.id !== id);
    set({ savedPresets: next });
    await saveWavePresets(next);
  },

  clearMonitor: () => set({ activeRun: null }),
}));

/** Shared lifecycle hook: loads server env once and polls live status every 2s while a wave is active. */
function useWavePolling() {
  const refreshEnv = useWaveLauncher((s) => s.refreshEnv);
  const pollRun = useWaveLauncher((s) => s.pollRun);
  const runId = useWaveLauncher((s) => s.activeRun?.id ?? null);
  const runStatus = useWaveLauncher((s) => s.activeRun?.status ?? null);

  useEffect(() => {
    void refreshEnv();
  }, [refreshEnv]);

  useEffect(() => {
    if (!runId || (runStatus !== "running" && runStatus !== "paused")) return;
    const id = setInterval(() => void pollRun(runId), 2000);
    return () => clearInterval(id);
  }, [runId, runStatus, pollRun]);
}

function formatDuration(secs: number): string {
  if (!Number.isFinite(secs) || secs < 0) return "0s";
  const s = Math.round(secs);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  const r = s % 60;
  if (m < 60) return `${m}m ${r}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

// ------------------------------------------------------------------ Top Action Bar
export function WaveTopBar() {
  useWavePolling();
  const { waveId, waveName, shots, selectedIds, quickUploads, options, env, activeRun, launching, launch, globalPrefix, globalSuffix } = useWaveLauncher();
  const toast = useJobs((s) => s.toast);
  const enabledShots = useMemo(() => shots.filter((s) => s.enabled && s.prompt.trim()), [shots]);
  const setCount = useMemo(() => new Set(enabledShots.map((s) => s.setKey)).size, [enabledShots]);
  const totalTargets = selectedIds.length + quickUploads.length;
  const totalPics = enabledShots.length * totalTargets;
  const issues = useMemo(() => lintWaveShots(enabledShots, globalPrefix, globalSuffix), [enabledShots, globalPrefix, globalSuffix]);
  const hasBlock = issues.some((i) => i.severity === "error");
  const isActive = activeRun && (activeRun.status === "running" || activeRun.status === "paused");
  const isAnimeMode = options.engine === "anima" || options.engine === "noob" || (options.engine === "auto" && waveId.startsWith("anime_"));

  const doPause = async () => {
    if (!activeRun) return;
    try { useWaveLauncher.setState({ activeRun: await pauseWave(activeRun.id) }); } catch (e) { toast((e as Error).message, "bad", "batch"); }
  };
  const doResume = async () => {
    if (!activeRun) return;
    try { useWaveLauncher.setState({ activeRun: await resumeWave(activeRun.id) }); } catch (e) { toast((e as Error).message, "bad", "batch"); }
  };
  const doCancel = async () => {
    if (!activeRun) return;
    try { useWaveLauncher.setState({ activeRun: await cancelWave(activeRun.id) }); toast("Wave stopped and active ComfyUI queue interrupted.", "info", "batch"); } catch (e) { toast((e as Error).message, "bad", "batch"); }
  };

  const targetSummary = [
    quickUploads.length ? `${quickUploads.length} UPLOAD${quickUploads.length === 1 ? "" : "S"}` : "",
    selectedIds.length || !quickUploads.length ? `${selectedIds.length} CHAR${selectedIds.length === 1 ? "" : "S"}` : "",
  ].filter(Boolean).join(" + ");

  return (
    <div className="glow ticks card flex flex-wrap items-center gap-3 border border-line px-4 py-3">
      <div className="min-w-0">
        <div className="micro flex flex-wrap items-center gap-2 text-dim">
          <span>WAVES · {targetSummary} · {enabledShots.length} SHOTS ({setCount} SETS) · {totalPics.toLocaleString()} PICS</span>
          {isAnimeMode ? (
            <span className="text-cyan">
              · ENGINE: {options.engine === "noob" ? "NOOBAI-XL (IP-ADAPTER)" : `ANIMA 2B (${(options.anime_checkpoint || "auto").toUpperCase()})`}
              {options.anime_speed_tier && options.anime_speed_tier !== "quality" ? ` · ${options.anime_speed_tier === "fast" ? "TIER 1 FAST" : options.anime_speed_tier === "hybrid_turbo" ? "TIER 2 HYBRID TURBO" : "TIER 3 FULL TURBO"}` : ""}
              {" "}· ZERO CUTOUTS
            </span>
          ) : (
            <span className="text-ink">· CUTOUT: {options.ref_mode === "auto" ? "AUTO (NUDE/CLOTHED)" : options.ref_mode === "nude" ? "FORCE NUDE" : "FORCE CLOTHED"}</span>
          )}
          {env && (
            <span className="text-accent">
              · {(env.workers_per_gpu ?? 1) > 1 ? `${env.cards ?? 1} GPU × ${env.workers_per_gpu}/GPU (${env.gpus} WORKERS)` : `${env.gpus} GPU${env.gpus === 1 ? "" : "S"}`}
            </span>
          )}
          {isActive && (
            <span className={cx("rounded px-1.5 py-0.5 text-[10px]", activeRun.status === "paused" ? "bg-amber-500/20 text-amber-300" : "bg-good/20 text-good")}>
              {activeRun.status === "paused" ? "PAUSED" : `RUNNING ${activeRun.done_shots}/${activeRun.total_shots}`}
            </span>
          )}
        </div>
        <div className="truncate text-[13.5px] text-muted">
          <b className="font-medium text-ink">{waveName}</b> — runs directly on the rental server across all GPUs (keeps going if you close this tab)
        </div>
      </div>
      <div className="ml-auto flex flex-wrap items-center gap-2">
        {isActive ? (
          <>
            {activeRun.status === "running" ? (
              <Btn onClick={() => void doPause()}><Icon name="stop" size={13} /> Pause</Btn>
            ) : (
              <Btn kind="primary" onClick={() => void doResume()}><Icon name="play" size={13} /> Resume</Btn>
            )}
            <Btn kind="danger" onClick={() => void doCancel()}><Icon name="x" size={13} /> Stop wave</Btn>
          </>
        ) : (
          <button
            onClick={() => void launch()}
            disabled={!totalTargets || !enabledShots.length || launching || hasBlock}
            title={hasBlock ? "Fix blocked prompt warning first" : !totalTargets ? "Upload a photo or pick characters on the left" : !enabledShots.length ? "Add at least one shot prompt" : "Launch this wave on the rental GPUs"}
            className="press btn-primary chamfer flex h-11 items-center gap-2 px-6 text-[14px] uppercase tracking-wide disabled:text-dim"
          >
            <Icon name="play" size={14} />
            {launching ? "Starting…" : `Launch Wave · ${totalPics.toLocaleString()} pics`}
          </button>
        )}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ Left Sidebar Drawer
export function WaveLauncherDrawer() {
  const chars = useCharacters(useShallow((s) => s.list.filter((c) => isAdult(c) && !!masterPackRef(c))));
  const toast = useJobs((s) => s.toast);
  const {
    waveId, shots, selectedIds, quickUploads, options, savedPresets, env, qaQueue, activeRun,
    selectPreset, setSelectedIds, toggleChar, addQuickUpload, updateQuickUpload, removeQuickUpload, clearQuickUploads,
    setOptions, setEditorTab, saveAsPreset, deleteSavedPreset, refreshQaQueue,
  } = useWaveLauncher();
  const [search, setSearch] = useState("");
  const [uploading, setUploading] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);

  const handleFiles = async (files: FileList | File[] | null) => {
    const list = Array.from(files ?? []).filter((f) => f.type.startsWith("image/"));
    if (!list.length) return;
    setUploading(true);
    try {
      for (const f of list) {
        const up = await uploadFile(f);
        const cleanName = f.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ").trim().slice(0, 32) || "Photo";
        addQuickUpload({
          id: `q_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`,
          name: cleanName,
          image: up.name,
          previewUrl: viewUrl({ filename: up.name, subfolder: "", type: "input" }),
          vibe: "",
          body_tier: "image_faithful",
          is_dom: false,
        });
      }
      toast(`Uploaded ${list.length} photo${list.length === 1 ? "" : "s"} — extracts exact model + clothed & nude cutouts automatically.`, "good", "batch");
    } catch (e) {
      toast((e as Error).message, "bad", "batch");
    } finally {
      setUploading(false);
    }
  };

  const rosterChars = useMemo(() => chars.filter(isNamedRosterChar), [chars]);
  const cosplays = useMemo(() => rosterChars.filter(isCosplayChar), [rosterChars]);
  const realistics = useMemo(() => rosterChars.filter(isRealisticNonCosplay), [rosterChars]);
  const animeChars = useMemo(() => chars.filter((c) => c.style === "anime"), [chars]);
  const pureAnimeChars = useMemo(() => animeChars.filter((c) => !isCosplayChar(c)), [animeChars]);
  const isAnimeMode = options.engine === "anima" || options.engine === "noob" || (options.engine === "auto" && waveId.startsWith("anime_"));
  const missingIds = useMemo(
    () => rosterChars.filter((c) => { const cov = waveSetCoverage(c, shots); return cov.total > 0 && cov.have < cov.total; }).map((c) => c.id),
    [rosterChars, shots],
  );
  const missingCosplayIds = useMemo(
    () => cosplays.filter((c) => { const cov = waveSetCoverage(c, shots); return cov.total > 0 && cov.have < cov.total; }).map((c) => c.id),
    [cosplays, shots],
  );

  const filteredChars = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return chars;
    return chars.filter((c) => `${c.site?.name || ""} ${c.name} ${c.source || ""}`.toLowerCase().includes(q));
  }, [chars, search]);

  const allPresets = useMemo(() => [...BUILTIN_WAVES, ...savedPresets], [savedPresets]);

  const handleSavePreset = async () => {
    const nm = await askText("Save custom wave preset", "Give this wave & bulk prompt set a name:", `${useWaveLauncher.getState().waveName} (copy)`);
    if (nm?.trim()) await saveAsPreset(nm.trim());
  };

  return (
    <div className="flex flex-col gap-3.5 text-[12.5px]">
      {/* Step 1: Manual Wave Buttons */}
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between">
          <span className="lbl">1. Pick Wave</span>
          <button type="button" onClick={() => void handleSavePreset()} className="text-[11.5px] text-accent hover:underline">
            + Save preset
          </button>
        </div>
        <div className="flex flex-col gap-1.5">
          {allPresets.map((p) => {
            const on = waveId === p.id;
            const nShots = p.shots.filter((s) => s.enabled).length;
            const nSets = new Set(p.shots.filter((s) => s.enabled).map((s) => s.setKey)).size;
            return (
              <div key={p.id} className={cx("group relative flex items-stretch border transition-colors", on ? "border-accent bg-accent/[.08]" : "border-line bg-raised hover:border-line2")}>
                <button
                  type="button"
                  onClick={() => selectPreset(p, chars)}
                  className="press flex min-w-0 flex-1 flex-col gap-0.5 px-2.5 py-2 text-left"
                >
                  <div className="flex items-center gap-1.5">
                    <span className={cx(
                      "rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold uppercase",
                      on ? "bg-accent text-accentink" : p.id.startsWith("anime_") ? "bg-cyan/15 text-cyan" : "bg-raised2 text-muted",
                    )}>
                      {p.badge}
                    </span>
                    <span className="truncate font-medium text-ink">{p.name.replace(/^(?:Anime\s+)?Wave [ABC]\s*·\s*/i, "")}</span>
                  </div>
                  <span className="text-[11px] leading-snug text-dim">
                    {nSets} set{nSets === 1 ? "" : "s"} · {nShots} shots/char
                    {p.id === "wave_c" ? " · fixed human men" : p.id.startsWith("anime_") ? " · Anima 2B / 1.5× AnimeSharp" : ""}
                  </span>
                </button>
                {!p.builtin && (
                  <button
                    type="button"
                    title="Delete saved wave preset"
                    onClick={() => void deleteSavedPreset(p.id)}
                    className="px-2 text-dim hover:text-bad"
                  >
                    ×
                  </button>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* Step 2: Single / Multi Quick Photo Upload OR Saved Characters */}
      <div className="flex flex-col gap-2 border-t border-line pt-3">
        <div className="flex items-center justify-between gap-1">
          <span className="lbl">2. Quick Photo Upload <span className="font-normal text-dim">(no project needed)</span></span>
          {quickUploads.length > 0 && (
            <button type="button" onClick={clearQuickUploads} className="text-[11px] text-muted hover:text-bad">Clear ({quickUploads.length})</button>
          )}
        </div>
        <button
          type="button"
          disabled={uploading}
          onClick={() => fileRef.current?.click()}
          onDragOver={(e) => e.preventDefault()}
          onDrop={(e) => { e.preventDefault(); void handleFiles(e.dataTransfer.files); }}
          className="hatch press flex flex-col items-center justify-center gap-1 rounded border border-dashed border-line px-2.5 py-2.5 text-center text-[11.5px] text-muted hover:border-accent hover:text-ink"
        >
          <span className="flex items-center gap-1.5 font-medium text-ink">
            <Icon name="up" size={13} /> {uploading ? "Uploading…" : "Drop or click to upload 1+ adult photo(s)"}
          </span>
          <span className="text-[10.5px] leading-snug text-dim">
            Same BiRefNet cutout → neutral pose → bare-skin nude cutout &amp; SAM 3 face lock as Cosplay waves. Saves to Catalog only.
          </span>
        </button>
        <input
          ref={fileRef}
          type="file"
          multiple
          accept="image/*"
          className="hidden"
          onChange={(e) => { void handleFiles(e.target.files); e.target.value = ""; }}
        />

        {quickUploads.length > 0 && (
          <div className="flex flex-col gap-1.5">
            {quickUploads.map((q) => (
              <div key={q.id} className="flex items-start gap-2 rounded border border-accent/45 bg-accent/[.04] p-2">
                <img
                  src={q.previewUrl}
                  alt={q.name}
                  onClick={() => openViewer([{ url: q.previewUrl, kind: "image", label: q.name }])}
                  className="h-20 w-14 shrink-0 cursor-pointer rounded-sm border border-line object-cover"
                />
                <div className="flex min-w-0 flex-1 flex-col gap-1">
                  <div className="flex items-center gap-1">
                    <input
                      value={q.name}
                      onChange={(e) => updateQuickUpload(q.id, { name: e.target.value })}
                      placeholder="Label…"
                      className="inset h-6 min-w-0 flex-1 border px-1.5 text-[11.5px] font-medium text-ink"
                    />
                    <button type="button" onClick={() => removeQuickUpload(q.id)} title="Remove photo" className="px-1 text-dim hover:text-bad">×</button>
                  </div>
                  <DropSelect
                    value={q.body_tier}
                    onChange={(e) => updateQuickUpload(q.id, { body_tier: e.target.value as WaveBodyTier })}
                    className="inset h-6 border px-1.5 text-[10.5px]"
                  >
                    {WAVE_BODY_TIERS.map((t) => <option key={t.value} value={t.value}>{t.label}</option>)}
                  </DropSelect>
                  <div className="flex items-center gap-1.5">
                    <input
                      value={q.vibe}
                      onChange={(e) => updateQuickUpload(q.id, { vibe: e.target.value })}
                      placeholder="Optional room / vibe (e.g. gothic room)"
                      className="inset h-6 min-w-0 flex-1 border px-1.5 text-[10.5px] text-ink placeholder:text-dim"
                    />
                    <label className="flex shrink-0 cursor-pointer items-center gap-1 text-[10.5px] text-muted" title="Dominant / commanding attitude & low-angle smirk">
                      <input type="checkbox" checked={q.is_dom} onChange={(e) => updateQuickUpload(q.id, { is_dom: e.target.checked })} />
                      <span>Dom</span>
                    </label>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Saved Characters Picker */}
        <div className="mt-1 flex flex-wrap items-center justify-between gap-1">
          <span className="text-[11.5px] font-medium text-muted">Saved Characters ({selectedIds.length}/{chars.length})</span>
          {selectedIds.length > 0 && (
            <button type="button" onClick={() => setSelectedIds([])} className="text-[11px] text-muted hover:text-ink">Clear</button>
          )}
        </div>
        <div className="flex flex-wrap gap-1">
          {missingCosplayIds.length > 0 && (
            <button
              type="button"
              onClick={() => setSelectedIds(missingCosplayIds)}
              className="press tag-btn !h-6 !px-2 !text-[11px] !border-accent/60 text-accent"
              title="Select cosplay characters missing one or more sets from this wave"
            >
              Missing Cosplays ({missingCosplayIds.length})
            </button>
          )}
          {cosplays.length > 0 && (
            <button type="button" onClick={() => setSelectedIds(cosplays.map((c) => c.id))} className="press tag-btn !h-6 !px-2 !text-[11px]">
              All Cosplays ({cosplays.length})
            </button>
          )}
          {(() => {
            const benchSet = new Set(COSPLAY_BENCHMARK_NAMES.map((n) => n.toLowerCase()));
            const benchIds = chars
              .filter((c) => benchSet.has((c.site?.name || c.name || "").trim().toLowerCase()))
              .map((c) => c.id);
            return benchIds.length > 0 ? (
              <button
                type="button"
                onClick={() => setSelectedIds(benchIds)}
                className="press tag-btn !h-6 !px-2 !text-[11px] !border-purple-400/60 text-purple-300"
                title={`Select the 9-character Cosplay Leitmotif & Ethnicity benchmark: ${COSPLAY_BENCHMARK_NAMES.join(", ")}`}
              >
                9-Char Motif Bench ({benchIds.length})
              </button>
            ) : null;
          })()}
          {realistics.length > 0 && (
            <button type="button" onClick={() => setSelectedIds(realistics.map((c) => c.id))} className="press tag-btn !h-6 !px-2 !text-[11px]">
              Realistic ({realistics.length})
            </button>
          )}
          {animeChars.length > 0 && (
            <button
              type="button"
              onClick={() => setSelectedIds(animeChars.map((c) => c.id))}
              className="press tag-btn !h-6 !px-2 !text-[11px] !border-cyan/60 text-cyan"
              title={`Select all adult anime characters (${pureAnimeChars.length} pure anime OCs + ${animeChars.length - pureAnimeChars.length} anime cosplays)`}
            >
              All Anime ({animeChars.length})
            </button>
          )}
          {(() => {
            const benchSet = new Set(ANIME_BENCHMARK_NAMES.map((n) => n.toLowerCase()));
            const benchIds = chars
              .filter((c) => benchSet.has((c.site?.name || c.name || "").trim().toLowerCase()))
              .map((c) => c.id);
            return benchIds.length > 0 ? (
              <button
                type="button"
                onClick={() => setSelectedIds(benchIds)}
                className="press tag-btn !h-6 !px-2 !text-[11px] !border-cyan/60 text-cyan"
                title={`Select the 3-character Anime A/B benchmark: ${ANIME_BENCHMARK_NAMES.join(", ")}`}
              >
                Anime 3-Char A/B ({benchIds.length})
              </button>
            ) : null;
          })()}
          {missingIds.length > 0 && missingIds.length !== missingCosplayIds.length && (
            <button type="button" onClick={() => setSelectedIds(missingIds)} className="press tag-btn !h-6 !px-2 !text-[11px]">
              Missing Any ({missingIds.length})
            </button>
          )}
          {chars.length > 0 && (
            <button type="button" onClick={() => setSelectedIds(chars.map((c) => c.id))} className="press tag-btn !h-6 !px-2 !text-[11px]">
              All 21+ ({chars.length})
            </button>
          )}
        </div>
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Filter characters by name…"
          className="inset h-8 border px-2 text-[12px] text-ink placeholder:text-dim focus:border-accent focus:outline-none"
        />
        <div className="flex max-h-40 flex-wrap gap-1 overflow-y-auto rounded border border-line2 bg-black/20 p-1.5">
          {filteredChars.map((c) => {
            const on = selectedIds.includes(c.id);
            const cov = waveSetCoverage(c, shots);
            const disp = c.site?.name || c.name;
            const doneAll = cov.total > 0 && cov.have === cov.total;
            return (
              <button
                key={c.id}
                type="button"
                aria-pressed={on}
                onClick={() => toggleChar(c.id)}
                title={`${disp}${cov.total ? ` — has ${cov.have}/${cov.total} sets from this wave` : ""}`}
                className={cx("press tag-btn !h-7 !px-2 !text-[11.5px]", on && "on")}
              >
                <span>{disp}</span>
                {cov.total > 0 && (
                  <span className={cx("ml-1 font-mono text-[10px]", doneAll ? "text-good" : "opacity-60")}>
                    {cov.have}/{cov.total}
                  </span>
                )}
              </button>
            );
          })}
          {!filteredChars.length && <span className="p-1 text-[11.5px] text-dim">No matching adult characters with a front/cover photo.</span>}
        </div>
      </div>

      {/* Step 3: Wave Engine & Pipeline Options */}
      <div className="flex flex-col gap-2 border-t border-line pt-3">
        <span className="lbl">3. Wave Engine &amp; Pipeline</span>
        <Seg
          label="Generation engine"
          value={options.engine}
          onChange={(v) => setOptions({ engine: v as WaveEngine })}
          options={[
            { value: "auto", label: "Auto", title: "Auto-detects Anima for Anime Waves / anime characters, Krea 2 for Realistic & Cosplay Waves" },
            { value: "krea2", label: "Krea 2", title: "Photorealistic Krea 2 Turbo / FinePorn_V + BiRefNet cutout + SAM 3 face lock" },
            { value: "anima", label: "Anima 2B", title: "Anima 2B (Hoseki / JANIMA 2.9B) · Zero cutouts · 1.5× AnimeSharp hi-res · VRAM LoRA-grouped" },
            { value: "noob", label: "NoobAI", title: "NoobAI-XL / Illustrious + optional IP-Adapter Plus front-image lock + 1.5× AnimeSharp hi-res" },
          ]}
        />
        {isAnimeMode ? (
          <div className="flex flex-col gap-2 rounded border border-cyan/35 bg-cyan/[.05] p-2.5">
            <div className="flex flex-wrap items-center gap-1 font-mono text-[10px] text-cyan">
              <span className="rounded bg-cyan/15 px-1.5 py-0.5">ZERO CUTOUTS (0s)</span>
              <span className="rounded bg-cyan/15 px-1.5 py-0.5">BF16 + KITCHEN ATTN</span>
              <span className="rounded bg-cyan/15 px-1.5 py-0.5">VRAM LoRA-GROUPED</span>
              <span className="rounded bg-cyan/15 px-1.5 py-0.5">
                {options.anime_speed_tier === "full_turbo"
                  ? "~1.6s/SHOT · 6+3 TURBO"
                  : options.anime_speed_tier === "hybrid_turbo"
                    ? "~2.8s/SHOT · HYBRID TURBO"
                    : options.anime_speed_tier === "fast"
                      ? "~4.0s/SHOT · EASYCACHE"
                      : "8.6s/SHOT · 1248×1824"}
              </span>
              {(env?.workers_per_gpu ?? 1) > 1 && (
                <span className="rounded bg-good/20 px-1.5 py-0.5 text-good">{env?.workers_per_gpu}× WORKERS/GPU</span>
              )}
            </div>
            <label className="flex items-center justify-between gap-2 text-[12px] text-muted">
              <span>Checkpoint</span>
              <DropSelect
                value={options.anime_checkpoint ?? "auto"}
                onChange={(e) => setOptions({ anime_checkpoint: e.target.value as AnimeCheckpointPref })}
                className="inset h-7 w-40 border px-1.5 text-[11.5px]"
              >
                <option value="auto">Auto (Hoseki → JANIMA)</option>
                <option value="hoseki">Hoseki LustrousMix (8.6s)</option>
                <option value="janima">JANIMA 2.9B (12.5s)</option>
                <option value="unholy">Unholy Desire Mix</option>
                <option value="base">Anima Base v1.0</option>
              </DropSelect>
            </label>
            <label className="flex items-center justify-between gap-2 text-[12px] text-ink">
              <span>Speed Tier</span>
              <DropSelect
                value={options.anime_speed_tier ?? "quality"}
                onChange={(e) => {
                  const nextTier = e.target.value as AnimeSpeedTier;
                  setOptions({
                    anime_speed_tier: nextTier,
                    anime_easycache: nextTier === "fast" || nextTier === "hybrid_turbo",
                  });
                }}
                className="inset h-7 w-44 border px-1.5 text-[11.5px]"
              >
                <option value="quality">Quality · BF16 20+8 (8.6s)</option>
                <option value="fast">Tier 1 · Fast (EasyCache + 5st · ~4s)</option>
                <option value="hybrid_turbo">Tier 2 · Hybrid Turbo P2 (~2.8s)</option>
                <option value="full_turbo">Tier 3 · Full 6+3 Turbo (~1.6s)</option>
              </DropSelect>
            </label>
            <label className="flex items-center justify-between gap-2 text-[12px] text-muted">
              <span>Sampler</span>
              <DropSelect
                value={options.anime_sampler ?? "er_sde"}
                onChange={(e) => setOptions({ anime_sampler: e.target.value as "euler_a" | "er_sde" })}
                className="inset h-7 w-40 border px-1.5 text-[11.5px]"
              >
                <option value="er_sde">ER-SDE · Simple (Anima Verified)</option>
                <option value="euler_a">Euler a · Karras (SDXL / NoobAI)</option>
              </DropSelect>
            </label>
            <label
              className={cx("flex cursor-pointer items-start gap-2 text-[12px]", options.anime_speed_tier === "full_turbo" ? "text-dim opacity-60" : "text-ink")}
              title={env?.has_easycache === false ? "ComfyUI EasyCache node not installed on this rental" : "Reuses redundant mid-step residuals in Pass 1 (+1.4–1.8× faster, lossless, auto-heals on error)"}
            >
              <input
                type="checkbox"
                className="mt-0.5"
                disabled={options.anime_speed_tier === "full_turbo"}
                checked={options.anime_speed_tier !== "full_turbo" && !!options.anime_easycache}
                onChange={(e) => setOptions({ anime_easycache: e.target.checked })}
              />
              <span>
                <b>EasyCache</b>{" "}
                <span className="text-dim">
                  (reuse redundant steps · +1.4–1.8×{env?.has_easycache === false ? " · unavailable here" : options.anime_speed_tier === "full_turbo" ? " · N/A on 6st turbo" : " · auto-heals"})
                </span>
              </span>
            </label>
            <label className="flex cursor-pointer items-start gap-2 text-[12px] text-ink">
              <input type="checkbox" className="mt-0.5" checked={options.anime_hires !== false} onChange={(e) => setOptions({ anime_hires: e.target.checked })} />
              <span>
                <b>Pass 2 · 1.5× Neural Hi-Res Fix</b>{" "}
                <span className="text-dim">
                  (1248×1824 ·{" "}
                  {options.anime_speed_tier === "hybrid_turbo" || options.anime_speed_tier === "full_turbo"
                    ? "3st CFG=1 Turbo, den 0.32"
                    : options.anime_speed_tier === "fast"
                      ? "5st anime_6B, den 0.30"
                      : "8st anime_6B, den 0.36"}
                  )
                </span>
              </span>
            </label>
            <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
              <input type="checkbox" className="mt-0.5" checked={options.anime_use_char_loras !== false} onChange={(e) => setOptions({ anime_use_char_loras: e.target.checked })} />
              <span>Apply each character&apos;s saved Anime LoRA stack <span className="text-dim">(uncheck for clean Hoseki Tag-DNA)</span></span>
            </label>
            <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
              <input type="checkbox" className="mt-0.5" checked={!!options.anime_face_detail} onChange={(e) => setOptions({ anime_face_detail: e.target.checked })} />
              <span><b>Conditional Face Detail (&lt;180px)</b> <span className="text-dim">(opt-in for wide full-body shots; 1248×1824 faces already 200px+ sharp)</span></span>
            </label>
            <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
              <input type="checkbox" className="mt-0.5" checked={!!options.anime_torch_compile} onChange={(e) => setOptions({ anime_torch_compile: e.target.checked })} />
              <span><b>torch.compile</b> <span className="text-dim">(opt-in; ~2.5m warmup on dual-res hi-res)</span></span>
            </label>
            {options.engine === "noob" && (
              <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
                <input type="checkbox" className="mt-0.5" checked={options.noob_ipadapter !== false} onChange={(e) => setOptions({ noob_ipadapter: e.target.checked })} />
                <span><b>NoobAI IP-Adapter Plus</b> <span className="text-dim">(copies front reference image face/style)</span></span>
              </label>
            )}
            <p className="text-[10.5px] leading-snug text-dim">
              {(env?.workers_per_gpu ?? 1) > 1
                ? <span className="text-good">Active: {env?.workers_per_gpu}× workers/GPU ({env?.cards ?? 1} GPU × {env?.workers_per_gpu} = {env?.gpus} parallel ComfyUI workers).</span>
                : <>Tip: Pass <code>WORKERS_PER_GPU=2</code> in Vast.ai env on 32 GB+ 5090 Anime rentals for ~1.5× extra batch throughput.</>}
            </p>
          </div>
        ) : (
          <>
            <Seg
              label="Nude vs Clothed reference"
              value={options.ref_mode}
              onChange={(v) => setOptions({ ref_mode: v as WaveRefMode })}
              options={[
                { value: "auto", label: "Auto / shot", title: "Exact Cosplay Wave behavior: clothed cutout for sfw_keep shots, bare-skin nude cutout for nude/lingerie/outfit-swap shots" },
                { value: "nude", label: "Force Nude", title: "Always extract and feed the bare-skin nude cutout on every shot (zero outfit bleed)" },
                { value: "clothed", label: "Force Clothed", title: "Always feed the clothed cutout (keeps her exact uploaded/reference outfit on every shot)" },
              ]}
            />
            <p className="-mt-1 text-[11px] leading-snug text-dim">
              {options.ref_mode === "auto"
                ? "Auto switches per shot (same as Cosplay waves): keeps her outfit on sfw_keep shots, uses her extracted bare-skin nude cutout for lingerie/swaps/explicit shots."
                : options.ref_mode === "nude"
                  ? "Every shot builds from her extracted bare-skin nude cutout (0% original shirt bleed on outfit swaps & explicit shots)."
                  : "Every shot keeps her exact outfit from the uploaded/reference photo (skips building a nude cutout)."}
            </p>
            <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
              <input type="checkbox" className="mt-0.5" checked={options.use_body_dna} onChange={(e) => setOptions({ use_body_dna: e.target.checked })} />
              <span><b>5-Tier Body DNA + PAWGK2.2</b> (rear-only, world room &amp; matched lingerie palette)</span>
            </label>
            <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
              <input type="checkbox" className="mt-0.5" checked={options.reuse_cutouts} onChange={(e) => setOptions({ reuse_cutouts: e.target.checked })} />
              <span>Reuse cached cutouts in <code>studio/_work</code> (much faster)</span>
            </label>
            <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
              <input type="checkbox" className="mt-0.5" checked={options.neutral_cutout} onChange={(e) => setOptions({ neutral_cutout: e.target.checked })} />
              <span>Neutral hands-down cutout (stops repeated poses/weapons)</span>
            </label>
            <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
              <input type="checkbox" className="mt-0.5" checked={options.body_polish} onChange={(e) => setOptions({ body_polish: e.target.checked })} />
              <span>Pass 2 · 1.4× Lanczos pixel polish (4 steps, 1160×1696)</span>
            </label>
            <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
              <input type="checkbox" className="mt-0.5" checked={options.face_lock} onChange={(e) => setOptions({ face_lock: e.target.checked })} />
              <span>Pass 3 · SAM 3 768px Gen-0 Face Lock <span className="text-dim">(6 steps · 1.9× faster, 1:1 lossless)</span></span>
            </label>
            <div className="flex items-center justify-between gap-2 rounded border border-line2 bg-black/20 px-2 py-1.5 text-[11.5px] text-muted">
              <span>
                <b>CivitAI <code>krea ref</code> Poses:</b>{" "}
                <span className="text-ink font-mono">{env?.pose_pools?.total ?? 50}</span>{" "}
                <span className="text-dim">(auto-rotated, zero repeats)</span>
              </span>
              <button
                type="button"
                onClick={() => {
                  void syncKreaRefPoses()
                    .then((res) => {
                      useWaveLauncher.setState((s) => (s.env ? { env: { ...s.env, pose_pools: res.pose_pools } } : {}));
                      toast(`Synced krea ref poses (+${res.added} new · ${res.pose_pools.total} total across ${res.scanned} refs)`, "good", "batch");
                    })
                    .catch((err) => toast((err as Error).message, "bad", "batch"));
                }}
                className="press tag-btn !h-6 !px-2 !text-[11px] !border-accent/50 text-accent"
                title="Fetch newly bookmarked poses from your CivitAI krea ref collection (id=18193631) into the rotating pose pools"
              >
                Sync krea ref
              </button>
            </div>
            <label className="flex cursor-pointer items-start gap-2 rounded border border-good/35 bg-good/[.06] p-2 text-[12px] text-ink">
              <input type="checkbox" className="mt-0.5" checked={options.stage_batch} onChange={(e) => setOptions({ stage_batch: e.target.checked })} />
              <span>
                <b>Stage-Batched VRAM + WS + Pre-queue 2×</b> <span className="text-dim">(~2–2.5× faster, exact same pixels — groups UNETs &amp; SAM 3 per rolling chunk)</span>
              </span>
            </label>
            <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted" title={env?.has_torch_compile === false ? "TorchCompileModel node not installed on this rental" : "Compiles Krea 2 UNET once (~20s warmup) for +15-30% faster sampling on 20+ shots (auto-disables cleanly if unsupported)"}>
              <input type="checkbox" className="mt-0.5" checked={options.torch_compile} onChange={(e) => setOptions({ torch_compile: e.target.checked })} />
              <span>
                <b>torch.compile</b> <span className="text-dim">(+15–30% on 20+ shots · ~20s warmup{env?.has_torch_compile === false ? " · unavailable here" : ""})</span>
              </span>
            </label>
            <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted" title="Non-destructive 8-step ethnic face re-cast on [REF] (e.g. Ade -> East Asian, Tiva -> Japanese) before cutouts — never overwrites saved character [REF]">
              <input type="checkbox" className="mt-0.5" checked={!!options.recast_ethnicity} onChange={(e) => setOptions({ recast_ethnicity: e.target.checked })} />
              <span>
                <b>Ethnic Re-cast [REF]</b> <span className="text-dim">(benchmark: Ade → East Asian, Tiva → Japanese)</span>
              </span>
            </label>
          </>
        )}
        <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
          <input type="checkbox" className="mt-0.5" checked={options.replace_existing} onChange={(e) => setOptions({ replace_existing: e.target.checked })} />
          <span>Replace older local sets with the same <code>set_key</code></span>
        </label>
        <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
          <input type="checkbox" className="mt-0.5" checked={options.skip_existing_sets} onChange={(e) => setOptions({ skip_existing_sets: e.target.checked })} />
          <span>Skip characters that already have all sets in this wave</span>
        </label>
        <label className="flex cursor-pointer items-start gap-2 rounded border border-line bg-black/20 p-2 text-[12px] text-ink">
          <input type="checkbox" className="mt-0.5" checked={options.auto_push} onChange={(e) => setOptions({ auto_push: e.target.checked })} />
          <span>
            <b>Auto-push finished sets to UrGF</b> <span className="text-dim">(<code>sets_only</code> — leave off to inspect locally first)</span>
          </span>
        </label>
        <label className="flex cursor-pointer items-start gap-2 rounded border border-amber-400/35 bg-amber-400/[.06] p-2 text-[12px] text-ink">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={qaQueue?.auto_run_after_waves ?? true}
            onChange={(e) => {
              void patchQaQueue({ auto_run_after_waves: e.target.checked })
                .then(() => refreshQaQueue())
                .catch((err) => toast((err as Error).message, "bad", "batch"));
            }}
          />
          <span className="flex-1">
            <b>Auto-run "To Be Fixed" after Waves</b>{" "}
            <span className="text-dim">
              ({qaQueue?.counts.queued ?? 0} queued · {qaQueue?.counts.sample_ready ?? 0} samples)
            </span>
            <button
              type="button"
              onClick={(e) => { e.preventDefault(); setEditorTab("qa_queue"); }}
              className="ml-1.5 text-[11px] font-semibold text-accent hover:underline"
            >
              Open queue →
            </button>
          </span>
        </label>
        <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
          <input type="checkbox" className="mt-0.5" checked={options.drive_backup} onChange={(e) => setOptions({ drive_backup: e.target.checked })} />
          <span>Auto Google Drive backup every 15 chars &amp; at end</span>
        </label>
        <label className="mt-1 flex items-center justify-between gap-2 text-[12px] text-muted">
          <span>Parallel GPUs</span>
          <DropSelect
            value={options.gpus}
            onChange={(e) => setOptions({ gpus: Number(e.target.value) })}
            className="inset h-8 w-28 border px-2 text-[12px]"
          >
            <option value={0}>Auto ({env?.gpus ?? "?"})</option>
            {[1, 2, 4, 6, 8].map((n) => <option key={n} value={n}>{n} GPU{n === 1 ? "" : "s"}</option>)}
          </DropSelect>
        </label>
      </div>

      {/* Rental Model Readiness */}
      {env && (
        <div className="flex flex-col gap-1 border-t border-line pt-3">
          <span className="micro text-dim">
            RENTAL MODELS · {(env.workers_per_gpu ?? 1) > 1 ? `${env.cards ?? 1} GPU × ${env.workers_per_gpu}/GPU (${env.gpus} WORKERS)` : `${env.gpus} GPU${env.gpus === 1 ? "" : "S"}`}
          </span>
          <div className="flex flex-wrap gap-1 font-mono text-[10px]">
            {([
              ["FinePorn", env.models.fineporn],
              ["SAM 3", env.has_sam3],
              ["EasyCache", !!env.has_easycache],
              ["Compile", !!env.has_torch_compile],
              ["PAWG2.2", env.models.pawg22],
              ["Cowgirl", env.models.cowgirl],
              ["Cum", env.models.cum],
              ["Snofs", env.models.snofs],
              ["Hoseki", !!env.models.hoseki],
              ["JANIMA", !!env.models.janima],
              ["Turbo v3", !!env.models.anime_turbo],
              ["Anima", !!env.models.anima_base],
              ["NoobAI", !!env.models.noob],
              ["anime_6B", !!env.models.anime_upscaler],
            ] as const).map(([label, ok]) => (
              <span key={label} className={cx("rounded border px-1.5 py-0.5", ok ? "border-good/40 bg-good/10 text-good" : "border-line text-dim")}>
                {ok ? "✓" : "–"} {label}
              </span>
            ))}
          </div>
        </div>
      )}

      {/* Recent Runs Switcher */}
      {env && env.runs.length > 0 && (
        <div className="flex flex-col gap-1 border-t border-line pt-3">
          <span className="micro text-dim">RECENT SERVER WAVES</span>
          {env.runs.slice(0, 4).map((r) => (
            <button
              key={r.id}
              type="button"
              onClick={() => void useWaveLauncher.getState().pollRun(r.id)}
              className={cx(
                "press flex items-center justify-between gap-2 border px-2 py-1.5 text-left text-[11.5px]",
                activeRun?.id === r.id ? "border-accent bg-accent/10 text-ink" : "border-line bg-raised text-muted hover:text-ink",
              )}
            >
              <span className="truncate">{r.wave_name}</span>
              <span className={cx("shrink-0 font-mono text-[10px] uppercase", r.status === "done" ? "text-good" : r.status === "running" ? "text-accent" : r.status === "error" ? "text-bad" : "text-dim")}>
                {r.done_chars}/{r.total_chars} · {r.status}
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ Wide Main Canvas Workspace
export function WaveWorkspace() {
  const chars = useCharacters(useShallow((s) => s.list.filter((c) => isAdult(c) && !!masterPackRef(c))));
  const toast = useJobs((s) => s.toast);
  const {
    waveId, waveName, globalPrefix, globalSuffix, bulkDefault, shots, bulkText, selectedIds, quickUploads, options, editorTab, qaQueue, activeRun,
    setBulkText, setShots, setBulkDefault, setGlobalPrefix, setGlobalSuffix, setWaveName, setEditorTab, refreshQaQueue, setActiveRun, launch, clearMonitor,
  } = useWaveLauncher();

  const textRef = useRef<HTMLTextAreaElement>(null);
  const qaImportRef = useRef<HTMLInputElement>(null);
  const [findStr, setFindStr] = useState("");
  const [replaceStr, setReplaceStr] = useState("");
  const [previewCharId, setPreviewCharId] = useState("");
  const [showLog, setShowLog] = useState(false);
  const [qaBusy, setQaBusy] = useState(false);

  const enabledShots = useMemo(() => shots.filter((s) => s.enabled && s.prompt.trim()), [shots]);
  const issues = useMemo(() => lintWaveShots(shots, globalPrefix, globalSuffix), [shots, globalPrefix, globalSuffix]);
  const findCount = useMemo(() => {
    if (!findStr) return 0;
    try {
      const esc = findStr.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      return (bulkText.match(new RegExp(esc, "gi")) || []).length;
    } catch { return 0; }
  }, [bulkText, findStr]);

  const insertToken = (tok: string) => {
    const el = textRef.current;
    if (!el) {
      setBulkText(`${bulkText}${bulkText.endsWith(" ") || !bulkText ? "" : " "}${tok}`);
      return;
    }
    const a = el.selectionStart ?? bulkText.length;
    const b = el.selectionEnd ?? bulkText.length;
    const next = bulkText.slice(0, a) + tok + bulkText.slice(b);
    setBulkText(next);
    requestAnimationFrame(() => {
      el.focus();
      el.setSelectionRange(a + tok.length, a + tok.length);
    });
  };

  const handleReplaceAll = () => {
    if (!findStr) return;
    const esc = findStr.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const next = bulkText.replace(new RegExp(esc, "gi"), replaceStr);
    const n = findCount;
    setBulkText(next);
    toast(`Replaced ${n} occurrence${n === 1 ? "" : "s"} of "${findStr}" with "${replaceStr}".`, "good", "batch");
  };

  const handleFixBull = () => {
    setBulkText(fixBullWordsInText(bulkText));
    if (globalPrefix) setGlobalPrefix(fixBullWordsInText(globalPrefix));
    if (globalSuffix) setGlobalSuffix(fixBullWordsInText(globalSuffix));
    toast('Replaced all "bull" wording with explicit human man wording — zero animal leaks!', "good", "batch");
  };

  const handleResetPreset = () => {
    const base = BUILTIN_WAVES.find((w) => w.id === waveId);
    if (!base) return;
    useWaveLauncher.getState().selectPreset(base);
    toast(`Reset "${base.badge}" prompts back to verified defaults.`, "info", "batch");
  };

  // Grouping for Shot Cards view
  const grouped = useMemo(() => {
    const map = new Map<string, { setKey: string; setTitle: string; tier: WaveTier; setRating: WaveRating; indices: number[] }>();
    shots.forEach((s, idx) => {
      let g = map.get(s.setKey);
      if (!g) {
        g = { setKey: s.setKey, setTitle: s.setTitle, tier: s.tier, setRating: s.setRating, indices: [] };
        map.set(s.setKey, g);
      }
      g.indices.push(idx);
    });
    return [...map.values()];
  }, [shots]);

  const updateShot = (idx: number, patch: Partial<WaveShotSpec>) => {
    setShots(shots.map((s, i) => (i === idx ? { ...s, ...patch } : s)));
  };
  const duplicateShot = (idx: number) => {
    const src = shots[idx];
    const copy: WaveShotSpec = { ...src, id: `ws_${Date.now().toString(36)}_d`, ftag: `${src.ftag}_2`, tags: [...src.tags] };
    const next = [...shots];
    next.splice(idx + 1, 0, copy);
    setShots(next);
  };
  const deleteShot = (idx: number) => {
    setShots(shots.filter((_, i) => i !== idx));
  };
  const addShotToSet = (setKey: string, setTitle: string, tier: WaveTier, setRating: WaveRating) => {
    const n = shots.filter((s) => s.setKey === setKey).length + 1;
    setShots([
      ...shots,
      {
        id: `ws_${Date.now().toString(36)}_add`,
        enabled: true,
        setKey,
        setTitle,
        tier,
        setRating,
        rating: setRating,
        ftag: `${setKey.replace(/^v9-/, "")}_${n}`,
        shotRole: "explicit_solo_peak",
        tags: [],
        mode: setRating === "explicit" ? "nude" : setRating === "suggestive" ? "lingerie" : "sfw_swap",
        recipe: "auto",
        isRear: false,
        prompt: "Candid modern iPhone photo in {room}: ",
      },
    ]);
  };

  const previewTargets = useMemo(() => {
    const out: Array<{ key: string; label: string; char: Character; tierOverride?: WaveBodyTier; quickOpts?: { vibe?: string; isDom?: boolean } }> = [];
    for (const q of quickUploads) {
      out.push({
        key: `q:${q.id}`,
        label: `Upload: ${q.name}`,
        char: quickUploadAsChar(q),
        tierOverride: q.body_tier,
        quickOpts: { vibe: q.vibe, isDom: q.is_dom },
      });
    }
    for (const c of chars) {
      out.push({ key: `c:${c.id}`, label: c.site?.name || c.name, char: c });
    }
    return out;
  }, [quickUploads, chars]);

  const previewTarget = useMemo(() => {
    if (previewCharId) {
      const hit = previewTargets.find((t) => t.key === previewCharId);
      if (hit) return hit;
    }
    if (quickUploads.length) return previewTargets[0] ?? null;
    if (selectedIds.length) {
      const hit = previewTargets.find((t) => t.key === `c:${selectedIds[0]}`);
      if (hit) return hit;
    }
    return previewTargets[0] ?? null;
  }, [previewTargets, previewCharId, quickUploads.length, selectedIds]);

  const triggerDriveBackup = async () => {
    try {
      const r = await fetch("/studio-api/proton?force=1", { method: "POST" });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `HTTP ${r.status}`);
      toast("Forced Google Drive backup started!", "good", "batch");
    } catch (e) {
      toast((e as Error).message, "bad", "batch");
    }
  };

  return (
    <div className="flex flex-col gap-3">
      {/* Live Wave Execution Monitor */}
      {activeRun && (
        <WaveMonitorCard
          run={activeRun}
          showLog={showLog}
          onToggleLog={() => setShowLog((v) => !v)}
          onRetryFailed={() => {
            const bad = activeRun.chars.filter((c) => c.status === "error" || c.status === "cancelled");
            const retryCharIds = bad.filter((c) => !c.is_quick).map((c) => c.id);
            const retryQuick: QuickWaveUpload[] = bad
              .filter((c) => c.is_quick && c.image)
              .map((c) => ({
                id: c.id,
                name: c.name,
                image: c.image!,
                previewUrl: viewUrl({ filename: c.image!, subfolder: "", type: "input" }),
                vibe: c.vibe ?? "",
                body_tier: c.body_tier ?? "image_faithful",
                is_dom: !!c.is_dom,
              }));
            if (retryCharIds.length || retryQuick.length) void launch({ charIds: retryCharIds, quickUploads: retryQuick });
          }}
          onDriveBackup={() => void triggerDriveBackup()}
          onClose={clearMonitor}
        />
      )}

      {/* Wave Name + Global Bulk Instructions */}
      <div className="card flex flex-col gap-2.5 border border-line p-3.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="micro text-accent">BULK INSTRUCTIONS &amp; MODIFIERS</span>
          <input
            value={waveName}
            onChange={(e) => setWaveName(e.target.value)}
            aria-label="Wave run name"
            className="inset ml-auto h-8 w-72 max-w-full border px-2.5 text-[12.5px] font-medium text-ink focus:border-accent focus:outline-none"
            placeholder="Wave name…"
          />
        </div>
        <div className="grid gap-2.5 md:grid-cols-2">
          <label className="flex flex-col gap-1">
            <span className="text-[11.5px] text-muted">Global Append Instruction <span className="text-dim">(added to EVERY shot in this wave)</span></span>
            <input
              value={globalSuffix}
              onChange={(e) => setGlobalSuffix(e.target.value)}
              placeholder="e.g. wearing sheer fishnet stockings, dimly lit red lamp glow, still in cosplay outfit…"
              className="inset h-9 border px-2.5 text-[12.5px] text-ink placeholder:text-dim focus:border-accent focus:outline-none"
            />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-[11.5px] text-muted">Global Camera / Style Prefix <span className="text-dim">(blank = modern iPhone 15 default)</span></span>
            <input
              value={globalPrefix}
              onChange={(e) => setGlobalPrefix(e.target.value)}
              placeholder="Default: Crisp authentic candid modern iPhone 15 photograph filling the frame edge to edge"
              className="inset h-9 border px-2.5 text-[12.5px] text-ink placeholder:text-dim focus:border-accent focus:outline-none"
            />
          </label>
        </div>
      </div>

      {/* Live Lint / Gotcha Alerts */}
      {issues.length > 0 && (
        <div className="flex flex-col gap-1.5">
          {issues.map((iss) => (
            <div
              key={iss.code}
              className={cx(
                "flex flex-wrap items-center gap-2 border px-3 py-2 text-[12px]",
                iss.severity === "error" ? "border-bad/60 bg-bad/10 text-bad" : "border-amber-400/50 bg-amber-400/10 text-amber-200",
              )}
            >
              <span className="flex-1">{iss.message}</span>
              {iss.code === "animal_bull" && (
                <button
                  type="button"
                  onClick={handleFixBull}
                  className="press rounded bg-amber-400 px-2.5 py-1 text-[11.5px] font-semibold text-black hover:bg-amber-300"
                >
                  Fix all "bull" → human man
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      {/* Main 4-Tab Bulk Prompt Editor + QA Fix Queue */}
      <div className="card flex flex-col gap-3 border border-line p-3.5">
        <div className="flex flex-wrap items-center gap-2 border-b border-line pb-2.5">
          {([
            ["bulk", `Bulk Text (Paste / Edit All)`],
            ["cards", `Shot Cards (${enabledShots.length}/${shots.length})`],
            ["preview", "Preview Resolved Prompts"],
            ["qa_queue", `To Be Fixed on Queue (${qaQueue?.counts.queued ?? 0}${qaQueue?.counts.sample_ready ? ` · ${qaQueue.counts.sample_ready} samples` : ""})`],
          ] as const).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => {
                setEditorTab(id);
                if (id === "qa_queue") void refreshQaQueue();
              }}
              className={cx(
                "press h-8 rounded px-3 text-[12.5px] font-medium",
                editorTab === id
                  ? "bg-accent text-accentink font-semibold"
                  : id === "qa_queue" && (qaQueue?.counts.queued ?? 0) > 0
                    ? "border border-amber-400/50 bg-amber-400/10 text-amber-200 hover:bg-amber-400/20"
                    : "bg-raised2 text-muted hover:text-ink",
              )}
            >
              {label}
            </button>
          ))}
          <div className="ml-auto flex flex-wrap items-center gap-1.5">
            {BUILTIN_WAVES.some((w) => w.id === waveId) && (
              <button type="button" onClick={handleResetPreset} className="press tag-btn !h-7 !px-2.5 !text-[11.5px]">
                Reset defaults
              </button>
            )}
            <button
              type="button"
              onClick={() => { setBulkText(""); toast("Cleared prompt box — paste any prompts (1 per line) to build a custom wave.", "info", "batch"); }}
              className="press tag-btn !h-7 !px-2.5 !text-[11.5px] text-muted hover:text-bad"
            >
              Clear all
            </button>
          </div>
        </div>

        {/* TAB 1: BULK TEXT */}
        {editorTab === "bulk" && (
          <div className="flex flex-col gap-2.5">
            {/* Quick Default Set Bar for plain-line pasting */}
            <div className="grid gap-2 rounded border border-line2 bg-black/25 p-2.5 text-[11.5px] sm:grid-cols-6">
              <label className="flex flex-col gap-0.5 sm:col-span-2">
                <span className="text-[10.5px] text-dim">Default Set Key (for plain lines)</span>
                <input
                  value={bulkDefault.setKey}
                  onChange={(e) => setBulkDefault({ setKey: e.target.value })}
                  className="inset h-7 border px-2 font-mono text-[11.5px] text-ink"
                />
              </label>
              <label className="flex flex-col gap-0.5 sm:col-span-2">
                <span className="text-[10.5px] text-dim">Default Set Title</span>
                <input
                  value={bulkDefault.setTitle}
                  onChange={(e) => setBulkDefault({ setTitle: e.target.value })}
                  className="inset h-7 border px-2 text-[11.5px] text-ink"
                />
              </label>
              <label className="flex flex-col gap-0.5">
                <span className="text-[10.5px] text-dim">Default Mode</span>
                <DropSelect value={bulkDefault.mode} onChange={(e) => setBulkDefault({ mode: e.target.value as WaveMode })} className="inset h-7 border px-1.5 text-[11.5px]">
                  {WAVE_MODES.map((m) => <option key={m.value} value={m.value}>{m.value}</option>)}
                </DropSelect>
              </label>
              <label className="flex flex-col gap-0.5">
                <span className="text-[10.5px] text-dim">Default Rating</span>
                <DropSelect value={bulkDefault.rating} onChange={(e) => setBulkDefault({ rating: e.target.value as WaveRating })} className="inset h-7 border px-1.5 text-[11.5px]">
                  <option value="explicit">explicit</option>
                  <option value="suggestive">suggestive</option>
                  <option value="sfw">sfw</option>
                </DropSelect>
              </label>
            </div>

            {/* Smart Placeholder Chips + Inline Find & Replace */}
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] text-dim">Insert token:</span>
              {WAVE_PLACEHOLDERS.map((p) => (
                <button
                  key={p.token}
                  type="button"
                  title={p.hint}
                  onClick={() => insertToken(p.token)}
                  className="press rounded border border-line bg-raised2 px-2 py-0.5 font-mono text-[11px] text-accent hover:border-accent"
                >
                  {p.label}
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-1.5 rounded border border-line2 bg-black/20 px-2.5 py-1.5">
              <span className="text-[11px] text-dim">Bulk Find &amp; Replace:</span>
              <input
                value={findStr}
                onChange={(e) => setFindStr(e.target.value)}
                placeholder="Find word…"
                className="inset h-7 w-36 border px-2 text-[11.5px] text-ink placeholder:text-dim"
              />
              <span className="text-dim">→</span>
              <input
                value={replaceStr}
                onChange={(e) => setReplaceStr(e.target.value)}
                placeholder="Replace with…"
                className="inset h-7 w-40 border px-2 text-[11.5px] text-ink placeholder:text-dim"
              />
              <button
                type="button"
                disabled={!findStr || findCount === 0}
                onClick={handleReplaceAll}
                className="press tag-btn !h-7 !px-2.5 !text-[11.5px] disabled:opacity-40"
              >
                Replace all {findStr ? `(${findCount})` : ""}
              </button>
              <span className="ml-auto font-mono text-[11px] text-dim">
                {enabledShots.length} active shot{enabledShots.length === 1 ? "" : "s"} · {grouped.length} set{grouped.length === 1 ? "" : "s"}
              </span>
            </div>

            <textarea
              ref={textRef}
              value={bulkText}
              onChange={(e) => setBulkText(e.target.value)}
              rows={18}
              spellCheck={false}
              placeholder={"Paste or type one prompt per line (no special format needed!):\nCandid bedroom photo in {room}: sitting on her bed wearing {lingerie}...\n\nOr group into multiple sets with # headers:\n# v9-my_set | My Custom Set | premium | explicit | nude\n[shot_01 | nude | combo_c | tags=pov] Your prompt here..."}
              className="inset w-full resize-y border border-line2 p-3 font-mono text-[12px] leading-relaxed text-ink placeholder:text-dim focus:border-accent focus:outline-none"
            />
            <p className="text-[11.5px] leading-relaxed text-dim">
              <b>How bulk typing works:</b> Type or paste plain prompts (one per line) and they run automatically under the Default Set above. Use <code># set_key | Set Title | free/premium | sfw/suggestive/explicit | mode</code> to split into multiple sets, put <code>//</code> in front of a line to skip a shot without deleting it, and use <code>{"{room}"}</code> / <code>{"{lingerie}"}</code> / <code>{"{attitude}"}</code> so every character gets her own world &amp; palette.
            </p>
          </div>
        )}

        {/* TAB 2: SHOT CARDS */}
        {editorTab === "cards" && (
          <div className="flex flex-col gap-3">
            {grouped.map((g) => (
              <div key={g.setKey} className="flex flex-col gap-2 rounded border border-line bg-black/20 p-2.5">
                <div className="flex flex-wrap items-center gap-2 border-b border-line2 pb-2">
                  <span className="rounded bg-raised2 px-2 py-0.5 font-mono text-[11px] text-accent">{g.setKey}</span>
                  <b className="text-[13px] text-ink">{g.setTitle}</b>
                  <span className="text-[11px] text-dim">{g.tier} · {g.setRating} · {g.indices.filter((i) => shots[i]?.enabled).length}/{g.indices.length} enabled</span>
                  <button
                    type="button"
                    onClick={() => addShotToSet(g.setKey, g.setTitle, g.tier, g.setRating)}
                    className="press ml-auto tag-btn !h-7 !px-2 !text-[11px]"
                  >
                    + Add shot
                  </button>
                </div>
                {g.indices.map((idx) => {
                  const sh = shots[idx];
                  if (!sh) return null;
                  return (
                    <div key={sh.id} className={cx("flex flex-col gap-1.5 rounded border p-2", sh.enabled ? "border-line2 bg-raised" : "border-line2/50 bg-raised/40 opacity-55")}>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <input type="checkbox" checked={sh.enabled} onChange={(e) => updateShot(idx, { enabled: e.target.checked })} title="Include this shot" />
                        <input
                          value={sh.ftag}
                          onChange={(e) => updateShot(idx, { ftag: e.target.value })}
                          className="inset h-7 w-44 border px-2 font-mono text-[11px] text-ink"
                          title="Filename tag"
                        />
                        <DropSelect value={sh.mode} onChange={(e) => updateShot(idx, { mode: e.target.value as WaveMode })} className="inset h-7 border px-1.5 text-[11px]">
                          {WAVE_MODES.map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}
                        </DropSelect>
                        <DropSelect value={sh.recipe} onChange={(e) => updateShot(idx, { recipe: e.target.value as WaveRecipe })} className="inset h-7 border px-1.5 text-[11px]">
                          {WAVE_RECIPES.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
                        </DropSelect>
                        <DropSelect value={sh.rating} onChange={(e) => updateShot(idx, { rating: e.target.value as WaveRating })} className="inset h-7 border px-1.5 text-[11px]">
                          <option value="sfw">sfw</option>
                          <option value="suggestive">suggestive</option>
                          <option value="explicit">explicit</option>
                        </DropSelect>
                        <label className="flex cursor-pointer items-center gap-1 text-[11px] text-muted" title="Load PAWGK2.2 rear glute LoRA (ONLY on rear/doggy poses!)">
                          <input type="checkbox" checked={!!sh.isRear} onChange={(e) => updateShot(idx, { isRear: e.target.checked })} />
                          <span>Rear PAWG</span>
                        </label>
                        <input
                          value={sh.tags.join(", ")}
                          onChange={(e) => updateShot(idx, { tags: e.target.value.split(",").map((x) => x.trim()).filter(Boolean) })}
                          placeholder="tags (e.g. pov, bbc)"
                          className="inset h-7 min-w-28 flex-1 border px-2 font-mono text-[11px] text-muted"
                        />
                        <button type="button" onClick={() => duplicateShot(idx)} title="Duplicate shot" className="press tag-btn !h-7 !px-2 !text-[11px]">Copy</button>
                        <button type="button" onClick={() => deleteShot(idx)} title="Remove shot" className="press tag-btn !h-7 !px-2 !text-[11px] text-bad">×</button>
                      </div>
                      <textarea
                        value={sh.prompt}
                        onChange={(e) => updateShot(idx, { prompt: e.target.value })}
                        rows={2}
                        className="inset w-full resize-y border border-line2 px-2.5 py-1.5 text-[12px] leading-relaxed text-ink focus:border-accent focus:outline-none"
                      />
                    </div>
                  );
                })}
              </div>
            ))}
            <div className="flex items-center gap-2">
              <Btn small onClick={() => addShotToSet(bulkDefault.setKey, bulkDefault.setTitle, bulkDefault.tier, bulkDefault.rating)}>
                <Icon name="plus" size={13} /> Add shot to {bulkDefault.setKey}
              </Btn>
            </div>
          </div>
        )}

        {/* TAB 3: PREVIEW RESOLVED PROMPTS */}
        {editorTab === "preview" && (
          <div className="flex flex-col gap-2.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-[12px] text-muted">Inspect resolved prompts for:</span>
              <DropSelect
                value={previewTarget?.key ?? ""}
                onChange={(e) => setPreviewCharId(e.target.value)}
                className="inset h-8 w-60 border px-2 text-[12.5px]"
              >
                {previewTargets.map((t) => <option key={t.key} value={t.key}>{t.label}</option>)}
              </DropSelect>
              {previewTarget && (() => {
                const effEng: WaveEngine = options.engine === "auto" && waveId.startsWith("anime_") ? "anima" : options.engine;
                const sample = resolveShotPreview(
                  previewTarget.char,
                  enabledShots[0] ?? shots[0] ?? BUILTIN_WAVES[0].shots[0],
                  options.use_body_dna,
                  globalPrefix,
                  globalSuffix,
                  options.ref_mode,
                  previewTarget.tierOverride,
                  previewTarget.quickOpts,
                  effEng,
                  options.anime_checkpoint,
                  options.anime_speed_tier,
                );
                return (
                  <span className="font-mono text-[11px] text-dim">
                    DNA: <b className="text-accent">{sample.dna.tier}</b> · engine={effEng} · dom={sample.dna.isDom ? "yes" : "no"} · {effEng === "anima" || effEng === "noob" ? "zero-cutouts" : `cutout=${options.ref_mode}`}
                  </span>
                );
              })()}
            </div>
            {previewTarget ? (
              <div className="flex max-h-[520px] flex-col gap-2 overflow-y-auto pr-1">
                {enabledShots.map((sh, i) => {
                  const effEng: WaveEngine = options.engine === "auto" && waveId.startsWith("anime_") ? "anima" : options.engine;
                  const res = resolveShotPreview(
                    previewTarget.char,
                    sh,
                    options.use_body_dna,
                    globalPrefix,
                    globalSuffix,
                    options.ref_mode,
                    previewTarget.tierOverride,
                    previewTarget.quickOpts,
                    effEng,
                    options.anime_checkpoint,
                    options.anime_speed_tier,
                  );
                  return (
                    <div key={sh.id} className="rounded border border-line2 bg-black/25 p-2.5 text-[12px]">
                      <div className="mb-1 flex flex-wrap items-center gap-1.5 font-mono text-[10.5px]">
                        <span className="text-accent">#{i + 1} {sh.ftag}</span>
                        <span className="rounded bg-raised2 px-1.5 py-0.5 text-muted">{sh.setKey}</span>
                        <span className="rounded bg-raised2 px-1.5 py-0.5 text-ink">{res.unet}</span>
                        <span className={cx("rounded px-1.5 py-0.5", res.refCutout.includes("Nude") ? "bg-hot/20 text-hot" : "bg-cyan/15 text-cyan")}>{res.refCutout}</span>
                        <span className="text-dim">{res.loras.join(" + ")}</span>
                      </div>
                      <p className="leading-relaxed text-ink/90">{res.prompt}</p>
                    </div>
                  );
                })}
              </div>
            ) : (
              <p className="text-[12px] text-dim">Upload a photo or add a character first to preview resolved prompts.</p>
            )}
          </div>
        )}

        {/* TAB 4: TO BE FIXED ON QUEUE (Auto-Drain After Waves + Fix Samples) */}
        {editorTab === "qa_queue" && (
          <QaFixQueuePanel
            qaQueue={qaQueue}
            busy={qaBusy}
            fileRef={qaImportRef}
            onSyncUrGF={async () => {
              setQaBusy(true);
              try {
                const res = await syncQaQueueFromUrGF();
                useWaveLauncher.setState({ qaQueue: res });
                toast(`Synced UrGF /review: +${res.added} new, ${res.merged} updated (${res.urgf_regen_count} regen sets on UrGF).`, "good", "batch");
              } catch (e) {
                toast((e as Error).message, "bad", "batch");
              } finally {
                setQaBusy(false);
              }
            }}
            onImportFile={async (file) => {
              setQaBusy(true);
              try {
                const parsed = JSON.parse(await file.text());
                const items = Array.isArray(parsed) ? parsed : Array.isArray(parsed?.items) ? parsed.items : [];
                if (!items.length) throw new Error("JSON file has no items array.");
                const res = await addQaQueueItems(items);
                useWaveLauncher.setState({ qaQueue: res });
                toast(`Imported QA rejections: +${res.added} queued, ${res.merged} merged.`, "good", "batch");
              } catch (e) {
                toast((e as Error).message, "bad", "batch");
              } finally {
                setQaBusy(false);
              }
            }}
            onTogglePref={async (patch) => {
              try {
                const res = await patchQaQueue(patch);
                useWaveLauncher.setState({ qaQueue: res });
              } catch (e) {
                toast((e as Error).message, "bad", "batch");
              }
            }}
            onPatchItem={async (itemId, patch) => {
              try {
                const res = await patchQaQueue({ item_id: itemId, item_patch: patch });
                useWaveLauncher.setState({ qaQueue: res });
              } catch (e) {
                toast((e as Error).message, "bad", "batch");
              }
            }}
            onDeleteItem={async (itemId) => {
              try {
                const res = await deleteQaQueueItem(itemId);
                useWaveLauncher.setState({ qaQueue: res });
              } catch (e) {
                toast((e as Error).message, "bad", "batch");
              }
            }}
            onClearDone={async () => {
              try {
                const res = await clearDoneQaQueue();
                useWaveLauncher.setState({ qaQueue: res });
                toast("Cleared completed & sample-ready items.", "info", "batch");
              } catch (e) {
                toast((e as Error).message, "bad", "batch");
              }
            }}
            onApproveSample={async (itemId) => {
              setQaBusy(true);
              try {
                const res = await approveQaQueueItem(itemId);
                useWaveLauncher.setState({ qaQueue: res });
                await reloadCharacters().catch(() => {});
                toast(`Approved & swapped ${res.replaced} slot${res.replaced === 1 ? "" : "s"} in-place (+${res.appended} new) inside ${res.set_key}!`, "good", "batch");
              } catch (e) {
                toast((e as Error).message, "bad", "batch");
              } finally {
                setQaBusy(false);
              }
            }}
            onRunNow={async (sampleMode, itemIds) => {
              setQaBusy(true);
              try {
                const res = await runQaQueueNow({
                  sample_mode: sampleMode,
                  item_ids: itemIds,
                  shots_catalog: allBuiltinWaveShots(),
                });
                if (res.ok && res.run) {
                  setActiveRun(res.run);
                  toast(`Started QA Fix Queue (${res.queued_items} set${res.queued_items === 1 ? "" : "s"} · ${sampleMode ? "Sample Sheets" : "Repair & Save"}).`, "good", "batch");
                } else {
                  toast(res.message || "Nothing queued to run.", "info", "batch");
                }
                await refreshQaQueue();
              } catch (e) {
                toast((e as Error).message, "bad", "batch");
              } finally {
                setQaBusy(false);
              }
            }}
          />
        )}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ QA Fix Queue ("To Be Fixed on Queue") Panel
function QaFixQueuePanel({
  qaQueue, busy, fileRef, onSyncUrGF, onImportFile, onTogglePref, onPatchItem, onDeleteItem, onClearDone, onApproveSample, onRunNow,
}: {
  qaQueue: QaFixQueueState | null;
  busy: boolean;
  fileRef: React.RefObject<HTMLInputElement | null>;
  onSyncUrGF: () => Promise<void>;
  onImportFile: (file: File) => Promise<void>;
  onTogglePref: (patch: { auto_run_after_waves?: boolean; sample_only_default?: boolean }) => Promise<void>;
  onPatchItem: (itemId: string, patch: Partial<Pick<QaFixItem, "status" | "rebuild_cutout" | "sample_mode">>) => Promise<void>;
  onDeleteItem: (itemId: string) => Promise<void>;
  onClearDone: () => Promise<void>;
  onApproveSample: (itemId: string) => Promise<void>;
  onRunNow: (sampleMode: boolean, itemIds?: string[]) => Promise<void>;
}) {
  const items = qaQueue?.items ?? [];
  const counts = qaQueue?.counts ?? { total: 0, queued: 0, running: 0, sample_ready: 0, done: 0, error: 0 };
  const sampleDefault = qaQueue?.sample_only_default ?? true;

  return (
    <div className="flex flex-col gap-3 text-[12px]">
      {/* Controls & Auto-Drain Banner */}
      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-amber-400/35 bg-amber-400/[.06] p-3">
        <div className="flex flex-col gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-ink">To Be Fixed on Queue</span>
            <span className="rounded bg-amber-400/20 px-1.5 py-0.5 font-mono text-[10.5px] text-amber-200">{counts.queued} queued</span>
            <span className="rounded bg-good/20 px-1.5 py-0.5 font-mono text-[10.5px] text-good">{counts.sample_ready} sample ready</span>
            {counts.done > 0 && <span className="rounded bg-raised2 px-1.5 py-0.5 font-mono text-[10.5px] text-muted">{counts.done} done</span>}
            {counts.error > 0 && <span className="rounded bg-bad/20 px-1.5 py-0.5 font-mono text-[10.5px] text-bad">{counts.error} error</span>}
          </div>
          <p className="text-[11.5px] text-dim">
            After any Wave finishes, Studio automatically rebuilds flagged cutouts (e.g. white-glove leaks), regenerates ONLY rejected slots using the fixed recipes, and stitches labeled fix sample contact sheets before pushing.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <Btn disabled={busy} onClick={() => void onSyncUrGF()}>Sync UrGF /review</Btn>
          <Btn disabled={busy} onClick={() => fileRef.current?.click()}>Import QA JSON</Btn>
          <input
            ref={fileRef}
            type="file"
            accept=".json,application/json"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void onImportFile(f);
              e.target.value = "";
            }}
          />
          {(counts.done > 0 || counts.sample_ready > 0) && (
            <Btn disabled={busy} onClick={() => void onClearDone()}>Clear done</Btn>
          )}
          <Btn
            kind="primary"
            disabled={busy || counts.queued === 0 || !!qaQueue?.running}
            onClick={() => void onRunNow(sampleDefault)}
          >
            <Icon name="play" size={12} /> {sampleDefault ? `Generate Samples (${counts.queued})` : `Run Fixes (${counts.queued})`}
          </Btn>
        </div>
      </div>

      {/* Automation Toggles */}
      <div className="flex flex-wrap items-center gap-4 rounded border border-line bg-black/20 px-3 py-2">
        <label className="flex cursor-pointer items-center gap-2 text-ink">
          <input
            type="checkbox"
            checked={qaQueue?.auto_run_after_waves ?? true}
            onChange={(e) => void onTogglePref({ auto_run_after_waves: e.target.checked })}
          />
          <span><b>Auto-run right after Waves finish</b> (unattended post-wave drain)</span>
        </label>
        <label className="flex cursor-pointer items-center gap-2 text-ink">
          <input
            type="checkbox"
            checked={sampleDefault}
            onChange={(e) => void onTogglePref({ sample_only_default: e.target.checked })}
          />
          <span><b>Sample-first mode</b> (stitch labeled <code>studio/qa_samples</code> sheets first; keep live UrGF sets untouched until approved)</span>
        </label>
      </div>

      {/* Queue List */}
      {items.length === 0 ? (
        <div className="rounded border border-dashed border-line p-6 text-center text-dim">
          No rejected sets queued yet. Click <b>Sync UrGF /review</b> to pull live <code>needs_regen</code> sets, or <b>Import QA JSON</b> to load our parallel QA agent rejections.
        </div>
      ) : (
        <div className="flex max-h-[520px] flex-col gap-2 overflow-y-auto pr-1">
          {items.map((it) => {
            const stCls =
              it.status === "sample_ready" ? "bg-good/20 text-good"
              : it.status === "done" ? "bg-good/15 text-good"
              : it.status === "running" ? "bg-accent/20 text-accent"
              : it.status === "error" ? "bg-bad/20 text-bad"
              : "bg-amber-400/20 text-amber-200";
            return (
              <div key={it.id} className="flex flex-col gap-1.5 rounded border border-line2 bg-black/25 p-2.5">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-semibold text-ink">{it.char_name}</span>
                  <code className="rounded bg-raised2 px-1.5 py-0.5 font-mono text-[11px] text-accent">{it.set_key}</code>
                  <span className={cx("rounded px-1.5 py-0.5 font-mono text-[10px] uppercase", stCls)}>{it.status.replace("_", " ")}</span>
                  <span className="font-mono text-[11px] text-muted">
                    {it.slots.length ? `Slots: #${it.slots.join(", #")}` : "All slots in set"}
                  </span>
                  {it.defects.slice(0, 4).map((d) => (
                    <span key={d} className="rounded bg-bad/15 px-1.5 py-0.5 font-mono text-[10px] text-bad">{d}</span>
                  ))}
                  <div className="ml-auto flex flex-wrap items-center gap-2">
                    <label className="flex cursor-pointer items-center gap-1 text-[11px] text-muted" title="Purge stale cached cutout and rebuild bare-hands cutout first">
                      <input
                        type="checkbox"
                        checked={it.rebuild_cutout}
                        onChange={(e) => void onPatchItem(it.id, { rebuild_cutout: e.target.checked })}
                      />
                      <span>Rebuild cutout</span>
                    </label>
                    {it.sample_sheet && (
                      <button
                        type="button"
                        onClick={() => openViewer([{ url: viewUrl(it.sample_sheet!), kind: "image", label: `${it.char_name} · ${it.set_key} QA Fix Sample` }])}
                        className="press rounded bg-good/20 px-2 py-0.5 text-[11px] font-semibold text-good hover:bg-good/30"
                      >
                        View Sample Sheet
                      </button>
                    )}
                    {it.status === "sample_ready" && (
                      <>
                        <button
                          type="button"
                          disabled={busy || !!qaQueue?.running}
                          onClick={() => void onApproveSample(it.id)}
                          className="press rounded bg-good/20 px-2 py-0.5 text-[11px] font-semibold text-good hover:bg-good/30"
                          title="Swap ONLY these exact approved sample photo(s) in-place inside the character's set (zero re-rolling)"
                        >
                          Approve &amp; Swap In-Place
                        </button>
                        <button
                          type="button"
                          disabled={busy || !!qaQueue?.running}
                          onClick={() => void onRunNow(true, [it.id])}
                          className="press rounded bg-accent/15 px-2 py-0.5 text-[11px] font-medium text-accent hover:bg-accent/25"
                          title="Generate a fresh random seed sample for these slots"
                        >
                          Re-roll
                        </button>
                      </>
                    )}
                    {it.status !== "queued" && it.status !== "running" && (
                      <button
                        type="button"
                        onClick={() => void onPatchItem(it.id, { status: "queued" })}
                        className="text-[11px] text-muted hover:text-ink"
                      >
                        Re-queue
                      </button>
                    )}
                    <button
                      type="button"
                      title="Remove from QA Fix Queue"
                      onClick={() => void onDeleteItem(it.id)}
                      className="px-1 text-dim hover:text-bad"
                    >
                      ×
                    </button>
                  </div>
                </div>
                <p className="text-[11.5px] leading-snug text-muted">{it.reason}</p>
                {it.fix_note && <p className="text-[11px] text-accent">Fix recipe: {it.fix_note}</p>}
                {it.error && <p className="text-[11px] text-bad">Error: {it.error}</p>}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ Live Server Run Monitor Card
function WaveMonitorCard({
  run, showLog, onToggleLog, onRetryFailed, onDriveBackup, onClose,
}: {
  run: WaveRunStatus;
  showLog: boolean;
  onToggleLog: () => void;
  onRetryFailed: () => void;
  onDriveBackup: () => void;
  onClose: () => void;
}) {
  const pct = run.total_shots > 0 ? Math.min(100, Math.round((run.done_shots / run.total_shots) * 100)) : 0;
  const elapsed = (run.ended_at ?? Date.now() / 1000) - run.started_at;
  const eta = run.done_shots > 2 && run.status === "running"
    ? (elapsed / run.done_shots) * Math.max(0, run.total_shots - run.done_shots)
    : null;
  const failedCount = run.chars.filter((c) => c.status === "error" || c.status === "cancelled").length;
  const tone = run.status === "done" ? "border-good/50 bg-good/[.04]" : run.status === "error" ? "border-bad/60 bg-bad/[.05]" : "border-accent/60 bg-accent/[.04]";

  const openThumb = (idx: number) => {
    const items = run.recent_outputs.map((o) => ({
      url: viewUrl(o),
      kind: "image" as const,
      label: `${o.char} · ${o.ftag} (${o.set_key})`,
    }));
    openViewer(items, idx);
  };

  return (
    <div className={cx("card flex flex-col gap-2.5 border p-3.5", tone)}>
      <div className="flex flex-wrap items-center gap-2">
        <span className={cx("rounded px-2 py-0.5 font-mono text-[10.5px] font-semibold uppercase", run.status === "done" ? "bg-good text-black" : run.status === "running" ? "bg-accent text-accentink" : run.status === "paused" ? "bg-amber-400 text-black" : "bg-bad text-white")}>
          {run.status}
        </span>
        <b className="text-[13.5px] text-ink">{run.wave_name}</b>
        <span className="font-mono text-[11.5px] text-muted">
          {run.done_chars}/{run.total_chars} chars · {run.done_shots}/{run.total_shots} shots ({pct}%) · {run.gpus} GPU{run.gpus === 1 ? "" : "s"}
          {run.pushed_chars > 0 ? ` · ${run.pushed_chars} pushed` : ""}
          {run.failed_chars > 0 ? ` · ${run.failed_chars} failed` : ""}
        </span>
        <span className="ml-auto font-mono text-[11px] text-dim">
          {formatDuration(elapsed)}{eta !== null ? ` · ~${formatDuration(eta)} left` : ""}
        </span>
      </div>

      {/* Progress Bar + Live Stage Telemetry */}
      <div className="h-2 w-full overflow-hidden rounded-full bg-black/40">
        <div
          className={cx("h-full transition-all duration-300", run.status === "done" ? "bg-good" : run.status === "error" ? "bg-bad" : "bg-accent")}
          style={{ width: `${pct}%` }}
        />
      </div>
      {(run.stage_detail || (run.speed_badges && run.speed_badges.length > 0)) && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
          <span className="font-mono text-muted">{run.stage_detail || ""}</span>
          {run.speed_badges && run.speed_badges.length > 0 && (
            <span className="flex flex-wrap gap-1 font-mono text-[10px]">
              {run.speed_badges.map((b) => (
                <span key={b} className="rounded border border-good/35 bg-good/10 px-1.5 py-0.5 text-good">⚡ {b}</span>
              ))}
            </span>
          )}
        </div>
      )}

      {run.error && <div className="rounded border border-bad/50 bg-bad/10 px-2.5 py-1.5 text-[12px] text-bad">{run.error}</div>}

      {/* Extracted Clothed & Bare-Skin Nude Cutouts Strip (clickable to inspect model extraction!) */}
      {run.chars.some((c) => c.cutout_clothed || c.cutout_nude) && (
        <div className="flex flex-col gap-1">
          <span className="micro text-dim">EXTRACTED CUTOUTS · CLOTHED ↔ NUDE (CLICK TO INSPECT)</span>
          <div className="flex gap-2 overflow-x-auto pb-1">
            {run.chars.filter((c) => c.cutout_clothed || c.cutout_nude).slice(-8).map((c) => {
              const pair = [
                ...(c.cutout_clothed ? [{ url: viewUrl(c.cutout_clothed), kind: "image" as const, label: `${c.name} · Clothed Cutout` }] : []),
                ...(c.cutout_nude ? [{ url: viewUrl(c.cutout_nude), kind: "image" as const, label: `${c.name} · Bare-Skin Nude Cutout` }] : []),
              ];
              return (
                <div key={`cut_${c.id}`} className="flex shrink-0 items-center gap-1 rounded border border-line bg-black/30 p-1">
                  {c.cutout_clothed && (
                    <button
                      type="button"
                      onClick={() => openViewer(pair, 0)}
                      title={`${c.name} · Clothed cutout`}
                      className="press relative h-16 w-11 overflow-hidden border border-cyan/50 hover:border-accent"
                    >
                      <img src={viewUrl(c.cutout_clothed)} alt="Clothed cutout" className="h-full w-full object-cover" />
                      <span className="absolute inset-x-0 bottom-0 bg-black/80 px-0.5 text-center font-mono text-[8.5px] text-cyan">CLOTHED</span>
                    </button>
                  )}
                  {c.cutout_nude && (
                    <button
                      type="button"
                      onClick={() => openViewer(pair, c.cutout_clothed ? 1 : 0)}
                      title={`${c.name} · Bare-skin nude cutout`}
                      className="press relative h-16 w-11 overflow-hidden border border-hot/50 hover:border-accent"
                    >
                      <img src={viewUrl(c.cutout_nude)} alt="Nude cutout" className="h-full w-full object-cover" />
                      <span className="absolute inset-x-0 bottom-0 bg-black/80 px-0.5 text-center font-mono text-[8.5px] text-hot">NUDE</span>
                    </button>
                  )}
                  <span className="max-w-16 truncate px-1 text-[10px] text-muted">{c.name}</span>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {/* Live Output Thumbnail Strip */}
      {run.recent_outputs.length > 0 && (
        <div className="flex flex-col gap-1">
          <span className="micro text-dim">LATEST OUTPUTS (CLICK TO INSPECT FULL-SCREEN)</span>
          <div className="flex gap-1.5 overflow-x-auto pb-1">
            {run.recent_outputs.map((o, i) => (
              <button
                key={`${o.subfolder}/${o.filename}`}
                type="button"
                onClick={() => openThumb(i)}
                title={`${o.char} · ${o.ftag} (${o.set_key})`}
                className="press group relative h-24 w-16 shrink-0 overflow-hidden border border-line hover:border-accent"
              >
                <img src={viewUrl(o)} alt={o.ftag} loading="lazy" className="h-full w-full object-cover" />
                <span className="absolute inset-x-0 bottom-0 truncate bg-black/75 px-1 py-0.5 text-[9.5px] text-ink">{o.char}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Per-Character Pills */}
      <div className="flex max-h-28 flex-wrap gap-1 overflow-y-auto">
        {run.chars.map((c) => (
          <span
            key={c.id}
            title={c.error || c.push_error || `${c.name}: ${c.done_shots}/${c.total_shots} (${c.step})`}
            className={cx(
              "inline-flex items-center gap-1 rounded border px-2 py-0.5 font-mono text-[10.5px]",
              c.status === "done" ? "border-good/40 bg-good/10 text-good"
                : c.status === "running" ? "border-accent/60 bg-accent/15 text-accent"
                : c.status === "error" ? "border-bad/50 bg-bad/10 text-bad"
                : "border-line2 bg-black/25 text-dim",
            )}
          >
            <span>{c.status === "done" ? "✓" : c.status === "running" ? "●" : c.status === "error" ? "✕" : "◷"}</span>
            <span>{c.name}</span>
            <span className="opacity-75">{c.done_shots}/{c.total_shots}</span>
            {c.pushed && <span className="text-[9.5px] text-cyan">↑</span>}
          </span>
        ))}
      </div>

      {/* Footer Actions */}
      <div className="flex flex-wrap items-center gap-2 pt-0.5 text-[11.5px]">
        <button type="button" onClick={onToggleLog} className="press tag-btn !h-7 !px-2.5 !text-[11.5px]">
          {showLog ? "Hide server log" : `Show server log (${run.log?.length ?? 0})`}
        </button>
        <button type="button" onClick={onDriveBackup} className="press tag-btn !h-7 !px-2.5 !text-[11.5px]">
          Backup to Drive now
        </button>
        {failedCount > 0 && run.status !== "running" && run.status !== "paused" && (
          <button type="button" onClick={onRetryFailed} className="press tag-btn !h-7 !px-2.5 !text-[11.5px] !border-accent/60 text-accent">
            Retry {failedCount} failed / unfinished
          </button>
        )}
        {run.status !== "running" && run.status !== "paused" && (
          <button type="button" onClick={onClose} className="ml-auto text-dim hover:text-ink">
            Dismiss
          </button>
        )}
      </div>

      {showLog && run.log && run.log.length > 0 && (
        <pre className="inset max-h-48 overflow-y-auto border border-line2 p-2.5 font-mono text-[11px] leading-snug text-muted">
          {run.log.join("\n")}
        </pre>
      )}
    </div>
  );
}
