// MiniMax H3 Video Action Waves Panel (Batch -> Videos -> Action Waves).
// 10 segmented Deooeo + MiniMax H3 action waves (125 shots) with Cosplay Motif & Facial Likeness Lock
// (prompt token resolution + hardware MiniMaxH3RefModExtract identity lock + Wave A-F anchor matching).
import { useEffect, useMemo, useState } from "react";
import { create } from "zustand";
import { useShallow } from "zustand/react/shallow";
import { thumbUrl, viewUrl } from "../lib/api";
import { isAdult, useCharacters, type Character } from "../lib/characters";
import { copyText } from "../lib/copy";
import {
  DEFAULT_H3_WAVE_OPTIONS,
  cancelH3Wave,
  fetchFlashVsrNow,
  fetchH3NsfwLorasNow,
  fetchH3Waves,
  fetchMmaudioNow,
  pauseH3Wave,
  pollH3Wave,
  previewH3Wave,
  resumeH3Wave,
  startH3Wave,
  type H3Aspect,
  type H3AudioEngine,
  type H3EnvMode,
  type H3PartnerSkin,
  type H3VideoShot,
  type H3VideoWave,
  type H3VoiceMode,
  type H3WaveEngine,
  type H3WaveEnv,
  type H3WaveOptions,
  type H3WavePreviewResponse,
  type H3WaveRunStatus,
} from "../lib/h3VideoWaves";
import { useJobs } from "../lib/jobs";
import { isCosplayChar, isRealisticNonCosplay } from "../lib/masterPack";
import { h3Frames, h3Size } from "../lib/models";
import { useSettings } from "../lib/settings";
import { Btn, Check, DropSelect, Icon, Seg, cx } from "./ui";
import { openViewer } from "./Viewer";

type ShotFilter = "flagship" | "multi_angle" | "single" | "deooeo" | "workflow" | "all";

interface H3VideoWavesStore {
  waves: H3VideoWave[];
  env: H3WaveEnv | null;
  gpus: number;
  loading: boolean;
  initialized: boolean;
  loadError: string | null;
  selectedWaveId: string;
  selectedCharIds: string[];
  selectedShotIds: string[];
  shotPromptOverrides: Record<string, string>;
  shotFilter: ShotFilter;
  globalPrefix: string;
  globalSuffix: string;
  options: H3WaveOptions;
  previewCharId: string;
  previewShotId: string;
  previewData: H3WavePreviewResponse | null;
  previewBusy: boolean;
  activeRun: H3WaveRunStatus | null;
  launching: boolean;
  loadCatalog: () => Promise<void>;
  selectWave: (waveId: string) => void;
  setShotFilter: (f: ShotFilter) => void;
  toggleShot: (shotId: string) => void;
  setSelectedShotIds: (ids: string[]) => void;
  setShotPrompt: (shotId: string, text: string) => void;
  setSelectedCharIds: (ids: string[]) => void;
  toggleChar: (cid: string) => void;
  setOptions: (patch: Partial<H3WaveOptions>) => void;
  setGlobalPrefix: (v: string) => void;
  setGlobalSuffix: (v: string) => void;
  setPreviewTarget: (charId?: string, shotId?: string) => void;
  refreshPreview: () => Promise<void>;
  launch: () => Promise<void>;
  pollRun: (id: string) => Promise<void>;
  clearRun: () => void;
}

const isNamedChar = (c: Character) =>
  Boolean(c.site?.name?.trim()) && ((c.site?.sets?.length ?? 0) > 0 || Boolean(c.site?.bio?.trim()));

function defaultShotsForWave(w: H3VideoWave | undefined): string[] {
  if (!w) return [];
  const rec = w.shots.filter((s) => s.recommended).map((s) => s.id);
  if (rec.length) return rec;
  return w.shots.filter((s) => s.singleGirlReady).slice(0, 6).map((s) => s.id);
}

export const useH3VideoWaves = create<H3VideoWavesStore>((set, get) => ({
  waves: [],
  env: null,
  gpus: 1,
  loading: false,
  initialized: false,
  loadError: null,
  selectedWaveId: "",
  selectedCharIds: [],
  selectedShotIds: [],
  shotPromptOverrides: {},
  shotFilter: "flagship",
  globalPrefix: "",
  globalSuffix: "",
  options: { ...DEFAULT_H3_WAVE_OPTIONS },
  previewCharId: "",
  previewShotId: "",
  previewData: null,
  previewBusy: false,
  activeRun: null,
  launching: false,

  loadCatalog: async () => {
    if (get().loading) return;
    set({ loading: true, loadError: null });
    try {
      const res = await fetchH3Waves();
      const prevWave = get().selectedWaveId;
      const wave = res.waves.find((w) => w.id === prevWave) ?? res.waves[0];
      const nextShotIds = get().selectedShotIds.length && prevWave === wave?.id
        ? get().selectedShotIds
        : defaultShotsForWave(wave);
      const nextPreviewShot = get().previewShotId || nextShotIds[0] || wave?.shots[0]?.id || "";
      const active = res.active_id ? res.runs.find((r) => r.id === res.active_id) ?? null : get().activeRun;
      set({
        waves: res.waves,
        env: res.env,
        gpus: res.gpus || 1,
        loading: false,
        initialized: true,
        selectedWaveId: wave?.id ?? "",
        selectedShotIds: nextShotIds,
        previewShotId: nextPreviewShot,
        activeRun: active,
        options: wave?.refModDefaults
          ? {
              ...get().options,
              refmod_retention: wave.refModDefaults.retention ?? get().options.refmod_retention,
            }
          : get().options,
      });
    } catch (e) {
      set({ loading: false, initialized: true, loadError: (e as Error).message });
    }
  },

  selectWave: (waveId) => {
    const w = get().waves.find((x) => x.id === waveId);
    if (!w) return;
    const defIds = defaultShotsForWave(w);
    const nextRetention = w.refModDefaults?.retention ?? 0.9;
    set((s) => ({
      selectedWaveId: w.id,
      selectedShotIds: defIds,
      previewShotId: defIds[0] ?? w.shots[0]?.id ?? "",
      previewData: null,
      options: { ...s.options, refmod_retention: nextRetention },
    }));
  },

  setShotFilter: (shotFilter) => set({ shotFilter }),

  toggleShot: (shotId) =>
    set((s) => ({
      selectedShotIds: s.selectedShotIds.includes(shotId)
        ? s.selectedShotIds.filter((x) => x !== shotId)
        : [...s.selectedShotIds, shotId],
    })),

  setSelectedShotIds: (selectedShotIds) => set({ selectedShotIds }),

  setShotPrompt: (shotId, text) =>
    set((s) => ({ shotPromptOverrides: { ...s.shotPromptOverrides, [shotId]: text } })),

  setSelectedCharIds: (selectedCharIds) =>
    set((s) => ({
      selectedCharIds,
      previewCharId: selectedCharIds.includes(s.previewCharId) ? s.previewCharId : selectedCharIds[0] ?? s.previewCharId,
    })),

  toggleChar: (cid) =>
    set((s) => {
      const has = s.selectedCharIds.includes(cid);
      const next = has ? s.selectedCharIds.filter((x) => x !== cid) : [...s.selectedCharIds, cid];
      return {
        selectedCharIds: next,
        previewCharId: next.includes(s.previewCharId) ? s.previewCharId : next[0] ?? s.previewCharId,
      };
    }),

  setOptions: (patch) =>
    set((s) => {
      const next = { ...s.options, ...patch };
      if (patch.engine && patch.engine !== s.options.engine) {
        if (patch.engine === "pika_flex_fl2va" || patch.engine === "pika_flex_ref2va") {
          next.steps = 6;
          next.megapixels = 0.59;
          next.max_duration_sec = 6;
          next.refmod_enabled = next.multi_angle_cut;
          next.flashvsr_2x = true;
        } else if (patch.engine === "budget_clean") {
          next.steps = 20;
          next.megapixels = 0.55;
          next.max_duration_sec = 6;
          next.refmod_enabled = next.multi_angle_cut;
        } else if (patch.engine === "fast_eros") {
          next.steps = 12;
          next.megapixels = 0.6;
          next.max_duration_sec = 6;
          next.refmod_enabled = false;
        } else if (patch.engine === "fast_hero_fl2va") {
          next.steps = 20;
          next.megapixels = 0.7;
          next.max_duration_sec = 8;
          next.refmod_enabled = true;
        } else {
          next.steps = 25;
          next.megapixels = 1.25;
          next.max_duration_sec = 10;
          next.refmod_enabled = true;
        }
      }
      return { options: next };
    }),

  setGlobalPrefix: (globalPrefix) => set({ globalPrefix }),
  setGlobalSuffix: (globalSuffix) => set({ globalSuffix }),

  setPreviewTarget: (charId, shotId) =>
    set((s) => ({
      previewCharId: charId !== undefined ? charId : s.previewCharId,
      previewShotId: shotId !== undefined ? shotId : s.previewShotId,
    })),

  refreshPreview: async () => {
    const s = get();
    if (!s.selectedWaveId || !s.previewShotId) return;
    set({ previewBusy: true });
    try {
      const res = await previewH3Wave({
        wave_id: s.selectedWaveId,
        shot_id: s.previewShotId,
        char_id: s.previewCharId || s.selectedCharIds[0] || "",
        partner_skin: s.options.partner_skin,
        env_mode: s.options.env_mode,
        voice_mode: s.options.voice_mode,
        saliva_foley_boost: s.options.saliva_foley_boost,
        multi_angle_cut: s.options.multi_angle_cut,
        use_portable: s.options.use_portable,
        motif_lock: s.options.motif_lock,
        vision_enhance: s.options.vision_enhance,
        max_duration_sec: s.options.max_duration_sec,
        use_realism_lora: s.options.use_realism_lora,
        global_prefix: s.globalPrefix,
        global_suffix: s.globalSuffix,
      });
      set({ previewData: res, previewBusy: false });
    } catch {
      set({ previewBusy: false });
    }
  },

  launch: async () => {
    const s = get();
    const toast = useJobs.getState().toast;
    const wave = s.waves.find((w) => w.id === s.selectedWaveId);
    if (!wave) {
      toast("Select an H3 action wave first", "bad");
      return;
    }
    if (!s.selectedCharIds.length) {
      toast("Pick at least one character on the left before launching", "bad");
      return;
    }
    const chosenShots = wave.shots
      .filter((sh) => s.selectedShotIds.includes(sh.id))
      .map((sh) => ({
        ...sh,
        portablePrompt: s.shotPromptOverrides[sh.id] ?? sh.portablePrompt,
      }));
    if (!chosenShots.length) {
      toast("Tick at least one shot in this wave before launching", "bad");
      return;
    }
    set({ launching: true });
    try {
      const run = await startH3Wave({
        wave_id: wave.id,
        wave_name: `${wave.badge} · ${wave.name}`,
        char_ids: s.selectedCharIds,
        shots: chosenShots,
        global_prefix: s.globalPrefix,
        global_suffix: s.globalSuffix,
        options: s.options,
      });
      set({ activeRun: run, launching: false });
      toast(
        `Launched ${wave.badge} (${s.selectedCharIds.length} char${s.selectedCharIds.length === 1 ? "" : "s"} × ${chosenShots.length} clip${chosenShots.length === 1 ? "" : "s"}) on ${run.gpus} GPU${run.gpus === 1 ? "" : "s"}.`,
        "good",
      );
    } catch (e) {
      set({ launching: false });
      toast((e as Error).message, "bad");
    }
  },

  pollRun: async (id) => {
    try {
      const r = await pollH3Wave(id);
      set({ activeRun: r });
    } catch {
      /* transient poll error */
    }
  },

  clearRun: () => set({ activeRun: null }),
}));

/** Top action bar for Batch → Videos → Action Waves */
export function H3VideoWaveTopBar() {
  const st = useH3VideoWaves();
  const toast = useJobs((s) => s.toast);
  const wave = st.waves.find((w) => w.id === st.selectedWaveId);
  const run = st.activeRun;
  const active = run && (run.status === "running" || run.status === "paused");
  const totalClips = st.selectedCharIds.length * st.selectedShotIds.length;
  const { width, height } = h3Size(st.options.aspect, st.options.megapixels);

  const doPause = async () => {
    if (!run) return;
    try { useH3VideoWaves.setState({ activeRun: await pauseH3Wave(run.id) }); } catch (e) { toast((e as Error).message, "bad"); }
  };
  const doResume = async () => {
    if (!run) return;
    try { useH3VideoWaves.setState({ activeRun: await resumeH3Wave(run.id) }); } catch (e) { toast((e as Error).message, "bad"); }
  };
  const doCancel = async () => {
    if (!run) return;
    try { useH3VideoWaves.setState({ activeRun: await cancelH3Wave(run.id) }); } catch (e) { toast((e as Error).message, "bad"); }
  };

  return (
    <div className="glow ticks card flex flex-wrap items-center gap-3 border border-line px-4 py-3">
      <div className="min-w-0">
        <div className="micro flex flex-wrap items-center gap-2 text-dim">
          <span>MINIMAX H3 ACTION WAVES · {wave ? `${wave.badge} · ${wave.name.toUpperCase()}` : "LOADING…"}</span>
          <span className="rounded-full border border-good/40 bg-good/10 px-2 py-[1px] text-[10px] text-good">
            {st.options.refmod_enabled ? `REFMOD ${Math.round(st.options.refmod_retention * 100)}% + MOTIF LOCK` : "MOTIF LOCK"}
          </span>
          <span className="rounded-full border border-line px-2 py-[1px] text-[10px] text-muted">
            {st.options.engine === "pika_flex_fl2va"
              ? `PIKA FLEX FL2VA · 6st · FP16 VAE`
              : st.options.engine === "pika_flex_ref2va"
                ? `PIKA FLEX REF2VA · 6st · FP16 VAE`
                : st.options.engine === "budget_clean"
                  ? `BUDGET CLEAN · ${st.options.steps}st · FP16 VAE`
                  : st.options.engine === "fast_eros"
                    ? `EROS MAX β6 · ${st.options.steps}st`
                    : st.options.engine === "fast_hero_fl2va"
                      ? `FAST HERO · ${st.options.steps}st · FP16 VAE`
                      : `ULTRA HERO · ${st.options.steps}st · FP16 VAE`} · {width}×{height}
            {st.options.flashvsr_2x ? (st.options.flashvsr_downsample_720p ? " → 2×→720p SS" : " → 2× FlashVSR+") : ""}
            {st.options.vision_enhance ? " · VISION PROMPT" : ""}
            {st.options.max_duration_sec > 0 ? ` · ≤${st.options.max_duration_sec}s` : ""} ·{" "}
            {st.options.audio_engine === "mmaudio_nsfw"
              ? "MMAUDIO NSFW 44K"
              : st.options.audio_engine === "mmaudio_base"
                ? "MMAUDIO 44K"
                : st.options.audio_engine === "muted_hover"
                  ? "MUTED HOVER"
                  : "H3 NATIVE"}
          </span>
        </div>
        <div className="text-[13px] text-muted">
          {st.selectedCharIds.length} character{st.selectedCharIds.length === 1 ? "" : "s"} × {st.selectedShotIds.length} shot{st.selectedShotIds.length === 1 ? "" : "s"} ={" "}
          <b className="text-ink">{totalClips} H3 clip{totalClips === 1 ? "" : "s"}</b> · {st.gpus} GPU{st.gpus === 1 ? "" : "s"} · 0 foreign leaks · 0 music (raw sound only)
        </div>
      </div>
      <div className="ml-auto flex items-center gap-2">
        {active ? (
          <>
            {run.status === "running" ? (
              <Btn onClick={doPause}><Icon name="stop" size={14} /> Pause</Btn>
            ) : (
              <Btn onClick={doResume}><Icon name="play" size={14} /> Resume</Btn>
            )}
            <Btn kind="danger" onClick={doCancel}><Icon name="x" size={14} /> Stop</Btn>
          </>
        ) : (
          <button
            onClick={() => void st.launch()}
            disabled={st.launching || !totalClips}
            title={!totalClips ? "Select at least 1 character and 1 shot" : "Launch multi-GPU MiniMax H3 Action Wave"}
            className="press btn-primary chamfer flex h-11 items-center gap-2 px-6 text-[14px] uppercase tracking-wide disabled:text-dim"
          >
            <Icon name="film" size={15} />
            {st.launching ? "Launching…" : `Launch ${totalClips || ""} H3 Clip${totalClips === 1 ? "" : "s"}`}
          </button>
        )}
      </div>
    </div>
  );
}

/** Left sidebar drawer for Batch → Videos → Action Waves */
export function H3VideoWaveDrawer() {
  const st = useH3VideoWaves();
  const chars = useCharacters(useShallow((s) => s.list.filter(isAdult)));
  const [search, setSearch] = useState("");

  useEffect(() => {
    if (!st.initialized && !st.loading) void st.loadCatalog();
  }, [st.initialized, st.loading]); // eslint-disable-line react-hooks/exhaustive-deps

  const namedChars = useMemo(() => chars.filter(isNamedChar), [chars]);
  const pool = namedChars.length ? namedChars : chars;
  const filteredChars = useMemo(() => {
    const q = search.trim().toLowerCase();
    return q ? pool.filter((c) => `${c.name} ${c.site?.name ?? ""} ${c.source ?? ""}`.toLowerCase().includes(q)) : pool;
  }, [pool, search]);

  const cosplayIds = useMemo(() => pool.filter(isCosplayChar).map((c) => c.id), [pool]);
  const realIds = useMemo(() => pool.filter(isRealisticNonCosplay).map((c) => c.id), [pool]);

  return (
    <div className="flex flex-col gap-3">
      {/* 1. 10 Action Wave Presets */}
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between">
          <span className="lbl">10 Action Waves ({st.waves.reduce((a, w) => a + w.shotCount, 0) || 125} shots)</span>
          <button onClick={() => void st.loadCatalog()} className="text-[11px] text-dim hover:text-ink" title="Refresh H3 waves & rental capabilities">
            <Icon name="refresh" size={12} />
          </button>
        </div>
        {st.loadError && (
          <div className="rounded border border-bad/40 bg-bad/10 px-2.5 py-2 text-[11.5px] text-bad">{st.loadError}</div>
        )}
        <div className="flex max-h-[260px] flex-col gap-1 overflow-y-auto pr-0.5">
          {st.waves.map((w) => {
            const on = w.id === st.selectedWaveId;
            return (
              <button
                key={w.id}
                type="button"
                onClick={() => st.selectWave(w.id)}
                className={cx(
                  "press flex items-center justify-between gap-2 rounded-md border px-2.5 py-1.5 text-left transition-colors",
                  on ? "border-accent bg-accent/12 text-ink" : "border-line bg-black/20 text-muted hover:border-[#3a3e46] hover:text-ink",
                )}
              >
                <span className="min-w-0 flex-1">
                  <span className="flex items-center gap-1.5 text-[12px] font-semibold">
                    <span className={cx("font-mono text-[10.5px]", on ? "text-accent" : "text-dim")}>{w.badge}</span>
                    <span className="truncate">{w.name}</span>
                  </span>
                  <span className="block truncate text-[10.5px] text-dim">
                    {w.recommendedCount} flagship · {w.singleGirlReadyCount} 1-girl · {w.deooeoCount} Deooeo
                  </span>
                </span>
                <span className={cx("shrink-0 rounded px-1.5 py-[1px] font-mono text-[10px]", w.rating === "suggestive" ? "bg-good/15 text-good" : "bg-hot/15 text-hot")}>
                  {w.rating === "suggestive" ? "TEASE" : "XXX"}
                </span>
              </button>
            );
          })}
        </div>
      </div>

      {/* 2. Engine & Resolution (Hover-V5 Speed Tiers) */}
      <div className="flex flex-col gap-2 rounded-lg border border-line bg-raised/35 p-2.5">
        <div className="flex items-center justify-between gap-1">
          <span className="lbl">MiniMax H3 Engine (2× GPU Prequeue)</span>
          {st.env && !st.env.models.h3_wave_loras_ready && (
            <button
              type="button"
              onClick={() => {
                void fetchH3NsfwLorasNow()
                  .then(() => useJobs.getState().toast("Queued Scraped Deooeo H3 LoRAs (12 files · ~2.5 GB) for download right now.", "good"))
                  .catch((e) => useJobs.getState().toast((e as Error).message, "bad"));
              }}
              className="text-[10.5px] font-semibold text-accent hover:underline"
              title="Download all 12 scraped native MiniMax H3 NSFW & motion LoRAs (~2.5 GB)"
            >
              + Download H3 LoRAs ({st.env.models.h3_wave_loras_installed ?? 0}/{st.env.models.h3_wave_loras_total ?? 12})
            </button>
          )}
        </div>
        <Seg<H3WaveEngine>
          wrap
          value={st.options.engine}
          onChange={(v) => st.setOptions({ engine: v })}
          options={[
            { value: "pika_flex_fl2va", label: "Pika FL2VA 6st" },
            { value: "pika_flex_ref2va", label: "Pika Ref2VA 6st" },
            { value: "budget_clean", label: "Budget 6s" },
            { value: "fast_hero_fl2va", label: "Fast Hero" },
            { value: "hero_fl2va", label: "Ultra 25st" },
            { value: "fast_eros", label: "Eros β6" },
          ]}
        />
        <div className="grid grid-cols-2 gap-1.5">
          <label className="flex flex-col gap-1">
            <span className="text-[11px] text-dim">Aspect</span>
            <DropSelect
              value={st.options.aspect}
              onChange={(e) => st.setOptions({ aspect: e.target.value as H3Aspect })}
              className="inset h-8 border px-1.5 text-[12px]"
            >
              <option value="9:16">9:16</option>
              <option value="3:4">3:4</option>
              <option value="16:9">16:9</option>
            </DropSelect>
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-[11px] text-dim">Cap Duration</span>
            <DropSelect
              value={st.options.max_duration_sec}
              onChange={(e) => st.setOptions({ max_duration_sec: Number(e.target.value) })}
              className="inset h-8 border px-1.5 font-mono text-[12px]"
            >
              <option value={6}>≤ 6s (141f · Cheapest)</option>
              <option value={8}>≤ 8s (192f · Sweet Spot)</option>
              <option value={10}>≤ 10s (243f · Hero)</option>
              <option value={0}>Source (up to 20s)</option>
            </DropSelect>
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-[11px] text-dim">Steps</span>
            <input
              type="number"
              min={6}
              max={45}
              value={st.options.steps}
              onChange={(e) => st.setOptions({ steps: Math.max(6, Math.min(45, Number(e.target.value) || 20)) })}
              className="inset h-8 border px-2 font-mono text-[12px]"
            />
          </label>
          <label className="flex flex-col gap-1">
            <span className="text-[11px] text-dim">Size MP</span>
            <DropSelect
              value={st.options.megapixels}
              onChange={(e) => st.setOptions({ megapixels: Number(e.target.value) })}
              className="inset h-8 border px-1.5 font-mono text-[12px]"
            >
              <option value={0.55}>0.55 MP (576×1024 · Budget)</option>
              <option value={0.59}>0.59 MP (576×1024 · Pika Flex)</option>
              <option value={0.6}>0.60 MP</option>
              <option value={0.7}>0.70 MP (Hover V5)</option>
              <option value={0.85}>0.85 MP (Crisp Full-Screen)</option>
              <option value={1.0}>1.0 MP</option>
              <option value={1.25}>1.25 MP (Ultra)</option>
              <option value={1.5}>1.5 MP</option>
            </DropSelect>
          </label>
        </div>
        <div className="flex items-center justify-between gap-2 pt-0.5">
          <Check
            checked={st.options.flashvsr_2x}
            onChange={(v) => st.setOptions({ flashvsr_2x: v })}
            title="FlashVSR+ Turbo 2× Upscale (2K)"
            sub="1-step diffusion super-res + wavelet color-fix on decoded video"
          />
          {st.env && !st.env.models.flashvsr_turbo && (
            <button
              type="button"
              onClick={() => {
                void fetchFlashVsrNow()
                  .then(() => useJobs.getState().toast("Queued FlashVSR+ Turbo 2× (~7 GB) for download right now.", "good"))
                  .catch((e) => useJobs.getState().toast((e as Error).message, "bad"));
              }}
              className="shrink-0 text-[10.5px] font-semibold text-accent hover:underline"
              title="Download FlashVSR+ Turbo 2× weights (~7 GB)"
            >
              + Download (7 GB)
            </button>
          )}
        </div>
        {st.options.flashvsr_2x && (
          <Check
            checked={st.options.flashvsr_downsample_720p}
            onChange={(v) => st.setOptions({ flashvsr_downsample_720p: v })}
            title="Supersample 2K -> 720p (Kill Fuzz)"
            sub="Lanczos shrink after 2× FlashVSR+ removes raw upscaler grain & cuts file size ~3×"
          />
        )}
        <div className="flex items-start justify-between gap-2 pt-0.5">
          <Check
            checked={st.options.vision_enhance}
            onChange={(v) => st.setOptions({ vision_enhance: v })}
            title="Vision Prompt Enhancer (<Picture 1>)"
            sub="Inspects each character's real start frame to adapt pose, setting & timed beats with zero drift"
          />
          {st.env?.models.vision_writer_mode && (
            <span
              className={cx(
                "mt-0.5 shrink-0 rounded-full border px-1.5 py-[1px] text-[9.5px] font-mono",
                st.env.models.vision_writer_ready ? "border-good/40 bg-good/10 text-good" : "border-line text-dim",
              )}
            >
              {st.env.models.vision_writer_mode === "deepseek"
                ? "DeepSeek"
                : st.env.models.vision_writer_mode === "openrouter"
                  ? "OpenRouter"
                  : st.env.models.vision_writer_mode === "local"
                    ? "Local VLM"
                    : "Template"}
            </span>
          )}
        </div>
      </div>

      {/* 2b. Audio & Foley Engine (Anti-Crunch MMAudio 44kHz V2A) */}
      <div className="flex flex-col gap-2 rounded-lg border border-line bg-raised/35 p-2.5">
        <div className="flex items-center justify-between gap-1">
          <span className="lbl">Audio &amp; Foley Engine</span>
          {st.env && !st.env.models.mmaudio_nsfw && (
            <button
              type="button"
              onClick={() => {
                void fetchMmaudioNow()
                  .then(() => useJobs.getState().toast("Queued MMAudio NSFW 44kHz (~7 GB) for download right now.", "good"))
                  .catch((e) => useJobs.getState().toast((e as Error).message, "bad"));
              }}
              className="text-[10.5px] font-semibold text-accent hover:underline"
              title="Download MMAudio NSFW 44kHz (~7 GB) to replace H3's crunchy audio"
            >
              + Download MMAudio
            </button>
          )}
        </div>
        <Seg<H3AudioEngine>
          wrap
          value={st.options.audio_engine}
          onChange={(v) => st.setOptions({ audio_engine: v })}
          options={[
            { value: "mmaudio_nsfw", label: "MMAudio NSFW 44k" },
            { value: "mmaudio_base", label: "MMAudio Base" },
            { value: "h3_native", label: "H3 Native" },
            { value: "muted_hover", label: "Muted Hover" },
          ]}
        />
        {st.options.audio_engine !== "muted_hover" && (
          <Seg<H3VoiceMode>
            label="Voice & dialogue"
            value={st.options.voice_mode}
            onChange={(v) => st.setOptions({ voice_mode: v })}
            options={[
              { value: "nonverbal", label: "Non-Verbal" },
              { value: "foley_only", label: "Foley Only" },
              { value: "keep_source", label: "Keep <d>" },
            ]}
          />
        )}
        <Check
          checked={st.options.saliva_foley_boost}
          onChange={(v) => st.setOptions({ saliva_foley_boost: v })}
          title="Saliva strands & wet gurgling boost"
          sub="Adds translucent drool physics + close-mic wet slurping/gurgling sync on oral/cum/handjob waves"
        />
        <Check
          checked={st.options.multi_angle_cut}
          onChange={(v) => st.setOptions({ multi_angle_cut: v })}
          title="Add midpoint 2-angle close-up cut"
          sub="Appends a seamless [Shot 2] close-up angle shift on single-camera shots (keeps RefMod lock)"
        />
      </div>

      {/* 3. Cosplay Face & Motif Lock (Dual-Layer) */}
      <div className="flex flex-col gap-2 rounded-lg border border-accent/35 bg-accent/[.04] p-2.5">
        <div className="flex items-center gap-1.5 text-[12px] font-semibold text-ink">
          <Icon name="lock" size={13} className="text-accent" />
          Cosplay Face &amp; Motif Lock
        </div>
        <Check
          checked={st.options.motif_lock}
          onChange={(v) => st.setOptions({ motif_lock: v })}
          title="Inject cosplay motifs & ethnicity"
          sub="Fills {motif_lock}, {ethnicity_lock}, {hair_lock} from each character's curated UrGF DNA"
        />
        <Check
          checked={st.options.refmod_enabled}
          onChange={(v) => st.setOptions({ refmod_enabled: v })}
          title="Hardware Identity RefMod Lock"
          sub={
            st.env && !st.env.has_refmod
              ? "MiniMaxH3RefModExtract node not detected on this rental (prompt lock still active)"
              : "Feeds cover + clothed cutout into MiniMaxH3RefModExtract (background_retention=0)"
          }
        />
        {st.options.refmod_enabled && (
          <label className="flex items-center gap-2 text-[11.5px] text-muted">
            <span className="shrink-0">RefMod lock</span>
            <input
              type="range"
              min={0.7}
              max={1.0}
              step={0.05}
              value={st.options.refmod_retention}
              onChange={(e) => st.setOptions({ refmod_retention: Number(e.target.value) })}
              className="flex-1"
            />
            <span className="w-10 text-right font-mono text-ink">{Math.round(st.options.refmod_retention * 100)}%</span>
          </label>
        )}
        <Seg<H3EnvMode>
          label="Environment & lighting"
          value={st.options.env_mode}
          onChange={(v) => st.setOptions({ env_mode: v })}
          options={[
            { value: "match_anchor", label: "Match <Picture 1>" },
            { value: "char_world", label: "Character World" },
          ]}
        />
        <Seg<H3PartnerSkin>
          label="Partner skin parity"
          value={st.options.partner_skin}
          onChange={(v) => st.setOptions({ partner_skin: v })}
          options={[
            { value: "auto", label: "Auto" },
            { value: "white", label: "White" },
            { value: "bbc", label: "BBC" },
          ]}
        />
        <Check
          checked={st.options.first_block_cache}
          onChange={(v) => st.setOptions({ first_block_cache: v })}
          title="Adaptive EasyCache (0.12 / 0.15) & First-Block Cache"
          sub="0.12 on fast-motion V1–V5 (zero wet-skin smear), 0.15 on V6–V10 (Hover-V5 1.58× speedup)"
        />
        <Check
          checked={st.options.skip_existing}
          onChange={(v) => st.setOptions({ skip_existing: v })}
          title="Skip already-rendered clips on resume"
          sub="Never pays twice for clips already saved under studio/h3_waves/<slug>/<action>/"
        />
        <Check
          checked={st.options.use_portable}
          onChange={(v) => st.setOptions({ use_portable: v })}
          title="Portable de-identified prompts"
          sub="ON = 0 foreign traits/costumes; OFF = verbatim source prompt"
        />
      </div>

      {/* 4. Characters Picker */}
      <div className="flex flex-col gap-1.5">
        <div className="flex items-center justify-between gap-1">
          <span className="lbl">Characters ({st.selectedCharIds.length}/{pool.length})</span>
          <div className="flex gap-1 text-[11px]">
            <button type="button" onClick={() => st.setSelectedCharIds(cosplayIds)} className="text-accent hover:underline">Cosplay ({cosplayIds.length})</button>
            <span className="text-dim">·</span>
            <button type="button" onClick={() => st.setSelectedCharIds(realIds)} className="text-muted hover:text-ink">Real ({realIds.length})</button>
            <span className="text-dim">·</span>
            <button type="button" onClick={() => st.setSelectedCharIds([])} className="text-dim hover:text-bad">Clear</button>
          </div>
        </div>
        <div className="relative">
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter characters…"
            className="inset h-8 w-full border px-2.5 text-[12px] focus:border-accent focus:outline-none"
          />
        </div>
        <div className="flex max-h-[210px] flex-col gap-1 overflow-y-auto rounded border border-line bg-black/20 p-1.5">
          {filteredChars.map((c) => {
            const on = st.selectedCharIds.includes(c.id);
            const nm = c.site?.name || c.name;
            return (
              <label
                key={c.id}
                className={cx(
                  "flex cursor-pointer items-center gap-2 rounded px-1.5 py-1 text-[12px]",
                  on ? "bg-accent/15 text-ink" : "text-muted hover:bg-raised/40 hover:text-ink",
                )}
              >
                <input type="checkbox" checked={on} onChange={() => st.toggleChar(c.id)} />
                <span className="min-w-0 flex-1 truncate">{nm}</span>
                {isCosplayChar(c) && <span className="rounded bg-accent/15 px-1 text-[9.5px] text-accent">COS</span>}
              </label>
            );
          })}
          {!filteredChars.length && <span className="px-2 py-3 text-center text-[11.5px] text-dim">No matching characters</span>}
        </div>
      </div>

      {/* 5. Rental H3 Capability Badges */}
      {st.env && (
        <div className="flex flex-wrap gap-1 border-t border-line pt-2 text-[10.5px]">
          {[
            ["FL2VA", st.env.models.fl2va],
            ["Ref2VA", st.env.models.ref2va],
            ["Pika Flex", st.env.models.pika_flex_fl2va && st.env.models.pika_flex_ref2va],
            ["Eros β6", st.env.models.eros],
            ["FP16 VAE", st.env.models.vae_fp16],
            ["RefMod", st.env.has_refmod],
            ["EasyCache", st.env.has_easycache],
            ["FB-Cache", st.env.has_fbc],
            ["MMAudio NSFW", st.env.models.mmaudio_nsfw],
            ["FlashVSR+ 2×", st.env.models.flashvsr_turbo],
            ["Kitchen INT8", st.env.has_fast_attn],
            ["Realism LoRA", st.env.models.realism_lora],
            [`H3 LoRAs ${st.env.models.h3_wave_loras_installed ?? 0}/${st.env.models.h3_wave_loras_total ?? 12}`, st.env.models.h3_wave_loras_ready],
          ].map(([lbl, ok]) => (
            <span
              key={String(lbl)}
              className={cx(
                "rounded-full border px-2 py-[1px]",
                ok ? "border-good/35 bg-good/10 text-good" : "border-line text-dim",
              )}
            >
              {ok ? "✓ " : "○ "}
              {String(lbl)}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

/** Main workspace canvas for Batch → Videos → Action Waves */
export function H3VideoWaveWorkspace() {
  const st = useH3VideoWaves();
  const chars = useCharacters(useShallow((s) => s.list.filter(isAdult)));
  const toast = useJobs((s) => s.toast);
  const [expandedShot, setExpandedShot] = useState<string>("");

  const wave = st.waves.find((w) => w.id === st.selectedWaveId);

  // Poll active H3 wave run every 2s
  useEffect(() => {
    const run = st.activeRun;
    if (!run || (run.status !== "running" && run.status !== "paused")) return;
    const t = window.setInterval(() => void st.pollRun(run.id), 2200);
    return () => window.clearInterval(t);
  }, [st.activeRun?.id, st.activeRun?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  // Auto-refresh resolved prompt & anchor preview when wave / preview char / shot / motif options change
  useEffect(() => {
    if (!st.selectedWaveId || !st.previewShotId) return;
    const t = window.setTimeout(() => void st.refreshPreview(), 180);
    return () => window.clearTimeout(t);
  }, [
    st.selectedWaveId,
    st.previewCharId,
    st.previewShotId,
    st.selectedCharIds[0],
    st.options.motif_lock,
    st.options.env_mode,
    st.options.voice_mode,
    st.options.saliva_foley_boost,
    st.options.multi_angle_cut,
    st.options.use_portable,
    st.options.partner_skin,
    st.globalPrefix,
    st.globalSuffix,
  ]); // eslint-disable-line react-hooks/exhaustive-deps

  const visibleShots = useMemo(() => {
    if (!wave) return [];
    return wave.shots.filter((s) => {
      if (st.shotFilter === "flagship") return s.recommended;
      if (st.shotFilter === "multi_angle") return s.singleGirlReady && Boolean(s.isMultiAngle);
      if (st.shotFilter === "single") return s.singleGirlReady;
      if (st.shotFilter === "deooeo") return s.isDeooeo;
      if (st.shotFilter === "workflow") return s.hasComfyWorkflow;
      return true;
    });
  }, [wave, st.shotFilter]);

  const sendShotToAnimate = (sh: H3VideoShot, resolvedText?: string) => {
    const prompt = resolvedText || st.shotPromptOverrides[sh.id] || (st.options.use_portable ? sh.portablePrompt : sh.readyPrompt);
    useSettings.getState().set("animate", {
      mode: "i2v",
      prompt,
      seconds: Math.max(3, Math.min(15, sh.durationSec || 10)),
      plan: false,
      music: "none",
    });
    useSettings.getState().setTab("animate");
    toast(`Sent “${sh.title}” (${sh.durationSec}s) to 05 Animate with motif-locked prompt.`, "good");
  };

  if (!wave) {
    return (
      <div className="card border border-line p-6 text-center text-[13px] text-muted">
        {st.loading ? "Loading 10 MiniMax H3 Video Action Waves…" : st.loadError || "No H3 video waves loaded."}
      </div>
    );
  }

  const run = st.activeRun;
  const pct = run && run.total_shots > 0 ? Math.round((run.done_shots / run.total_shots) * 100) : 0;
  const previewCharPool = st.selectedCharIds.length
    ? chars.filter((c) => st.selectedCharIds.includes(c.id))
    : chars.slice(0, 50);

  return (
    <div className="flex flex-col gap-3">
      {/* Live Run Monitor */}
      {run && (
        <div className="card flex flex-col gap-2.5 border border-accent/45 p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div className="micro text-accent">
                LIVE H3 VIDEO RUN · {run.status.toUpperCase()} · {run.done_shots}/{run.total_shots} CLIPS ({pct}%)
              </div>
              <div className="text-[13px] font-semibold text-ink">{run.wave_name} — {run.stage_detail || run.stage}</div>
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              {(run.speed_badges ?? []).map((b) => (
                <span key={b} className="rounded-full border border-line bg-black/25 px-2 py-0.5 text-[10.5px] text-muted">{b}</span>
              ))}
              {run.status !== "running" && run.status !== "paused" && (
                <Btn small onClick={st.clearRun}>Dismiss</Btn>
              )}
            </div>
          </div>
          <div className="h-2 overflow-hidden rounded-full bg-raised2">
            <div className={cx("h-full transition-[width]", run.status === "error" ? "bg-bad" : "bg-accent")} style={{ width: `${pct}%` }} />
          </div>
          <div className="flex flex-wrap gap-1.5">
            {run.chars.map((c) => (
              <span
                key={c.id}
                title={c.error || c.step}
                className={cx(
                  "rounded border px-2 py-0.5 text-[11.5px]",
                  c.status === "done" ? "border-good/40 bg-good/10 text-good"
                    : c.status === "error" ? "border-bad/40 bg-bad/10 text-bad"
                    : c.status === "running" ? "border-accent/50 bg-accent/10 text-ink"
                    : "border-line text-dim",
                )}
              >
                {c.name}: {c.done_shots}/{c.total_shots} {c.step && c.status === "running" ? `· ${c.step}` : ""}
              </span>
            ))}
          </div>
          {!!run.recent_outputs?.length && (
            <div className="flex gap-2 overflow-x-auto pt-1">
              {run.recent_outputs.slice(-8).reverse().map((out, idx) => (
                <button
                  key={`${out.filename}_${idx}`}
                  type="button"
                  onClick={() => openViewer([{ url: viewUrl(out), kind: "video", label: `${out.char} · ${out.title || out.ftag}` }], 0)}
                  className="press group relative h-28 w-20 shrink-0 overflow-hidden rounded border border-line bg-black hover:border-accent"
                  title={`${out.char} · ${out.ftag}`}
                >
                  <video src={viewUrl(out)} muted loop playsInline autoPlay className="h-full w-full object-cover" />
                  <span className="absolute inset-x-0 bottom-0 truncate bg-black/75 px-1 py-0.5 text-[9.5px] text-ink">
                    {out.char}
                  </span>
                </button>
              ))}
            </div>
          )}
          {!!run.log?.length && (
            <pre className="max-h-24 overflow-y-auto rounded bg-black/40 p-2 font-mono text-[10.5px] leading-snug text-muted">
              {run.log.slice(-8).join("\n")}
            </pre>
          )}
        </div>
      )}

      {/* Wave Summary Banner + Wave A-F Anchor Mapping */}
      <div className="card flex flex-col gap-2 border border-line p-3.5">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <div className="flex items-center gap-2">
              <span className="rounded bg-accent/15 px-2 py-0.5 font-mono text-[11px] font-semibold text-accent">{wave.badge}</span>
              <h3 className="text-[15px] font-semibold text-ink">{wave.name}</h3>
              <span className="rounded-full border border-line px-2 py-0.5 text-[10.5px] text-muted">
                {wave.shotCount} total · {wave.singleGirlReadyCount} 1-girl EN · {wave.deooeoCount} Deooeo · {wave.workflowCount} workflows
              </span>
            </div>
            <p className="mt-1 text-[12.5px] text-muted">{wave.summary}</p>
          </div>
          <div className="flex flex-wrap gap-1 text-[10.5px]">
            {wave.anchorFtags.slice(0, 6).map((ft) => (
              <span key={ft} className="rounded border border-line bg-black/25 px-1.5 py-0.5 font-mono text-dim">{ft}</span>
            ))}
          </div>
        </div>
        {/* Active Scraped Deooeo H3 LoRA Stack for this Wave */}
        {(() => {
          const activeLoras = (st.options.engine === "fast_eros" ? wave.fastRecipe?.loras : wave.heroRecipe?.loras) ?? [];
          const showSaliva = st.options.engine !== "fast_eros" && st.options.saliva_foley_boost && Boolean(wave.salivaExtraLora);
          return (
            <div className="flex flex-wrap items-center gap-1.5 border-t border-line/60 pt-2 text-[10.5px]">
              <span className="font-mono text-[10px] uppercase tracking-wide text-dim">
                {st.options.engine === "fast_eros" ? "Eros LoRAs:" : "Deooeo LoRA Stack:"}
              </span>
              {activeLoras.map((lr) => (
                <span
                  key={lr.name}
                  title={lr.note || lr.name}
                  className="rounded-full border border-accent/30 bg-accent/10 px-2 py-[1px] font-mono text-ink"
                >
                  {lr.name.split("/").pop()?.replace(/\.safetensors$/i, "")}@{lr.strength}
                  {lr.trigger ? ` (${lr.trigger})` : ""}
                </span>
              ))}
              {showSaliva && wave.salivaExtraLora && (
                <span
                  title={wave.salivaExtraLora.note || wave.salivaExtraLora.name}
                  className="rounded-full border border-cyan/35 bg-cyan/10 px-2 py-[1px] font-mono text-cyan"
                >
                  +{wave.salivaExtraLora.name.split("/").pop()?.replace(/\.safetensors$/i, "")}@{wave.salivaExtraLora.strength} (saliva)
                </span>
              )}
              <span className="ml-auto rounded-full border border-good/35 bg-good/10 px-2 py-[1px] font-mono text-[10px] text-good">
                Zero Music · Sound Only
              </span>
            </div>
          );
        })()}
        <div className="grid grid-cols-2 gap-2">
          <input
            value={st.globalPrefix}
            onChange={(e) => st.setGlobalPrefix(e.target.value)}
            placeholder="Optional global prefix after [Shot 1] (e.g. handheld smartphone camera micro-shake)"
            className="inset h-8 border px-2.5 text-[12px] focus:border-accent focus:outline-none"
          />
          <input
            value={st.globalSuffix}
            onChange={(e) => st.setGlobalSuffix(e.target.value)}
            placeholder="Optional global suffix before soundscape (never add negative/Avoid words!)"
            className="inset h-8 border px-2.5 text-[12px] focus:border-accent focus:outline-none"
          />
        </div>
      </div>

      {/* Live Cosplay Motif + Anchor Still + RefMod Lock Preview */}
      <div className="card flex flex-col gap-2.5 border border-line p-3.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="micro text-accent">LIVE COSPLAY MOTIF &amp; ANCHOR PREVIEW</span>
          <DropSelect
            value={st.previewCharId || previewCharPool[0]?.id || ""}
            onChange={(e) => st.setPreviewTarget(e.target.value, undefined)}
            className="inset h-8 border px-2 text-[12px]"
          >
            <option value="">(Generic preview — no character)</option>
            {previewCharPool.map((c) => (
              <option key={c.id} value={c.id}>{c.site?.name || c.name}</option>
            ))}
          </DropSelect>
          <DropSelect
            value={st.previewShotId}
            onChange={(e) => st.setPreviewTarget(undefined, e.target.value)}
            className="inset h-8 max-w-[280px] border px-2 text-[12px]"
          >
            {wave.shots.map((s) => (
              <option key={s.id} value={s.id}>{s.slot}. {s.title} ({s.durationSec}s)</option>
            ))}
          </DropSelect>
          {st.previewData && (
            <div className="ml-auto flex items-center gap-1.5">
              <Btn small onClick={() => copyText(st.previewData!.resolved_prompt, "Resolved H3 prompt copied")}>
                <Icon name="script" size={13} /> Copy prompt
              </Btn>
              <Btn
                small
                onClick={() => {
                  const sh = wave.shots.find((x) => x.id === st.previewShotId) ?? wave.shots[0];
                  if (sh) sendShotToAnimate(sh, st.previewData!.resolved_prompt);
                }}
              >
                <Icon name="arrow" size={13} /> Send to 05 Animate
              </Btn>
            </div>
          )}
        </div>

        {st.previewData && (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-[220px_1fr]">
            <div className="flex flex-col gap-2 rounded border border-line bg-black/25 p-2 text-[11.5px]">
              <div className="flex items-center justify-between">
                <span className="font-semibold text-ink">&lt;Picture 1&gt; Anchor</span>
                <span className={cx("rounded px-1.5 py-[1px] font-mono text-[10px]", st.previewData.anchor_source === "wave_set_still" || st.previewData.anchor_source === "live_cover" ? "bg-good/15 text-good" : "bg-accent/15 text-accent")}>
                  {st.previewData.anchor_source}
                </span>
              </div>
              {st.previewData.anchor ? (
                <img
                  src={thumbUrl(st.previewData.anchor, 320)}
                  alt=""
                  className="h-36 w-full rounded border border-line object-cover"
                />
              ) : (
                <div className="flex h-24 items-center justify-center rounded border border-dashed border-line text-dim">
                  Pick a character to check anchor
                </div>
              )}
              {st.previewData.char_dna.keep_always && (
                <div className="rounded border border-accent/30 bg-accent/10 p-1.5 text-[11px] leading-snug text-ink">
                  <span className="font-semibold text-accent">Locked Motifs: </span>
                  {st.previewData.char_dna.keep_always}
                </div>
              )}
              {!!st.previewData.refmod_refs?.length && (
                <div>
                  <div className="mb-1 text-[10.5px] text-dim">
                    RefMod Face/Cosplay Lock ({st.previewData.refmod_refs.length} ref{st.previewData.refmod_refs.length === 1 ? "" : "s"} · bg=0)
                  </div>
                  <div className="flex gap-1.5">
                    {st.previewData.refmod_refs.map((rf, i) => (
                      <div key={i} className="relative h-14 w-11 overflow-hidden rounded border border-line">
                        <img src={thumbUrl(rf, 160)} alt="" className="h-full w-full object-cover" />
                        <span className="absolute inset-x-0 bottom-0 truncate bg-black/75 px-0.5 text-center text-[8.5px] text-ink">
                          {rf.role || "ref"}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
            <div className="flex flex-col gap-2">
              <pre className="max-h-[210px] overflow-y-auto whitespace-pre-wrap rounded border border-line bg-black/35 p-2.5 font-mono text-[11px] leading-relaxed text-ink">
                {st.previewBusy ? "Resolving cosplay motifs & anchor…" : st.previewData.resolved_prompt}
              </pre>
              {st.previewData.mmaudio_prompt && st.options.audio_engine !== "muted_hover" && (
                <div className="rounded border border-good/30 bg-good/[.05] p-2 font-mono text-[10.5px] leading-snug">
                  <div>
                    <span className="font-semibold text-good">MMAudio 44kHz Foley: </span>
                    <span className="text-ink">{st.previewData.mmaudio_prompt}</span>
                  </div>
                  <div className="mt-1 text-dim">
                    <span className="font-semibold text-bad">Anti-Crunch Negative: </span>
                    {st.previewData.mmaudio_negative}
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Shot Filter Toolbar */}
      <div className="flex flex-wrap items-center gap-1.5">
        {([
          ["flagship", `Flagship (${wave.recommendedCount})`],
          ["multi_angle", `Multi-Angle (${wave.shots.filter((s) => s.singleGirlReady && s.isMultiAngle).length})`],
          ["single", `1-Girl EN (${wave.singleGirlReadyCount})`],
          ["deooeo", `Deooeo (${wave.deooeoCount})`],
          ["workflow", `Has Workflow (${wave.workflowCount})`],
          ["all", `All (${wave.shotCount})`],
        ] as [ShotFilter, string][]).map(([k, lbl]) => (
          <button
            key={k}
            type="button"
            onClick={() => st.setShotFilter(k)}
            className={cx("press tag-btn !h-7 !px-2.5 !text-[11.5px]", st.shotFilter === k && "on")}
          >
            {lbl}
          </button>
        ))}
        <div className="ml-auto flex items-center gap-2 text-[11.5px]">
          <button
            type="button"
            onClick={() => st.setSelectedShotIds(visibleShots.map((s) => s.id))}
            className="text-accent hover:underline"
          >
            Select visible ({visibleShots.length})
          </button>
          <span className="text-dim">·</span>
          <button type="button" onClick={() => st.setSelectedShotIds([])} className="text-muted hover:text-bad">
            Clear
          </button>
        </div>
      </div>

      {/* Shot Checklist Cards */}
      <div className="grid grid-cols-1 gap-2 xl:grid-cols-2">
        {visibleShots.map((sh) => {
          const checked = st.selectedShotIds.includes(sh.id);
          const open = expandedShot === sh.id;
          const edited = st.shotPromptOverrides[sh.id];
          return (
            <div
              key={sh.id}
              className={cx(
                "card flex flex-col gap-2 border p-3 transition-colors",
                checked ? "border-accent/55 bg-accent/[.04]" : "border-line hover:border-[#3a3e46]",
              )}
            >
              <div className="flex items-start gap-2">
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={() => st.toggleShot(sh.id)}
                  className="mt-1"
                />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="font-mono text-[11px] text-dim">#{String(sh.slot).padStart(2, "0")}</span>
                    <span className="text-[13px] font-semibold text-ink">{sh.title}</span>
                    <span className="rounded bg-raised2 px-1.5 py-[1px] font-mono text-[10.5px] text-accent">
                      {sh.durationSec}s · {h3Frames(sh.durationSec)}f
                    </span>
                  </div>
                  <div className="mt-1 flex flex-wrap gap-1 text-[10.5px]">
                    {sh.recommended && <span className="rounded-full bg-good/15 px-1.5 py-[1px] text-good">★ Flagship</span>}
                    {sh.isMultiAngle && <span className="rounded-full bg-cyan/15 px-1.5 py-[1px] text-cyan">Multi-Angle</span>}
                    {sh.isDeooeo && <span className="rounded-full bg-accent/15 px-1.5 py-[1px] text-accent">Deooeo</span>}
                    {sh.hasComfyWorkflow && <span className="rounded-full border border-line px-1.5 py-[1px] text-ink">Comfy WF</span>}
                    {!sh.singleGirlReady && (
                      <span className="rounded-full bg-hot/15 px-1.5 py-[1px] text-hot">
                        {sh.isMultiSubject ? "Multi-subject" : "Non-EN"}
                      </span>
                    )}
                    <span className="rounded-full border border-line px-1.5 py-[1px] text-dim">
                      {sh.creator} · ♥ {sh.collectedCount}
                    </span>
                    {sh.foreignLeakCount === 0 && (
                      <span className="rounded-full border border-good/30 px-1.5 py-[1px] text-good">0 leaks</span>
                    )}
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-1">
                  <button
                    type="button"
                    onClick={() => st.setPreviewTarget(undefined, sh.id)}
                    title="Preview with character motifs"
                    className="press rounded border border-line px-1.5 py-0.5 text-[11px] text-muted hover:border-accent hover:text-ink"
                  >
                    Preview
                  </button>
                  <button
                    type="button"
                    onClick={() => sendShotToAnimate(sh)}
                    title="Load into 05 Animate"
                    className="press rounded border border-line px-1.5 py-0.5 text-[11px] text-accent hover:border-accent"
                  >
                    Animate
                  </button>
                  <button
                    type="button"
                    onClick={() => setExpandedShot(open ? "" : sh.id)}
                    className="press p-1 text-dim hover:text-ink"
                    aria-label="Toggle prompt"
                  >
                    <Icon name="chev" size={14} className={cx("transition-transform", open && "rotate-180")} />
                  </button>
                </div>
              </div>
              {open && (
                <div className="flex flex-col gap-1.5 border-t border-line pt-2">
                  <div className="flex flex-wrap items-center justify-between gap-1 text-[11px] text-dim">
                    <span>Portable Motif-Locked Prompt (editable for this run)</span>
                    <div className="flex gap-2">
                      {edited !== undefined && (
                        <button
                          type="button"
                          onClick={() => {
                            const next = { ...st.shotPromptOverrides };
                            delete next[sh.id];
                            useH3VideoWaves.setState({ shotPromptOverrides: next });
                          }}
                          className="text-muted hover:text-ink"
                        >
                          Reset
                        </button>
                      )}
                      {sh.civitaiUrl && (
                        <a href={sh.civitaiUrl} target="_blank" rel="noreferrer" className="text-accent hover:underline">
                          CivitAI #{sh.civitaiId} ↗
                        </a>
                      )}
                    </div>
                  </div>
                  <textarea
                    rows={7}
                    value={edited ?? sh.portablePrompt}
                    onChange={(e) => st.setShotPrompt(sh.id, e.target.value)}
                    className="inset w-full resize-y border p-2 font-mono text-[11px] leading-relaxed focus:border-accent focus:outline-none"
                  />
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
