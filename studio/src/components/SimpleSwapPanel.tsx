import { useState } from "react";
import { buildDescribeCharacter, buildNeutralCutout } from "../lib/graphs";
import { h3FramesFloor, h3SizeFor } from "../lib/models";
import { useJobs, waitForJob } from "../lib/jobs";
import { BFS_SWAP_PRESETS, newSeed, type AnimateS, type BfsSwapPreset } from "../lib/settings";
import { useTray, type Media } from "../lib/tray";
import { makeRef, type Ref } from "../lib/work";
import { CharacterPicker } from "../tabs/Prompt";
import { Btn, Icon, Slot, cx } from "./ui";

export interface SimpleSwapPanelProps {
  a: AnimateS;
  set: (p: Partial<AnimateS>) => void;
  refs: Ref[];
  onRefsChange: (next: Ref[]) => void;
  swapCharName?: string;
  flashvsrReady: boolean;
  onDownloadFlashvsr: () => void;
  splitCards: number;
}

/** Guided 3-step TikTok / Reference Video Character Swap UI:
 *  Step 1: Drop Photo (or pick Character) -> Instant 1-click #808080 BiRefNet Cutout Preview (+ Auto-Describe)
 *  Step 2: Drop Reference Video (<= 15 s) -> Trim + exact 17k+5 frame count + original audio
 *  Step 3: Pick Speed/Quality Preset (Fast 8st / Balanced 14st+Cache / Hero 20st+Cache / Max Pure) + FlashVSR+ 2x */
export function SimpleSwapPanel({
  a, set, refs, onRefsChange, swapCharName, flashvsrReady, onDownloadFlashvsr, splitCards,
}: SimpleSwapPanelProps) {
  const run = useJobs((s) => s.run);
  const toast = useJobs((s) => s.toast);
  const [cutBusy, setCutBusy] = useState(false);
  const [descBusy, setDescBusy] = useState(false);
  const [cutPreview, setCutPreview] = useState<{ srcName: string; media: Media } | null>(null);
  const [showAdv, setShowAdv] = useState(false);

  const pics = refs.filter((r) => r.media.kind === "image");
  const primaryPic = pics[0] ?? null;
  const vidRef = refs.find((r) => r.media.kind === "video") ?? null;

  const rawPreset = a.swapBfsPreset ?? (a.swapBfsTurbo ? "fast8" : "balanced14");
  const presetId: BfsSwapPreset = rawPreset in BFS_SWAP_PRESETS ? rawPreset : "hero20";
  const preset = BFS_SWAP_PRESETS[presetId];
  const mp = a.swapBfsMp ?? preset.defaultMp;

  const vidDur = vidRef?.media.duration ?? vidRef?.end ?? 0;
  const start = Math.max(0, vidRef?.start ?? 0);
  const rawEnd = vidRef ? Math.min(vidDur || vidRef.end || 5, vidRef.end > start ? vidRef.end : vidDur || 5) : 0;
  const span = Math.max(0, Math.min(15, rawEnd - start));
  const snappedFrames = vidRef ? h3FramesFloor(Math.max(0.5, span)) : 0;
  const ratio = vidRef?.media.width && vidRef?.media.height ? vidRef.media.width / vidRef.media.height : 9 / 16;
  const outSize = h3SizeFor(ratio, mp);

  const setPrimaryPhoto = (m: Media | null) => {
    setCutPreview(null);
    const keepVids = refs.filter((r) => r.media.kind === "video");
    if (!m) {
      onRefsChange(keepVids);
      return;
    }
    // Switching back to a raw photo re-enables auto-cutout by default
    set({ swapBfsCutout: true });
    onRefsChange([makeRef(m), ...keepVids]);
  };

  const setGuideVideo = (m: Media | null) => {
    const keepPics = refs.filter((r) => r.media.kind === "image");
    if (!m) {
      onRefsChange(keepPics);
      return;
    }
    const r = makeRef(m);
    if (m.duration && m.duration > 15) r.end = 15;
    onRefsChange([...keepPics, r]);
  };

  const patchVideo = (p: Partial<Ref>) => {
    if (!vidRef) return;
    onRefsChange(refs.map((r) => (r.id === vidRef.id ? { ...r, ...p } : r)));
  };

  /** 1-click neutral #808080 BiRefNet cutout preview (~3 s): replaces the working photo with the verified cutout
   *  and disables redundant re-cutting during the video pass! */
  const previewCutoutNow = async () => {
    if (!primaryPic || cutBusy) return;
    setCutBusy(true);
    try {
      const g = buildNeutralCutout(primaryPic.media.name, "studio/cutouts/swap_cutout");
      const job = await run("animate", "Preview #808080 cutout", g, "edit:cutout", { quiet: true, front: true });
      const done = await waitForJob(job.id);
      const out = done.outputs.find((o) => o.kind === "image");
      if (done.status !== "done" || !out) throw new Error(done.error || "Cutout failed");
      const item = useTray.getState().addOutput({ filename: out.filename, subfolder: out.subfolder, type: out.type }, `${primaryPic.label || "character"} (cutout)`);
      if (!item) throw new Error("Cutout saved, but tray failed to register it");
      const media = await useTray.getState().asMedia(item.id);
      setCutPreview({ srcName: primaryPic.media.name, media });
      // Swap into refs cleanly so Make Video skips BiRefNet and uses this exact verified cutout!
      const next = refs.map((r) => (r.id === primaryPic.id ? { ...r, media } : r));
      onRefsChange(next);
      set({ swapBfsCutout: false });
      toast("Cutout ready (#808080 neutral grey). Inspect it above, then press Make video.", "good");
    } catch (e) {
      toast(`Cutout failed: ${(e as Error).message}`, "bad");
    } finally {
      setCutBusy(false);
    }
  };

  /** 1-click local vision look description for raw uploaded photos (no saved character needed) */
  const autoDescribePhoto = async () => {
    if (!primaryPic || descBusy) return;
    setDescBusy(true);
    try {
      const g = buildDescribeCharacter(primaryPic.media.name, newSeed());
      const job = await run("animate", "Read character look", g, "prompt:0v", { quiet: true, front: true });
      const done = await waitForJob(job.id);
      const raw = done.texts.character ?? "";
      if (done.status !== "done" || !raw.trim()) throw new Error(done.error || "Vision reader returned empty text");
      const s = raw.indexOf("{"), e = raw.lastIndexOf("}");
      const parsed = s >= 0 && e > s ? JSON.parse(raw.slice(s, e + 1)) : {};
      const gender = parsed.gender === "male" ? "Male" : parsed.gender === "female" ? "Female" : "Adult woman";
      const line = [
        gender,
        parsed.ethnicity,
        parsed.hair && `${parsed.hair} hair`,
        parsed.eyes && `${parsed.eyes} eyes`,
        parsed.body,
        parsed.outfit,
        parsed.details,
      ].filter(Boolean).join(", ");
      if (!line) throw new Error("Could not parse character attributes");
      set({ swapBfsDetails: line });
      toast("Auto-filled character look from photo for tighter face & outfit lock.", "good");
    } catch (e) {
      toast(`Auto-describe failed: ${(e as Error).message}`, "bad");
    } finally {
      setDescBusy(false);
    }
  };

  const applyPreset = (id: BfsSwapPreset) => {
    const pr = BFS_SWAP_PRESETS[id];
    set({ swapBfsPreset: id, swapBfsTurbo: pr.turbo, swapBfsMp: pr.defaultMp });
  };

  const isVerifiedCutout = !!(cutPreview && primaryPic && cutPreview.media.name === primaryPic.media.name) || a.swapBfsCutout === false;

  return (
    <div className="flex flex-col gap-3">
      {/* STEP 1 + STEP 2 SIDE-BY-SIDE CARDS */}
      <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
        {/* STEP 1: CHARACTER PHOTO -> CUTOUT */}
        <div className="flex flex-col gap-2 rounded-lg border border-line bg-raised p-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="flex items-center gap-1.5 text-[12.5px] font-semibold text-ink">
              <span className="inline-flex h-5 w-5 items-center justify-center rounded-full bg-accent/20 font-mono text-[11px] text-accent">1</span>
              Character Photo & Cutout
            </span>
            {swapCharName && <span className="rounded bg-accent/15 px-1.5 py-0.5 text-[10.5px] font-medium text-accent">{swapCharName}</span>}
          </div>

          <CharacterPicker refs={refs} singleFront onChange={onRefsChange} />

          <Slot
            className="h-44"
            value={primaryPic?.media ?? null}
            onChange={setPrimaryPhoto}
            accept={["image"]}
            label="Drop character photo"
            hint="drag any photo, pick above, or paste URL"
          />

          <div className="flex flex-wrap items-center gap-1.5">
            <Btn
              className="flex-1 text-[11.5px]"
              disabled={!primaryPic || cutBusy}
              onClick={previewCutoutNow}
              title="Runs BiRefNetRMBG on neutral #808080 grey (~3 s) so you can inspect the exact cutout before rendering video"
            >
              <Icon name="scissors" size={13} />
              {cutBusy ? "Cutting out…" : isVerifiedCutout ? "Re-cut #808080" : "Preview cutout (~3s)"}
            </Btn>
            {!swapCharName && (
              <Btn
                className="text-[11.5px]"
                disabled={!primaryPic || descBusy}
                onClick={autoDescribePhoto}
                title="Reads hair, eyes, body, and outfit from your uploaded photo into body_swap:"
              >
                <Icon name="sparkle" size={13} />
                {descBusy ? "Reading…" : "Auto-look"}
              </Btn>
            )}
          </div>

          <div className="flex items-center justify-between text-[11px] text-muted">
            <label className="flex cursor-pointer items-center gap-1.5">
              <input
                type="checkbox"
                checked={a.swapBfsCutout !== false}
                onChange={(e) => set({ swapBfsCutout: e.target.checked })}
              />
              <span>Auto-cutout on run (#808080)</span>
            </label>
            <span className={cx("font-mono text-[10.5px]", isVerifiedCutout ? "text-emerald-400" : "text-dim")}>
              {cutPreview && primaryPic && cutPreview.media.name === primaryPic.media.name
                ? "✓ cutout locked"
                : a.swapBfsCutout !== false ? "auto at run" : "raw bg"}
            </span>
          </div>
        </div>

        {/* STEP 2: REFERENCE VIDEO (TIKTOK / DANCE) */}
        <div className="flex flex-col gap-2 rounded-lg border border-line bg-raised p-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="flex items-center gap-1.5 text-[12.5px] font-semibold text-ink">
              <span className="inline-flex h-5 w-5 items-center justify-center rounded-full bg-accent/20 font-mono text-[11px] text-accent">2</span>
              Reference Dance Video
            </span>
            {vidRef && (
              <span className="font-mono text-[10.5px] text-accent">
                {outSize.width}×{outSize.height} · {snappedFrames}f ({(snappedFrames / 24).toFixed(1)}s)
              </span>
            )}
          </div>

          <Slot
            className="h-44"
            value={vidRef?.media ?? null}
            onChange={setGuideVideo}
            accept={["video"]}
            label="Drop TikTok / dance video"
            hint="MP4 / WebM / MOV · up to 15 s"
          />

          {vidRef ? (
            <div className="flex flex-col gap-1.5 text-[11.5px]">
              <div className="flex justify-between text-muted">
                <span>Trim {start.toFixed(1)} to {rawEnd.toFixed(1)} s</span>
                <span className={rawEnd - start > 15.05 ? "text-amber-400" : "text-ink"}>
                  {span.toFixed(1)} s {rawEnd - start > 15.05 ? "(capped at 15 s)" : ""}
                </span>
              </div>
              <div className="relative h-5">
                <div className="absolute inset-x-0 top-2 h-1 rounded bg-raised2" />
                <div
                  className="absolute top-2 h-1 rounded bg-accent"
                  style={{ left: `${(start / Math.max(0.5, vidDur)) * 100}%`, right: `${100 - (rawEnd / Math.max(0.5, vidDur)) * 100}%` }}
                />
                <input
                  type="range" min={0} max={Math.max(0.5, vidDur)} step={0.1} value={start}
                  aria-label="Video start"
                  onChange={(e) => patchVideo({ start: Math.min(Number(e.target.value), rawEnd - 0.5) })}
                  className="dual absolute inset-0 w-full"
                />
                <input
                  type="range" min={0} max={Math.max(0.5, vidDur)} step={0.1} value={rawEnd}
                  aria-label="Video end"
                  onChange={(e) => patchVideo({ end: Math.max(Number(e.target.value), start + 0.5) })}
                  className="dual absolute inset-0 w-full"
                />
              </div>
              <label className="flex cursor-pointer items-center gap-1.5 text-[11px] text-muted">
                <input
                  type="checkbox"
                  checked={a.swapBfsAudio !== false}
                  disabled={vidRef.media.has_audio === false}
                  onChange={(e) => set({ swapBfsAudio: e.target.checked })}
                />
                <span>Keep original TikTok audio {vidRef.media.has_audio === false && "(clip has no audio)"}</span>
              </label>
            </div>
          ) : (
            <p className="text-[11px] leading-snug text-dim">
              Drop any solo dance or movement clip. Her motion, timing, camera shake, room, and original music carry straight over with zero mask halos.
            </p>
          )}
        </div>
      </div>

      {/* STEP 3: SPEED & QUALITY PRESET */}
      <div className="flex flex-col gap-2 rounded-lg border border-line bg-raised p-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="flex items-center gap-1.5 text-[12.5px] font-semibold text-ink">
            <span className="inline-flex h-5 w-5 items-center justify-center rounded-full bg-accent/20 font-mono text-[11px] text-accent">3</span>
            Speed & Quality Preset
          </span>
          <div className="flex items-center gap-2 text-[11px]">
            {splitCards > 1 && <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-mono text-emerald-400">Raylight {splitCards}× GPUs</span>}
            <label className="flex cursor-pointer items-center gap-1.5 text-muted" title="1-step temporal diffusion 2x super-resolution + wavelet color-fix (turns 576x1024 into crisp 2K in ~18s, zero 2D GAN flicker)">
              <input
                type="checkbox"
                checked={!!a.swapBfsFlashVsr}
                onChange={(e) => set({ swapBfsFlashVsr: e.target.checked })}
              />
              <span className="text-ink">FlashVSR+ 2× (2K)</span>
            </label>
            {a.swapBfsFlashVsr && !flashvsrReady && (
              <button
                type="button"
                onClick={onDownloadFlashvsr}
                className="rounded border border-accent bg-accent/15 px-1.5 py-0.5 text-[10.5px] font-medium text-accent hover:bg-accent/25"
              >
                Download 7 GB
              </button>
            )}
          </div>
        </div>

        <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-4">
          {(Object.keys(BFS_SWAP_PRESETS) as BfsSwapPreset[]).map((id) => {
            const pr = BFS_SWAP_PRESETS[id];
            const active = presetId === id;
            return (
              <button
                key={id}
                type="button"
                onClick={() => applyPreset(id)}
                title={pr.summary}
                className={cx(
                  "flex flex-col items-start rounded-md border px-2.5 py-2 text-left transition",
                  active ? "border-accent bg-accent/15 text-ink" : "border-line bg-black/20 text-muted hover:border-line/80 hover:text-ink",
                )}
              >
                <span className="text-[12px] font-semibold">{pr.label}</span>
                <span className={cx("mt-0.5 font-mono text-[10px]", active ? "text-accent" : "text-dim")}>{pr.badge}</span>
              </button>
            );
          })}
        </div>
        <div className="flex items-center justify-between gap-2 text-[11px] text-dim">
          <span>{preset.summary}</span>
          <button
            type="button"
            onClick={() => setShowAdv((v) => !v)}
            className="shrink-0 text-accent hover:underline"
          >
            {showAdv ? "Hide tuning" : "Tuning & target ▾"}
          </button>
        </div>

        {showAdv && (
          <div className="mt-1 grid grid-cols-1 gap-2 border-t border-line pt-2 text-[11.5px] sm:grid-cols-3">
            <label className="flex flex-col gap-1 text-muted">
              <span>Output size</span>
              <select
                value={mp}
                onChange={(e) => set({ swapBfsMp: Number(e.target.value) })}
                className="h-8 rounded border border-line bg-black/30 px-2 text-ink"
              >
                <option value={0.4}>Draft 0.4 MP (fastest)</option>
                <option value={0.6}>Good 0.6 MP (576×1024)</option>
                <option value={0.75}>Sharp 0.75 MP (640×1152)</option>
                <option value={0.98}>Full 1.0 MP (736×1280)</option>
              </select>
            </label>
            <label className="flex flex-col gap-1 text-muted">
              <span>Swap LoRA strength</span>
              <select
                value={a.swapBfsStrength ?? 1}
                onChange={(e) => set({ swapBfsStrength: Number(e.target.value) })}
                className="h-8 rounded border border-line bg-black/30 px-2 text-ink"
              >
                <option value={0.85}>0.85 (softer blend)</option>
                <option value={1}>1.00 (recommended)</option>
                <option value={1.15}>1.15 (harder ID lock)</option>
              </select>
            </label>
            <label className="flex flex-col gap-1 text-muted">
              <span>Target subject (multi-person)</span>
              <input
                value={a.swapWho ?? ""}
                onChange={(e) => set({ swapWho: e.target.value })}
                placeholder="main subject"
                className="h-8 rounded border border-line bg-black/30 px-2 text-ink placeholder:text-dim"
              />
            </label>
            {!swapCharName && (
              <label className="flex flex-col gap-1 text-muted sm:col-span-3">
                <span>Photo look description (optional, or press Auto-look above)</span>
                <input
                  value={a.swapBfsDetails ?? ""}
                  onChange={(e) => set({ swapBfsDetails: e.target.value })}
                  placeholder="e.g. Female, wavy dark brown hair, gold hoops, white floral lace bralette"
                  className="h-8 rounded border border-line bg-black/30 px-2 text-ink placeholder:text-dim"
                />
              </label>
            )}
            <label
              className="flex cursor-pointer items-center gap-2 text-muted sm:col-span-3"
              title="Reuses residual features on 14/20-step single-GPU renders (~1.6x faster). Leave OFF on fast dance arms/hands to prevent motion ghosting."
            >
              <input
                type="checkbox"
                checked={!!a.swapBfsEasyCache}
                disabled={preset.turbo || splitCards > 1}
                onChange={(e) => set({ swapBfsEasyCache: e.target.checked })}
              />
              <span>
                Experimental EasyCache 0.14 (~1.6× faster on slow clips; keep OFF for Hero / fast hand motion)
              </span>
            </label>
          </div>
        )}
      </div>
    </div>
  );
}
