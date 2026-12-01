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
  | "cuck_clean";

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
    name: "Wave D · Tier 1 Revenue Niches (Feet, Public, Findom & Remote Toy)",
    badge: "Wave D",
    summary: "4 sets = 20 shots/char (v9-feet_worship 6 · v9-public_tease 5 · v9-findom_luxury 5 · v9-remote_toy 4 — live UrGF worship, secret_tension, findom & 4-stop Lovense arcs)",
    builtin: true,
    defaultTarget: "all",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-feet_worship (6 — Bare soles POV, arched stilettos, stocking peel, toes curled nude, White & BBC footjob POV)
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_1_bare_soles_pov", "findom_smug_heels", ["feet", "solo", "pov", "lingerie", "eye_contact", "playful_tease", "bedroom"], "lingerie", "sfw_snap",
        "LookDaal, Low-angle close-up foot worship POV on her bed in {room}: reclining back on the pillows wearing solely {lingerie} directly on bare skin, raising both clean bare feet right toward the lens showing her smooth arched bare soles and neatly pedicured toes curled playfully in sharp foreground focus while peeking over her soles with a wicked teasing smirk, warm natural lighting."),
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_2_arched_stilettos", "findom_smug_heels", ["feet", "heels", "stockings", "thighs", "lingerie", "dominant_pose", "smug_dominant", "bedroom"], "lingerie", "keyholder",
        "LookDaal, Low-angle fetish POV from the edge of the bed in {room}: perched confidently on the mattress wearing solely {lingerie}, sheer black thigh-high stockings, and glossy black pointed stiletto high heels, crossing one leg forward dangling her arched stiletto heel playfully right toward the camera lens with a commanding amused Goddess smirk, {attitude}."),
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_3_stockings_peel", "countdown_lace", ["feet", "stockings", "thighs", "lingerie", "lip_bite", "solo", "bedroom"], "lingerie", "sfw_snap",
        "Detailed Emotions and Expressions, Intimate candid bedroom POV in {room}: seated back on rumpled sheets wearing solely {lingerie} and sheer black thigh-high stockings, bare hands slowly peeling one sheer stocking halfway down her shapely calf exposing her smooth bare foot and curled toes pressing into the mattress, biting her lower lip with playful eye contact."),
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_4_toes_curled_nude", "explicit_solo_peak", ["feet", "ass", "nude", "solo", "lying_down", "looking_back", "lip_bite", "bedroom"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, LookDaal, Rear bedroom POV on her bed in {room}: lying completely naked on her stomach propped on bare elbows with knees bent kicking both bare feet playfully up into the air right toward the foreground lens showing smooth arched bare soles and curled toes cleanly above her lifted round bare ass, glancing back over her bare shoulder biting her lower lip with heavy-lidded bedroom eyes.", true),
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_5_footjob_white", "partner_pov_sex", ["feet", "pov", "partnered", "white_partner", "stockings", "dominant_pose", "smug_dominant", "bedroom"], "nude", "pov",
        `LookDaal, First-person lying-back male footjob POV on her bed in {room}: sitting upright naked except for sheer black thigh-high stockings pulled smoothly over her feet, pressing both nylon-sheathed soles and arched toes snugly around the glistening erect fair-skinned white cock of ${WHITE_MAN} stroking him playfully with her feet while staring straight down the length of her legs into the lens with a wicked teasing smug smirk.`),
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_6_footjob_bbc", "partner_pov_sex", ["feet", "pov", "partnered", "bbc", "stockings", "dominant_pose", "smug_dominant", "bedroom"], "nude", "pov",
        `LookDaal, First-person lying-back male footjob POV on her bed in {room}: sitting upright naked except for sheer black thigh-high stockings pulled smoothly over her feet, pressing both nylon-sheathed soles and arched toes snugly around the thick glistening dark-brown Black cock of ${BLACK_MAN} stroking him playfully with her feet while staring straight down the length of her legs into the lens with a wicked teasing smug smirk.`),
      // 2. v9-public_tease (5 — EXACT UrGF router PackKey: fitting room, stall mirror, car night flash, stairwell commando, office/balcony)
      mk("v9-public_tease", "Public Risky Exhibition & Sneaky Flashes", "premium", "explicit", "suggestive", "public_1_fitting_room_lift", "public_hem_lift", ["fitting_room", "skirt", "skirt_lift", "mirror", "lingerie", "thighs", "playful_tease", "solo"], "lingerie", "sfw_snap",
        "Candid smartphone mirror selfie inside a boutique clothing store fitting room with wooden hooks and bright overhead dressing-room light: standing close to the full-length mirror in a fitted ribbed top and pleated mini-skirt, hiking the hem of her skirt playfully high with one bare hand flashing lacy panties and bare upper thighs while holding her phone in the other hand with a sneaky thrilled hush smirk."),
      mk("v9-public_tease", "Public Risky Exhibition & Sneaky Flashes", "premium", "explicit", "explicit", "public_2_stall_mirror_flash", "public_stall_flash", ["bathroom", "mirror", "topless", "breasts_bare", "shirt_lift", "selfie", "flash_photo", "solo"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, Candid sneaky smartphone mirror selfie inside a sleek quiet public restroom vanity with tiled stalls softly visible behind her: pulling her fitted casual top high up with one bare hand flashing her bare natural breasts and nipples cleanly into the mirror while snapping quickly with a thrilled biting-lip smirk, warm fluorescent restroom lighting."),
      mk("v9-public_tease", "Public Risky Exhibition & Sneaky Flashes", "premium", "explicit", "explicit", "public_3_car_passenger_flash", "public_stall_flash", ["car", "topless", "breasts_bare", "shirt_lift", "selfie", "flash_photo", "playful_tease", "solo"], "nude", "nude_solo",
        "Authentic late-night candid iPhone flash selfie sitting in the leather front passenger seat of a parked car with blurred city streetlamps glowing softly outside the window: pulling her fitted crop top up above her bare natural breasts flashing her chest brazenly toward the lens, seatbelt resting beside her shoulder, thrilled mischievous eye contact."),
      mk("v9-public_tease", "Public Risky Exhibition & Sneaky Flashes", "premium", "explicit", "explicit", "public_4_stairwell_commando", "public_commando_proof", ["stairwell", "hallway", "skirt", "skirt_lift", "pussy", "flash_photo", "playful_tease", "solo"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, Risky candid late-night smartphone flash photo in a quiet empty hotel concrete stairwell and dimly lit hallway landing: leaning back lightly against the metal handrail wearing a fitted top and short mini-skirt, hiking her skirt all the way up around her waist with bare hands proving she is completely bare pussy underneath with parted thighs and a daring thrilled grin."),
      mk("v9-public_tease", "Public Risky Exhibition & Sneaky Flashes", "premium", "explicit", "explicit", "public_5_office_balcony_flash", "public_commando_proof", ["outdoors", "hallway", "dress", "skirt_lift", "breasts_bare", "pussy", "flash_photo", "solo"], "nude", "nude_solo",
        "Candid daring twilight smartphone flash photo on a quiet empty private high-rise hotel balcony overlooking distant blurred city skyline lights: wearing an unbuttoned fitted evening blazer dress pulled wide open across her bare breasts and hiked up past her hips revealing her bare wet pussy completely exposed in the evening air, glancing straight into the lens with a bold exhilarated smirk."),
      // 3. v9-findom_luxury (5 — EXACT UrGF router PackKey: towering heels POV, stepping over camera, luxury champagne corset, collar/leash, VIP topless)
      mk("v9-findom_luxury", "Femdom Goddess & Findom Luxury POV", "premium", "suggestive", "suggestive", "findom_1_towering_heels_pov", "findom_smug_heels", ["heels", "luxury", "dominant_pose", "smug_dominant", "pov", "stockings", "dress", "eye_contact"], "lingerie", "keyholder",
        "LookDaal, Dramatic low-angle floor-level POV looking straight up at her towering over the camera inside an opulent penthouse marble suite: dressed in a sleek high-slit black evening cocktail dress, sheer black stockings, and razor-sharp glossy red-sole stiletto heels, hand resting arrogantly on her hip tilting her chin slightly down with an imperious superior Goddess smirk, {attitude}."),
      mk("v9-findom_luxury", "Femdom Goddess & Findom Luxury POV", "premium", "suggestive", "suggestive", "findom_2_stepping_over_camera", "findom_smug_heels", ["heels", "feet", "luxury", "dominant_pose", "smug_dominant", "pov", "lingerie", "skirt"], "lingerie", "keyholder",
        "LookDaal, Extreme floor-level worm's-eye POV looking straight up between her long stockinged legs as she stands straddling directly over the camera lens in towering glossy black patent stiletto heels inside a luxury hotel suite: her high-slit silk skirt and luxury black lace lingerie visible far above as she gazes straight down into the lens with a mocking amused Mistress smile."),
      mk("v9-findom_luxury", "Femdom Goddess & Findom Luxury POV", "premium", "suggestive", "suggestive", "findom_3_champagne_corset_vip", "findom_vip_reward", ["luxury", "wine_champagne", "heels", "lingerie", "dominant_pose", "smug_dominant", "hotel", "eye_contact"], "lingerie", "keyholder",
        "LookDaal, Low-angle luxury penthouse suite portrait: lounging effortlessly across a dark velvet chaise wearing a structured black-and-gold luxury satin lace corset, garter belt, sheer stockings, and tall stiletto heels, holding a chilled crystal flute of golden champagne lightly in one bare hand while staring straight down into the camera with spoiled imperious Goddess energy."),
      mk("v9-findom_luxury", "Femdom Goddess & Findom Luxury POV", "premium", "suggestive", "suggestive", "findom_4_collar_leash_offer", "findom_smug_heels", ["choker", "heels", "luxury", "dominant_pose", "smug_dominant", "pov", "lingerie", "eye_contact"], "lingerie", "keyholder",
        "LookDaal, Low-angle dominant throne POV looking up at her seated cross-legged in a tufted leather penthouse armchair wearing a luxury black lace corset, stockings, and glossy stiletto heels: leaning forward slightly dangling a sleek black leather collar and gleaming silver chain leash directly toward the camera lens with a cruel wicked half-smirk, {attitude}."),
      mk("v9-findom_luxury", "Femdom Goddess & Findom Luxury POV", "premium", "suggestive", "explicit", "findom_5_goddess_vip_topless", "findom_vip_reward", ["luxury", "wine_champagne", "heels", "breasts_bare", "topless", "dominant_pose", "smug_dominant", "hotel"], "nude", "nude_solo",
        "LookDaal, VIP penthouse suite reward candid: reclining topless on crisp dark satin sheets beside a chilled champagne glass on the nightstand, completely bare natural breasts exposed while still wearing sheer black thigh-high stockings, delicate gold jewelry, and glossy stiletto heels, one bare palm resting lazily across her collarbone locking commanding hooded Goddess eyes on the lens."),
      // 4. v9-remote_toy (4 — 4-Stop Interactive Lovense / Lush Control Pill Arc)
      mk("v9-remote_toy", "Remote Toy · 4-Stop Lovense Control", "premium", "explicit", "suggestive", "remote_1_lush_lace_bedroom", "countdown_lace", ["vibrator", "lingerie", "panties_aside", "bedroom", "flushed", "lip_bite", "solo", "selfie"], "lingerie", "sfw_snap",
        "Detailed Emotions and Expressions, Candid bedroom selfie sitting on her bed in {room}: wearing solely {lingerie} directly on bare skin, tugging the front lace waistband lightly forward with one bare thumb to show the sleek curved pink tail of a Bluetooth remote panty-vibrator tucked neatly inside her lace panties while holding her smartphone in her other bare hand, flushed cheeks and playful lip-bite smirk."),
      mk("v9-remote_toy", "Remote Toy · 4-Stop Lovense Control", "premium", "explicit", "suggestive", "remote_2_cafe_under_table_buzz", "gfe_date_candid", ["vibrator", "restaurant_bar", "skirt", "skirt_lift", "flushed", "lip_bite", "selfie", "solo"], "lingerie", "sfw_snap",
        "Detailed Emotions and Expressions, Candid first-person date-table smartphone photo at a cozy dim bistro cafe with coffee cups on the wooden table: wearing a fitted knit top and short pleated skirt, gripping her phone tightly on her bare thigh as her skirt shifts slightly revealing the tiny curved pink antenna tail of a hidden Bluetooth remote vibrator peeking out beneath her lace panty hem under the table edge, cheeks rosy flushed biting her lower lip stifling a breathless gasp."),
      mk("v9-remote_toy", "Remote Toy · 4-Stop Lovense Control", "premium", "explicit", "explicit", "remote_3_mirror_flushed_high", "flushed_mirror_debrief", ["vibrator", "mirror", "bathroom", "panties_aside", "flushed", "eyes_closed_moan", "selfie", "solo"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, Candid breathless restroom vanity mirror photo under warm overhead bathroom lights: leaning back against the marble sink counter with her skirt hiked up around her waist and lacy panties pulled completely aside showing a sleek pink curved Bluetooth remote vibrator pulsing snug inside her glistening wet pussy, cheeks flushed gripping the edge of the sink with eyes fluttering half-closed and lips parted mid-gasp."),
      mk("v9-remote_toy", "Remote Toy · 4-Stop Lovense Control", "premium", "explicit", "explicit", "remote_4_bedroom_max_climax", "explicit_solo_peak", ["vibrator", "pussy", "spread", "nude", "flushed", "eyes_closed_moan", "bedroom", "solo"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, Candid intimate bedroom POV on rumpled bedsheets in {room}: lying completely naked on her back with knees drawn wide open and back arched in pure bliss, the curved pink tail of a wireless remote Bluetooth vibrator resting against her inner thigh as the sleek toy vibrates deep inside her glistening wet pussy, bare hands clutching the sheets with eyes softly closed and mouth parted open mid-moan."),
    ],
  },
  {
    id: "wave_e",
    name: "Wave E · Tier 2 Kink (Bondage, Anal/Rear-Play & Consensual Rough)",
    badge: "Wave E",
    summary: "3 sets = 19 shots/char (v9-bondage_restraint 6 · v9-anal_rear 6 · v9-rough_spanking 7 — 100% smiling consensual, smooth skin, White & BBC paired)",
    builtin: true,
    defaultTarget: "all",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-bondage_restraint (6 — 100% smiling consensual silk shibari, collar & leash, satin blindfold, headboard cuffs, White & BBC wrists pinned)
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "suggestive", "bondage_1_silk_shibari_lingerie", "countdown_lace", ["lingerie", "choker", "submissive_bliss", "eye_contact", "bedroom", "solo"], "lingerie", "sfw_snap",
        "LookDaal, Consensual artistic bedroom portrait in {room}: kneeling gracefully on her messy bed wearing solely {lingerie} with soft crimson silk shibari rope neatly woven in decorative diamond harness knots around her torso and wrists gently bound together in front, smooth clean unblemished natural skin, smiling warmly with eager trusting bedroom eyes directly at the camera."),
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "suggestive", "bondage_2_velvet_collar_leash", "countdown_lace", ["choker", "lingerie", "kneeling", "submissive_bliss", "lip_bite", "eye_contact", "bedroom", "solo"], "lingerie", "sfw_snap",
        "Detailed Emotions and Expressions, LookDaal, Intimate consensual bedroom POV in {room}: kneeling upright on her bed wearing solely {lingerie} and a sleek black velvet collar with silver O-ring, holding the soft black satin leash loop playfully between her bare fingertips as she bites her lower lip smiling warmly up at the camera with eager devoted eyes."),
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "explicit", "bondage_3_satin_blindfold_nude", "explicit_solo_peak", ["nude", "breasts_bare", "pussy", "spread", "submissive_bliss", "lying_down", "bedroom", "solo"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, Sensual consensual bedroom POV in {room}: reclining completely naked on dark rumpled sheets wearing solely a sleek smooth black satin silk blindfold tied softly over her eyes, knees casually parted revealing her bare wet pussy and bare natural breasts, smooth unblemished skin, relaxed happy anticipatory smile with softly parted lips awaiting touch."),
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "explicit", "bondage_4_cuffed_headboard_nude", "explicit_solo_peak", ["nude", "breasts_bare", "pussy", "spread", "submissive_bliss", "lying_down", "eye_contact", "bedroom", "solo"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, LookDaal, Playful consensual bedroom POV in {room}: lying completely naked on her back stretched gracefully across the sheets with her bare wrists loosely clipped in plush velvet-lined silver handcuffs raised overhead to the bed headboard, thighs spread invitingly wide, smooth clean natural skin, smiling warmly biting her lower lip with thrilled eager bedroom eyes."),
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "explicit", "bondage_5_wrists_pinned_white", "partner_pov_sex", ["pov", "missionary_pov", "partnered", "white_partner", "nude", "submissive_bliss", "eyes_closed_moan", "bedroom"], "nude", "pov",
        `Detailed Emotions and Expressions, First-person consensual missionary POV on the bed in {room}: lying completely naked on her back with thighs wrapped wide around ${WHITE_MAN} as his glistening thick erect fair-skinned white cock thrusts deep inside her wet pussy, both of her bare wrists gently pinned overhead against the pillow in one fair-skinned white male hand, smooth clean unblemished skin, smiling breathless bliss with eyes softly closed and lips parted mid-moan.`),
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "explicit", "bondage_6_wrists_pinned_bbc", "partner_pov_sex", ["pov", "missionary_pov", "partnered", "bbc", "nude", "submissive_bliss", "eyes_closed_moan", "bedroom"], "nude", "pov",
        `Detailed Emotions and Expressions, First-person consensual missionary POV on the bed in {room}: lying completely naked on her back with thighs wrapped wide around ${BLACK_MAN} as his glistening thick dark-brown Black cock thrusts deep inside her wet pussy, both of her bare wrists gently pinned overhead against the pillow in one dark-brown Black male hand, smooth clean unblemished skin, smiling breathless bliss with eyes softly closed and lips parted mid-moan.`),
      // 2. v9-anal_rear (6 — ALL isRear: true for PAWGK2.2 rear glute curve + dedicated UrGF rear-anatomy routing)
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_1_jeweled_plug_tease", "boobs_ass_tease", ["ass", "ass_closeup", "doggy", "nude", "looking_back", "lip_bite", "solo", "bedroom"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, LookDaal, Strict rear-from-behind bedroom POV on her bed in {room}: completely naked on all fours with her back deeply arched and lifted round bare ass cheeks framed cleanly toward the lens, a gleaming faceted ruby-crystal jeweled metal butt-plug nestled snugly between her cheeks, glancing back over her bare shoulder softly biting her lower lip with playful bedroom eyes.", true),
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_2_spread_cheeks_solo", "boobs_ass_tease", ["ass", "ass_closeup", "spread", "doggy", "pussy", "nude", "looking_back", "solo", "bedroom"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, LookDaal, Strict rear-from-behind bedroom POV kneeling face-down ass-up on the bed in {room}: completely naked reaching both bare hands behind her to gently spread her full round bare ass cheeks wide open toward the lens exposing her tight rear and glistening wet pussy cleanly, glancing back over her bare shoulder with inviting bedroom eye contact.", true),
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_3_plug_lingerie_thong", "boobs_ass_tease", ["ass", "lingerie", "stockings", "panties_aside", "looking_back", "playful_tease", "solo", "bedroom"], "nude", "nude_solo",
        "LookDaal, Rear three-quarter standing bedroom candid beside her bed in {room}: wearing solely {lingerie} and sheer thigh-high stockings, hooking one bare thumb to tug her delicate lace thong strap aside revealing a sparkling faceted diamond-crystal jeweled butt-plug tucked neatly between her bare lifted glutes, glancing back over her shoulder with a wicked playful smirk.", true),
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_4_anal_pov_white", "partner_pov_sex", ["ass", "doggy", "pov", "partnered", "white_partner", "nude", "looking_back", "lip_bite", "bedroom"], "nude", "pov_doggy",
        `Detailed Emotions and Expressions, LookDaal, Strict rear-from-behind first-person anal doggy POV on the bed in {room}: completely naked on all fours with her back deeply arched facing away from the camera, fair-skinned white male hands firmly gripping and spreading her bare lifted round ass cheeks as the thick glistening erect fair-skinned white cock of ${WHITE_MAN} penetrates deeply into her tight asshole from behind, glancing back over her bare shoulder softly biting her lower lip with flushed heavy-lidded bedroom eyes.`, true),
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_5_anal_pov_bbc", "partner_pov_sex", ["ass", "doggy", "pov", "partnered", "bbc", "nude", "looking_back", "lip_bite", "bedroom"], "nude", "pov_doggy",
        `Detailed Emotions and Expressions, LookDaal, Strict rear-from-behind first-person anal doggy POV on the bed in {room}: completely naked on all fours with her back deeply arched facing away from the camera, deep dark-brown Black male hands firmly gripping and spreading her bare lifted round ass cheeks as the thick glistening dark-brown Black cock of ${BLACK_MAN} penetrates deeply into her tight asshole from behind, glancing back over her bare shoulder softly biting her lower lip with flushed heavy-lidded bedroom eyes.`, true),
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_6_rear_cum_glaze", "boobs_ass_tease", ["ass", "ass_closeup", "cum_ass", "cum_finish", "doggy", "nude", "looking_back", "solo", "bedroom"], "nude", "solo_creampie",
        "Side three-quarter rear bedroom afterglow candid on rumpled bedsheets in {room}: lying completely naked face-down ass-up with knees parted and arched lower back, thick glistening white cum ropes glazed across her lifted round bare ass cheeks and lower spine, glancing lazily back over her bare shoulder with relaxed heavy-lidded bedroom eyes and a satisfied soft half-smile.", true),
      // 3. v9-rough_spanking (7 — 100% smiling/blissful consensual, smooth clean unblemished skin, ALL White & BBC paired!)
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_1_spanking_invite", "boobs_ass_tease", ["ass", "bent_over", "doggy", "nude", "looking_back", "playful_tease", "solo", "bedroom"], "nude", "nude_solo",
        "LookDaal, Playful consensual bedroom rear POV in {room}: bent completely naked forward over the side edge of her bed with her spine deeply arched lifting her smooth round bare ass up toward the lens, resting one bare palm playfully against her own cheek while glancing back over her bare shoulder with a cheeky daring smirk inviting a playful spank, smooth clean natural skin.", true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_2_spank_lap_white", "partner_pov_sex", ["ass", "bent_over", "pov", "partnered", "white_partner", "nude", "looking_back", "playful_tease", "bedroom"], "nude", "pov_doggy",
        `LookDaal, Playful consensual over-the-lap spanking bedroom POV in {room}: draped completely naked across the lap of ${WHITE_MAN} seated on the bed edge with her lifted round bare ass presented toward the lens and his fair-skinned white hand resting playfully on her smooth unblemished bare cheek, glancing back toward the camera smiling playfully biting her lower lip in lighthearted consensual play.`, true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_3_spank_lap_bbc", "partner_pov_sex", ["ass", "bent_over", "pov", "partnered", "bbc", "nude", "looking_back", "playful_tease", "bedroom"], "nude", "pov_doggy",
        `LookDaal, Playful consensual over-the-lap spanking bedroom POV in {room}: draped completely naked across the lap of ${BLACK_MAN} seated on the bed edge with her lifted round bare ass presented toward the lens and his dark-brown Black hand resting playfully on her smooth unblemished bare cheek, glancing back toward the camera smiling playfully biting her lower lip in lighthearted consensual play.`, true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_4_hairpull_doggy_white", "partner_pov_sex", ["doggy", "ass", "pov", "partnered", "white_partner", "nude", "looking_back", "eyes_closed_moan", "bedroom"], "nude", "pov_doggy",
        `Detailed Emotions and Expressions, Strict rear-from-behind first-person consensual doggy POV on the bed in {room}: completely naked on all fours with her back deeply arched as ${WHITE_MAN} thrusts his thick erect fair-skinned white cock deep into her wet pussy from behind, one fair-skinned white male hand gently gathering her hair back from her neck while his other hand grips her bare hip, head tilted back smiling in breathless consensual pleasure with eyes softly closed and lips parted mid-moan.`, true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_5_hairpull_doggy_bbc", "partner_pov_sex", ["doggy", "ass", "pov", "partnered", "bbc", "nude", "looking_back", "eyes_closed_moan", "bedroom"], "nude", "pov_doggy",
        `Detailed Emotions and Expressions, Strict rear-from-behind first-person consensual doggy POV on the bed in {room}: completely naked on all fours with her back deeply arched as ${BLACK_MAN} thrusts his thick dark-brown Black cock deep into her wet pussy from behind, one dark-brown Black male hand gently gathering her hair back from her neck while his other hand grips her bare hip, head tilted back smiling in breathless consensual pleasure with eyes softly closed and lips parted mid-moan.`, true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_6_prone_pin_white", "partner_pov_sex", ["doggy", "ass", "pov", "partnered", "white_partner", "nude", "eyes_closed_moan", "bedroom"], "nude", "pov_doggy",
        `Detailed Emotions and Expressions, Side three-quarter consensual prone-bone bedroom POV on rumpled sheets in {room}: lying completely naked flat on her stomach pressing her flushed smiling cheek happily into soft pillows with her bare wrists held playfully down against the mattress by ${WHITE_MAN} as his thick erect fair-skinned white cock thrusts deeply inside her wet pussy from behind, eyes softly closed in pure blissful pleasure, smooth clean unblemished skin.`, true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_7_prone_pin_bbc", "partner_pov_sex", ["doggy", "ass", "pov", "partnered", "bbc", "nude", "eyes_closed_moan", "bedroom"], "nude", "pov_doggy",
        `Detailed Emotions and Expressions, Side three-quarter consensual prone-bone bedroom POV on rumpled sheets in {room}: lying completely naked flat on her stomach pressing her flushed smiling cheek happily into soft pillows with her bare wrists held playfully down against the mattress by ${BLACK_MAN} as his thick dark-brown Black cock thrusts deeply inside her wet pussy from behind, eyes softly closed in pure blissful pleasure, smooth clean unblemished skin.`, true),
    ],
  },
  {
    id: "wave_f",
    name: "Wave F · Tier 2 Uniforms/Latex, Pegging Switch & Sloppy Oral",
    badge: "Wave F",
    summary: "2 sets = 14 shots/char (v9-cosplay_strip 8 · v9-femdom_oral 6 — Maid/Nurse/Bunny/Latex/Accessories-Only + Strap-On POV & Sloppy Spit Oral White/BBC)",
    builtin: true,
    defaultTarget: "all",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-cosplay_strip (8 — EXACT UrGF router PackKey: Maid, Nurse, Reverse Bunny, Glossy Latex, Cow Bikini, Accessories-Only, Latex Rear, Explicit Finale)
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "suggestive", "cosplay_1_maid_unzipped", "cosplay_unzipped", ["cosplay", "cleavage", "choker", "stockings", "skirt", "playful_tease", "bedroom", "solo"], "lingerie", "sfw_snap",
        "LookDaal, Candid bedroom cosplay portrait in {room}: wearing a fitted black-and-white French maid mini-dress with ruffled white lace apron, black lace choker, and sheer black thigh-high stockings, top bodice unbuttoned low across her cleavage while playfully hooking bare fingers into her apron hem with a teasing inviting smirk."),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "suggestive", "cosplay_2_nurse_open_uniform", "cosplay_unzipped", ["cosplay", "cleavage", "stockings", "skirt", "lip_bite", "eye_contact", "bedroom", "solo"], "lingerie", "sfw_snap",
        "Detailed Emotions and Expressions, Candid bedroom cosplay portrait in {room}: leaning playfully back against the bed wearing a crisp white form-fitting nurse mini-dress with red cross trim zipped partway down across her cleavage, white lace-top thigh-high stockings, and white nurse headband, softly biting her lower lip with flirty direct eye contact."),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "suggestive", "cosplay_3_bunny_suit_stockings", "cosplay_unzipped", ["cosplay", "lingerie", "stockings", "heels", "choker", "cleavage", "dominant_pose", "solo"], "lingerie", "keyholder",
        "LookDaal, Low-angle bedroom cosplay portrait in {room}: standing tall in a glossy black high-cut strapless Playboy bunny bodysuit with sleek black bunny ears headband, white collar with black bow tie, sheer black thigh-high stockings, and glossy black stiletto heels, one hand resting on her hip giving a confident wicked smirk, {attitude}."),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "suggestive", "cosplay_4_glossy_latex_bodysuit", "cosplay_unzipped", ["cosplay", "lingerie", "cleavage", "choker", "heels", "dominant_pose", "smug_dominant", "solo"], "lingerie", "keyholder",
        "LookDaal, Moody warm-lit bedroom cosplay portrait in {room}: wearing a skin-tight glossy black wet-look latex catsuit bodysuit with crisp specular highlights, front silver zipper pulled low down her chest showing deep cleavage, matching black leather collar choker, and towering stiletto heels, commanding smug Goddess stare straight into the lens."),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "suggestive", "cosplay_5_cow_bikini_collar", "cosplay_unzipped", ["cosplay", "bikini", "choker", "cleavage", "stockings", "playful_tease", "bedroom", "solo"], "lingerie", "sfw_snap",
        "Candid playful bedroom cosplay portrait in {room}: perched on her messy bed wearing a cute black-and-white cow-print string bikini, black collar choker with tiny gold bell, and white lace-top thigh-high stockings hugging her shapely thighs, teasing cheerful smirk straight into the camera."),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "explicit", "cosplay_6_accessories_only_topless", "cosplay_accessories_only", ["cosplay", "topless", "breasts_bare", "choker", "stockings", "lip_bite", "bedroom", "solo"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, LookDaal, Intimate cosplay undress candid on her bed in {room}: outer uniform shed completely so she kneels upright topless with bare natural breasts exposed, wearing solely a sleek black satin choker, cute black bunny ears headband, and sheer black thigh-high stockings, bare fingertips grazing her collarbone softly biting her lower lip with sultry bedroom eye contact."),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "explicit", "cosplay_7_latex_unzipped_rear", "cosplay_accessories_only", ["cosplay", "ass", "breasts_bare", "choker", "stockings", "looking_back", "solo", "bedroom"], "nude", "nude_solo",
        "LookDaal, Rear three-quarter bedroom cosplay candid in {room}: standing beside her bed with her glossy black latex bodysuit unzipped and peeled cleanly down around her thighs exposing her bare arched spine and lifted round bare ass framed by sheer thigh-high stockings and sleek black choker, glancing back over her bare shoulder with a wicked inviting smirk.", true),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "explicit", "cosplay_8_explicit_finale", "cosplay_explicit_finale", ["cosplay", "nude", "pussy", "breasts_bare", "spread", "choker", "stockings", "bedroom", "solo"], "nude", "nude_solo",
        "Detailed Emotions and Expressions, LookDaal, Explicit cosplay finale bedroom POV on rumpled sheets in {room}: reclining back with knees spread wide open exposing her bare natural breasts and glistening wet pussy cleanly, wearing solely her sleek black lace choker, cosplay ears headband, and sheer thigh-high stockings, bare hands resting on her inner thighs with heavy-lidded bedroom eyes."),
      // 2. v9-femdom_oral (6 — Pegging / Strap-On Switch POV + Messy Sloppy Spit / Drool Oral Close-Ups White & BBC)
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "strapon_1_harness_low_angle", "findom_smug_heels", ["dominant_pose", "smug_dominant", "heels", "stockings", "choker", "dildo", "pov", "solo", "bedroom"], "nude", "nude_solo",
        "LookDaal, Dramatic low-angle floor-level femdom POV looking straight up at her standing tall beside the bed in {room}: wearing a black leather corset bodice, black collar choker, sheer thigh-high stockings, glossy black stiletto boots, and a sleek black leather strap-on harness secured around her bare hips with a realistic glossy black silicone dildo protruding forward, one bare hand gripping the base of the strap-on while gazing down with a wicked commanding Goddess smirk."),
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "strapon_2_kneeling_beckon", "findom_smug_heels", ["dominant_pose", "smug_dominant", "dildo", "lingerie", "choker", "pov", "eye_contact", "solo", "bedroom"], "nude", "nude_solo",
        "LookDaal, Intimate femdom switch bedroom POV in {room}: perched on the edge of the bed topless with bare natural breasts exposed, wearing solely a black collar choker, sheer stockings, and a fitted black leather strap-on harness with a glistening lubricated silicone dildo aimed toward the camera, curling one bare index finger in a teasing 'come here' beckon with narrowed amused dominant eyes."),
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "spit_1_drool_tongue_closeup", "pov_oral_finish", ["tongue_out", "facial_target", "pov", "oral_pov", "nude", "submissive_bliss", "eye_contact", "solo", "bedroom"], "nude", "clean_target",
        "Detailed Emotions and Expressions, Extreme close-up overhead male POV looking down in {room}: she kneels completely naked upright tilting her flushed face straight up toward the lens with mouth opened wide and glossy wet tongue stretched eagerly out, thick shimmering transparent saliva and drool strands glistening across her lips, tongue, and chin down onto her bare chest, watery glassy needy eyes staring straight up through her lashes."),
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "spit_2_sloppy_fingers_drool", "pov_oral_finish", ["tongue_out", "pov", "oral_pov", "nude", "breasts_bare", "submissive_bliss", "solo", "bedroom"], "nude", "clean_target",
        "Detailed Emotions and Expressions, Close-up intimate bedroom POV in {room}: kneeling completely naked looking straight up into the camera pressing two bare fingers gently against her glossy parted lower lip as thick glistening ribbons of clear wet saliva drool down her chin onto her bare natural breasts, heavy-lidded sloppy devoted bedroom gaze."),
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "spit_3_sloppy_oral_white", "partner_pov_oral", ["oral_pov", "deepthroat", "pov", "partnered", "white_partner", "nude", "submissive_bliss", "bedroom"], "nude", "pov",
        `Detailed Emotions and Expressions, Extreme close-up first-person male POV looking down in {room}: she kneels completely naked sucking deeply and sloppily on the thick erect fair-skinned white cock of ${WHITE_MAN} with abundant messy glistening saliva ropes and thick clear drool dripping from her stretched lips down the shaft and onto her bare chest, bare hands gripping his thighs, watery glassy eyes locked straight up into the lens.`),
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "spit_4_sloppy_oral_bbc", "partner_pov_oral", ["oral_pov", "deepthroat", "pov", "partnered", "bbc", "nude", "submissive_bliss", "bedroom"], "nude", "pov",
        `Detailed Emotions and Expressions, Extreme close-up first-person male POV looking down in {room}: she kneels completely naked sucking deeply and sloppily on the thick dark-brown Black cock of ${BLACK_MAN} with abundant messy glistening saliva ropes and thick clear drool dripping from her stretched lips down the shaft and onto her bare chest, bare hands gripping his thighs, watery glassy eyes locked straight up into the lens.`),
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
    name: "Anime Wave D · Feet, Public, Findom & Remote Toy",
    badge: "Anime D",
    summary: "4 sets = 20 Danbooru shots/char (v9-feet_worship 6 · v9-public_tease 5 · v9-findom_luxury 5 · v9-remote_toy 4 — scraped top-creator angles, skindentation & foot focus)",
    builtin: true,
    defaultTarget: "anime",
    defaultEngine: "anima",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-feet_worship (6 — directly inspired by civitai.red anima_anime #56, #57, #60!)
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_1_bare_soles_pov", "findom_smug_heels", ["feet", "solo", "pov", "lingerie", "eye_contact", "playful_tease", "bedroom", "anime"], "lingerie", "auto",
        "foot focus, soles, barefoot, 5toes, presenting foot, foreshortening, dutch angle, from below, depth of field, lying on bed, {lingerie}, lifting feet toward viewer, toes curled, teasing smirk, looking at viewer, blush, {room}"),
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_2_arched_stilettos", "findom_smug_heels", ["feet", "heels", "stockings", "thighs", "lingerie", "dominant_pose", "smug_dominant", "bedroom", "anime"], "lingerie", "auto",
        "from below, dutch angle, cowboy shot, high heels, black stilettos, black thighhighs, skindentation, {lingerie}, sitting on bed edge, crossed legs, dangling shoe, foot focus, smug, gesugao, looking down at viewer, {room}"),
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "suggestive", "feet_3_stockings_peel", "countdown_lace", ["feet", "stockings", "thighs", "lingerie", "lip_bite", "solo", "bedroom", "anime"], "lingerie", "auto",
        "foot focus, barefoot, 5toes, taking off legwear, pulling down black thighhighs, skindentation, {lingerie}, sitting on bed, depth of field, biting lip, seductive smile, looking at viewer, blush, {room}"),
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_4_toes_curled_nude", "explicit_solo_peak", ["feet", "ass", "nude", "solo", "lying_down", "looking_back", "lip_bite", "bedroom", "anime"], "nude", "auto",
        "completely nude, lying on stomach, on bed, from behind, foot focus, soles, barefoot, 5toes, foreshortening, legs raised, arched back, ass focus, looking back over shoulder, biting lip, blush, depth of field, {room}", true),
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_5_footjob_white", "partner_pov_sex", ["feet", "pov", "partnered", "white_partner", "stockings", "dominant_pose", "smug_dominant", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, footjob, foot on penis, black pantyhose, garter belt, topless, bare breasts, sitting on bed, fair-skinned male, pale penis, precum, smug, teasing smirk, looking at viewer, blush, depth of field, {room}"),
      mk("v9-feet_worship", "Feet, Soles, Heels & Stockings Worship", "premium", "explicit", "explicit", "feet_6_footjob_bbc", "partner_pov_sex", ["feet", "pov", "partnered", "bbc", "stockings", "dominant_pose", "smug_dominant", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, footjob, foot on penis, black pantyhose, garter belt, topless, bare breasts, sitting on bed, dark-skinned male, bbc, large penis, size difference, precum, smug, teasing smirk, looking at viewer, blush, depth of field, {room}"),
      // 2. v9-public_tease (5 — EXACT UrGF router PackKey: fitting room, restroom mirror, car flash, stairwell commando, office/balcony)
      mk("v9-public_tease", "Public Risky Exhibition & Sneaky Flashes", "premium", "explicit", "suggestive", "public_1_fitting_room_lift", "public_hem_lift", ["fitting_room", "skirt", "skirt_lift", "mirror", "lingerie", "thighs", "playful_tease", "solo", "anime"], "lingerie", "auto",
        "fitting room, dressing room, mirror selfie, holding phone, pleated miniskirt, skirt lift, lace panties, thighhighs, skindentation, dutch angle, cowboy shot, playful wink, teasing smirk, blush, indoor lighting"),
      mk("v9-public_tease", "Public Risky Exhibition & Sneaky Flashes", "premium", "explicit", "explicit", "public_2_stall_mirror_flash", "public_stall_flash", ["bathroom", "mirror", "topless", "breasts_bare", "shirt_lift", "selfie", "flash_photo", "solo", "anime"], "nude", "auto",
        "public restroom, bathroom mirror, selfie, holding phone, shirt lift, breasts out, nipples, skirt, blush, biting lip, thrilled smile, looking at viewer in mirror, fluorescent lighting, depth of field"),
      mk("v9-public_tease", "Public Risky Exhibition & Sneaky Flashes", "premium", "explicit", "explicit", "public_3_car_passenger_flash", "public_stall_flash", ["car", "topless", "breasts_bare", "shirt_lift", "selfie", "flash_photo", "playful_tease", "solo", "anime"], "nude", "auto",
        "car interior, passenger seat, night, city lights outside window, camera flash, shirt lift, breasts out, nipples, seatbelt, dutch angle, selfie, teasing smirk, blush, looking at viewer, depth of field"),
      mk("v9-public_tease", "Public Risky Exhibition & Sneaky Flashes", "premium", "explicit", "explicit", "public_4_stairwell_commando", "public_commando_proof", ["stairwell", "hallway", "skirt", "skirt_lift", "pussy", "flash_photo", "playful_tease", "solo", "anime"], "nude", "auto",
        "stairwell, hotel hallway, stairs, railing, miniskirt, skirt lift, no panties, pussy, exhibitionism, thighhighs, skindentation, from below, dutch angle, camera flash, thrilled smirk, blush, looking at viewer"),
      mk("v9-public_tease", "Public Risky Exhibition & Sneaky Flashes", "premium", "explicit", "explicit", "public_5_office_balcony_flash", "public_commando_proof", ["outdoors", "hallway", "dress", "skirt_lift", "breasts_bare", "pussy", "flash_photo", "solo", "anime"], "nude", "auto",
        "high-rise balcony, night, city skyline, blue hour, rim lighting, open dress, unbuttoned blazer, breasts out, skirt lift, pussy, exhibitionism, dutch angle, cowboy shot, daring smirk, blush, looking at viewer"),
      // 3. v9-findom_luxury (5 — EXACT UrGF router PackKey: towering heels, stepping over camera, champagne corset, collar/leash, VIP topless)
      mk("v9-findom_luxury", "Femdom Goddess & Findom Luxury POV", "premium", "suggestive", "suggestive", "findom_1_towering_heels_pov", "findom_smug_heels", ["heels", "luxury", "dominant_pose", "smug_dominant", "pov", "stockings", "dress", "eye_contact", "anime"], "lingerie", "auto",
        "from below, low angle, dutch angle, cowboy shot, luxury penthouse, high-slit black evening dress, black thighhighs, glossy stiletto heels, hand on hip, smug, dominant, looking down at viewer, dramatic lighting, rim lighting"),
      mk("v9-findom_luxury", "Femdom Goddess & Findom Luxury POV", "premium", "suggestive", "suggestive", "findom_2_stepping_over_camera", "findom_smug_heels", ["heels", "feet", "luxury", "dominant_pose", "smug_dominant", "pov", "lingerie", "skirt", "anime"], "lingerie", "auto",
        "worm's-eye view, directly from below, foreshortening, stepping over viewer, glossy black stiletto heels, black thighhighs, skindentation, lace panties visible under skirt, luxury suite, mocking smug smile, gesugao, looking down at viewer"),
      mk("v9-findom_luxury", "Femdom Goddess & Findom Luxury POV", "premium", "suggestive", "suggestive", "findom_3_champagne_corset_vip", "findom_vip_reward", ["luxury", "wine_champagne", "heels", "lingerie", "dominant_pose", "smug_dominant", "hotel", "eye_contact", "anime"], "lingerie", "auto",
        "luxury penthouse, velvet chaise lounge, black gold corset, garter belt, sheer stockings, high heels, holding champagne flute, wine glass, smug, dominant, {attitude}, looking down at viewer, warm cinematic lighting, depth of field"),
      mk("v9-findom_luxury", "Femdom Goddess & Findom Luxury POV", "premium", "suggestive", "suggestive", "findom_4_collar_leash_offer", "findom_smug_heels", ["choker", "heels", "luxury", "dominant_pose", "smug_dominant", "pov", "lingerie", "eye_contact", "anime"], "lingerie", "auto",
        "from below, pov, luxury leather armchair, black corset, stockings, high heels, crossed legs, holding leather collar and chain leash toward viewer, foreshortening, smug smirk, dominant, looking down at viewer, dramatic lighting"),
      mk("v9-findom_luxury", "Femdom Goddess & Findom Luxury POV", "premium", "suggestive", "explicit", "findom_5_goddess_vip_topless", "findom_vip_reward", ["luxury", "wine_champagne", "heels", "breasts_bare", "topless", "dominant_pose", "smug_dominant", "hotel", "anime"], "nude", "auto",
        "luxury hotel suite, satin bedsheets, topless, bare breasts, black thighhighs, high heels, gold jewelry, champagne flute on nightstand, reclining, smug dominant gaze, bedroom eyes, looking at viewer, warm cinematic lighting"),
      // 4. v9-remote_toy (4 — 4-Stop Interactive Lovense / Lush Control Pill Arc)
      mk("v9-remote_toy", "Remote Toy · 4-Stop Lovense Control", "premium", "explicit", "suggestive", "remote_1_lush_lace_bedroom", "countdown_lace", ["vibrator", "lingerie", "panties_aside", "bedroom", "flushed", "lip_bite", "solo", "selfie", "anime"], "lingerie", "auto",
        "on bed, {lingerie}, panties pull, pink remote vibrator antenna tail peeking from lace panties, holding smartphone, flushed cheeks, blush, biting lower lip, teasing smile, looking at viewer, depth of field, {room}"),
      mk("v9-remote_toy", "Remote Toy · 4-Stop Lovense Control", "premium", "explicit", "suggestive", "remote_2_cafe_under_table_buzz", "gfe_date_candid", ["vibrator", "restaurant_bar", "skirt", "skirt_lift", "flushed", "lip_bite", "selfie", "solo", "anime"], "lingerie", "auto",
        "cafe, restaurant table, coffee cup, fitted top, miniskirt, skirt slightly lifted under table, pink remote vibrator tail peeking from lace panties, holding phone tightly, heavy blush, sweat, biting lip, stifling gasp, looking at viewer, depth of field"),
      mk("v9-remote_toy", "Remote Toy · 4-Stop Lovense Control", "premium", "explicit", "explicit", "remote_3_mirror_flushed_high", "flushed_mirror_debrief", ["vibrator", "mirror", "bathroom", "panties_aside", "flushed", "eyes_closed_moan", "selfie", "solo", "anime"], "nude", "auto",
        "bathroom mirror, vanity sink, skirt lift, panties aside, pink remote vibrator inserted in pussy, pussy juice, sweat, heavy blush, heavy breathing, half-closed eyes, parted lips, gripping sink counter, depth of field"),
      mk("v9-remote_toy", "Remote Toy · 4-Stop Lovense Control", "premium", "explicit", "explicit", "remote_4_bedroom_max_climax", "explicit_solo_peak", ["vibrator", "pussy", "spread", "nude", "flushed", "eyes_closed_moan", "bedroom", "solo", "anime"], "nude", "auto",
        "completely nude, lying on back, on bed, arched back, spread legs, pink remote vibrator inserted in pussy, pussy juice, sweat, shiny skin, gripping bedsheets, closed eyes, parted lips, moaning, orgasm, blush, {room}"),
    ],
  },
  {
    id: "anime_wave_e",
    name: "Anime Wave E · Bondage, Anal/Rear-Play & Consensual Rough",
    badge: "Anime E",
    summary: "3 sets = 19 Danbooru shots/char (v9-bondage_restraint 6 · v9-anal_rear 6 · v9-rough_spanking 7 — Deto15/Futurabbit kink craft · 100% smiling consensual · White & BBC)",
    builtin: true,
    defaultTarget: "anime",
    defaultEngine: "anima",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-bondage_restraint (6 — Deto15 #1 bondage craft, 100% smiling consensual)
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "suggestive", "bondage_1_silk_shibari_lingerie", "countdown_lace", ["lingerie", "choker", "submissive_bliss", "eye_contact", "bedroom", "solo", "anime"], "lingerie", "auto",
        "shibari, red silk rope harness, bondage, bound wrists, {lingerie}, kneeling on bed, smiling, warm blush, eager bedroom eyes, looking at viewer, dramatic lighting, depth of field, {room}"),
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "suggestive", "bondage_2_velvet_collar_leash", "countdown_lace", ["choker", "lingerie", "kneeling", "submissive_bliss", "lip_bite", "eye_contact", "bedroom", "solo", "anime"], "lingerie", "auto",
        "black velvet collar, o-ring collar, leash, kneeling on bed, {lingerie}, holding own leash playfully, smiling, biting lower lip, blush, looking up at viewer, cowboy shot, depth of field, {room}"),
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "explicit", "bondage_3_satin_blindfold_nude", "explicit_solo_peak", ["nude", "breasts_bare", "pussy", "spread", "submissive_bliss", "lying_down", "bedroom", "solo", "anime"], "nude", "auto",
        "completely nude, lying on back, on bed, black satin blindfold, blindfolded, spread legs, bare breasts, wet pussy, soft anticipatory smile, parted lips, blush, warm bedside lamp, depth of field, {room}"),
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "explicit", "bondage_4_cuffed_headboard_nude", "explicit_solo_peak", ["nude", "breasts_bare", "pussy", "spread", "submissive_bliss", "lying_down", "eye_contact", "bedroom", "solo", "anime"], "nude", "auto",
        "completely nude, lying on back, on bed, arms up, plush velvet handcuffs cuffed to headboard, spread legs, bare breasts, pussy juice, smiling, biting lip, eager bedroom eyes, looking at viewer, blush, {room}"),
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "explicit", "bondage_5_wrists_pinned_white", "partner_pov_sex", ["pov", "missionary_pov", "partnered", "white_partner", "nude", "submissive_bliss", "eyes_closed_moan", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, missionary, completely nude, lying on back, wrists pinned overhead, fair-skinned male, pale penis, deep penetration, smiling, closed eyes, parted lips, moaning, blush, sweat, {room}"),
      mk("v9-bondage_restraint", "Consensual Bondage, Shibari & Blindfold", "premium", "explicit", "explicit", "bondage_6_wrists_pinned_bbc", "partner_pov_sex", ["pov", "missionary_pov", "partnered", "bbc", "nude", "submissive_bliss", "eyes_closed_moan", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, missionary, completely nude, lying on back, wrists pinned overhead, dark-skinned male, bbc, large penis, size difference, deep penetration, smiling, closed eyes, parted lips, moaning, blush, sweat, {room}"),
      // 2. v9-anal_rear (6 — ALL isRear: true)
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_1_jeweled_plug_tease", "boobs_ass_tease", ["ass", "ass_closeup", "doggy", "nude", "looking_back", "lip_bite", "solo", "bedroom", "anime"], "nude", "auto",
        "completely nude, on bed, all fours, from behind, arched back, ass focus, jeweled butt plug, ruby heart butt plug, dutch angle, looking back over shoulder, biting lip, seductive smile, blush, {room}", true),
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_2_spread_cheeks_solo", "boobs_ass_tease", ["ass", "ass_closeup", "spread", "doggy", "pussy", "nude", "looking_back", "solo", "bedroom", "anime"], "nude", "auto",
        "completely nude, on bed, face down ass up, from behind, spread ass, hands spreading own ass cheeks, anus, wet pussy, pussy juice, looking back over shoulder, inviting bedroom eyes, blush, {room}", true),
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_3_plug_lingerie_thong", "boobs_ass_tease", ["ass", "lingerie", "stockings", "panties_aside", "looking_back", "playful_tease", "solo", "bedroom", "anime"], "nude", "auto",
        "standing, from behind, ass focus, {lingerie}, thighhighs, skindentation, panties aside, jeweled butt plug, dutch angle, looking back over shoulder, teasing smirk, blush, {room}", true),
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_4_anal_pov_white", "partner_pov_sex", ["ass", "doggy", "pov", "partnered", "white_partner", "nude", "looking_back", "lip_bite", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, anal, anal penetration, doggystyle, all fours, from behind, arched back, completely nude, fair-skinned male, pale penis, hands gripping ass cheeks, looking back over shoulder, biting lip, sweat, blush, {room}", true),
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_5_anal_pov_bbc", "partner_pov_sex", ["ass", "doggy", "pov", "partnered", "bbc", "nude", "looking_back", "lip_bite", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, anal, anal penetration, doggystyle, all fours, from behind, arched back, completely nude, dark-skinned male, bbc, large penis, size difference, hands gripping ass cheeks, looking back over shoulder, biting lip, sweat, blush, {room}", true),
      mk("v9-anal_rear", "Anal, Jeweled Butt-Plug & Rear-Play", "premium", "explicit", "explicit", "anal_6_rear_cum_glaze", "boobs_ass_tease", ["ass", "ass_closeup", "cum_ass", "cum_finish", "doggy", "nude", "looking_back", "solo", "bedroom", "anime"], "nude", "auto",
        "completely nude, on bed, face down ass up, from side, rear three-quarter view, ass focus, cum on ass, cum on back, cumdrip, after sex, sweat, shiny skin, looking back over shoulder, soft satisfied smile, blush, {room}", true),
      // 3. v9-rough_spanking (7 — Futurabbit 277-collect prone pillow craft + spanking + hairpull · 100% consensual · White & BBC paired!)
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_1_spanking_invite", "boobs_ass_tease", ["ass", "bent_over", "doggy", "nude", "looking_back", "playful_tease", "solo", "bedroom", "anime"], "nude", "auto",
        "completely nude, bent over bed edge, from behind, arched back, ass focus, hand on own hip, dutch angle, looking back over shoulder, playful teasing grin, blush, {room}", true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_2_spank_lap_white", "partner_pov_sex", ["ass", "bent_over", "pov", "partnered", "white_partner", "nude", "looking_back", "playful_tease", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, playful spanking, over lap, bent over, completely nude, ass focus, fair-skinned male hand on ass, looking back at viewer, playful smile, biting lip, blush, {room}", true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_3_spank_lap_bbc", "partner_pov_sex", ["ass", "bent_over", "pov", "partnered", "bbc", "nude", "looking_back", "playful_tease", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, playful spanking, over lap, bent over, completely nude, ass focus, dark-skinned male hand on ass, looking back at viewer, playful smile, biting lip, blush, {room}", true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_4_hairpull_doggy_white", "partner_pov_sex", ["doggy", "ass", "pov", "partnered", "white_partner", "nude", "looking_back", "eyes_closed_moan", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, doggystyle, all fours, from behind, arched back, hair pull, fair-skinned male hand holding hair, pale penis, completely nude, head tilted back, smiling moan, closed eyes, sweat, blush, {room}", true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_5_hairpull_doggy_bbc", "partner_pov_sex", ["doggy", "ass", "pov", "partnered", "bbc", "nude", "looking_back", "eyes_closed_moan", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, vaginal, doggystyle, all fours, from behind, arched back, hair pull, dark-skinned male hand holding hair, bbc, large penis, size difference, completely nude, head tilted back, smiling moan, closed eyes, sweat, blush, {room}", true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_6_prone_pin_white", "partner_pov_sex", ["doggy", "ass", "pov", "partnered", "white_partner", "nude", "eyes_closed_moan", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, viewed from side, side profile, depth of field, on bed, prone bone, face down ass up, face in pillow, motion blur, vaginal, fair-skinned male, pale penis, wrists pinned on mattress, completely nude, sweat, shiny skin, blissful moan, blush, {room}", true),
      mk("v9-rough_spanking", "Consensual Rough, Spanking & Hair-Pull POV", "premium", "explicit", "explicit", "rough_7_prone_pin_bbc", "partner_pov_sex", ["doggy", "ass", "pov", "partnered", "bbc", "nude", "eyes_closed_moan", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, viewed from side, side profile, depth of field, on bed, prone bone, face down ass up, face in pillow, motion blur, vaginal, dark-skinned male, bbc, large penis, size difference, wrists pinned on mattress, completely nude, sweat, shiny skin, blissful moan, blush, {room}", true),
    ],
  },
  {
    id: "anime_wave_f",
    name: "Anime Wave F · Uniforms/Latex, Pegging Switch & Sloppy Oral",
    badge: "Anime F",
    summary: "2 sets = 14 Danbooru shots/char (v9-cosplay_strip 8 · v9-femdom_oral 6 — Reverse Bunny/Cow Bikini/Maid/Nurse/Latex + Strap-On POV & Sloppy Spit Oral)",
    builtin: true,
    defaultTarget: "anime",
    defaultEngine: "anima",
    globalPrefix: "",
    globalSuffix: "",
    shots: [
      // 1. v9-cosplay_strip (8 — straight from civitai.red anima_anime #12, #13, #19, #33, #52, #54!)
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "suggestive", "cosplay_1_maid_unzipped", "cosplay_unzipped", ["cosplay", "cleavage", "choker", "stockings", "skirt", "playful_tease", "bedroom", "solo", "anime"], "lingerie", "auto",
        "maid outfit, maid apron, unbuttoned bodice, deep cleavage, black lace choker, black thighhighs, skindentation, dutch angle, cowboy shot, teasing smile, blush, looking at viewer, {room}"),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "suggestive", "cosplay_2_nurse_open_uniform", "cosplay_unzipped", ["cosplay", "cleavage", "stockings", "skirt", "lip_bite", "eye_contact", "bedroom", "solo", "anime"], "lingerie", "auto",
        "white nurse uniform, nurse cap, open clothes, unzipped dress, deep cleavage, white thighhighs, garter straps, skindentation, cowboy shot, biting lower lip, blush, looking at viewer, {room}"),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "suggestive", "cosplay_3_bunny_suit_stockings", "cosplay_unzipped", ["cosplay", "lingerie", "stockings", "heels", "choker", "cleavage", "dominant_pose", "solo", "anime"], "lingerie", "auto",
        "black reverse bunnysuit, playboy bunny, bunny ears headband, collar, bow tie, fishnet thighhighs, skindentation, high heels, cowboy shot, from below, dutch angle, smug, looking down at viewer, {room}"),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "suggestive", "cosplay_4_glossy_latex_bodysuit", "cosplay_unzipped", ["cosplay", "lingerie", "cleavage", "choker", "heels", "dominant_pose", "smug_dominant", "solo", "anime"], "lingerie", "auto",
        "glossy black latex bodysuit, shiny latex, front zipper pulled down, deep cleavage, collar choker, high heels, rim lighting, dramatic lighting, cowboy shot, dutch angle, smug dominant smirk, looking at viewer, {room}"),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "suggestive", "cosplay_5_cow_bikini_collar", "cosplay_unzipped", ["cosplay", "bikini", "choker", "cleavage", "stockings", "playful_tease", "bedroom", "solo", "anime"], "lingerie", "auto",
        "cow print bikini, micro bikini, cow ears, collar, bell, white thighhighs, skindentation, shiny oiled skin, cowboy shot, dutch angle, playful grin, blush, looking at viewer, {room}"),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "explicit", "cosplay_6_accessories_only_topless", "cosplay_accessories_only", ["cosplay", "topless", "breasts_bare", "choker", "stockings", "lip_bite", "bedroom", "solo", "anime"], "nude", "auto",
        "kneeling on bed, topless, bare breasts, wearing only black choker, bunny ears headband, black thighhighs, skindentation, biting lower lip, seductive bedroom eyes, blush, looking at viewer, {room}"),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "explicit", "cosplay_7_latex_unzipped_rear", "cosplay_accessories_only", ["cosplay", "ass", "breasts_bare", "choker", "stockings", "looking_back", "solo", "bedroom", "anime"], "nude", "auto",
        "from behind, standing, glossy black latex bodysuit pulled down to thighs, bare back, ass focus, black thighhighs, skindentation, black choker, dutch angle, looking back over shoulder, smug smirk, blush, {room}", true),
      mk("v9-cosplay_strip", "Cosplay Uniforms, Bunny, Glossy Latex & Strip Finale", "premium", "explicit", "explicit", "cosplay_8_explicit_finale", "cosplay_explicit_finale", ["cosplay", "nude", "pussy", "breasts_bare", "spread", "choker", "stockings", "bedroom", "solo", "anime"], "cosplay_kink", "auto",
        "{costume_kink}, black choker, thighhighs, skindentation, on bed, spread legs, bare breasts, wet pussy, pussy juice, bedroom eyes, blush, looking at viewer, {room}"),
      // 2. v9-femdom_oral (6 — Pegging / Strap-On Switch + Messy Sloppy Spit / Drool Oral Close-Ups White & BBC)
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "strapon_1_harness_low_angle", "findom_smug_heels", ["dominant_pose", "smug_dominant", "heels", "stockings", "choker", "dildo", "pov", "solo", "bedroom", "anime"], "nude", "auto",
        "from below, low angle, dutch angle, femdom, dominatrix, black leather corset, collar choker, black thighhighs, stiletto boots, strap-on, black dildo harness, hand on dildo, smug gesugao smirk, looking down at viewer, dramatic lighting, {room}"),
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "strapon_2_kneeling_beckon", "findom_smug_heels", ["dominant_pose", "smug_dominant", "dildo", "lingerie", "choker", "pov", "eye_contact", "solo", "bedroom", "anime"], "nude", "auto",
        "pov, sitting on bed edge, topless, bare breasts, collar choker, thighhighs, strap-on, glistening dildo harness, beckoning finger, smug dominant gaze, bedroom eyes, looking at viewer, blush, {room}"),
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "spit_1_drool_tongue_closeup", "pov_oral_finish", ["tongue_out", "facial_target", "pov", "oral_pov", "nude", "submissive_bliss", "eye_contact", "solo", "bedroom", "anime"], "nude", "auto",
        "close-up, pov, from above, dutch angle, kneeling, completely nude, oral invitation, open mouth, tongue out, heavy drooling, thick saliva trail, spit on lips and chin, watery eyes, looking up at viewer, blush, {room}"),
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "spit_2_sloppy_fingers_drool", "pov_oral_finish", ["tongue_out", "pov", "oral_pov", "nude", "breasts_bare", "submissive_bliss", "solo", "bedroom", "anime"], "nude", "auto",
        "close-up, pov, kneeling, completely nude, bare breasts, fingers pulling lower lip open, tongue out, messy saliva trail, drool dripping onto breasts, heavy-lidded needy eyes, looking up at viewer, blush, {room}"),
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "spit_3_sloppy_oral_white", "partner_pov_oral", ["oral_pov", "deepthroat", "pov", "partnered", "white_partner", "nude", "submissive_bliss", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, close-up, sloppy fellatio, deepthroat, kneeling, completely nude, fair-skinned male, pale penis, excessive saliva, thick saliva trail, drooling on breasts, watery eyes, looking up at viewer, blush, {room}"),
      mk("v9-femdom_oral", "Pegging Strap-On Switch & Sloppy Spit Oral", "premium", "explicit", "explicit", "spit_4_sloppy_oral_bbc", "partner_pov_oral", ["oral_pov", "deepthroat", "pov", "partnered", "bbc", "nude", "submissive_bliss", "bedroom", "anime"], "nude", "auto",
        "1boy, hetero, pov, close-up, sloppy fellatio, deepthroat, kneeling, completely nude, dark-skinned male, bbc, large penis, size difference, excessive saliva, thick saliva trail, drooling on breasts, watery eyes, looking up at viewer, blush, {room}"),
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
    const head = globalPrefix.trim() || "masterpiece, best quality, very aesthetic, absurdres, score_9, score_8";
    return {
      dna,
      unet: ckMap[animeCheckpoint] || "Anima 2B",
      refCutout: engine === "noob" ? "Direct Front Ref (IP-Adapter · 0 cutouts)" : "Zero Cutouts (Tag-DNA + LoRA · 0s)",
      loras: charLoras.length ? charLoras : ["Clean Checkpoint Stack (no extra LoRA)"],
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
