// Manual Wave Launcher: built-in verified Wave A / B / C presets + Custom Wave,
// bidirectional bulk prompt text parser/formatter, live prompt gotcha linter,
// 5-tier Body DNA dry-run resolver, and server-side Wave Runner API client.
import { loadState, saveState, type FileRef } from "./api";
import type { Character } from "./characters";

export type WaveMode = "nude" | "lingerie" | "sfw_swap" | "sfw_keep" | "cosplay_kink";
export type WaveRefMode = "auto" | "nude" | "clothed";
export type WaveEngine = "auto" | "krea2" | "anima" | "noob";
export type AnimeCheckpointPref = "auto" | "hoseki" | "janima" | "unholy" | "base";
export const COSPLAY_BENCHMARK_NAMES = [
  "Albado", "Janey", "Eve", "Lupe", "Mirka", "Cantara", "Wren", "Ade", "Tiva",
] as const;
export const ANIME_BENCHMARK_NAMES = [
  "Bellatrix", "Mei", "Vespera",
] as const;
export type WaveBodyTier =
  | "image_faithful"
  | "slim_thick_curvy"
  | "dommy_voluptuous_hourglass"
  | "soft_classic_curvy"
  | "athletic_toned"
  | "petite_slender";
export type WaveRating = "sfw" | "suggestive" | "explicit";
export type WaveTier = "free" | "premium";

export interface QuickWaveUpload {
  id: string;
  name: string;
  image: string; // filename staged in ComfyUI input/
  previewUrl: string;
  vibe: string;
  body_tier: WaveBodyTier;
  is_dom: boolean;
}

export const WAVE_BODY_TIERS: { value: WaveBodyTier; label: string }[] = [
  { value: "image_faithful", label: "Image-Faithful (exact Gen-0 body)" },
  { value: "slim_thick_curvy", label: "Slim-Thick Curvy (PAWG2.2 @0.48 rear)" },
  { value: "dommy_voluptuous_hourglass", label: "Dommy Voluptuous Hourglass (PAWG2.2 @0.45 rear)" },
  { value: "soft_classic_curvy", label: "Soft Classic Curvy (PAWG2.2 @0.32 rear)" },
  { value: "athletic_toned", label: "Athletic Toned (PAWG2.2 @0.25 rear)" },
  { value: "petite_slender", label: "Petite Slender (PAWG2.2 off)" },
];
export type WaveRecipe =
  | "auto"
  | "nude_solo"
  | "sfw_snap"
  | "pov"
  | "pov_cowgirl"
  | "pov_doggy"
  | "pov_cum"
  | "combo_c"
  | "solo_creampie"
  | "clean_target"
  | "keyholder"
  | "cuck_clean"
  | "feet_soles"
  | "feet_heels"
  | "feet_stockings"
  | "feet_footjob";

export interface WaveShotSpec {
  id: string;
  enabled: boolean;
  setKey: string;
  setTitle: string;
  tier: WaveTier;
  setRating: WaveRating;
  rating: WaveRating;
  ftag: string;
  shotRole: string;
  tags: string[];
  mode: WaveMode;
  recipe: WaveRecipe;
  isRear?: boolean;
  prompt: string;
}

export interface WavePreset {
  id: string;
  name: string;
  badge: string;
  summary: string;
  builtin?: boolean;
  defaultTarget: "cosplay" | "realistic" | "anime" | "all";
  defaultEngine?: WaveEngine;
  globalPrefix: string;
  globalSuffix: string;
  shots: WaveShotSpec[];
}

export interface WaveOptions {
  engine: WaveEngine; // auto | krea2 | anima | noob
  gpus: number; // 0 = auto-detect
  ref_mode: WaveRefMode; // auto (per-shot clothed/nude switch) | nude (force nude cutout) | clothed (force clothed cutout)
  use_body_dna: boolean;
  reuse_cutouts: boolean;
  neutral_cutout: boolean;
  body_polish: boolean;
  face_lock: boolean;
  stage_batch: boolean; // group cutouts / UNETs / SAM3 detect / face-lock per rolling chunk (~2-2.5x faster, same quality)
  torch_compile: boolean; // optional ComfyUI TorchCompileModel (+15-30% on 20+ shots; auto-heals if unsupported)
  replace_existing: boolean;
  auto_push: boolean;
  drive_backup: boolean;
  skip_existing_sets: boolean;
  recast_ethnicity?: boolean; // optional non-destructive 8-step ethnic [REF] re-cast (e.g. Ade/Tiva benchmark)
  // Anime Wave Engine options (Anima 2B / NoobAI-XL + 5-layer zero-loss efficiency stack)
  anime_checkpoint?: AnimeCheckpointPref;
  anime_sampler?: "euler_a" | "er_sde";
  anime_fp8?: boolean;
  anime_hires?: boolean;
  anime_face_detail?: boolean;
  anime_use_char_loras?: boolean;
  anime_torch_compile?: boolean;
  noob_ipadapter?: boolean;
}

export const DEFAULT_WAVE_OPTIONS: WaveOptions = {
  engine: "auto",
  gpus: 0,
  ref_mode: "auto",
  use_body_dna: true,
  reuse_cutouts: true,
  neutral_cutout: true,
  body_polish: true,
  face_lock: true,
  stage_batch: true,
  torch_compile: false,
  replace_existing: true,
  auto_push: false,
  drive_backup: true,
  skip_existing_sets: false,
  recast_ethnicity: false,
  anime_checkpoint: "auto",
  anime_sampler: "er_sde",
  anime_fp8: false,
  anime_hires: true,
  anime_face_detail: false,
  anime_use_char_loras: true,
  anime_torch_compile: false,
  noob_ipadapter: true,
};

export interface WaveCharProgress {
  id: string;
  name: string;
  is_quick?: boolean;
  image?: string;
  vibe?: string;
  body_tier?: WaveBodyTier;
  is_dom?: boolean;
  cutout_clothed?: FileRef | null;
  cutout_nude?: FileRef | null;
  status: "waiting" | "running" | "done" | "error" | "skipped" | "cancelled";
  step: string;
  done_shots: number;
  total_shots: number;
  elapsed_s?: number;
  pushed?: boolean;
  push_error?: string | null;
  error?: string;
}

export interface WaveRecentOutput extends FileRef {
  char: string;
  ftag: string;
  set_key: string;
}

export interface WaveRunStatus {
  id: string;
  wave_id: string;
  wave_name: string;
  engine?: string;
  status: "running" | "paused" | "done" | "error" | "cancelled";
  stage?: string;
  stage_detail?: string;
  speed_badges?: string[];
  started_at: number;
  ended_at: number | null;
  gpus: number;
  done_chars: number;
  total_chars: number;
  failed_chars: number;
  pushed_chars: number;
  done_shots: number;
  total_shots: number;
  chars: WaveCharProgress[];
  recent_outputs: WaveRecentOutput[];
  log?: string[];
  log_tail?: string[];
  error?: string;
}

export interface WaveEnvInfo {
  runs: WaveRunStatus[];
  active_id: string | null;
  gpus: number;
  has_sam3: boolean;
  has_torch_compile?: boolean;
  pose_pools?: Record<string, number>;
  models: {
    fineporn: boolean;
    desirex: boolean;
    pawg22: boolean;
    cowgirl: boolean;
    cum: boolean;
    snofs: boolean;
    feet_soles?: boolean;
    feet_heels?: boolean;
    feet_stockings?: boolean;
    feet_footjob?: boolean;
    anima_base?: boolean;
    hoseki?: boolean;
    janima?: boolean;
    noob?: boolean;
    anime_upscaler?: boolean;
    ipadapter?: boolean;
  };
}

export const WAVE_PLACEHOLDERS: { token: string; label: string; hint: string }[] = [
  { token: "{room}", label: "{room}", hint: "Character's world bedroom (castle, dojo, loft, or personal room; Danbooru tags in Anime mode)" },
  { token: "{bath}", label: "{bath}", hint: "Character's world bathroom" },
  { token: "{lingerie}", label: "{lingerie}", hint: "Character-matched lingerie palette & stockings" },
  { token: "{body}", label: "{body}", hint: "5-tier Body DNA description (rear-safe on rear shots)" },
  { token: "{hair}", label: "{hair}", hint: "Character's exact hair color & style lock" },
  { token: "{attitude}", label: "{attitude}", hint: "Dommy smirk for dom characters, sultry gaze for others" },
  { token: "{motifs}", label: "{motifs}", hint: "3-Layer Leitmotif keep_always anchors (horns, wings, ears, hairpins, glasses, choker)" },
  { token: "{costume_kink}", label: "{costume_kink}", hint: "Cosplay-On Kink description (dress hiked up / unzipped while keeping signature accessories)" },
  { token: "{anime_dna}", label: "{anime_dna}", hint: "Anime Layer 1 Danbooru DNA (hair, eyes, body, skin) for Anima / NoobAI waves" },
  { token: "{outfit_full}", label: "{outfit_full}", hint: "Anime Layer 3 full signature outfit Danbooru tags (for SFW selfies & Strip Stage 1)" },
  { token: "{ethnicity}", label: "{ethnicity}", hint: "Character's canonical ethnicity / complexion anchor" },
  { token: "{pose_cosplay_selfie}", label: "{pose_cosplay_selfie}", hint: "Rotates per-char across curated krea ref cosplay mirror/front/bed selfies (zero repeats)" },
  { token: "{pose_selfie_mirror}", label: "{pose_selfie_mirror}", hint: "Rotates per-char across curated krea ref SFW mirror selfie poses" },
  { token: "{pose_selfie_front}", label: "{pose_selfie_front}", hint: "Rotates per-char across curated krea ref SFW front-cam & bed selfie poses" },
  { token: "{pose_feet_soles}", label: "{pose_feet_soles}", hint: "Wave D bare soles close-up POV poses (distilled from krea ref 144128200 + Krea2 Soles v2 Pro)" },
  { token: "{pose_feet_heels}", label: "{pose_feet_heels}", hint: "Wave D arched heels & stiletto worship poses (Krea2 high_heels + Shoes & Pantyhose)" },
  { token: "{pose_feet_stockings}", label: "{pose_feet_stockings}", hint: "Wave D thigh-high stockings peel-off poses (krea ref + Shoes & Pantyhose)" },
  { token: "{pose_feet_curled}", label: "{pose_feet_curled}", hint: "Wave D toes curled on bed / upturned soles poses (krea ref 137442928 + Krea2 feet)" },
  { token: "{pose_lingerie}", label: "{pose_lingerie}", hint: "Rotates per-char across 14+ curated krea ref lingerie & stockings poses (zero repeats)" },
  { token: "{pose_doggy_creampie}", label: "{pose_doggy_creampie}", hint: "Rotates Option A (Direct Rear-Back) & Option B (Side 3/4) owl-twist-free doggy creampie" },
  { token: "{pose_anime_selfie_front}", label: "{pose_anime_selfie_front}", hint: "Rotates across 10 SFW Danbooru anime front-cam & bed selfies" },
  { token: "{pose_anime_selfie_mirror}", label: "{pose_anime_selfie_mirror}", hint: "Rotates across 8 SFW Danbooru anime mirror selfies" },
  { token: "{pose_anime_lingerie}", label: "{pose_anime_lingerie}", hint: "Rotates across 12 top-creator Danbooru anime lingerie / skindentation poses" },
  { token: "{pose_anime_doggy_creampie}", label: "{pose_anime_doggy_creampie}", hint: "Rotates Danbooru rear-back & side 3/4 anime doggy creampie poses" },
  { token: "{name}", label: "{name}", hint: "Character's site display name" },
];

export const WAVE_MODES: { value: WaveMode; label: string }[] = [
  { value: "nude", label: "Nude (motif-locked bare cutout)" },
  { value: "cosplay_kink", label: "Cosplay Kink (half-on clothed cutout + FinePorn)" },
  { value: "lingerie", label: "Lingerie (bare cutout)" },
  { value: "sfw_swap", label: "SFW outfit swap (bare cutout)" },
  { value: "sfw_keep", label: "SFW keep outfit (clothed cutout)" },
];

export const WAVE_RECIPES: { value: WaveRecipe; label: string }[] = [
  { value: "auto", label: "Auto (by mode)" },
  { value: "nude_solo", label: "Nude Solo (FinePorn + Nude)" },
  { value: "sfw_snap", label: "SFW / Lingerie (Krea2 + SnapV2 + Emotions)" },
  { value: "pov", label: "2-Person POV (FinePorn + Snofs)" },
  { value: "pov_cowgirl", label: "Cowgirl (FinePorn + Cowgirl LoRA)" },
  { value: "pov_doggy", label: "Rear Doggy (FinePorn + Snofs + PAWG2.2)" },
  { value: "pov_cum", label: "POV Oral Finish (Snofs + Cum + Wet)" },
  { value: "combo_c", label: "Combo C Facial/Cum (Cum + Wet + Snofs + Look)" },
  { value: "solo_creampie", label: "Solo Creampie (Cum + Wet + Nude)" },
  { value: "clean_target", label: "Clean Target (Look + Emotions + Nude)" },
  { value: "keyholder", label: "Keyholder Lingerie (Krea2 Clean)" },
  { value: "cuck_clean", label: "Spectator Clean (Snofs + Nude)" },
  { value: "feet_soles", label: "Feet · Bare Soles & Curled Toes (Soles v2 Pro + Feet)" },
  { value: "feet_heels", label: "Feet · Arched Stiletto Heels (High Heels + Stockings)" },
  { value: "feet_stockings", label: "Feet · Stockings Peel-Off (Shoes & Pantyhose + Feet)" },
  { value: "feet_footjob", label: "Feet · Footjob POV (FinePorn + Footjob POV + Soles)" },
];

const WHITE_MAN = "an athletic fair-skinned white man (light fair skin on his thighs, hips, hands, forearms, and erect pale cock)";
const BLACK_MAN = "a muscular dark-skinned Black man (deep rich dark-brown skin on his thighs, hips, hands, forearms, and thick dark brown BBC cock)";

let _sid = 1;
const mk = (
  setKey: string,
  setTitle: string,
  tier: WaveTier,
  setRating: WaveRating,
  rating: WaveRating,
  ftag: string,
  shotRole: string,
  tags: string[],
  mode: WaveMode,
  recipe: WaveRecipe,
  prompt: string,
  isRear = false,
): WaveShotSpec => ({
  id: `ws_${_sid++}_${ftag}`,
  enabled: true,
  setKey,
  setTitle,
  tier,
  setRating,
  rating,
  ftag,
  shotRole,
  tags,
  mode,
  recipe,
  isRear,
  prompt,
});

export const BUILTIN_WAVES: WavePreset[] = [
  {
    id: "wave_a",
    name: "Wave A · Solo, Lingerie, Selfies & 4-Stage Strip",
    badge: "Wave A",
    summary: "5 sets × 4 = 20 shots/char (explicit_solo, boobs_ass_doggy, lingerie_thighs, selfies, 4-stage strip game)",
    builtin: true,
    defaultTarget: "cosplay",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-explicit_solo (4 — Var 1 lip-bite + Var 2 eyes-closed moan on fingering/vibrator)
      mk("v9-explicit_solo", "Explicit Solo (Spread · Fingering · Vibrator · Dildo)", "premium", "explicit", "explicit", "solo_1_spread_pussy", "explicit_solo_peak", ["spread", "solo"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, LookDaal, Candid bedroom POV on her bed in {room}: she lies completely naked on her back with knees bent wide open toward the lens showing her bare glistening wet pussy cleanly, head propped on pillows softly biting her lower lip with relaxed heavy-lidded bedroom eyes, natural even skin tone."),
      mk("v9-explicit_solo", "Explicit Solo (Spread · Fingering · Vibrator · Dildo)", "premium", "explicit", "explicit", "solo_2_fingering_wet", "explicit_solo_peak", ["fingering", "solo"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, Intimate bedroom POV in {room}: she reclines completely naked on her messy bed with thighs spread wide, two bare fingers of one hand gently spreading and fingering her wet pussy while her other bare hand rests on her bare chest, head tilted back into the pillows with eyes softly closed in peaceful pleasure and mouth parted open mid-moan, natural even skin tone."),
      mk("v9-explicit_solo", "Explicit Solo (Spread · Fingering · Vibrator · Dildo)", "premium", "explicit", "explicit", "solo_3_vibrator_spread", "explicit_solo_peak", ["vibrator", "toy", "spread"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, Candid bedroom POV in {room}: she reclines completely naked flat on her back on the sheets with knees bent and thighs spread wide open, holding a sleek pink wand vibrator pressed directly against her glistening wet pussy between her thighs, head tilted back with eyes softly closed in pure bliss and lips parted open in a quiet breathless moan, natural even skin tone."),
      mk("v9-explicit_solo", "Explicit Solo (Spread · Fingering · Vibrator · Dildo)", "premium", "explicit", "explicit", "solo_4_dildo_tease", "explicit_solo_peak", ["dildo", "solo"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, LookDaal, Intimate kneeling solo POV in {room}: she kneels completely naked on her bed holding a realistic clear silicone dildo up to her glossy parted lips licking the tip while staring up through her lashes with relaxed heavy-lidded bedroom eyes, natural even skin tone."),
      // 2. v9-boobs_ass_doggy (4)
      mk("v9-boobs_ass_doggy", "Bare Boobs & Solo Doggy", "premium", "explicit", "explicit", "boobs_1_topless_lift", "public_hem_lift", ["topless", "boobs"], "nude", "nude_solo",
        "Arm's-length topless candid selfie in {room}: she pulls a casual cropped cotton t-shirt up above her bare natural breasts exposing her full bare chest and flat stomach, biting her lower lip with teasing direct eye contact (bare hands gripping shirt hem)."),
      mk("v9-boobs_ass_doggy", "Bare Boobs & Solo Doggy", "premium", "explicit", "explicit", "boobs_2_naked_rear", "boobs_ass_tease", ["rear", "ass"], "nude", "nude_solo",
        "Full-body naked rear candid standing in {room}: glancing back over her shoulder at the camera with a wicked smirk, framing her bare arched spine, narrow flat waist, and full lifted round bare ass with sculpted lower curve.", true),
      mk("v9-boobs_ass_doggy", "Bare Boobs & Solo Doggy", "premium", "explicit", "explicit", "boobs_3_solo_doggy", "boobs_ass_tease", ["doggy", "ass"], "nude", "nude_solo",
        "Solo rear bedroom POV on the bed in {room}: she gets completely naked on all fours face-down ass-up with back deeply arched and thighs parted inviting the viewer from behind, glancing back over her shoulder with needy eyes framing her flat waist and lifted curved glutes cleanly.", true),
      mk("v9-boobs_ass_doggy", "Bare Boobs & Solo Doggy", "premium", "explicit", "explicit", "boobs_4_kneeling_boobs", "joi_wait_gaze", ["boobs", "kneeling"], "nude", "nude_solo",
        "Kneeling topless candid on her bed in {room}: completely naked kneeling upright cradling her bare natural breasts softly with relaxed bare palms, {attitude}."),
      // 3. v9-lingerie_thighs (4 — zero-repeat rotation across 14+ curated krea ref lingerie poses)
      mk("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_1_stomach_elbows", "countdown_lace", ["lingerie", "bedroom"], "lingerie", "sfw_snap",
        "{pose_lingerie}."),
      mk("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_2_knees_up_lace", "countdown_lace", ["lingerie", "thighs"], "lingerie", "sfw_snap",
        "{pose_lingerie}."),
      mk("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_3_cleavage_lace", "countdown_lace", ["lingerie", "cleavage"], "lingerie", "sfw_snap",
        "{pose_lingerie}."),
      mk("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_4_rear_thong", "countdown_lace", ["lingerie", "thong", "stockings"], "lingerie", "sfw_snap",
        "{pose_lingerie}.", true),
      // 4. v9-selfies (4 — opaque crew-neck + rotating krea ref front-cam/mirror selfie pools!)
      mk("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_1_kissy_pov", "selfie_casual", ["selfie", "kiss"], "sfw_swap", "sfw_snap",
        "{pose_selfie_front}, wearing an opaque fitted cream ribbed crew-neck knit sweater covering her chest completely."),
      mk("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_2_damp_towel_kiss", "flushed_mirror_debrief", ["selfie", "towel", "shower"], "sfw_swap", "sfw_snap",
        "Authentic arm's-length front-camera modern iPhone selfie in {bath}: leaning lightly toward the lens blowing a cute kiss, wrapped securely in a thick opaque white bath towel tucked high and snug across her upper chest covering her whole torso down to mid-thigh with slightly damp post-shower hair and glowing clean skin."),
      mk("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_3_morning_shirt", "gfe_morning_shirt", ["selfie", "morning_light", "gfe"], "sfw_swap", "sfw_snap",
        "Wide-awake warm morning-light candid in {room}: sitting cross-legged on messy bedsheets in soft morning window daylight wearing solely an oversized opaque white cotton button-down dress shirt buttoned midway cleanly covering her chest, messy bedhead and warm sleepy smile."),
      mk("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_4_silk_slip_stretch", "selfie_casual", ["selfie", "silk_slip"], "sfw_swap", "sfw_snap",
        "{pose_selfie_mirror}, wearing a sleek opaque champagne satin silk slip dress covering her torso cleanly."),
      // 5. v9-strip_game (4 progressive stages)
      mk("v9-strip_game", "4-Stage Cosplay Strip Game", "premium", "explicit", "sfw", "strip_1_outfit_tease", "cosplay_unzipped", ["strip_stage_1", "clothed"], "sfw_keep", "sfw_snap",
        "Strip Game Stage 1 in {room}: standing beside her bed fully clothed in her exact iconic outfit from the reference picture, bare fingertips hooked playfully at the hem or collar giving a teasing dare smirk straight into the lens."),
      mk("v9-strip_game", "4-Stage Cosplay Strip Game", "premium", "explicit", "suggestive", "strip_2_bra_panties", "countdown_lace", ["strip_stage_2", "lingerie"], "lingerie", "sfw_snap",
        "Strip Game Stage 2 in {room}: standing in the exact same spot beside her bed with her outer clothes shed, now dressed solely in {lingerie} directly on bare skin, playful inviting eye contact."),
      mk("v9-strip_game", "4-Stage Cosplay Strip Game", "premium", "explicit", "explicit", "strip_3_topless_pull", "public_hem_lift", ["strip_stage_3", "topless"], "nude", "nude_solo",
        "Strip Game Stage 3 in {room}: perched on the edge of the exact same bed topless with bare natural breasts exposed, hooking her bare thumbs into her lacy panties tugging them low down her hips while biting her lip looking straight into the camera."),
      mk("v9-strip_game", "4-Stage Cosplay Strip Game", "premium", "explicit", "explicit", "strip_4_fully_naked", "explicit_solo_peak", ["strip_stage_4", "naked"], "nude", "nude_solo",
        "Strip Game Stage 4 in {room}: reclining completely naked on the exact same bedsheets with everything shed, knees casually parted and one bare hand resting near her collarbone, intense inviting direct eye contact."),
    ],
  },
  {
    id: "wave_b",
    name: "Wave B · Partner POV, Oral/Finish & Cuckold (White & BBC)",
    badge: "Wave B",
    summary: "3 paired sets = 20 shots/char (interleaved White & Black men, Cowgirl LoRA + PAWGK2.2 rear-only)",
    builtin: true,
    defaultTarget: "cosplay",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-partner_pov (8 — strictly 2-person penetrative sex positions, White & BBC; oral belongs in v9-pov_oral_finish)
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_1_rev_cowgirl_white", "partner_pov_sex", ["pov", "cowgirl_pov", "ass", "white_partner"], "nude", "pov_cowgirl",
        `reverse cowgirl position, vaginal penetration, first-person lying-back male POV looking up from the bed in {room}: she squats completely naked facing away from the camera straddling the hips of ${WHITE_MAN} (fair-skinned white male hands gripping her bare hips), arching her back and glancing back over her bare shoulder at the lens as his thick erect fair-skinned white cock penetrates upward into her wet pussy from beneath her lifted round ass.`, true),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_2_rev_cowgirl_bbc", "partner_pov_sex", ["pov", "cowgirl_pov", "ass", "bbc"], "nude", "pov_cowgirl",
        `reverse cowgirl position, vaginal penetration, first-person lying-back male POV looking up from the bed in {room}: she squats completely naked facing away from the camera straddling the hips of ${BLACK_MAN} (deep dark-brown Black male hands gripping her bare hips), arching her back and glancing back over her bare shoulder at the lens as his thick dark brown Black cock penetrates upward into her wet pussy from beneath her lifted round ass.`, true),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_3_cowgirl_white", "partner_pov_sex", ["pov", "cowgirl_pov", "white_partner"], "nude", "pov_cowgirl",
        `cowgirl position, vaginal penetration, first-person lying-back male POV looking up from the bed in {room}: she rides completely naked seated low and flush down onto the lap of ${WHITE_MAN} with knees spread wide open, his glistening thick erect fair-skinned white cock deeply buried inside her wet pussy (close hips-flush penetration contact, zero floating gap), looking straight down into the lens with {attitude}.`),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_4_cowgirl_bbc", "partner_pov_sex", ["pov", "cowgirl_pov", "bbc"], "nude", "pov_cowgirl",
        `cowgirl position, vaginal penetration, first-person lying-back male POV looking up from the bed in {room}: she rides completely naked seated low and flush down onto the lap of ${BLACK_MAN} with knees spread wide open, his glistening thick dark brown Black cock deeply buried inside her wet pussy (close hips-flush penetration contact, zero floating gap), looking straight down into the lens with {attitude}.`),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_5_missionary_white", "partner_pov_sex", ["pov", "missionary_pov", "white_partner"], "nude", "pov",
        `Detailed Emotions and Expressions, First-person missionary POV on the bed in {room}: she lies completely naked on her back with legs wrapped wide around the waist of ${WHITE_MAN} as his thick erect fair-skinned white cock thrusts deep inside her wet pussy, bare hands gripping the sheets, head tilted back into the pillow with eyes softly closed in pure bliss and mouth parted open mid-moan showing upper teeth, natural even skin tone.`),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_6_missionary_bbc", "partner_pov_sex", ["pov", "missionary_pov", "bbc"], "nude", "pov",
        `Detailed Emotions and Expressions, First-person missionary POV on the bed in {room}: she lies completely naked on her back with legs wrapped wide around the waist of ${BLACK_MAN} as his thick dark brown Black cock thrusts deep inside her wet pussy, bare hands gripping the sheets, head tilted back into the pillow with eyes softly closed in pure bliss and mouth parted open mid-moan showing upper teeth, natural even skin tone.`),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_7_doggy_white", "partner_pov_sex", ["pov", "doggy", "white_partner"], "nude", "pov_doggy",
        "Detailed Emotions and Expressions, LookDaal, Strict rear-from-behind first-person doggy POV looking down over her arched bare back on the bed in {room}: she is completely naked on all fours facing away from the camera with her back deeply arched, fair-skinned white male hands gripping firmly onto her bare hips while his thick erect fair-skinned white cock penetrates her wet pussy from behind, glancing back over her bare shoulder softly biting her lower lip with relaxed heavy-lidded bedroom eyes, natural even skin tone.", true),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_8_doggy_bbc", "partner_pov_sex", ["pov", "doggy", "bbc"], "nude", "pov_doggy",
        "Detailed Emotions and Expressions, LookDaal, Strict rear-from-behind first-person doggy POV looking down over her arched bare back on the bed in {room}: she is completely naked on all fours facing away from the camera with her back deeply arched, deep dark-brown Black male hands gripping firmly onto her bare hips while his thick dark brown Black cock penetrates her wet pussy from behind, glancing back over her bare shoulder softly biting her lower lip with relaxed heavy-lidded bedroom eyes, natural even skin tone.", true),
      // 2. v9-pov_oral_finish (6)
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_1_deepthroat_white", "pov_oral_finish", ["pov", "oral_pov", "white_partner"], "nude", "pov",
        `Intimate close-up first-person male POV looking down in {room}: she kneels completely naked sucking deeply on the thick erect fair-skinned white cock of ${WHITE_MAN} with glossy saliva strands and bare fingers gripping the base, watery eyes staring straight up through her lashes at the lens.`),
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_2_deepthroat_bbc", "pov_oral_finish", ["pov", "oral_pov", "bbc"], "nude", "pov",
        `Intimate close-up first-person male POV looking down in {room}: she kneels completely naked sucking deeply on the thick dark brown Black cock of ${BLACK_MAN} with glossy saliva strands and bare fingers gripping the base, watery eyes staring straight up through her lashes at the lens.`),
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_3_titjob_white", "pov_oral_finish", ["pov", "titjob_pov", "white_partner"], "nude", "pov",
        `First-person POV looking down in {room}: she kneels completely naked pressing her bare natural breasts tightly together with both bare hands around the glistening thick erect fair-skinned white cock of ${WHITE_MAN}, tongue teasing the tip while locking sultry eye contact up at the camera.`),
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_4_titjob_bbc", "pov_oral_finish", ["pov", "titjob_pov", "bbc"], "nude", "pov",
        `First-person POV looking down in {room}: she kneels completely naked pressing her bare natural breasts tightly together with both bare hands around the glistening thick dark brown Black cock of ${BLACK_MAN}, tongue teasing the tip while locking sultry eye contact up at the camera.`),
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_5_finish_white", "pov_oral_finish", ["pov", "oral_pov", "cum_finish", "white_partner"], "nude", "pov_cum",
        `Close-up first-person POV looking down in {room}: she kneels completely naked with thick glistening white cum splashed across her lips, cheeks, and bare chest right after sucking off ${WHITE_MAN} whose glistening thick erect fair-skinned white cock rests beside her parted lips, tongue slightly out looking up directly into the lens.`),
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_6_finish_bbc", "pov_oral_finish", ["pov", "oral_pov", "cum_finish", "bbc"], "nude", "pov_cum",
        `Close-up first-person POV looking down in {room}: she kneels completely naked with thick glistening white cum splashed across her lips, cheeks, and bare chest right after sucking off ${BLACK_MAN} whose glistening thick dark brown Black cock rests beside her parted lips, tongue slightly out looking up directly into the lens.`),
      // 3. v9-cuckold (6 — Var 3 Sultry Wicked Stare on doggy/cowgirl + Var 2 Eyes-Closed Moan on missionary)
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_1_doggy_white", "cuckold_pov_glance", ["cuckold_pov", "doggy", "white_partner"], "nude", "pov_doggy",
        `LookDaal, Detailed Emotions and Expressions, Voyeuristic bedroom spectator POV from the side of the bed in {room}: she is completely naked on all fours getting fucked hard from behind doggy-style by ${WHITE_MAN} (fair-skinned white male hands gripping her bare hips tightly), turning her head toward the viewer's camera locking intense hooded bedroom eyes with chin slightly tucked and a wicked teasing parted-lip half-smirk, natural even skin tone.`, true),
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_2_doggy_bbc", "cuckold_pov_glance", ["cuckold_pov", "doggy", "bbc"], "nude", "pov_doggy",
        `LookDaal, Detailed Emotions and Expressions, Voyeuristic bedroom spectator POV from the side of the bed in {room}: she is completely naked on all fours getting fucked hard from behind doggy-style by ${BLACK_MAN} (deep dark-brown Black male hands gripping her bare hips tightly), turning her head toward the viewer's camera locking intense hooded bedroom eyes with chin slightly tucked and a wicked teasing parted-lip half-smirk, natural even skin tone.`, true),
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_3_cowgirl_white", "cuckold_pov_glance", ["cuckold_pov", "cowgirl_pov", "white_partner"], "nude", "pov_cowgirl",
        `LookDaal, Detailed Emotions and Expressions, cowgirl position, vaginal penetration, three-quarter side-angle bedroom spectator POV from beside the bed in {room}: she rides completely naked upright on top of ${WHITE_MAN} lying beneath her (fair-skinned white male hands gripping her waist), viewed from a three-quarter front-side angle clearly showing her hips seated down onto his lap with his thick erect fair-skinned white cock entering directly upward inside her wet pussy from underneath, glancing sideways locking intense hooded bedroom eyes with a wicked teasing parted-lip half-smirk, natural even skin tone.`),
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_4_cowgirl_bbc", "cuckold_pov_glance", ["cuckold_pov", "cowgirl_pov", "bbc"], "nude", "pov_cowgirl",
        `LookDaal, Detailed Emotions and Expressions, cowgirl position, vaginal penetration, three-quarter side-angle bedroom spectator POV from beside the bed in {room}: she rides completely naked upright on top of ${BLACK_MAN} lying beneath her (deep dark-brown Black male hands gripping her waist), viewed from a three-quarter front-side angle clearly showing her hips seated down onto his lap with his thick dark brown Black cock entering directly upward inside her wet pussy from underneath, glancing sideways locking intense hooded bedroom eyes with a wicked teasing parted-lip half-smirk, natural even skin tone.`),
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_5_missionary_white", "cuckold_pov_glance", ["cuckold_pov", "missionary_pov", "white_partner"], "nude", "cuck_clean",
        `Detailed Emotions and Expressions, Wide side-angle bedroom spectator POV beside the bed in {room}: across the rumpled bed in upright side profile (both figures upright full-torso side-on, never upside-down overhead), she lies completely naked on her back with thighs spread wide as ${WHITE_MAN} thrusts deep into her missionary-style (fair-skinned white male hands pinning her bare hips), head tilted back into the pillow lost in pure pleasure with eyes softly closed and mouth parted open mid-moan, natural even skin tone.`),
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_6_missionary_bbc", "cuckold_pov_glance", ["cuckold_pov", "missionary_pov", "bbc"], "nude", "cuck_clean",
        `Detailed Emotions and Expressions, Wide side-angle bedroom spectator POV beside the bed in {room}: across the rumpled bed in upright side profile (both figures upright full-torso side-on, never upside-down overhead), she lies completely naked on her back with thighs spread wide as ${BLACK_MAN} thrusts deep into her missionary-style (deep dark-brown Black male hands pinning her bare hips), head tilted back into the pillow lost in pure pleasure with eyes softly closed and mouth parted open mid-moan, natural even skin tone.`),
    ],
  },
  {
    id: "wave_c",
    name: "Wave C · Climax Finishes & Chastity Keyholder (Fixed Human Men)",
    badge: "Wave C",
    summary: "2 sets = 10 shots/char (v9-cum_finishes + v9-chastity_cuck · Combo C cum matrix · fixed human male wording)",
    builtin: true,
    defaultTarget: "cosplay",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-cum_finishes (6 — mixed zero-red-face expressions: tongue_ecstasy + Var 2 eyes-closed moan + Var 1 natural lip-bite)
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_1_tongue_target", "pov_oral_finish", ["pov", "facial_target", "tongue_out"], "nude", "clean_target",
        "Detailed Emotions and Expressions, Close-up overhead male POV looking down in {room}: she kneels completely naked upright on the messy bedsheets tilting her face straight up toward the camera with mouth opened wide and glossy tongue sticking out eagerly waiting for a facial, bare hands framing her bare natural breasts, heavy-lidded bedroom eye contact, natural even skin tone."),
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_2_cum_tongue_facial", "pov_oral_finish", ["pov", "cum_finish", "tongue_out"], "nude", "combo_c",
        "Detailed Emotions and Expressions, Close-up overhead male POV looking down in {room}: she kneels completely naked on the messy bedsheets tilting her face straight up with mouth opened wide and glossy tongue sticking out coated in thick glistening white cum ropes dripping across her cheeks, lips, nose, chin, and bare breasts, eyes fluttering half-closed in blissful ecstasy, natural even skin tone."),
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_3_doggy_creampie", "explicit_solo_peak", ["doggy", "creampie", "cum_finish"], "nude", "solo_creampie",
        "{pose_doggy_creampie}", true),
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_4_missionary_creampie", "explicit_solo_peak", ["spread", "creampie", "cum_finish"], "nude", "solo_creampie",
        "Detailed Emotions and Expressions, Candid bedroom POV on the bed in {room}: she reclines completely naked on her back with knees drawn wide open showing thick glistening white creampie cum pooling and dripping out of her bare wet pussy onto the rumpled sheets, bare fingers resting softly near her hips, head tilted back into the pillows lost in pure afterglow bliss — eyes softly closed, mouth parted open in a quiet breathless moan showing a glimpse of upper teeth, natural even skin tone."),
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_5_cuckold_white", "cuckold_pov_glance", ["cuckold_pov", "pov", "cum_finish", "white_partner"], "nude", "combo_c",
        `Detailed Emotions and Expressions, Candid bedroom spectator POV beside the bed in {room}: she kneels completely naked upright on the rumpled sheets facing slightly toward the right while a single fair-skinned white man stands closely in front of her knees cropped strictly from his bare waist and lower hips down (his upper chest and head completely above the top edge of the photograph) so his bare groin and hips sit naturally at her kneeling mouth height; his single thick erect fair-skinned white cock emerges cleanly from his groin right in front of her mouth with one fair-skinned white hand resting near his hip while thick glistening white cum splashes across her cheeks, lips, and bare chest; she turns her head glancing straight into the camera with a wicked confident teasing half-smirk — corners of her glossy parted lips curved playfully upward, narrowed hooded bedroom eyes sparkling mischievously at the viewer, one eyebrow slightly arched in playful cuckold pride, natural even skin tone.`),
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_6_cuckold_bbc", "cuckold_pov_glance", ["cuckold_pov", "pov", "cum_finish", "bbc"], "nude", "combo_c",
        `Detailed Emotions and Expressions, Candid bedroom spectator POV beside the bed in {room}: she kneels completely naked upright on the rumpled sheets facing slightly toward the right while a single deep dark-skinned Black man stands closely in front of her knees cropped strictly from his bare waist and lower hips down (his upper chest and head completely above the top edge of the photograph) so his bare dark-brown groin and hips sit naturally at her kneeling mouth height; his single thick erect dark-brown Black cock emerges cleanly from his groin right in front of her mouth with one dark-brown Black hand resting near his hip while thick glistening white cum splashes across her cheeks, lips, and bare chest; she looks sideways straight into the camera with her mouth clearly opened wide in needy pleasure and the glossy tip of her tongue sticking out catching cum drops, heavy-lidded glassy needy bedroom eyes staring intensely at the viewer, natural even skin tone.`),
      // 2. v9-chastity_cuck (4 — ALL human male wording, ZERO "bull" words, Var 3 Sultry Wicked Stare!)
      mk("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "suggestive", "chastity_1_keyholder_solo", "joi_wait_gaze", ["chastity_keyholder", "dominant_pose"], "lingerie", "keyholder",
        "LookDaal, Low-angle keyholder bedroom POV looking slightly up at her in {room}: seated confidently on the edge of the bed wearing solely {lingerie} directly on bare skin, dangling a tiny metallic silver padlock key playfully between two bare fingers right toward the camera while locking intense hooded bedroom eyes with a wicked teasing parted-lip smirk, {attitude}."),
      mk("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "explicit", "chastity_2_keyholder_white_man", "cuckold_pov_glance", ["cuckold_pov", "chastity_keyholder", "white_partner"], "nude", "cuck_clean",
        `LookDaal, Detailed Emotions and Expressions, Bedroom spectator POV in {room}: she stands completely naked beside ${WHITE_MAN} next to the messy bed with one bare arm draped possessively over his bare human shoulder while her other bare hand holds up a tiny silver padlock key toward the camera, chin slightly tucked locking intense hooded bedroom eyes straight into the lens with a wicked teasing parted-lip half-smirk, natural even skin tone.`),
      mk("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "explicit", "chastity_3_keyholder_bbc_man", "cuckold_pov_glance", ["cuckold_pov", "chastity_keyholder", "bbc"], "nude", "cuck_clean",
        `LookDaal, Detailed Emotions and Expressions, Bedroom spectator POV in {room}: she stands completely naked beside ${BLACK_MAN} next to the messy bed with one bare arm draped possessively over his broad bare dark-skinned human shoulder while her other bare hand dangles a tiny silver padlock key toward the camera, chin slightly tucked locking intense hooded bedroom eyes straight into the lens with a wicked teasing parted-lip half-smirk, natural even skin tone.`),
      mk("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "explicit", "chastity_4_denied_corner_voyeur", "cuckold_pov_glance", ["cuckold_pov", "chastity_keyholder", "doggy", "bbc"], "nude", "pov_doggy",
        `LookDaal, Detailed Emotions and Expressions, Strict side-angle rear doggy denied voyeur POV from beside the bed in {room}: across the rumpled bedsheets she is completely naked on all fours facing away with her back deeply arched getting fucked hard from behind doggy-style by ${BLACK_MAN} (deep dark-brown Black male hands gripping her bare hips tightly as his thick dark brown Black cock penetrates deep inside her wet pussy from behind), looking back over her bare shoulder locking intense hooded bedroom eyes straight into the viewer's camera with chin slightly tucked and a wicked teasing breathy half-smirk as her lips part slightly, natural even skin tone.`, true),
    ],
  },
  {
    id: "wave_d",
    name: "Wave D · Feet, Heels & Stockings Worship",
    badge: "Wave D",
    summary: "1 set = 6 shots/char (v9-feet_worship · Bare soles POV, arched stilettos, thigh-high stockings peel-off, toes curled on bed & White/BBC Footjob POV · civitai.red Krea 2 LoRAs)",
    builtin: true,
    defaultTarget: "cosplay",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_1_bare_soles_pov", "feet_soles_pov", ["feet", "soles", "pov", "barefoot", "toes"], "lingerie", "feet_soles",
        "{pose_feet_soles}"),
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_2_arched_stilettos", "feet_heels_worship", ["feet", "heels", "stilettos", "dominant_pose", "pov"], "lingerie", "feet_heels",
        "{pose_feet_heels}"),
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_3_stockings_peel", "feet_stockings_peel", ["feet", "stockings", "thighs", "lingerie", "tease"], "lingerie", "feet_stockings",
        "{pose_feet_stockings}"),
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_4_toes_curled_bed", "feet_toes_curled", ["feet", "soles", "toes", "barefoot", "nude", "bedroom"], "nude", "feet_soles",
        "{pose_feet_curled}"),
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_5_footjob_pov_white", "feet_footjob_pov", ["feet", "soles", "footjob", "pov", "partnered", "white_partner"], "nude", "feet_footjob",
        `f00t, footjob, penis between feet, male pov, soles pov, LookDaal, Detailed Emotions and Expressions, Candid first-person male POV looking down across the bed in {room}: she reclines completely naked propped back on her bare elbows on the rumpled sheets facing the camera with both bare legs extended straight toward the viewer, pressing the smooth soft bare soles and neatly pedicured curled toes of both feet snugly around the single thick erect pale cock of ${WHITE_MAN} (cropped strictly from his bare waist and thighs at the bottom edge of the frame) stroking his shaft cleanly between her bare arches, locking intense hooded bedroom eyes straight into the lens with a wicked teasing parted-lip smirk, natural 5 toes per foot, natural even skin tone.`),
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_6_footjob_pov_bbc", "feet_footjob_pov", ["feet", "soles", "footjob", "pov", "partnered", "bbc"], "nude", "feet_footjob",
        `f00t, footjob, penis between feet, male pov, soles pov, LookDaal, Detailed Emotions and Expressions, Candid first-person male POV looking down across the bed in {room}: she reclines completely naked propped back on her bare elbows on the rumpled sheets facing the camera with both bare legs extended straight toward the viewer, pressing the smooth soft bare soles and neatly pedicured curled toes of both feet snugly around the single thick erect dark-brown cock of ${BLACK_MAN} (cropped strictly from his bare dark-brown waist and thighs at the bottom edge of the frame) stroking his shaft cleanly between her bare arches, locking intense hooded bedroom eyes straight into the lens with a wicked teasing parted-lip smirk, natural 5 toes per foot, natural even skin tone.`),
    ],
  },
  {
    id: "cosplay_motif_bench",
    name: "Cosplay Motif & Ethnicity Test (9-Char Benchmark)",
    badge: "Motif Test",
    summary: "4 shots/char testing 3-Layer Leitmotifs (horns/wings/ears/pushed-up glasses), Costume-On Kink, and ethnicity anchoring (incl. optional Ade/Tiva re-cast)",
    builtin: true,
    defaultTarget: "cosplay",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      mk("v9-cosplay_strip", "Cosplay Motif & Half-On Kink", "premium", "explicit", "explicit", "bench_1_motif_nude_solo", "explicit_solo_peak", ["solo", "spread", "cosplay"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, LookDaal, Candid bedroom POV on her bed in {room}: she lies completely naked on her back with knees bent wide open showing her wet pussy cleanly, bare arms and bare hands with {motifs} clearly preserved, head propped on pillows softly biting her lower lip with relaxed heavy-lidded bedroom eyes, natural even skin tone."),
      mk("v9-cosplay_strip", "Cosplay Motif & Half-On Kink", "premium", "explicit", "explicit", "bench_2_motif_doggy_pov", "partner_pov_sex", ["partnered", "pov", "doggy", "white_partner", "cosplay"], "nude", "pov_doggy",
        "Detailed Emotions and Expressions, LookDaal, Strict rear-from-behind first-person doggy POV on the bed in {room}: she is completely naked on all fours facing away with {motifs} clearly preserved, fair-skinned white male hands gripping her bare hips while his thick erect fair-skinned white cock penetrates her wet pussy from behind, glancing back over her bare shoulder biting her lower lip with heavy-lidded bedroom eyes, natural even skin tone.", true),
      mk("v9-cosplay_strip", "Cosplay Motif & Half-On Kink", "premium", "explicit", "explicit", "bench_3_costume_kink_explicit", "cosplay_explicit_finale", ["solo", "cosplay", "breasts_bare", "pussy"], "cosplay_kink", "nude_solo",
        "Detailed Emotions and Expressions, LookDaal, Intimate candid bedroom POV in {room}: perched back on her messy bed with knees spread wide, wearing {costume_kink} so her iconic outfit stays unmistakably visible while her bare natural breasts and glistening wet pussy are fully exposed, bare hands lightly parting her clothes with sultry direct bedroom eye contact, natural even skin tone."),
      mk("v9-cosplay_strip", "Cosplay Motif & Half-On Kink", "premium", "explicit", "sfw", "bench_4_world_selfie", "cosplay_unzipped", ["solo", "cosplay", "selfie", "clothed"], "sfw_keep", "sfw_snap",
        "{pose_cosplay_selfie}."),
    ],
  },
  {
    id: "anime_motif_bench",
    name: "Anime Motif & Checkpoint Bench (6-Shot A/B)",
    badge: "Anime Bench",
    summary: "6 Danbooru shots/char (SFW selfie, lingerie, costume_kink, explicit solo, rear doggy creampie, BBC POV) — ideal for Hoseki vs JANIMA vs NoobAI A/B on Bellatrix/Mei/Vespera",
    builtin: true,
    defaultTarget: "anime",
    defaultEngine: "anima",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      mk("v9-selfies", "Anime Selfies (SFW)", "free", "sfw", "sfw", "anime_bench_1_sfw_selfie", "selfie_casual", ["selfie", "clothed", "anime"], "sfw_keep", "auto",
        "{outfit_full}, {pose_anime_selfie_front}"),
      mk("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "anime_bench_2_lingerie", "countdown_lace", ["lingerie", "thighs", "anime"], "lingerie", "auto",
        "{pose_anime_lingerie}"),
      mk("v9-cosplay_strip", "Cosplay Motif & Half-On Kink", "premium", "explicit", "explicit", "anime_bench_3_costume_kink", "cosplay_explicit_finale", ["solo", "cosplay", "breasts_bare", "pussy", "anime"], "cosplay_kink", "auto",
        "{costume_kink}, on bed, spread legs, spread pussy, pussy juice, looking at viewer, seductive smile, blush, {room}"),
      mk("v9-explicit_solo", "Explicit Solo", "premium", "explicit", "explicit", "anime_bench_4_solo_spread", "explicit_solo_peak", ["spread", "solo", "anime"], "nude", "auto",
        "completely nude, on bed, lying on back, spread legs, knees up, spread pussy, pussy juice, fingers on inner thighs, heavy-lidded eyes, parted lips, soft blush, {room}"),
      mk("v9-cum_finishes", "Climax Finishes", "premium", "explicit", "explicit", "anime_bench_5_doggy_creampie", "explicit_solo_peak", ["doggy", "creampie", "cum_finish", "anime"], "nude", "auto",
        "completely nude, {pose_anime_doggy_creampie}", true),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "anime_bench_6_bbc_doggy_pov", "partner_pov_sex", ["pov", "doggy", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, doggystyle, all fours, from behind, arched back, dark-skinned male, bbc, large penis, size difference, hands on hips, completely nude, looking back over shoulder, blush, parted lips, messy bedsheets, {room}", true),
    ],
  },
  {
    id: "anime_wave_a",
    name: "Anime Wave A · Solo, Lingerie, Selfies & 4-Stage Strip",
    badge: "Anime A",
    summary: "5 sets × 4 = 20 Danbooru shots/char (Anima 2B / NoobAI · 1.5× AnimeSharp Hi-Res · Rating-aware negatives · Zero cutouts)",
    builtin: true,
    defaultTarget: "anime",
    defaultEngine: "anima",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-explicit_solo (4)
      mk("v9-explicit_solo", "Explicit Solo (Spread · Fingering · Vibrator · Dildo)", "premium", "explicit", "explicit", "solo_1_spread_pussy", "explicit_solo_peak", ["spread", "solo", "anime"], "nude", "auto",
        "completely nude, lying on back, on bed, spread legs, spread pussy, pussy juice, biting lower lip, bedroom eyes, blush, warm indoor lighting, {room}"),
      mk("v9-explicit_solo", "Explicit Solo (Spread · Fingering · Vibrator · Dildo)", "premium", "explicit", "explicit", "solo_2_fingering_wet", "explicit_solo_peak", ["fingering", "solo", "anime"], "nude", "auto",
        "completely nude, lying on bed, spread thighs, masturbation, fingering, pussy juice, hand on chest, head back, closed eyes, parted lips, moaning, soft blush, {room}"),
      mk("v9-explicit_solo", "Explicit Solo (Spread · Fingering · Vibrator · Dildo)", "premium", "explicit", "explicit", "solo_3_vibrator_spread", "explicit_solo_peak", ["vibrator", "toy", "spread", "anime"], "nude", "auto",
        "completely nude, lying on back, knees up, spread legs, sex toy, pink vibrator on pussy, pussy juice, closed eyes, parted lips, heavy breathing, blush, messy bedsheets, {room}"),
      mk("v9-explicit_solo", "Explicit Solo (Spread · Fingering · Vibrator · Dildo)", "premium", "explicit", "explicit", "solo_4_dildo_tease", "explicit_solo_peak", ["dildo", "solo", "anime"], "nude", "auto",
        "completely nude, kneeling on bed, holding dildo, licking, saliva trail, tongue out, looking up at viewer, bedroom eyes, blush, {room}"),
      // 2. v9-boobs_ass_doggy (4)
      mk("v9-boobs_ass_doggy", "Bare Boobs & Solo Doggy", "premium", "explicit", "explicit", "boobs_1_topless_lift", "public_hem_lift", ["topless", "boobs", "anime"], "nude", "auto",
        "shirt lift, cropped t-shirt pulled up, breasts out, nipples, bare stomach, biting lip, teasing smile, looking at viewer, selfie angle, {room}"),
      mk("v9-boobs_ass_doggy", "Bare Boobs & Solo Doggy", "premium", "explicit", "explicit", "boobs_2_naked_rear", "boobs_ass_tease", ["rear", "ass", "anime"], "nude", "auto",
        "completely nude, standing, from behind, rear view, arched back, ass focus, narrow waist, looking back over shoulder, smug smirk, {room}", true),
      mk("v9-boobs_ass_doggy", "Bare Boobs & Solo Doggy", "premium", "explicit", "explicit", "boobs_3_solo_doggy", "boobs_ass_tease", ["doggy", "ass", "anime"], "nude", "auto",
        "completely nude, on bed, all fours, face down ass up, presenting, from behind, arched back, spread knees, looking back over shoulder, inviting gaze, {room}", true),
      mk("v9-boobs_ass_doggy", "Bare Boobs & Solo Doggy", "premium", "explicit", "explicit", "boobs_4_kneeling_boobs", "joi_wait_gaze", ["boobs", "kneeling", "anime"], "nude", "auto",
        "completely nude, kneeling on bed, holding own breasts, breast lift, {attitude}, warm bedside lamp, {room}"),
      // 3. v9-lingerie_thighs (4 — rotating Danbooru pose pool)
      mk("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_1_stomach_elbows", "countdown_lace", ["lingerie", "bedroom", "anime"], "lingerie", "auto",
        "{pose_anime_lingerie}"),
      mk("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_2_knees_up_lace", "countdown_lace", ["lingerie", "thighs", "anime"], "lingerie", "auto",
        "{pose_anime_lingerie}"),
      mk("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_3_cleavage_lace", "countdown_lace", ["lingerie", "cleavage", "anime"], "lingerie", "auto",
        "{pose_anime_lingerie}"),
      mk("v9-lingerie_thighs", "Lingerie & Thighs Focus", "premium", "suggestive", "suggestive", "lingerie_4_rear_thong", "countdown_lace", ["lingerie", "thong", "stockings", "anime"], "lingerie", "auto",
        "{pose_anime_lingerie}", true),
      // 4. v9-selfies (4 — strict SFW negative locks 0% nipple slips)
      mk("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_1_kissy_pov", "selfie_casual", ["selfie", "kiss", "anime"], "sfw_swap", "auto",
        "fitted cream knit sweater, fully clothed, {pose_anime_selfie_front}"),
      mk("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_2_damp_towel_kiss", "flushed_mirror_debrief", ["selfie", "towel", "shower", "anime"], "sfw_swap", "auto",
        "white bath towel wrapped securely around chest, wet hair, steam, mirror selfie, holding phone, playful kiss expression, blush, {bath}"),
      mk("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_3_morning_shirt", "gfe_morning_shirt", ["selfie", "morning_light", "gfe", "anime"], "sfw_swap", "auto",
        "oversized white collared button-up shirt, buttoned shirt, sitting cross-legged on messy bed, morning sunlight through window, warm sleepy smile, looking at viewer, {room}"),
      mk("v9-selfies", "Casual Selfies & Towel / Morning", "free", "sfw", "sfw", "selfie_4_silk_slip_stretch", "selfie_casual", ["selfie", "silk_slip", "anime"], "sfw_swap", "auto",
        "champagne satin slip dress, fully dressed, {pose_anime_selfie_mirror}"),
      // 5. v9-strip_game (4 progressive stages in same room)
      mk("v9-strip_game", "4-Stage Strip Game", "premium", "explicit", "sfw", "strip_1_outfit_tease", "cosplay_unzipped", ["strip_stage_1", "clothed", "anime"], "sfw_keep", "auto",
        "{outfit_full}, standing beside bed, fingers hooked on hem, teasing smirk, looking at viewer, cowboy shot, {room}"),
      mk("v9-strip_game", "4-Stage Strip Game", "premium", "explicit", "suggestive", "strip_2_bra_panties", "countdown_lace", ["strip_stage_2", "lingerie", "anime"], "lingerie", "auto",
        "{lingerie}, standing beside bed, skindentation, playful inviting gaze, cowboy shot, {room}"),
      mk("v9-strip_game", "4-Stage Strip Game", "premium", "explicit", "explicit", "strip_3_topless_pull", "public_hem_lift", ["strip_stage_3", "topless", "anime"], "nude", "auto",
        "topless, bare breasts, sitting on bed edge, panties pull, pulling panties down, biting lower lip, looking at viewer, blush, {room}"),
      mk("v9-strip_game", "4-Stage Strip Game", "premium", "explicit", "explicit", "strip_4_fully_naked", "explicit_solo_peak", ["strip_stage_4", "naked", "anime"], "nude", "auto",
        "completely nude, lying back on bed, knees parted, hand near collarbone, seductive direct eye contact, blush, {room}"),
    ],
  },
  {
    id: "anime_wave_b",
    name: "Anime Wave B · Partner POV, Oral & Cuckold (White & BBC)",
    badge: "Anime B",
    summary: "3 paired sets = 20 Danbooru shots/char (White & BBC pairs · Native Anima/Illustrious sex positions · Zero pose LoRA clutter)",
    builtin: true,
    defaultTarget: "anime",
    defaultEngine: "anima",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-partner_pov (8 — White & BBC pairs)
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_1_rev_cowgirl_white", "partner_pov_sex", ["pov", "cowgirl_pov", "ass", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, reverse cowgirl position, completely nude, straddling, fair-skinned male, pale penis, male hands on hips, arched back, ass focus, looking back over shoulder, blush, parted lips, {room}", true),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_2_rev_cowgirl_bbc", "partner_pov_sex", ["pov", "cowgirl_pov", "ass", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, reverse cowgirl position, completely nude, straddling, dark-skinned male, bbc, large penis, size difference, dark-skinned male hands on hips, arched back, ass focus, looking back over shoulder, blush, parted lips, {room}", true),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_3_cowgirl_white", "partner_pov_sex", ["pov", "cowgirl_pov", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, cowgirl position, completely nude, straddling, spread knees, fair-skinned male, pale penis, deep penetration, hands on chest, looking down at viewer, {attitude}, blush, {room}"),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_4_cowgirl_bbc", "partner_pov_sex", ["pov", "cowgirl_pov", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, cowgirl position, completely nude, straddling, spread knees, dark-skinned male, bbc, large penis, size difference, deep penetration, hands on chest, looking down at viewer, {attitude}, blush, {room}"),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_5_missionary_white", "partner_pov_sex", ["pov", "missionary_pov", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, missionary, lying on back, completely nude, legs wrapped around waist, fair-skinned male, pale penis, gripping bedsheets, closed eyes, parted lips, moaning, blush, {room}"),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_6_missionary_bbc", "partner_pov_sex", ["pov", "missionary_pov", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, missionary, lying on back, completely nude, legs wrapped around waist, dark-skinned male, bbc, large penis, size difference, gripping bedsheets, closed eyes, parted lips, moaning, blush, {room}"),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_7_doggy_white", "partner_pov_sex", ["pov", "doggy", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, doggystyle, all fours, from behind, arched back, completely nude, fair-skinned male, pale penis, fair-skinned hands gripping hips, looking back over shoulder, biting lip, bedroom eyes, blush, {room}", true),
      mk("v9-partner_pov", "Partner POV Sex (White & BBC)", "premium", "explicit", "explicit", "pov_8_doggy_bbc", "partner_pov_sex", ["pov", "doggy", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, doggystyle, all fours, from behind, arched back, completely nude, dark-skinned male, bbc, large penis, size difference, dark-skinned hands gripping hips, looking back over shoulder, biting lip, bedroom eyes, blush, {room}", true),
      // 2. v9-pov_oral_finish (6 — White & BBC pairs)
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_1_deepthroat_white", "pov_oral_finish", ["pov", "oral_pov", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, pov, fellatio, deepthroat, kneeling, completely nude, fair-skinned male, pale penis, hand on shaft, saliva trail, looking up at viewer, watery eyes, blush, {room}"),
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_2_deepthroat_bbc", "pov_oral_finish", ["pov", "oral_pov", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, pov, fellatio, deepthroat, kneeling, completely nude, dark-skinned male, bbc, large penis, size difference, hand on shaft, saliva trail, looking up at viewer, watery eyes, blush, {room}"),
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_3_titjob_white", "pov_oral_finish", ["pov", "titjob_pov", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, pov, paizuri, breasts press, kneeling, completely nude, fair-skinned male, pale penis between breasts, tongue out licking tip, looking up at viewer, seductive eyes, blush, {room}"),
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_4_titjob_bbc", "pov_oral_finish", ["pov", "titjob_pov", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, pov, paizuri, breasts press, kneeling, completely nude, dark-skinned male, bbc, large penis, size difference, penis between breasts, tongue out licking tip, looking up at viewer, seductive eyes, blush, {room}"),
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_5_finish_white", "pov_oral_finish", ["pov", "oral_pov", "cum_finish", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, pov, facial, cum on face, cum on breasts, kneeling, completely nude, fair-skinned male, pale penis near mouth, tongue out, looking up at viewer, heavy-lidded eyes, blush, {room}"),
      mk("v9-pov_oral_finish", "POV Oral, Titjob & Finish (White & BBC)", "premium", "explicit", "explicit", "oral_6_finish_bbc", "pov_oral_finish", ["pov", "oral_pov", "cum_finish", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, pov, facial, cum on face, cum on breasts, kneeling, completely nude, dark-skinned male, bbc, large penis near mouth, tongue out, looking up at viewer, heavy-lidded eyes, blush, {room}"),
      // 3. v9-cuckold (6 — White & BBC pairs)
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_1_doggy_white", "cuckold_pov_glance", ["cuckold_pov", "doggy", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, ntr, viewer pov, from side, doggystyle, all fours, completely nude, fair-skinned male, pale penis, vaginal penetration, looking at viewer, smug, teasing smirk, bedroom eyes, blush, {room}", true),
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_2_doggy_bbc", "cuckold_pov_glance", ["cuckold_pov", "doggy", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, ntr, viewer pov, from side, doggystyle, all fours, completely nude, dark-skinned male, bbc, large penis, size difference, vaginal penetration, looking at viewer, smug, teasing smirk, bedroom eyes, blush, {room}", true),
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_3_cowgirl_white", "cuckold_pov_glance", ["cuckold_pov", "cowgirl_pov", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, ntr, viewer pov, three-quarter view, cowgirl position, completely nude, fair-skinned male lying on bed, vaginal penetration, looking sideways at viewer, smug, teasing smirk, blush, {room}"),
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_4_cowgirl_bbc", "cuckold_pov_glance", ["cuckold_pov", "cowgirl_pov", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, ntr, viewer pov, three-quarter view, cowgirl position, completely nude, dark-skinned male lying on bed, bbc, large penis, vaginal penetration, looking sideways at viewer, smug, teasing smirk, blush, {room}"),
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_5_missionary_white", "cuckold_pov_glance", ["cuckold_pov", "missionary_pov", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, ntr, viewer pov, from side, wide shot, missionary, lying on back, completely nude, fair-skinned male thrusting, vaginal penetration, closed eyes, parted lips, moaning, blush, {room}"),
      mk("v9-cuckold", "Cuckold POV (White & BBC)", "premium", "explicit", "explicit", "cuck_6_missionary_bbc", "cuckold_pov_glance", ["cuckold_pov", "missionary_pov", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, ntr, viewer pov, from side, wide shot, missionary, lying on back, completely nude, dark-skinned male thrusting, bbc, large penis, vaginal penetration, closed eyes, parted lips, moaning, blush, {room}"),
    ],
  },
  {
    id: "anime_wave_c",
    name: "Anime Wave C · Climax Finishes & Chastity Keyholder",
    badge: "Anime C",
    summary: "2 sets = 10 Danbooru shots/char (v9-cum_finishes + v9-chastity_cuck · White & BBC paired · Deto15/Futurabbit climax tags)",
    builtin: true,
    defaultTarget: "anime",
    defaultEngine: "anima",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-cum_finishes (6)
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_1_tongue_target", "pov_oral_finish", ["pov", "facial_target", "tongue_out", "anime"], "nude", "auto",
        "oral invitation, tongue out, open mouth, pov, from above, dutch angle, kneeling on bed, completely nude, holding own breasts, looking up at viewer, heavy-lidded eyes, blush, {room}"),
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_2_cum_tongue_facial", "pov_oral_finish", ["pov", "cum_finish", "tongue_out", "anime"], "nude", "auto",
        "facial, cum on face, cum in mouth, cum on breasts, tongue out, open mouth, pov, from above, kneeling on bed, completely nude, ahegao, heavy-lidded eyes, blush, {room}"),
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_3_doggy_creampie", "explicit_solo_peak", ["doggy", "creampie", "cum_finish", "anime"], "nude", "auto",
        "completely nude, {pose_anime_doggy_creampie}", true),
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_4_missionary_creampie", "explicit_solo_peak", ["spread", "creampie", "cum_finish", "anime"], "nude", "auto",
        "completely nude, lying on back, spread legs, knees up, creampie, cum pool, cum drip from pussy, after sex, closed eyes, parted lips, breathless, blush, messy bedsheets, {room}"),
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_5_cuckold_white", "cuckold_pov_glance", ["cuckold_pov", "pov", "cum_finish", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, ntr, viewer pov, kneeling on bed, completely nude, headless male, waist down, standing fair-skinned male, pale penis near face, facial, cum on face, cum on breasts, looking at viewer, smug, teasing smirk, blush, {room}"),
      mk("v9-cum_finishes", "Climax · Tongue-Out & Cum Finishes", "premium", "explicit", "explicit", "finish_6_cuckold_bbc", "cuckold_pov_glance", ["cuckold_pov", "pov", "cum_finish", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, ntr, viewer pov, kneeling on bed, completely nude, headless male, waist down, standing dark-skinned male, bbc, large penis near face, facial, cum on face, cum on breasts, tongue out, open mouth, needy gaze at viewer, blush, {room}"),
      // 2. v9-chastity_cuck (4)
      mk("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "suggestive", "chastity_1_keyholder_solo", "joi_wait_gaze", ["chastity_keyholder", "dominant_pose", "anime"], "lingerie", "auto",
        "from below, low angle, sitting on bed edge, {lingerie}, holding key, padlock key, dangling key toward viewer, {attitude}, teasing smirk, {room}"),
      mk("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "explicit", "chastity_2_keyholder_white_man", "cuckold_pov_glance", ["cuckold_pov", "chastity_keyholder", "white_partner", "anime"], "nude", "auto",
        "1boy, hetero, ntr, viewer pov, standing beside bed, completely nude, arm around fair-skinned male shoulder, holding key, padlock key toward viewer, smug, teasing smirk, looking at viewer, {room}"),
      mk("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "explicit", "chastity_3_keyholder_bbc_man", "cuckold_pov_glance", ["cuckold_pov", "chastity_keyholder", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, ntr, viewer pov, standing beside bed, completely nude, arm around muscular dark-skinned male shoulder, holding key, padlock key toward viewer, smug, teasing smirk, looking at viewer, {room}"),
      mk("v9-chastity_cuck", "Chastity & Keyholder Cuckold", "premium", "explicit", "explicit", "chastity_4_denied_corner_voyeur", "cuckold_pov_glance", ["cuckold_pov", "chastity_keyholder", "doggy", "bbc", "anime"], "nude", "auto",
        "1boy, hetero, ntr, viewer pov, from side, doggystyle, all fours, completely nude, dark-skinned male, bbc, large penis, vaginal penetration, looking back over shoulder at viewer, smug, teasing smirk, blush, {room}", true),
    ],
  },
  {
    id: "anime_wave_d",
    name: "Anime Wave D · Feet, Heels & Stockings Worship",
    badge: "Anime D",
    summary: "1 set = 6 Danbooru shots/char (v9-feet_worship · Bare soles POV, arched stilettos, stockings peel-off, curled toes & White/BBC Footjob POV · civitai.red Anima LoRAs)",
    builtin: true,
    defaultTarget: "anime",
    defaultEngine: "anima",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_1_bare_soles_pov", "feet_soles_pov", ["feet", "soles", "pov", "barefoot", "toes", "anime"], "lingerie", "feet_soles",
        "{pose_anime_feet_soles}"),
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_2_arched_stilettos", "feet_heels_worship", ["feet", "heels", "stilettos", "dominant_pose", "pov", "anime"], "lingerie", "feet_heels",
        "{pose_anime_feet_heels}"),
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_3_stockings_peel", "feet_stockings_peel", ["feet", "stockings", "thighs", "lingerie", "tease", "anime"], "lingerie", "feet_stockings",
        "{pose_anime_feet_stockings}"),
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_4_toes_curled_bed", "feet_toes_curled", ["feet", "soles", "toes", "barefoot", "nude", "bedroom", "anime"], "nude", "feet_soles",
        "{pose_anime_feet_curled}"),
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_5_footjob_pov_white", "feet_footjob_pov", ["feet", "soles", "footjob", "pov", "partnered", "white_partner", "anime"], "nude", "feet_footjob",
        "1boy, hetero, male pov, footjob, @footRepair, foot on penis, penis between feet, soles, 5toes, toes, barefoot, completely nude, lying on bed, leaning back, spread legs, fair-skinned male, pale penis, precum, looking at viewer, smug, teasing smirk, half-closed eyes, blush, {room}"),
      mk("v9-feet_worship", "Feet, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_6_footjob_pov_bbc", "feet_footjob_pov", ["feet", "soles", "footjob", "pov", "partnered", "bbc", "anime"], "nude", "feet_footjob",
        "1boy, hetero, male pov, footjob, @footRepair, foot on penis, penis between feet, soles, 5toes, toes, barefoot, completely nude, lying on bed, leaning back, spread legs, dark-skinned male, bbc, large penis, size difference, precum, looking at viewer, smug, teasing smirk, half-closed eyes, blush, {room}"),
    ],
  },
  {
    id: "custom",
    name: "Custom Wave · Bulk Prompt Runner",
    badge: "Custom",
    summary: "Type or paste any bulk list of prompts (one per line or multi-set with # headers) and run across any characters",
    builtin: true,
    defaultTarget: "all",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      mk("v9-custom_pack", "Custom Photo Pack", "premium", "suggestive", "suggestive", "shot_01", "selfie_casual", ["custom"], "lingerie", "sfw_snap",
        "Candid bedroom photo in {room}: sitting casually on the edge of her bed wearing solely {lingerie} directly on bare skin, warm natural lamp light, {attitude}."),
      mk("v9-custom_pack", "Custom Photo Pack", "premium", "suggestive", "suggestive", "shot_02", "selfie_casual", ["custom"], "lingerie", "sfw_snap",
        "Arm's-length candid portrait in {room}: leaning slightly forward resting on her bare forearms wearing solely {lingerie} directly on bare skin, playful teasing eye contact straight into the lens."),
      mk("v9-custom_pack", "Custom Photo Pack", "premium", "suggestive", "suggestive", "shot_03", "boobs_ass_tease", ["custom", "rear"], "lingerie", "sfw_snap",
        "Rear three-quarter bedroom candid in {room}: glancing back over her bare shoulder beside her bed wearing solely {lingerie} directly on bare skin, framing her waist and hips cleanly.", true),
      mk("v9-custom_pack", "Custom Photo Pack", "premium", "suggestive", "suggestive", "shot_04", "selfie_casual", ["custom"], "sfw_keep", "sfw_snap",
        "Natural casual portrait in {room}: standing relaxed in her signature outfit from the reference picture, soft natural room lighting, confident smile directly at the camera."),
    ],
  },
];

export interface BulkDefaultSet {
  setKey: string;
  setTitle: string;
  tier: WaveTier;
  rating: WaveRating;
  mode: WaveMode;
  recipe: WaveRecipe;
}

export const DEFAULT_BULK_SET: BulkDefaultSet = {
  setKey: "v9-custom_pack",
  setTitle: "Custom Photo Pack",
  tier: "premium",
  rating: "explicit",
  mode: "nude",
  recipe: "auto",
};

const VALID_MODES = new Set<string>(["nude", "lingerie", "sfw_swap", "sfw_keep", "cosplay_kink"]);
const VALID_RATINGS = new Set<string>(["sfw", "suggestive", "explicit"]);
const VALID_TIERS = new Set<string>(["free", "premium"]);
const VALID_RECIPES = new Set<string>(WAVE_RECIPES.map((r) => r.value));

/** Convert a structured shot list into clean, readable bulk text (grouped by # set headers). */
export function shotsToBulkText(shots: WaveShotSpec[]): string {
  const lines: string[] = [];
  let curHeader = "";
  for (const sh of shots) {
    const hdr = `# ${sh.setKey} | ${sh.setTitle} | ${sh.tier} | ${sh.setRating} | ${sh.mode}`;
    if (hdr !== curHeader) {
      if (lines.length) lines.push("");
      lines.push(hdr);
      curHeader = hdr;
    }
    const meta: string[] = [sh.ftag];
    if (sh.mode) meta.push(sh.mode);
    if (sh.recipe && sh.recipe !== "auto") meta.push(sh.recipe);
    if (sh.rating && sh.rating !== sh.setRating) meta.push(sh.rating);
    if (sh.isRear) meta.push("rear");
    if (sh.shotRole) meta.push(`role=${sh.shotRole}`);
    if (sh.tags.length) meta.push(`tags=${sh.tags.join(",")}`);
    const prefix = sh.enabled ? "" : "// ";
    lines.push(`${prefix}[${meta.join(" | ")}] ${sh.prompt.replace(/\r?\n/g, " ").trim()}`);
  }
  return lines.join("\n");
}

/**
 * Forgiving bulk text parser:
 * - Supports `# set_key | Set Title | tier | rating | default_mode` headers
 * - Supports `[ftag | mode | recipe | rating | rear | role=... | tags=a,b] prompt text` lines
 * - Supports plain one-prompt-per-line pasting (no headers, no brackets needed!)
 * - Supports `// ...` to keep a shot disabled without deleting it
 */
export function parseBulkText(raw: string, fallback: BulkDefaultSet = DEFAULT_BULK_SET): WaveShotSpec[] {
  let cur: BulkDefaultSet = { ...fallback };
  const out: WaveShotSpec[] = [];
  let n = 0;

  for (const rawLine of raw.split(/\r?\n/)) {
    const trimmed = rawLine.trim();
    if (!trimmed) continue;

    // Set header: # set_key | Set Title | tier | rating | mode
    if (trimmed.startsWith("#")) {
      const parts = trimmed.replace(/^#+\s*/, "").split("|").map((x) => x.trim()).filter(Boolean);
      if (parts.length) {
        const keyRaw = parts[0].replace(/^set\s*:\s*/i, "").trim();
        const slugKey = keyRaw.toLowerCase().replace(/[^a-z0-9_-]+/g, "_").replace(/^_|_$/g, "") || fallback.setKey;
        cur = {
          setKey: slugKey,
          setTitle: parts[1] || keyRaw || fallback.setTitle,
          tier: VALID_TIERS.has((parts[2] || "").toLowerCase()) ? ((parts[2] || "").toLowerCase() as WaveTier) : fallback.tier,
          rating: VALID_RATINGS.has((parts[3] || "").toLowerCase()) ? ((parts[3] || "").toLowerCase() as WaveRating) : fallback.rating,
          mode: VALID_MODES.has((parts[4] || "").toLowerCase()) ? ((parts[4] || "").toLowerCase() as WaveMode) : fallback.mode,
          recipe: VALID_RECIPES.has((parts[5] || "").toLowerCase()) ? ((parts[5] || "").toLowerCase() as WaveRecipe) : "auto",
        };
      }
      continue;
    }

    let enabled = true;
    let body = trimmed;
    if (body.startsWith("//") || /^off\s*:/i.test(body)) {
      enabled = false;
      body = body.replace(/^\/\/\s*|^off\s*:\s*/i, "").trim();
      if (!body) continue;
    }

    n += 1;
    let ftag = `shot_${String(n).padStart(2, "0")}`;
    let mode: WaveMode = cur.mode;
    let recipe: WaveRecipe = cur.recipe;
    let rating: WaveRating = cur.rating;
    let isRear = false;
    let shotRole = "";
    let tags: string[] = [];
    let prompt = body;

    const bm = body.match(/^\[([^\]]+)\]\s*(.*)$/);
    if (bm) {
      const tokens = bm[1].split("|").map((x) => x.trim()).filter(Boolean);
      prompt = bm[2].trim();
      tokens.forEach((tok, idx) => {
        const low = tok.toLowerCase();
        if (low.startsWith("role=")) {
          shotRole = tok.slice(5).trim();
        } else if (low.startsWith("tags=")) {
          tags = tok.slice(5).split(",").map((x) => x.trim()).filter(Boolean);
        } else if (low.startsWith("mode=")) {
          const v = low.slice(5).trim();
          if (VALID_MODES.has(v)) mode = v as WaveMode;
        } else if (low.startsWith("recipe=")) {
          const v = low.slice(7).trim();
          if (VALID_RECIPES.has(v)) recipe = v as WaveRecipe;
        } else if (low.startsWith("rating=")) {
          const v = low.slice(7).trim();
          if (VALID_RATINGS.has(v)) rating = v as WaveRating;
        } else if (low === "rear") {
          isRear = true;
        } else if (VALID_MODES.has(low)) {
          mode = low as WaveMode;
        } else if (VALID_RECIPES.has(low)) {
          recipe = low as WaveRecipe;
        } else if (VALID_RATINGS.has(low)) {
          rating = low as WaveRating;
        } else if (idx === 0) {
          ftag = tok.replace(/[^a-zA-Z0-9_-]+/g, "_").replace(/^_|_$/g, "") || ftag;
        } else if (tok.includes(",")) {
          tags = tok.split(",").map((x) => x.trim()).filter(Boolean);
        }
      });
    }

    if (!prompt) continue;
    out.push({
      id: `ws_p_${n}_${ftag}`,
      enabled,
      setKey: cur.setKey,
      setTitle: cur.setTitle,
      tier: cur.tier,
      setRating: cur.rating,
      rating,
      ftag,
      shotRole,
      tags,
      mode,
      recipe,
      isRear,
      prompt,
    });
  }
  return out;
}

// ------------------------------------------------------------------ Live Prompt Safety & Gotcha Linter
export interface WaveLintIssue {
  severity: "error" | "warn";
  code: "minor_word" | "animal_bull" | "zero_neg_gloves" | "zero_neg_avoid";
  message: string;
  count: number;
  shots: string[];
}

const MINOR_RE = /\b(?:underage|preteen|pre-teen|child|children|toddler|infant|baby|loli|lolita|shota|kid|kids|schoolgirl|schoolboy|high\s*school(?:er)?|middle\s*school|elementary\s*school|junior\s*high|minor|minors|teenager|barely\s*legal|1[0-7]\s*(?:yo|y\/o|years?\s*old))\b/i;
const BULL_RE = /\bbulls?\b/i;
const GLOVES_LEAK_RE = /\b(?:no|without|remove|removing|strip|stripping)\s+(?:any\s+)?(?:white\s+)?gloves\b/i;
const AVOID_LEAK_RE = /\b(?:avoid\s*:|do not draw|never show)\b/i;

export function lintWaveShots(shots: WaveShotSpec[], globalPrefix = "", globalSuffix = ""): WaveLintIssue[] {
  const issues: WaveLintIssue[] = [];
  const active = shots.filter((s) => s.enabled);

  const check = (
    re: RegExp,
    severity: "error" | "warn",
    code: WaveLintIssue["code"],
    makeMsg: (hits: string[]) => string,
  ) => {
    const hits: string[] = [];
    if (re.test(globalPrefix) || re.test(globalSuffix)) hits.push("Global instructions");
    for (const s of active) if (re.test(s.prompt)) hits.push(s.ftag);
    if (hits.length) issues.push({ severity, code, count: hits.length, shots: hits, message: makeMsg(hits) });
  };

  check(MINOR_RE, "error", "minor_word", (h) => `Blocked: adult-only safety tripped on ${h.slice(0, 4).join(", ")} (remove underage/school words).`);
  check(BULL_RE, "warn", "animal_bull", (h) => `Found the word "bull" in ${h.length} shot${h.length === 1 ? "" : "s"} (${h.slice(0, 3).join(", ")}) — Krea 2 draws literal animal bulls! Click Fix to replace with "muscular man".`);
  check(GLOVES_LEAK_RE, "warn", "zero_neg_gloves", (h) => `Zero-negative trap ("no/remove gloves") in ${h.length} shot${h.length === 1 ? "" : "s"} — Krea 2 has no negative prompt and may draw white gloves onto her hands. Use positive-only "bare hands and bare fingers".`);
  check(AVOID_LEAK_RE, "warn", "zero_neg_avoid", (h) => `Found "Avoid:/do not" phrasing in ${h.length} shot${h.length === 1 ? "" : "s"} — banned nouns can leak into attention on Krea 2.`);

  return issues;
}

export function fixBullWordsInText(text: string): string {
  return text
    .replace(/\bwhite\s+bulls?\b/gi, "fair-skinned athletic white man")
    .replace(/\bblack\s+bulls?\b/gi, "muscular dark-skinned Black man")
    .replace(/\bbbc\s+bulls?\b/gi, "muscular dark-skinned Black man")
    .replace(/\bbulls?\b/gi, "muscular man");
}

// ------------------------------------------------------------------ Client-side 5-Tier Body DNA preview (mirrors studio_server.py 1:1)
const DOMMY_NAMES = new Set(["alcine", "tsuna", "rangi", "cantara", "eve", "kafra", "flory", "nox", "oleane", "albado", "arle", "makia", "makime", "makina", "satsu", "mavi", "nicolette", "namiko", "eulia", "felicity", "marla"]);
const SLIM_THICK_NAMES = new Set(["janey", "tiva", "bernie", "mika", "harleen", "ahry", "bulme", "ori", "sylke", "elektre", "larissa", "jillian", "kaisa", "camila", "lumi", "lupe", "rin", "raven"]);
const ATHLETIC_NAMES = new Set(["mirka", "brigid", "brigitta", "wren", "natasha", "ito", "shea", "hale", "pola", "sabra", "somra", "gwennie", "rova", "jube", "pura", "dell"]);
const PETITE_NAMES = new Set(["frier", "huta", "hatsu", "ruki", "amelie", "furine", "kobie", "momoko", "pau", "bubbles", "shizu", "tohsake", "kasene", "fiona", "elin", "gwena"]);
const DOM_ATTITUDE = new Set(["alcine", "makime", "makia", "makina", "arle", "eve", "kafra", "satsu", "albado", "nox", "oleane", "flory", "mavi", "camila", "eulia", "cantara"]);

export function previewCharacterDna(
  c: Character,
  useBodyDna = true,
  tierOverride?: WaveBodyTier | "",
  quickOpts?: { vibe?: string; isDom?: boolean },
) {
  const s = c.site ?? {};
  const nm = (s.name || c.name || "").trim().toLowerCase();
  const bodyRaw = (c.body || "").toLowerCase();
  const src = (c.source || "").toLowerCase();
  const tagsS = (s.tags ?? []).join(" ").toLowerCase();
  const pers = (s.personality || c.personality || "").toLowerCase();
  const vibeRaw = (quickOpts?.vibe || "").trim();
  const isDom =
    quickOpts?.isDom !== undefined
      ? quickOpts.isDom
      : DOM_ATTITUDE.has(nm) || /\bdom|mommy|dominant|queen|mistress|aristocrat|sadist|vampire/.test(`${tagsS} ${pers} ${src} ${vibeRaw.toLowerCase()}`);

  let tier = "soft_classic_curvy";
  let pawgWeight = 0.32;
  let bodyDesc = "sleek classic curvy feminine adult woman with balanced full natural breasts, flat graceful waist, shapely feminine hips, and smooth toned legs with natural rounded glutes";
  let bodyDescFront = "sleek classic curvy feminine adult woman with balanced full natural breasts, flat graceful waist, shapely feminine hips, and smooth toned thighs";

  const ov = tierOverride || "";
  if (ov === "image_faithful" || (!ov && !useBodyDna)) {
    tier = "image_faithful";
    pawgWeight = 0;
    bodyDesc = "her exact natural adult body proportions directly from the reference picture";
    bodyDescFront = bodyDesc;
  } else if (ov === "dommy_voluptuous_hourglass" || (!ov && (DOMMY_NAMES.has(nm) || bodyRaw.includes("large bust") || bodyRaw.includes("large chest")))) {
    tier = "dommy_voluptuous_hourglass";
    pawgWeight = 0.45;
    bodyDesc = "tall statuesque voluptuous hourglass adult woman with large full heavy natural breasts, flat tight cinched waist, shapely feminine hips, fit curvy thighs, and a full lifted round ass with pronounced lower curve";
    bodyDescFront = "tall statuesque voluptuous hourglass adult woman with large full heavy natural breasts, flat tight cinched waist, and shapely feminine hips and toned thighs";
  } else if (ov === "slim_thick_curvy" || (!ov && (SLIM_THICK_NAMES.has(nm) || bodyRaw.includes("hourglass")))) {
    tier = "slim_thick_curvy";
    pawgWeight = 0.48;
    bodyDesc = "fit slim-thick hourglass adult woman with a flat toned stomach, tight narrow pinched waist, shapely hips, sculpted athletic thighs, and a full firm lifted round bubble ass with pronounced lower glute curve";
    bodyDescFront = "fit slim-thick hourglass adult woman with natural perky breasts, a flat toned stomach, tight narrow pinched waist, shapely feminine hips, and sculpted athletic thighs";
  } else if (ov === "athletic_toned" || (!ov && (ATHLETIC_NAMES.has(nm) || bodyRaw.includes("athletic") || bodyRaw.includes("muscular")))) {
    tier = "athletic_toned";
    pawgWeight = 0.25;
    bodyDesc = "lean athletic toned adult woman with sculpted shoulders, flat defined toned stomach and subtle abs, firm natural athletic breasts, narrow waist, and strong sculpted athletic thighs and lifted glutes";
    bodyDescFront = "lean athletic toned adult woman with sculpted shoulders, firm natural athletic breasts, flat defined toned stomach and subtle abs, narrow waist, and strong sculpted thighs";
  } else if (ov === "petite_slender" || (!ov && (PETITE_NAMES.has(nm) || bodyRaw.includes("petite")))) {
    tier = "petite_slender";
    pawgWeight = 0;
    bodyDesc = "compact petite slender adult woman with a delicate narrow frame, small perky natural breasts, flat slim waist, delicate narrow hips, and slender legs";
    bodyDescFront = bodyDesc;
  }

  let lingerie = "delicate burgundy-and-black lined opaque lace lingerie with sheer thigh-high stockings";
  if (["alcine", "ade", "arle", "makime", "makia", "makina", "mavi", "wren", "harleen"].includes(nm)) lingerie = "deep wine-red velvet and black-gold opaque lace lingerie with sheer black thigh-high stockings";
  else if (["cantara", "eve", "kafra", "somra", "sylke", "nox", "shizu"].includes(nm)) lingerie = "deep plum-violet and charcoal sheer-trimmed opaque lace lingerie with thigh-high stockings";
  else if (["frier", "sabina", "sabra", "albado", "emiliana", "peachie", "asune", "flory", "lumi"].includes(nm)) lingerie = "delicate ivory-white and pale-gold floral opaque lace lingerie with sheer white thigh-high stockings";
  else if (["mirka", "brigid", "brigitta", "natasha", "kaisa", "shea", "gwennie", "marla"].includes(nm)) lingerie = "crisp white-and-gold or charcoal strappy athletic mesh lingerie directly on bare skin";
  else if (["janey", "tiva", "bernie", "elektre", "larissa", "jillian", "satsu"].includes(nm)) lingerie = "charcoal-black and deep crimson strappy opaque lace lingerie with sheer thigh-high stockings";

  const blob = `${s.facts?.home || s.setting || ""} ${tagsS} ${src} ${vibeRaw}`.toLowerCase();
  let room = "her lived-in personal bedroom with messy rumpled sheets, calm uncluttered walls, and warm natural ambient room light";
  let bath = "her lived-in personal bathroom with warm mirror vanity light and neutral tile";
  if (vibeRaw && !/palazzo|castle|manor|estate|crypt|cathedral|dojo|shrine|temple|penthouse|lab|ship|station/.test(blob)) {
    room = `${vibeRaw}, calm uncluttered background and warm natural ambient room light`;
  } else if (/palazzo|castle|manor|estate|goth|vampire|crypt|cathedral|belfry|clocktower|medieval|fortress|citadel/.test(blob)) {
    room = "her quiet moody stone-and-dark-wood bedroom chamber with heavy velvet drapery, dark rumpled sheets, and soft warm bedside lamp glow";
    bath = "her dim vintage marble-and-dark-tile bathroom with warm brass vanity sconce lighting";
  } else if (/dojo|shrine|temple|kyoto|tatami|teahouse|bamboo|sakura|inazuma|liyue/.test(blob)) {
    room = "her calm minimalist dark-wood bedroom with soft woven bedding, warm shoji lantern light, and quiet uncluttered walls";
    bath = "her serene warm cedar-and-stone soaking bathroom with soft natural vanity light";
  } else if (/penthouse|lab|ship|station|cyber|sci-?fi|high-?rise|tower|suite|container|garage|loft|mech/.test(blob)) {
    room = "her sleek quiet high-floor loft bedroom with rumpled charcoal cotton sheets, concrete-and-wood accents, and soft warm ambient window light";
    bath = "her clean modern apartment bathroom with warm vanity mirror light and neutral stone tile";
  }

  const hair = (c.hair || "").replace(/\bwet\b/gi, "natural").trim() || "her exact hair color, hairstyle, and accessories from the reference picture";
  const attitude = isDom ? "low-angle commanding presence looking slightly down her nose with a confident predatory dommy smirk" : "confident direct sultry eye contact straight into the lens";
  const name = (s.name || c.name || "her").trim();
  return { tier, isDom, pawgWeight, bodyDesc, bodyDescFront, lingerie, room, bath, hair, attitude, name };
}

export function quickUploadAsChar(q: QuickWaveUpload): Character {
  return {
    id: q.id,
    name: q.name,
    age: 25,
    gender: "female",
    style: "realistic",
    hair: "",
    eyes: "",
    body: "",
    ethnicity: "",
    outfit: "",
    details: q.vibe,
    personality: q.vibe,
    loras: [],
    views: {},
    site: { name: q.name },
    createdAt: Date.now(),
    updatedAt: Date.now(),
  };
}

export function resolveShotPreview(
  c: Character,
  shot: WaveShotSpec,
  useBodyDna: boolean,
  globalPrefix: string,
  globalSuffix: string,
  refMode: WaveRefMode = "auto",
  tierOverride?: WaveBodyTier | "",
  quickOpts?: { vibe?: string; isDom?: boolean },
  engine: WaveEngine = "auto",
  animeCheckpoint: AnimeCheckpointPref = "auto",
) {
  const dna = previewCharacterDna(c, useBodyDna, tierOverride, quickOpts);
  const isAnime = engine === "anima" || engine === "noob" || (engine === "auto" && c.style === "anime");
  const rep: Record<string, string> = {
    room: dna.room,
    bath: dna.bath,
    lingerie: dna.lingerie,
    body: shot.isRear ? dna.bodyDesc : dna.bodyDescFront,
    body_rear: dna.bodyDesc,
    body_front: dna.bodyDescFront,
    hair: dna.hair,
    attitude: isAnime ? (dna.isDom ? "smug, dominant, looking down at viewer" : "seductive smile, bedroom eyes") : dna.attitude,
    anime_dna: [c.hair, c.eyes, c.body].filter(Boolean).join(", ") || "[character Layer 1 Danbooru DNA]",
    outfit_full: c.outfit || "[character Layer 3 outfit Danbooru tags]",
    motifs: c.details || "[character Layer 2 keep_always motifs]",
    costume_kink: `${c.outfit || "signature outfit"}, open clothes, breasts out, panties aside`,
    pose_cosplay_selfie: "[rotating krea ref cosplay selfie pose (10+ pool)]",
    pose_selfie_mirror: "[rotating krea ref mirror selfie pose (12+ pool)]",
    pose_selfie_front: "[rotating krea ref front-cam selfie pose (12+ pool)]",
    pose_lingerie: "[rotating krea ref lingerie pose (14+ pool)]",
    pose_doggy_creampie: "[rotating Option A rear-back / Option B side 3/4 doggy creampie]",
    pose_anime_selfie_front: "[rotating 10 SFW Danbooru anime front-cam selfie poses]",
    pose_anime_selfie_mirror: "[rotating 8 SFW Danbooru anime mirror selfie poses]",
    pose_anime_lingerie: "[rotating 12 Danbooru anime lingerie / skindentation poses]",
    pose_anime_doggy_creampie: "[rotating Danbooru rear-back / side 3/4 doggy creampie]",
    name: dna.name,
  };
  const resolved = shot.prompt.replace(/\{([a-z_]+)\}/g, (m, k) => rep[k] ?? m);
  const body = globalSuffix.trim() ? `${resolved.trim()} ${globalSuffix.trim()}` : resolved.trim();
  if (isAnime) {
    const ckMap: Record<AnimeCheckpointPref, string> = {
      auto: engine === "noob" ? "NoobAI-XL / Unholy Desire" : "Auto (Hoseki → JANIMA 2.9B)",
      hoseki: "Hoseki LustrousMix [Anima v1.0]",
      janima: "JANIMA 2.9B (FP8 Fast)",
      unholy: engine === "noob" ? "Unholy Desire Mix (SDXL)" : "Unholy Desire DarkSerenity (Anima)",
      base: "Anima Base v1.0",
    };
    const ratingTag =
      shot.rating === "sfw" || shot.mode === "sfw_keep" || shot.mode === "sfw_swap"
        ? "safe"
        : shot.rating === "suggestive" || shot.mode === "lingerie"
          ? "questionable"
          : "explicit, uncensored, no mosaic";
    const charLoras = (c.loras ?? [])
      .filter((l) => !l.off && l.strength !== 0)
      .map((l) => `${l.name.split("/").pop()?.replace(/\.safetensors$/i, "")} @${l.strength}`);
    const recipeLoras: string[] = [];
    if (engine === "anima") {
      if (shot.recipe === "feet_soles") recipeLoras.push("FootWorship Anima @0.62", "FootRepair Anima @0.45");
      else if (shot.recipe === "feet_heels") recipeLoras.push("ThongHighHeels Anima @0.65", "FootRepair Anima @0.40");
      else if (shot.recipe === "feet_stockings") recipeLoras.push("PantyhoseFeet Anima @0.68", "FootRepair Anima @0.38");
      else if (shot.recipe === "feet_footjob") recipeLoras.push("Footjob Male POV Anima @0.72", "FootRepair Anima @0.42");
    }
    const allLoras = [...charLoras, ...recipeLoras];
    const head = globalPrefix.trim() || "masterpiece, best quality, very aesthetic, absurdres, score_9, score_8";
    return {
      dna,
      unet: ckMap[animeCheckpoint] || "Anima 2B",
      refCutout: engine === "noob" ? "Direct Front Ref (IP-Adapter · 0 cutouts)" : "Zero Cutouts (Tag-DNA + LoRA · 0s)",
      loras: allLoras.length ? allLoras : ["Clean Checkpoint Stack (no extra LoRA)"],
      prompt: `${head}, ${ratingTag}, 1girl, mature female, adult woman, ${rep.anime_dna}, ${body}`,
    };
  }
  const effMode: WaveMode = refMode === "clothed" ? "sfw_keep" : shot.mode;
  const recipe = shot.recipe === "auto" ? (effMode === "nude" || effMode === "cosplay_kink" ? "nude_solo" : "sfw_snap") : shot.recipe;
  const unet = recipe === "sfw_snap" || recipe === "keyholder" || (effMode !== "nude" && effMode !== "cosplay_kink") ? "Krea 2 Turbo" : "FinePorn V fp8";
  const refCutout =
    refMode === "clothed"
      ? "Clothed Cutout (forced)"
      : refMode === "nude"
        ? "Bare-Skin Nude Cutout (forced)"
        : shot.mode === "sfw_keep" || shot.mode === "cosplay_kink"
          ? "Clothed Cutout"
          : "Motif-Locked Nude Cutout";
  const loras: string[] = ["Identity Edit V2 @1.0"];
  if (recipe === "sfw_snap") loras.push("SnapV2 @0.48", "Emotions @0.25");
  else if (recipe === "pov_cowgirl") loras.push("Cowgirl @0.82", "NSFW Helper @0.35", "Wet @0.25");
  else if (recipe === "pov" || recipe === "pov_doggy") loras.push(`Snofs @${shot.isRear ? "0.42" : "0.36"}`, "Nude @0.30");
  else if (recipe === "pov_cum") loras.push("Snofs @0.36", "Cum @0.55", "Wet @0.35");
  else if (recipe === "combo_c") loras.push("Cum @0.65", "Wet @0.30", "Snofs @0.25");
  else if (recipe === "solo_creampie") loras.push(shot.isRear ? "Cum @0.55" : "Cum @0.60", shot.isRear ? "Wet @0.35" : "Wet @0.40");
  else if (recipe === "clean_target") loras.push("Look @0.35", "Emotions @0.35");
  else if (recipe === "cuck_clean") loras.push("Snofs @0.38");
  else if (recipe === "feet_soles") {
    if (effMode === "nude") loras.push("Soles v2 Pro @0.65", "Feet @0.35", "Nude @0.25", "Emotions @0.20");
    else loras.push("Soles v2 Pro @0.72", "Feet @0.32", "Emotions @0.22");
  } else if (recipe === "feet_heels") loras.push("High Heels @0.65", "Shoes & Pantyhose @0.30", "SnapV2 @0.25", "Look @0.25");
  else if (recipe === "feet_stockings") loras.push("Shoes & Pantyhose @0.65", "Feet @0.32", "SnapV2 @0.25", "Emotions @0.22");
  else if (recipe === "feet_footjob") loras.push("Footjob POV @0.72", "Soles v2 Pro @0.32", "Wet @0.20", "Look @0.20");
  else if (recipe === "nude_solo") loras.push("Nude @0.30");
  if (shot.isRear && dna.pawgWeight > 0) loras.push(`PAWGK2.2 @${dna.pawgWeight} (rear-only)`);
  const head = globalPrefix.trim() || "Crisp authentic candid modern iPhone 15 photograph filling the frame edge to edge";
  return { dna, unet, refCutout, loras, prompt: `${head} … ${body}` };
}

/** How many of a wave's unique set_keys a character already has saved in site.sets */
export function waveSetCoverage(c: Character, shots: WaveShotSpec[]): { have: number; total: number } {
  const want = [...new Set(shots.filter((s) => s.enabled).map((s) => s.setKey.toLowerCase()))];
  if (!want.length) return { have: 0, total: 0 };
  const keys = new Set((c.site?.sets ?? []).filter((st) => st.items?.length).map((st) => (st.set_key || "").toLowerCase()));
  return { have: want.filter((k) => keys.has(k)).length, total: want.length };
}

// ------------------------------------------------------------------ Server API & saved custom presets
async function apiJson<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, { cache: "no-store", ...init });
  const text = await r.text();
  let data: unknown = null;
  try { data = text ? JSON.parse(text) : null; } catch { /* plain text */ }
  if (!r.ok) {
    const msg = (data as { error?: string } | null)?.error || text || `HTTP ${r.status}`;
    throw new Error(msg.slice(0, 300));
  }
  return data as T;
}

export const fetchWaves = () => apiJson<WaveEnvInfo>("/studio-api/waves");
export const fetchWaveRun = (id: string) => apiJson<WaveRunStatus>(`/studio-api/waves/${encodeURIComponent(id)}`);
export const pauseWave = (id: string) => apiJson<WaveRunStatus>(`/studio-api/waves/${encodeURIComponent(id)}/pause`, { method: "POST" });
export const resumeWave = (id: string) => apiJson<WaveRunStatus>(`/studio-api/waves/${encodeURIComponent(id)}/resume`, { method: "POST" });
export const cancelWave = (id: string) => apiJson<WaveRunStatus>(`/studio-api/waves/${encodeURIComponent(id)}/cancel`, { method: "POST" });

export const startWave = (payload: {
  wave_id: string;
  wave_name: string;
  char_ids: string[];
  quick_uploads?: Array<{
    id: string;
    name: string;
    image: string;
    vibe: string;
    body_tier: WaveBodyTier;
    is_dom: boolean;
  }>;
  shots: WaveShotSpec[];
  global_prefix: string;
  global_suffix: string;
  options: WaveOptions;
}) =>
  apiJson<WaveRunStatus>("/studio-api/waves/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });

export async function loadSavedWavePresets(): Promise<WavePreset[]> {
  try {
    const raw = await loadState<WavePreset[]>("wave_presets");
    return Array.isArray(raw) ? raw.filter((p) => p && typeof p.id === "string" && Array.isArray(p.shots)) : [];
  } catch {
    return [];
  }
}

export async function saveWavePresets(presets: WavePreset[]): Promise<void> {
  await saveState("wave_presets", presets);
}

// ------------------------------------------------------------------ QA Fix Queue ("To Be Fixed on Queue")
export type QaFixStatus = "queued" | "running" | "sample_ready" | "done" | "error";

export interface QaFixItem {
  id: string;
  char_id?: string | null;
  char_name: string;
  set_key: string;
  set_id?: string | null;
  slots: number[]; // 1-based slot numbers to regenerate (empty = all slots in set_key)
  ftags?: string[]; // optional explicit shot ftags to regenerate
  reason: string;
  defects: string[];
  fix_note?: string;
  rebuild_cutout: boolean; // true -> invalidate cached nude/clothed cutout & rebuild bare-hands cutout first
  sample_mode: boolean; // true -> generate fix samples + before/after sheet without overwriting live UrGF sets
  status: QaFixStatus;
  source: "urgf_review" | "qa_agent" | "manual";
  sample_sheet?: FileRef | null;
  outputs?: FileRef[];
  added_at: number;
  updated_at: number;
  last_run_id?: string | null;
  error?: string | null;
}

export interface QaFixQueueState {
  auto_run_after_waves: boolean;
  sample_only_default: boolean;
  running: boolean;
  active_run_id: string | null;
  last_drain_at: number | null;
  counts: {
    total: number;
    queued: number;
    running: number;
    sample_ready: number;
    done: number;
    error: number;
  };
  items: QaFixItem[];
}

export const fetchQaQueue = () => apiJson<QaFixQueueState>("/studio-api/qa-queue");

export const addQaQueueItems = (
  items: Array<{
    char_id?: string | null;
    char_name: string;
    set_key: string;
    set_id?: string | null;
    slots?: number[];
    ftags?: string[];
    reason?: string;
    defects?: string[];
    fix_note?: string;
    rebuild_cutout?: boolean;
    sample_mode?: boolean;
    source?: "urgf_review" | "qa_agent" | "manual";
  }>,
) =>
  apiJson<QaFixQueueState & { added: number; merged: number }>("/studio-api/qa-queue/add", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items }),
  });

export const syncQaQueueFromUrGF = () =>
  apiJson<QaFixQueueState & { added: number; merged: number; urgf_regen_count: number }>("/studio-api/qa-queue/sync-urgf", {
    method: "POST",
  });

export const patchQaQueue = (patch: {
  auto_run_after_waves?: boolean;
  sample_only_default?: boolean;
  item_id?: string;
  item_patch?: Partial<Pick<QaFixItem, "status" | "rebuild_cutout" | "sample_mode" | "slots" | "reason" | "fix_note">>;
}) =>
  apiJson<QaFixQueueState>("/studio-api/qa-queue", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });

export const deleteQaQueueItem = (id: string) =>
  apiJson<QaFixQueueState>(`/studio-api/qa-queue/${encodeURIComponent(id)}`, { method: "DELETE" });

export const clearDoneQaQueue = () =>
  apiJson<QaFixQueueState>("/studio-api/qa-queue/clear-done", { method: "POST" });

export const runQaQueueNow = (opts?: {
  sample_mode?: boolean;
  item_ids?: string[];
  auto_push?: boolean;
  shots_catalog?: WaveShotSpec[];
}) =>
  apiJson<{ ok: boolean; run?: WaveRunStatus; queued_items: number; skipped?: string[]; message?: string }>(
    "/studio-api/qa-queue/run",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(opts ?? {}),
    },
  );

export const syncKreaRefPoses = (collectionId = 18193631) =>
  apiJson<{ ok: boolean; collection_id: number; scanned: number; added: number; pose_pools: Record<string, number> }>(
    "/studio-api/waves/sync-krea-poses",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ collection_id: collectionId }),
    },
  );

export const approveQaQueueItem = (itemId: string) =>
  apiJson<QaFixQueueState & { ok: boolean; char_id: string; set_key: string; replaced: number; appended: number }>(
    "/studio-api/qa-queue/approve",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ item_id: itemId }),
    },
  );

/** Returns all built-in Krea 2 Wave A/B/C shot specs flat so Studio can resolve exact slot recipes for any QA fix item. */
export function allBuiltinWaveShots(): WaveShotSpec[] {
  return BUILTIN_WAVES.filter((w) => w.id !== "custom" && !w.id.startsWith("anime_")).flatMap((w) => w.shots);
}
