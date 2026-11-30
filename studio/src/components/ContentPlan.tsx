import { useState } from "react";
import { useShallow } from "zustand/react/shallow";
import { planExactRows, planRows } from "../lib/batch";
import { isAdult, useCharacters } from "../lib/characters";
import { useJobs } from "../lib/jobs";
import { useInspo } from "../lib/inspo";
import {
  ALL_MASTER_PACK_KEYS,
  CORE_MASTER_PACK_KEYS,
  DEMAND_PREMIUM_KEYS,
  EXPLICIT_MASTER_PACK_KEYS,
  INTRO_ONLY_KEYS,
  MASTER_PACKS,
  POV_1M1F_KEYS,
  SFW_TEASE_MASTER_PACK_KEYS,
  SOLO_MASTER_PACK_KEYS,
  fetchUrGFWorkQueue,
  isCosplayChar,
  isRealisticNonCosplay,
  masterPackRef,
  packKeyForRemoteSetKey,
  stageUrGFAnimateStill,
  v9PackStatus,
  type MasterPackKey,
  type UrGFWorkQueue,
} from "../lib/masterPack";
import type { Media } from "../lib/tray";
import { InspoManager } from "./InspoManager";
import { Btn, DropSelect, Seg, Slot, cx } from "./ui";

const THEMES = "beach at dusk\ncozy bedroom with warm lamp light\ngym with mirrors\ncity street at night with neon signs";
const POSES = "standing, hand on hip, looking at the camera\nsitting on the edge of the bed, legs crossed\nover-the-shoulder glance, from behind\nclose-up portrait, soft smile";

/** Batch → Content plan: characters × backgrounds × poses → a row each, sorted into site sets by background */
export function ContentPlan({ onOpenWave }: { onOpenWave?: (waveId?: string) => void }) {
  const chars = useCharacters(useShallow((s) => s.list.filter(isAdult)));
  const sel = useCharacters((s) => s.sel);
  const toast = useJobs((s) => s.toast);
  const [open, setOpen] = useState(false);
  const [who, setWho] = useState<string[]>(sel ? [sel] : []);
  const [themes, setThemes] = useState(THEMES);
  const [poses, setPoses] = useState(POSES);
  const [takes, setTakes] = useState(1);
  const [tier, setTier] = useState<"free" | "premium">("premium");
  const [face, setFace] = useState(true);
  const sets = useInspo((s) => s.sets);
  const [sceneSet, setSceneSet] = useState("");
  const [poseSet, setPoseSet] = useState("");
  const [per, setPer] = useState(0);
  const [vary, setVary] = useState(true);
  const [manage, setManage] = useState(false);
  const [exact, setExact] = useState(false);
  const [filling, setFilling] = useState<string | null>(null);
  const lines = (t: string) => t.split("\n").map((x) => x.trim()).filter(Boolean);
  const scSet = sets.find((x) => x.id === sceneSet && x.kind === "scene");
  const poSet = sets.find((x) => x.id === poseSet && x.kind === "pose");
  const scenes = scSet ? scSet.items.map((it, i) => ({ text: it.text, title: `${scSet.name} ${i + 1}` })) : undefined;
  const poseList = poSet ? poSet.items.map((x) => x.text) : lines(poses);
  const nPlaces = scenes ? scenes.length : Math.max(1, lines(themes).length);
  const nPoses = Math.max(1, per ? Math.min(per, poseList.length || 1) : poseList.length);
  const n = who.length * nPlaces * nPoses;
  const fill = async () => {
    if (scSet && exact) {
      setFilling("Starting…");
      try {
        const n2 = await planExactRows({ charIds: who, items: scSet.items.map((it, i) => ({ url: it.url || it.thumb || "", title: `${scSet.name} ${i + 1}` })).filter((x) => x.url), tier, faceFix: face, onStep: setFilling });
        toast(`${n2} rows: each saved picture with your character swapped in (exact pose, their sheet view at the same angle). Press Queue — they run one by one, keep this page open.`, "good", "batch");
        setOpen(false);
      } catch (e) { toast((e as Error).message, "bad", "batch"); } finally { setFilling(null); }
      return;
    }
    const rows = planRows({ charIds: who, themes: lines(themes), poses: poseList, takes, tier, faceFix: face, scenes, vary, posesPer: per });
    toast(`${rows} rows in the queue (${rows * takes} pictures) — check them, then Queue. Each lands in the character's “<background>” ${tier} set as it's done.`, "good", "batch");
    setOpen(false);
  };
  if (!open) return (
    <div className="flex flex-col gap-2">
      {onOpenWave && (
        <div className="flex flex-col gap-2 rounded-lg border border-accent/60 bg-accent/[.06] p-3 text-[12.5px]">
          <div className="flex items-center justify-between gap-2">
            <b className="font-medium text-ink">Manual Waves · Bulk Prompt Launcher</b>
            <button type="button" onClick={() => onOpenWave()} className="text-[11.5px] text-accent hover:underline">Open Waves →</button>
          </div>
          <p className="-mt-1 text-[11.5px] leading-snug text-dim">
            Launch Wave A, Wave B, Wave C (fixed human men), or paste any bulk prompt list — runs on the rental server across all GPUs.
          </p>
          <div className="grid grid-cols-2 gap-1.5">
            <button type="button" onClick={() => onOpenWave("wave_a")} className="press tag-btn !h-8 !px-2 !text-[11.5px] justify-center">Wave A · Solo/Strip (20)</button>
            <button type="button" onClick={() => onOpenWave("wave_b")} className="press tag-btn !h-8 !px-2 !text-[11.5px] justify-center">Wave B · POV/Cuck (20)</button>
            <button type="button" onClick={() => onOpenWave("wave_c")} className="press tag-btn !h-8 !px-2 !text-[11.5px] !border-accent/60 text-accent justify-center">Wave C · Finishes (10)</button>
            <button type="button" onClick={() => onOpenWave("custom")} className="press tag-btn !h-8 !px-2 !text-[11.5px] justify-center">Custom Bulk Wave</button>
          </div>
        </div>
      )}
      <CoverArt6PackBox />
      <V9MasterPackBox />
      <AutoPlanBox />
      <Btn onClick={() => setOpen(true)} className="w-full">Content plan · pick backgrounds × poses yourself</Btn>
    </div>
  );
  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-accent/40 bg-raised/50 p-3 text-[12.5px]">
      <div className="flex items-center"><b className="font-medium">Content plan</b><button className="ml-auto text-[12px] text-muted hover:text-ink" onClick={() => setOpen(false)}>close</button></div>
      <div className="flex flex-wrap gap-1">
        {chars.map((c) => (
          <button key={c.id} onClick={() => setWho((w) => (w.includes(c.id) ? w.filter((x) => x !== c.id) : [...w, c.id]))} aria-pressed={who.includes(c.id)}
            className={cx("press tag-btn !h-7 !px-2.5 !text-[12px]", who.includes(c.id) && "on")}>{c.name}</button>
        ))}
      </div>
      <label className="flex flex-col gap-1"><span className="text-muted">Backgrounds</span>
        <DropSelect value={sceneSet} onChange={(e) => setSceneSet(e.target.value)} className="inset h-9 border px-2 text-[12.5px]">
          <option value="">Typed below</option>
          {sets.filter((x) => x.kind === "scene").map((x) => <option key={x.id} value={x.id}>Saved scenes · {x.name} ({x.items.length})</option>)}
        </DropSelect></label>
      {scSet
        ? <p className="-mt-1 text-[11.5px] leading-relaxed text-dim">{scSet.items.length ? `Each saved CivitAI prompt lends its setting, light, camera and photo finish — never its person. Your character's own look goes in. Each scene is its own site set.` : "No scenes saved yet — right-click a CivitAI picture → Save as scene inspiration."}</p>
        : null}
      {scSet && scSet.items.length > 0 && (
        <Seg label="Use each saved picture" value={exact ? "exact" : "inspired"} onChange={(v) => setExact(v === "exact")}
          options={[{ value: "inspired", label: "New picture inspired by it" }, { value: "exact", label: "Exact pose — put them in it" }]} />
      )}
      {scSet && exact && <p className="-mt-1 text-[11.5px] leading-relaxed text-dim">The saved picture itself is used: your character replaces the person in it — same pose, framing, light and place — using their sheet picture at the same angle (a back shot gets their back view). Poses below are ignored.</p>}
      {!scSet && <label className="flex flex-col gap-1"><span className="text-muted">One per line (each becomes a site set)</span>
          <textarea value={themes} onChange={(e) => setThemes(e.target.value)} rows={4} className="inset resize-y border px-2 py-1.5 text-[12.5px] focus:border-accent focus:outline-none" /></label>}
      <label className="flex flex-col gap-1"><span className="text-muted">Poses</span>
        <DropSelect value={poseSet} onChange={(e) => setPoseSet(e.target.value)} className="inset h-9 border px-2 text-[12.5px]">
          <option value="">Typed below</option>
          {sets.filter((x) => x.kind === "pose").map((x) => <option key={x.id} value={x.id}>{x.name} ({x.items.length})</option>)}
        </DropSelect></label>
      {!poSet && <textarea value={poses} onChange={(e) => setPoses(e.target.value)} rows={4} className="inset resize-y border px-2 py-1.5 text-[12.5px] focus:border-accent focus:outline-none" />}
      <Seg label="Poses per background" value={per} onChange={setPer} options={[{ value: 0, label: "All" }, ...[1, 2, 3, 4].map((x) => ({ value: x, label: String(x) }))]} />
      <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted"><input type="checkbox" className="mt-0.5" checked={vary} onChange={(e) => setVary(e.target.checked)} />
        <span>A different expression and head angle in every picture (laughing, smirking, looking away, profile…) — no same-face sets</span></label>
      <button className="self-start text-[12px] text-muted underline decoration-dotted hover:text-ink" onClick={() => setManage(true)}>Manage scenes &amp; pose collections</button>
      {manage && <InspoManager onClose={() => setManage(false)} />}
      <Seg label="Pictures of each" value={takes} onChange={setTakes} options={[1, 2, 3, 4].map((x) => ({ value: x, label: `×${x}` }))} />
      <Seg label="Site sets" value={tier} onChange={setTier} options={[{ value: "premium", label: "Premium" }, { value: "free", label: "Free" }]} />
      <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted"><input type="checkbox" className="mt-0.5" checked={face} onChange={(e) => setFace(e.target.checked)} />
        <span>Sharpen each face as that character (SAM 3 face pass) before it goes into the set</span></label>
      <Btn kind="primary" onClick={fill} disabled={!who.length || !n || !!filling} why={filling ?? "Pick at least one character"}>{filling ?? (scSet && exact ? `Fill the queue · ${who.length * scSet.items.length} pictures (exact pose)` : `Fill the queue · ${n} row${n === 1 ? "" : "s"} · ${n * takes} pictures`)}</Btn>
      <p className="text-[11.5px] leading-relaxed text-dim">Queue it before bed: everything runs on the rental with this page closed, and your phone gets one alert when it's all done (set alerts below). In the morning, ⋯ → Your site shows the new sets to check and send as drafts.</p>
    </div>
  );
}

/** one click: the writer (or your Grok tab) plans sets that fit each picked character, writes every prompt, queues it all */
function AutoPlanBox() {
  const chars = useCharacters(useShallow((s) => s.list.filter((c) => isAdult(c) && (c.views.front || c.cover))));
  const sel = useCharacters((s) => s.sel);
  const sets = useInspo((s) => s.sets);
  const toast = useJobs((s) => s.toast);
  const [who, setWho] = useState<string[]>(sel ? [sel] : []);
  const [n, setN] = useState(3);
  const [per, setPer] = useState(10);
  const [mix, setMix] = useState<"progression" | "sfw" | "mixed" | "bold">("progression");
  const [backdrop, setBackdrop] = useState<"places" | "plain">("places");
  const [poseSet, setPoseSet] = useState("");
  const [usePoseWear, setUsePoseWear] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [review, setReview] = useState(() => { try { return localStorage.getItem("h3.autoplan.review") !== "off"; } catch { return true; } });
  const go = async () => {
    setBusy("Starting…");
    try {
      const { planAndQueue } = await import("../lib/autoPlan");
      const r = await planAndQueue(chars.filter((c) => who.includes(c.id)), { sets: n, per, mix, backdrop, poseSet: poseSet || undefined, faceFix: false, usePoseWear }, setBusy, review);
      toast(review ? `${r.rows} prompts written into the rows below — read or edit any of them, then press Queue.` : `Planned and queued ${r.jobs} pictures in ${n * who.length} sets — each lands in its site set as it's done.`, "good", "batch");
    } catch (e) { toast((e as Error).message, "bad", "batch"); } finally { setBusy(null); }
  };
  const total = who.length * n * per;
  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-accent/50 bg-accent/[.04] p-3 text-[12.5px]">
      <div className="flex items-center gap-2">
        <b className="font-medium">Photo packs · Plan it for me</b>
        {chars.length > 1 && (
          <button onClick={() => setWho(who.length === chars.length ? [] : chars.map((c) => c.id))}
            className="ml-auto text-[11.5px] text-accent hover:underline">{who.length === chars.length ? "Clear all" : `Select all (${chars.length})`}</button>
        )}
      </div>
      <p className="-mt-1.5 text-[11.5px] leading-relaxed text-dim">Plans non-repetitive sets from each character's world &amp; facts (SFW → Suggestive → Explicit), auto-pairs PoseWear depth poses, keeps her face &amp; LoRAs, and sorts each finished shot into her site sets.</p>
      <div className="flex max-h-40 flex-wrap gap-1 overflow-y-auto">
        {chars.map((c) => (
          <button key={c.id} onClick={() => setWho((w) => (w.includes(c.id) ? w.filter((x) => x !== c.id) : [...w, c.id]))} aria-pressed={who.includes(c.id)}
            className={cx("press tag-btn !h-7 !px-2.5 !text-[12px]", who.includes(c.id) && "on")}>{c.site?.name || c.name}</button>
        ))}
        {!chars.length && <span className="text-dim">No characters with a front picture yet.</span>}
      </div>
      <Seg label="Sets each" value={n} onChange={setN} options={[2, 3, 4, 6].map((x) => ({ value: x, label: String(x) }))} />
      <Seg label="Pictures per set" value={per} onChange={setPer} options={[4, 6, 8, 10].map((x) => ({ value: x, label: String(x) }))} />
      <Seg label="Progression" value={mix} onChange={setMix} options={[{ value: "progression", label: "SFW → Explicit" }, { value: "sfw", label: "All free" }, { value: "mixed", label: "Half premium" }, { value: "bold", label: "Mostly premium" }]} />
      <Seg label="Backgrounds" value={backdrop} onChange={setBackdrop} options={[{ value: "places", label: "Places that fit them" }, { value: "plain", label: "Plain backdrop" }]} />
      <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted"><input type="checkbox" className="mt-0.5" checked={usePoseWear} onChange={(e) => setUsePoseWear(e.target.checked)} />
        <span>Auto-pick unique PoseWear depth poses per shot (non-repeating poses, depth silhouette only)</span></label>
      <label className="flex flex-col gap-1"><span className="text-muted">Extra pose ideas (optional)</span>
        <DropSelect value={poseSet} onChange={(e) => setPoseSet(e.target.value)} className="inset h-9 border px-2 text-[12.5px]">
          <option value="">The writer's own</option>
          {sets.filter((x) => x.kind === "pose").map((x) => <option key={x.id} value={x.id}>{x.name} ({x.items.length})</option>)}
        </DropSelect></label>
      <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted"><input type="checkbox" className="mt-0.5" checked={review} onChange={(e) => { setReview(e.target.checked); try { localStorage.setItem("h3.autoplan.review", e.target.checked ? "on" : "off"); } catch { /* */ } }} />
        <span>Let me read the prompts before anything is made (they appear in each row below; then press Queue)</span></label>
      <Btn kind="primary" onClick={go} disabled={!who.length || !total || !!busy} why={busy ?? "Pick at least one character"}>{busy ?? (review ? `Plan & write · ${total} prompts` : `Plan, write & queue · ${total} pictures`)}</Btn>
    </div>
  );
}

const V9_SETS_KEY = "h3.v9pack.sets";
function loadV9Sets(): MasterPackKey[] {
  try {
    const raw = JSON.parse(localStorage.getItem(V9_SETS_KEY) || "null");
    if (Array.isArray(raw)) {
      const valid = raw.filter((k): k is MasterPackKey => ALL_MASTER_PACK_KEYS.includes(k));
      if (valid.length) return valid;
    }
  } catch { /* private mode */ }
  return [...CORE_MASTER_PACK_KEYS];
}

/** 1-click UrGF V9 Master Demand Pack: pick any character(s) (new uploads OR linked UrGF characters) + choose which of the 5 sets to build */
function V9MasterPackBox() {
  const chars = useCharacters(useShallow((s) => s.list.filter((c) => isAdult(c) && !!masterPackRef(c))));
  const sel = useCharacters((s) => s.sel);
  const toast = useJobs((s) => s.toast);
  const [who, setWho] = useState<string[]>(sel ? [sel] : []);
  const [quickMedia, setQuickMedia] = useState<Media | null>(null);
  const [quickVibe, setQuickVibe] = useState("");
  const [packs, setPacks] = useState<MasterPackKey[]>(loadV9Sets);
  const [saveToLocalSets, setSaveToLocalSets] = useState(true);
  const [replaceExisting, setReplaceExisting] = useState(true);
  const [v4FaceLock, setV4FaceLock] = useState(() => { try { return localStorage.getItem("h3.v9pack.v4") !== "off"; } catch { return true; } });
  const [faceOnlyCutout, setFaceOnlyCutout] = useState(false);
  const [review, setReview] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [wq, setWq] = useState<UrGFWorkQueue | null>(null);
  const [wqBusy, setWqBusy] = useState(false);

  const setAndSavePacks = (next: MasterPackKey[]) => {
    setPacks(next);
    try { localStorage.setItem(V9_SETS_KEY, JSON.stringify(next)); } catch { /* */ }
  };
  const togglePack = (k: MasterPackKey) => {
    setAndSavePacks(packs.includes(k) ? packs.filter((x) => x !== k) : [...packs, k]);
  };

  const realisticNonCosplayIds = chars.filter(isRealisticNonCosplay).map((c) => c.id);
  const cosplayIds = chars.filter(isCosplayChar).map((c) => c.id);
  const matchStudioChar = (extId: string | null, charName: string) =>
    chars.find((c) => (extId && `h3-${c.id}` === extId) || (c.site?.name || c.name).trim().toLowerCase() === charName.trim().toLowerCase());

  const syncWorkQueue = async () => {
    setWqBusy(true);
    try {
      const data = await fetchUrGFWorkQueue();
      setWq(data);
      toast(
        `UrGF Reviewer Queue synced: ${data.counts.needs_regen} regen · ${data.counts.animate_queue} animate · ${data.counts.approved_intros} approved intros`,
        "good",
        "batch",
      );
    } catch (e) {
      toast((e as Error).message, "bad", "batch");
    } finally {
      setWqBusy(false);
    }
  };

  const applyRegenQueue = () => {
    if (!wq?.needs_regen.length) return;
    const ids = new Set<string>();
    const pks = new Set<MasterPackKey>();
    for (const entry of wq.needs_regen) {
      const hit = matchStudioChar(entry.external_id, entry.character_name);
      if (hit) ids.add(hit.id);
      const pk = packKeyForRemoteSetKey(entry.set_key);
      if (pk) pks.add(pk);
    }
    if (ids.size) setWho([...ids]);
    if (pks.size) setAndSavePacks([...pks]);
    toast(
      `Loaded ${ids.size} character${ids.size === 1 ? "" : "s"} & ${pks.size || packs.length} flagged pack${pks.size === 1 ? "" : "s"} from UrGF Reviewer Regen Queue`,
      ids.size ? "good" : "info",
      "batch",
    );
  };

  const stageAnimateQueue = async () => {
    if (!wq?.animate_queue.length) return;
    setWqBusy(true);
    let pinned = 0;
    try {
      const st = useCharacters.getState();
      for (const entry of wq.animate_queue) {
        const hit = matchStudioChar(entry.external_id, entry.character_name);
        if (!hit || !entry.url) continue;
        const file = await stageUrGFAnimateStill(entry);
        const fresh = useCharacters.getState().list.find((x) => x.id === hit.id);
        if (fresh) {
          st.save({ ...fresh, site: { ...fresh.site, coverVideoPin: { from: file, at: Date.now() } } });
          pinned++;
        }
      }
      toast(
        pinned
          ? `🎬 Staged & pinned ${pinned} reviewer-marked still${pinned === 1 ? "" : "s"} into Animated covers (Your site → Animated covers → Make the pinned ones)`
          : "No matching characters with image URLs found in Studio for the Animate queue",
        pinned ? "good" : "info",
        "batch",
      );
    } catch (e) {
      toast((e as Error).message, "bad", "batch");
    } finally {
      setWqBusy(false);
    }
  };

  const pickedChars = chars.filter((c) => who.includes(c.id));
  const targetCount = pickedChars.length + (quickMedia ? 1 : 0);
  const missingV9Ids = chars.filter((c) => v9PackStatus(c).missing.length > 0).map((c) => c.id);
  const shotsPerChar = MASTER_PACKS.filter((p) => packs.includes(p.key)).reduce((sum, p) => sum + p.shots, 0);
  const totalPics = targetCount * shotsPerChar;
  const totalSets = targetCount * packs.length;

  const go = async () => {
    setBusy("Starting V9 Master Pack…");
    try {
      const { planAndQueueMasterPack } = await import("../lib/masterPack");
      const r = await planAndQueueMasterPack(
        pickedChars,
        {
          packs,
          quick: quickMedia ? { media: quickMedia, vibe: quickVibe } : null,
          saveToLocalSets,
          replaceExisting,
          faceOnlyCutout,
          v4FaceLock,
          review,
        },
        setBusy,
      );
      const warn = r.failed.length ? ` (${r.failed.length} failed: ${r.failed[0]})` : "";
      toast(
        review
          ? `Planned ${r.rows} V9 prompts across ${r.sets} set${r.sets === 1 ? "" : "s"} — edit any row below, then press Queue.${warn}`
          : pickedChars.length && saveToLocalSets
            ? `Queued ${r.jobs} V9 pictures across ${r.sets} set${r.sets === 1 ? "" : "s"} — saved characters stage locally in Your site (nothing auto-sends to UrGF).${warn}`
            : `Queued ${r.jobs} V9 pictures — kept only in Batch results & Catalog (no project or site sets touched).${warn}`,
        r.failed.length ? "info" : "good",
        "batch",
      );
    } catch (e) {
      toast((e as Error).message, "bad", "batch");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-good/50 bg-good/[.04] p-3 text-[12.5px]">
      <div className="flex flex-wrap items-center gap-2">
        <b className="font-medium text-ink">V9 Master Pack · UrGF sets</b>
        <span className="ml-auto flex items-center gap-2 text-[11.5px]">
          {missingV9Ids.length > 0 && missingV9Ids.length < chars.length && (
            <button onClick={() => setWho(missingV9Ids)} className="text-muted hover:text-ink hover:underline" title="Select characters missing one or more V9 sets">
              Missing V9 ({missingV9Ids.length})
            </button>
          )}
          {chars.length > 0 && (
            <button onClick={() => setWho(who.length === chars.length ? [] : chars.map((c) => c.id))} className="text-accent hover:underline">
              {who.length === chars.length ? "Clear all" : `Select all (${chars.length})`}
            </button>
          )}
        </span>
      </div>
      <p className="-mt-1.5 text-[11.5px] leading-relaxed text-dim">
        1-click V4 Gen-0 Face-Locked pipeline (in-place nude cutout for 0% outfit bleed + 1.4× pixel polish + SAM 3 1024 px face lock) — drop any photo directly or pick saved characters. Nothing ever uploads to UrGF automatically.
      </p>

      <div className="flex items-start gap-2.5 rounded-md border border-dashed border-line bg-black/20 p-2">
        <Slot
          value={quickMedia}
          onChange={setQuickMedia}
          accept={["image"]}
          label="Quick photo"
          className="h-20 w-16 shrink-0"
        />
        <div className="flex min-w-0 flex-1 flex-col gap-1.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11.5px] font-medium text-ink">Quick photo <span className="font-normal text-dim">(no project needed)</span></span>
            {quickMedia && (
              <button
                type="button"
                onClick={async () => {
                  const { useWork, makeRef } = await import("../lib/work");
                  const { useSettings } = await import("../lib/settings");
                  const cur = useWork.getState().animateRefs.filter((r) => r.media.kind !== "image");
                  useWork.getState().set({ animateRefs: [makeRef(quickMedia), ...cur] });
                  useSettings.getState().set("animate", { mode: "swap", swapEngine: "bfs" } as never);
                  useSettings.getState().setTab("animate");
                }}
                className="text-[11px] text-accent hover:underline"
                title="Jump straight to 05 Animate → Swap the person (BFS H3 v1.1) with this photo"
              >
                Use in BFS Video →
              </button>
            )}
          </div>
          <input
            value={quickVibe}
            onChange={(e) => setQuickVibe(e.target.value)}
            placeholder="Optional vibe / room (e.g. cozy dimly lit bedroom, alt goth)"
            className="inset h-8 border px-2 text-[12px] text-ink placeholder:text-dim focus:border-accent focus:outline-none"
          />
          <span className="text-[10.5px] leading-snug text-dim">
            Drop or click to attach any adult photo. Runs directly into Batch results &amp; Catalog without creating a character.
          </span>
        </div>
      </div>

      <div className="flex max-h-40 flex-wrap gap-1 overflow-y-auto">
        {chars.map((c) => {
          const st = v9PackStatus(c);
          const on = who.includes(c.id);
          const disp = c.site?.name || c.name;
          const title = st.have.length
            ? `Has ${st.have.length}/5 V9 sets (${st.have.join(", ")})${st.missing.length ? ` · missing: ${st.missing.join(", ")}` : ""}`
            : "No V9 sets yet";
          return (
            <button
              key={c.id}
              title={title}
              onClick={() => setWho((w) => (w.includes(c.id) ? w.filter((x) => x !== c.id) : [...w, c.id]))}
              aria-pressed={on}
              className={cx("press tag-btn !h-7 !px-2.5 !text-[12px]", on && "on")}
            >
              <span>{disp}</span>
              {st.have.length > 0 && (
                <span className={cx("ml-1 text-[10.5px]", st.have.length === MASTER_PACKS.length ? "text-good" : "opacity-65")}>
                  {st.have.length}/{MASTER_PACKS.length}
                </span>
              )}
            </button>
          );
        })}
        {!chars.length && <span className="text-dim">Add a character with a front or cover picture first.</span>}
      </div>

      <div className="flex flex-wrap items-center gap-1.5 rounded-md border border-line/80 bg-black/20 p-2 text-[11.5px]">
        <span className="font-medium text-ink">Priority Order:</span>
        {realisticNonCosplayIds.length > 0 && (
          <button
            type="button"
            onClick={() => { setWho(realisticNonCosplayIds); setAndSavePacks([...INTRO_ONLY_KEYS]); }}
            className="press tag-btn !h-6 !px-2 !text-[11px]"
            title="Step 1: Select realistic (non-cosplay) girls like Celia/Dani and queue Intro Images"
          >
            1. Realistic Intro ({realisticNonCosplayIds.length})
          </button>
        )}
        {cosplayIds.length > 0 && (
          <button
            type="button"
            onClick={() => { setWho(cosplayIds); setAndSavePacks([...INTRO_ONLY_KEYS]); }}
            className="press tag-btn !h-6 !px-2 !text-[11px]"
            title="Step 3 (after Cover 8-Packs above): Select cosplays and queue Intro Images"
          >
            3. Cosplay Intro ({cosplayIds.length})
          </button>
        )}
        <button
          type="button"
          onClick={() => setAndSavePacks([...DEMAND_PREMIUM_KEYS])}
          className="press tag-btn !h-6 !px-2 !text-[11px]"
          title="Step 4: Premium sets ordered by user demand (Cuckold #1 → Explicit Solo → Boobs/Doggy → Lingerie)"
        >
          4. Demand Premium (Cuckold #1)
        </button>
        <span className="ml-auto flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            disabled={wqBusy}
            onClick={() => void syncWorkQueue()}
            className="press tag-btn !h-6 !px-2 !text-[11px] text-accent"
            title="Pull live Regen, Animate & Approved Intro queues directly from UrGF /review"
          >
            {wqBusy ? "Syncing…" : "↻ Pull UrGF Reviewer Queue"}
          </button>
          {wq && wq.counts.needs_regen > 0 && (
            <button
              type="button"
              onClick={applyRegenQueue}
              className="press tag-btn !h-6 !px-2 !text-[11px] !border-bad/60 text-bad"
              title="Select flagged characters & packs from UrGF /review Regen queue"
            >
              ↻ Load Regen ({wq.counts.needs_regen})
            </button>
          )}
          {wq && wq.counts.animate_queue > 0 && (
            <button
              type="button"
              disabled={wqBusy}
              onClick={() => void stageAnimateQueue()}
              className="press tag-btn !h-6 !px-2 !text-[11px] !border-accent/60 text-accent"
              title="Download & pin reviewer-marked stills straight into Animated covers"
            >
              🎬 Stage Animate ({wq.counts.animate_queue})
            </button>
          )}
        </span>
      </div>
      {wq && (wq.needs_regen.length > 0 || wq.animate_queue.length > 0 || wq.approved_intros.length > 0) && (
        <div className="rounded-md border border-line/60 bg-black/15 px-2.5 py-1.5 text-[11px] leading-snug text-muted">
          <b>UrGF Sync:</b> {wq.counts.needs_regen} regen · {wq.counts.animate_queue} to animate · {wq.counts.approved_intros} approved intros ready for greeting alignment
          {wq.needs_regen.slice(0, 3).map((r) => (
            <div key={r.set_id} className="mt-0.5 text-dim">
              ↻ <b>{r.character_name}</b> · <code>{r.set_key}</code>{r.review_note ? ` — ${r.review_note}` : r.flagged_items[0]?.regen_note ? ` — ${r.flagged_items[0].regen_note}` : ""}
            </div>
          ))}
        </div>
      )}

      <div className="flex flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-2 text-[11.5px]">
          <span className="text-muted">Sets to create ({packs.length}/{MASTER_PACKS.length})</span>
          <span className="ml-auto flex flex-wrap items-center gap-2">
            <button onClick={() => setAndSavePacks([...INTRO_ONLY_KEYS])} className={cx("hover:underline", packs.length === 1 && packs[0] === "intro_chat" ? "text-ink" : "text-muted")}>Intro Only</button>
            <button onClick={() => setAndSavePacks([...POV_1M1F_KEYS])} className={cx("hover:underline", packs.length === POV_1M1F_KEYS.length && POV_1M1F_KEYS.every((k) => packs.includes(k)) ? "text-ink" : "text-muted")}>1M1F POV ({POV_1M1F_KEYS.length})</button>
            <button onClick={() => setAndSavePacks([...CORE_MASTER_PACK_KEYS])} className={cx("hover:underline", packs.length === CORE_MASTER_PACK_KEYS.length && CORE_MASTER_PACK_KEYS.every((k) => packs.includes(k)) ? "text-ink" : "text-muted")}>Core 5 (Cuckold #1)</button>
            <button onClick={() => setAndSavePacks([...ALL_MASTER_PACK_KEYS])} className={cx("hover:underline", packs.length === ALL_MASTER_PACK_KEYS.length ? "text-ink" : "text-muted")}>All {ALL_MASTER_PACK_KEYS.length}</button>
            <button onClick={() => setAndSavePacks([...SFW_TEASE_MASTER_PACK_KEYS])} className={cx("hover:underline", packs.length === SFW_TEASE_MASTER_PACK_KEYS.length && SFW_TEASE_MASTER_PACK_KEYS.every((k) => packs.includes(k)) ? "text-ink" : "text-muted")}>SFW/Tease ({SFW_TEASE_MASTER_PACK_KEYS.length})</button>
            <button onClick={() => setAndSavePacks([...EXPLICIT_MASTER_PACK_KEYS])} className={cx("hover:underline", packs.length === EXPLICIT_MASTER_PACK_KEYS.length && EXPLICIT_MASTER_PACK_KEYS.every((k) => packs.includes(k)) ? "text-ink" : "text-muted")}>Explicit ({EXPLICIT_MASTER_PACK_KEYS.length})</button>
            <button onClick={() => setAndSavePacks([...SOLO_MASTER_PACK_KEYS])} className={cx("hover:underline", packs.length === SOLO_MASTER_PACK_KEYS.length && SOLO_MASTER_PACK_KEYS.every((k) => packs.includes(k)) ? "text-ink" : "text-muted")}>Solo ({SOLO_MASTER_PACK_KEYS.length})</button>
          </span>
        </div>
        <div className="flex flex-wrap gap-1">
          {MASTER_PACKS.map((p) => {
            const on = packs.includes(p.key);
            return (
              <button
                key={p.key}
                type="button"
                title={p.hint}
                onClick={() => togglePack(p.key)}
                aria-pressed={on}
                className={cx("press tag-btn !h-7 !px-2.5 !text-[12px]", on && "on")}
              >
                <span>{p.shortLabel}</span>
                <span className="ml-1 text-[10.5px] opacity-65">{p.tier === "free" ? "free" : "prem"} · {p.shots}</span>
              </button>
            );
          })}
        </div>
      </div>

      {pickedChars.length > 0 && (
        <>
          <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
            <input type="checkbox" className="mt-0.5" checked={saveToLocalSets} onChange={(e) => setSaveToLocalSets(e.target.checked)} />
            <span>Sort saved characters' shots into local <b>Your site</b> staging sets (never auto-sends to UrGF; uncheck to keep only in Batch results &amp; Catalog)</span>
          </label>
          {saveToLocalSets && (
            <label className="flex cursor-pointer items-start gap-2 pl-5 text-[12px] text-muted">
              <input type="checkbox" className="mt-0.5" checked={replaceExisting} onChange={(e) => setReplaceExisting(e.target.checked)} />
              <span>Replace older V9 sets of the chosen types (leaves unselected sets untouched)</span>
            </label>
          )}
        </>
      )}
      <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
        <input type="checkbox" className="mt-0.5" checked={v4FaceLock} onChange={(e) => { setV4FaceLock(e.target.checked); try { localStorage.setItem("h3.v9pack.v4", e.target.checked ? "on" : "off"); } catch { /* */ } }} />
        <span><b>V4 Gen-0 Face-Lock &amp; Zero-Bleed</b> — in-place nude cutout (0% shirt/tie overlap) + 1.4× crisp polish (1160×1696) + SAM 3 1024 px face lock</span>
      </label>
      <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
        <input type="checkbox" className="mt-0.5" checked={faceOnlyCutout} onChange={(e) => setFaceOnlyCutout(e.target.checked)} />
        <span>Head-only cutout (FaceSegment) — tick only if the photo has a hand or peace sign blocking her face</span>
      </label>
      <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
        <input type="checkbox" className="mt-0.5" checked={review} onChange={(e) => setReview(e.target.checked)} />
        <span>Let me read or edit prompts before queueing</span>
      </label>

      <Btn
        kind="primary"
        onClick={go}
        disabled={!targetCount || !packs.length || !!busy}
        why={busy ?? (!targetCount ? "Attach a quick photo or pick at least one character" : "Pick at least one V9 set")}
      >
        {busy ?? (review ? `Plan V9 prompts · ${totalPics} shots (${totalSets} sets)` : `Build & queue V9 Master Pack · ${totalPics} pictures (${totalSets} sets)`)}
      </Btn>
    </div>
  );
}

/** 1-click Cover-Art 8-Pack Factory: generates 4 genuinely different CivitAI pose styles (Upfront Portrait, Amateur Mirror/Selfie,
 *  Creative Candid, 85% Diagonal Legs-in-Frame Pinup) × 2 engines (Krea 2 Turbo + DesireX w/ Krea 2 Pass-2 zero-speck refine) per character! */
function CoverArt6PackBox() {
  const chars = useCharacters(useShallow((s) => s.list.filter(isAdult)));
  const sel = useCharacters((s) => s.sel);
  const toast = useJobs((s) => s.toast);
  const [who, setWho] = useState<string[]>(sel ? [sel] : []);
  const [includeDesireX, setIncludeDesireX] = useState(true);
  const [stageToLocalSet, setStageToLocalSet] = useState(true);
  const [review, setReview] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);

  const pickedChars = chars.filter((c) => who.includes(c.id));
  const cosplayIds = chars.filter(isCosplayChar).map((c) => c.id);
  const perChar = includeDesireX ? 8 : 4;
  const totalPics = pickedChars.length * perChar;

  const go = async () => {
    setBusy("Starting Cover-Art 8-Pack…");
    try {
      const { planAndQueueCoverPack } = await import("../lib/coverPack");
      const r = await planAndQueueCoverPack(pickedChars, { includeDesireX, stageToLocalSet, review }, setBusy);
      const warn = r.failed.length ? ` (${r.failed.length} failed: ${r.failed[0]})` : "";
      const engNote = includeDesireX && !r.hasDesireX ? " (DesireX not installed — queued Krea 2 only)" : "";
      toast(
        review
          ? `Planned ${r.rows} cover-art prompts across ${pickedChars.length} character${pickedChars.length === 1 ? "" : "s"}${engNote}${warn}`
          : `Queued ${r.jobs} cover-art candidates across ${pickedChars.length} character${pickedChars.length === 1 ? "" : "s"} — each tags straight into her Catalog folder (live cards untouched)${engNote}${warn}`,
        r.failed.length ? "info" : "good",
        "batch",
      );
    } catch (e) {
      toast((e as Error).message, "bad", "batch");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="flex flex-col gap-2.5 rounded-lg border border-accent/55 bg-accent/[.05] p-3 text-[12.5px]">
      <div className="flex flex-wrap items-center gap-2">
        <b className="font-medium text-ink">Step 2 · Cover-Art 8-Pack · 4 styles × Krea 2 &amp; DesireX</b>
        <span className="ml-auto flex items-center gap-2 text-[11.5px]">
          {cosplayIds.length > 0 && cosplayIds.length < chars.length && (
            <button onClick={() => setWho(cosplayIds)} className="text-muted hover:text-ink hover:underline" title="Step 2: Select all cosplay characters for Cover-Art 8-Packs">
              2. Cosplays ({cosplayIds.length})
            </button>
          )}
          {chars.length > 0 && (
            <button onClick={() => setWho(who.length === chars.length ? [] : chars.map((c) => c.id))} className="text-accent hover:underline">
              {who.length === chars.length ? "Clear all" : `Select all (${chars.length})`}
            </button>
          )}
        </span>
      </div>
      <p className="-mt-1.5 text-[11.5px] leading-relaxed text-dim">
        Blazes across all GPUs: draws 4 distinct non-repeating CivitAI poses per character (<b>Upfront Portrait</b> · <b>Amateur Selfie/Mirror</b> · <b>Creative Candid</b> · <b>85% Diagonal Legs-in-Frame</b>), dry-matte skin guard + Krea 2 Pass-2 speck-free finish on DesireX, tagged straight into each character's Catalog folder.
      </p>
      <div className="flex max-h-36 flex-wrap gap-1 overflow-y-auto">
        {chars.map((c) => {
          const on = who.includes(c.id);
          const disp = c.site?.name || c.name;
          return (
            <button
              key={c.id}
              title={c.site?.name && c.site.name !== c.name ? `${c.site.name} (${c.name})` : c.name}
              onClick={() => setWho((w) => (w.includes(c.id) ? w.filter((x) => x !== c.id) : [...w, c.id]))}
              aria-pressed={on}
              className={cx("press tag-btn !h-7 !px-2.5 !text-[12px]", on && "on")}
            >
              {disp}
            </button>
          );
        })}
        {!chars.length && <span className="text-dim">Add or import characters first.</span>}
      </div>
      <div className="flex flex-col gap-1.5">
        <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
          <input type="checkbox" className="mt-0.5" checked={includeDesireX} onChange={(e) => setIncludeDesireX(e.target.checked)} />
          <span>Run both <b>Krea 2 Turbo</b> + <b>DesireX (Krea-refined dry matte)</b> = <b>8 covers/char</b> (uncheck for 4 Krea 2 only)</span>
        </label>
        <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
          <input type="checkbox" className="mt-0.5" checked={stageToLocalSet} onChange={(e) => setStageToLocalSet(e.target.checked)} />
          <span>Stage into local <b>Cover Art Candidates (V8)</b> set in Your site (never overwrites live card/cover)</span>
        </label>
        <label className="flex cursor-pointer items-start gap-2 text-[12px] text-muted">
          <input type="checkbox" className="mt-0.5" checked={review} onChange={(e) => setReview(e.target.checked)} />
          <span>Let me read or edit prompts before queueing</span>
        </label>
      </div>
      <Btn
        kind="primary"
        onClick={go}
        disabled={!pickedChars.length || !!busy}
        why={busy ?? "Pick at least one character"}
      >
        {busy ?? (review ? `Plan Cover ${perChar}-Packs · ${totalPics} prompts` : `Build & queue Cover ${perChar}-Packs · ${totalPics} covers`)}
      </Btn>
    </div>
  );
}
