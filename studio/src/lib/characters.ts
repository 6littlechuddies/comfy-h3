import { looseJson } from "./looseJson";
// Character library: saved once, used everywhere. The data and the reference pictures are kept with your
// settings (ComfyUI/user/default/studio), so they come back on every new rental via the B2 backup.
import { create } from "zustand";
import { deleteKept, keepFile, loadState, saveState, splitSheet, toInput, viewUrl, type FileRef } from "./api";
import type { LoraPick } from "./graphs";
import { useJobs } from "./jobs";
import type { Media } from "./tray";
import { uploadImport, type ImportResult } from "./importer";

export const VIEWS = [
  { id: "front", label: "Front", hint: "full body, made first" },
  { id: "back", label: "Back", hint: "from behind" },
  { id: "left", label: "Left side", hint: "profile, facing left" },
  { id: "right", label: "Right side", hint: "profile, facing right" },
  { id: "threeq", label: "3/4 front", hint: "three-quarter view" },
  { id: "face", label: "Face close-up", hint: "head and shoulders" },
  { id: "cutout", label: "Cut-out", hint: "transparent background" },
  { id: "smile", label: "Smiling", hint: "expression" },
  { id: "angry", label: "Angry", hint: "expression" },
  { id: "surprised", label: "Surprised", hint: "expression" },
  { id: "sheet", label: "All angles", hint: "the whole sheet in one picture" },
  { id: "faces", label: "Expressions", hint: "her face in 12 moods + mouth shapes, one picture" },
] as const;
export type View = (typeof VIEWS)[number]["id"];

export interface SiteItem extends FileRef { rating?: "sfw" | "suggestive" | "explicit"; caption?: string; duration?: number; tags?: string[]; shot_role?: string }
export interface SiteSet { set_key: string; title: string; description: string; tier: "free" | "premium"; price?: number; rating: "sfw" | "suggestive" | "explicit"; items: SiteItem[] }
/** Chat v4.1's own boxes. examples / voicePaid / voiceFree are in the site's "<START> / him: / Name:" format */
export interface SiteChat {
  casing?: "lower" | "proper" | "custom"; casingCustom?: string; emojiRate?: "none" | "rare" | "some" | "often";
  /** blank = the site's default; 1–2 for a guarded or slow-burn girl */ heatHolds?: number | null;
  levelEmojis?: string[]; voicePaid?: string; voiceFree?: string; examples?: string;
  /** tease / explicit / after, and 3 teases for a cold first-message push (fix pack v4.2) */
  hot?: { tease: string[]; explicit: string[]; after: string[]; cold?: string[] };
  /** fix pack v4.2: how her personality paces heat — warm holds 1–2 times, tease 2–4 (dangling more), dom until he plays by her rule */
  holdProfile?: "warm" | "tease" | "dom";
  /** what she does with "Hm" / "ok": sweet keeps her hook, sassy teases lightly with a hook */
  effortPushback?: "sweet" | "sassy";
  /** what she speaks ("english; some japanese"); she always texts in English */
  languages?: string;
  /** 2–4 words from her first message: the server uses them to stop her looping on it */
  openerKeywords?: string[];
  /** 6–10 terms: go / tease / soft_no, with how she'd react */
  kinks?: { term: string; stance: "go" | "tease" | "soft_no"; line: string }[];
  /** 5 lines teasing what she could show him, how she'd sound, how far she'd go */
  dangle?: string[];
  /** 3 short lines for an unprompted photo / voice note / video */
  captions?: string[];
  /** when it was written, and what the checks dropped or couldn't fix */ at?: number; notes?: string[];
}
export interface SiteInfo {
  /** the name on your site, when it isn't their name here (a cosplay: a name fans connect to the character, never her exact name) */
  name?: string;
  bio?: string; greeting?: string; backstory?: string; personality?: string; persona?: string; voice?: string; /** the short persona from the first pass, kept when the deep one is used (sent instead if the site refuses the long one) */ personaCore?: string; /** when the deep profile was written */ deepAt?: number; /** deep-profile notes from the first pass */ quirks?: string; opinions?: string; flaw?: string; summary?: string; tags?: string[];
  avatar?: View; cover?: View; send_reference?: boolean; sets?: SiteSet[];
  /** every file the site has had from them ("subfolder/filename"), as of the last good send — shown as ON SITE */
  sentKeys?: string[];
  /** any picture as their avatar / cover (from the tray or their results) — wins over the sheet view above */
  avatarFile?: FileRef; coverFile?: FileRef;
  /** her hover loop: the short video her card plays when someone hovers it (made 540 px wide, the card's shape, when sent) */
  loopFile?: FileRef;
  /** pinned for an animated cover (her hover video) made later, from this picture — made when you run the pinned ones */
  coverVideoPin?: { from: FileRef; at: number };
  /** the wide banner at the top of the explore page (factory API "cover"); none = the site keeps what it has */
  bannerFile?: FileRef;
  /** her profile carousel, after her card (factory API "gallery"): pictures only, up to 12, in order — seen by everyone, so
   *  nothing with nudity and nothing from a premium or explicit set */
  galleryFiles?: FileRef[];
  /** your few words on who they are ("shy art student who games all night") — the profile writer builds on them */
  direction?: string;
  /** the rest of the site's own fields (factory API: site.* and site.sheet.*), written by the profile writer */
  tagline?: string; occupation?: string; statusLine?: string; voiceLine?: string; hobbies?: string; ethnicity?: string; language?: string;
  likes?: string; setting?: string; relationship?: string; scenario?: string; inBed?: string;
  people?: { name: string; relation: string; note: string }[];
  /** her fixed facts, written first: every other field and her deep persona are built from them (Chat v4.1's Facts box) */
  facts?: { job?: string; city?: string; home?: string; wearing?: string; room?: string };
  /** her seven relationship level names, lowest first */
  levels?: string[];
  /** words and emoji only she uses (the words go into how she sounds; the emoji are site.texting.signatureEmoji) */
  signatureWords?: string[]; signatureEmojis?: string[];
  /** site.texting: how she types (texts, length, emoji, casing, slang, swearing, exclaim, questions, tone, forward, goodbye, useName) */
  texting?: Record<string, string>;
  /** her voice notes' preset (matilda, jessica, lily, sarah, laura, bella, alice) */
  speechVoice?: string;
  /** urgf.ai Chat v4.1: how she types, sample exchanges, voice examples and her hot lines bank (the chat-lines writer) */
  chat?: SiteChat;
  /** her last chat test (lib/chatTest.ts): a simulated chat with the site's model and prompt, checked and reviewed */
  chatTest?: import("./chatTest").ChatTestResult;
  /** the result picked as her main picture in Cosplays (her card is a kept copy of it) */
  mainFrom?: FileRef;
  /** her main picture was picked for her (the newest), not by you yet */
  mainAuto?: boolean;
  /** when it was last sent, and what the site said */
  sent?: { at: number; ok: boolean; note: string; hash?: string };
}
export interface TrainItem { id: string; file?: FileRef; shot: "close" | "half" | "full"; prompt: string; caption: string; status: "making" | "checking" | "done" | "failed";
  /** 0–10 from the face check (null = face not visible, so not checked) */ score?: number | null; why?: string; keep?: boolean }
export interface TrainSet { trigger: string; items: TrainItem[]; minScore: number }

export interface Character {
  id: string;
  name: string;
  /** every name they had before (their name follows their look until you name them): their pictures stay theirs */
  names?: string[];
  age: number;
  gender: "female" | "male" | "other";
  style: "anime" | "realistic";
  hair: string; eyes: string; body: string; ethnicity: string; outfit: string; details: string; personality: string;
  /** the picture this character was made from, when it carried how it was made (a CivitAI post: its page) */
  from?: { page?: string; prompt?: string };
  loras: LoraPick[];
  /** the fixed "look block": pasted word-for-word into every starting frame and shot (Scenes) */
  block?: string;
  /** how their starting frame is made (Characters → Starting frame): model, your checkpoint, prompt, LoRAs, batch */
  frame?: { model?: string; checkpoint?: string; prompt?: string; loras?: LoraPick[]; count?: number; shape?: string };
  /** how their reference sheet is made: anime (Anima / Illustrious draw each angle) or realistic (Krea 2 Edit) */
  sheet?: { style?: "anime" | "realistic"; model?: "anima" | "noob" | "krea";
    /** realistic back / side / three-quarter views: the Qwen angle tool (default, when downloaded) or Krea 2 Edit */
    angles?: "qwen" | "krea"; /** Illustrious: how closely each angle copies the front picture (IP-Adapter weight) */ refWeight?: number;
    /** your own checkpoint for the sheet, per model (a Krea 2 / Anima fine-tune, or an Illustrious checkpoint); empty = official */
    ckpt?: Partial<Record<"krea" | "anima" | "noob", string>>;
    /** anime + "Copy the picture": after Krea 2 Edit copies each angle, redraw it lightly in this anime model (its look, checkpoint and LoRAs) */
    redraw?: "anima" | "noob"; redrawStrength?: number };
  /** anime characters: which anime model makes their pictures everywhere (Create, frames, Scenes) */
  animeModel?: "anima" | "noob";
  views: Partial<Record<View, FileRef>>;
  /** their cover photo: the picture shown for them everywhere (project list, pickers, your site's cover). Doesn't change
   *  what's copied when making pictures — that's their front picture. Empty = their face close-up or front picture. */
  cover?: FileRef;
  /** the cover photo before the last change ("↶ Back") */
  prevCover?: FileRef;
  /** the picture each view had before it was last replaced — "↶ Back" swaps it back */
  prev?: Partial<Record<View, FileRef>>;
  /** the front picture is one you gave (not made here): Redo asks before replacing it */
  frontYours?: boolean;
  /** what goes to your site (⋯ → Your site): profile text, chat persona, photo sets */
  site?: SiteInfo;
  /** the site's Live Stream / Live Action clips: her still, idle loops and actions (see lib/live.ts) */
  live?: import("./live").LiveState;
  /** Characters → Build a training set: varied pictures of them made from their picture, each checked against it */
  trainset?: TrainSet;
  /** identity card: which picture shows their face best (face pass, face checks), and whether Edit uses them by itself */
  identity?: { face?: View; auto?: boolean };
  source?: string;
  createdAt: number;
  updatedAt: number;
}

export const isAdult = (c: Pick<Character, "age">) => Number.isFinite(c.age) && c.age >= 18;

const clean = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean).join(", ");
export function animeTags(c: Character): string {
  const subj = c.gender === "male" ? "1boy, solo, adult, mature male" : c.gender === "female" ? "1girl, solo, adult, mature female" : "1other, solo, adult";
  const eyes = c.eyes && !/eye/i.test(c.eyes) ? `${c.eyes} eyes` : c.eyes;
  return clean([subj, c.hair, eyes, c.body, c.outfit, c.details].join(", "));
}
const DEFAULT_NAME = /^(new character|character|untitled)( \d+)?$/i;
const isDefaultName = (n: string) => !n.trim() || DEFAULT_NAME.test(n.trim());
const cap = (s: string) => s.replace(/\b\w/g, (m) => m.toUpperCase());
/** a name you can tell apart, made from how they look ("Teal-Streak Bob · Paramedic Jacket") until you give them one */
/** the picture shown for a character everywhere: their cover photo, else their face close-up, else their front picture */
export const coverOf = (c: Pick<Character, "cover" | "views">): FileRef | undefined => c.cover ?? c.views.face ?? c.views.front;

export function autoName(c: Pick<Character, "hair" | "outfit" | "ethnicity" | "gender" | "details">): string {
  const words = (s: string, n: number) => s.replace(/[(),.;]/g, " ").split(/\s+/).filter((w) => w && !/^(a|an|the|with|and|of|in|her|his|long|short|very)$/i.test(w)).slice(0, n).join(" ");
  const hair = c.hair ? words(c.hair.replace(/\bhair\b/i, ""), 3) : "";
  const outfit = c.outfit ? words(c.outfit, 2) : "";
  const parts = [hair && `${hair}${/hair|bob|braid|ponytail|bun|curls/i.test(hair) ? "" : " hair"}`, outfit].filter(Boolean);
  return parts.length ? cap(parts.join(" · ")).slice(0, 48) : "";
}
/** the long description when there is one, else the short one built from the profile */
export const looks = (c: Character) => c.block?.trim() || describe(c);
export function describe(c: Character): string {
  const who = c.gender === "male" ? "man" : c.gender === "female" ? "woman" : "person";
  const parts = [
    `A ${c.age}-year-old ${c.ethnicity ? c.ethnicity + " " : ""}${who}`,
    c.hair && `with ${c.hair}`, c.eyes && `${c.eyes} eyes`.replace(/eyes eyes/, "eyes"), c.body && `${c.body} build`.replace(/build build/, "build"),
    c.outfit && `wearing ${c.outfit}`, c.details,
  ].filter(Boolean);
  // their manner, not a fixed face: a set of pictures each gets its own expression (same-face-itis otherwise)
  return parts.join(", ") + (c.personality ? `; ${c.personality} by nature.` : ".");
}

interface CharState {
  list: Character[];
  sel: string | null;
  loaded: boolean;
  save: (c: Character) => void;
  remove: (id: string) => void;
  select: (id: string | null) => void;
  setView: (id: string, view: View, from: FileRef, opts?: { yours?: boolean }) => Promise<void>;
  /** a new cover photo (null = back to their face / front picture); your site's cover follows it */
  setCover: (id: string, from: FileRef | null) => Promise<void>;
  undoCover: (id: string) => Promise<void>;
  /** swap a view back to the picture it had before */
  undoView: (id: string, view: View) => Promise<void>;
  /** a view's picture, copied into ComfyUI's input folder for use in a job */
  asMedia: (id: string, view: View) => Promise<Media | null>;
}

let timer: ReturnType<typeof setTimeout> | undefined;
const persist = () => { clearTimeout(timer); timer = setTimeout(() => saveState("characters", useCharacters.getState().list).catch(() => {}), 500); };

export const useCharacters = create<CharState>((set, get) => ({
  list: [],
  sel: null,
  loaded: false,
  save: (c) => {
    const now = Date.now();
    // until you name them: a name made from their look, which follows their look as you edit it
    const prev = get().list.find((x) => x.id === c.id);
    if (isDefaultName(c.name) || (prev && c.name === prev.name && prev.name === autoName(prev))) { const n = autoName(c); if (n) c = { ...c, name: n }; }
    if (prev && prev.name && prev.name !== c.name) c = { ...c, names: [...new Set([...(prev.names ?? []), prev.name])].filter((n) => n !== c.name).slice(-20) };
    if (!(Number(c.age) > 0)) c = { ...c, age: DEFAULT_AGE }; // no age yet: an adult by default (change it in Looks)
    const exists = get().list.some((x) => x.id === c.id);
    set((s) => ({ list: exists ? s.list.map((x) => (x.id === c.id ? { ...c, updatedAt: now } : x)) : [{ ...c, createdAt: now, updatedAt: now }, ...s.list] }));
    persist();
  },
  remove: (id) => {
    set((s) => ({ list: s.list.filter((x) => x.id !== id), sel: s.sel === id ? null : s.sel }));
    deleteKept(`characters/${id}`).catch(() => {});
    persist();
  },
  select: (id) => { set({ sel: id }); try { localStorage.setItem("h3.character", id ?? ""); } catch { /* private mode */ } },
  setView: async (id, view, from, opts) => {
    // keep what was there, so a Redo that comes out worse (or replaces your own picture) can be undone
    const before = get().list.find((x) => x.id === id)?.views[view];
    let prev: FileRef | undefined;
    if (before) { try { prev = { ...(await keepFile(before, `characters/${id}/prev_${view}.png`)), v: Date.now() } as FileRef; } catch { /* nothing to keep */ } }
    const kept = await keepFile(from, `characters/${id}/${view}.png`);
    import("./made").then(({ noteOrigin }) => noteOrigin(kept, from)).catch(() => {});
    const bust = { ...kept, v: Date.now() }; // same file name every time -> version it so the picture refreshes
    set((s) => ({ list: s.list.map((x) => (x.id === id ? { ...x, views: { ...x.views, [view]: bust }, ...(prev ? { prev: { ...x.prev, [view]: prev } } : {}),
      ...(view === "front" ? { frontYours: !!opts?.yours } : {}), updatedAt: Date.now() } : x)) }));
    persist();
  },
  setCover: async (id, from) => {
    const c = get().list.find((x) => x.id === id);
    if (!c) return;
    let prev: FileRef | undefined;
    if (c.cover) { try { prev = { ...(await keepFile(c.cover, `characters/${id}/prev_cover.png`)), v: Date.now() } as FileRef; } catch { /* nothing to keep */ } }
    // kept with their pictures (backed up with them), so deleting the result later doesn't take the cover with it
    const kept = from ? { ...(await keepFile(from, `characters/${id}/cover.png`)), v: Date.now() } as FileRef : undefined;
    // the site's cover follows the cover photo: a cover picked only for the site (or a sheet view) gives way to it
    const site = c.site ? { ...c.site, coverFile: undefined, cover: undefined } : c.site;
    set((s) => ({ list: s.list.map((x) => (x.id === id ? { ...x, cover: kept, ...(prev ? { prevCover: prev } : {}), site, updatedAt: Date.now() } : x)) }));
    persist();
  },
  undoCover: async (id) => {
    const c = get().list.find((x) => x.id === id);
    if (!c?.prevCover) return;
    const spare = c.cover ? await keepFile(c.cover, `characters/${id}/swap_cover.png`) : null;
    const back = await keepFile(c.prevCover, `characters/${id}/cover.png`);
    const newPrev = spare ? await keepFile(spare, `characters/${id}/prev_cover.png`) : null;
    const now = Date.now();
    set((s) => ({ list: s.list.map((x) => (x.id === id ? { ...x, cover: { ...back, v: now }, prevCover: newPrev ? { ...newPrev, v: now } : undefined, updatedAt: now } : x)) }));
    persist();
  },
  undoView: async (id, view) => {
    const c = get().list.find((x) => x.id === id);
    const prev = c?.prev?.[view], cur = c?.views[view];
    if (!c || !prev) return;
    // three-way swap through a spare file: now ↔ before
    const spare = cur ? await keepFile(cur, `characters/${id}/swap_${view}.png`) : null;
    const back = await keepFile(prev, `characters/${id}/${view}.png`);
    const newPrev = spare ? await keepFile(spare, `characters/${id}/prev_${view}.png`) : null;
    const now = Date.now();
    set((s) => ({ list: s.list.map((x) => (x.id === id ? { ...x, views: { ...x.views, [view]: { ...back, v: now } }, prev: { ...x.prev, [view]: newPrev ? { ...newPrev, v: now } : undefined }, updatedAt: now } : x)) }));
    persist();
  },
  asMedia: async (id, view) => {
    const c = get().list.find((x) => x.id === id);
    const f = c?.views[view];
    if (!c || !f) return null;
    const input = await toInput(f);
    return { ...input, url: viewUrl(f), label: `${c.name}${view === "front" ? "" : ` (${view})`}` };
  },
}));

/** the age a character gets when none was set or read: every character here is an adult */
export const DEFAULT_AGE = 25;
const withAge = (l: Character[]) => l.map((c) => (Number(c.age) > 0 ? c : { ...c, age: DEFAULT_AGE }));

/** A training-set picture's states (docs/STATE_MACHINES.md): making → checking → done | failed. "making" and "checking"
 *  only live while this page is building; a picture saved in one of them was cut off by a reload, and used to keep Build
 *  busy (and greyed out) for good. On load: a picture that never came out is failed, one that came out but missed its
 *  face check is kept unchecked — both say what to press. */
function settleTrainSets(l: Character[]): Character[] {
  return l.map((c) => {
    const items = c.trainset?.items;
    if (!items?.some((it) => it.status === "making" || it.status === "checking")) return c;
    return { ...c, trainset: { ...c.trainset!, items: items.map((it): TrainItem =>
      it.status === "making" ? { ...it, status: "failed", why: "The page was closed before this picture was made — build again or remove it" }
      : it.status === "checking" ? (it.file ? { ...it, status: "done", score: undefined, keep: false, why: "The page closed before its face check — press Check again (left out until then)" }
        : { ...it, status: "failed", why: "The page was closed before this picture was made — build again or remove it" })
      : it) } };
  });
}

loadState<Character[]>("characters").then((l) => {
  const list = settleTrainSets(withAge(Array.isArray(l) ? l : []));
  let last = ""; try { last = localStorage.getItem("h3.character") ?? ""; } catch { /* private mode */ }
  useCharacters.setState({ list, loaded: true, sel: list.some((x) => x.id === last) ? last : null });
});

/** pull the latest characters.json from the server (e.g. after a server-side Wave saves new site sets) */
export async function reloadCharacters(): Promise<void> {
  clearTimeout(timer);
  const l = await loadState<Character[]>("characters").catch(() => null);
  if (!Array.isArray(l)) return;
  const list = settleTrainSets(withAge(l));
  useCharacters.setState((s) => ({ list, loaded: true, sel: s.sel && list.some((x) => x.id === s.sel) ? s.sel : s.sel }));
}

/** download every character (or some) with all their pictures as one .zip — keep it, or drag it into any rental */
export function exportCharacters(ids?: string[]) {
  const a = document.createElement("a");
  a.href = `/studio-api/characters/export${ids?.length ? `?ids=${encodeURIComponent(ids.join(","))}` : ""}`;
  a.download = ""; document.body.appendChild(a); a.click(); a.remove();
  // Export all also puts a fresh copy on your Google Drive (when backups are set up) — the newest one there is what
  // the next rental brings back
  if (!ids?.length) fetch("/studio-api/proton?force=1", { method: "POST" }).then(async (r) => {
    if (!r.ok) return;
    const st = await (await fetch("/studio-api/proton")).json().catch(() => ({}));
    const { useJobs } = await import("./jobs");
    useJobs.getState().toast(`Also sending a copy to ${st.cloud || "your drive"} (H3 Studio → exports) — the next rental brings it back`, "good");
  }).catch(() => {});
}
/** bring characters back from an Export .zip: new ones are added, ones you already have are updated */
export async function importCharacters(file: File, mode: "all" | "pictures" = "all"): Promise<ImportResult> {
  clearTimeout(timer); // don't let a pending save overwrite what arrives
  const d = await uploadImport(file, mode);
  await afterImport(d);
  return d;
}
/** an import finished (yours, or the rental's own restore from Proton Drive): pick up what came in */
export async function afterImport(d: ImportResult | undefined) {
  clearTimeout(timer);
  // results that came along show up in every tab's results right away (and ones hidden as "not here" are looked at again)
  import("./jobs").then((m) => { m.resetMissing(); return m.syncJobs(); }).catch(() => {});
  const l = await loadState<Character[]>("characters");
  useCharacters.setState({ list: withAge(Array.isArray(l) ? l : []), loaded: true });
  // scenes, presets, chats, prompt files or preferences came along: start fresh so every part of the Studio picks them up
  if (d?.extras && Object.keys(d.extras).some((k) => k !== "packs")) setTimeout(() => location.reload(), 2500);
}
export const importNote = (r: { added: number; updated: number; kept_newer?: number; refused: string[]; aged?: string[]; extras?: Record<string, number | boolean> }) =>
  [r.added && `${r.added} character${r.added > 1 ? "s" : ""} added`, r.updated && `${r.updated} updated`, r.kept_newer && `${r.kept_newer} kept as you have them (yours are newer)`,
    r.extras?.scenes && `${r.extras.scenes} scene${r.extras.scenes === 1 ? "" : "s"}`, r.extras?.scene_presets && "scene presets", r.extras?.presets && "presets",
    r.extras?.packs && "prompt files", r.extras?.settings && "your preferences",
    r.aged?.length && `${r.aged.length} had no age, set to 25 (change it under Looks → Age): ${r.aged.slice(0, 3).join(", ")}`,
    r.refused.length && `${r.refused.length} refused (age under 18): ${r.refused.slice(0, 3).join(", ")}`].filter(Boolean).join(" · ") || "Nothing new in that file";

/** put a finished picture into one of their site sets (made if missing), e.g. "Beach at dusk" · premium */
export function addToSiteSet(
  charId: string,
  title: string,
  tier: "free" | "premium",
  file: FileRef,
  opts?: { setKey?: string; rating?: "sfw" | "suggestive" | "explicit"; tags?: string[]; shotRole?: string },
) {
  const st = useCharacters.getState();
  const c = st.list.find((x) => x.id === charId);
  if (!c) return;
  const sets = [...(c.site?.sets ?? [])];
  let i = opts?.setKey ? sets.findIndex((x) => x.set_key === opts.setKey) : -1;
  if (i < 0) i = sets.findIndex((x) => x.tier === tier && x.title.toLowerCase() === title.toLowerCase() && (!opts?.setKey || x.set_key === opts.setKey));
  if (i < 0) {
    const key = opts?.setKey || `${tier}-${title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40) || "set"}-${Date.now().toString(36)}`;
    sets.push({ set_key: key, title, description: "", tier, rating: opts?.rating ?? (tier === "premium" ? "suggestive" : "sfw"), items: [] });
    i = sets.length - 1;
  }
  if (sets[i].items.some((x) => x.filename === file.filename && x.subfolder === file.subfolder)) return;
  const item: SiteItem = {
    ...file,
    ...(opts?.rating ? { rating: opts.rating } : {}),
    ...(opts?.tags?.length ? { tags: opts.tags } : {}),
    ...(opts?.shotRole ? { shot_role: opts.shotRole } : {}),
  };
  sets[i] = { ...sets[i], items: [...sets[i].items, item] };
  st.save({ ...c, site: { ...c.site, sets } });
}

/** remove older sets whose set_key matches any of the given canonical tags (clean or timestamped) before regenerating those exact packs */
export function replaceSiteSetsByTag(charId: string, setTags: string[]) {
  if (!setTags.length) return;
  const st = useCharacters.getState();
  const c = st.list.find((x) => x.id === charId);
  const existing = c?.site?.sets;
  if (!c || !existing?.length) return;
  const next = existing.filter((s) => {
    const k = (s.set_key || "").toLowerCase();
    return !setTags.some((raw) => {
      const tag = raw.toLowerCase();
      return k === tag || k.startsWith(`${tag}-`) || k.includes(`-${tag}-`) || k.endsWith(`-${tag}`);
    });
  });
  if (next.length !== existing.length) st.save({ ...c, site: { ...c.site, sets: next } });
}

/** the picture that shows their face best: your pick on their identity card, else the face close-up, else the front */
export function faceView(c: Character): View | null {
  const f = c.identity?.face;
  if (f && c.views[f]) return f;
  return c.views.face ? "face" : c.views.front ? "front" : null;
}

export function newCharacter(p: Partial<Character> = {}): Character {
  return {
    id: `c${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`,
    name: "New character", age: 25, gender: "female", style: "anime",
    hair: "", eyes: "", body: "", ethnicity: "", outfit: "", details: "", personality: "",
    loras: [], views: {}, createdAt: Date.now(), updatedAt: Date.now(), ...p,
  };
}

/** jobs that make a character view: keep the result in the library when they finish */
useJobs.subscribe((s, prev) => {
  for (const j of s.jobs) {
    if (j.status !== "done" || !j.meta?.charId) continue;
    const before = prev.jobs.find((x) => x.id === j.id);
    if (before?.status === "done") continue;
    const out = j.outputs.find((o) => o.kind === "image" && o.type === "output");
    if (!out) continue;
    const id = j.meta.charId as string;
    const st = useCharacters.getState();
    const saved = st.setView(id, j.meta.view as View, out);
    saved.catch((e) => useJobs.getState().toast(`Couldn't save the view: ${e.message}`, "bad"));
    // copied by Krea 2 Edit, finished in their anime model
    const redraw = j.meta.redraw as "anima" | "noob" | undefined;
    if (redraw && j.meta.view !== "cutout" && j.meta.view !== "sheet" && j.meta.view !== "faces") saved.then(() => import("./sheet")).then(({ redrawView }) => redrawView(id, j.meta!.view as View, redraw))
      .catch((e) => useJobs.getState().toast(`Couldn't redraw it: ${e.message}`, "bad"));
    // made the front first because you asked for the full sheet: carry on with the sheet now
    if (j.meta.then === "sheet" && j.meta.view === "front") {
      const c = st.list.find((x) => x.id === id);
      if (c) st.setView(id, "front", out).then(() => import("./sheet")).then(({ queueFullSheet }) => queueFullSheet(useCharacters.getState().list.find((x) => x.id === id)!, (j.meta!.bg as "grey" | "white") ?? "grey"))
        .catch((e) => useJobs.getState().toast(`Couldn't start the sheet: ${e.message}`, "bad"));
    }
    // a whole turnaround sheet: cut it into the separate angles too
    if (j.meta.view === "sheet" && !j.meta.single) {
      const order = (j.meta.order as View[]) ?? ["front", "left", "back", "threeq"];
      // the face panel is cut to head and shoulders, so it works as her face close-up
      splitSheet(out, order.length, order.flatMap((v, i) => (v === "face" ? [i] : []))).then(async (parts) => {
        const keepFront = !!useCharacters.getState().list.find((c) => c.id === id)?.views.front;
        for (let i = 0; i < parts.length; i++) {
          if (order[i] === "front" && keepFront) continue; // your own front picture stays the main one
          await useCharacters.getState().setView(id, order[i], parts[i]);
        }
        useJobs.getState().toast("Sheet done — cut into the separate angles. Redo any single one in the sheet maker if it's off.", "good", "characters");
      }).catch((e) => useJobs.getState().toast(`Couldn't cut the sheet into views: ${e.message}`, "bad"));
    }
  }
});

/** read a profile the extractor returned (JSON somewhere in the text) */
export function parseExtracted(raw: string): Partial<Character> | null {
  const text = raw.replace(/<think>[\s\S]*?<\/think>/g, "");
  if (!text.includes("{")) return null;
  try {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const d = looseJson<any>(text);
    const g = String(d.gender ?? "").toLowerCase();
    return {
      name: String(d.name ?? "").trim() || "Unnamed", age: Number(d.age) || 25, // no age given: an adult by default
      gender: g.startsWith("m") ? "male" : g.startsWith("f") ? "female" : "other",
      hair: d.hair ?? "", eyes: d.eyes ?? "", body: d.body ?? "", ethnicity: d.ethnicity ?? "", outfit: d.outfit ?? "",
      details: d.details ?? "", personality: d.personality ?? "",
      ...(d.style === "anime" || d.style === "realistic" ? { style: d.style } : {}),
    };
  } catch { return null; }
}

/** the developer's export format (see README: "Character creator format") */
export function fromCreatorJson(d: any): Partial<Character> | null {
  if (!d || typeof d !== "object" || !d.name) return null;
  const a = d.appearance ?? {};
  const g = String(d.gender ?? "").toLowerCase();
  return {
    name: d.name, age: Number(d.age) || 25, gender: g.startsWith("m") ? "male" : g.startsWith("f") ? "female" : "other",
    style: d.style === "realistic" ? "realistic" : "anime",
    hair: a.hair ?? "", eyes: a.eyes ?? "", body: a.body ?? "", ethnicity: a.ethnicity ?? "", outfit: a.outfit ?? "", details: a.details ?? "",
    personality: d.personality ?? "", source: d.id ? `creator:${d.id}` : "creator",
  };
}

/** the model that makes this character's pictures: realistic → Krea 2, anime → Anima or Illustrious */
export function charModel(c: Character): "krea2" | "anima" | "noob" {
  if (c.style === "realistic") return "krea2";
  return c.animeModel ?? (c.sheet?.model === "noob" || c.frame?.model === "noob" ? "noob" : "anima");
}
/** their own checkpoint for a model (shared with the sheet maker), or undefined for the official one */
export function charCkpt(c: Character, model: "krea2" | "anima" | "noob" = charModel(c)): string | undefined {
  return c.sheet?.ckpt?.[model === "krea2" ? "krea" : model] || undefined;
}
/** LoRA family for a model */
export const familyOfModel = (m: "krea2" | "anima" | "noob") => (m === "noob" ? "sdxl" : m) as "krea2" | "anima" | "sdxl";
