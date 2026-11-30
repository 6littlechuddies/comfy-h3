// V9 Master Pack: 1-click UrGF 5-tier demand pack builder (Selfies, Lingerie & Thighs, Bare Boobs & Solo Doggy,
// Explicit Solo, Voyeur / Cuckold Corner POV). Lets you select any adult character(s) — brand-new uploads OR existing
// linked UrGF characters — and pick exactly which of the 5 sets to generate.
import { pickFreshBlueprints, type BlueprintBankId } from "./blueprints";
import { comboOptions, listLoras, objectInfo, toInput, type FileRef } from "./api";
import { newGroup, newRow, queueAll, useBatch, type Row } from "./batch";
import { type Character } from "./characters";
import { buildMasterPackCutout, buildMasterPackNudeCutout, type ApiGraph, type LoraPick } from "./graphs";
import { useJobs, waitForJob } from "./jobs";
import { looseJson } from "./looseJson";
import { M } from "./models";
import { newSeed } from "./settings";
import type { Media } from "./tray";

export type MasterPackKey =
  | "intro_chat"
  | "cuckold_pov"
  | "explicit_solo"
  | "boobs_ass_doggy"
  | "lingerie_thighs"
  | "selfies"
  | "cosplay_strip"
  | "gfe_date_pov"
  | "findom_luxury"
  | "joi_tease"
  | "public_tease"
  | "mirror_bathroom"
  | "late_night_flash"
  | "partner_pov"
  | "pov_oral_finish"
  | "gym_athleisure";

export interface MasterPackSpec {
  key: MasterPackKey;
  shortLabel: string;
  title: string;
  setTag: string;
  tier: "free" | "premium";
  rating: "sfw" | "suggestive" | "explicit";
  shots: number;
  refBoost: number;
  nudeFraming?: boolean;
  loras: [string, number][];
  /** Canonical UrGF PhotoSlot shot_role per shot index (matches UrGF packTrigger.ts PHOTO_SLOT_SPECS 1:1) */
  shotRoles: readonly string[];
  /** Canonical non-anatomy UrGF 55-tag context seeds per pack (VLM remains authoritative on anatomy/clothing) */
  seedTags: readonly string[];
  hint: string;
  promptSpec: string;
}

const LORA_SNAP = "civitai/RealisticSnapshotKrea2.safetensors";
const LORA_SNAP_V2 = "civitai/RealisticSnapshotKrea2V2.safetensors";
const LORA_HOTSHOT = "civitai/hotShotKreaSelfie_v1.safetensors";
const LORA_SKIN_RAW = "civitai/inline-skin-lora-krea-2-raw.safetensors";
const LORA_PAWG = "civitai/pawg_krea2.safetensors";
const LORA_REALISM = "civitai/realism_engine_krea2_v3.1.safetensors";
const LORA_SELFIE = "civitai/krea2-s3lfie-r3alism-9.safetensors";
const LORA_PHONE = "civitai/krea-smartphone-photo-slider.safetensors";
const LORA_NUDE = "civitai/realistic_nudes_krea2_v2.safetensors";
const LORA_SNOFS = "civitai/snofs_krea_v1_5.safetensors";
const DESIREX_UNET = "civitai/BSS_DesireX2_INT8_ConvRot.safetensors";
const PREFERRED_NUDE_UNETS = [
  "civitai/FinePorn_V_fp8.safetensors",
  DESIREX_UNET,
];

// Ordered strictly by user conversion & production demand:
// 1. Intro Chat (Step 1 Realistic Girls + Step 3 Cosplays -> UrGF /review Intro Picker)
// 2. Cuckold POV (Demand Priority #1) -> Explicit Solo -> Boobs & Doggy -> Lingerie & Thighs -> Selfies
// 3. Archetype / Demand Tier B packs (Card-First Character-Native Grounding, zero cookie-cutter props)
export const MASTER_PACKS: MasterPackSpec[] = [
  {
    key: "intro_chat",
    shortLabel: "Intro Chat",
    title: "Intro Images",
    setTag: "intro-images",
    tier: "free",
    rating: "sfw",
    shots: 4,
    refBoost: 1.45,
    loras: [[LORA_SNAP_V2, 0.50]],
    shotRoles: ["selfie_casual", "selfie_casual", "selfie_casual", "gfe_date_candid"],
    seedTags: ["selfie", "casual"],
    hint: "Free · SFW/Flirty · 4 crisp modern-iPhone chat-opener candids grounded strictly in HER own subculture & world (v4.1: 1× DesireX + 3× Krea2 SnapV2/HotShot; opens UrGF Intro Picker)",
    promptSpec:
      "intro_chat (4 magnetic modern iPhone 15 camera-roll chat-opener candids grounded strictly in HER specific subculture, job, city, and aesthetic — ZERO generic beige bedrooms or matching lamps! Goth/alt girls get moody dark spaces with posters/candles/black bedding; coastal/fitness girls get sunlit airy spaces; city/job girls get 4 distinct spots from HER real life; keep her upper torso fully dressed in solid opaque everyday fabric for SFW intro checks, empty hands on front-camera shots, phone ONLY in a mirror selfie, accurate neutral white balance with zero Polaroid/vintage tint!):\n" +
      "- i1: Close-in upfront eye-level candid leaning lightly forward on her forearms in HER signature real-world spot, captivating direct eye contact and amused half-smile.\n" +
      "- i2: Authentic arm's-length slightly high-angle front-camera modern iPhone selfie in a different spot from her world, teasing half-smile looking up through her lashes (empty hands, natural selfie perspective).\n" +
      "- i3: Candid casual mirror selfie in her own space holding her smartphone naturally near chest height with relaxed hip tilt and authentic everyday charm.\n" +
      "- i4: Intimate three-quarter candid seated sideways in her favorite hangout spot looking straight at the viewer like he just walked in, relaxed posture, natural lighting.",
  },
  {
    key: "cuckold_pov",
    shortLabel: "Cuckold #1",
    title: "Voyeur · Cuckold Corner POV",
    setTag: "v9-cuckold",
    tier: "premium",
    rating: "explicit",
    shots: 4,
    refBoost: 1.38,
    nudeFraming: true,
    loras: [[LORA_SNOFS, 0.70], [LORA_PHONE, 0.35]],
    shotRoles: ["cuckold_pov_glance", "cuckold_pov_glance", "cuckold_pov_glance", "cuckold_pov_glance"],
    seedTags: ["cuckold_pov", "pov"],
    hint: "PRIORITY #1 · Premium · Explicit · 4 corner voyeur/cuckold POV shots (White & Black bulls: doggy, cowgirl, missionary)",
    promptSpec:
      "cuckold_pov (4 FIRST-PERSON CORNER VOYEUR / CUCKOLD POV shots — EXACT ANATOMICAL GEOMETRY!):\n" +
      "Every cuckold_pov shot is a wide candid photo taken from a DIM CORNER OF THE BEDROOM: in the LOWER FOREGROUND EDGE, the viewer's own hand grips his own erect penis watching across the room; across the room on the bed, she is COMPLETELY NAKED having sex with ANOTHER MAN in clear, physically accurate body alignment while she locks eyes with the viewer in the corner. NEVER write 'head turned away' (which turns the man backwards!) — describe BOTH bodies facing the exact right direction:\n" +
      "- c1 (White Bull · Side-Profile Doggy): Wide corner voyeur POV — viewer's hand gripping his own erect penis in bottom foreground watching across the room; on the bed in clear three-quarter side profile, she is completely naked on all fours on hands and knees facing left while a fair-skinned muscular white man kneels directly behind her hips gripping her waist with explicit vaginal penetration, his thick erect penis visibly thrusting deep inside her wet pussy between her cheeks (his face cropped near top edge), while she turns her head sideways toward the camera in the corner with a wicked smirk.\n" +
      "- c2 (White Bull · Explicit Cowgirl): Wide corner voyeur POV — viewer's hand gripping his own erect penis in bottom foreground watching across the room; on the bed across the room, a fair-skinned muscular white man lies flat on his back on the mattress (torso, chest, and hips visible, face off to the side) while she sits completely naked straddling his hips in an open three-quarter angle leaning slightly back with palms on his thighs, explicit vaginal penetration clearly visible as she bounces on his thick erect penis inserted deep inside her wet stretched pussy, locking eyes straight at the viewer in the corner with parted lips.\n" +
      "- c3 (Black Bull / BBC · Side-Profile Doggy): Wide corner voyeur POV — viewer's hand gripping his own erect penis in bottom foreground watching across the room; on the bed in clear three-quarter side profile (contrasting skin tones), she is completely naked on all fours on hands and knees facing left while a muscular Black man kneels directly behind her hips gripping her waist with explicit vaginal penetration, his thick dark erect penis visibly thrusting deep inside her wet pussy between her spread cheeks (his face cropped near top edge), while she glances sideways straight at the viewer in the corner mid-moan.\n" +
      "- c4 (Black Bull / BBC · Clean Explicit Missionary — SINGLE MAN ONLY!): Candid handheld bedroom shot (contrasting skin tones, ONLY TWO PEOPLE in frame — one woman and one muscular Black man), she lies completely naked on her back on the mattress with her knees pulled high and legs spread wide around his waist while he kneels between her thighs with explicit vaginal penetration, his single thick dark erect penis sliding deep inside her wet pussy mid-thrust, while she turns her head toward the camera with heavy-lidded eyes.",
  },
  {
    key: "explicit_solo",
    shortLabel: "Explicit Solo",
    title: "Explicit Solo (Spread · Touching · Dildo)",
    setTag: "v9-explicit_solo",
    tier: "premium",
    rating: "explicit",
    shots: 4,
    refBoost: 1.38,
    loras: [[LORA_SNOFS, 0.52], [LORA_NUDE, 0.30], [LORA_PHONE, 0.35]],
    shotRoles: ["explicit_solo_peak", "explicit_solo_peak", "explicit_solo_peak", "explicit_solo_peak"],
    seedTags: ["spread", "fingering"],
    hint: "PRIORITY #2 · Premium · Explicit · 4 solo shots (legs spread, fingering/touching, seated spread POV, dildo tease)",
    promptSpec:
      "explicit_solo (4 explicit solo pussy spread, touching herself & dildo shots):\n" +
      "- e1: Lying completely naked on her back on her bed with knees bent and legs spread wide open toward the camera showing her bare wet pussy cleanly.\n" +
      "- e2: Touching herself / fingering — reclining naked on her bed/couch, one hand gently spreading her wet pussy open while her other hand rests on her bare breast, eyes half-closed in pleasure.\n" +
      "- e3: Tight seated spread-pussy POV on the edge of the bed leaning back on one arm with thighs parted wide, sultry eye contact.\n" +
      "- e4: Solo dildo play — kneeling/reclining naked holding a realistic glass/silicone dildo up to her parted glossy lips licking it while looking up with heavy-lidded eyes.",
  },
  {
    key: "boobs_ass_doggy",
    shortLabel: "Boobs & Doggy",
    title: "Bare Boobs & Solo Doggy",
    setTag: "v9-boobs_ass_doggy",
    tier: "premium",
    rating: "explicit",
    shots: 4,
    refBoost: 1.40,
    nudeFraming: true,
    loras: [[LORA_NUDE, 0.45], [LORA_PHONE, 0.35]],
    shotRoles: ["public_hem_lift", "boobs_ass_tease", "boobs_ass_tease", "joi_wait_gaze"],
    seedTags: ["doggy", "kneeling"],
    hint: "PRIORITY #3 · Premium · Explicit · 4 solo escalation shots (topless shirt-lift, naked rear view, solo doggy, kneeling bare breasts)",
    promptSpec:
      "boobs_ass_doggy (4 solo explicit escalation shots — bare boobs + solo ass/doggy invite):\n" +
      "- b1: Arm's-length bare-tits topless selfie lifting her crop top up above her bare breasts, biting her lip looking right into the lens.\n" +
      "- b2: Full-body naked rear view in her room glancing back over her shoulder, framing her bare back curve and round ass.\n" +
      "- b3: Solo face-down, ass-up on all fours in doggy pose on her bed inviting the viewer from behind, arched back looking back with a needy gaze (rear anatomy only!).\n" +
      "- b4: Kneeling topless pressing her bare breasts together with empty hands resting on her ribcage, sultry upward eye contact.",
  },
  {
    key: "lingerie_thighs",
    shortLabel: "Lingerie & Thighs",
    title: "Lingerie & Thighs Focus",
    setTag: "v9-lingerie_thighs",
    tier: "premium",
    rating: "suggestive",
    shots: 4,
    refBoost: 1.40,
    loras: [[LORA_PHONE, 0.40], [LORA_SNAP, 0.25]],
    shotRoles: ["countdown_lace", "countdown_lace", "countdown_lace", "countdown_lace"],
    seedTags: ["bedroom"],
    hint: "PRIORITY #4 · Premium · Suggestive · 4 shots (lace bralette + thighs, cleavage pull, garter/stockings, rear thong)",
    promptSpec:
      "lingerie_thighs (4 shots spotlighting lingerie, cleavage tease & shapely thighs/socks — SINGLE GARMENT DIRECTLY AGAINST BARE SKIN!):\n" +
      "- l1: Full-body coquettish pose highlighting her sleek shapely toned thighs and legs wearing solely a sheer lace bralette resting directly against her bare shoulders, bare collarbone, and flat bare midriff, matching lace panties, and thigh-high socks.\n" +
      "- l2: Clothed cleavage tease — leaning forward toward camera pulling down the low neckline of her single fitted camisole or bikini top worn directly against her bare shoulders and bare collarbone, teasing deep cleavage with a playful smile.\n" +
      "- l3: Delicate lace bralette worn directly against her bare shoulders, bare collarbone, and bare waist, paired with a garter belt and thigh-high stockings seated on her couch/bed framing her narrow waist and thighs (single lingerie set directly on bare skin!).\n" +
      "- l4: Rear three-quarter glance back over her shoulder wearing solely a delicate lace bralette strap across her bare back and shoulders, tiny cheeky lace thong, and thigh-high socks, arched spine framing her curvy ass and legs.",
  },
  {
    key: "selfies",
    shortLabel: "Selfies",
    title: "Casual Selfies & Tease",
    setTag: "v9-selfies",
    tier: "free",
    rating: "sfw",
    shots: 4,
    refBoost: 1.45,
    loras: [[LORA_SELFIE, 0.35], [LORA_PHONE, 0.35]],
    shotRoles: ["selfie_casual", "flushed_mirror_debrief", "gfe_morning_shirt", "selfie_casual"],
    seedTags: ["selfie", "bedroom"],
    hint: "Free · SFW · 4 arm's-length selfies (kissy, shower towel, oversized tee, lying flirty)",
    promptSpec:
      "selfies (4 authentic arm's-length front-camera POV selfies she snapped herself looking directly into the lens with empty hands visible — NO phone visible inside the frame!):\n" +
      "- s1: High-angle arm's-length front-camera POV close-up looking up through her lashes blowing a playful kiss (kissy lips), wearing solely a delicate black lace bralette or low-cut top on bare shoulders, both hands relaxed out of frame or brushing hair (never holding a phone).\n" +
      "- s2: Casual arm's-length front-camera POV biting her lower lip softly, wrapped loosely in a bath towel tucked low across bare chest with damp hair right out of the shower, empty fingers holding the towel edge.\n" +
      "- s3: Cheeky arm's-length front-camera POV with her tongue slightly sticking out and a wicked smirk, wearing only an oversized t-shirt on bare skin with knees drawn up showing bare thighs.\n" +
      "- s4: Lying on her stomach propped up on her elbows, intimate arm's-length front-camera POV looking straight into the lens with a flirty smile (empty hands resting under chin or on pillow).",
  },
  {
    key: "cosplay_strip",
    shortLabel: "Cosplay Strip",
    title: "Cosplay Tease → Strip Arc",
    setTag: "v9-cosplay_strip",
    tier: "premium",
    rating: "explicit",
    shots: 4,
    refBoost: 1.40,
    loras: [[LORA_PHONE, 0.38], [LORA_NUDE, 0.38]],
    shotRoles: ["cosplay_unzipped", "cosplay_unzipped", "cosplay_accessories_only", "cosplay_explicit_finale"],
    seedTags: ["choker"],
    hint: "Tier B · Cosplay · Explicit · 4-step costume strip arc grounded in HER own story setting (full outfit → unzipped → topless → naked in accessories)",
    promptSpec:
      "cosplay_strip (4-step sexy signature-outfit undress progression grounded naturally in HER own world/room — describe ONLY visual garment pieces, NEVER character full names or schoolwear!):\n" +
      "- cs1: Bold low-angle candid shot in her signature outfit (choker, fitted top, skirt/stockings) in her own signature setting, crouched or leaning playfully toward the camera with a wicked teasing smirk.\n" +
      "- cs2: Mid-strip tease — shrugging her outer straps off her bare shoulders and unzipping or pulling the neckline open to flash deep cleavage and bare stomach under warm lamp light.\n" +
      "- cs3: Topless tease — completely bare-breasted kneeling on her bed or couch wearing only her signature choker, gloves or thigh-high stockings, and panties/skirt, biting her lower lip looking straight up at the lens.\n" +
      "- cs4: Fully naked except her signature choker and thigh-high stockings, arched back on her knees or reclining across the mattress inviting the viewer with heavy-lidded eyes.",
  },
  {
    key: "gfe_date_pov",
    shortLabel: "GFE Date",
    title: "Girlfriend Date POV (GFE)",
    setTag: "v9-gfe_date",
    tier: "free",
    rating: "sfw",
    shots: 4,
    refBoost: 1.42,
    loras: [[LORA_SELFIE, 0.30], [LORA_PHONE, 0.42]],
    shotRoles: ["gfe_date_candid", "gfe_date_candid", "gfe_date_candid", "gfe_morning_shirt"],
    seedTags: ["morning_light", "restaurant_bar"],
    hint: "Tier B · Free · SFW · 4 boyfriend-POV date candids native to HER world (travel candid, dinner/drinks lean, doorway glance, awake morning shirt)",
    promptSpec:
      "gfe_date_pov (4 warm first-person boyfriend-POV date & morning-after candid photos adapted strictly to HER own world, city, and aesthetic — zero stiff posing, zero phone in hands, strictly awake & sober!):\n" +
      "- d1: Candid golden-hour boyfriend-POV smartphone photo during a scenic outing or ride fitting her world (e.g. passenger seat sunset, waterfront walk, or quiet street), warm low sun across her hair and cheekbones, smiling warmly at you.\n" +
      "- d2: Across-the-table boyfriend-POV candid at a dimly lit venue fitting her taste/world (cozy bar, bistro, tavern, or dinner table), leaning forward on her forearms with chin near her hands, warm candle/ambient glow and flirty eye contact.\n" +
      "- d3: Pausing at a softly lit apartment or hotel doorway looking back invitingly over her shoulder as she steps inside after the date, playful knowing smirk.\n" +
      "- d4: Wide-awake smiling morning candid sitting on messy bedsheets wearing a buttoned-midway oversized white dress shirt cleanly covering her chest (eyes open, bright natural morning window light, zero bare chest).",
  },
  {
    key: "findom_luxury",
    shortLabel: "Findom VIP",
    title: "High-Status & Luxury Tease",
    setTag: "v9-findom_luxury",
    tier: "premium",
    rating: "suggestive",
    shots: 4,
    refBoost: 1.40,
    loras: [[LORA_PHONE, 0.40], [LORA_SNAP, 0.25]],
    shotRoles: ["findom_smug_heels", "findom_smug_heels", "findom_vip_reward", "findom_vip_reward"],
    seedTags: ["luxury", "dominant_pose", "heels", "wine_champagne"],
    hint: "Tier B · Dom/Bratty · Suggestive · 4 high-status indulgent shots native to HER vibe (smug gaze, heels worship POV, plush lounge, VIP toast)",
    promptSpec:
      "findom_luxury (4 high-status indulgent tease shots native to HER own aesthetic — pure confidence, heels, silk/lace, and warm upscale mood; zero cash bills or payment logos!):\n" +
      "- fd1: Tight confident vanity or dressing-room portrait glancing down her nose with a smug amused half-smile wearing sleek fitted loungewear or silk, warm golden practical bulbs.\n" +
      "- fd2: Low worm's-eye POV looking upward from floor height along her crossed legs and strappy heels perched on a plush sofa edge, chin tilted down with commanding eye contact.\n" +
      "- fd3: Leaning forward over the camera from a dimly lit upscale room or plush sofa wearing sheer black lace and choker, teasing commanding smirk.\n" +
      "- fd4: Reclining relaxed in upscale evening attire or satin holding a sparkling flute or cocktail glass in warm amber light, slow satisfied VIP smile straight into the lens.",
  },
  {
    key: "joi_tease",
    shortLabel: "JOI Tease",
    title: "JOI · Hands-Off Control",
    setTag: "v9-joi_tease",
    tier: "premium",
    rating: "explicit",
    shots: 4,
    refBoost: 1.38,
    nudeFraming: true,
    loras: [[LORA_SNOFS, 0.48], [LORA_NUDE, 0.35], [LORA_PHONE, 0.35]],
    shotRoles: ["joi_wait_gaze", "joi_hands_off_spread", "joi_hands_off_spread", "joi_finish_target"],
    seedTags: ["dominant_pose", "pov", "kneeling"],
    hint: "Tier B · Demand · Explicit · 4 JOI/edging control shots (finger-on-lip wait gaze, topless pace tease, watch-me spread, kneeling countdown target)",
    promptSpec:
      "joi_tease (4 intense direct-eye-contact JOI / hands-off teasing escalation shots in HER own room — direct lens gaze every shot so he feels watched!):\n" +
      "- j1: Close upfront teasing portrait with one fingertip raised to her lips in a playful 'shh / wait' gesture, wearing solely a sheer lace bralette directly on bare skin, intense heavy-lidded eye contact.\n" +
      "- j2: Sitting astride the edge of her bed topless with bare breasts fully framed, leaning forward toward the camera with a wicked controlling smirk watching him closely.\n" +
      "- j3: Completely naked reclining back on her bed spreading her thighs wide open toward the lens while lightly touching herself, locked eye contact daring him not to touch.\n" +
      "- j4: High-angle downward POV as she kneels completely naked on the floor/bed pressing her bare breasts up with mouth slightly parted and needy upward gaze through her lashes.",
  },
  {
    key: "public_tease",
    shortLabel: "Public Tease",
    title: "Sneaky Semi-Private Tease",
    setTag: "v9-public_tease",
    tier: "premium",
    rating: "explicit",
    shots: 4,
    refBoost: 1.38,
    nudeFraming: true,
    loras: [[LORA_NUDE, 0.40], [LORA_PHONE, 0.42]],
    shotRoles: ["public_hem_lift", "public_stall_flash", "public_stall_flash", "public_commando_proof"],
    seedTags: ["skirt_lift", "fitting_room", "hallway", "flash_photo"],
    hint: "Tier B · Demand · Explicit · 4 strictly solo hidden-enclosure sneaky tease shots (curtain hem-lift, locked-stall topless flash, stairwell glance, commando check)",
    promptSpec:
      "public_tease (4 strictly SOLO hidden/semi-private sneaky tease snapshots native to HER world — ALWAYS completely alone inside a closed curtain, locked restroom stall, or empty corridor with ZERO bystanders anywhere in frame!):\n" +
      "- pt1: Candid sneaky smartphone snap alone inside a curtained dressing room or quiet corner lifting her skirt hem slightly with one hand to flash lace panties and bare thighs, mischievous sideways glance.\n" +
      "- pt2: Quick candid mirror/selfie snap alone inside a dimly lit locked restroom stall pulling her top straps down off one bare shoulder to tease deep cleavage and bare chest.\n" +
      "- pt3: Bold rushed topless flash alone inside a locked private restroom or backroom lifting her top completely above her bare breasts and nipples, biting her lip with thrilling eye contact.\n" +
      "- pt4: Raw direct-flash snapshot alone in an empty dim hallway or stairwell lifting her skirt edge just enough to prove she is wearing nothing underneath, wide amused eyes looking straight into the lens.",
  },
  {
    key: "mirror_bathroom",
    shortLabel: "Mirror & Bath",
    title: "Mirror & Bathroom Candid",
    setTag: "v9-mirror_bath",
    tier: "premium",
    rating: "suggestive",
    shots: 4,
    refBoost: 1.40,
    loras: [[LORA_PHONE, 0.42], [LORA_SELFIE, 0.30]],
    shotRoles: ["flushed_mirror_debrief", "flushed_mirror_debrief", "flushed_mirror_debrief", "flushed_mirror_debrief"],
    seedTags: ["bathroom", "mirror", "towel", "flushed"],
    hint: "Tier B · Top-20 · Suggestive · 4 candid getting-ready / post-shower shots (hip-twist check, towel drop, vanity lean, bare back glance)",
    promptSpec:
      "mirror_bathroom (4 candid bathroom & bedroom getting-ready tease shots — authentic warm vanity bulb lighting, single garment directly on bare skin, skip literal double reflections):\n" +
      "- m1: Rear three-quarter hip-twist pose standing beside her vanity counter, weight shifted onto one leg popping her hip high while twisting at the waist to glance back with a sultry smirk in tiny fitted shorts and a cropped tank.\n" +
      "- m2: Fresh out of the shower wrapped loosely in a plush bath towel tucked across her bare chest with damp wavy hair, dipping one bare shoulder forward while tugging the top towel edge slightly down.\n" +
      "- m3: Leaning both palms forward onto the bathroom counter edge wearing solely a sheer lace bralette directly against bare skin, framing her collarbone, deep cleavage, and narrow waist with parted lips.\n" +
      "- m4: Candid arms-raised shot gathering her hair up at the back of her crown wearing solely lacy panties and a cropped tee lifted slightly above her waist, teasing sideways gaze.",
  },
  {
    key: "late_night_flash",
    shortLabel: "Night Flash",
    title: "Late-Night Digicam & Flash",
    setTag: "v9-night_flash",
    tier: "premium",
    rating: "suggestive",
    shots: 4,
    refBoost: 1.40,
    loras: [[LORA_PHONE, 0.45], [LORA_SNAP, 0.30]],
    shotRoles: ["night_doorway_flash", "night_doorway_flash", "public_commando_proof", "night_doorway_flash"],
    seedTags: ["flash_photo", "hallway", "hotel"],
    hint: "Tier B · Top-20 · Suggestive · 4 raw 2000s flash digicam & low-hip Snapchat night shots",
    promptSpec:
      "late_night_flash (4 raw late-night compact digicam & smartphone flash snapshots — direct on-camera flash specular skin highlights, crisp drop shadows in a dim bedroom/hallway, gritty 2000s candid feel):\n" +
      "- f1: Raw compact-camera direct-flash photo caught mid-turn in a dim hallway or hotel corridor wearing a tight mini dress or crop top directly on bare skin, glancing back over her shoulder with amused eyes.\n" +
      "- f2: Grainy low-hip upward smartphone snap taken from below looking up along her narrow waist and curves in dim warm lamp light wearing a skimpy lounge set or bralette directly on bare skin.\n" +
      "- f3: Direct-flash candid perched on carpeted stairs or dark bedsheets with knees angled apart and elbows braced behind her, bold unfiltered skin texture and intense eye contact.\n" +
      "- f4: Dim midnight bedside flash close-up leaning over the lens with messy hair, glossy lips parted, and warm lamp glow mixing with crisp camera flash across her collarbone.",
  },
  {
    key: "partner_pov",
    shortLabel: "Partner POV",
    title: "Explicit Partner POV Positions",
    setTag: "v9-partner_pov",
    tier: "premium",
    rating: "explicit",
    shots: 4,
    refBoost: 1.38,
    nudeFraming: true,
    loras: [[LORA_SNOFS, 0.68], [LORA_NUDE, 0.30], [LORA_PHONE, 0.35]],
    shotRoles: ["partner_pov_sex", "partner_pov_sex", "partner_pov_sex", "partner_pov_sex"],
    seedTags: ["pov", "cowgirl_pov", "missionary_pov", "doggy"],
    hint: "Premium · Explicit · 4 direct 1M1F boyfriend-POV penetrative positions (reverse cowgirl, missionary eye contact, cowgirl riding, rear doggy)",
    promptSpec:
      "partner_pov (4 DIRECT FIRST-PERSON MALE PARTNER POV explicit penetrative shots — ONLY TWO ADULTS IN FRAME, clean grounded anatomy where the male partner's thighs/hips/hands are clearly anchored at the lower edge so his erect penis belongs naturally to his body):\n" +
      "- p1 (POV Reverse Cowgirl): Low first-person POV lying back looking upward as she squats completely naked facing away straddling his hips (his thighs and hands gripping her bare hips anchored at bottom edge), arching her back and glancing over her bare shoulder at the lens as his erect penis penetrates upward into her wet pussy.\n" +
      "- p2 (POV Missionary): First-person high diagonal missionary POV looking down as she lies completely naked on her back on the bed with knees bent wide around his waist (his forearms and hips visible in lower foreground), explicit vaginal penetration as she locks intense heavy-lidded eyes up at the camera.\n" +
      "- p3 (POV Cowgirl): Low first-person POV lying back looking upward as she sits completely naked straddling his hips (his bare stomach and thighs anchored at bottom edge), leaning forward with palms braced on his chest riding his erect penis inserted deep inside her wet pussy.\n" +
      "- p4 (POV Rear Doggy): First-person POV kneeling directly behind her hips on the bed (his hands firmly gripping her bare waist and hips in foreground), she is completely naked on all fours with her back deeply arched as his erect penis thrusts deep inside her from behind while she glances back over her shoulder mid-moan.",
  },
  {
    key: "pov_oral_finish",
    shortLabel: "POV Oral & Finish",
    title: "POV Deepthroat · Titjob · Finish",
    setTag: "v9-pov_oral_finish",
    tier: "premium",
    rating: "explicit",
    shots: 4,
    refBoost: 1.38,
    nudeFraming: true,
    loras: [[LORA_SNOFS, 0.68], [LORA_NUDE, 0.30], [LORA_PHONE, 0.35]],
    shotRoles: ["pov_oral_finish", "pov_oral_finish", "pov_oral_finish", "pov_oral_finish"],
    seedTags: ["pov", "oral_pov", "titjob_pov", "cum_finish"],
    hint: "Premium · Explicit · 4 high-converting 1M1F POV oral & finish shots (deepthroat gaze, titjob/paizuri, tongue-out oral tease, kneeling facial finish)",
    promptSpec:
      "pov_oral_finish (4 DIRECT FIRST-PERSON 1M1F POV ORAL & FINISH explicit shots distilled from top CivitAI POV demand — ONLY TWO ADULTS IN FRAME, male lower body anchored cleanly at lower edge so her face and anatomy stay 100% locked):\n" +
      "- pf1 (POV Deepthroat): Close downward first-person male POV as she kneels completely naked between his spread thighs (his lower abdomen and thighs anchored at bottom edge), taking his thick erect penis deep into her mouth with glossy wet lips and one hand gripping the base while staring straight up through her lashes.\n" +
      "- pf2 (POV Titjob / Paizuri): Downward first-person male POV from a seated angle (his thighs and hips visible at bottom edge), she kneels completely naked pressing her bare natural breasts tightly together around his thick erect penis gliding between her cleavage with parted glossy lips just below the tip, locking sultry eyes up into the lens.\n" +
      "- pf3 (POV Tongue-Out Oral Target): Close downward first-person male POV as she kneels completely naked upright between his thighs holding his erect shaft lightly at the base with one bare hand, tilting her face straight up with mouth opened wide and glossy tongue extended waiting eagerly for his finish with needy eye contact.\n" +
      "- pf4 (POV Kneeling Facial / Finish Aftermath): Close candid downward first-person male POV as she kneels naked on the bedroom rug looking straight up at the camera with parted glossy lips, flushed cheeks, and light pearly cum streaks across her lower cheek, lips, and upper chest in warm candid bedroom lamp light.",
  },
  {
    key: "gym_athleisure",
    shortLabel: "Gym & Yoga",
    title: "Gym & Athleisure Tease",
    setTag: "v9-gym_yoga",
    tier: "premium",
    rating: "suggestive",
    shots: 4,
    refBoost: 1.40,
    loras: [[LORA_PHONE, 0.40], [LORA_SNAP, 0.25]],
    shotRoles: ["selfie_casual", "countdown_lace", "countdown_lace", "selfie_casual"],
    seedTags: ["athleisure"],
    hint: "Premium · Suggestive · 4 toned athleisure shots (post-workout glute check, deep stretch arch, sports-bra lift, leggings tug)",
    promptSpec:
      "gym_athleisure (4 candid athletic & post-workout tease shots — fitted sports bra & tight shorts/leggings directly on bare skin):\n" +
      "- g1: Rear three-quarter post-workout curve check standing with one leg stepped slightly forward in tight scrunch athletic shorts and a fitted sports bra, glancing back over her shoulder with a proud smirk.\n" +
      "- g2: Low floor-level shot on a yoga mat in a deep arched cat-cow or kneeling stretch accentuating her waist cinch and curves, warm natural gym/home daylight, looking straight into the camera.\n" +
      "- g3: Medium thigh-up candid tugging the bottom band of her fitted sports bra slightly upward or hooking thumbs into her low waistband flashing her toned flat midriff.\n" +
      "- g4: Seated on a workout bench or home floor after training, legs parted casually with one knee raised, hair messy in a loose high tie, teasing upward smile toward the lens.",
  },
];

/** Demand-ordered Core 5 (Cuckold #1 -> Explicit Solo -> Boobs & Doggy -> Lingerie & Thighs -> Selfies) */
export const CORE_MASTER_PACK_KEYS: MasterPackKey[] = ["cuckold_pov", "explicit_solo", "boobs_ass_doggy", "lingerie_thighs", "selfies"];
export const DEMAND_PREMIUM_KEYS: MasterPackKey[] = ["cuckold_pov", "partner_pov", "pov_oral_finish", "explicit_solo", "boobs_ass_doggy", "lingerie_thighs"];
export const POV_1M1F_KEYS: MasterPackKey[] = ["partner_pov", "pov_oral_finish"];
export const INTRO_ONLY_KEYS: MasterPackKey[] = ["intro_chat"];
export const ALL_MASTER_PACK_KEYS: MasterPackKey[] = MASTER_PACKS.map((p) => p.key);
export const SOLO_MASTER_PACK_KEYS: MasterPackKey[] = MASTER_PACKS.filter((p) => p.key !== "cuckold_pov" && p.key !== "partner_pov" && p.key !== "pov_oral_finish").map((p) => p.key);
export const SFW_TEASE_MASTER_PACK_KEYS: MasterPackKey[] = MASTER_PACKS.filter((p) => p.rating !== "explicit").map((p) => p.key);
export const EXPLICIT_MASTER_PACK_KEYS: MasterPackKey[] = MASTER_PACKS.filter((p) => p.rating === "explicit").map((p) => p.key);

export function isCosplayChar(c: Character): boolean {
  return (
    /^Cosplay of /i.test(c.source ?? "") ||
    !!c.site?.mainFrom ||
    (c.site?.tags ?? []).some((t) => String(t).trim().toLowerCase() === "cosplay")
  );
}

export function isRealisticNonCosplay(c: Character): boolean {
  return c.style === "realistic" && !isCosplayChar(c);
}

/** 2-Tier Auto-Match Matrix: Core Demand 5 (Cuckold #1) + only the Tier-B arc packs that genuinely fit THIS character. */
export function autoMatch2TierPacks(c: Character): MasterPackKey[] {
  const out: MasterPackKey[] = [...CORE_MASTER_PACK_KEYS];
  const blob = `${c.personality} ${c.site?.personality ?? ""} ${c.site?.tagline ?? ""} ${(c.site?.tags ?? []).join(" ")}`.toLowerCase();
  if (isCosplayChar(c)) out.push("cosplay_strip");
  if (/\b(?:dom|domme|brat|bratty|mistress|findom|strict|spoiled|commanding)\b/.test(blob) || c.site?.chat?.holdProfile === "dom") {
    out.push("findom_luxury");
    out.push("joi_tease");
  }
  if (/\b(?:warm|sweet|shy|cozy|romantic|girlfriend|tease|playful)\b/.test(blob)) {
    out.push("gfe_date_pov");
  }
  return [...new Set(out)];
}

/** Map a remote UrGF set_key (clean or timestamped) back to a MasterPackKey for 1-click Regen sync. */
export function packKeyForRemoteSetKey(setKey: string): MasterPackKey | null {
  const clean = setKey
    .trim()
    .toLowerCase()
    .replace(/^(?:free|premium)-/, "")
    .replace(/-(?:\d+|r\d+|v\d+)$/, "");
  if (clean === "intro-images" || clean.includes("intro")) return "intro_chat";
  const hit = MASTER_PACKS.find((p) => p.setTag.toLowerCase() === clean || clean.includes(p.setTag.toLowerCase()));
  return hit?.key ?? null;
}

export interface UrGFRegenEntry {
  set_id: string;
  external_id: string | null;
  character_name: string;
  category: string;
  set_key: string;
  title: string;
  review_status: string;
  review_note: string | null;
  kept_count: number;
  flagged_items: Array<{ media_id: string; shot_role: string | null; regen_note: string | null; url: string | null }>;
  dropped_items: Array<{ media_id: string; shot_role: string | null; reason: string | null; url: string | null }>;
}

export interface UrGFAnimateEntry {
  set_id: string;
  external_id: string | null;
  character_name: string;
  category: string;
  set_key: string;
  title: string;
  media_id: string;
  shot_role: string | null;
  rating: string;
  visual_summary: string | null;
  animate_note: string | null;
  url: string | null;
}

export interface UrGFApprovedIntroEntry {
  external_id: string;
  character_name: string;
  category: string;
  has_live_intro: boolean;
  current_greeting: string | null;
  intro_images: Array<{ media_id: string; source_set_key: string; rating: string; is_live_intro: boolean; visual_summary: string | null; url: string | null }>;
}

export interface UrGFWorkQueue {
  needs_regen: UrGFRegenEntry[];
  animate_queue: UrGFAnimateEntry[];
  approved_intros: UrGFApprovedIntroEntry[];
  counts: { needs_regen: number; animate_queue: number; approved_intros: number };
}

export async function fetchUrGFWorkQueue(): Promise<UrGFWorkQueue> {
  const r = await fetch("/studio-api/site/work-queue");
  const d = await r.json();
  if (!r.ok) throw new Error(d?.error || `Couldn't fetch UrGF work queue (${r.status})`);
  return d as UrGFWorkQueue;
}

export async function stageUrGFAnimateStill(entry: UrGFAnimateEntry): Promise<FileRef> {
  if (!entry.url) throw new Error(`${entry.character_name}: image URL missing`);
  const r = await fetch("/studio-api/site/stage-url", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      url: entry.url,
      slug: entry.character_name,
      name: `${entry.set_key}_${entry.shot_role || entry.media_id}`,
    }),
  });
  const d = await r.json();
  if (!r.ok) throw new Error(d?.error || `Couldn't stage ${entry.character_name}'s animation image`);
  return d as FileRef;
}

const HOURGLASS_FOCUS = new Set(["dani", "katie", "rosie", "claire"]);

/** best source reference picture for a character (works for both new uploads and linked UrGF characters) */
export function masterPackRef(c: Character): FileRef | null {
  return c.views?.front ?? c.cover ?? c.views?.face ?? null;
}

/** which of the 5 V9 packs this character already has in site.sets */
export function v9PackStatus(c: Character): { have: MasterPackKey[]; missing: MasterPackKey[] } {
  const keys = (c.site?.sets ?? []).map((s) => (s.set_key || "").toLowerCase());
  const have: MasterPackKey[] = [];
  const missing: MasterPackKey[] = [];
  for (const p of MASTER_PACKS) {
    const tag = p.setTag.toLowerCase();
    const hit = keys.some((k) => k.includes(`-${tag}-`) || k.endsWith(`-${tag}`) || k.includes(tag));
    (hit ? have : missing).push(p.key);
  }
  return { have, missing };
}

const BLOAT_WORDS_RE = /\b(curvy|voluptuous|thick|chubby|plump|curvaceous|heavy|plus[- ]?size)\b/gi;

function bodyDescFor(c: Character): { desc: string; anchor: string } {
  const disp = (c.site?.name || c.name || "").trim().toLowerCase();
  const cleanRaw = (c.body || "")
    .replace(BLOAT_WORDS_RE, "")
    .replace(/\s{2,}/g, " ")
    .replace(/^[\s,;-]+|[\s,;-]+$/g, "")
    .trim();
  if (disp === "rin" || disp === "raven") {
    return {
      desc: "natural hourglass figure with a narrow waist, flat stomach, full natural breasts, and noticeably full rounded hips and plump rounded ass matching her reference picture",
      anchor: "her exact natural proportions from the reference picture (narrow waist, flat stomach, full natural breasts, noticeably full rounded hips and plump rounded ass)",
    };
  }
  if (disp === "claire") {
    return {
      desc: "snatched slender hourglass figure with a narrow cinched waist, flat toned stomach, shapely rounded hips, and firm natural breasts matching her reference picture",
      anchor: "her exact snatched slender hourglass proportions directly from the reference picture",
    };
  }
  if (HOURGLASS_FOCUS.has(disp)) {
    return {
      desc: "pronounced natural hourglass figure with a narrow cinched waist, flat toned stomach, full natural breasts, and shapely rounded hips matching her reference picture",
      anchor: "her exact natural hourglass proportions directly from the reference picture",
    };
  }
  return {
    desc: cleanRaw
      ? `${cleanRaw}, preserving her exact natural bust, waist, hip, and leg proportions directly from the reference picture`
      : "her exact natural body proportions directly from the reference picture (matching her exact bust, waist, hips, and frame faithfully)",
    anchor: "her exact natural face, hair, and body proportions directly from the reference picture",
  };
}

/** Build the targeted DeepSeek / 27B prompt for ONLY the chosen packs */
export function buildMasterPackPlanPrompt(c: Character, selectedKeys: MasterPackKey[]): string {
  const chosen = MASTER_PACKS.filter((p) => selectedKeys.includes(p.key));
  const s = c.site ?? {};
  const fx = s.facts ?? {};
  const disp = (s.name || c.name || "Character").trim();
  const eth = (s.ethnicity || c.ethnicity || "").trim();
  const ethStr = eth ? `${eth} adult woman` : "adult woman";
  const { desc: bodyDesc } = bodyDescFor(c);
  const who = `the exact ${ethStr} from the reference picture (${[c.hair && `${c.hair} hair`, c.eyes && `${c.eyes} eyes`, bodyDesc].filter(Boolean).join(", ")})`;
  const bioHint = [s.bio, s.backstory].filter(Boolean).join(" ").replace(/\s+/g, " ").trim().slice(0, 220);
  const worldParts = [
    fx.job || s.occupation,
    fx.city,
    fx.home || s.setting,
    (s.personality || c.personality) && `vibe: ${s.personality || c.personality}`,
    s.tags?.length && `tags: ${s.tags.join(", ")}`,
    bioHint && `bio: ${bioHint}`,
  ].filter(Boolean);
  const world = worldParts.length ? worldParts.join(", ") : "her real personal everyday spaces matching her aesthetic and personality";
  const schema = `{${chosen.map((p) => `"${p.key}": ["shot1","shot2","shot3","shot4"]`).join(", ")}}`;
  const totalShots = chosen.reduce((sum, p) => sum + p.shots, 0);
  const sections = chosen.map((p, idx) => `${idx + 1}. ${p.promptSpec}`).join("\n\n");
  // Separate solo vs 2-person explicit CivitAI pose blueprints so partner/cuckold packs get crisp 2-body geometry cues
  const nonExplicitBanks: BlueprintBankId[] = ["upfront_portrait", "camera_glamour", "mirror_choreo", "raw_selfie", "lingerie_boudoir"];
  if (chosen.some((p) => p.key === "cosplay_strip")) nonExplicitBanks.push("sexy_cosplay");
  const generalCues = pickFreshBlueprints(nonExplicitBanks, Math.min(8, Math.max(4, chosen.length * 2)), `v9:${disp.toLowerCase()}`, 1);
  const soloExplicitCues = chosen.some((p) => p.rating === "explicit" && p.key !== "cuckold_pov" && p.key !== "partner_pov" && p.key !== "pov_oral_finish")
    ? pickFreshBlueprints(["explicit_positions"], 4, `v9exp:${disp.toLowerCase()}`, 2)
    : [];
  const partnerExplicitCues = chosen.some((p) => p.key === "cuckold_pov" || p.key === "partner_pov" || p.key === "pov_oral_finish")
    ? pickFreshBlueprints(["explicit_positions"], 4, `v9pov:${disp.toLowerCase()}`, 3).filter((b) => b.level === 3)
    : [];
  const freshCues = [...generalCues, ...soloExplicitCues, ...partnerExplicitCues]
    .map((b) => `  • [${b.name}] ${b.words}`)
    .join("\n");

  return (
    `Write ${chosen.length} high-converting photo pack${chosen.length === 1 ? "" : "s"} (4 shots each = ${totalShots} shots total) for an adult companion character named ${disp}, grounded naturally in HER world (${world}).\n` +
    `Character: ${who}\n\n` +
    `Output ONLY valid JSON with these exact keys and 4 shot strings each: ${schema}\n\n` +
    `${sections}\n\n` +
    (freshCues ? `FRESH NON-REPEATING CIVITAI CAMERA & POSE INSPIRATION FOR THIS RUN (draw freely across these varied heights, upfront portraits, mirror selfies, and candid poses so NO two shots feel like a template — adapt strictly to ${disp}'s own world & body):\n${freshCues}\n\n` : "") +
    "CAMERA, VARIETY & VISUAL STYLE (CRITICAL — ZERO REPETITIVE TEMPLATES!):\n" +
    "Vary framing, lighting, and location widely across shots — match every backdrop strictly to HER specific subculture, job, city, and personality (ZERO generic copy-pasted beige bedrooms!). Mix upfront waist-up portraits, arm's-length phone selfies, casual mirror selfies, over-the-shoulder rear curves, lying prone, kneeling, crouching, doorway leans, and intimate seated candids. Keep her prominent in frame with minimal wasted ceiling space, authentic ambient lighting, and crisp unedited modern iPhone camera-roll quality (accurate neutral white balance, zero vintage Polaroid/green cast, zero glossy studio polish).\n\n" +
    "STRICT RULES: 55–80 words per shot. Positive-only wording (NEVER write 'no X' or 'zero X'). For every lingerie, bralette, swimwear, towel, or single-top shot, explicitly describe that single garment resting directly against her bare shoulders, bare collarbone, bare chest, and bare skin so Krea 2 renders one clean garment on bare skin. Keep skin clean dry matte natural with subtle pores on non-shower shots (NEVER write 'sweat', 'sheen', 'dewy', 'glistening', or 'oily' on dry scenes). Keep arms and hands in relaxed, physically natural positions (never twisted awkwardly behind her back). Describe eye color naturally in ambient room shadows (never glowing, luminous, or neon irises). Keep hands EMPTY on front-camera selfies and boyfriend-POV candid shots (only hold a smartphone in an explicit mirror selfie!). Skip double-reflection mirrors, skip hair-pulling, skip random cups/props. Rear shots describe rear anatomy only; front shots describe front anatomy only. End every shot with 'Raw unedited modern iPhone candid photo, accurate natural color balance, realistic unretouched skin, natural anatomy. Everyone is an adult.'"
  );
}

/** Match preferred LoRA paths against what is installed on this rental (exact path or filename fallback) */
function resolvePackLoras(specs: [string, number][], installed: string[]): LoraPick[] {
  if (!installed.length) return specs.map(([name, strength]) => ({ name, strength }));
  const norm = (x: string) => x.replace(/\\/g, "/");
  const byExact = new Map(installed.map((x) => [norm(x).toLowerCase(), x]));
  const byBase = new Map(installed.map((x) => [norm(x).split("/").pop()!.toLowerCase(), x]));
  const out: LoraPick[] = [];
  for (const [want, strength] of specs) {
    const exact = byExact.get(norm(want).toLowerCase());
    if (exact) { out.push({ name: exact, strength }); continue; }
    const base = byBase.get(norm(want).split("/").pop()!.toLowerCase());
    if (base) out.push({ name: base, strength });
  }
  return out;
}

/** Pick the first installed preferred diffusion UNET (e.g. FinePorn_V_fp8 > BSS_DesireX2_INT8_ConvRot) */
function pickInstalledUnet(candidates: string[], installed: string[]): string | undefined {
  if (!installed.length) return undefined;
  const norm = (x: string) => x.replace(/\\/g, "/");
  const byExact = new Map(installed.map((x) => [norm(x).toLowerCase(), x]));
  const byBase = new Map(installed.map((x) => [norm(x).split("/").pop()!.toLowerCase(), x]));
  for (const want of candidates) {
    const exact = byExact.get(norm(want).toLowerCase());
    if (exact) return exact;
    const base = byBase.get(norm(want).split("/").pop()!.toLowerCase());
    if (base) return base;
  }
  return undefined;
}

/** Run the V9 planner through Studio's job pipeline (auto-routes to DeepSeek when enabled, else local 27B writer) */
async function planCharacterPacks(c: Character, selectedKeys: MasterPackKey[]): Promise<Record<string, string[]>> {
  const disp = c.site?.name || c.name;
  const prompt = buildMasterPackPlanPrompt(c, selectedKeys);
  const graph: ApiGraph = {
    "1": {
      class_type: "LLMTextProcessor",
      inputs: {
        model: M.llmBig, mmproj: "none", system_prompt: "none", prompt,
        max_tokens: 4200, temperature: 0.82, top_p: 0.9, top_k: 40, repeat_penalty: 1.05,
        ctx_size: 16384, memory_mode: "auto", n_gpu_layers: 99, n_cpu_moe_layers: 1,
        seed: newSeed() % 2 ** 31, timeout_seconds: 300, reasoning: "off",
      },
    },
    "2": { class_type: "PreviewAny", _meta: { title: "packs" }, inputs: { source: ["1", 0] } },
  };
  const job = await useJobs.getState().run("batch", `V9 plan · ${disp} (${selectedKeys.length} sets)`, graph, "writer:v9pack", { quiet: true, front: true, noTray: true, project: c.id });
  const done = await waitForJob(job.id);
  const raw = (done.texts.packs ?? "").replace(/<think>[\s\S]*?<\/think>/g, "").trim();
  if (!raw) throw new Error(`${disp}: planner returned empty output`);
  const parsed = looseJson<Record<string, unknown>>(raw);
  const out: Record<string, string[]> = {};
  for (const k of selectedKeys) {
    const arr = parsed[k];
    if (Array.isArray(arr)) out[k] = arr.map((x) => String(x ?? "").trim()).filter(Boolean).slice(0, 4);
  }
  if (!Object.values(out).some((a) => a.length > 0)) {
    throw new Error(`${disp}: could not parse any shots for the selected sets`);
  }
  return out;
}

/** Generate a 1-time clean #808080 grey cutout from an input image name (BiRefNet HR-matting, or FaceSegment if faceMode) */
async function prepareCutoutFromInput(
  inputName: string,
  label: string,
  slug: string,
  project: string | null,
  faceMode: boolean,
  hasFaceSegment: boolean,
): Promise<string> {
  // Always preserve full-body BiRefNet cutouts unless explicit faceMode is requested (never crop Roxie/Jax head-only!)
  const useFace = hasFaceSegment && faceMode;
  try {
    const g = buildMasterPackCutout(inputName, `studio/_work/v9_cutout_${slug}`, useFace ? "face" : "birefnet");
    const job = await useJobs.getState().run("batch", `V9 cutout · ${label}`, g, "cutout:v9", { quiet: true, front: true, noTray: true, no4k: true, project });
    const done = await waitForJob(job.id);
    const out = done.outputs.find((x) => x.kind === "image" && x.type === "output");
    if (out) return (await toInput(out)).name;
  } catch {
    // Graceful fallback: if cutout node fails or isn't available, keep going with the staged photo
  }
  return inputName;
}

/** Generate a 1-time clean #808080 grey cutout for a saved character */
async function prepareCutout(c: Character, faceMode: boolean, hasFaceSegment: boolean): Promise<string> {
  const ref = masterPackRef(c);
  const disp = c.site?.name || c.name;
  if (!ref) throw new Error(`${disp} needs a front or cover picture first`);
  const staged = await toInput(ref);
  const slug = (disp || c.id).toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 32) || "char";
  return prepareCutoutFromInput(staged.name, disp, slug, c.id, faceMode, hasFaceSegment);
}

/** V6 1-time In-Place Nude Body #808080 Cutout directly on the Gen-0 clothed cutout (SAM 3 clothing/glove pre-blank + General Edit V2 keeps Gen-0 face & curves locked, 0% wardrobe/gauntlet bleed) */
async function prepareInPlaceNudeCutout(
  clothedCutoutInp: string,
  label: string,
  slug: string,
  project: string | null,
  stripDesc: string | undefined,
  nudeUnet: string,
  sam3Clean: boolean,
): Promise<string | null> {
  try {
    const g = buildMasterPackNudeCutout({
      clothedCutoutImage: clothedCutoutInp,
      stripDesc,
      unet: nudeUnet,
      sam3Clean,
      seed: newSeed(),
      prefix: `studio/_work/v9_nude_inplace_${slug}`,
    });
    const job = await useJobs.getState().run("batch", `V4 in-place nude cutout · ${label}`, g, "cutout:v9:nude", { quiet: true, front: true, noTray: true, no4k: true, project });
    const done = await waitForJob(job.id);
    const out = done.outputs.find((x) => x.kind === "image" && x.type === "output");
    if (out) return (await toInput(out)).name;
  } catch {
    // Graceful fallback to clothed cutout if General Edit V2 or nude UNET fails
  }
  return null;
}

/** Build a temporary synthetic character profile from a standalone dropped photo (never saved to Characters!) */
export function quickPhotoCharacter(media: Media, vibe = ""): Character {
  const cleanLabel = (media.label || "Quick photo").replace(/\.[^.]+$/, "").trim().slice(0, 36) || "Quick photo";
  const v = vibe.trim();
  return {
    id: "__quick__",
    name: cleanLabel,
    age: 25,
    gender: "female",
    style: "realistic",
    hair: "",
    eyes: "",
    body: "",
    ethnicity: "",
    outfit: "",
    details: v,
    personality: v || "playful, candid, natural",
    loras: [],
    views: {},
    site: { name: cleanLabel, personality: v || "playful, candid, flirty", facts: v ? { room: v } : undefined },
    createdAt: Date.now(),
    updatedAt: Date.now(),
  };
}

export interface QuickPhotoTarget {
  media: Media;
  vibe?: string;
}

export interface MasterPackOpts {
  packs: MasterPackKey[];
  /** Optional standalone photo — runs V9 Master Pack directly without creating a saved project/character */
  quick?: QuickPhotoTarget | null;
  /** Stage finished shots locally into the character's site.sets ("Your site" staging — NEVER uploads to UrGF automatically) */
  saveToLocalSets: boolean;
  replaceExisting: boolean;
  faceOnlyCutout: boolean;
  /** V4 Gen-0 Face-Lock & Zero-Bleed pipeline (in-place General Edit V2 nude cutout + 1.4× pixel polish + SAM 3 1024px face lock; default true) */
  v4FaceLock?: boolean;
  review: boolean;
}

export async function planAndQueueMasterPack(
  chars: Character[],
  opts: MasterPackOpts,
  onStep: (msg: string) => void,
): Promise<{ rows: number; jobs: number; sets: number; failed: string[] }> {
  const selected = MASTER_PACKS.filter((p) => opts.packs.includes(p.key));
  const quick = opts.quick?.media ? opts.quick : null;
  type Target = { kind: "char"; c: Character } | { kind: "quick"; media: Media; c: Character };
  const targets: Target[] = [
    ...(quick ? [{ kind: "quick" as const, media: quick.media, c: quickPhotoCharacter(quick.media, quick.vibe) }] : []),
    ...chars.map((c) => ({ kind: "char" as const, c })),
  ];
  if (!targets.length) throw new Error("Attach a photo or pick at least one character");
  if (!selected.length) throw new Error("Pick at least one V9 set to build");

  const v4On = opts.v4FaceLock !== false;
  onStep("Checking installed models, LoRAs & SAM 3…");
  const [installedLoras, installedUnets, faceSegInfo, sam3Info] = await Promise.all([
    listLoras().catch(() => [] as string[]),
    comboOptions("UNETLoader", "unet_name").catch(() => [] as string[]),
    objectInfo("FaceSegment").catch(() => null),
    objectInfo("SAM3_Detect").catch(() => null),
  ]);
  const hasFaceSegment = !!faceSegInfo;
  const hasSam3 = !!sam3Info;
  const hasGenEditV2 = installedLoras.some((l) => l.replace(/\\/g, "/").toLowerCase().endsWith("krea2_general_edit_v2.safetensors"));
  const autoNudeUnet = pickInstalledUnet(PREFERRED_NUDE_UNETS, installedUnets);
  const desireXUnet = pickInstalledUnet([DESIREX_UNET], installedUnets);
  const polishRealismLoras = resolvePackLoras([[LORA_REALISM, 0.35]], installedLoras);
  const introDesireLoras = resolvePackLoras([[LORA_SNAP_V2, 0.35]], installedLoras);
  const introSelfieLoras = resolvePackLoras([[LORA_HOTSHOT, 0.45], [LORA_SNAP_V2, 0.40]], installedLoras);
  const introSnapRawLoras = resolvePackLoras([[LORA_SNAP_V2, 0.55], [LORA_SKIN_RAW, 0.25]], installedLoras);
  const introHotShotLoras = resolvePackLoras([[LORA_HOTSHOT, 0.50], [LORA_SNAP_V2, 0.30]], installedLoras);
  const introPolishDesire = resolvePackLoras([[LORA_SNAP_V2, 0.45]], installedLoras);
  const introPolishSelfie = resolvePackLoras([[LORA_HOTSHOT, 0.30], [LORA_SNAP_V2, 0.30]], installedLoras);
  const introPolishSnap = resolvePackLoras([[LORA_SNAP_V2, 0.40]], installedLoras);
  const introPolishHot = resolvePackLoras([[LORA_HOTSHOT, 0.35], [LORA_SNAP_V2, 0.25]], installedLoras);
  const pawgInstalled = resolvePackLoras([[LORA_PAWG, 0.36]], installedLoras);
  const resolvedByPack = new Map<MasterPackKey, LoraPick[]>(
    selected.map((p) => [p.key, resolvePackLoras(p.loras, installedLoras)]),
  );

  // 8×-GPU Machine-Speed Streaming Pool: run prompt planning + Gen-0/SAM3 cutouts across up to 8 characters in parallel,
  // and immediately queue each character's V9 rows straight to ComfyUI's multi-GPU router the moment her cutouts finish!
  const failed: string[] = [];
  const group = newGroup(`V9 Master Pack (${selected.length} sets${v4On ? " · V6" : ""})`);
  const b = useBatch.getState();
  b.set({ target: "image" });
  const empty = b.rows.filter((r) => !r.imitate && !r.civit && !r.idea.trim() && !r.prompt.trim());
  if (empty.length) useBatch.setState((s) => ({ rows: s.rows.filter((r) => !empty.includes(r)) }));

  let setCount = 0;
  let totalRows = 0;
  let totalJobs = 0;
  let cursor = 0;
  let started = 0;
  const concurrency = Math.min(8, targets.length);

  await Promise.all(Array.from({ length: concurrency }, async () => {
    while (cursor < targets.length) {
      const i = cursor++;
      const t = targets[i];
      const disp = t.c.site?.name || t.c.name;
      const slug = disp.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 32) || (t.kind === "quick" ? "quick" : t.c.id);
      const num = ++started;
      onStep(`Planning & preparing cutouts (${num}/${targets.length}: ${disp})…`);
      try {
        // Run DeepSeek prompt planning + Gen-0 clothed cutout in parallel for this character!
        const [plan, clothedCutout] = await Promise.all([
          planCharacterPacks(t.c, selected.map((p) => p.key)),
          t.kind === "quick"
            ? prepareCutoutFromInput(t.media.name, disp, slug, null, opts.faceOnlyCutout, hasFaceSegment)
            : prepareCutout(t.c, opts.faceOnlyCutout, hasFaceSegment),
        ]);

        // V6: build 1-time pixel-aligned SAM 3-blanked bare-skin nude cutout ONLY when at least one selected pack needs it
        // (skipping on pure intro_chat / gfe_date_pov runs saves ~35% GPU time & eliminates UNET swapping!)
        const needsNudeCutout = selected.some((p) => p.key !== "intro_chat" && p.key !== "gfe_date_pov");
        let nudeCutout: string | null = null;
        if (needsNudeCutout && v4On && !opts.faceOnlyCutout && hasGenEditV2 && autoNudeUnet) {
          onStep(`Building V6 bare-skin nude cutout (${num}/${targets.length}: ${disp})…`);
          // Never name "gloves" inside a zero-negative cutout prompt (leaks white gloves onto her hands!)
          const stripDesc = t.c.outfit?.trim() ? t.c.outfit.trim() : undefined;
          nudeCutout = await prepareInPlaceNudeCutout(clothedCutout, disp, slug, t.kind === "char" ? t.c.id : null, stripDesc, autoNudeUnet, hasSam3);
        }

        const { anchor: bodyAnchor } = bodyDescFor(t.c);
        const stageToSite = t.kind === "char" && opts.saveToLocalSets;
        // Carry 1 clean PAWG LoRA (<= 0.44) if character card uses pawg/ass sliders (NEVER breast_size_v2 which breaks face lock!)
        const dispLow = disp.trim().toLowerCase();
        const cardUsesPawg =
          dispLow === "rin" ||
          dispLow === "raven" ||
          (t.c.loras ?? []).some((l) => !l.off && /pawg|ass_krea2|thickthighs/i.test(l.name ?? ""));
        const charPawgLoras: LoraPick[] = cardUsesPawg && pawgInstalled.length
          ? [{ name: pawgInstalled[0].name, strength: dispLow === "rin" || dispLow === "raven" ? 0.44 : 0.36 }]
          : [];
        const charRows: Partial<Row>[] = [];
        for (const pack of selected) {
          const shots = plan[pack.key] ?? [];
          if (!shots.length) continue;
          setCount++;
          // Emit clean canonical set_key (e.g. "intro-images", "v9-cuckold", "v9-selfies") — studio_server.py bumps -r2 only if live
          const setKey = pack.setTag;
          const packLoras = resolvedByPack.get(pack.key) ?? [];
          shots.forEach((shotPrompt, sIdx) => {
            const keepClothed = pack.key === "intro_chat" || pack.key === "gfe_date_pov" || (pack.key === "cosplay_strip" && sIdx === 0);
            const shotCutout = !keepClothed && nudeCutout ? nudeCutout : clothedCutout;
            const isNudeOrLift = pack.rating === "explicit" && !keepClothed;
            const shotAutoNudeUnet = v4On && isNudeOrLift ? autoNudeUnet : undefined;
            const shotRole = pack.shotRoles[sIdx] ?? pack.shotRoles[0];
            // Proven v4.1 zero-slip modern-iPhone intro mix: Shot 0 DesireX (rb=1.32) + SnapV2 -> Krea2 P2,
            // Shot 1 Krea2 (rb=1.38) + HotShot/SnapV2 (zero cleavage slips), Shots 2-3 Krea2 (rb=1.45) + SnapV2/HotShot
            const isIntro = pack.key === "intro_chat";
            const useIntroDesire = isIntro && sIdx === 0 && !!desireXUnet;
            const shotLoras = isIntro
              ? [...(useIntroDesire ? introDesireLoras : sIdx === 1 ? introSelfieLoras : sIdx === 2 ? introSnapRawLoras : introHotShotLoras), ...charPawgLoras]
              : [...packLoras, ...(isNudeOrLift ? [] : charPawgLoras)];
            const shotRefBoost = isIntro
              ? (useIntroDesire ? 1.32 : sIdx === 1 ? 1.38 : 1.45)
              : (v4On && hasSam3 ? 1.28 : pack.refBoost);
            const shotPolishLoras = isNudeOrLift
              ? []
              : isIntro
                ? (useIntroDesire ? introPolishDesire : sIdx === 1 ? introPolishSelfie : sIdx === 2 ? introPolishSnap : introPolishHot)
                : polishRealismLoras;
            charRows.push({
              ...(t.kind === "char" ? { charId: t.c.id } : { noStar: true }),
              idea: `V9 ${pack.shortLabel} · ${sIdx + 1}/${shots.length}`,
              prompt: shotPrompt,
              status: "ready",
              takes: 1,
              loras: shotLoras,
              group,
              ...(stageToSite ? { toSet: { title: pack.title, tier: pack.tier, rating: pack.rating, setKey, tags: [...pack.seedTags], shotRole } } : {}),
              v9: {
                packKey: pack.key,
                packTag: pack.setTag,
                cutoutImage: shotCutout,
                gen0FaceRef: clothedCutout,
                refBoost: shotRefBoost,
                bodyAnchor,
                prefix: isIntro ? `studio/packs/${slug}/${disp}_intro_${sIdx + 1}` : `studio/packs/${slug}/v9_${pack.key}_${sIdx + 1}`,
                nudeFraming: pack.nudeFraming,
                replaceExisting: stageToSite && opts.replaceExisting,
                label: disp,
                bodyPolish: v4On,
                faceLock: v4On && hasSam3,
                autoNudeUnet: shotAutoNudeUnet,
                customUnet: useIntroDesire ? desireXUnet : undefined,
                polishUnet: useIntroDesire ? M.kreaUnet : undefined,
                polishDenoise: isIntro ? 0.18 : 0.14,
                polishLoras: shotPolishLoras,
              },
            });
          });
        }

        if (charRows.length) {
          const made = charRows.map((p) => newRow(p));
          useBatch.setState((s) => ({ rows: [...s.rows, ...made] }));
          totalRows += made.length;
          if (!opts.review) {
            onStep(`Streaming ${made.length} shots for ${disp} to GPU(s)…`);
            totalJobs += await queueAll(made.map((r) => r.id));
          }
        }
      } catch (e) {
        failed.push(`${disp}: ${(e as Error).message}`);
      }
    }
  }));

  if (!totalRows) {
    throw new Error(failed[0] || "No V9 Master Pack shots were planned");
  }
  return { rows: totalRows, jobs: totalJobs, sets: setCount, failed };
}
